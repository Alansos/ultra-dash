"""Tests for slice 32: account deletion.

Deleting an account removes the user row and every row they own -
runs and fuel logs, COROS connection, sleep, fitness assessment,
race plan, email tokens, and follows in both directions - plus the
uploaded run files. A wrong password deletes nothing, and other
users are untouched. Login is never possible again afterwards, and
the public profile 404s.
"""

import pytest
from fastapi.testclient import TestClient

import app.db as db
import app.main as main_module
from app.auth import (get_user_by_email, get_user_by_id, set_username)
from app.main import app


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _register(client, email="alan@test.com", password="password123"):
    client.post("/register", data={"email": email, "password": password})
    return get_user_by_email(email)


def _login(client, email="alan@test.com", password="password123"):
    client.post("/login", data={"email": email, "password": password})


def _count(table, where, params):
    conn = db.get_connection()
    row = conn.execute(
        f"SELECT COUNT(*) FROM {table} WHERE {where}", params).fetchone()
    conn.close()
    return row[0]


def _seed_run(user_id, filename):
    db.insert_activity(
        filename,
        {"start_time": "2026-11-20T08:00:00", "distance_km": 20.0,
         "duration_s": 7200.0, "elev_gain_m": 100.0},
        user_id,
    )
    return db.get_activities_for_user(user_id)[-1]


def _seed_everything(alan_id, bob_id, carol_id):
    """Give Alan one of everything deletable, and give Bob and Carol
    their own data plus a follow between them (which must survive)."""
    run = _seed_run(alan_id, "alan-run.gpx")
    db.upsert_fuel_log(run["id"], 1, 75.0, 450.0, 650.0, None)
    db.upsert_sleep(alan_id, [{"date": "2026-11-20", "total_minutes": 500,
                               "score": 82}])
    db.upsert_fitness_assessment(alan_id, {
        "vo2max": 56, "running_level": 82,
        "threshold_pace_s_per_km": 282, "predictions": {}})
    db.save_race_plan(alan_id, "Frozen Gnome", 50.0, 1250.0, 5, 19800)
    db.save_coros_connection(
        alan_id,
        {"access_token": "tok", "refresh_token": "ref",
         "expires_at": 9999999999},
        "client-id", "http://localhost/callback")
    db.issue_email_token(alan_id, "verify", 3600)
    set_username(alan_id, "alan")
    set_username(bob_id, "bob")
    set_username(carol_id, "carol")
    db.follow_user(bob_id, alan_id)
    db.follow_user(alan_id, bob_id)
    _seed_run(bob_id, "bob-run.gpx")
    db.upsert_sleep(bob_id, [{"date": "2026-11-20", "total_minutes": 480,
                              "score": 70}])
    db.save_race_plan(bob_id, "Potawatomi", 160.9, 4877.0, 10, 100800)
    db.follow_user(bob_id, carol_id)


def _make_three_users(client):
    alan = _register(client)
    bob = _register(client, email="bob@test.com")
    carol = _register(client, email="carol@test.com")
    return alan, bob, carol


# ---------------------------------------------------------------------------
# Login + confirmation page
# ---------------------------------------------------------------------------

