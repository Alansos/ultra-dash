"""Tests for sync-on-open: loading Home checks COROS when the last
sync (manual or auto) is more than 15 minutes old, by kicking off
the same background pass the scheduled trigger runs. The page never
waits on COROS - the pass runs after the response is sent."""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.auto_sync import AUTO_SYNC_INTERVAL
from app.auth import get_user_by_email
from app.main import app
from test_coros_sync import _save_connection


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _register(client, email="alan@test.com", password="password123"):
    client.post("/register", data={"email": email, "password": password})
    return get_user_by_email(email)


def test_interval_is_fifteen_minutes():
    assert AUTO_SYNC_INTERVAL == timedelta(minutes=15)


def test_dashboard_triggers_sync_when_due(client, monkeypatch):
    user = _register(client)
    _save_connection(user["id"])
    calls = []
    monkeypatch.setattr("app.main.run_auto_sync_all",
                        lambda: calls.append(1) or {"attempted": 0})
    r = client.get("/")
    assert r.status_code == 200
    assert calls == [1]


def test_dashboard_does_not_trigger_when_synced_recently(client, monkeypatch):
    user = _register(client)
    _save_connection(user["id"])
    recent = (datetime.now(timezone.utc)
              - timedelta(minutes=5)).isoformat()
    db.set_coros_last_synced(user["id"], recent)
    calls = []
    monkeypatch.setattr("app.main.run_auto_sync_all",
                        lambda: calls.append(1) or {"attempted": 0})
    r = client.get("/")
    assert r.status_code == 200
    assert calls == []


def test_dashboard_does_not_trigger_when_toggle_off(client, monkeypatch):
    user = _register(client)
    _save_connection(user["id"])
    db.set_coros_auto_sync_enabled(user["id"], False)
    calls = []
    monkeypatch.setattr("app.main.run_auto_sync_all",
                        lambda: calls.append(1) or {"attempted": 0})
    r = client.get("/")
    assert r.status_code == 200
    assert calls == []


def test_dashboard_does_not_trigger_when_not_connected(client, monkeypatch):
    _register(client)
    calls = []
    monkeypatch.setattr("app.main.run_auto_sync_all",
                        lambda: calls.append(1) or {"attempted": 0})
    r = client.get("/")
    assert r.status_code == 200
    assert calls == []


def test_dashboard_does_not_trigger_when_already_running(client, monkeypatch):
    user = _register(client)
    _save_connection(user["id"])
    from app.auto_sync import try_begin_auto_sync
    assert try_begin_auto_sync() is True
    try:
        calls = []
        monkeypatch.setattr("app.main.run_auto_sync_all",
                            lambda: calls.append(1) or {"attempted": 0})
        r = client.get("/")
        assert r.status_code == 200
        assert calls == []
    finally:
        from app.auto_sync import finish_auto_sync
        finish_auto_sync()