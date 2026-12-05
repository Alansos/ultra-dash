"""Tests for the Garmin OAuth 1.0a connect slice.

No real Garmin credentials are used anywhere here: the OAuth
endpoints are mocked with httpx MockTransport, and the consumer key /
secret in these tests are throwaway values ("test-key" /
"test-secret"). Activity sync is a later slice - this file only
covers connect / callback / disconnect and the Settings states.

COROS lesson applied: the mocks assert the exact request URL and the
Authorization header shape (HMAC-SHA1), not just the method.
"""

import base64
import hashlib
import hmac
from urllib.parse import parse_qs, quote, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.auth import get_user_by_email
from app.garmin_oauth import (
    ACCESS_TOKEN_URL,
    AUTHORIZE_URL,
    REQUEST_TOKEN_URL,
    GarminNotConfigured,
    GarminOAuthError,
    authorization_url,
    exchange_access_token,
    garmin_configured,
    request_token,
    signed_params,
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
    """Throwaway consumer credentials for the tests that connect."""
    monkeypatch.setenv("GARMIN_CONSUMER_KEY", "test-key")
    monkeypatch.setenv("GARMIN_CONSUMER_SECRET", "test-secret")


def _register(client, email="alan@test.com", password="password123"):
    client.post("/register", data={"email": email, "password": "password123"})
    return get_user_by_email(email)


def _mock_oauth(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def _garmin_handler(request):
    """Fake Garmin OAuth server. Asserts the exact URL and the
    HMAC-SHA1 Authorization header on every call."""
    auth = request.headers.get("Authorization", "")
    assert auth.startswith("OAuth ")
    assert 'oauth_signature_method="HMAC-SHA1"' in auth
    assert 'oauth_consumer_key="test-key"' in auth
    assert "oauth_signature=" in auth
    url = str(request.url)
    if url == REQUEST_TOKEN_URL:
        assert request.method == "POST"
        assert 'oauth_callback=' in auth
        return httpx.Response(
            200, text="oauth_token=req-token-1&oauth_token_secret=req-secret-1")
    if url == ACCESS_TOKEN_URL:
        assert request.method == "POST"
        assert 'oauth_token="req-token-1"' in auth
        assert 'oauth_verifier="verifier-1"' in auth
        return httpx.Response(
            200, text="oauth_token=acc-token-1&oauth_token_secret=acc-secret-1")
    raise AssertionError(f"unexpected Garmin request: {request.method} {url}")


def _patch_garmin_http(monkeypatch):
    """Route-level patch: the main.py imports call the real signing
    code, but against the fake Garmin server above."""
    http = _mock_oauth(_garmin_handler)
    monkeypatch.setattr(
        "app.main.garmin_request_token",
        lambda callback_url: request_token(callback_url, http_client=http))
    monkeypatch.setattr(
        "app.main.exchange_access_token",
        lambda *args: exchange_access_token(*args, http_client=http))


# ---------------------------------------------------------------------------
# Signing (RFC 5849, HMAC-SHA1)
# ---------------------------------------------------------------------------

def test_signature_is_hmac_sha1():
    """Recompute the signature from scratch in the test and compare:
    the base string is METHOD & encoded URL & encoded sorted params,
    signed with consumer_secret + "&" as the HMAC-SHA1 key."""
    params = signed_params(
        "POST", REQUEST_TOKEN_URL, "test-key", "test-secret",
        extra={"oauth_callback": "http://testserver/garmin/callback"},
        nonce="fixed-nonce", timestamp=1700000000)
    assert params["oauth_signature_method"] == "HMAC-SHA1"
    raw = {
        "oauth_consumer_key": "test-key",
        "oauth_nonce": "fixed-nonce",
        "oauth_signature_method": "HMAC-SHA1",
        "oauth_timestamp": "1700000000",
        "oauth_version": "1.0",
        "oauth_callback": "http://testserver/garmin/callback",
    }
    normalized = "&".join(
        quote(k, safe="~") + "=" + quote(v, safe="~")
        for k, v in sorted(raw.items()))
    base_string = ("POST&" + quote(REQUEST_TOKEN_URL, safe="~") + "&"
                   + quote(normalized, safe="~"))
    expected = base64.b64encode(hmac.new(
        b"test-secret&", base_string.encode("ascii"),
        hashlib.sha1).digest()).decode("ascii")
    assert params["oauth_signature"] == expected


def test_authorization_url_points_at_garmin_oauth_confirm():
    url = authorization_url("req-token-1", "http://testserver/garmin/callback")
    assert url.startswith("https://connect.garmin.com/oauthConfirm?")
    qs = parse_qs(urlparse(url).query)
    assert qs["oauth_token"] == ["req-token-1"]
    assert qs["oauth_callback"] == ["http://testserver/garmin/callback"]


# ---------------------------------------------------------------------------
# Endpoint calls (mocked Garmin, exact URL + header asserted)
# ---------------------------------------------------------------------------

def test_request_token_posts_to_exact_url_with_hmac_sha1_header(garmin_env):
    tokens = request_token("http://testserver/garmin/callback",
                           http_client=_mock_oauth(_garmin_handler))
    assert tokens == {"oauth_token": "req-token-1",
                      "oauth_token_secret": "req-secret-1"}


def test_request_token_error_raises(garmin_env):
    def handler(request):
        return httpx.Response(401, text="Invalid signature")
    with pytest.raises(GarminOAuthError):
        request_token("http://testserver/garmin/callback",
                      http_client=_mock_oauth(handler))


def test_exchange_access_token_posts_to_exact_url_with_verifier(garmin_env):
    tokens = exchange_access_token(
        "req-token-1", "req-secret-1", "verifier-1",
        http_client=_mock_oauth(_garmin_handler))
    assert tokens == {"access_token": "acc-token-1",
                      "access_token_secret": "acc-secret-1"}


def test_exchange_access_token_without_token_raises(garmin_env):
    def handler(request):
        return httpx.Response(200, text="oauth_token=&oauth_token_secret=")
    with pytest.raises(GarminOAuthError):
        exchange_access_token("req-token-1", "req-secret-1", "verifier-1",
                              http_client=_mock_oauth(handler))


# ---------------------------------------------------------------------------
# Missing credentials
# ---------------------------------------------------------------------------

def test_garmin_not_configured_without_env(monkeypatch):
    monkeypatch.delenv("GARMIN_CONSUMER_KEY", raising=False)
    monkeypatch.delenv("GARMIN_CONSUMER_SECRET", raising=False)
    assert garmin_configured() is False
    with pytest.raises(GarminNotConfigured):
        request_token("http://testserver/garmin/callback",
                      http_client=_mock_oauth(_garmin_handler))


def test_garmin_not_configured_when_only_key_set(monkeypatch):
    monkeypatch.setenv("GARMIN_CONSUMER_KEY", "test-key")
    monkeypatch.delenv("GARMIN_CONSUMER_SECRET", raising=False)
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
    assert "access_token_secret" in cols


def test_save_get_delete_garmin_connection(client):
    user = _register(client)
    assert db.get_garmin_connection(user["id"]) is None
    db.save_garmin_connection(user["id"], "acc-1", "sec-1")
    conn = db.get_garmin_connection(user["id"])
    assert conn["access_token"] == "acc-1"
    assert conn["access_token_secret"] == "sec-1"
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


def test_connect_redirects_to_garmin_authorize(client, monkeypatch, garmin_env):
    _register(client)
    _patch_garmin_http(monkeypatch)
    r = client.get("/garmin/connect", follow_redirects=False)
    assert r.status_code == 303
    qs = parse_qs(urlparse(r.headers["location"]).query)
    assert r.headers["location"].startswith(
        "https://connect.garmin.com/oauthConfirm?")
    assert qs["oauth_token"] == ["req-token-1"]


def test_full_flow_callback_stores_tokens_and_shows_connected(
        client, monkeypatch, garmin_env):
    _register(client)
    _patch_garmin_http(monkeypatch)
    r = client.get("/garmin/connect", follow_redirects=False)
    token = parse_qs(urlparse(r.headers["location"]).query)["oauth_token"][0]
    r = client.get(
        f"/garmin/callback?oauth_token={token}&oauth_verifier=verifier-1",
        follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/settings"
    user_id = get_user_by_email("alan@test.com")["id"]
    conn = db.get_garmin_connection(user_id)
    assert conn is not None
    assert conn["access_token"] == "acc-token-1"
    assert conn["access_token_secret"] == "acc-secret-1"
    r = client.get("/settings")
    assert "Connected to your Garmin account" in r.text
    assert "Connect Garmin" not in r.text
    assert "Garmin connected." in r.text


def test_callback_rejects_wrong_request_token(client, monkeypatch, garmin_env):
    _register(client)
    _patch_garmin_http(monkeypatch)
    client.get("/garmin/connect", follow_redirects=False)
    r = client.get(
        "/garmin/callback?oauth_token=someone-elses-token&oauth_verifier=verifier-1",
        follow_redirects=False)
    assert r.status_code == 303
    user_id = get_user_by_email("alan@test.com")["id"]
    assert db.get_garmin_connection(user_id) is None
    r = client.get("/settings")
    assert "bad or expired sign-in attempt" in r.text
    assert "Connect Garmin" in r.text


def test_callback_handles_denial_gracefully(client, monkeypatch, garmin_env):
    """User says no on Garmin's page: no verifier, no crash, a plain
    message in Settings and no stored tokens."""
    _register(client)
    _patch_garmin_http(monkeypatch)
    r = client.get("/garmin/connect", follow_redirects=False)
    token = parse_qs(urlparse(r.headers["location"]).query)["oauth_token"][0]
    r = client.get(f"/garmin/callback?denied={token}", follow_redirects=False)
    assert r.status_code == 303
    user_id = get_user_by_email("alan@test.com")["id"]
    assert db.get_garmin_connection(user_id) is None
    r = client.get("/settings")
    assert r.status_code == 200
    assert "did not authorize" in r.text
    assert "Connect Garmin" in r.text


def test_callback_without_verifier_shows_error(client, monkeypatch, garmin_env):
    _register(client)
    _patch_garmin_http(monkeypatch)
    client.get("/garmin/connect", follow_redirects=False)
    r = client.get("/garmin/callback?oauth_token=req-token-1",
                   follow_redirects=False)
    assert r.status_code == 303
    user_id = get_user_by_email("alan@test.com")["id"]
    assert db.get_garmin_connection(user_id) is None
    r = client.get("/settings")
    assert "did not authorize" in r.text


def test_disconnect_removes_tokens_and_restores_button(client):
    user = _register(client)
    db.save_garmin_connection(user["id"], "acc-1", "sec-1")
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
    monkeypatch.delenv("GARMIN_CONSUMER_KEY", raising=False)
    monkeypatch.delenv("GARMIN_CONSUMER_SECRET", raising=False)
    _register(client)
    r = client.get("/garmin/connect", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/settings"
    r = client.get("/settings")
    assert r.status_code == 200
    assert "Garmin is not set up yet" in r.text
    assert "GARMIN_CONSUMER_KEY" in r.text


def test_connect_requires_login(client):
    r = client.get("/garmin/connect", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/login"


def test_callback_requires_login(client):
    r = client.get(
        "/garmin/callback?oauth_token=x&oauth_verifier=y",
        follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/login"


def test_connected_state_is_per_user(client, monkeypatch, garmin_env):
    _register(client, email="alan@test.com")
    _patch_garmin_http(monkeypatch)
    r = client.get("/garmin/connect", follow_redirects=False)
    token = parse_qs(urlparse(r.headers["location"]).query)["oauth_token"][0]
    client.get(
        f"/garmin/callback?oauth_token={token}&oauth_verifier=verifier-1",
        follow_redirects=False)
    other = TestClient(app)
    _register(other, email="adyn@test.com")
    r = other.get("/settings")
    assert "Connect Garmin" in r.text
    assert "Connected to your Garmin account" not in r.text
