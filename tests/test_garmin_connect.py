"""Tests for the Garmin OAuth 2.0 + PKCE connect slice.

This REPLACED the OAuth 1.0a test file on 2026-12-10, when the
Garmin Developer Portal issued OAuth 2.0 credentials (Client ID +
Client Secret) and the old HMAC-SHA1 flow stopped matching. No real
Garmin credentials are used anywhere here: the token endpoint is
mocked with httpx MockTransport, and the client id / secret in these
tests are throwaway values ("test-client-id" / "test-client-secret").
Activity sync is a later slice - this file only covers connect /
callback / disconnect and the Settings states.

COROS lesson applied: the mocks assert the exact request URL, the
Content-Type, and the form-body shape (grant_type, client_id,
client_secret, code, code_verifier, redirect_uri), not just the
method. The full-flow test also verifies the PKCE round-trip: the
code_challenge in the authorize URL is the S256 of the exact
code_verifier the callback later sends to the token endpoint.
"""

import base64
import hashlib
import time
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.auth import get_user_by_email
from app.garmin_oauth import (
    AUTHORIZE_URL,
    TOKEN_URL,
    GarminNotConfigured,
    GarminOAuthError,
    authorization_url,
    code_challenge,
    exchange_code,
    garmin_configured,
    new_code_verifier,
    refresh_access_token,
)
from app.main import app


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


@pytest.fixture
def garmin_env(monkeypatch):
    """Throwaway OAuth 2.0 client credentials for the tests that connect."""
    monkeypatch.setenv("GARMIN_CLIENT_ID", "test-client-id")
    monkeypatch.setenv("GARMIN_CLIENT_SECRET", "test-client-secret")


def _register(client, email="alan@test.com", password="password123"):
    client.post("/register", data={"email": email, "password": "password123"})
    return get_user_by_email(email)


def _mock_oauth(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def _token_response(**overrides):
    """A Garmin token-endpoint body, shaped like the real one."""
    body = {
        "access_token": "acc-token-1",
        "refresh_token": "ref-token-1",
        "expires_in": 86400,
        "token_type": "bearer",
        "scope": "PARTNER_WRITE PARTNER_READ CONNECT_READ CONNECT_WRITE",
        "jti": "jti-1",
        "refresh_token_expires_in": 7775998,
    }
    body.update(overrides)
    return body


def _garmin_token_handler(captured):
    """Fake Garmin token endpoint. Asserts the exact URL, the
    form-encoded Content-Type, and the body shape on every call."""
    def handler(request):
        assert str(request.url) == TOKEN_URL
        assert request.method == "POST"
        assert request.headers.get("Content-Type") == (
            "application/x-www-form-urlencoded")
        body = parse_qs(request.content.decode("utf-8"))
        flat = {k: v[0] for k, v in body.items()}
        assert flat["client_id"] == "test-client-id"
        assert flat["client_secret"] == "test-client-secret"
        captured.update(flat)
        if flat.get("grant_type") == "authorization_code":
            assert flat["code"] == "auth-code-1"
            assert flat["redirect_uri"] == "http://testserver/garmin/callback"
            assert flat["code_verifier"]  # length/charset covered by
            # test_code_verifier_length_and_charset and the full-flow test
            return httpx.Response(200, json=_token_response())
        if flat.get("grant_type") == "refresh_token":
            assert flat["refresh_token"] == "ref-token-1"
            return httpx.Response(200, json=_token_response(
                access_token="acc-token-2", refresh_token="ref-token-2"))
        raise AssertionError(
            f"unexpected grant_type: {flat.get('grant_type')}")
    return handler


def _patch_garmin_http(monkeypatch, captured):
    """Route-level patch: the main.py callback calls the real
    exchange code, but against the fake Garmin server above."""
    http = _mock_oauth(_garmin_token_handler(captured))
    monkeypatch.setattr(
        "app.main.garmin_exchange_code",
        lambda code, redirect_uri, verifier: exchange_code(
            code, redirect_uri, verifier, http_client=http))
    monkeypatch.setattr(
        "app.main.garmin_fetch_user_id",
        lambda access_token: "garmin-user-1")


# ---------------------------------------------------------------------------
# PKCE (RFC 7636, S256)
# ---------------------------------------------------------------------------

def test_code_verifier_length_and_charset():
    verifier = new_code_verifier()
    assert 43 <= len(verifier) <= 128
    assert all(c.isalnum() or c in "-._~" for c in verifier)


def test_code_challenge_is_base64url_sha256():
    """Recompute the challenge from scratch in the test and compare."""
    verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
    expected = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode("ascii")).digest()
    ).rstrip(b"=").decode("ascii")
    assert code_challenge(verifier) == expected
    assert "=" not in code_challenge(verifier)


