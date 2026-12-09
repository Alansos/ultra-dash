"""Tests for Google OAuth 2.0 sign-in.

A Google sign-in either links the Google account to the matching
email account or creates a new account for it (Google has already
verified the email; the new account gets a random password nobody
knows). The Google token exchange is mocked at app.main - these
tests never call Google.
"""

from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.auth import get_user_by_email
from app.google_oauth import (GoogleOAuthError, authorization_url,
                              exchange_code)
from app.main import app
from test_coros_sync import _register, _user_id


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _google_env(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "google-client-id")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "google-client-secret")


def _start_google_login(client):
    """GET /auth/google/login and return the state token it stored."""
    r = client.get("/auth/google/login", follow_redirects=False)
    assert r.status_code == 303
    query = parse_qs(urlparse(r.headers["location"]).query)
    return query["state"][0]


def _callback(client, monkeypatch, state, profile=None, error=None):
    """Run the callback with a mocked token exchange."""
    if error is not None:
        monkeypatch.setattr(
            "app.main.exchange_google_code",
            lambda *a, **k: (_ for _ in ()).throw(GoogleOAuthError(error)))
    else:
        monkeypatch.setattr("app.main.exchange_google_code",
                            lambda *a, **k: profile)
    return client.get(
        f"/auth/google/callback?code=code-1&state={state}",
        follow_redirects=False)


# ---------------------------------------------------------------------------
# The login redirect
# ---------------------------------------------------------------------------

def test_login_redirects_to_google(client, monkeypatch):
    _google_env(monkeypatch)
    r = client.get("/auth/google/login", follow_redirects=False)
    assert r.status_code == 303
    parts = urlparse(r.headers["location"])
    assert parts.netloc == "accounts.google.com"
    assert parts.path == "/o/oauth2/v2/auth"
    query = parse_qs(parts.query)
    assert query["client_id"] == ["google-client-id"]
    assert query["redirect_uri"] == ["http://testserver/auth/google/callback"]
    assert query["scope"] == ["openid email"]
    assert query["response_type"] == ["code"]
    assert query["state"][0]


