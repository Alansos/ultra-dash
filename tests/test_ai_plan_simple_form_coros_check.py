"""Simpler AI plan form, split availability, COROS dry-run check."""

import copy
import json
from datetime import date, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

import app.coros_sync as coros_sync
import app.db as db
import app.main as main
from app.ai_plan import (AIPlanError, build_plan_inputs,
                         request_ai_plan, validate_plan)
from app.auth import get_user_by_email
from app.coros_sync import check_plan_push, plan_push_dry_run_text
from app.main import app
from tests.test_ai_plan import TODAY, _good_plan, _user
from tests.test_plan_calendar import _good_plan as _calendar_plan
from tests.test_plan_calendar import _next_monday


@pytest.fixture
def client(tmp_path):
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _register(client, email="alan@test.com"):
    client.post("/register", data={
        "email": email, "password": "password123"})
    return get_user_by_email(email)


def _form(**overrides):
    form = {
        "weeks": 8, "goal_distance_km": 100,
        "days_per_week": 5, "weekday_minutes": 60,
        "weekend_long_minutes": 240, "experience": "finished_50k",
        "start_date": "2026-12-14",
    }
    form.update(overrides)
    return form


def test_prompt_uses_60_weekday_and_240_weekend_not_one_session_cap():
    inputs = build_plan_inputs(
        _user(), [], {"race_name": "Stored", "race_date": "2027-02-01",
                      "distance_km": 50},
        None, _form(), today=TODAY)
    text = inputs["text"]
    assert inputs["weekday_minutes"] == 60
    assert inputs["weekend_long_minutes"] == 240
    assert "Weekday time available: 60 minutes" in text
    assert "Weekend long-run time available: 240 minutes" in text
    assert "non-long sessions must stay within 60 minutes" in text
    assert "primary long run each week may use up to 240 minutes" in text
    assert "significantly longer than weekday sessions" in text
    assert "do not jump straight to the cap" in text
    assert "Minutes per session" not in text
    assert inputs["goal_race"] is None
    assert inputs["goal_race_date"] is None
    assert inputs["goal_elevation_m"] is None
    assert "unknown, not flat" in text
    assert "do not add a fake race taper" in text


def test_long_over_60_accepted_and_weekday_over_60_rejected():
    plan = _good_plan()
    constraints = {"weeks": 4, "days_per_week": 5,
                   "weekday_minutes": 60,
                   "weekend_long_minutes": 240,
                   "experience": "finished_50k"}
    assert plan["days"][2]["duration_min"] == 90
    assert validate_plan(plan, today=TODAY,
                         constraints=constraints) is plan
    plan["days"][0]["duration_min"] = 61
    plan["days"][0]["steps"][0]["duration_min"] = 61
    with pytest.raises(AIPlanError, match="weekday limit"):
        validate_plan(plan, today=TODAY, constraints=constraints)


def test_long_over_weekend_cap_and_distance_only_step_rejected():
    constraints = {"weeks": 4, "days_per_week": 5,
                   "weekday_minutes": 60,
                   "weekend_long_minutes": 240,
                   "experience": "finished_50k"}
    plan = _good_plan()
    plan["days"][2]["duration_min"] = 241
    plan["days"][2]["steps"][0]["duration_min"] = 241
    with pytest.raises(AIPlanError, match="weekend long-run limit"):
        validate_plan(plan, today=TODAY, constraints=constraints)

    plan = _good_plan()
    plan["days"][0]["steps"][0]["duration_min"] = None
    with pytest.raises(AIPlanError, match="every step needs duration_min"):
        validate_plan(plan, today=TODAY, constraints=constraints)


def test_availability_violation_is_repaired():
    bad = _good_plan()
    bad["days"][0]["duration_min"] = 90
    bad["days"][0]["steps"][0]["duration_min"] = 90
    contents = [json.dumps(bad), json.dumps(_good_plan())]
    calls = []

    def handler(request):
        calls.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{
            "message": {"content": contents[len(calls) - 1]},
            "finish_reason": "stop"}]})

    inputs = build_plan_inputs(
        _user(), [], None, None,
        _form(weeks=4, goal_distance_km=50), today=TODAY)
    out = request_ai_plan(
        inputs, api_key="test",
        http_client=httpx.Client(
            transport=httpx.MockTransport(handler)), today=TODAY)
    assert out["weeks"] == 4
    assert len(calls) == 2
    repair = calls[1]["messages"][-1]["content"]
    assert "over the 60-minute weekday limit" in repair
    assert "long runs within the weekend minute limit" in repair


