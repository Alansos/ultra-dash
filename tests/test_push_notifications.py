"""Tests for slice 2 of 4: push notifications (Web Push, VAPID).

A user turns notifications on in Settings: the browser subscribes
through the service worker (using the VAPID public key) and the
subscription is stored per user. The server can then send a welcome
ping on subscribe, a test ping from Settings, and a "your run synced"
ping after a COROS sync imports new runs. Dead subscriptions (the
push service answers 404/410) are pruned.

No real push service is involved: the VAPID keys are generated fresh
per test with py-vapid, and pywebpush.webpush is stubbed out - the
stub records what would have been sent. One test checks the key
format end to end (the env values round-trip through
Vapid.from_string, which is what pywebpush calls).
"""

import base64
import json
import os

import pytest
from cryptography.hazmat.primitives.serialization import (
    Encoding, PublicFormat)
from fastapi.testclient import TestClient
from py_vapid import Vapid

import app.db as db
import app.main as main_module
import app.push as push
from app.auto_sync import run_auto_sync_all
from app.main import app
from test_auto_sync import NOW
from test_coros_sync import FakeMcpClient, _save_connection

ENDPOINT = "https://push.example.com/v1/sub-123"
KEYS = {"p256dh": "p256dh-value", "auth": "auth-value"}
SUBSCRIPTION = {"endpoint": ENDPOINT, "keys": KEYS}


