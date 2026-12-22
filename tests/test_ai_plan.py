"""Tests for slice A (plan feature): the AI plan generator. The
model gets summarized numbers only, and its reply is checked against
a strict schema before anything is stored - model text never reaches
the database or the calendar unvalidated."""

import copy
import json
import re
from datetime import date

import httpx
import pytest

from app.ai_plan import (
    AIPlanError,
    AIPlanNotConfigured,
    MAX_COMPLETION_TOKENS,
    MODEL,
    OPENAI_API_URL,
    build_plan_inputs,
    plan_summary,
    request_ai_plan,
    validate_plan,
)

TODAY = date(2026, 12, 14)  # a Monday
START = "2026-12-14"


def _step(step_type="run", minutes=30, km=None, target=None, repeats=None):
    return {"type": step_type, "duration_min": minutes,
            "distance_km": km, "target": target, "repeats": repeats}


def _day(day_date, name, kind, km, minutes, steps=None):
    return {"date": day_date, "name": name, "kind": kind, "sport": "run",
            "duration_min": minutes, "distance_km": km,
            "steps": steps if steps is not None else [_step("run", minutes, km)]}


def _good_plan():
    """A valid 4-week plan starting Monday 2026-12-14. Weekly km:
    25, 29, 32, 23 - no week jumps more than 30% over the last."""
    return {
        "name": "Frozen Gnome build",
        "weeks": 4,
        "start_date": START,
        "days": [
            _day("2026-12-14", "Easy 5K", "easy", 5.0, 30),
            _day("2026-12-16", "Intervals", "intervals", 8.0, 45, [
                _step("warmup", 10), _step("interval", 4, None, "5:00/km", 4),
                _step("cooldown", 10)]),
            _day("2026-12-19", "Long run", "long", 12.0, 90),
            _day("2026-12-21", "Easy 6K", "easy", 6.0, 35),
            _day("2026-12-23", "Intervals", "intervals", 9.0, 50, [
                _step("warmup", 10), _step("interval", 4, None, "5:00/km", 5),
                _step("cooldown", 10)]),
            _day("2026-12-26", "Long run", "long", 14.0, 105),
            _day("2026-12-28", "Easy 6K", "easy", 6.0, 35),
            _day("2026-12-30", "Tempo", "tempo", 10.0, 55),
            _day("2027-01-02", "Long run", "long", 16.0, 120),
            _day("2027-01-04", "Easy 5K", "easy", 5.0, 30),
            _day("2027-01-06", "Tempo", "tempo", 8.0, 45),
            _day("2027-01-09", "Long run", "long", 10.0, 75),
        ],
    }


def _activities():
    """Three recent runs with rTSS, for the inputs builder."""
    return [
        {"start_time": "2026-12-01T08:00:00", "distance_km": 10.0,
         "duration_s": 3600, "rtss": 50},
        {"start_time": "2026-12-05T08:00:00", "distance_km": 16.0,
         "duration_s": 6000, "rtss": 90},
        {"start_time": "2026-12-12T08:00:00", "distance_km": 8.0,
         "duration_s": 3000, "rtss": 40},
    ]


def _user(**overrides):
    user = {"threshold_pace_s_per_km": 282, "units": "km"}
    user.update(overrides)
    return user


# ---------------------------------------------------------------------------
# build_plan_inputs
# ---------------------------------------------------------------------------

def test_inputs_numbers_only():
    inputs = build_plan_inputs(
        _user(), _activities(), None,
        {"vo2max": 56, "threshold_pace_s_per_km": 282}, {},
        today=TODAY)
    blob = inputs["text"].lower()
    # Word boundaries: "lon" must not match "Longest", "fit" must not
    # match "Fitness".
    for forbidden in ("lat", "lon", "gps", "filename", "gpx", "fit"):
        assert re.search(rf"\b{forbidden}\b", blob) is None, forbidden
    assert inputs["threshold_pace"] == "4:42"
    assert inputs["vo2max"] == 56
    assert inputs["ctl"] is not None
    assert inputs["km_last_28d"] == 34.0
    assert inputs["longest_km_56d"] == 16.0
    assert inputs["messages"][0]["role"] == "system"
    assert inputs["messages"][1]["role"] == "user"


def test_inputs_weeks_explicit_and_race_date_optional():
    inputs = build_plan_inputs(
        _user(race_date="2027-01-09"), [],
        {"race_name": "Stored", "race_date": "2027-01-09",
         "distance_km": 50},
        None, {"weeks": 4, "goal_distance_km": 50}, today=TODAY)
    assert inputs["weeks"] == 4
    assert inputs["start_date"] == START
    assert inputs["ctl"] is None
    # Optional race details are never filled from stored data.
    assert inputs["goal_race"] is None
    assert inputs["goal_race_date"] is None


