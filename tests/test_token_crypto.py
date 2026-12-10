"""Tests for token encryption at rest (Fernet).

COROS and Garmin OAuth tokens are encrypted before they are stored
and decrypted on read. Plaintext values saved before this slice keep
working (read back unchanged, re-encrypted on the next save), so
there is no manual migration. A missing key is a plain error, never
a crash on unrelated routes: a stored Fernet token with no key reads
as "not connected".
"""

import time
from urllib.parse import parse_qs, urlparse

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

import app.db as db
from app.main import app
from app.token_crypto import TokenCryptoError, decrypt_token, encrypt_token
from test_coros_sync import _register, _save_connection, _user_id


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _raw_coros_tokens(user_id):
    conn = db.get_connection()
    row = conn.execute(
        "SELECT access_token, refresh_token FROM coros_connections"
        " WHERE user_id = ?", (user_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def _raw_garmin_tokens(user_id):
    conn = db.get_connection()
    row = conn.execute(
        "SELECT access_token, refresh_token FROM garmin_connections"
        " WHERE user_id = ?", (user_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


# ---------------------------------------------------------------------------
# encrypt_token / decrypt_token
# ---------------------------------------------------------------------------

def test_round_trip_with_test_key(monkeypatch):
    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", key)
    stored = encrypt_token("tok-access")
    assert stored.startswith("gAAAAA")
    assert stored != "tok-access"
    assert decrypt_token(stored) == "tok-access"


def test_none_stays_none(monkeypatch):
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY",
                       Fernet.generate_key().decode("ascii"))
    assert encrypt_token(None) is None
    assert decrypt_token(None) is None


def test_plaintext_fallback_reads_old_values(monkeypatch):
    # A value saved before encryption (no Fernet prefix) reads back
    # unchanged, and needs no key at all.
    monkeypatch.delenv("TOKEN_ENCRYPTION_KEY", raising=False)
    assert decrypt_token("tok-access") == "tok-access"
    assert decrypt_token("sec-1") == "sec-1"


def test_missing_key_raises_plain_error(monkeypatch):
    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", key)
    stored = encrypt_token("tok-access")
    monkeypatch.delenv("TOKEN_ENCRYPTION_KEY", raising=False)
    with pytest.raises(TokenCryptoError):
        encrypt_token("tok-access")
    with pytest.raises(TokenCryptoError):
        decrypt_token(stored)


def test_wrong_key_raises_plain_error(monkeypatch):
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY",
                       Fernet.generate_key().decode("ascii"))
    stored = encrypt_token("tok-access")
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY",
                       Fernet.generate_key().decode("ascii"))
    with pytest.raises(TokenCryptoError):
        decrypt_token(stored)


def test_invalid_key_raises_plain_error(monkeypatch):
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", "not-a-fernet-key")
    with pytest.raises(TokenCryptoError):
        encrypt_token("tok-access")


# ---------------------------------------------------------------------------
# Save / load round-trip through the database
# ---------------------------------------------------------------------------

def test_coros_save_stores_ciphertext_and_get_returns_plaintext(client):
    _register(client)
    user_id = _user_id(client)
    db.save_coros_connection(user_id, {
        "access_token": "tok-access", "refresh_token": "tok-refresh",
        "expires_at": int(time.time()) + 3600},
        "cid-1", "http://testserver/coros/callback")
    raw = _raw_coros_tokens(user_id)
    assert raw["access_token"].startswith("gAAAAA")
    assert raw["access_token"] != "tok-access"
    assert raw["refresh_token"].startswith("gAAAAA")
    conn = db.get_coros_connection(user_id)
    assert conn["access_token"] == "tok-access"
    assert conn["refresh_token"] == "tok-refresh"


def test_garmin_save_stores_ciphertext_and_get_returns_plaintext(client):
    _register(client)
    user_id = _user_id(client)
    db.save_garmin_connection(user_id, "acc-1", "ref-1", 1700000000)
    raw = _raw_garmin_tokens(user_id)
    assert raw["access_token"].startswith("gAAAAA")
    assert raw["access_token"] != "acc-1"
    assert raw["refresh_token"].startswith("gAAAAA")
    conn = db.get_garmin_connection(user_id)
    assert conn["access_token"] == "acc-1"
    assert conn["refresh_token"] == "ref-1"
    assert conn["expires_at"] == 1700000000


def test_plaintext_legacy_rows_read_without_key_and_reencrypt_on_save(
        client, monkeypatch):
    _register(client)
    user_id = _user_id(client)
    # A row saved before encryption: plaintext in the table.
    conn = db.get_connection()
    conn.execute(
        "INSERT INTO coros_connections"
        " (user_id, access_token, refresh_token, expires_at, client_id,"
        "  redirect_uri, updated_at)"
        " VALUES (?, 'tok-access', 'tok-refresh', 0, 'cid-1',"
        "  'http://testserver/coros/callback', CURRENT_TIMESTAMP)",
        (user_id,))
    conn.execute(
        "INSERT INTO garmin_connections"
        " (user_id, access_token, refresh_token, expires_at, updated_at)"
        " VALUES (?, 'acc-1', 'ref-1', 0, CURRENT_TIMESTAMP)", (user_id,))
    conn.commit()
    conn.close()
    monkeypatch.delenv("TOKEN_ENCRYPTION_KEY", raising=False)
    conn = db.get_coros_connection(user_id)
    assert conn["access_token"] == "tok-access"
    assert db.get_garmin_connection(user_id)["access_token"] == "acc-1"
    # Saving again (key back on) re-encrypts the legacy values.
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY",
                       Fernet.generate_key().decode("ascii"))
    db.save_coros_connection(user_id, {
        "access_token": "tok-access", "refresh_token": "tok-refresh",
        "expires_at": 0}, "cid-1", "http://testserver/coros/callback")
    assert _raw_coros_tokens(user_id)["access_token"].startswith("gAAAAA")


