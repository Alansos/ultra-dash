"""Tests for AI feedback respecting the user's display units.

The summary sent to OpenAI must use the requesting user's own units:
miles + min/mi when users.units is 'mi', km + min/km when it is 'km'
(or unset - the site-wide fallback is 'km'). The model must also be
told to answer in those same units. Nothing else about the payload
changes: the same summarized metrics, never raw GPS.

The OpenAI API is always mocked here - no test calls the real API.
"""

import json
from datetime import date

import httpx
import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.ai_feedback import build_run_summary, request_ai_feedback
from app.auth import get_user_by_email, set_units
from app.db import (
    get_activity_by_id,
    get_ai_feedback,
    get_activities_for_user,
    insert_activity,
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
    req = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
    return httpx.Response(status, json=payload, request=req)


def _ok_response(text):
    return _resp(200, {
        "choices": [{"message": {"role": "assistant", "content": text}}]})


def _mock_client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def _activity(client):
    user = _register(client)
    run_id = _seed_run(user["id"])
    return user, get_activity_by_id(run_id)


def _line_labels(text):
    """The metric labels in a summary text, e.g. ['Distance', ...]."""
    labels = []
    for line in text.splitlines()[1:]:
        labels.append(line.split(":")[0].lstrip("- "))
    return sorted(labels)


# --- (a) payload uses miles when units=mi, km when units=km ---

def test_miles_summary_converts_distance_and_paces(client):
    _, a = _activity(client)
    summary = build_run_summary(a, threshold_pace_s_per_km=282.0,
                                units="mi")
    assert summary["distance"] == 31.1
    assert summary["avg_pace"] == "10:37"
    assert summary["ngp"] == "10:12"
    assert summary["threshold_pace"] == "7:34"
    # Unit-free metrics are untouched by the conversion.
    assert summary["duration_h"] == 5.5
    assert summary["rtss"] == 320
    assert summary["fade_pct"] == 8.4
    assert summary["vert_m"] == 1250
    assert "31.1 mi" in summary["text"]
    assert "10:37 /mi" in summary["text"]
    assert "10:12 /mi" in summary["text"]
    assert "7:34 /mi" in summary["text"]
    assert " km" not in summary["text"]
    assert "/km" not in summary["text"]


def test_km_summary_keeps_km_and_min_per_km(client):
    _, a = _activity(client)
    summary = build_run_summary(a, threshold_pace_s_per_km=282.0,
                                units="km")
    assert summary["distance"] == 50.0
    assert summary["avg_pace"] == "6:36"
    assert summary["ngp"] == "6:20"
    assert summary["threshold_pace"] == "4:42"
    assert "50.0 km" in summary["text"]
    assert "6:36 /km" in summary["text"]
    assert " mi" not in summary["text"]
    assert "/mi" not in summary["text"]


def test_request_body_uses_miles_for_miles_user(client):
    _, a = _activity(client)
    summary = build_run_summary(a, threshold_pace_s_per_km=282.0,
                                units="mi")
    seen = {}

    def handler(request):
        seen["body"] = request.content.decode()
        return _ok_response("Good run.")

    request_ai_feedback(summary, api_key="test-key",
                        http_client=_mock_client(handler))
    assert "31.1 mi" in seen["body"]
    assert "10:37 /mi" in seen["body"]
    assert "50.0 km" not in seen["body"]
    assert "/km" not in seen["body"]


# --- (b) the model is told to answer in the user's units ---

def test_system_prompt_names_miles_for_miles_user(client):
    _, a = _activity(client)
    summary = build_run_summary(a, units="mi")
    system = summary["messages"][0]["content"]
    assert "miles" in system
    assert "minutes per mile" in system
    assert "kilometre" not in system


def test_system_prompt_names_kilometres_for_km_user(client):
    _, a = _activity(client)
    summary = build_run_summary(a, units="km")
    system = summary["messages"][0]["content"]
    assert "kilometres" in system
    assert "minutes per kilometre" in system
    assert "miles" not in system


# --- (c) default when no setting exists is km ---

def test_default_units_is_km(client):
    _, a = _activity(client)
    # No units argument at all: same as the site-wide fallback.
    summary = build_run_summary(a, threshold_pace_s_per_km=282.0)
    assert summary["distance"] == 50.0
    assert "50.0 km" in summary["text"]
    assert "6:36 /km" in summary["text"]


def test_missing_or_unknown_units_fall_back_to_km(client):
    _, a = _activity(client)
    for units in (None, "", "bogus"):
        summary = build_run_summary(a, units=units)
        assert summary["distance"] == 50.0
        assert "50.0 km" in summary["text"]


# --- (d) no new fields: same metrics, only the units change ---

def test_miles_and_km_payloads_carry_the_same_metrics(client):
    _, a = _activity(client)
    bodies = {}
    for units in ("km", "mi"):
        summary = build_run_summary(a, threshold_pace_s_per_km=282.0,
                                    units=units)
        seen = {}

        def handler(request, seen=seen):
            seen["body"] = request.content.decode()
            return _ok_response("Good run.")

        request_ai_feedback(summary, api_key="test-key",
                            http_client=_mock_client(handler))
        bodies[units] = json.loads(seen["body"])

    for body in bodies.values():
        assert set(body) == {"model", "messages", "max_completion_tokens"}
        assert len(body["messages"]) == 2
        for message in body["messages"]:
            assert set(message) == {"role", "content"}
        # No raw GPS or activity internals leak in either payload.
        blob = json.dumps(body)
        assert "position_lat" not in blob
        assert "lat" not in blob
        assert "run-1.gpx" not in blob

    km_text = bodies["km"]["messages"][1]["content"]
    mi_text = bodies["mi"]["messages"][1]["content"]
    # The same metric lines, in the same order of labels - only the
    # numbers and unit suffixes differ.
    assert _line_labels(km_text) == _line_labels(mi_text)
    assert _line_labels(km_text) == [
        "Average pace", "Distance", "Duration", "Elevation gain", "Fade (second-half NGP vs first-half NGP)",
        "NGP (grade-adjusted pace)", "Threshold pace", "rTSS"]


# --- route: the requesting user's setting drives the payload ---

def test_route_sends_miles_when_user_prefers_miles(client, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    user = _register(client)
    set_units(user["id"], "mi")
    run_id = _seed_run(user["id"])
    seen = {}

    def fake_post(url, json=None, headers=None, timeout=None):
        seen["body"] = json
        return _ok_response("Strong run.")

    monkeypatch.setattr("app.ai_feedback.httpx.post", fake_post)
    r = client.post(f"/activities/{run_id}/ai-feedback",
                    follow_redirects=False)
    assert r.status_code == 303
    assert get_ai_feedback(run_id) == "Strong run."
    user_text = seen["body"]["messages"][1]["content"]
    assert "31.1 mi" in user_text
    assert "10:37 /mi" in user_text
    system = seen["body"]["messages"][0]["content"]
    assert "minutes per mile" in system


def test_route_sends_km_for_a_user_with_no_units_set(client, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    user = _register(client)
    run_id = _seed_run(user["id"])
    seen = {}

    def fake_post(url, json=None, headers=None, timeout=None):
        seen["body"] = json
        return _ok_response("Strong run.")

    monkeypatch.setattr("app.ai_feedback.httpx.post", fake_post)
    r = client.post(f"/activities/{run_id}/ai-feedback",
                    follow_redirects=False)
    assert r.status_code == 303
    user_text = seen["body"]["messages"][1]["content"]
    assert "50.0 km" in user_text
    assert "6:36 /km" in user_text
    system = seen["body"]["messages"][0]["content"]
    assert "minutes per kilometre" in system
