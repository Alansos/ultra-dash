"""Tests for the COROS auto-sync slice.

No real COROS credentials are used anywhere here: the OAuth endpoints
and the MCP server are mocked with httpx MockTransport, and the sync
itself runs against a fake MCP client returning a byte-built FIT file
(the same fixture builder as the slice-11 FIT tests).
"""

import base64
import hashlib
import json
import time
from datetime import date
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.coros_mcp import (CorosMcpClient, CorosMcpError, extract_fit_files,
                           parse_sport_records)
from app.coros_oauth import (CorosOAuthError, authorization_url,
                             code_challenge, exchange_code, new_code_verifier,
                             refresh_tokens, register_client, revoke_token,
                             token_expired)
from app.coros_sync import (CorosNotConnected, CorosSyncError,
                            sync_recent_activities, sync_summary_text)
from app.main import app
from test_fit_upload import _build_fit

FIT_BYTES = _build_fit()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _register(client):
    client.post("/register", data={"email": "alan@test.com", "password": "password123"})


def _save_connection(user_id, access="tok-access", refresh="tok-refresh",
                     expires_in=30 * 24 * 3600, client_id="cid-1",
                     redirect_uri="http://testserver/coros/callback"):
    db.save_coros_connection(user_id, {
        "access_token": access,
        "refresh_token": refresh,
        "expires_at": int(time.time()) + expires_in,
    }, client_id, redirect_uri)


def _user_id(client):
    from app.auth import get_user_by_email
    return get_user_by_email("alan@test.com")["id"]


class FakeMcpClient:
    """Stand-in for CorosMcpClient: lists canned activities and serves
    their FIT files by labelId.

    activities: record dicts as list_activities returns them
    ({"label_id", "sport_type", "date", ...}). Only activities whose
    date falls inside the requested chunk are returned, like the real
    server. downloads: {label_id: file dict} as download_fit_files
    returns it ({"data": bytes} or {"data": None, "url": str}); a label
    with no entry gets FIT_BYTES. fail_labels: labels whose download
    raises CorosMcpError. limit_labels: labels whose download raises
    a daily-cap CorosMcpError. urls: {url: bytes} for
    download_file_bytes. list_calls / download_calls record every call
    for assertions; date_range_download_calls records any
    download_fit_files call made with a date range (the sync must
    never make one).
    """

    def __init__(self, activities, downloads=None, fail_labels=None,
                 limit_labels=None, urls=None):
        self.activities = list(activities)
        self.downloads = downloads or {}
        self.fail_labels = set(fail_labels or [])
        self.limit_labels = set(limit_labels or [])
        self.urls = urls or {}
        self.list_calls = []
        self.download_calls = []
        self.date_range_download_calls = []
        self.initialized = False

    def initialize(self):
        self.initialized = True

    def list_activities(self, start_date=None, end_date=None, limit=20):
        self.list_calls.append((start_date, end_date, limit))
        found = []
        for activity in self.activities:
            day = (activity.get("date") or "").replace("-", "")
            if day:
                if start_date and day < start_date:
                    continue
                if end_date and day > end_date:
                    continue
            found.append(dict(activity))
        return found[:limit]

    def download_fit_files(self, label_id=None, sport_type=None, limit=5,
                       start_date=None, end_date=None):
        if start_date is not None or end_date is not None:
            self.date_range_download_calls.append((start_date, end_date))
        self.download_calls.append((label_id, sport_type))
        if label_id in self.fail_labels:
            raise CorosMcpError(f"download failed for {label_id}")
        if label_id in self.limit_labels:
            raise CorosMcpError(
            "FIT download limit reached: 50 files per day")
        entry = self.downloads.get(label_id)
        if entry is None:
            return [{"label_id": label_id, "filename": None,
                     "data": FIT_BYTES, "url": None}]
        return [dict(entry)]

    def download_file_bytes(self, url):
        return self.urls[url]

