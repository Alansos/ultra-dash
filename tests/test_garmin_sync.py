"""Tests for Garmin activity sync (Activity File ping receiver).

Wire shapes follow Garmin's Activity API 1.2.5: activityFiles pings
with a one-time callbackURL on apis.garmin.com, downloaded once.
Mocks assert exact URL/method/headers per the COROS lesson.
"""

import time

import httpx
import pytest
from fastapi.testclient import TestClient

import app.coros_sync as coros_sync
import app.db as db
from app.auth import get_user_by_email
from app.garmin_oauth import USER_ID_URL, fetch_user_id
from app.garmin_sync import (ensure_fresh_token, process_ping,
                             valid_callback_url)
from app.main import app
from tests.test_fit_upload import _build_fit

CALLBACK = ("https://apis.garmin.com/wellnessapi/rest/activityFile"
            "?id=123&token=one-time-token")


@pytest.fixture
def client(tmp_path, monkeypatch):
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    monkeypatch.setattr(coros_sync, "UPLOAD_DIR", tmp_path / "uploads")
    monkeypatch.setenv("GARMIN_CLIENT_ID", "test-client-id")
    monkeypatch.setenv("GARMIN_CLIENT_SECRET", "test-client-secret")
    return TestClient(app)


def _connected_user(client):
    client.post("/register",
                data={"email": "alan@test.com", "password": "password123"})
    user = get_user_by_email("alan@test.com")
    db.save_garmin_connection(
        user["id"], "acc-1", "ref-1", int(time.time()) + 3600,
        garmin_user_id="garmin-user-1")
    return user


def _ping(**overrides):
    entry = {
        "userId": "garmin-user-1",
        "summaryId": "10010727180-file",
        "fileType": "FIT",
        "callbackURL": CALLBACK,
        "activityType": "RUNNING",
        "activityId": 5001904988,
        "manual": False,
    }
    entry.update(overrides)
    return {"activityFiles": [entry]}


def _file_client(calls, fit_bytes=None):
    def handler(request):
        calls.append(str(request.url))
        assert request.method == "GET"
        assert str(request.url) == CALLBACK
        return httpx.Response(200, content=fit_bytes or _build_fit())
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_valid_callback_url_allowlist():
    assert valid_callback_url(CALLBACK)
    assert not valid_callback_url(
        "https://evil.example.com/wellnessapi/rest/activityFile?id=1")
    assert not valid_callback_url(
        "http://apis.garmin.com/wellnessapi/rest/activityFile?id=1")
    assert not valid_callback_url(
        "https://apis.garmin.com.evil.com/wellnessapi/rest/activityFile")
    assert not valid_callback_url("https://apis.garmin.com/other/path")
    assert not valid_callback_url(None)


def test_ping_imports_fit_end_to_end(client):
    user = _connected_user(client)
    calls = []
    summary = process_ping(_ping(), http_client=_file_client(calls))
    assert summary["imported"] == 1
    assert calls == [CALLBACK]
    acts = db.get_activities_for_user(user["id"])
    assert len(acts) == 1
    assert acts[0]["filename"] == "garmin_5001904988.fit"
    assert acts[0]["distance_km"] == pytest.approx(12.0, abs=0.1)
    assert acts[0]["ngp_s_per_km"] is not None


def test_duplicate_ping_skips_without_second_download(client):
    _connected_user(client)
    calls = []
    http = _file_client(calls)
    assert process_ping(_ping(), http_client=http)["imported"] == 1
    # The callback URL works once (410 on reuse): a re-sent ping must
    # dedupe by filename before downloading again.
    assert process_ping(_ping(), http_client=http)["skipped"] == 1
    assert calls == [CALLBACK]


def test_wrong_host_callback_rejected_without_fetch(client):
    _connected_user(client)
    calls = []
    summary = process_ping(
        _ping(callbackURL="https://169.254.169.254/latest/meta-data"),
        http_client=_file_client(calls))
    assert summary["failed"] == 1
    assert calls == []


