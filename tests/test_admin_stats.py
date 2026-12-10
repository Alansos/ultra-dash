"""Tests for first-party analytics (no third party, no new cookie).

An `events` table records register, login, coros_sync, upload and
ai_feedback rows, and GET /admin/stats shows counts from our own
database. The page is admin-only: Alan's live user id is the gate
(ADMIN_USER_ID = 7), and tests override that constant to exercise
the access control.
"""

import pytest
from fastapi.testclient import TestClient

import app.db as db
import app.main as main_module
from app.main import app
from test_upload import VALID_GPX


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _register(client, email="alan@test.com"):
    client.post("/register", data={"email": email, "password": "password123"})
    from app.auth import get_user_by_email
    return get_user_by_email(email)["id"]


def _events(client):
    conn = db.get_connection()
    rows = conn.execute(
        "SELECT user_id, event FROM events ORDER BY id").fetchall()
    conn.close()
    return [(r[0], r[1]) for r in rows]


def _insert_event(user_id, event, created_at_sql):
    conn = db.get_connection()
    conn.execute(
        "INSERT INTO events (user_id, event, created_at) VALUES (?, ?, %s)"
        % created_at_sql, (user_id, event))
    conn.commit()
    conn.close()


# ---------------------------------------------------------------------------
# Event logging
# ---------------------------------------------------------------------------

def test_register_logs_event(client):
    user_id = _register(client)
    assert (user_id, "register") in _events(client)


def test_login_logs_event(client):
    user_id = _register(client)
    client.post("/login", data={
        "email": "alan@test.com", "password": "password123"})
    assert (user_id, "login") in _events(client)


def test_upload_logs_event(client):
    user_id = _register(client)
    r = client.post(
        "/upload",
        files={"file": ("morning-run.gpx", VALID_GPX, "application/gpx+xml")},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert (user_id, "upload") in _events(client)


def test_log_event_never_raises_without_table(client, monkeypatch):
    # Analytics must not break the request that triggered it: with
    # the events table dropped, logging is a silent no-op.
    conn = db.get_connection()
    conn.execute("DROP TABLE events")
    conn.commit()
    conn.close()
    db.log_event(1, "login")  # must not raise


def test_coros_sync_logs_event(client):
    from datetime import date
    from test_coros_sync import FakeMcpClient, _save_connection
    from app.coros_sync import sync_recent_activities
    user_id = _register(client)
    _save_connection(user_id)
    fake = FakeMcpClient([])
    sync_recent_activities(
        user_id, client_factory=lambda token: fake, today=date.today())
    assert (user_id, "coros_sync") in _events(client)


# ---------------------------------------------------------------------------
# Stats page
# ---------------------------------------------------------------------------

def test_stats_page_counts(client, monkeypatch):
    alan_id = _register(client, "alan@test.com")
    bob_id = _register(client, "bob@test.com")
    # Alan logs in today; Bob's only login was 40 days ago, outside
    # both windows. Alan also has a sync and an upload this week.
    client.post("/login", data={
        "email": "alan@test.com", "password": "password123"})
    _insert_event(bob_id, "login", "datetime('now', '-40 days')")
    db.log_event(alan_id, "coros_sync")
    db.log_event(alan_id, "upload")
    db.insert_activity(
        "run-1.gpx",
        {"start_time": "2026-11-01T08:00:00", "distance_km": 20.0,
         "duration_s": 7200.0, "elev_gain_m": 100.0},
        alan_id,
    )
    from test_coros_sync import _save_connection
    _save_connection(alan_id)
    db.save_garmin_connection(bob_id, "tok", "ref", 1999999999)
    monkeypatch.setattr(main_module, "ADMIN_USER_ID", alan_id)
    r = client.get("/admin/stats")
    assert r.status_code == 200
    assert "Total users: <strong>2</strong>" in r.text
    assert "Signups last 7 days: <strong>2</strong>" in r.text
    assert "Signups last 30 days: <strong>2</strong>" in r.text
    assert "Users who logged in, last 7 days: <strong>1</strong>" in r.text
    assert "Users who logged in, last 30 days: <strong>1</strong>" in r.text
    assert "COROS syncs last 7 days: <strong>1</strong>" in r.text
    assert "Run uploads last 7 days: <strong>1</strong>" in r.text
    assert "Total activities: <strong>1</strong>" in r.text
    assert "COROS connected: <strong>1</strong>" in r.text
    assert "Garmin connected: <strong>1</strong>" in r.text


def test_stats_page_signups_age_out_of_windows(client, monkeypatch):
    alan_id = _register(client)
    conn = db.get_connection()
    conn.execute(
        "UPDATE users SET created_at = datetime('now', '-40 days')"
        " WHERE id = ?", (alan_id,))
    conn.commit()
    conn.close()
    monkeypatch.setattr(main_module, "ADMIN_USER_ID", alan_id)
    r = client.get("/admin/stats")
    assert r.status_code == 200
    assert "Total users: <strong>1</strong>" in r.text
    assert "Signups last 7 days: <strong>0</strong>" in r.text
    assert "Signups last 30 days: <strong>0</strong>" in r.text


def test_stats_page_empty_database(client, monkeypatch):
    alan_id = _register(client)
    monkeypatch.setattr(main_module, "ADMIN_USER_ID", alan_id)
    r = client.get("/admin/stats")
    assert r.status_code == 200
    assert "Total users: <strong>1</strong>" in r.text
    assert "Total activities: <strong>0</strong>" in r.text


# ---------------------------------------------------------------------------
# Access control
# ---------------------------------------------------------------------------

def test_stats_page_non_admin_redirected_to_dashboard(client, monkeypatch):
    _register(client)
    monkeypatch.setattr(main_module, "ADMIN_USER_ID", 999)
    r = client.get("/admin/stats", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/"
    page = client.get("/")
    assert "Admin stats are only visible to the site admin." in page.text


def test_stats_page_logged_out_redirected_to_login(client):
    r = client.get("/admin/stats", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/login"


def test_stats_page_mentions_no_third_party(client, monkeypatch):
    alan_id = _register(client)
    monkeypatch.setattr(main_module, "ADMIN_USER_ID", alan_id)
    r = client.get("/admin/stats")
    assert "No third-party analytics" in r.text