def test_delete_requires_login(client):
    alan = _register(client)
    # Log out: a fresh client has no session, so use a second one.
    logged_out = TestClient(app)
    resp = logged_out.get("/settings/delete-account",
                          follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/login"
    resp = logged_out.post("/settings/delete-account",
                           data={"password": "password123"},
                           follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/login"
    assert get_user_by_id(alan["id"]) is not None


def test_delete_page_lists_what_goes_away(client):
    _register(client)
    resp = client.get("/settings/delete-account")
    assert resp.status_code == 200
    assert "Delete your account" in resp.text
    assert "cannot be undone" in resp.text
    assert "COROS connection" in resp.text
    assert 'name="password"' in resp.text
    assert "delete my account permanently" in resp.text


def test_settings_shows_delete_account_section(client):
    _register(client)
    resp = client.get("/settings")
    assert resp.status_code == 200
    assert "Delete account" in resp.text
    assert "/settings/delete-account" in resp.text


# ---------------------------------------------------------------------------
# Wrong password
# ---------------------------------------------------------------------------

def test_delete_wrong_password_keeps_everything(client):
    alan = _register(client)
    _seed_run(alan["id"], "alan-run.gpx")
    resp = client.post("/settings/delete-account",
                       data={"password": "not-the-password"})
    assert resp.status_code == 400
    assert "Current password is incorrect." in resp.text
    assert get_user_by_id(alan["id"]) is not None
    assert _count("activities", "user_id = ?", (alan["id"],)) == 1
    # Still logged in: the settings page still opens.
    assert client.get("/settings").status_code == 200


# ---------------------------------------------------------------------------
# Successful deletion
# ---------------------------------------------------------------------------

def test_delete_removes_user_and_all_owned_rows(client):
    alan, bob, carol = _make_three_users(client)
    _seed_everything(alan["id"], bob["id"], carol["id"])
    _login(client)  # _make_three_users leaves Carol logged in
    resp = client.post("/settings/delete-account",
                       data={"password": "password123"},
                       follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/"
    # The landing page confirms the deletion.
    landing = client.get("/")
    assert landing.status_code == 200
    assert "Your account and all of your data have been deleted." in landing.text
    # The session is cleared: settings now asks for a login.
    resp = client.get("/settings", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/login"
    # The user row and every owned row are gone.
    assert get_user_by_id(alan["id"]) is None
    assert get_user_by_email("alan@test.com") is None
    assert _count("activities", "user_id = ?", (alan["id"],)) == 0
    assert _count("fuel_logs", "1 = 1", ()) == 0
    assert _count("coros_connections", "user_id = ?", (alan["id"],)) == 0
    assert _count("sleep", "user_id = ?", (alan["id"],)) == 0
    assert _count("fitness_assessment", "user_id = ?",
                  (alan["id"],)) == 0
    assert _count("race_plans", "user_id = ?", (alan["id"],)) == 0
    assert _count("email_tokens", "user_id = ?", (alan["id"],)) == 0
    assert _count("follows", "follower_id = ? OR followed_id = ?",
                  (alan["id"], alan["id"])) == 0


def test_delete_leaves_other_users_untouched(client):
    alan, bob, carol = _make_three_users(client)
    _seed_everything(alan["id"], bob["id"], carol["id"])
    _login(client)  # _make_three_users leaves Carol logged in
    client.post("/settings/delete-account",
                data={"password": "password123"})
    # Bob's data is all still there, including his follow of Carol.
    assert get_user_by_id(bob["id"]) is not None
    assert _count("activities", "user_id = ?", (bob["id"],)) == 1
    assert _count("sleep", "user_id = ?", (bob["id"],)) == 1
    assert _count("race_plans", "user_id = ?", (bob["id"],)) == 1
    assert _count("follows", "follower_id = ? AND followed_id = ?",
                  (bob["id"], carol["id"])) == 1
    assert get_user_by_id(carol["id"]) is not None
    # Bob can still log in.
    resp = client.post("/login", data={"email": "bob@test.com",
                                       "password": "password123"},
                       follow_redirects=False)
    assert resp.status_code == 303
    assert client.get("/settings").status_code == 200


def test_deleted_user_cannot_log_in(client):
    alan, _, _ = _make_three_users(client)
    set_username(alan["id"], "alan")
    _login(client)  # _make_three_users leaves Carol logged in
    client.post("/settings/delete-account",
                data={"password": "password123"})
    resp = client.post("/login", data={"email": "alan@test.com",
                                       "password": "password123"})
    assert resp.status_code == 400
    assert "Invalid email or password." in resp.text


def test_deleted_profile_404s(client):
    alan, _, _ = _make_three_users(client)
    set_username(alan["id"], "alan")
    assert client.get("/u/alan").status_code == 200
    _login(client)  # _make_three_users leaves Carol logged in
    client.post("/settings/delete-account",
                data={"password": "password123"})
    assert client.get("/u/alan").status_code == 404


def test_delete_removes_uploaded_files(client, tmp_path, monkeypatch):
    alan = _register(client)
    _seed_run(alan["id"], "alan-run.gpx")
    uploads = tmp_path / "uploads"
    stored = uploads / str(alan["id"]) / "alan-run.gpx"
    stored.parent.mkdir(parents=True)
    stored.write_text("fake gpx")
    monkeypatch.setattr(main_module, "UPLOAD_DIR", uploads)
    client.post("/settings/delete-account",
                data={"password": "password123"})
    assert not stored.exists()


# ---------------------------------------------------------------------------
# db.delete_user directly
# ---------------------------------------------------------------------------

def test_delete_user_returns_false_for_unknown_user(client):
    assert db.delete_user(999) is False