@pytest.fixture
def client(tmp_path, monkeypatch):
    """Point the app at a throwaway SQLite file and start fresh, with
    uploads going to a throwaway dir too. VAPID keys are generated
    fresh (never real ones) and webpush is stubbed: the stub records
    every send instead of talking to a push service."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    monkeypatch.setattr(main_module, "UPLOAD_DIR", uploads)
    vapid = Vapid()
    vapid.generate_keys()
    private = vapid.private_key.private_numbers().private_value.to_bytes(
        32, "big")
    public = vapid.public_key.public_bytes(
        Encoding.X962, PublicFormat.UncompressedPoint)
    monkeypatch.setenv(
        "VAPID_PRIVATE_KEY",
        base64.urlsafe_b64encode(private).decode().rstrip("="))
    monkeypatch.setenv(
        "VAPID_PUBLIC_KEY",
        base64.urlsafe_b64encode(public).decode().rstrip("="))
    monkeypatch.setenv("VAPID_SUBJECT", "mailto:test@example.com")
    calls = []

    def fake_webpush(subscription_info, data=None, vapid_private_key=None,
                     vapid_claims=None, timeout=None, **kwargs):
        calls.append({"subscription": subscription_info,
                      "payload": json.loads(data) if data else None,
                      "vapid_claims": vapid_claims,
                      "timeout": timeout})
        return "ok"

    monkeypatch.setattr("pywebpush.webpush", fake_webpush)
    test_client = TestClient(app)
    test_client.webpush_calls = calls
    return test_client


def _register(client, email="alan@test.com", password="password123"):
    from app.auth import get_user_by_email
    client.post("/register", data={"email": email, "password": password})
    return get_user_by_email(email)


def _subscribe(client, subscription=None):
    return client.post("/push/subscribe", json=subscription or SUBSCRIPTION)


# --- subscription storage -------------------------------------------------

def test_subscribe_stores_subscription_and_sends_welcome(client):
    user = _register(client)
    r = _subscribe(client)
    assert r.status_code == 200
    assert r.json()["ok"] is True
    assert r.json()["subscribed"] is True
    assert r.json()["welcome_sent"] is True
    rows = db.get_push_subscriptions(user["id"])
    assert len(rows) == 1
    assert rows[0]["endpoint"] == ENDPOINT
    assert rows[0]["p256dh"] == "p256dh-value"
    assert rows[0]["auth"] == "auth-value"
    assert len(client.webpush_calls) == 1
    call = client.webpush_calls[0]
    assert call["subscription"]["endpoint"] == ENDPOINT
    assert call["payload"]["title"] == "Tsukiyo notifications are on"
    assert "run syncs" in call["payload"]["body"]
    assert call["payload"]["url"] == "/"
    assert call["vapid_claims"] == {"sub": "mailto:test@example.com"}
    assert call["timeout"] == push.SEND_TIMEOUT_S


def test_subscribe_twice_keeps_one_row(client):
    user = _register(client)
    assert _subscribe(client).status_code == 200
    assert _subscribe(client).status_code == 200
    assert len(db.get_push_subscriptions(user["id"])) == 1


def test_subscribe_rejects_missing_endpoint_or_keys(client):
    _register(client)
    assert client.post("/push/subscribe", json={}).status_code == 400
    assert client.post("/push/subscribe",
                       json={"endpoint": ENDPOINT}).status_code == 400
    assert client.post("/push/subscribe",
                       json={"endpoint": ENDPOINT,
                             "keys": {"p256dh": "x"}}).status_code == 400
    assert "missing" in client.post(
        "/push/subscribe", json={}).json()["message"]


def test_subscribe_requires_login(client):
    r = client.post("/push/subscribe", json=SUBSCRIPTION,
                    headers={"X-Requested-With": "XMLHttpRequest"})
    assert r.status_code == 401


def test_subscribe_without_vapid_still_stores_but_no_welcome(
        client, monkeypatch):
    monkeypatch.delenv("VAPID_PRIVATE_KEY")
    monkeypatch.delenv("VAPID_PUBLIC_KEY")
    user = _register(client)
    r = _subscribe(client)
    assert r.status_code == 200
    assert r.json()["welcome_sent"] is False
    assert len(db.get_push_subscriptions(user["id"])) == 1
    assert client.webpush_calls == []


def test_unsubscribe_removes_one_device(client):
    user = _register(client)
    _subscribe(client)
    other = {"endpoint": "https://push.example.com/v1/other",
             "keys": KEYS}
    _subscribe(client, other)
    assert len(db.get_push_subscriptions(user["id"])) == 2
    r = client.post("/push/unsubscribe", json={"endpoint": ENDPOINT})
    assert r.status_code == 200
    assert r.json()["subscribed"] is False
    rows = db.get_push_subscriptions(user["id"])
    assert [row["endpoint"] for row in rows] == [other["endpoint"]]


def test_unsubscribe_without_endpoint_removes_all(client):
    user = _register(client)
    _subscribe(client)
    _subscribe(client, {"endpoint": "https://push.example.com/v1/other",
                        "keys": KEYS})
    r = client.post("/push/unsubscribe", json={})
    assert r.status_code == 200
    assert db.get_push_subscriptions(user["id"]) == []


def test_unsubscribe_requires_login(client):
    r = client.post("/push/unsubscribe", json={"endpoint": ENDPOINT},
                    headers={"X-Requested-With": "XMLHttpRequest"})
    assert r.status_code == 401


def test_delete_account_removes_subscriptions(client):
    user = _register(client)
    _subscribe(client)
    r = client.post("/settings/delete-account",
                    data={"password": "password123"},
                    follow_redirects=False)
    assert r.status_code == 303
    assert db.get_push_subscriptions(user["id"]) == []


# --- VAPID public key -------------------------------------------------------

def test_vapid_public_key_endpoint(client, monkeypatch):
    _register(client)
    r = client.get("/push/vapid-public-key")
    assert r.status_code == 200
    assert r.json()["public_key"] == os.environ["VAPID_PUBLIC_KEY"]
    monkeypatch.delenv("VAPID_PUBLIC_KEY")
    r = client.get("/push/vapid-public-key")
    assert r.status_code == 503
    assert "not set up" in r.json()["message"]


def test_vapid_public_key_requires_login(client):
    r = client.get("/push/vapid-public-key",
                   headers={"X-Requested-With": "XMLHttpRequest"})
    assert r.status_code == 401


def test_env_key_format_round_trips_through_pywebpush(client):
    """The values generate_vapid_keys.py prints are what pywebpush
    passes to Vapid.from_string - a 32-byte raw key, base64url. The
    public key must be the private key's own public half."""
    vapid = Vapid.from_string(os.environ["VAPID_PRIVATE_KEY"])
    assert vapid is not None
    public = vapid.public_key.public_bytes(
        Encoding.X962, PublicFormat.UncompressedPoint)
    assert (base64.urlsafe_b64encode(public).decode().rstrip("=")
            == os.environ["VAPID_PUBLIC_KEY"])