@pytest.mark.parametrize("race_date,timing,phrase", [
    (None, "none", "do not add a fake race taper"),
    ("2027-02-07", "near_block_end", "Taper into race day"),
    ("2027-03-01", "after_block", "ends before race day"),
    ("2027-01-10", "before_block_end", "Warning: the race date"),
])
def test_race_date_timing_cases(race_date, timing, phrase):
    inputs = build_plan_inputs(
        _user(), [], None, None,
        _form(goal_race_date=race_date), today=TODAY)
    assert inputs["race_timing"] == timing
    assert phrase in inputs["race_timing_note"]
    assert phrase in inputs["text"]


def test_elevation_units_and_prompt_bias():
    inputs = build_plan_inputs(
        _user(units="mi"), [], None, None,
        _form(goal_elevation_m=1000), today=TODAY)
    assert inputs["goal_elevation"] == 3281
    assert inputs["goal_elevation_unit"] == "ft"
    assert "3281 ft" in inputs["text"]
    assert "climbing, hiking, and descent durability" in inputs["text"]


def test_generate_route_splits_time_and_blank_race_is_optional(
        client, monkeypatch):
    _register(client)
    captured = {}

    def fake_request(inputs):
        captured.update(inputs)
        return _calendar_plan(_next_monday())

    monkeypatch.setattr(main, "request_ai_plan", fake_request)
    resp = client.post("/plan/generate", data={
        "weeks": "4", "goal_distance": "50", "days_per_week": "5",
        "weekday_minutes": "60", "weekend_long_hours": "4",
        "weekend_long_extra_minutes": "0",
        "experience": "finished_50k",
        "start_date": _next_monday().isoformat(),
        "goal_race_name": "", "goal_race_date": "",
        "goal_elevation": ""})
    assert resp.status_code == 200
    assert captured["weekday_minutes"] == 60
    assert captured["weekend_long_minutes"] == 240
    assert captured["goal_race"] is None
    assert captured["goal_elevation_m"] is None
    assert "fake race taper" in resp.text


def test_required_error_preserves_values(client):
    _register(client)
    resp = client.post("/plan/generate", data={
        "weeks": "8", "goal_distance": "", "days_per_week": "5",
        "weekday_minutes": "45", "weekend_long_hours": "3",
        "weekend_long_extra_minutes": "30",
        "experience": "finished_50k",
        "start_date": _next_monday().isoformat(),
        "goal_race_name": "Keep Me", "goal_race_date": "",
        "goal_elevation": ""})
    assert resp.status_code == 200
    assert "Goal distance is required" in resp.text
    assert 'value="45"' in resp.text
    assert 'value="3"' in resp.text
    assert 'value="30"' in resp.text
    assert 'value="Keep Me"' in resp.text


def test_plan_form_mobile_and_clean_labels(client):
    _register(client)
    resp = client.get("/plan")
    assert resp.status_code == 200
    for text in ("Plan length (weeks)", "Goal distance",
                 "Weekday time available (minutes)",
                 "Weekend long-run time available",
                 "Race details (optional)",
                 "blank does not mean flat",
                 "@media (max-width:760px)"):
        assert text in resp.text
    assert "blank = until race day" not in resp.text
    assert "Minutes per session" not in resp.text


def _day(day_date, name, kind="easy", sport="run", target=None):
    steps = [] if kind == "rest" else [{
        "type": "run", "duration_min": 30, "distance_km": 4.8,
        "target": target, "repeats": None}]
    return {"date": day_date, "name": name, "kind": kind,
            "sport": sport, "duration_min": 30,
            "distance_km": 4.8, "steps": steps}


