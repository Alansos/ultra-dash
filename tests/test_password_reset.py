"""Tests for slice 29: password reset + email verification.

No real sending anywhere: the HTTP call is mocked with httpx
MockTransport, and the API key is a fake. The register route sends
a verification email best-effort - with no key configured it fails
silently and registration still succeeds.
"""

import json

import httpx
import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.auth import get_user_by_email, get_user_by_id
from app.main import app
from app.weekly_email import (EmailError, send_password_reset_email,
                              send_verification_email)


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
    client.post("/register", data={"email": email, "password": password})
    return get_user_by_email(email)


def _mock_resend(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def _fake_sender(calls, purpose, ttl_seconds=3600):
    """A stand-in for app.main's send_*_email: issues a real token
    and records the user id, without sending anything."""
    def _send(user_id, base_url, api_key=None, http_client=None):
        calls.append(user_id)
        return db.issue_email_token(user_id, purpose, ttl_seconds)
    return _send


def _expire_token(token):
    conn = db.get_connection()
    conn.execute(
        "UPDATE email_tokens SET expires_at = ? WHERE token = ?",
        ("2000-01-01T00:00:00+00:00", token))
    conn.commit()
    conn.close()


# ---------------------------------------------------------------------------
# Sending (mocked HTTP)
# ---------------------------------------------------------------------------

def test_send_password_reset_email_posts_to_resend(client):
    user = _register(client)
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["headers"] = dict(request.headers)
        seen["json"] = request.read().decode()
        return httpx.Response(200, json={"id": "msg-1"})

    link = send_password_reset_email(
        user["id"], "http://testserver/", api_key="re_test_key",
        http_client=_mock_resend(handler))
    assert seen["url"] == "https://api.resend.com/emails"
    assert seen["headers"]["authorization"] == "Bearer re_test_key"
    payload = json.loads(seen["json"])
    assert payload["to"] == ["alan@test.com"]
    assert "Reset your Ultra Dash password" in payload["subject"]
    assert "/reset-password/" in payload["text"]
    assert link in payload["text"]
    assert db.get_email_token_for_user(user["id"], "reset") in link


def test_send_verification_email_posts_to_resend(client):
    user = _register(client)
    seen = {}

    def handler(request):
        seen["json"] = request.read().decode()
        return httpx.Response(200, json={"id": "msg-1"})

    link = send_verification_email(
        user["id"], "http://testserver/", api_key="re_test_key",
        http_client=_mock_resend(handler))
    payload = json.loads(seen["json"])
    assert payload["to"] == ["alan@test.com"]
    assert "Verify your Ultra Dash email" in payload["subject"]
    assert "/verify/" in payload["text"]
    assert link in payload["text"]
    assert db.get_email_token_for_user(user["id"], "verify") in link


def test_send_password_reset_email_missing_key(client):
    user = _register(client)
    with pytest.raises(EmailError, match="RESEND_API_KEY"):
        send_password_reset_email(user["id"], "http://testserver/")


def test_send_verification_email_unknown_user(client):
    with pytest.raises(EmailError, match="User not found"):
        send_verification_email(999, "http://testserver/",
                                api_key="re_test_key")


# ---------------------------------------------------------------------------
# Forgot-password request: same reply either way
# ---------------------------------------------------------------------------

def test_forgot_password_page_renders(client):
    r = client.get("/forgot-password")
    assert r.status_code == 200
    assert "Reset your password" in r.text


def test_forgot_password_unknown_email_same_response(client, monkeypatch):
    calls = []
    monkeypatch.setattr(
        "app.main.send_password_reset_email",
        _fake_sender(calls, "reset"))
    unknown = client.post("/forgot-password",
                          data={"email": "nobody@test.com"})
    assert "If an account exists for that email" in unknown.text
    assert calls == []

    user = _register(client)
    known = client.post("/forgot-password",
                        data={"email": "alan@test.com"})
    assert "If an account exists for that email" in known.text
    assert calls == [user["id"]]
    assert db.get_email_token_for_user(user["id"], "reset") is not None


def test_forgot_password_new_request_replaces_old_token(client, monkeypatch):
    user = _register(client)
    calls = []
    monkeypatch.setattr(
        "app.main.send_password_reset_email",
        _fake_sender(calls, "reset"))
    client.post("/forgot-password", data={"email": "alan@test.com"})
    first = db.get_email_token_for_user(user["id"], "reset")
    client.post("/forgot-password", data={"email": "alan@test.com"})
    second = db.get_email_token_for_user(user["id"], "reset")
    assert first != second
    assert len(calls) == 2


# ---------------------------------------------------------------------------
# Reset with a token
# ---------------------------------------------------------------------------

def test_reset_page_shows_form_for_valid_token(client):
    user = _register(client)
    token = db.issue_email_token(user["id"], "reset", 3600)
    r = client.get(f"/reset-password/{token}")
    assert r.status_code == 200
    assert 'name="new_password"' in r.text


def test_reset_with_valid_token(client, monkeypatch):
    user = _register(client)
    calls = []
    monkeypatch.setattr(
        "app.main.send_password_reset_email",
        _fake_sender(calls, "reset"))
    client.post("/forgot-password", data={"email": "alan@test.com"})
    token = db.get_email_token_for_user(user["id"], "reset")
    assert token is not None
    r = client.post(f"/reset-password/{token}",
                    data={"new_password": "newpassword123",
                          "confirm_password": "newpassword123"})
    assert "Password reset. You are logged in." in r.text
    assert db.get_email_token_for_user(user["id"], "reset") is None
    anon = TestClient(app)
    assert anon.post("/login", data={"email": "alan@test.com",
                                     "password": "password123"}).status_code == 400
    logged_in = anon.post("/login", data={"email": "alan@test.com",
                                         "password": "newpassword123"})
    assert logged_in.status_code == 200


def test_reset_with_expired_token(client):
    user = _register(client)
    token = db.issue_email_token(user["id"], "reset", 3600)
    _expire_token(token)
    r = client.get(f"/reset-password/{token}")
    assert "invalid or has expired" in r.text
    assert 'name="new_password"' not in r.text
    r = client.post(f"/reset-password/{token}",
                    data={"new_password": "newpassword123",
                          "confirm_password": "newpassword123"})
    assert "invalid or has expired" in r.text
    anon = TestClient(app)
    assert anon.post("/login", data={"email": "alan@test.com",
                                     "password": "password123"}).status_code == 200


def test_reset_with_used_token(client):
    user = _register(client)
    token = db.issue_email_token(user["id"], "reset", 3600)
    r = client.post(f"/reset-password/{token}",
                    data={"new_password": "newpassword123",
                          "confirm_password": "newpassword123"})
    assert "Password reset. You are logged in." in r.text
    r = client.get(f"/reset-password/{token}")
    assert "invalid or has expired" in r.text
    r = client.post(f"/reset-password/{token}",
                    data={"new_password": "anotherpassword123",
                          "confirm_password": "anotherpassword123"})
    assert "invalid or has expired" in r.text


def test_reset_mismatch_keeps_token(client):
    user = _register(client)
    token = db.issue_email_token(user["id"], "reset", 3600)
    r = client.post(f"/reset-password/{token}",
                    data={"new_password": "newpassword123",
                          "confirm_password": "differentpassword"})
    assert "New passwords do not match." in r.text
    assert 'name="new_password"' in r.text
    r = client.post(f"/reset-password/{token}",
                    data={"new_password": "newpassword123",
                          "confirm_password": "newpassword123"})
    assert "Password reset. You are logged in." in r.text


def test_reset_empty_password_keeps_token(client):
    user = _register(client)
    token = db.issue_email_token(user["id"], "reset", 3600)
    r = client.post(f"/reset-password/{token}",
                    data={"new_password": "", "confirm_password": ""})
    assert "New password cannot be empty." in r.text
    assert db.get_email_token_for_user(user["id"], "reset") == token


# ---------------------------------------------------------------------------
# Registration + verification
# ---------------------------------------------------------------------------

def test_register_sends_verification_email(client, monkeypatch):
    calls = []
    monkeypatch.setattr(
        "app.main.send_verification_email",
        _fake_sender(calls, "verify", ttl_seconds=24 * 3600))
    user = _register(client)
    assert calls == [user["id"]]
    assert db.get_email_token_for_user(user["id"], "verify") is not None


def test_register_still_succeeds_when_email_unconfigured(client):
    """No API key: the verification send fails silently and the
    account is still created and logged in."""
    r = client.post("/register", data={"email": "alan@test.com",
                                       "password": "password123"})
    assert r.status_code == 200
    assert get_user_by_email("alan@test.com") is not None
    assert "Verify your email" in r.text


def test_unverified_user_can_still_log_in(client):
    _register(client)
    client.get("/logout")
    r = client.post("/login", data={"email": "alan@test.com",
                                    "password": "password123"})
    assert r.status_code == 200
    assert "Verify your email" in r.text
    assert "Resend verification email" in r.text


def test_verify_link_marks_verified(client):
    user = _register(client)
    token = db.issue_email_token(user["id"], "verify", 24 * 3600)
    r = client.get(f"/verify/{token}")
    assert "Email verified" in r.text
    assert get_user_by_id(user["id"])["email_verified"] == 1
    assert db.get_email_token_for_user(user["id"], "verify") is None
    r = client.get("/")
    assert "Verify your email" not in r.text


def test_verify_expired_token(client):
    user = _register(client)
    token = db.issue_email_token(user["id"], "verify", 24 * 3600)
    _expire_token(token)
    r = client.get(f"/verify/{token}")
    assert "invalid or has expired" in r.text
    assert get_user_by_id(user["id"])["email_verified"] == 0


def test_verify_used_token(client):
    user = _register(client)
    token = db.issue_email_token(user["id"], "verify", 24 * 3600)
    assert "Email verified" in client.get(f"/verify/{token}").text
    r = client.get(f"/verify/{token}")
    assert "invalid or has expired" in r.text


def test_verify_resend(client, monkeypatch):
    _register(client)
    calls = []
    monkeypatch.setattr(
        "app.main.send_verification_email",
        _fake_sender(calls, "verify", ttl_seconds=24 * 3600))
    r = client.post("/verify/resend")
    assert "Verification email sent" in r.text
    assert len(calls) == 1


def test_verify_resend_requires_login(client):
    anon = TestClient(app)
    r = anon.post("/verify/resend", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/login"


def test_login_page_links_forgot_password(client):
    r = client.get("/login")
    assert "Forgot password?" in r.text
    assert 'href="/forgot-password"' in r.text