# --- test notification ------------------------------------------------------

def test_test_notification_sends_to_subscriptions(client):
    _register(client)
    _subscribe(client)
    client.webpush_calls.clear()
    r = client.post("/push/test", json={})
    assert r.status_code == 200
    assert r.json()["sent"] == 1
    assert len(client.webpush_calls) == 1
    payload = client.webpush_calls[0]["payload"]
    assert payload["title"] == "Tsukiyo test notification"
    assert payload["url"] == "/settings"


def test_test_notification_without_subscription(client):
    _register(client)
    r = client.post("/push/test", json={})
    assert r.status_code == 400
    assert "No device is subscribed" in r.json()["message"]


def test_test_notification_when_vapid_not_configured(client, monkeypatch):
    _register(client)
    _subscribe(client)
    monkeypatch.delenv("VAPID_PRIVATE_KEY")
    r = client.post("/push/test", json={})
    assert r.status_code == 503
    assert "not set up" in r.json()["message"]


def test_test_notification_requires_login(client):
    r = client.post("/push/test", json={},
                    headers={"X-Requested-With": "XMLHttpRequest"})
    assert r.status_code == 401


# --- send behaviour ---------------------------------------------------------

def test_gone_subscription_is_pruned(client, monkeypatch):
    """A 410 from the push service means the device is gone - the
    row is deleted so the next sync does not keep trying it."""
    from pywebpush import WebPushException

    class _GoneResponse:
        status_code = 410

    def gone_webpush(*args, **kwargs):
        raise WebPushException("gone", response=_GoneResponse())

    monkeypatch.setattr("pywebpush.webpush", gone_webpush)
    user = _register(client)
    _subscribe(client)
    assert len(db.get_push_subscriptions(user["id"])) == 1
    sent = push.notify_user(user["id"], push.test_payload())
    assert sent == 0
    assert db.get_push_subscriptions(user["id"]) == []


def test_send_failure_does_not_raise_and_does_not_prune(client, monkeypatch):
    def failing_webpush(*args, **kwargs):
        raise RuntimeError("network down")

    monkeypatch.setattr("pywebpush.webpush", failing_webpush)
    user = _register(client)
    _subscribe(client)
    sent = push.notify_user(user["id"], push.test_payload())
    assert sent == 0
    # A transient failure is not a dead subscription: the row stays.
    assert len(db.get_push_subscriptions(user["id"])) == 1


def test_notify_user_without_vapid_sends_nothing(client, monkeypatch):
    monkeypatch.delenv("VAPID_PRIVATE_KEY")
    user = _register(client)
    db.save_push_subscription(user["id"], ENDPOINT, "p256dh-value",
                              "auth-value")
    assert push.notify_user(user["id"], push.test_payload()) == 0
    assert client.webpush_calls == []


def test_notify_sync_imported_silent_when_nothing_imported(client):
    user = _register(client)
    _subscribe(client)
    client.webpush_calls.clear()
    assert push.notify_sync_imported(user["id"], 0) == 0
    assert client.webpush_calls == []


def test_sync_payload_wording():
    assert push.sync_payload(1)["body"].startswith("1 new run ")
    assert push.sync_payload(3)["body"].startswith("3 new runs ")


# --- post-sync notification -------------------------------------------------

def test_manual_sync_notifies_when_runs_imported(client, monkeypatch):
    user = _register(client)
    _save_connection(user["id"])
    _subscribe(client)
    client.webpush_calls.clear()
    monkeypatch.setattr("app.main.sync_recent_activities", lambda user_id: {
        "imported": 2, "skipped": 1, "failed": 0, "errors": []})
    r = client.post("/coros/sync", follow_redirects=False)
    assert r.status_code == 303
    assert len(client.webpush_calls) == 1
    payload = client.webpush_calls[0]["payload"]
    assert payload["title"] == "Your run synced"
    assert "2 new runs" in payload["body"]


def test_manual_sync_silent_when_nothing_imported(client, monkeypatch):
    user = _register(client)
    _save_connection(user["id"])
    _subscribe(client)
    client.webpush_calls.clear()
    monkeypatch.setattr("app.main.sync_recent_activities", lambda user_id: {
        "imported": 0, "skipped": 2, "failed": 0, "errors": []})
    r = client.post("/coros/sync", follow_redirects=False)
    assert r.status_code == 303
    assert client.webpush_calls == []