def test_login_without_keys_shows_plain_message(client, monkeypatch):
    monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_CLIENT_SECRET", raising=False)
    r = client.get("/auth/google/login", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/login"
    r = client.get("/login")
    assert "Google sign-in is not set up yet" in r.text


def test_authorization_url_has_what_google_needs():
    url = authorization_url("cid", "http://x/auth/google/callback", "st-1")
    query = parse_qs(urlparse(url).query)
    assert query["client_id"] == ["cid"]
    assert query["redirect_uri"] == ["http://x/auth/google/callback"]
    assert query["scope"] == ["openid email"]
    assert query["state"] == ["st-1"]


# ---------------------------------------------------------------------------
# The callback: create / link / reject
# ---------------------------------------------------------------------------

def test_callback_creates_new_account(client, monkeypatch):
    _google_env(monkeypatch)
    state = _start_google_login(client)
    r = _callback(client, monkeypatch, state, profile={
        "sub": "google-1", "email": "new@test.com", "email_verified": True})
    assert r.status_code == 303
    assert r.headers["location"] == "/"
    user = get_user_by_email("new@test.com")
    assert user is not None
    assert user["google_id"] == "google-1"
    assert user["email_verified"] == 1
    r = client.get("/")
    assert r.status_code == 200


def test_callback_links_existing_account(client, monkeypatch):
    _google_env(monkeypatch)
    _register(client)
    user_id = _user_id(client)
    state = _start_google_login(client)
    r = _callback(client, monkeypatch, state, profile={
        "sub": "google-1", "email": "alan@test.com", "email_verified": True})
    assert r.status_code == 303
    assert r.headers["location"] == "/"
    user = get_user_by_email("alan@test.com")
    assert user["id"] == user_id
    assert user["google_id"] == "google-1"


def test_callback_finds_account_by_google_id_not_email(
        client, monkeypatch):
    _google_env(monkeypatch)
    _register(client)
    user_id = _user_id(client)
    state = _start_google_login(client)
    _callback(client, monkeypatch, state, profile={
        "sub": "google-1", "email": "alan@test.com", "email_verified": True})
    # The same Google account, now reporting a different email
    # (email changed at Google): it still finds the same user.
    state = _start_google_login(client)
    r = _callback(client, monkeypatch, state, profile={
        "sub": "google-1", "email": "renamed@test.com",
        "email_verified": True})
    assert r.status_code == 303
    assert r.headers["location"] == "/"
    assert get_user_by_email("renamed@test.com") is None
    user = get_user_by_email("alan@test.com")
    assert user["id"] == user_id
    assert user["google_id"] == "google-1"


def test_callback_bad_code_shows_plain_message(client, monkeypatch):
    _google_env(monkeypatch)
    state = _start_google_login(client)
    r = _callback(client, monkeypatch, state,
                  error="Google refused the sign-in code (HTTP 400).")
    assert r.status_code == 303
    assert r.headers["location"] == "/login"
    r = client.get("/login")
    assert "Google sign-in failed" in r.text
    assert get_user_by_email("new@test.com") is None
    r = client.get("/settings", follow_redirects=False)
    assert r.status_code == 303  # still logged out


def test_callback_wrong_state_rejected(client, monkeypatch):
    _google_env(monkeypatch)
    _start_google_login(client)
    r = _callback(client, monkeypatch, "bogus-state", profile={
        "sub": "google-1", "email": "new@test.com", "email_verified": True})
    assert r.status_code == 303
    assert r.headers["location"] == "/login"
    r = client.get("/login")
    assert "bad or expired sign-in attempt" in r.text
    assert get_user_by_email("new@test.com") is None


def test_callback_google_error_param(client, monkeypatch):
    _google_env(monkeypatch)
    state = _start_google_login(client)
    r = client.get(
        f"/auth/google/callback?error=access_denied&state={state}",
        follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/login"
    r = client.get("/login")
    assert "did not complete" in r.text


# ---------------------------------------------------------------------------
# Settings card + disconnect
# ---------------------------------------------------------------------------

def test_settings_shows_google_card_and_disconnect_clears_link(
        client, monkeypatch):
    _google_env(monkeypatch)
    _register(client)
    r = client.get("/settings")
    assert "Google sign-in" in r.text
    assert "Continue with Google" in r.text
    state = _start_google_login(client)
    _callback(client, monkeypatch, state, profile={
        "sub": "google-1", "email": "alan@test.com", "email_verified": True})
    r = client.get("/settings")
    assert "Signed in with Google." in r.text
    r = client.post("/google/disconnect", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/settings"
    user = get_user_by_email("alan@test.com")
    assert user["google_id"] is None
    r = client.get("/settings")
    assert "Google disconnected" in r.text
    assert "Continue with Google" in r.text


def test_login_and_register_pages_show_google_button(client):
    r = client.get("/login")
    assert "Continue with Google" in r.text
    assert 'href="/auth/google/login"' in r.text
    r = client.get("/register")
    assert "Continue with Google" in r.text
    assert 'href="/auth/google/login"' in r.text


# ---------------------------------------------------------------------------
# exchange_code against a fake HTTP client (unit level)
# ---------------------------------------------------------------------------

class _FakeResponse:
    def __init__(self, status_code, body):
        self.status_code = status_code
        self._body = body

    def json(self):
        return self._body


class _FakeClient:
    def __init__(self, token_status=200, info_status=200,
                 info=None):
        self._token_status = token_status
        self._info_status = info_status
        self._info = info or {"sub": "google-1", "email": "x@test.com",
                              "email_verified": True}

    def post(self, url, data=None):
        assert "oauth2.googleapis.com/token" in url
        assert data["grant_type"] == "authorization_code"
        return _FakeResponse(self._token_status,
                             {"access_token": "at-1"})

    def get(self, url, headers=None):
        assert "openidconnect.googleapis.com" in url
        assert headers["Authorization"] == "Bearer at-1"
        return _FakeResponse(self._info_status, self._info)


def test_exchange_code_returns_profile():
    profile = exchange_code("cid", "csec", "code-1",
                            "http://x/auth/google/callback",
                            http_client=_FakeClient())
    assert profile == {"sub": "google-1", "email": "x@test.com",
                       "email_verified": True}


def test_exchange_code_rejects_bad_token_response():
    with pytest.raises(GoogleOAuthError):
        exchange_code("cid", "csec", "code-1",
                      "http://x/auth/google/callback",
                      http_client=_FakeClient(token_status=400))


def test_exchange_code_rejects_profile_without_email():
    with pytest.raises(GoogleOAuthError):
        exchange_code("cid", "csec", "code-1",
                      "http://x/auth/google/callback",
                      http_client=_FakeClient(info={"sub": "google-1"}))