def test_missing_key_get_reads_as_not_connected_not_crash(
        client, monkeypatch):
    _register(client)
    user_id = _user_id(client)
    _save_connection(user_id)
    monkeypatch.delenv("TOKEN_ENCRYPTION_KEY", raising=False)
    assert db.get_coros_connection(user_id) is None
    # The dashboard (an unrelated route) still loads fine.
    r = client.get("/")
    assert r.status_code == 200


def test_missing_key_save_raises_instead_of_saving_plaintext(
        client, monkeypatch):
    _register(client)
    user_id = _user_id(client)
    monkeypatch.delenv("TOKEN_ENCRYPTION_KEY", raising=False)
    with pytest.raises(TokenCryptoError):
        db.save_coros_connection(user_id, {
            "access_token": "tok-access", "refresh_token": "tok-refresh",
            "expires_at": 0}, "cid-1", "http://testserver/coros/callback")
    with pytest.raises(TokenCryptoError):
        db.save_garmin_connection(user_id, "acc-1", "ref-1", 1700000000)
    assert _raw_coros_tokens(user_id) is None
    assert _raw_garmin_tokens(user_id) is None


# ---------------------------------------------------------------------------
# Routes: missing key is a plain message, never a 500
# ---------------------------------------------------------------------------

def test_coros_callback_missing_key_shows_plain_message(
        client, monkeypatch):
    _register(client)
    monkeypatch.setattr("app.main.register_client",
                        lambda redirect_uri: "cid-1")
    r = client.get("/coros/connect", follow_redirects=False)
    assert r.status_code == 303
    state = parse_qs(urlparse(r.headers["location"]).query)["state"][0]
    monkeypatch.setattr("app.main.exchange_code", lambda *a, **k: {
        "access_token": "at", "refresh_token": "rt",
        "expires_at": int(time.time()) + 3600})
    monkeypatch.delenv("TOKEN_ENCRYPTION_KEY", raising=False)
    r = client.get(f"/coros/callback?code=code-1&state={state}",
                   follow_redirects=False)
    assert r.status_code == 303
    assert db.get_coros_connection(_user_id(client)) is None
    r = client.get("/")
    assert r.status_code == 200
    assert "token encryption is not set up yet" in r.text


def test_refresh_save_missing_key_is_a_sync_error(client, monkeypatch):
    from app.coros_sync import CorosSyncError, _ensure_access_token
    _register(client)
    user_id = _user_id(client)
    _save_connection(user_id, expires_in=-3600)  # already expired
    monkeypatch.setattr(
        "app.coros_sync.refresh_tokens",
        lambda *a, **k: {"access_token": "at-new",
                         "refresh_token": "rt-new",
                         "expires_at": int(time.time()) + 3600})
    monkeypatch.delenv("TOKEN_ENCRYPTION_KEY", raising=False)
    conn = db.get_coros_connection(user_id)
    # The stored row was saved with the test key on, so without the
    # key the connection reads as missing - put a plaintext legacy
    # row in instead, so the refresh path itself is what fails.
    raw = db.get_connection()
    raw.execute(
        "UPDATE coros_connections SET access_token = 'tok-access',"
        " refresh_token = 'tok-refresh' WHERE user_id = ?", (user_id,))
    raw.commit()
    raw.close()
    conn = db.get_coros_connection(user_id)
    assert conn["access_token"] == "tok-access"
    with pytest.raises(CorosSyncError, match="token encryption"):
        _ensure_access_token(conn)