def test_auto_sync_notifies_when_runs_imported(client):
    user = _register(client)
    _save_connection(user["id"])
    _subscribe(client)
    client.webpush_calls.clear()
    fake = FakeMcpClient([{"label_id": "act-1", "sport_type": "run",
                           "date": "2026-11-27"}])
    result = run_auto_sync_all(now=NOW,
                               client_factory=lambda token: fake)
    assert result["synced"] == 1
    assert len(client.webpush_calls) == 1
    assert client.webpush_calls[0]["payload"]["title"] == "Your run synced"
    assert "1 new run " in client.webpush_calls[0]["payload"]["body"]


def test_auto_sync_silent_when_nothing_imported(client):
    user = _register(client)
    _save_connection(user["id"])
    _subscribe(client)
    client.webpush_calls.clear()
    fake = FakeMcpClient([])
    result = run_auto_sync_all(now=NOW,
                               client_factory=lambda token: fake)
    assert result["synced"] == 1
    assert client.webpush_calls == []


# --- settings UI + service worker -------------------------------------------

def test_settings_page_shows_push_card(client):
    _register(client)
    r = client.get("/settings")
    assert r.status_code == 200
    assert "Push notifications" in r.text
    assert 'id="push-toggle-btn"' in r.text
    assert 'id="push-test-btn"' in r.text
    assert 'id="push-status"' in r.text
    assert "Turn on notifications" in r.text
    # The toggle is a plain button, not a form post: subscribing
    # needs the browser's PushManager, which no form can do.
    assert "navigator.serviceWorker.ready" in r.text
    assert "pushManager.subscribe" in r.text
    assert "pushManager.getSubscription" in r.text
    assert "/push/vapid-public-key" in r.text
    assert "/push/subscribe" in r.text
    assert "/push/unsubscribe" in r.text
    assert "/push/test" in r.text


def test_settings_page_shows_subscribed_state(client):
    _register(client)
    _subscribe(client)
    r = client.get("/settings")
    assert "Turn off notifications" in r.text
    assert "Notifications are on for this device." in r.text


def test_settings_page_without_vapid_shows_not_set_up(client, monkeypatch):
    monkeypatch.delenv("VAPID_PRIVATE_KEY")
    monkeypatch.delenv("VAPID_PUBLIC_KEY")
    _register(client)
    r = client.get("/settings")
    assert r.status_code == 200
    assert "Push notifications" in r.text
    assert "aren't set up on this server yet" in r.text
    assert 'id="push-toggle-btn"' not in r.text


def test_service_worker_handles_push(client):
    r = client.get("/sw.js")
    assert r.status_code == 200
    assert 'addEventListener("push"' in r.text
    assert "showNotification" in r.text
    assert 'addEventListener("notificationclick"' in r.text
    assert "clients.openWindow" in r.text
    # The offline cache behaviour is untouched by this slice.
    assert "tsukiyo-pwa-v2" in r.text
    assert "You are offline" in r.text


def test_generate_vapid_keys_script_prints_matching_pair():
    """scripts/generate_vapid_keys.py prints one private/public pair
    in the form the server expects - and the public key really is
    the private key's public half (no double-gen mismatch)."""
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location(
        "gen_vapid_keys", Path(__file__).resolve().parent.parent
        / "scripts" / "generate_vapid_keys.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    import io
    import contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        mod.main()
    lines = dict(line.split("=", 1) for line in buf.getvalue().splitlines()
                 if "=" in line and line.startswith("VAPID_"))
    private = lines["VAPID_PRIVATE_KEY"]
    public = lines["VAPID_PUBLIC_KEY"]
    assert len(private) == 43  # 32 raw bytes, base64url, no padding
    assert len(public) == 87  # 65-byte uncompressed point, no padding
    vapid = Vapid.from_string(private)
    derived = vapid.public_key.public_bytes(
        Encoding.X962, PublicFormat.UncompressedPoint)
    assert base64.urlsafe_b64encode(derived).decode().rstrip("=") == public
