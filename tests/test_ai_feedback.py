"""Tests for the AI run feedback slice: an on-demand "Get AI feedback"
button on the activity page that sends a SUMMARY of the run to OpenAI
and stores short coach-like feedback.

The OpenAI API is always mocked here - no test calls the real API, and
no API key is committed. The summary must contain the run's numbers
and never raw GPS points, lat/lon, or filenames.
"""

import json
from datetime import date

import httpx
import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.ai_feedback import (
    AIFeedbackError,
    AIFeedbackNotConfigured,
    MODEL,
    build_run_summary,
    request_ai_feedback,
)
from app.auth import get_user_by_email
from app.db import (
    get_activity_by_id,
    get_ai_feedback,
    get_activities_for_user,
    insert_activity,
    set_ai_feedback,
)
from app.main import app


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _register(client, email="alan@test.com"):
    client.post("/register", data={"email": email, "password": "password123"})
    return get_user_by_email(email)


def _seed_run(user_id, day=None, **overrides):
    day = day or date.today()
    parsed = {
        "start_time": f"{day}T08:00:00",
        "distance_km": 50.0,
        "duration_s": 19800.0,
        "elev_gain_m": 1250.0,
        "ngp_s_per_km": 380.0,
        "rtss": 320.0,
        "ngp_first_half_s_per_km": 370.0,
        "ngp_second_half_s_per_km": 401.0,
    }
    parsed.update(overrides)
    insert_activity("run-1.gpx", parsed, user_id)
    return get_activities_for_user(user_id)[0]["id"]


def _resp(status, payload):
    """An httpx.Response with a request attached, so raise_for_status()
    works - a bare Response has no request and raise_for_status raises
    RuntimeError instead of the real HTTP error."""
    req = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
    return httpx.Response(status, json=payload, request=req)


def _ok_response(text):
    return _resp(200, {
        "choices": [{"message": {"role": "assistant", "content": text}}]})


def _mock_client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


# --- migration + storage ---

def test_migration_adds_ai_feedback_column(tmp_path):
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    conn = db.get_connection()
    cols = [r[1] for r in conn.execute("PRAGMA table_info(activities)").fetchall()]
    conn.close()
    assert "ai_feedback" in cols


def test_set_and_get_ai_feedback(client):
    user = _register(client)
    run_id = _seed_run(user["id"])
    assert get_ai_feedback(run_id) is None
    updated = set_ai_feedback(run_id, "  Solid run.  ")
    assert updated["ai_feedback"] == "Solid run."
    assert get_ai_feedback(run_id) == "Solid run."
    set_ai_feedback(run_id, "   ")
    assert get_ai_feedback(run_id) is None


# --- summary: numbers in, GPS out ---

def test_build_run_summary_contains_the_numbers(client):
    user = _register(client)
    run_id = _seed_run(user["id"])
    a = get_activity_by_id(run_id)
    summary = build_run_summary(a, threshold_pace_s_per_km=282.0)
    assert summary["distance_km"] == 50.0
    assert summary["duration_h"] == 5.5
    assert summary["avg_pace"] == "6:36"
    assert summary["ngp"] == "6:20"
    assert summary["rtss"] == 320
    assert summary["fade_pct"] == 8.4
    assert summary["vert_m"] == 1250
    assert summary["threshold_pace"] == "4:42"
    assert "50.0 km" in summary["text"]
    assert "6:20" in summary["text"]
    assert "320" in summary["text"]


def test_request_body_has_no_gps_or_raw_data(client):
    user = _register(client)
    run_id = _seed_run(user["id"])
    a = get_activity_by_id(run_id)
    # Junk GPS-ish fields that must NOT leak into the request.
    a["filename"] = "run-41.7--88.3.gpx"
    a["position_lat"] = 41.7
    a["position_long"] = -88.3
    a["points"] = [{"lat": 41.7, "lon": -88.3}]
    summary = build_run_summary(a, threshold_pace_s_per_km=282.0)
    seen = {}

    def handler(request):
        seen["body"] = request.content.decode()
        return _ok_response("Good run.")

    feedback = request_ai_feedback(
        summary, api_key="test-key", http_client=_mock_client(handler))
    assert feedback == "Good run."
    body = json.loads(seen["body"])
    assert body["model"] == MODEL
    blob = seen["body"]
    assert "position_lat" not in blob
    assert "position_long" not in blob
    assert '"points"' not in blob
    assert "41.7" not in blob
    assert "88.3" not in blob
    assert "run-1.gpx" not in blob
    assert "run-41.7" not in blob
    assert "50.0 km" in blob
    assert "320" in blob


# --- API call: success, missing key, failure ---

