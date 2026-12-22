"""Descriptive effort targets in AI/coach plans and COROS push.

Live failure Dec 22, 2026: Adyn's imported one-week plan failed to
push because Step 1 target was "easy jog". COROS cannot enforce
that wording, but it is ordinary coach language, not a reason to
block the workout or invent a zone/pace.
"""

import copy
import json
import time
from datetime import date

import httpx
import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.ai_plan import AIPlanError, validate_plan
from app.auth import get_user_by_email
from app.coros_sync import (normalize_plan_steps,
                            plan_push_summary_text,
                            push_plan_to_coros)
from app.main import app
from app.plan_import import translate_plan_text
from app.workout_course import (WorkoutCourseError, build_course,
                                classify_target_text)
from tests.test_ai_plan import TODAY, _good_plan
from tests.test_plan_calendar import _next_monday


@pytest.fixture
def client(tmp_path):
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


@pytest.mark.parametrize("target", [
    "easy jog", "Easy", "recovery pace", "conversational",
    "steady effort", "tempo", "threshold run", "strides",
    "walk", "incline walk", "hike", "power hiking", "RPE 6",
    "RPE 6-7", "effort 7/10", "comfortably hard",
])
def test_common_descriptive_targets_classify_as_descriptive(target):
    assert classify_target_text(target) == "descriptive"
    course = build_course("Descriptive", None, "run", [
        {"type": "run", "duration_min": 30, "target": target}])
    assert "intensityType" not in course["sections"][0]


@pytest.mark.parametrize("target", [
    "Zone 2", "120-135 bpm", "8:00/mi", "85-90% LTHR",
])
def test_structured_targets_still_classify_as_structured(target):
    assert classify_target_text(target) == "structured"


@pytest.mark.parametrize("target", [
    "all-out until collapse", "as fast as possible",
    "max effort no excuses", "85-90%",
])
def test_unknown_or_maximal_targets_are_not_silently_dropped(target):
    assert classify_target_text(target) == "unknown"
    with pytest.raises(WorkoutCourseError, match="cannot be sent|percent target needs"):
        build_course("Unknown", None, "run", [
            {"type": "run", "duration_min": 30, "target": target}])


def test_normalize_plan_steps_preserves_easy_jog_wording():
    day = {"sport": "run", "steps": [
        {"type": "run", "duration_min": 30, "distance_km": 4.8,
         "target": "easy jog", "repeats": None}]}
    steps, notes = normalize_plan_steps(day)
    assert steps[0]["target"] is None
    assert len(notes) == 1
    assert "'easy jog'" in notes[0]
    assert "no COROS intensity target was invented" in notes[0]
    # The stored/imported day passed in is not mutated.
    assert day["steps"][0]["target"] == "easy jog"


class _FakeCoros:
    def __init__(self):
        self.created = []
        self.scheduled = []

    def initialize(self):
        pass

    def create_single_workout(self, course):
        self.created.append(course)
        return {"workout_id": "1234567890123456789"}

    def schedule_workout(self, workout_id, chosen_date, today=None):
        self.scheduled.append((workout_id, str(chosen_date)))
        return {"id_in_plan": "555000111"}

    def close(self):
        pass


def _save_exact_adyn_plan(client, target="easy jog"):
    client.post("/register", data={
        "email": "adyn@test.com", "password": "password123"})
    user = get_user_by_email("adyn@test.com")
    db.save_coros_connection(user["id"], {
        "access_token": "tok-access",
        "refresh_token": "tok-refresh",
        "expires_at": int(time.time()) + 30 * 24 * 3600,
    }, "cid-1", "http://testserver/coros/callback")
    day = {
        "date": "2026-12-28", "name": "Easy Run", "kind": "easy",
        "sport": "run", "duration_min": 30, "distance_km": 4.8,
        "steps": [{"type": "run", "duration_min": 30,
                   "distance_km": 4.8, "target": target,
                   "repeats": None}],
    }
    plan = {
        "name": "Adyn Lopez - Week 1 Running Plan",
        "weeks": 1, "start_date": "2026-12-28", "days": [day],
    }
    saved = db.save_training_plan(user["id"], plan)
    db.set_training_plan_status(saved["id"], "active")
    db.save_planned_workouts(saved["id"], user["id"], [day])
    return user


