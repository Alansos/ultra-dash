"""Slice B: workout builder, COROS course conversion, write client,
push ledger, and routes. No live COROS calls: the MCP server is a
MockTransport that asserts the exact URL, content type, and body."""

import json
import sqlite3
import subprocess
import sys
import time
from datetime import date, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

import app.db as db
import app.main as main
from app.auth import get_user_by_email
from app.coros_mcp import (CorosMcpClient, CorosMcpError,
                           parse_workout_write_result)
from app.coros_sync import (CorosNotConnected, CorosSyncError,
                            CorosWorkoutAlreadyPushed,
                            push_saved_workout_to_coros)
from app.main import app
from app.workout_course import (WorkoutCourseError, build_course,
                                parse_schedule_date, validate_course)


@pytest.fixture
def client(tmp_path):
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _register(client, email="alan@test.com"):
    client.post("/register",
                data={"email": email, "password": "password123"})
    return get_user_by_email(email)


def _tomorrow():
    return (date.today() + timedelta(days=1)).isoformat()


def _form(action="save", sport="run", workout_date=None):
    return {
        "name": "Easy run + strides",
        "description": "Run easy, then stay relaxed and quick.",
        "sport": sport,
        "kind": "easy",
        "date": workout_date or _tomorrow(),
        "action": action,
        "step_type": ["warmup", "training", "training", "recovery",
                      "cooldown"],
        "step_target": ["minutes", "minutes", "seconds", "seconds",
                        "minutes"],
        "step_amount": ["10", "10", "30", "60", "5"],
        "step_repeats": ["1", "1", "4", "1", "1"],
        "step_intensity": ["hr_zone", "none", "none", "none", "none"],
        "step_low": ["2", "", "", "", ""],
        "step_high": ["", "", "", "", ""],
    }


def _save_connection(user_id):
    db.save_coros_connection(user_id, {
        "access_token": "tok-access",
        "refresh_token": "tok-refresh",
        "expires_at": int(time.time()) + 30 * 24 * 3600,
    }, "cid-1", "http://testserver/coros/callback")


def _saved_workout(user_id, workout_date=None):
    return db.create_saved_workout(
        user_id, "Easy run + strides", "Run easy, then strides.",
        "run", "easy", workout_date or _tomorrow(), 31, None,
        [{"type": "training", "duration_s": 1200,
          "target_mode": "duration"},
         {"type": "training", "duration_s": 30, "repeats": 4,
          "target_mode": "duration"},
         {"type": "recovery", "duration_s": 60,
          "target_mode": "duration"}])


# ---------------------------------------------------------------------------
# Course conversion
# ---------------------------------------------------------------------------

def test_build_course_easy_run_with_strides_groups_intervals():
    course = build_course(
        "Easy run + strides", "Run easy, then stay relaxed and quick.",
        "run",
        [{"type": "warmup", "duration_min": 10,
          "intensity": {"metric": "heart_rate", "zone": 2}},
         {"type": "training", "duration_min": 10},
         {"type": "interval", "duration_s": 30, "repeats": 4},
         {"type": "recovery", "duration_s": 60},
         {"type": "cooldown", "duration_min": 5}])
    assert course["sportType"] == 1
    assert course["courseName"] == "Easy run + strides"
    assert "heart rate zones" in course["courseDescription"]
    assert course["sections"][0] == {
        "sectionType": 1, "targetType": 2, "targetValue": 600,
        "intensityType": 1, "sectionIntensity": 2}
    assert course["sections"][2] == {
        "intervalGroup": True,
        "repeats": 4,
        "sets": [
            {"sectionType": 2, "targetType": 2, "targetValue": 30},
            {"sectionType": 3, "targetType": 2, "targetValue": 60},
        ],
    }
    assert "dayNo" not in course
    assert "strengthBodypart" not in course