def test_authorization_url_points_at_garmin_oauth2confirm():
    url = authorization_url(
        "test-client-id", "http://testserver/garmin/callback",
        "state-1", "challenge-1")
    assert url.startswith("https://connect.garmin.com/oauth2Confirm?")
    qs = parse_qs(urlparse(url).query)
    assert qs["response_type"] == ["code"]
    assert qs["client_id"] == ["test-client-id"]
    assert qs["redirect_uri"] == ["http://testserver/garmin/callback"]
    assert qs["state"] == ["state-1"]
    assert qs["code_challenge"] == ["challenge-1"]
    assert qs["code_challenge_method"] == ["S256"]


def test_authorization_url_sends_no_scope():
    """Garmin's scope is a default API scope and cannot be modified,
    so the authorize URL must not carry a scope parameter."""
    url = authorization_url(
        "test-client-id", "http://testserver/garmin/callback",
        "state-1", "challenge-1")
    assert "scope" not in parse_qs(urlparse(url).query)


# ---------------------------------------------------------------------------
# Token endpoint calls (mocked Garmin, exact URL + body asserted)
# ---------------------------------------------------------------------------

def test_exchange_code_posts_form_to_exact_token_url(garmin_env):
    captured = {}
    tokens = exchange_code(
        "auth-code-1", "http://testserver/garmin/callback", "verifier-1",
        http_client=_mock_oauth(_garmin_token_handler(captured)))
    assert captured["grant_type"] == "authorization_code"
    assert captured["code"] == "auth-code-1"
    assert captured["code_verifier"] == "verifier-1"
    assert captured["redirect_uri"] == "http://testserver/garmin/callback"
    assert tokens["access_token"] == "acc-token-1"
    assert tokens["refresh_token"] == "ref-token-1"


def test_exchange_code_returns_buffered_expiry(garmin_env):
    """expires_at is now + expires_in minus Garmin's recommended
    600-second buffer, so a refresh is never attempted against an
    already-dead token."""
    before = int(time.time())
    tokens = exchange_code(
        "auth-code-1", "http://testserver/garmin/callback", "verifier-1",
        http_client=_mock_oauth(_garmin_token_handler({})))
    after = int(time.time())
    assert before + 86400 - 600 - 1 <= tokens["expires_at"] <= after + 86400 - 600 + 1


def test_exchange_code_error_raises(garmin_env):
    def handler(request):
        return httpx.Response(
            400, json={"error": "invalid_grant",
                       "error_description": "Invalid authorization code"})
    with pytest.raises(GarminOAuthError, match="Invalid authorization code"):
        exchange_code("bad-code", "http://testserver/garmin/callback",
                      "verifier-1", http_client=_mock_oauth(handler))


def test_exchange_code_without_access_token_raises(garmin_env):
    def handler(request):
        return httpx.Response(200, json={"token_type": "bearer"})
    with pytest.raises(GarminOAuthError):
        exchange_code("auth-code-1", "http://testserver/garmin/callback",
                      "verifier-1", http_client=_mock_oauth(handler))


def test_exchange_code_missing_expires_in_defaults_to_a_day(garmin_env):
    def handler(request):
        body = _token_response()
        del body["expires_in"]
        return httpx.Response(200, json=body)
    before = int(time.time())
    tokens = exchange_code(
        "auth-code-1", "http://testserver/garmin/callback", "verifier-1",
        http_client=_mock_oauth(handler))
    assert before + 86400 - 600 - 1 <= tokens["expires_at"]


def test_refresh_access_token_posts_refresh_grant(garmin_env):
    captured = {}
    tokens = refresh_access_token(
        "ref-token-1",
        http_client=_mock_oauth(_garmin_token_handler(captured)))
    assert captured["grant_type"] == "refresh_token"
    assert captured["refresh_token"] == "ref-token-1"
    assert tokens["access_token"] == "acc-token-2"
    assert tokens["refresh_token"] == "ref-token-2"


def test_refresh_access_token_keeps_old_refresh_token_when_omitted(garmin_env):
    def handler(request):
        body = _token_response()
        del body["refresh_token"]
        return httpx.Response(200, json=body)
    tokens = refresh_access_token(
        "ref-token-1", http_client=_mock_oauth(handler))
    assert tokens["refresh_token"] == "ref-token-1"