def _save_dry_run_plan(client):
    user = _register(client, "adyn@test.com")
    days = [
        _day("2026-12-21", "Past run"),
        _day("2026-12-28", "Easy Run", target="easy jog"),
        _day("2026-12-29", "Blocked run",
             target="all-out until collapse"),
        _day("2026-12-30", "Already run"),
        _day("2026-12-31", "Rest", kind="rest"),
        _day("2027-01-01", "Strength", kind="strength"),
        dict(_day("2027-01-02", "Trail run", sport="trail"),
             distance_km=None,
             steps=[{"type": "run", "duration_min": 30,
                     "distance_km": None, "target": None,
                     "repeats": None}]),
        _day("2027-04-01", "Outside run"),
    ]
    plan = {"name": "Adyn Lopez - Week 1 Running Plan", "weeks": 16,
            "start_date": "2026-12-21", "days": days}
    saved = db.save_training_plan(user["id"], plan)
    db.set_training_plan_status(saved["id"], "active")
    db.save_planned_workouts(saved["id"], user["id"], days)
    rows = db.list_plan_days(user["id"], saved["id"])
    already = next(r for r in rows if r["name"] == "Already run")
    db.set_plan_day_scheduled(
        user["id"], already["id"],
        coros_library_workout_id="lib-1",
        coros_scheduled_id="sched-1")
    return user, saved


def test_dry_run_classifies_everything_without_network_or_writes(
        client, monkeypatch):
    user, saved = _save_dry_run_plan(client)
    before = copy.deepcopy(db.list_plan_days(user["id"], saved["id"]))

    def forbidden(*args, **kwargs):
        raise AssertionError("dry run touched COROS or wrote ledger")

    monkeypatch.setattr(coros_sync, "CorosMcpClient", forbidden)
    monkeypatch.setattr(db, "get_coros_connection", forbidden)
    monkeypatch.setattr(db, "set_plan_day_coros_library", forbidden)
    monkeypatch.setattr(db, "set_plan_day_scheduled", forbidden)
    monkeypatch.setattr(db, "log_event", forbidden)

    summary = check_plan_push(user["id"], today=date(2026, 12, 22))
    assert [d["name"] for d in summary["ready"]] == [
        "Easy Run", "Trail run"]
    assert [d["name"] for d in summary["adjusted"]] == [
        "Easy Run", "Trail run"]
    assert summary["blocked"][0]["date"] == "2026-12-29"
    assert "all-out until collapse" in summary["blocked"][0]["error"]
    assert [d["name"] for d in summary["already"]] == ["Already run"]
    assert [d["name"] for d in summary["past"]] == ["Past run"]
    assert [d["name"] for d in summary["outside_window"]] == [
        "Outside run"]
    assert [d["name"] for d in summary["rest"]] == ["Rest"]
    assert [d["name"] for d in summary["strength"]] == ["Strength"]
    assert db.list_plan_days(user["id"], saved["id"]) == before

    text = plan_push_dry_run_text(summary)
    assert "2 workout(s) ready to push" in text
    assert "Adjusted 2026-12-28 (Easy Run)" in text
    assert "'easy jog'" in text
    assert "open-ended on the watch" in text
    assert "Blocked 2026-12-29 (Blocked run)" in text
    assert "nothing was sent" in text
    assert "does not prove COROS will accept" in text
    assert "login/token is valid" in text
    assert "watch will sync" in text


def test_dry_run_route_auth_owner_scope_and_button(client):
    user, _saved = _save_dry_run_plan(client)
    resp = client.get("/calendar")
    assert "Check COROS push" in resp.text
    assert 'action="/plan/push/check"' in resp.text
    assert "@media (max-width:760px)" in resp.text

    resp = client.post("/plan/push/check")
    assert resp.status_code == 200
    assert "COROS push check (dry run - nothing was sent)" in resp.text
    assert "Easy Run" in resp.text

    client.get("/logout")
    resp = client.post("/plan/push/check", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/login"

    _register(client, "other@test.com")
    resp = client.post("/plan/push/check")
    assert "No training plan yet" in resp.text
    assert "Adyn Lopez" not in resp.text