def test_build_course_sports_and_target_matrix():
    trail = build_course("Trail climb", None, "trail", [
        {"type": "warmup", "distance_km": 1},
        {"type": "training", "climb_m": 300,
         "intensity": {"metric": "effort_percent",
                       "percent_start": 80, "percent_end": 90}},
        {"type": "cooldown", "free": True}])
    assert trail["sportType"] == 5
    assert trail["sections"][1]["targetType"] == 3
    assert trail["sections"][1]["targetValue"] == 300
    assert trail["sections"][1]["intensityType"] == 3
    assert trail["sections"][2] == {"sectionType": 4, "targetType": 4}

    cycle = build_course("Ride", None, "cycle", [
        {"type": "training", "distance_km": 40,
         "intensity": {"metric": "power", "zone": 3}}])
    assert cycle["sportType"] == 2
    assert cycle["sections"][0]["targetValue"] == 40000
    assert cycle["sections"][0]["sectionIntensity"] == 3

    with pytest.raises(WorkoutCourseError, match="trail-running.*time"):
        build_course("Trail", None, "trail",
                     [{"type": "training", "duration_min": 30}])
    with pytest.raises(WorkoutCourseError, match="climb.*trail"):
        build_course("Run", None, "run",
                     [{"type": "training", "climb_m": 100}])
    with pytest.raises(WorkoutCourseError, match="pace.*cycling"):
        build_course("Ride", None, "cycle", [
            {"type": "training", "duration_min": 30,
             "intensity": {"metric": "pace", "zone": 2}}])


def test_build_course_intensity_formats_and_bounds():
    course = build_course("Targets", None, "run", [
        {"type": "training", "duration_min": 20,
         "intensity": {"metric": "heart_rate", "value_start": 150,
                       "value_end": 160}},
        {"type": "training", "distance_m": 1000,
         "intensity": {"metric": "pace", "percent_start": 95,
                       "percent_end": 100}},
        {"type": "training", "duration_s": 60,
         "intensity": {"metric": "power", "value_start": 250,
                       "value_end": 280}}])
    assert course["sections"][0]["intensityValueStart"] == 150
    assert course["sections"][1]["intensityPercentEnd"] == 100
    assert course["sections"][2]["intensityType"] == 4

    bad_steps = [
        {"type": "training", "duration_min": 10,
         "intensity": {"metric": "power", "zone": 3}},
        {"type": "training", "duration_min": 10,
         "intensity": {"metric": "heart_rate", "percent_start": 100,
                       "percent_end": 90}},
        {"type": "training", "duration_min": 10,
         "intensity": {"metric": "pace", "value_start": 60,
                       "value_end": 90}},
        {"type": "training", "duration_min": 10,
         "intensity": {"metric": "heart_rate", "zone": 2,
                       "value_start": 150, "value_end": 160}},
    ]
    for step in bad_steps:
        with pytest.raises(WorkoutCourseError):
            build_course("Bad", None, "run", [step])


def test_build_course_legacy_targets_and_ai_shape():
    course = build_course("AI day", None, "run", [
        {"type": "warmup", "duration_min": 10, "distance_km": 1.5,
         "target": "Zone 2", "repeats": None},
        {"type": "interval", "duration_min": 3, "distance_km": 0.8,
         "target": "8:00/mi", "repeats": 4},
        {"type": "recovery", "duration_min": 2, "distance_km": None,
         "target": "120-135 bpm", "repeats": None}])
    # Duration wins over the AI distance estimate for running.
    assert course["sections"][0]["targetValue"] == 600
    assert course["sections"][0]["sectionIntensity"] == 2
    group = course["sections"][1]
    assert group["sets"][0]["intensityValueStart"] == 298
    assert group["sets"][1]["intensityValueEnd"] == 135
    with pytest.raises(WorkoutCourseError, match="cannot be sent"):
        build_course("Bad", None, "run", [
            {"type": "training", "duration_min": 10,
             "target": "all-out until collapse"}])


