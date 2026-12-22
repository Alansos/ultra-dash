"""Dec 13 live failure, second act: JSON parsed, then validate_plan
rejected the content and the user got "did not check out, generate
again". The strict AI-door rules stay; generation now succeeds
inside them via a hardened prompt (server-computed weeks/dates),
deterministic label reconciliation, and a bounded self-repair loop
that feeds the exact validation errors back to the model."""

import json

import httpx
import pytest

from app.ai_plan import AIPlanError, build_plan_inputs, request_ai_plan
from tests.test_ai_plan import TODAY, _good_plan, _inputs, _user


def _sequence_client(contents, calls):
    def handler(request):
        body = json.loads(request.content)
        calls.append(body)
        content = contents[min(len(calls) - 1, len(contents) - 1)]
        return httpx.Response(200, json={
            "choices": [{"message": {"content": content},
                         "finish_reason": "stop"}]})
    return httpx.Client(transport=httpx.MockTransport(handler))


def _ramp_violating_plan():
    plan = _good_plan()
    # Week 2 jumps from 25 km to 45 km: over the 30% ramp limit.
    plan["days"][5]["distance_km"] = 30.0
    plan["days"][5]["steps"][0]["distance_km"] = 30.0
    return plan


def test_ramp_violation_repaired_with_errors_fed_back():
    calls = []
    plan = request_ai_plan(
        _inputs(), api_key="test-key",
        http_client=_sequence_client(
            [json.dumps(_ramp_violating_plan()),
             json.dumps(_good_plan())], calls),
        today=TODAY)
    assert plan["weeks"] == 4
    assert len(calls) == 2
    repair = calls[1]["messages"]
    # The model sees its own rejected plan and the exact errors.
    assert json.loads(repair[-2]["content"])["name"] == \
        "Frozen Gnome build"
    assert "week 2 jumps from 25 km to 45 km" in repair[-1]["content"]
    assert "at most 32.5 km" in repair[-1]["content"]
    assert calls[1]["response_format"]["type"] == "json_schema"


def test_weeks_and_start_labels_reconciled_without_repair_call():
    plan = _good_plan()
    plan["weeks"] = 8            # label wrong, days fit 4 weeks
    plan["start_date"] = "2026-12-13"
    plan["days"] = list(reversed(plan["days"]))  # out of order
    plan["days"][0]["steps"][0]["repeats"] = 1
    inputs = dict(_inputs(), weeks=4, start_date="2026-12-14")
    calls = []
    out = request_ai_plan(
        inputs, api_key="test-key",
        http_client=_sequence_client([json.dumps(plan)], calls),
        today=TODAY)
    assert len(calls) == 1
    assert out["weeks"] == 4
    assert out["start_date"] == "2026-12-14"
    dates = [d["date"] for d in out["days"]]
    assert dates == sorted(dates)
    assert out["days"][-1]["steps"][0]["repeats"] is None


def test_validation_failure_twice_more_gives_up_friendly():
    calls = []
    with pytest.raises(AIPlanError) as excinfo:
        request_ai_plan(
            _inputs(), api_key="test-key",
            http_client=_sequence_client(
                [json.dumps(_ramp_violating_plan())], calls),
            today=TODAY)
    # 1 initial + 2 repairs, then the route's plain-language
    # mapping takes over from the "failed validation" prefix.
    assert len(calls) == 3
    assert "failed validation" in str(excinfo.value)
    assert "over 30%" in str(excinfo.value)


def test_prompt_states_computed_weeks_dates_and_rules():
    inputs = build_plan_inputs(
        _user(race_date="2027-01-09"), [], None, None,
        {"goal_race_name": "Frozen Gnome 50K",
         "goal_distance_km": 50, "weeks": 4,
         "start_date": "2026-12-14", "days_per_week": 5,
         "weekday_minutes": 60, "weekend_long_minutes": 240,
         "experience": "first_ultra"},
        today=TODAY)
    text = inputs["text"]
    assert inputs["weeks"] == 4
    assert '"weeks" to exactly 4' in text
    assert '"start_date" to exactly 2026-12-14' in text
    assert "between 2026-12-14 and 2027-01-10" in text
    assert "final week, 2027-01-04 to 2027-01-10" in text
    assert "Exactly 5 training days in each of the 4 weeks" in text
    assert "more than 30%" in text
    assert "never 1" in text


def test_repair_keeps_original_summary_in_context():
    calls = []
    request_ai_plan(
        _inputs(), api_key="test-key",
        http_client=_sequence_client(
            [json.dumps(_ramp_violating_plan()),
             json.dumps(_ramp_violating_plan()),
             json.dumps(_good_plan())], calls),
        today=TODAY)
    assert len(calls) == 3
    # Second repair still carries the original runner summary,
    # not a growing chain of rejected plans.
    roles = [m["role"] for m in calls[2]["messages"]]
    assert roles == ["system", "user", "assistant", "user"]
    assert calls[2]["messages"][1]["content"] == "runner"
