"""Tests for COROS auto-sync polling: 15-minute cadence, skip-if-recent,
the Settings toggle, per-user isolation, the FIT-limit early break,
and the /internal/auto-sync trigger endpoint. No real COROS
credentials: the sync runs against the FakeMcpClient from
test_coros_sync, and the trigger endpoint is exercised with a
monkeypatched secret."""

import time
import urllib.error
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.auto_sync import (AUTO_SYNC_INTERVAL, finish_auto_sync,
                           main as trigger_main, run_auto_sync_all,
                           should_auto_sync, trigger_auto_sync,
                           try_begin_auto_sync)
from app.coros_mcp import CorosMcpError
from app.main import app
from test_coros_sync import FakeMcpClient, _save_connection

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _register(client, email="alan@test.com", password="password123"):
    from app.auth import get_user_by_email
    client.post("/register", data={"email": email, "password": password})
    return get_user_by_email(email)


def _activities(n=3, start_day=27):
    return [{"label_id": f"act-{i}", "sport_type": "run",
             "date": f"2026-11-{start_day - i:02d}"} for i in range(n)]


def _connection(enabled=1, last_synced=None, last_auto=None):
    return {"auto_sync_enabled": enabled,
            "last_synced_at": last_synced,
            "last_auto_sync_at": last_auto}


class _LimitFake(FakeMcpClient):
    """A fake whose every download fails with the daily FIT cap."""

    def __init__(self, *args, message="daily download limit reached",
                 **kwargs):
        super().__init__(*args, **kwargs)
        self.message = message

    def download_fit_files(self, label_id=None, sport_type=None, limit=5):
        self.download_calls.append((label_id, sport_type))
        raise CorosMcpError(self.message)


class _FakeHTTPResponse:
    def __init__(self, status=202, body=b'{"status": "started"}'):
        self.status = status
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


# --- should_auto_sync ---

def test_should_sync_when_enabled_and_never_synced():
    assert should_auto_sync(_connection(), now=NOW) is True


def test_should_not_sync_when_disabled():
    assert should_auto_sync(_connection(enabled=0), now=NOW) is False


def test_should_not_sync_when_manual_sync_recent():
    recent = (NOW - timedelta(minutes=10)).isoformat()
    assert should_auto_sync(_connection(last_synced=recent), now=NOW) is False


def test_should_sync_when_manual_sync_older_than_interval():
    old = (NOW - timedelta(minutes=16)).isoformat()
    assert should_auto_sync(_connection(last_synced=old), now=NOW) is True

def test_should_sync_when_manual_sync_old():
    old = (NOW - timedelta(hours=2)).isoformat()
    assert should_auto_sync(_connection(last_synced=old), now=NOW) is True

def test_should_not_sync_when_auto_sync_recent():
    recent = (NOW - timedelta(minutes=10)).isoformat()
    old = (NOW - timedelta(hours=2)).isoformat()
    assert should_auto_sync(
        _connection(last_synced=old, last_auto=recent), now=NOW) is False


def test_should_sync_when_timestamps_unparseable():
    assert should_auto_sync(_connection(last_synced="garbage"),
                            now=NOW) is True


# --- Settings toggle ---