def test_build_course_rejects_invalid_workouts():
    with pytest.raises(WorkoutCourseError, match="name"):
        build_course("", None, "run",
                     [{"type": "training", "duration_min": 10}])
    with pytest.raises(WorkoutCourseError, match="at least one"):
        build_course("Empty", None, "run", [])
    with pytest.raises(WorkoutCourseError, match="repeats"):
        build_course("Bad", None, "run", [
            {"type": "training", "duration_s": 30, "repeats": 21}])
    with pytest.raises(WorkoutCourseError, match="only contain"):
        build_course("Bad", None, "run", [
            {"type": "interval_group", "repeats": 2,
             "sets": [{"type": "warmup", "duration_min": 5}]}])
    course = build_course("Good", None, "run",
                          [{"type": "training", "duration_min": 10}])
    course["dayNo"] = 0
    with pytest.raises(WorkoutCourseError, match="unsupported"):
        validate_course(course)


def test_parse_schedule_date_window():
    today = date(2026, 12, 11)
    assert parse_schedule_date("2026-12-12", today=today) == date(2026, 12, 12)
    assert parse_schedule_date("20261212", today=today) == date(2026, 12, 12)
    with pytest.raises(WorkoutCourseError, match="past"):
        parse_schedule_date("2026-12-10", today=today)
    with pytest.raises(WorkoutCourseError, match="90 days"):
        parse_schedule_date("2027-03-12", today=today)


# ---------------------------------------------------------------------------
# COROS write client wire shape
# ---------------------------------------------------------------------------

def _write_client(calls, results=None):
    results = results or {}

    def handler(request):
        assert str(request.url) == "https://mcpus.coros.com/mcp"
        assert request.headers["content-type"] == "application/json"
        assert request.headers["authorization"] == "Bearer tok"
        payload = json.loads(request.content)
        calls.append(payload)
        method = payload.get("method")
        if method == "initialize":
            return httpx.Response(200, json={
                "jsonrpc": "2.0", "id": payload["id"],
                "result": {"protocolVersion": "2025-03-26"}})
        if method == "notifications/initialized":
            return httpx.Response(202)
        assert method == "tools/call"
        name = payload["params"]["name"]
        return httpx.Response(200, json={
            "jsonrpc": "2.0", "id": payload["id"],
            "result": results.get(name, {
                "content": [{"type": "text", "text": "done"}]})})

    http = httpx.Client(transport=httpx.MockTransport(handler))
    return CorosMcpClient("tok", http_client=http)


def _course():
    return build_course("Easy", "Run easy.", "run",
                        [{"type": "training", "duration_min": 20}])


def test_client_create_single_workout_wire_shape():
    calls = []
    client = _write_client(calls, {
        "createSingleWorkout": {
            "structuredContent": {"workoutId": "1234567890123456789"},
            "content": [{"type": "text", "text": "saved"}]}})
    out = client.create_single_workout(_course())
    assert out["workout_id"] == "1234567890123456789"
    call = [c for c in calls if c.get("method") == "tools/call"][0]
    assert call["params"] == {
        "name": "createSingleWorkout",
        "arguments": {"course": _course()}}


def test_client_create_scheduled_and_schedule_wire_shape():
    calls = []
    client = _write_client(calls, {
        "createScheduledWorkout": {
            "content": [{"type": "text",
                         "text": "Scheduled. idInPlan: 987654321"}]},
        "scheduleWorkout": {
            "structuredContent": {"idInPlan": 555},
            "content": [{"type": "text", "text": "scheduled"}]}})
    today = date(2026, 12, 11)
    out = client.create_scheduled_workout(
        _course(), "2026-12-12", today=today)
    assert out["id_in_plan"] == "987654321"
    out = client.schedule_workout("123456789", "2026-12-12", today=today)
    assert out["id_in_plan"] == "555"
    tool_calls = [c["params"] for c in calls
                  if c.get("method") == "tools/call"]
    assert tool_calls[0] == {
        "name": "createScheduledWorkout",
        "arguments": {"date": "20261212", "course": _course()}}
    assert tool_calls[1] == {
        "name": "scheduleWorkout",
        "arguments": {"workoutId": "123456789", "date": "20261212"}}