def test_exact_easy_jog_plan_push_succeeds_with_note(client):
    user = _save_exact_adyn_plan(client)
    fake = _FakeCoros()
    summary = push_plan_to_coros(
        user["id"], client_factory=lambda token: fake,
        today=date(2026, 12, 22))
    assert [day["name"] for day in summary["pushed"]] == ["Easy Run"]
    assert summary["failed"] == []
    assert len(summary["normalized"]) == 1
    assert fake.scheduled == [
        ("1234567890123456789", "2026-12-28")]
    course = fake.created[0]
    assert "intensityType" not in course["sections"][0]
    assert "'easy jog'" in course["courseDescription"]
    assert "no COROS intensity target was invented" in (
        course["courseDescription"])
    text = plan_push_summary_text(summary)
    assert "Pushed 1 workout(s)" in text
    assert "1 day(s) had step(s) adjusted for COROS" in text
    assert "original guidance is preserved" in text
    assert "trail day" not in text


def test_unknown_target_plan_push_fails_deliberately(client):
    user = _save_exact_adyn_plan(
        client, target="all-out until collapse")
    fake = _FakeCoros()
    summary = push_plan_to_coros(
        user["id"], client_factory=lambda token: fake,
        today=date(2026, 12, 22))
    assert summary["pushed"] == []
    assert len(summary["failed"]) == 1
    assert "all-out until collapse" in summary["failed"][0]["error"]
    assert fake.created == []
    assert fake.scheduled == []


def test_ai_validation_rejects_descriptive_target_but_import_allows_it():
    plan = copy.deepcopy(_good_plan())
    plan["days"][0]["steps"][0]["target"] = "easy jog"
    with pytest.raises(AIPlanError, match="structured intensity"):
        validate_plan(plan, today=TODAY)
    assert validate_plan(
        plan, today=TODAY, min_weeks=1,
        ramp_as_warning=True) is plan

    plan["days"][0]["steps"][0]["target"] = "all-out until collapse"
    with pytest.raises(AIPlanError, match="structured intensity"):
        validate_plan(
            plan, today=TODAY, min_weeks=1, ramp_as_warning=True)


def test_coach_import_moves_descriptive_target_to_day_name():
    start = _next_monday()
    reply = {
        "name": "Coach week", "weeks": 1,
        "start_date": start.isoformat(), "import_notes": "",
        "days": [{
            "date": start.isoformat(), "name": "Monday run",
            "kind": "easy", "sport": "run", "duration_min": 30,
            "distance_km": 4.8,
            "steps": [{"type": "run", "duration_min": 30,
                       "distance_km": 4.8, "target": "easy jog",
                       "repeats": None}],
        }],
    }
    calls = []

    def handler(request):
        assert str(request.url) == (
            "https://api.openai.com/v1/chat/completions")
        assert request.headers["content-type"] == "application/json"
        payload = json.loads(request.content)
        calls.append(payload)
        return httpx.Response(200, json={
            "choices": [{"message": {
                "content": json.dumps(reply)}}]})

    http = httpx.Client(transport=httpx.MockTransport(handler))
    out, notes = translate_plan_text(
        "Monday: 30 min easy jog", start, api_key="test-key",
        http_client=http)
    assert out["days"][0]["steps"][0]["target"] is None
    assert out["days"][0]["name"] == "Monday run - easy jog"
    assert "Descriptive effort targets" in notes
    assert "no COROS intensity target invented" in notes
    system_prompt = calls[0]["messages"][0]["content"]
    assert "structured intensity target or null" in system_prompt
    assert "never in target" in system_prompt