def test_request_ai_feedback_success():
    summary = build_run_summary(
        {"distance_km": 20.0, "duration_s": 7200.0, "elev_gain_m": 100.0,
         "ngp_s_per_km": 360.0, "rtss": 150.0}, threshold_pace_s_per_km=282.0)

    def handler(request):
        assert request.url.path == "/v1/chat/completions"
        assert request.headers["authorization"] == "Bearer test-key"
        return _ok_response("  Nice and steady.  ")

    assert request_ai_feedback(
        summary, api_key="test-key",
        http_client=_mock_client(handler)) == "Nice and steady."


def test_request_ai_feedback_missing_key(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    summary = build_run_summary(
        {"distance_km": 20.0, "duration_s": 7200.0})

    def handler(request):
        raise AssertionError("API must not be called without a key")

    with pytest.raises(AIFeedbackNotConfigured):
        request_ai_feedback(summary, http_client=_mock_client(handler))


def test_request_ai_feedback_api_500():
    summary = build_run_summary(
        {"distance_km": 20.0, "duration_s": 7200.0})

    def handler(request):
        return _resp(500, {"error": "boom"})

    with pytest.raises(AIFeedbackError):
        request_ai_feedback(
            summary, api_key="test-key", http_client=_mock_client(handler))


def test_request_ai_feedback_bad_payload():
    summary = build_run_summary(
        {"distance_km": 20.0, "duration_s": 7200.0})

    def handler(request):
        return _resp(200, {"choices": []})

    with pytest.raises(AIFeedbackError):
        request_ai_feedback(
            summary, api_key="test-key", http_client=_mock_client(handler))


def test_request_ai_feedback_timeout():
    summary = build_run_summary(
        {"distance_km": 20.0, "duration_s": 7200.0})

    def handler(request):
        raise httpx.ConnectTimeout("slow", request=request)

    with pytest.raises(AIFeedbackError):
        request_ai_feedback(
            summary, api_key="test-key", http_client=_mock_client(handler))


# --- route + page ---

def test_ai_feedback_route_requires_login(client):
    user = _register(client)
    run_id = _seed_run(user["id"])
    client.get("/logout")
    r = client.post(f"/activities/{run_id}/ai-feedback",
                    follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/login"


def test_ai_feedback_route_404_for_other_users_activity(client):
    user = _register(client)
    run_id = _seed_run(user["id"])
    client.get("/logout")
    _register(client, email="bob@test.com")
    r = client.post(f"/activities/{run_id}/ai-feedback",
                    follow_redirects=False)
    assert r.status_code == 404


def test_route_stores_feedback_and_shows_it(client, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    user = _register(client)
    run_id = _seed_run(user["id"])

    def fake_post(url, json=None, headers=None, timeout=None):
        return _ok_response("Strong run - your fade was only 8.4%.")

    monkeypatch.setattr("app.ai_feedback.httpx.post", fake_post)
    r = client.post(f"/activities/{run_id}/ai-feedback",
                    follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == f"/activities/{run_id}"
    assert get_ai_feedback(run_id) == "Strong run - your fade was only 8.4%."
    r = client.get(f"/activities/{run_id}")
    assert r.status_code == 200
    assert "AI feedback ready." in r.text
    assert "Strong run - your fade was only 8.4%." in r.text
    assert "Refresh AI feedback" in r.text
    assert "Get AI feedback" not in r.text


def test_route_missing_key(client, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    user = _register(client)
    run_id = _seed_run(user["id"])
    r = client.post(f"/activities/{run_id}/ai-feedback",
                    follow_redirects=False)
    assert r.status_code == 303
    assert get_ai_feedback(run_id) is None
    r = client.get(f"/activities/{run_id}")
    assert "AI feedback is not set up yet" in r.text
    assert "Get AI feedback" in r.text


def test_route_api_failure_is_friendly_not_500(client, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    user = _register(client)
    run_id = _seed_run(user["id"])

    def fake_post(url, json=None, headers=None, timeout=None):
        return _resp(500, {"error": "boom"})

    monkeypatch.setattr("app.ai_feedback.httpx.post", fake_post)
    r = client.post(f"/activities/{run_id}/ai-feedback",
                    follow_redirects=False)
    assert r.status_code == 303
    assert get_ai_feedback(run_id) is None
    r = client.get(f"/activities/{run_id}")
    assert r.status_code == 200
    assert "Could not get AI feedback" in r.text


def test_route_refresh_overwrites_stored_feedback(client, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    user = _register(client)
    run_id = _seed_run(user["id"])
    set_ai_feedback(run_id, "Old feedback.")

    def fake_post(url, json=None, headers=None, timeout=None):
        return _ok_response("New feedback.")

    monkeypatch.setattr("app.ai_feedback.httpx.post", fake_post)
    r = client.post(f"/activities/{run_id}/ai-feedback",
                    follow_redirects=False)
    assert r.status_code == 303
    assert get_ai_feedback(run_id) == "New feedback."
    r = client.get(f"/activities/{run_id}")
    assert "New feedback." in r.text
    assert "Old feedback." not in r.text