def test_unknown_user_and_non_run_ignored(client):
    _connected_user(client)
    calls = []
    http = _file_client(calls)
    assert process_ping(_ping(userId="someone-else"),
                        http_client=http)["ignored"] == 1
    assert process_ping(_ping(activityType="CYCLING"),
                        http_client=http)["ignored"] == 1
    assert process_ping(_ping(fileType="TCX"),
                        http_client=http)["ignored"] == 1
    assert calls == []


def test_malformed_payloads_counted_not_raised(client):
    _connected_user(client)
    assert process_ping("nope")["failed"] == 1
    assert process_ping({"activityFiles": "nope"})["failed"] == 1
    assert process_ping({"activityFiles": [42]})["failed"] == 1
    assert process_ping({})["imported"] == 0


def test_deregistration_deletes_connection(client):
    user = _connected_user(client)
    summary = process_ping(
        {"deregistrations": [{"userId": "garmin-user-1"}]})
    assert summary["ignored"] == 1
    assert db.get_garmin_connection(user["id"]) is None


def test_webhook_route_checks_client_id_and_processes(client, monkeypatch):
    user = _connected_user(client)
    calls = []
    monkeypatch.setattr(
        "app.main.garmin_process_ping",
        lambda payload: process_ping(payload, http_client=_file_client(calls)))
    r = client.post("/garmin/webhook", json=_ping(),
                    headers={"garmin-client-id": "wrong"})
    assert r.status_code == 403
    r = client.post("/garmin/webhook", content=b"not json",
                    headers={"garmin-client-id": "test-client-id",
                             "Content-Type": "application/json"})
    assert r.status_code == 400
    r = client.post("/garmin/webhook", json=_ping(),
                    headers={"garmin-client-id": "test-client-id"})
    assert r.status_code == 200
    assert len(db.get_activities_for_user(user["id"])) == 1


def test_fetch_user_id_asserts_url_and_bearer():
    def handler(request):
        assert str(request.url) == USER_ID_URL
        assert request.method == "GET"
        assert request.headers["Authorization"] == "Bearer acc-1"
        return httpx.Response(200, json={"userId": "garmin-user-1"})
    http = httpx.Client(transport=httpx.MockTransport(handler))
    assert fetch_user_id("acc-1", http_client=http) == "garmin-user-1"


def test_ensure_fresh_token_refreshes_and_stores_rotation(client):
    user = _connected_user(client)
    db.save_garmin_connection(
        user["id"], "acc-old", "ref-old", int(time.time()) - 10,
        garmin_user_id="garmin-user-1")

    def handler(request):
        assert request.method == "POST"
        body = request.content.decode()
        assert "grant_type=refresh_token" in body
        assert "refresh_token=ref-old" in body
        return httpx.Response(200, json={
            "access_token": "acc-new", "refresh_token": "ref-new",
            "expires_in": 86400, "token_type": "bearer"})
    http = httpx.Client(transport=httpx.MockTransport(handler))
    assert ensure_fresh_token(user["id"], http_client=http) == "acc-new"
    conn = db.get_garmin_connection(user["id"])
    assert conn["refresh_token"] == "ref-new"
    assert conn["garmin_user_id"] == "garmin-user-1"
    # Fresh now: no second refresh call needed.
    assert ensure_fresh_token(user["id"], http_client=http) == "acc-new"


def test_disconnect_deregisters_and_deletes(client, monkeypatch):
    user = _connected_user(client)
    seen = {}
    monkeypatch.setattr(
        "app.main.garmin_delete_registration",
        lambda token: seen.setdefault("token", token) or True)
    r = client.post("/garmin/disconnect", follow_redirects=False)
    assert r.status_code == 303
    assert seen["token"] == "acc-1"
    assert db.get_garmin_connection(user["id"]) is None


def test_account_deletion_removes_garmin_connection(client):
    user = _connected_user(client)
    db.delete_user(user["id"])
    assert db.get_garmin_connection(user["id"]) is None
    assert db.get_garmin_connection_by_garmin_user_id(
        "garmin-user-1") is None


def test_settings_and_privacy_describe_garmin_sync(client):
    _connected_user(client)
    r = client.get("/settings")
    assert "not backfilled" in r.text
    r = client.get("/privacy")
    assert "Garmin" in r.text and "activity files" in r.text
