"""Tests for session revocation via per-user session_version.

Session cookies carry the session_version they were issued at.
Password change, password reset, and the Google pre-hijack claim
bump the stored version, so every cookie issued before the bump
stops working - while the session that performed the change is
re-stamped and survives.
"""

from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.auth import bump_session_version, create_user, get_user_by_email
from app.main import app, current_user


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _register(client, email="alan@test.com", password="password123"):
    r = client.post("/register", data={"email": email, "password": password},
                    follow_redirects=False)
    assert r.status_code == 303
    return r


def _login(client, email="alan@test.com", password="password123"):
    r = client.post("/login", data={"email": email, "password": password},
                    follow_redirects=False)
    assert r.status_code == 303
    return r


def _logged_in(client):
    r = client.get("/settings", follow_redirects=False)
    return r.status_code == 200


def test_migration_adds_session_version_to_old_db(tmp_path):
    # Build a users table the old way (no session_version), then
    # init_db must add it with default 0 for existing rows.
    db.DB_PATH = tmp_path / "old.db"
    conn = db.get_connection()
    conn.execute(
        "CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT UNIQUE "
        "NOT NULL, password_hash TEXT NOT NULL, "
        "created_at TEXT DEFAULT CURRENT_TIMESTAMP)")
    conn.execute(
        "INSERT INTO users (email, password_hash) VALUES (?, ?)",
        ("alan@test.com", "x"))
    conn.commit()
    conn.close()
    db.init_db()
    conn = db.get_connection()
    cols = [r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
    row = conn.execute(
        "SELECT session_version FROM users WHERE email = ?",
        ("alan@test.com",)).fetchone()
    conn.close()
    assert "session_version" in cols
    assert row["session_version"] == 0


def test_password_change_kills_other_sessions_keeps_current(client):
    _register(client)
    other = TestClient(app)
    _login(other)
    assert _logged_in(client)
    assert _logged_in(other)

    r = client.post("/settings/password", data={
        "current_password": "password123",
        "new_password": "newpass456",
        "confirm_password": "newpass456",
    }, follow_redirects=False)
    assert r.status_code == 303

    # The session that changed the password survives; the other
    # pre-change cookie is revoked.
    assert _logged_in(client)
    assert not _logged_in(other)
    # And the other browser can log back in with the new password.
    _login(other, password="newpass456")
    assert _logged_in(other)


def test_password_reset_kills_old_session_keeps_reset_session(client):
    _register(client)
    assert _logged_in(client)
    user = get_user_by_email("alan@test.com")
    token = db.issue_email_token(user["id"], "reset", 3600)

    resetter = TestClient(app)
    r = resetter.post(f"/reset-password/{token}", data={
        "new_password": "resetpass789",
        "confirm_password": "resetpass789",
    }, follow_redirects=False)
    assert r.status_code == 303

    assert _logged_in(resetter)
    assert not _logged_in(client)


def test_google_claim_kills_planter_session_keeps_claimer(client,
                                                          monkeypatch):
    # Planter registers the victim's email, never verifies it, and
    # holds a live session cookie.
    _register(client, email="victim@test.com", password="attacker123")
    assert _logged_in(client)

    monkeypatch.setenv("GOOGLE_CLIENT_ID", "google-client-id")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "google-client-secret")
    claimer = TestClient(app)
    r = claimer.get("/auth/google/login", follow_redirects=False)
    assert r.status_code == 303
    state = parse_qs(urlparse(r.headers["location"]).query)["state"][0]
    monkeypatch.setattr(
        "app.main.exchange_google_code",
        lambda *a, **k: {"sub": "google-sub-1",
                         "email": "victim@test.com",
                         "email_verified": True})
    r = claimer.get(f"/auth/google/callback?code=code-1&state={state}",
                    follow_redirects=False)
    assert r.status_code == 303

    # The verified mailbox owner is in; the planter's pre-claim
    # cookie and planted password are both dead.
    assert _logged_in(claimer)
    assert not _logged_in(client)
    r = client.post("/login", data={"email": "victim@test.com",
                                    "password": "attacker123"},
                    follow_redirects=False)
    assert r.status_code == 400


class _FakeRequest:
    def __init__(self, session):
        self.session = session


def test_prefix_cookie_without_version_works_until_first_bump(client):
    user = create_user("alan@test.com", "password123")
    # A cookie issued before this fix carries no session_version;
    # it counts as version 0 and keeps working while the stored
    # version is still 0.
    req = _FakeRequest({"user_id": user["id"]})
    assert current_user(req)["id"] == user["id"]

    bump_session_version(user["id"])
    req = _FakeRequest({"user_id": user["id"]})
    assert current_user(req) is None
    # The stale cookie is cleared so it cannot be replayed.
    assert req.session == {}


def test_mismatched_version_cookie_rejected(client):
    user = create_user("alan@test.com", "password123")
    req = _FakeRequest({"user_id": user["id"], "session_version": 99})
    assert current_user(req) is None