def test_client_write_validation_happens_before_wire():
    calls = []
    client = _write_client(calls)
    bad = _course()
    bad["sections"] = []
    with pytest.raises(CorosMcpError, match="at least one"):
        client.create_single_workout(bad)
    with pytest.raises(CorosMcpError, match="library workout id"):
        client.schedule_workout("not-an-id", _tomorrow())
    assert calls == []


def test_parse_workout_write_result_shapes():
    assert parse_workout_write_result({
        "content": [{"type": "text",
                     "text": json.dumps({"workoutId": 42})}]})["workout_id"] == "42"
    assert parse_workout_write_result({
        "content": [{"type": "text",
                     "text": "Workout ID: 4242"}]})["workout_id"] == "4242"
    # A bare id is never trusted as a workout id.
    assert parse_workout_write_result({
        "structuredContent": {"id": "42"}})["workout_id"] is None


# ---------------------------------------------------------------------------
# Storage + push service
# ---------------------------------------------------------------------------

def test_saved_workout_storage_is_owner_scoped(client):
    owner = _register(client)
    workout = _saved_workout(owner["id"])
    assert workout["plan_id"] is None
    assert workout["coros_scheduled"] == 0
    assert db.get_saved_workout(owner["id"], workout["id"])["name"] == \
        "Easy run + strides"
    assert db.get_saved_workout(owner["id"] + 999, workout["id"]) is None
    assert [w["id"] for w in db.list_saved_workouts(owner["id"])] == \
        [workout["id"]]


def test_planned_workouts_builder_migration_preserves_plan_rows(tmp_path):
    db.DB_PATH = tmp_path / "old.db"
    conn = sqlite3.connect(db.DB_PATH)
    conn.execute("""
        CREATE TABLE planned_workouts (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          plan_id INTEGER NOT NULL,
          user_id INTEGER NOT NULL,
          date TEXT NOT NULL,
          name TEXT,
          sport TEXT NOT NULL DEFAULT 'run',
          kind TEXT NOT NULL DEFAULT 'easy',
          duration_min INTEGER,
          distance_km REAL,
          steps_json TEXT,
          coros_workout_id TEXT,
          coros_scheduled INTEGER NOT NULL DEFAULT 0,
          status TEXT NOT NULL DEFAULT 'planned',
          created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )""")
    conn.execute(
        "INSERT INTO planned_workouts "
        "(plan_id, user_id, date, name, steps_json) VALUES (7, 1, "
        "'2026-12-14', 'Plan day', '[]')")
    conn.commit()
    conn.close()

    db.init_db()
    rows = db.list_planned_workouts(1)
    assert rows[0]["plan_id"] == 7
    assert rows[0]["name"] == "Plan day"
    saved = _saved_workout(1)
    assert saved["plan_id"] is None
    assert saved["description"] == "Run easy, then strides."
    # Idempotent: a second init keeps both rows.
    db.init_db()
    assert len(db.list_planned_workouts(1)) == 2


class _FakePushClient:
    def __init__(self, fail_schedule=0):
        self.calls = []
        self.fail_schedule = fail_schedule
        self.initialized = False

    def initialize(self):
        self.initialized = True

    def create_single_workout(self, course):
        self.calls.append(("create", course))
        return {"workout_id": "111222333", "id_in_plan": None,
                "message": "saved"}

    def schedule_workout(self, workout_id, chosen_date, today=None):
        self.calls.append(("schedule", workout_id, str(chosen_date)))
        if self.fail_schedule:
            self.fail_schedule -= 1
            raise CorosMcpError("schedule exploded")
        return {"workout_id": None, "id_in_plan": "444555666",
                "message": "scheduled"}

    def close(self):
        pass