# ---------------------------------------------------------------------------
# Missing credentials
# ---------------------------------------------------------------------------

def test_garmin_not_configured_without_env(monkeypatch):
    monkeypatch.delenv("GARMIN_CLIENT_ID", raising=False)
    monkeypatch.delenv("GARMIN_CLIENT_SECRET", raising=False)
    assert garmin_configured() is False
    with pytest.raises(GarminNotConfigured):
        exchange_code("auth-code-1", "http://testserver/garmin/callback",
                      "verifier-1",
                      http_client=_mock_oauth(_garmin_token_handler({})))


def test_garmin_not_configured_when_only_id_set(monkeypatch):
    monkeypatch.setenv("GARMIN_CLIENT_ID", "test-client-id")
    monkeypatch.delenv("GARMIN_CLIENT_SECRET", raising=False)
    assert garmin_configured() is False


# ---------------------------------------------------------------------------
# Token storage (same per-user pattern as COROS)
# ---------------------------------------------------------------------------

def test_migration_creates_garmin_connections_table(tmp_path):
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    conn = db.get_connection()
    cols = [r[1] for r in conn.execute(
        "PRAGMA table_info(garmin_connections)").fetchall()]
    conn.close()
    assert "access_token" in cols
    assert "refresh_token" in cols
    assert "expires_at" in cols