def test_inputs_defaults_with_no_data():
    inputs = build_plan_inputs({}, [], None, None, {}, today=TODAY)
    assert inputs["weeks"] == 8
    assert inputs["days_per_week"] == 5
    assert inputs["experience"] == "first_ultra"
    assert inputs["start_date"] == START
    assert inputs["messages"]


def test_inputs_miles_units():
    inputs = build_plan_inputs(_user(units="mi"), [], None, None, {},
                               today=TODAY)
    assert inputs["units"] == "mi"
    assert "miles" in inputs["messages"][0]["content"]
    assert "0.0 mi" in inputs["text"]


def test_inputs_form_clamps():
    inputs = build_plan_inputs(
        _user(), [], None, None,
        {"days_per_week": 9, "minutes_per_session": 5,
         "experience": "pro", "start_date": "2026-01-01",
         "weeks": "abc"},
        today=TODAY)
    assert inputs["days_per_week"] == 7
    assert inputs["minutes_per_session"] == 20
    assert inputs["experience"] == "first_ultra"
    # A past start date becomes today.
    assert inputs["start_date"] == START
    assert inputs["weeks"] == 8


def test_inputs_start_date_capped_at_14_days():
    inputs = build_plan_inputs(
        _user(), [], None, None, {"start_date": "2026-12-31"},
        today=TODAY)
    assert inputs["start_date"] == "2026-12-28"


# ---------------------------------------------------------------------------
# validate_plan
# ---------------------------------------------------------------------------

def test_valid_plan_passes():
    plan = _good_plan()
    assert validate_plan(plan, today=TODAY) is plan


def test_weeks_out_of_range():
    for weeks in (3, 17, "twelve"):
        plan = _good_plan()
        plan["weeks"] = weeks
        with pytest.raises(AIPlanError):
            validate_plan(plan, today=TODAY)


def test_start_date_past_and_too_far():
    plan = _good_plan()
    plan["start_date"] = "2026-12-13"
    with pytest.raises(AIPlanError):
        validate_plan(plan, today=TODAY)
    plan = _good_plan()
    plan["start_date"] = "2026-12-29"
    with pytest.raises(AIPlanError):
        validate_plan(plan, today=TODAY)


def test_duplicate_date_and_out_of_order():
    plan = _good_plan()
    plan["days"][1]["date"] = "2026-12-14"
    with pytest.raises(AIPlanError):
        validate_plan(plan, today=TODAY)
    plan = _good_plan()
    plan["days"] = list(reversed(plan["days"]))
    with pytest.raises(AIPlanError):
        validate_plan(plan, today=TODAY)


def test_bad_kind_sport_step_type():
    plan = _good_plan()
    plan["days"][0]["kind"] = "sprint"
    with pytest.raises(AIPlanError):
        validate_plan(plan, today=TODAY)
    plan = _good_plan()
    plan["days"][0]["sport"] = "rowing"
    with pytest.raises(AIPlanError):
        validate_plan(plan, today=TODAY)
    plan = _good_plan()
    plan["days"][0]["steps"][0]["type"] = "sprint"
    with pytest.raises(AIPlanError):
        validate_plan(plan, today=TODAY)


def test_step_without_duration_or_distance():
    plan = _good_plan()
    plan["days"][0]["steps"] = [
        {"type": "run", "duration_min": None, "distance_km": None,
         "target": None, "repeats": None}]
    with pytest.raises(AIPlanError):
        validate_plan(plan, today=TODAY)


def test_non_rest_day_without_steps():
    plan = _good_plan()
    plan["days"][0]["steps"] = []
    with pytest.raises(AIPlanError):
        validate_plan(plan, today=TODAY)
    # A rest day with no steps is fine.
    plan = _good_plan()
    plan["days"].append({"date": "2027-01-10", "name": "Rest",
                         "kind": "rest", "sport": "run",
                         "duration_min": None, "distance_km": None,
                         "steps": []})
    assert validate_plan(plan, today=TODAY) is plan


def test_weekly_ramp_guard():
    plan = _good_plan()
    # Week 2 jumps from 25 km to 45 km: over the 30% ramp limit.
    plan["days"][5]["distance_km"] = 30.0
    plan["days"][5]["steps"] = [_step("run", 180, 30.0)]
    with pytest.raises(AIPlanError, match="30%"):
        validate_plan(plan, today=TODAY)