def test_push_service_records_ledger_and_blocks_duplicate(client):
    user = _register(client)
    _save_connection(user["id"])
    workout = _saved_workout(user["id"])
    fake = _FakePushClient()
    out = push_saved_workout_to_coros(
        user["id"], workout["id"], workout["date"],
        client_factory=lambda token: fake)
    assert [c[0] for c in fake.calls] == ["create", "schedule"]
    assert out["coros_library_workout_id"] == "111222333"
    assert out["coros_scheduled_id"] == "444555666"
    assert out["coros_workout_id"] == "444555666"
    assert out["coros_scheduled"] == 1
    assert out["coros_pushed_at"]

    second = _FakePushClient()
    with pytest.raises(CorosWorkoutAlreadyPushed, match="already"):
        push_saved_workout_to_coros(
            user["id"], workout["id"], workout["date"],
            client_factory=lambda token: second)
    assert second.calls == []


def test_push_service_schedule_failure_retries_same_library_copy(client):
    user = _register(client)
    _save_connection(user["id"])
    workout = _saved_workout(user["id"])
    fake = _FakePushClient(fail_schedule=1)
    with pytest.raises(CorosSyncError, match="reuse the library"):
        push_saved_workout_to_coros(
            user["id"], workout["id"], workout["date"],
            client_factory=lambda token: fake)
    saved = db.get_saved_workout(user["id"], workout["id"])
    assert saved["coros_library_workout_id"] == "111222333"
    assert saved["coros_scheduled"] == 0

    out = push_saved_workout_to_coros(
        user["id"], workout["id"], workout["date"],
        client_factory=lambda token: fake)
    assert [c[0] for c in fake.calls] == ["create", "schedule", "schedule"]
    assert out["coros_scheduled"] == 1


def test_push_service_requires_connection_and_owner(client):
    user = _register(client)
    workout = _saved_workout(user["id"])
    with pytest.raises(CorosNotConnected):
        push_saved_workout_to_coros(
            user["id"], workout["id"], workout["date"])
    assert db.get_saved_workout(user["id"], workout["id"])[
        "coros_scheduled"] == 0
    with pytest.raises(CorosSyncError, match="not found"):
        push_saved_workout_to_coros(
            user["id"] + 999, workout["id"], workout["date"])


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