def test_migration_adds_columns_to_oauth1_table(tmp_path):
    """A database created by the old OAuth 1.0a slice gains the new
    columns on init, and the old row still reads back (refresh token
    and expiry as None)."""
    db.DB_PATH = tmp_path / "test.db"
    conn = db.get_connection()
    conn.execute("""
        CREATE TABLE garmin_connections (
          user_id INTEGER PRIMARY KEY,
          access_token TEXT NOT NULL,
          access_token_secret TEXT NOT NULL,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP,
          updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute(
        "INSERT INTO garmin_connections"
        " (user_id, access_token, access_token_secret)"
        " VALUES (1, 'acc-1', 'sec-1')")
    conn.commit()
    conn.close()
    db.init_db()
    conn = db.get_connection()
    cols = [r[1] for r in conn.execute(
        "PRAGMA table_info(garmin_connections)").fetchall()]
    conn.close()
    assert "refresh_token" in cols
    assert "expires_at" in cols
    saved = db.get_garmin_connection(1)
    assert saved["access_token"] == "acc-1"
    assert saved["refresh_token"] is None
    assert saved["expires_at"] is None


def test_save_get_delete_garmin_connection(client):
    user = _register(client)
    assert db.get_garmin_connection(user["id"]) is None
    db.save_garmin_connection(user["id"], "acc-1", "ref-1", 1700000000)
    saved = db.get_garmin_connection(user["id"])
    assert saved["access_token"] == "acc-1"
    assert saved["refresh_token"] == "ref-1"
    assert saved["expires_at"] == 1700000000
    # Per user: another user's connection is not visible here.
    assert db.get_garmin_connection(user["id"] + 99) is None
    db.delete_garmin_connection(user["id"])
    assert db.get_garmin_connection(user["id"]) is None


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

def test_settings_shows_connect_garmin_when_not_connected(client):
    _register(client)
    r = client.get("/settings")
    assert r.status_code == 200
    assert "Connect Garmin" in r.text
    assert "Connected to your Garmin account" not in r.text


def test_connect_redirects_to_garmin_oauth2confirm(client, garmin_env):
    _register(client)
    r = client.get("/garmin/connect", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"].startswith(
        "https://connect.garmin.com/oauth2Confirm?")
    qs = parse_qs(urlparse(r.headers["location"]).query)
    assert qs["response_type"] == ["code"]
    assert qs["client_id"] == ["test-client-id"]
    assert qs["redirect_uri"] == ["http://testserver/garmin/callback"]
    assert qs["code_challenge_method"] == ["S256"]
    assert qs["state"] and qs["code_challenge"]


def test_full_flow_callback_stores_tokens_and_shows_connected(
        client, monkeypatch, garmin_env):
    _register(client)
    captured = {}
    _patch_garmin_http(monkeypatch, captured)
    r = client.get("/garmin/connect", follow_redirects=False)
    qs = parse_qs(urlparse(r.headers["location"]).query)
    state = qs["state"][0]
    challenge = qs["code_challenge"][0]
    r = client.get(
        f"/garmin/callback?code=auth-code-1&state={state}",
        follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/settings"
    # PKCE round-trip: the challenge in the authorize URL is the S256
    # of the exact verifier the callback sent to the token endpoint.
    assert code_challenge(captured["code_verifier"]) == challenge
    assert 43 <= len(captured["code_verifier"]) <= 128
    user_id = get_user_by_email("alan@test.com")["id"]
    saved = db.get_garmin_connection(user_id)
    assert saved is not None
    assert saved["access_token"] == "acc-token-1"
    assert saved["refresh_token"] == "ref-token-1"
    assert saved["expires_at"] is not None
    r = client.get("/settings")
    assert "Connected to your Garmin account" in r.text
    assert "Connect Garmin" not in r.text
    assert "Garmin connected." in r.text


def test_callback_rejects_wrong_state(client, monkeypatch, garmin_env):
    _register(client)
    captured = {}
    _patch_garmin_http(monkeypatch, captured)
    client.get("/garmin/connect", follow_redirects=False)
    r = client.get(
        "/garmin/callback?code=auth-code-1&state=someone-elses-state",
        follow_redirects=False)
    assert r.status_code == 303
    assert captured == {}  # the token endpoint was never called
    user_id = get_user_by_email("alan@test.com")["id"]
    assert db.get_garmin_connection(user_id) is None
    r = client.get("/settings")
    assert "bad or expired sign-in attempt" in r.text
    assert "Connect Garmin" in r.text


def test_callback_handles_denial_gracefully(client, monkeypatch, garmin_env):
    """User says no on Garmin's page: an error param, no code, no
    crash, a plain message in Settings and no stored tokens."""
    _register(client)
    captured = {}
    _patch_garmin_http(monkeypatch, captured)
    client.get("/garmin/connect", follow_redirects=False)
    r = client.get("/garmin/callback?error=access_denied",
                   follow_redirects=False)
    assert r.status_code == 303
    assert captured == {}
    user_id = get_user_by_email("alan@test.com")["id"]
    assert db.get_garmin_connection(user_id) is None
    r = client.get("/settings")
    assert r.status_code == 200
    assert "did not authorize" in r.text
    assert "Connect Garmin" in r.text


def test_callback_without_code_shows_error(client, monkeypatch, garmin_env):
    _register(client)
    captured = {}
    _patch_garmin_http(monkeypatch, captured)
    r = client.get("/garmin/connect", follow_redirects=False)
    state = parse_qs(urlparse(r.headers["location"]).query)["state"][0]
    r = client.get(f"/garmin/callback?state={state}", follow_redirects=False)
    assert r.status_code == 303
    assert captured == {}
    user_id = get_user_by_email("alan@test.com")["id"]
    assert db.get_garmin_connection(user_id) is None
    r = client.get("/settings")
    assert "did not authorize" in r.text


def test_disconnect_removes_tokens_and_restores_button(client):
    user = _register(client)
    db.save_garmin_connection(user["id"], "acc-1", "ref-1", 1700000000)
    r = client.get("/settings")
    assert "Connected to your Garmin account" in r.text
    r = client.post("/garmin/disconnect", follow_redirects=False)
    assert r.status_code == 303
    assert db.get_garmin_connection(user["id"]) is None
    r = client.get("/settings")
    assert "Connect Garmin" in r.text
    assert "Connected to your Garmin account" not in r.text
    assert "Garmin disconnected." in r.text


def test_connect_without_credentials_shows_clear_error(client, monkeypatch):
    monkeypatch.delenv("GARMIN_CLIENT_ID", raising=False)
    monkeypatch.delenv("GARMIN_CLIENT_SECRET", raising=False)
    _register(client)
    r = client.get("/garmin/connect", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/settings"
    r = client.get("/settings")
    assert r.status_code == 200
    assert "Garmin is not set up yet" in r.text
    assert "GARMIN_CLIENT_ID" in r.text


def test_connect_requires_login(client):
    r = client.get("/garmin/connect", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/login"


def test_callback_requires_login(client):
    r = client.get(
        "/garmin/callback?code=x&state=y",
        follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/login"


def test_connected_state_is_per_user(client, monkeypatch, garmin_env):
    _register(client, email="alan@test.com")
    captured = {}
    _patch_garmin_http(monkeypatch, captured)
    r = client.get("/garmin/connect", follow_redirects=False)
    state = parse_qs(urlparse(r.headers["location"]).query)["state"][0]
    client.get(
        f"/garmin/callback?code=auth-code-1&state={state}",
        follow_redirects=False)
    other = TestClient(app)
    _register(other, email="adyn@test.com")
    r = other.get("/settings")
    assert "Connect Garmin" in r.text
    assert "Connected to your Garmin account" not in r.text