def test_plan_must_reach_final_week():
    plan = _good_plan()
    plan["weeks"] = 8
    with pytest.raises(AIPlanError):
        validate_plan(plan, today=TODAY)


def test_first_day_must_fall_in_first_week():
    plan = _good_plan()
    plan["days"] = [dict(d) for d in plan["days"][3:]]
    with pytest.raises(AIPlanError):
        validate_plan(plan, today=TODAY)


def test_plan_must_be_an_object():
    with pytest.raises(AIPlanError):
        validate_plan("not a plan", today=TODAY)
    with pytest.raises(AIPlanError):
        validate_plan(None, today=TODAY)


# ---------------------------------------------------------------------------
# request_ai_plan (mocked OpenAI)
# ---------------------------------------------------------------------------

def _mock_client(content, status=200):
    def handler(request):
        return httpx.Response(status, json={
            "choices": [{"message": {"content": content}}]})
    return httpx.Client(transport=httpx.MockTransport(handler))


def _inputs():
    return {"messages": [{"role": "system", "content": "coach"},
                         {"role": "user", "content": "runner"}]}


def test_request_success_returns_validated_plan():
    client = _mock_client(json.dumps(_good_plan()))
    plan = request_ai_plan(_inputs(), api_key="test-key",
                           http_client=client, today=TODAY)
    assert plan["name"] == "Frozen Gnome build"
    assert plan["weeks"] == 4


def test_request_fenced_json_accepted():
    client = _mock_client("```json\n" + json.dumps(_good_plan()) + "\n```")
    plan = request_ai_plan(_inputs(), api_key="test-key",
                           http_client=client, today=TODAY)
    assert plan["weeks"] == 4


def test_request_bad_json_raises():
    client = _mock_client("this is not json")
    with pytest.raises(AIPlanError, match="could not read"):
        request_ai_plan(_inputs(), api_key="test-key",
                        http_client=client, today=TODAY)


def test_request_invalid_plan_raises():
    bad = _good_plan()
    bad["weeks"] = 99
    client = _mock_client(json.dumps(bad))
    with pytest.raises(AIPlanError, match="validation"):
        request_ai_plan(_inputs(), api_key="test-key",
                        http_client=client, today=TODAY)


def test_request_empty_content_raises():
    client = _mock_client("")
    with pytest.raises(AIPlanError):
        request_ai_plan(_inputs(), api_key="test-key",
                        http_client=client, today=TODAY)


def test_request_http_error_raises():
    def handler(request):
        return httpx.Response(500, json={"error": "boom"})
    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(AIPlanError, match="OpenAI request failed"):
        request_ai_plan(_inputs(), api_key="test-key",
                        http_client=client, today=TODAY)


def test_request_no_key_raises(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(AIPlanNotConfigured):
        request_ai_plan(_inputs(), http_client=_mock_client("{}"),
                        today=TODAY)


def test_request_asserts_wire_shape():
    seen = {}

    def handler(request):
        # The mock asserts the request the way the COROS registration
        # lesson demands: a wrong URL, content type, or body shape
        # must fail the test, not the live server.
        assert str(request.url) == OPENAI_API_URL
        assert request.headers["content-type"] == "application/json"
        assert request.headers["authorization"] == "Bearer test-key"
        body = json.loads(request.content)
        assert body["model"] == MODEL
        assert body["max_completion_tokens"] == MAX_COMPLETION_TOKENS
        assert MAX_COMPLETION_TOKENS >= 16000
        fmt = body["response_format"]
        assert fmt["type"] == "json_schema"
        assert fmt["json_schema"]["strict"] is True
        schema = fmt["json_schema"]["schema"]
        assert schema["additionalProperties"] is False
        assert set(schema["required"]) == {
            "name", "weeks", "start_date", "days"}
        assert body["messages"][0]["role"] == "system"
        seen["ok"] = True
        return httpx.Response(200, json={
            "choices": [{"message": {"content": json.dumps(_good_plan())}}]})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    request_ai_plan(_inputs(), api_key="test-key", http_client=client,
                    today=TODAY)
    assert seen["ok"] is True


# ---------------------------------------------------------------------------
# plan_summary
# ---------------------------------------------------------------------------

def test_plan_summary_numbers():
    summary = plan_summary(_good_plan(), units="km")
    assert summary["weeks"] == 4
    assert summary["workouts_per_week"] == 3.0
    assert summary["total"] == 109.0
    assert summary["peak_week"] == 32.0
    assert summary["longest"] == 16.0
    assert "109.0 km total" in summary["text"]
    miles = plan_summary(_good_plan(), units="mi")
    assert miles["total"] == 67.7
    assert miles["unit_label"] == "mi"