def test_builder_routes_require_login(client):
    for path in ("/workouts", "/workouts/new"):
        resp = client.get(path, follow_redirects=False)
        assert resp.status_code == 303
        assert resp.headers["location"] == "/login"
    resp = client.post("/workouts", data=_form(), follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/login"


def test_builder_page_and_save_flow(client):
    user = _register(client)
    page = client.get("/workouts/new")
    assert page.status_code == 200
    assert "Workout builder" in page.text
    assert "Save + push to COROS" in page.text
    assert 'href="/workouts"' in page.text

    resp = client.post("/workouts", data=_form(), follow_redirects=False)
    assert resp.status_code == 303
    saved = db.list_saved_workouts(user["id"])
    assert len(saved) == 1
    assert resp.headers["location"] == f"/workouts/{saved[0]['id']}"
    assert saved[0]["steps"][2]["repeats"] == 4
    assert saved[0]["duration_min"] == 31

    detail = client.get(resp.headers["location"])
    assert detail.status_code == 200
    assert "4 x Training: 30 sec" in detail.text
    assert "Push to COROS" in detail.text
    listing = client.get("/workouts")
    assert "Easy run + strides" in listing.text
    assert "not pushed yet" in listing.text


def test_builder_rejects_trail_time_steps_without_saving(client):
    user = _register(client)
    resp = client.post("/workouts", data=_form(sport="trail"))
    assert resp.status_code == 200
    assert "trail-running workouts cannot use a time target" in resp.text
    assert db.list_saved_workouts(user["id"]) == []


def test_create_and_push_route_records_success(client, monkeypatch):
    user = _register(client)

    def fake_push(user_id, workout_id, chosen_date):
        assert user_id == user["id"]
        db.set_saved_workout_scheduled(
            user_id, workout_id, chosen_date.isoformat(),
            coros_library_workout_id="111", coros_scheduled_id="222")
        return db.get_saved_workout(user_id, workout_id)

    monkeypatch.setattr(main, "push_saved_workout_to_coros", fake_push)
    resp = client.post("/workouts", data=_form(action="push"))
    assert resp.status_code == 200
    assert "to COROS for" in resp.text
    assert "Easy run + strides" in resp.text
    assert "Already on your COROS schedule" in resp.text
    saved = db.list_saved_workouts(user["id"])[0]
    assert saved["coros_scheduled"] == 1


def test_push_route_failure_and_duplicate_warning(client, monkeypatch):
    user = _register(client)
    workout = _saved_workout(user["id"])

    def fail_push(user_id, workout_id, chosen_date):
        raise CorosSyncError("COROS push failed: boom. Retry later.")

    monkeypatch.setattr(main, "push_saved_workout_to_coros", fail_push)
    resp = client.post(f"/workouts/{workout['id']}/push",
                       data={"push_date": workout["date"]})
    assert "COROS push failed: boom" in resp.text
    assert db.get_saved_workout(user["id"], workout["id"])[
        "coros_scheduled"] == 0

    def duplicate_push(user_id, workout_id, chosen_date):
        raise CorosWorkoutAlreadyPushed(
            "This workout is already on your COROS schedule. "
            "It was not pushed again.")

    monkeypatch.setattr(main, "push_saved_workout_to_coros",
                        duplicate_push)
    resp = client.post(f"/workouts/{workout['id']}/push",
                       data={"push_date": workout["date"]})
    assert "already on your COROS schedule" in resp.text
    assert "not pushed again" in resp.text


def test_workout_detail_and_push_are_owner_scoped(client, monkeypatch):
    owner = _register(client)
    workout = _saved_workout(owner["id"])
    other = TestClient(app)
    _register(other, "other@test.com")
    calls = []
    monkeypatch.setattr(
        main, "push_saved_workout_to_coros",
        lambda *args: calls.append(args))

    resp = other.get(f"/workouts/{workout['id']}", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/workouts"
    resp = other.post(f"/workouts/{workout['id']}/push",
                      data={"push_date": workout["date"]},
                      follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/workouts"
    assert calls == []


def test_probe_script_runs_by_path():
    repo = Path(__file__).resolve().parent.parent
    proc = subprocess.run(
        [sys.executable, "scripts/probe_coros_write_tools.py", "--help"],
        cwd=repo, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert "Probe the COROS MCP write-tool schemas" in proc.stdout


def test_delete_user_removes_saved_workouts(client):
    user = _register(client)
    _saved_workout(user["id"])
    assert db.delete_user(user["id"]) is True
    assert db.list_saved_workouts(user["id"]) == []
    assert db.list_planned_workouts(user["id"]) == []


def test_workouts_empty_state_has_one_build_button(client):
    _register(client)
    page = client.get("/workouts")
    assert page.status_code == 200
    assert "No saved workouts yet" in page.text
    assert "Start with something simple" in page.text
    assert page.text.count('href="/workouts/new"') == 1
    assert "Build your first workout" not in page.text


def test_workouts_nonempty_state_has_one_build_button(client):
    _register(client)
    resp = client.post("/workouts", data=_form(), follow_redirects=False)
    assert resp.status_code in (200, 303)
    page = client.get("/workouts")
    assert page.status_code == 200
    assert "Easy run + strides" in page.text
    assert page.text.count('href="/workouts/new"') == 1