def test_settings_toggle_on_and_off_as_owner(client):
    user = _register(client)
    _save_connection(user["id"])
    r = client.post("/settings/auto-sync", data={"auto_sync": "on"},
                    follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"].endswith("/settings")
    assert db.get_coros_connection(user["id"])["auto_sync_enabled"] == 1
    r = client.get("/settings")
    assert "Auto-sync on" in r.text
    r = client.post("/settings/auto-sync", data={},
                    follow_redirects=False)
    assert r.status_code == 303
    assert db.get_coros_connection(user["id"])["auto_sync_enabled"] == 0
    r = client.get("/settings")
    assert "Auto-sync off" in r.text


def test_settings_toggle_requires_login(client):
    r = client.post("/settings/auto-sync", data={"auto_sync": "on"},
                    follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"].endswith("/login")


def test_settings_toggle_without_connection(client):
    _register(client)
    r = client.post("/settings/auto-sync", data={"auto_sync": "on"},
                    follow_redirects=False)
    assert r.status_code == 303
    r = client.get("/settings")
    assert "Connect your COROS account first." in r.text


def test_settings_toggle_only_touches_own_row(client):
    user_a = _register(client, email="alan@test.com")
    user_b = _register(client, email="other@test.com")
    _save_connection(user_a["id"])
    _save_connection(user_b["id"])
    # Registering B logged B in; turn B off, then log in as A.
    client.post("/settings/auto-sync", data={})
    assert db.get_coros_connection(user_b["id"])["auto_sync_enabled"] == 0
    client.post("/login", data={"email": "alan@test.com",
                                "password": "password123"})
    client.post("/settings/auto-sync", data={"auto_sync": "on"})
    assert db.get_coros_connection(user_a["id"])["auto_sync_enabled"] == 1
    assert db.get_coros_connection(user_b["id"])["auto_sync_enabled"] == 0


def test_settings_page_shows_card_only_when_connected(client):
    user = _register(client)
    r = client.get("/settings")
    assert "COROS auto-sync" not in r.text
    _save_connection(user["id"])
    r = client.get("/settings")
    assert "COROS auto-sync" in r.text
    assert "checked" in r.text


def test_dashboard_shows_auto_sync_state(client):
    user = _register(client)
    _save_connection(user["id"])
    r = client.get("/settings")
    assert "Auto-sync on" in r.text
    client.post("/settings/auto-sync", data={})
    r = client.get("/settings")
    assert "Auto-sync off" in r.text


# --- Runner ---

def test_new_connection_defaults_to_auto_sync_on(client):
    user = _register(client)
    _save_connection(user["id"])
    assert db.get_coros_connection(user["id"])["auto_sync_enabled"] == 1


def test_runner_syncs_enabled_and_skips_disabled(client):
    user_a = _register(client, email="alan@test.com")
    user_b = _register(client, email="other@test.com")
    _save_connection(user_a["id"])
    _save_connection(user_b["id"])
    db.set_coros_auto_sync_enabled(user_b["id"], False)
    fake = FakeMcpClient(_activities())
    result = run_auto_sync_all(now=NOW,
                               client_factory=lambda token: fake)
    assert result["attempted"] == 1
    assert result["synced"] == 1
    assert result["failed"] == 0
    assert result["details"][user_a["id"]]["status"] == "synced"
    assert result["details"][user_b["id"]]["status"] == "disabled"
    assert len(fake.download_calls) == 3
    assert len(db.get_activities_for_user(user_a["id"])) == 3
    assert db.get_coros_connection(user_b["id"]) is not None
    assert db.get_activities_for_user(user_b["id"]) == []


def test_runner_skips_recently_synced_user(client):
    user = _register(client)
    _save_connection(user["id"])
    db.set_coros_last_synced(user["id"],
                             (NOW - timedelta(minutes=10)).isoformat())
    fake = FakeMcpClient(_activities())
    result = run_auto_sync_all(now=NOW,
                               client_factory=lambda token: fake)
    assert result["attempted"] == 0
    assert result["skipped"] == 1
    assert result["details"][user["id"]]["status"] == "skipped"
    assert fake.download_calls == []


def test_runner_failure_does_not_block_next_user(client):
    user_a = _register(client, email="alan@test.com")
    user_b = _register(client, email="other@test.com")
    # A: expired tokens, no refresh token -> the sync raises.
    _save_connection(user_a["id"], refresh=None, expires_in=-3600)
    _save_connection(user_b["id"])
    fake = FakeMcpClient(_activities())
    result = run_auto_sync_all(now=NOW,
                               client_factory=lambda token: fake)
    assert result["attempted"] == 2
    assert result["failed"] == 1
    assert result["synced"] == 1
    assert result["details"][user_a["id"]]["status"] == "failed"
    assert result["details"][user_b["id"]]["status"] == "synced"
    assert len(db.get_activities_for_user(user_b["id"])) == 3


def test_runner_failed_run_leaves_last_synced_alone(client):
    user = _register(client)
    _save_connection(user["id"], refresh=None, expires_in=-3600)
    fake = FakeMcpClient(_activities())
    result = run_auto_sync_all(now=NOW,
                               client_factory=lambda token: fake)
    assert result["details"][user["id"]]["status"] == "failed"
    conn = db.get_coros_connection(user["id"])
    assert conn["last_synced_at"] is None
    assert conn["last_auto_sync_at"] == NOW.isoformat()
    assert "refresh token" in (conn["last_auto_sync_error"] or "")


def test_runner_success_clears_stale_error(client):
    user = _register(client)
    _save_connection(user["id"])
    db.record_auto_sync_attempt(
        user["id"], (NOW - timedelta(hours=2)).isoformat(), "boom")
    fake = FakeMcpClient(_activities())
    result = run_auto_sync_all(now=NOW,
                               client_factory=lambda token: fake)
    assert result["details"][user["id"]]["status"] == "synced"
    conn = db.get_coros_connection(user["id"])
    assert conn["last_auto_sync_error"] is None
    assert conn["last_auto_sync_at"] == NOW.isoformat()


def test_runner_partial_run_records_error(client):
    user = _register(client)
    _save_connection(user["id"])
    fake = FakeMcpClient(_activities(), fail_labels={"act-0"})
    result = run_auto_sync_all(now=NOW,
                               client_factory=lambda token: fake)
    assert result["attempted"] == 1
    assert result["partial"] == 1
    assert result["details"][user["id"]]["status"] == "partial"
    conn = db.get_coros_connection(user["id"])
    assert conn["last_synced_at"] is None
    assert conn["last_auto_sync_error"] == "download failed for act-0"
    assert len(db.get_activities_for_user(user["id"])) == 2


# --- FIT-limit early break ---

def test_fit_limit_breaks_out_early(client):
    user = _register(client)
    _save_connection(user["id"])
    fake = _LimitFake(_activities())
    from app.coros_sync import sync_recent_activities
    summary = sync_recent_activities(
        user["id"], client_factory=lambda token: fake, today=NOW.date())
    assert summary["failed"] == 1
    assert summary["imported"] == 0
    assert summary["errors"] == ["daily download limit reached"]
    assert len(fake.download_calls) == 1


def test_non_limit_error_still_tries_every_record(client):
    user = _register(client)
    _save_connection(user["id"])
    fake = FakeMcpClient(_activities(), fail_labels={"act-0"})
    from app.coros_sync import sync_recent_activities
    summary = sync_recent_activities(
        user["id"], client_factory=lambda token: fake, today=NOW.date())
    assert summary["failed"] == 1
    assert summary["imported"] == 2
    assert len(fake.download_calls) == 3


# --- Trigger endpoint ---

def test_trigger_endpoint_needs_secret_configured(client, monkeypatch):
    monkeypatch.delenv("AUTO_SYNC_SECRET", raising=False)
    r = client.post("/internal/auto-sync",
                    headers={"Authorization": "Bearer s3cret"})
    assert r.status_code == 503
    assert r.json() == {"status": "not-configured"}


def test_trigger_endpoint_rejects_bad_secret(client, monkeypatch):
    monkeypatch.setenv("AUTO_SYNC_SECRET", "s3cret")
    r = client.post("/internal/auto-sync",
                    headers={"Authorization": "Bearer wrong"})
    assert r.status_code == 401
    assert r.json() == {"status": "unauthorized"}


def test_trigger_endpoint_starts_run(client, monkeypatch):
    monkeypatch.setenv("AUTO_SYNC_SECRET", "s3cret")
    calls = []
    monkeypatch.setattr("app.main.run_auto_sync_all",
                        lambda *a, **k: calls.append(True) or {"attempted": 0})
    r = client.post("/internal/auto-sync",
                    headers={"Authorization": "Bearer s3cret"})
    assert r.status_code == 202
    assert r.json() == {"status": "started"}
    assert calls == [True]
    # The background task releases the lock when it finishes.
    finish_auto_sync()


def test_trigger_endpoint_already_running(client, monkeypatch):
    monkeypatch.setenv("AUTO_SYNC_SECRET", "s3cret")
    assert try_begin_auto_sync()
    try:
        r = client.post("/internal/auto-sync",
                        headers={"Authorization": "Bearer s3cret"})
        assert r.status_code == 202
        assert r.json() == {"status": "already-running"}
    finally:
        finish_auto_sync()


# --- Trigger CLI ---

def test_trigger_main_missing_secret(monkeypatch):
    monkeypatch.delenv("AUTO_SYNC_SECRET", raising=False)
    monkeypatch.delenv("AUTO_SYNC_URL", raising=False)
    assert trigger_main() == 2


def test_trigger_main_posts_and_returns_zero(monkeypatch):
    monkeypatch.setenv("AUTO_SYNC_SECRET", "s3cret")
    monkeypatch.setenv("AUTO_SYNC_URL",
                       "http://testserver/internal/auto-sync")
    seen = []
    import urllib.request

    def fake_urlopen(req, timeout=None):
        seen.append(req)
        return _FakeHTTPResponse(status=202)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert trigger_main() == 0
    assert seen[0].get_header("Authorization") == "Bearer s3cret"
    assert seen[0].full_url == "http://testserver/internal/auto-sync"


def test_trigger_main_http_error_returns_one(monkeypatch):
    monkeypatch.setenv("AUTO_SYNC_SECRET", "s3cret")
    monkeypatch.setenv("AUTO_SYNC_URL",
                       "http://testserver/internal/auto-sync")
    import urllib.request

    def failing_urlopen(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized",
                                     {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", failing_urlopen)
    assert trigger_main() == 1


def test_trigger_auto_sync_raises_without_secret(monkeypatch):
    monkeypatch.delenv("AUTO_SYNC_SECRET", raising=False)
    with pytest.raises(ValueError):
        trigger_auto_sync()


# --- Manual sync lock ---

def test_manual_sync_reports_already_running(client):
    user = _register(client)
    _save_connection(user["id"])
    assert try_begin_auto_sync()
    try:
        r = client.post("/coros/sync", follow_redirects=True)
        assert "already running" in r.text
    finally:
        finish_auto_sync()