def _mock_oauth(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


# ---------------------------------------------------------------------------
# OAuth helpers
# ---------------------------------------------------------------------------

def test_pkce_challenge_is_s256_of_verifier():
    verifier = new_code_verifier()
    expected = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    assert code_challenge(verifier) == expected
    assert len(verifier) >= 43


def test_authorization_url_has_required_params():
    url = authorization_url("cid-1", "http://127.0.0.1:8000/coros/callback",
                            "state-1", "challenge-1")
    assert url.startswith("https://mcpus.coros.com/oauth2/authorize?")
    qs = parse_qs(urlparse(url).query)
    assert qs["response_type"] == ["code"]
    assert qs["client_id"] == ["cid-1"]
    assert qs["scope"] == ["openid mcp.tools offline_access"]
    assert qs["code_challenge_method"] == ["S256"]
    assert qs["resource"] == ["https://mcpus.coros.com/mcp"]


def test_register_client_returns_client_id():
    def handler(request):
        assert request.url.path == "/connect/register"
    # Registration is a JSON API (RFC 7591) — a form-encoded body gets
    # a 400 JSON parse error from COROS. Assert the real wire shape.
        assert request.headers["Content-Type"] == "application/json"
        body = json.loads(request.content)
        assert body["redirect_uris"] == ["http://127.0.0.1:8000/coros/callback"]
        assert body["grant_types"] == ["authorization_code", "refresh_token"]
        return httpx.Response(201, json={"client_id": "abc-123"})

    assert register_client("http://127.0.0.1:8000/coros/callback",
                           http_client=_mock_oauth(handler)) == "abc-123"


def test_register_client_without_client_id_raises():
    def handler(request):
        return httpx.Response(200, json={})
    with pytest.raises(CorosOAuthError):
        register_client("http://127.0.0.1:8000/coros/callback",
                        http_client=_mock_oauth(handler))


def test_exchange_code_normalizes_tokens():
    def handler(request):
        return httpx.Response(200, json={
            "access_token": "at", "refresh_token": "rt",
            "expires_in": 3600, "token_type": "Bearer"})
    tokens = exchange_code("cid-1", "code-1", "http://x/cb", "verifier-1",
                           http_client=_mock_oauth(handler))
    assert tokens["access_token"] == "at"
    assert tokens["refresh_token"] == "rt"
    assert abs(tokens["expires_at"] - (int(time.time()) + 3600)) < 5


def test_exchange_code_error_raises():
    def handler(request):
        return httpx.Response(400, json={"error": "invalid_grant"})
    with pytest.raises(CorosOAuthError):
        exchange_code("cid-1", "bad-code", "http://x/cb", "verifier-1",
                      http_client=_mock_oauth(handler))


def test_refresh_tokens_keeps_old_refresh_when_response_omits_it():
    def handler(request):
        return httpx.Response(200, json={"access_token": "at2", "expires_in": 60})
    tokens = refresh_tokens("cid-1", "old-rt", http_client=_mock_oauth(handler))
    assert tokens["access_token"] == "at2"
    assert tokens["refresh_token"] == "old-rt"


def test_token_expired():
    assert token_expired({"expires_at": int(time.time()) - 10})
    assert token_expired({"expires_at": int(time.time()) + 60})  # inside leeway
    assert not token_expired({"expires_at": int(time.time()) + 3600})


def test_revoke_token_returns_false_on_error():
    def handler(request):
        return httpx.Response(400, json={"error": "invalid_token"})
    assert revoke_token("cid-1", "dead", http_client=_mock_oauth(handler)) is False


# ---------------------------------------------------------------------------
# MCP client parsing + transport
# ---------------------------------------------------------------------------

SPORT_TEXT = """Sport Records — 2026-09-19 to 2026-10-18 (2 records)
1. Sport(9807) — 2026-10-03
   Duration: 2:12:38 | Distance: 12.03 km
   Average Pace: 11:01 /km
2. Sport(100) — 2026-10-01
   Duration: 1:00:00 | Distance: 12.00 km
   Average Pace: 5:00 /km
"""


def test_parse_sport_records_from_text_summary():
    result = {"content": [{"type": "text", "text": SPORT_TEXT}]}
    records = parse_sport_records(result)
    assert len(records) == 2
    assert records[0]["date"] == "2026-10-03"
    assert records[0]["distance_km"] == 12.03
    assert records[0]["duration_s"] == 2 * 3600 + 12 * 60 + 38
    assert records[1]["date"] == "2026-10-01"


def test_parse_sport_records_from_structured_content():
    result = {"structuredContent": {"records": [
        {"labelId": "111", "sportType": 100, "date": "2026-10-03",
         "distanceKm": 12.03, "durationSeconds": 7958},
        {"labelId": "222", "sportType": 100, "date": "2026-10-01"},
    ]}}
    records = parse_sport_records(result)
    assert [r["label_id"] for r in records] == ["111", "222"]
    assert records[0]["sport_type"] == 100
    assert records[0]["distance_km"] == 12.03


def test_extract_fit_files_from_resource_blob():
    blob = base64.b64encode(FIT_BYTES).decode("ascii")
    result = {"content": [{"type": "resource", "resource": {
        "uri": "coros://fit/123", "mimeType": "application/octet-stream",
        "blob": blob}}]}
    files = extract_fit_files(result)
    assert len(files) == 1
    assert files[0]["data"] == FIT_BYTES


def test_extract_fit_files_from_json_download_urls():
    text = json.dumps([{"labelId": "9", "sportType": 100,
                        "fileUrl": "https://example.com/9.fit"}])
    result = {"content": [{"type": "text", "text": text}]}
    files = extract_fit_files(result)
    assert len(files) == 1
    assert files[0]["label_id"] == "9"
    assert files[0]["url"] == "https://example.com/9.fit"
    assert files[0]["data"] is None


def _mcp_handler(request):
    """A tiny fake COROS MCP server over MockTransport."""
    assert request.url.path == "/mcp", f"wrong MCP path: {request.url.path}"
    payload = json.loads(request.content)
    method = payload.get("method")
    if method == "initialize":
        return httpx.Response(200, json={
            "jsonrpc": "2.0", "id": payload.get("id"),
            "result": {"protocolVersion": "2025-03-26", "capabilities": {},
                       "serverInfo": {"name": "coros", "version": "1"}}})
    if method == "notifications/initialized":
        return httpx.Response(202)
    if method == "tools/call":
        name = payload["params"]["name"]
        if name == "querySportRecords":
            return httpx.Response(200, json={
                "jsonrpc": "2.0", "id": payload["id"],
                "result": {"content": [{"type": "text", "text": SPORT_TEXT}]}})
        if name == "downloadActivityFitFiles":
            blob = base64.b64encode(FIT_BYTES).decode("ascii")
            return httpx.Response(200, json={
                "jsonrpc": "2.0", "id": payload["id"],
                "result": {"content": [{"type": "resource", "resource": {
                    "uri": "coros://fit/123",
                    "mimeType": "application/octet-stream", "blob": blob}}]}})
    return httpx.Response(200, json={
        "jsonrpc": "2.0", "id": payload.get("id"),
        "error": {"code": -32601, "message": "Method not found"}})


def _mock_mcp_client():
    http = httpx.Client(transport=httpx.MockTransport(_mcp_handler))
    return CorosMcpClient("tok", http_client=http)


def test_mcp_client_list_activities():
    client = _mock_mcp_client()
    records = client.list_activities(start_date="20260919", end_date="20261018")
    assert len(records) == 2
    assert records[0]["date"] == "2026-10-03"


def test_mcp_client_download_fit_files():
    client = _mock_mcp_client()
    files = client.download_fit_files(start_date="20261001", end_date="20261007")
    assert len(files) == 1
    assert files[0]["data"] == FIT_BYTES


def test_mcp_client_sse_response():
    def handler(request):
        payload = json.loads(request.content)
        body = ("event: message\ndata: " + json.dumps({
            "jsonrpc": "2.0", "id": payload.get("id"),
            "result": {"protocolVersion": "2025-03-26", "capabilities": {},
                       "serverInfo": {"name": "coros", "version": "1"}}}) + "\n\n")
        return httpx.Response(200, content=body,
                              headers={"content-type": "text/event-stream"})
    http = httpx.Client(transport=httpx.MockTransport(handler))
    client = CorosMcpClient("tok", http_client=http)
    client.initialize()  # must not raise on the SSE shape


def test_mcp_client_error_raises():
    def handler(request):
        return httpx.Response(200, json={
            "jsonrpc": "2.0", "id": 1,
            "error": {"code": -32000, "message": "boom"}})
    http = httpx.Client(transport=httpx.MockTransport(handler))
    client = CorosMcpClient("tok", http_client=http)
    with pytest.raises(CorosMcpError):
        client.initialize()


def test_mcp_client_unauthorized_raises():
    def handler(request):
        return httpx.Response(401, text="unauthorized")
    http = httpx.Client(transport=httpx.MockTransport(handler))
    client = CorosMcpClient("bad-tok", http_client=http)
    with pytest.raises(CorosMcpError, match="401"):
        client.initialize()


# ---------------------------------------------------------------------------
# Sync orchestration
# ---------------------------------------------------------------------------

def test_sync_imports_mocked_fit_activity(client):
    _register(client)
    client.post("/threshold-pace", data={"threshold_pace": "5:00"})
    user_id = _user_id(client)
    _save_connection(user_id)
    fake = FakeMcpClient([{"label_id": "123", "sport_type": 100,
                           "date": "2026-11-27"}])
    summary = sync_recent_activities(user_id, client_factory=lambda token: fake,
                                     today=date(2026, 11, 27))
    assert summary == {"imported": 1, "skipped": 0, "failed": 0, "errors": [], "sleep_nights": 0, "sleep_errors": [], "hrv_nights": 0, "hrv_errors": [], "fitness_errors": []}
    # The download went by labelId, not by date range.
    assert fake.download_calls == [("123", 100)]
    acts = db.get_all_activities()
    assert len(acts) == 1
    assert acts[0]["filename"] == "coros_123.fit"
    # Grade-adjusted for the fixture's 0.5% climb (see test_fit_upload.py).
    assert abs(acts[0]["ngp_s_per_km"] - 292) < 3
    assert abs(acts[0]["rtss"] - 105.5) < 3


def test_duplicate_sync_does_not_duplicate_rows(client):
    _register(client)
    user_id = _user_id(client)
    _save_connection(user_id)
    activity = {"label_id": "123", "sport_type": 100, "date": "2026-11-27"}
    first_fake = FakeMcpClient([activity])
    first = sync_recent_activities(user_id, client_factory=lambda t: first_fake,
                                   today=date(2026, 11, 27))
    second_fake = FakeMcpClient([activity])
    second = sync_recent_activities(user_id, client_factory=lambda t: second_fake,
                                    today=date(2026, 11, 27))
    assert first["imported"] == 1
    assert second["imported"] == 0
    assert second["skipped"] == 1
    # The second sync lists the activity again but never downloads it:
    # the skip happens on the list, before any download call.
    assert second_fake.download_calls == []
    assert len(db.get_all_activities()) == 1


def test_sync_via_download_url(client):
    _register(client)
    user_id = _user_id(client)
    _save_connection(user_id)
    fake = FakeMcpClient(
        [{"label_id": "9", "sport_type": 100, "date": "2026-11-27"}],
        downloads={"9": {"data": None, "url": "https://example.com/9.fit"}},
        urls={"https://example.com/9.fit": FIT_BYTES})
    summary = sync_recent_activities(user_id, client_factory=lambda t: fake,
                                     today=date(2026, 11, 27))
    assert summary["imported"] == 1
    acts = db.get_all_activities()
    assert acts[0]["filename"] == "coros_9.fit"


def test_sync_garbage_fit_counts_as_failed(client):
    _register(client)
    user_id = _user_id(client)
    _save_connection(user_id)
    fake = FakeMcpClient(
        [{"label_id": "bad", "sport_type": 100, "date": "2026-11-27"}],
        downloads={"bad": {"data": b"not a fit file", "url": None}})
    summary = sync_recent_activities(user_id, client_factory=lambda t: fake,
                                     today=date(2026, 11, 27))
    assert summary == {"imported": 0, "skipped": 0, "failed": 1, "errors": [], "sleep_nights": 0, "sleep_errors": [], "hrv_nights": 0, "hrv_errors": [], "fitness_errors": []}
    assert db.get_all_activities() == []

def test_sync_requires_connection(client):
    _register(client)
    with pytest.raises(CorosNotConnected):
        sync_recent_activities(_user_id(client))


def test_sync_refreshes_expired_token(client, monkeypatch):
    _register(client)
    user_id = _user_id(client)
    _save_connection(user_id, expires_in=-60)  # already expired
    refreshed = {"access_token": "tok-new", "refresh_token": "rt-new",
                 "expires_at": int(time.time()) + 3600}
    monkeypatch.setattr("app.coros_sync.refresh_tokens",
                        lambda *a, **k: refreshed)
    seen = {}
    def factory(token):
        seen["token"] = token
        return FakeMcpClient([])
    summary = sync_recent_activities(user_id, client_factory=factory)
    assert seen["token"] == "tok-new"
    assert summary["imported"] == 0
    assert db.get_coros_connection(user_id)["access_token"] == "tok-new"


def test_sync_summary_text():
    assert sync_summary_text({"imported": 2, "skipped": 1, "failed": 0, "errors": []}) == \
        "COROS sync: 2 new runs from COROS, 1 already imported."
    assert sync_summary_text({"imported": 0, "skipped": 0, "failed": 0, "errors": []}) == \
        "COROS sync: nothing new since your last sync."


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

def test_oauth_callback_stores_token(client, monkeypatch):
    _register(client)
    monkeypatch.setattr("app.main.register_client", lambda redirect_uri: "cid-1")
    r = client.get("/coros/connect", follow_redirects=False)
    assert r.status_code == 303
    state = parse_qs(urlparse(r.headers["location"]).query)["state"][0]

    monkeypatch.setattr("app.main.exchange_code", lambda *a, **k: {
        "access_token": "at", "refresh_token": "rt",
        "expires_at": int(time.time()) + 3600})
    r = client.get(f"/coros/callback?code=code-1&state={state}", follow_redirects=False)
    assert r.status_code == 303
    conn = db.get_coros_connection(_user_id(client))
    assert conn is not None
    assert conn["access_token"] == "at"
    assert conn["client_id"] == "cid-1"
    r = client.get("/")
    assert "COROS connected" in r.text


def test_oauth_callback_rejects_wrong_state(client, monkeypatch):
    _register(client)
    monkeypatch.setattr("app.main.register_client", lambda redirect_uri: "cid-1")
    client.get("/coros/connect", follow_redirects=False)
    monkeypatch.setattr("app.main.exchange_code", lambda *a, **k: {
        "access_token": "at", "refresh_token": "rt", "expires_at": 0})
    r = client.get("/coros/callback?code=code-1&state=wrong", follow_redirects=False)
    assert r.status_code == 303
    assert db.get_coros_connection(_user_id(client)) is None


def test_oauth_connect_requires_login(client):
    r = client.get("/coros/connect", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/login"


def test_sync_route_shows_summary(client, monkeypatch):
    _register(client)
    user_id = _user_id(client)
    _save_connection(user_id)
    monkeypatch.setattr("app.main.sync_recent_activities", lambda user_id: {
        "imported": 2, "skipped": 1, "failed": 0, "errors": []})
    r = client.post("/coros/sync", follow_redirects=False)
    assert r.status_code == 303
    r = client.get("/")
    assert "COROS sync: 2 new runs from COROS, 1 already imported." in r.text


def test_sync_route_without_connection(client):
    _register(client)
    r = client.post("/coros/sync", follow_redirects=False)
    assert r.status_code == 303
    r = client.get("/")
    assert "Connect your COROS account first." in r.text


def test_disconnect_removes_connection(client, monkeypatch):
    _register(client)
    user_id = _user_id(client)
    _save_connection(user_id)
    monkeypatch.setattr("app.main.revoke_token", lambda *a, **k: True)
    r = client.post("/coros/disconnect", follow_redirects=False)
    assert r.status_code == 303
    assert db.get_coros_connection(user_id) is None
    r = client.get("/")
    assert "Connect COROS" in r.text


def test_dashboard_shows_connect_card_when_disconnected(client):
    _register(client)
    r = client.get("/")
    assert "Connect COROS" in r.text
    assert "Sync now" not in r.text


def test_dashboard_shows_sync_button_when_connected(client):
    _register(client)
    _save_connection(_user_id(client))
    r = client.get("/")
    assert "Sync now" in r.text
    r = client.get("/settings")
    assert "Connected to your COROS account" in r.text

SPORT_TEXT_REAL = """Sport Records - 2026-10-27 to 2026-11-26 (20 records)
========================

1. Outdoor Run - 2026-11-26
   Location: Easy Jog with a Quicker Mile + Strides
   Start Coordinates: 41.813999, -88.347000
   Time Window: startTimestamp=1795680886 | endTimestamp=1795683986
   Duration: 51:37 | Distance: 7.07 km
   Average Pace: 7:18 /km | Avg HR: 146 bpm | Calories: 573 kcal
   LabelId: 482025253696995328 | SportType: 100

2. Indoor Run - 2026-11-25
   Location: Easy Jog @ 2 RPE
   Time Window: startTimestamp=1795595000 | endTimestamp=1795597707
   Duration: 45:00 | Distance: 5.19 km
   Average Pace: 8:40 /km | Avg HR: 136 bpm | Calories: 342 kcal
   LabelId: 482002500034003346 | SportType: 101

3. Outdoor Run - 2026-11-24
   Location: Steady State Interval Run w/ Strides (S ee Description)
   Start Coordinates: 41.813999, -88.347000
   Time Window: startTimestamp=1795525535 | endTimestamp=1795530219
   Duration: 1:18:00 | Distance: 11.58 km
   Average Pace: 6:44 /km | Avg HR: 146 bpm | Calories: 867 kcal
   LabelId: 481983978522313004 | SportType: 100
"""


def test_parse_sport_records_from_real_server_format():
    result = {"content": [{"type": "text", "text": SPORT_TEXT_REAL}]}
    records = parse_sport_records(result)
    assert len(records) == 3
    assert records[0]["date"] == "2026-11-26"
    assert records[0]["label_id"] == "482025253696995328"
    assert records[0]["sport_type"] == 100
    assert records[0]["distance_km"] == 7.07
    assert records[0]["duration_s"] == 51 * 60 + 37
    assert records[1]["sport_type"] == 101
    assert records[1]["duration_s"] == 45 * 60
    assert records[2]["duration_s"] == 1 * 3600 + 18 * 60


def test_parse_sport_records_from_double_encoded_text():
    # Live server, 2026-11-27: the summary arrives as a JSON string
    # (surrounding quotes, literal \n escapes, zero real newlines).
    # The old code saw one giant line and returned []. Same records as
    # the real-format test above, only the encoding differs.
    encoded = json.dumps(SPORT_TEXT_REAL)
    assert "\n" not in encoded  # the encoding is the point of the test
    result = {"content": [{"type": "text", "text": encoded}]}
    records = parse_sport_records(result)
    assert len(records) == 3
    assert records[0]["date"] == "2026-11-26"
    assert records[0]["label_id"] == "482025253696995328"
    assert records[0]["duration_s"] == 51 * 60 + 37


def test_parse_sport_records_from_single_structured_dict():
    # A bare record dict as structuredContent - no list wrapper around
    # it. Without the single-dict fallback this parses to [].
    result = {"structuredContent": {
        "labelId": "482025253696995328", "sportType": 100,
        "date": "2026-11-26", "distanceKm": 7.07,
        "durationSeconds": 51 * 60 + 37}}
    records = parse_sport_records(result)
    assert len(records) == 1
    assert records[0]["label_id"] == "482025253696995328"
    assert records[0]["sport_type"] == 100
    assert records[0]["date"] == "2026-11-26"
    assert records[0]["distance_km"] == 7.07
    assert records[0]["duration_s"] == 51 * 60 + 37


def test_parse_sport_records_from_single_json_text_dict():
    # Same bare record, but as JSON text instead of structuredContent.
    result = {"content": [{"type": "text", "text": json.dumps({
        "labelId": "482025253696995328", "sportType": 100,
        "date": "2026-11-26", "distanceKm": 7.07,
        "durationSeconds": 51 * 60 + 37})}]}
    records = parse_sport_records(result)
    assert len(records) == 1
    assert records[0]["label_id"] == "482025253696995328"
    assert records[0]["date"] == "2026-11-26"


def test_parse_sport_records_from_result_wrapper():
    # The list under a "result" key, structured or as JSON text.
    wrapped = {"result": [
        {"labelId": "1", "sportType": 100, "date": "2026-11-26"},
        {"labelId": "2", "sportType": 101, "date": "2026-11-25"}]}
    records = parse_sport_records({"structuredContent": wrapped})
    assert [r["label_id"] for r in records] == ["1", "2"]
    assert records[1]["sport_type"] == 101
    records = parse_sport_records(
        {"content": [{"type": "text", "text": json.dumps(wrapped)}]})
    assert [r["label_id"] for r in records] == ["1", "2"]


def test_parse_sport_records_ignores_wrapper_without_record():
    # A dict payload with no record fields is not a record: no
    # fabricated all-None row, the sync just sees an empty list.
    assert parse_sport_records({"structuredContent": {"foo": "bar"}}) == []
    assert parse_sport_records(
        {"content": [{"type": "text", "text": '{"foo": "bar"}'}]}) == []

def test_sync_continues_past_failed_download(client):
    _register(client)
    user_id = _user_id(client)
    _save_connection(user_id)
    fake = FakeMcpClient(
        [{"label_id": "bad", "sport_type": 100, "date": "2026-11-27"},
         {"label_id": "good", "sport_type": 100, "date": "2026-11-27"}],
        fail_labels={"bad"})
    summary = sync_recent_activities(user_id, client_factory=lambda t: fake,
                                     today=date(2026, 11, 27))
    assert summary["imported"] == 1
    assert summary["failed"] == 1
    assert len(summary["errors"]) == 1
    assert fake.download_calls == [("bad", 100), ("good", 100)]
    acts = db.get_all_activities()
    assert [a["filename"] for a in acts] == ["coros_good.fit"]
    # Errors block the last-synced stamp, so the next sync retries.
    assert db.get_coros_connection(user_id)["last_synced_at"] is None


def test_sync_sets_last_synced_on_clean_sync(client):
    _register(client)
    user_id = _user_id(client)
    _save_connection(user_id)
    assert db.get_coros_connection(user_id)["last_synced_at"] is None
    fake = FakeMcpClient([{"label_id": "123", "sport_type": 100,
                           "date": "2026-11-27"}])
    summary = sync_recent_activities(user_id, client_factory=lambda t: fake,
                                     today=date(2026, 11, 27))
    assert summary["errors"] == []
    assert db.get_coros_connection(user_id)["last_synced_at"] is not None


def test_sync_lists_in_seven_day_chunks(client):
    _register(client)
    user_id = _user_id(client)
    _save_connection(user_id)
    fake = FakeMcpClient([])
    summary = sync_recent_activities(user_id, client_factory=lambda t: fake,
                                     today=date(2026, 11, 27))
    assert summary == {"imported": 0, "skipped": 0, "failed": 0, "errors": [], "sleep_nights": 0, "sleep_errors": [], "hrv_nights": 0, "hrv_errors": [], "fitness_errors": []}
    assert fake.list_calls == [
        ("20261028", "20261103", 20),
        ("20261104", "20261110", 20),
        ("20261111", "20261117", 20),
        ("20261118", "20261124", 20),
        ("20261125", "20261127", 20),
        # The 7-day safety-net re-list: one extra chunk on every sync.
        ("20261121", "20261127", 20),
    ]
    assert fake.download_calls == []


def test_sync_skips_activity_without_label_id(client):
    _register(client)
    user_id = _user_id(client)
    _save_connection(user_id)
    fake = FakeMcpClient([{"label_id": None, "sport_type": 100,
                           "date": "2026-11-27"}])
    summary = sync_recent_activities(user_id, client_factory=lambda t: fake,
                                     today=date(2026, 11, 27))
    assert summary["imported"] == 0
    assert summary["failed"] == 1
    assert len(summary["errors"]) == 1
    # No download is attempted: without an id there is nothing to
    # download by, and the date-range download path is dead.
    assert fake.download_calls == []


def test_sync_caps_downloads_at_max_files(client):
    _register(client)
    user_id = _user_id(client)
    _save_connection(user_id)
    fake = FakeMcpClient(
        [{"label_id": "one", "sport_type": 100, "date": "2026-11-27"},
         {"label_id": "two", "sport_type": 100, "date": "2026-11-27"}])
    summary = sync_recent_activities(user_id, client_factory=lambda t: fake,
                                     today=date(2026, 11, 27), max_files=1)
    assert summary["imported"] == 1
    assert fake.download_calls == [("one", 100)]
    assert len(db.get_all_activities()) == 1


def test_sync_stops_after_fit_limit_error(client):
    # The daily FIT cap, hit mid-list: the sync stops right there -
    # no further downloads, and no further chunk listings either.
    # The remaining records stay for the next sync after the cap
    # resets (the error blocks the last-synced stamp).
    _register(client)
    user_id = _user_id(client)
    _save_connection(user_id)
    fake = FakeMcpClient(
        [{"label_id": "a", "sport_type": 100, "date": "2026-10-28"},
         {"label_id": "cap", "sport_type": 100, "date": "2026-10-29"},
         {"label_id": "b", "sport_type": 100, "date": "2026-10-30"},
         {"label_id": "c", "sport_type": 100, "date": "2026-11-12"},
         {"label_id": "d", "sport_type": 100, "date": "2026-11-27"}],
        limit_labels={"cap"})
    summary = sync_recent_activities(user_id, client_factory=lambda t: fake,
                                     today=date(2026, 11, 27))
    assert summary["imported"] == 1
    assert summary["failed"] == 1
    assert summary["errors"] == ["FIT download limit reached: 50 files per day"]
    # "b", "c" and "d" are never attempted.
    assert fake.download_calls == [("a", 100), ("cap", 100)]
    # Only the first chunk is listed: the sync stops instead of
    # listing the remaining four chunks of the 30-day window.
    assert fake.list_calls == [("20261028", "20261103", 20)]
    assert db.get_coros_connection(user_id)["last_synced_at"] is None


def test_sync_never_downloads_by_date_range(client):
    # The date-range form of downloadActivityFitFiles fails live on
    # COROS's side ("tool call anomalies detected", 2026-11-27), so
    # the sync must never call it - not even for records the list
    # returned without an id. Pin that across a multi-chunk window.
    _register(client)
    user_id = _user_id(client)
    _save_connection(user_id)
    fake = FakeMcpClient(
        [{"label_id": None, "sport_type": 100, "date": "2026-10-29"},
         {"label_id": None, "sport_type": 100, "date": "2026-11-12"},
         {"label_id": "ok", "sport_type": 100, "date": "2026-11-27"},
         {"label_id": None, "sport_type": 100, "date": "2026-11-27"}])
    summary = sync_recent_activities(user_id, client_factory=lambda t: fake,
                                     today=date(2026, 11, 27))
    assert summary["imported"] == 1
    assert summary["failed"] == 3
    assert fake.date_range_download_calls == []
    assert fake.download_calls == [("ok", 100)]