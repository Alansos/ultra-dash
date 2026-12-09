"""Tests for the rate-limit slice: login guessing, email spam, and
AI feedback cost are all braked per IP.

Limits under test (app/main.py):
- POST /login: 5/minute
- POST /register, /forgot-password, /reset-password/{token},
  /verify/resend, /settings/password: 5/hour
- POST /activities/{id}/ai-feedback: 10/hour

Over the limit the app answers a plain 429. The key is the client
IP from X-Forwarded-For (Fly terminates TLS at the edge, so the
direct peer is always the Fly proxy) - two different forwarded IPs
get two different buckets.
"""

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.auth import get_user_by_email
from app.main import app


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


@pytest.fixture(autouse=True)
def _no_resend_key(monkeypatch):
    """No API key in the test env: sending without a mock raises
    EmailError instead of ever touching the network."""
    monkeypatch.delenv("RESEND_API_KEY", raising=False)


def _register(client, email="alan@test.com", password="password123"):
    resp = client.post("/register", data={"email": email, "password": password},
                       follow_redirects=False)
    assert resp.status_code == 303
    return get_user_by_email(email)


def _login(client, email="alan@test.com", password="password123"):
    resp = client.post("/login", data={"email": email, "password": password},
                       follow_redirects=False)
    assert resp.status_code == 303


def test_login_limited_after_five_attempts(client):
    for _ in range(5):
        resp = client.post("/login", data={"email": "nobody@test.com",
                                           "password": "wrong"},
                           follow_redirects=False)
        assert resp.status_code == 400
    resp = client.post("/login", data={"email": "nobody@test.com",
                                       "password": "wrong"},
                       follow_redirects=False)
    assert resp.status_code == 429
    assert "Rate limit" in resp.text


def test_login_limit_is_per_ip(client):
    headers = {"X-Forwarded-For": "1.2.3.4"}
    for _ in range(5):
        resp = client.post("/login", data={"email": "nobody@test.com",
                                           "password": "wrong"},
                           headers=headers, follow_redirects=False)
        assert resp.status_code == 400
    resp = client.post("/login", data={"email": "nobody@test.com",
                                       "password": "wrong"},
                       headers=headers, follow_redirects=False)
    assert resp.status_code == 429
    # A different IP still has its own full bucket.
    resp = client.post("/login", data={"email": "nobody@test.com",
                                       "password": "wrong"},
                       headers={"X-Forwarded-For": "5.6.7.8"},
                       follow_redirects=False)
    assert resp.status_code == 400


def test_register_limited_after_five(client):
    for i in range(5):
        resp = client.post("/register",
                           data={"email": f"user{i}@test.com",
                                 "password": "password123"},
                           follow_redirects=False)
        assert resp.status_code == 303
    resp = client.post("/register",
                       data={"email": "user5@test.com",
                             "password": "password123"},
                       follow_redirects=False)
    assert resp.status_code == 429


def test_forgot_password_limited_after_five(client):
    for _ in range(5):
        resp = client.post("/forgot-password",
                           data={"email": "alan@test.com"},
                           follow_redirects=False)
        assert resp.status_code == 303
    resp = client.post("/forgot-password",
                       data={"email": "alan@test.com"},
                       follow_redirects=False)
    assert resp.status_code == 429


def test_reset_password_limited_after_five(client):
    for _ in range(5):
        resp = client.post("/reset-password/bad-token",
                           data={"new_password": "password123",
                                 "confirm_password": "password123"},
                           follow_redirects=False)
        assert resp.status_code == 404
    resp = client.post("/reset-password/bad-token",
                       data={"new_password": "password123",
                             "confirm_password": "password123"},
                       follow_redirects=False)
    assert resp.status_code == 429


def test_resend_verification_limited_after_five(client):
    _register(client)
    _login(client)
    for _ in range(5):
        resp = client.post("/verify/resend", follow_redirects=False)
        assert resp.status_code == 303
    resp = client.post("/verify/resend", follow_redirects=False)
    assert resp.status_code == 429


def test_settings_password_limited_after_five(client):
    _register(client)
    _login(client)
    for _ in range(5):
        resp = client.post("/settings/password",
                           data={"current_password": "wrong",
                                 "new_password": "password123",
                                 "confirm_password": "password123"},
                           follow_redirects=False)
        assert resp.status_code == 303
    resp = client.post("/settings/password",
                       data={"current_password": "wrong",
                             "new_password": "password123",
                             "confirm_password": "password123"},
                       follow_redirects=False)
    assert resp.status_code == 429


def test_ai_feedback_limited_after_ten(client):
    """The endpoint that spends money (one OpenAI call per tap) is
    capped at 10/hour per IP. A missing activity still counts: the
    limit runs before the handler, so a bot hammering bad ids is
    braked the same way."""
    _register(client)
    _login(client)
    for _ in range(10):
        resp = client.post("/activities/999999/ai-feedback",
                           follow_redirects=False)
        assert resp.status_code == 404
    resp = client.post("/activities/999999/ai-feedback",
                       follow_redirects=False)
    assert resp.status_code == 429
