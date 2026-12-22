"""Slice C: training calendar, AI plan routes, confirm/delete.

No live OpenAI calls: the generator is monkeypatched at the route,
and invalid model output is simulated by raising the same errors
app.ai_plan raises. Nothing may be stored before confirm."""

import json
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

import app.db as db
import app.main as main
from app.ai_plan import AIPlanError, AIPlanNotConfigured
from app.auth import get_user_by_email
from app.main import app


@pytest.fixture
def client(tmp_path):
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _register(client, email="alan@test.com"):
    client.post("/register",
                data={"email": email, "password": "password123"})
    return get_user_by_email(email)


def _next_monday():
    today = date.today()
    return today + timedelta(days=(7 - today.weekday()) % 7)


def _step(step_type="run", minutes=30, km=None, target=None,
          repeats=None):
    return {"type": step_type, "duration_min": minutes,
            "distance_km": km, "target": target, "repeats": repeats}


def _good_plan(start=None):
    start = start or _next_monday()
    rows = [
        (0, "Easy 5K", "easy", 5.0, 30, None),
        (2, "Intervals", "intervals", 8.0, 45,
         [_step("warmup", 10), _step("interval", 4, None, "5:00/km", 4),
          _step("cooldown", 10)]),
        (5, "Long run", "long", 12.0, 90, None),
        (7, "Easy 6K", "easy", 6.0, 35, None),
        (9, "Intervals", "intervals", 9.0, 50, None),
        (10, "Strength", "strength", None, 40,
         [_step("run", 40, None, "gym session")]),
        (12, "Long run", "long", 14.0, 105, None),
        (14, "Easy 6K", "easy", 6.0, 35, None),
        (16, "Tempo", "tempo", 10.0, 55, None),
        (19, "Long run", "long", 16.0, 120, None),
        (21, "Rest", "rest", None, None, []),
        (23, "Tempo", "tempo", 8.0, 45, None),
        (26, "Long run", "long", 10.0, 75, None),
    ]
    days = []
    for offset, name, kind, km, minutes, steps in rows:
        days.append({
            "date": (start + timedelta(days=offset)).isoformat(),
            "name": name, "kind": kind, "sport": "run",
            "duration_min": minutes, "distance_km": km,
            "steps": steps if steps is not None
            else [_step("run", minutes, km)],
        })
    return {"name": "Frozen Gnome build", "weeks": 4,
            "start_date": start.isoformat(), "days": days}


def _confirm(client, plan, source="ai", include=None, name=None):
    data = {
        "plan_json": json.dumps(plan),
        "source": source,
        "plan_name": name if name is not None else plan["name"],
        "goal_race_name": "Frozen Gnome 50K",
        "goal_race_date": "",
        "goal_distance_km": "50",
        "include_day": include if include is not None
        else [d["date"] for d in plan["days"]],
    }
    return client.post("/plan/confirm", data=data,
                       follow_redirects=False)


# ---------------------------------------------------------------------------
# Calendar page
# ---------------------------------------------------------------------------

def test_calendar_requires_login(client):
    resp = client.get("/calendar", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/login"


def test_calendar_empty_state_offers_both_doors(client):
    _register(client)
    resp = client.get("/calendar")
    assert resp.status_code == 200
    assert "No training plan yet" in resp.text
    assert "Generate an AI plan" in resp.text
    assert "Import a coach plan" in resp.text


def test_calendar_shows_plan_weeks_and_status(client):
    user = _register(client)
    plan = _good_plan()
    _confirm(client, plan)
    resp = client.get("/calendar")
    assert resp.status_code == 200
    assert "Frozen Gnome build" in resp.text
    assert "Week 1" in resp.text and "Week 4" in resp.text
    assert "Intervals" in resp.text
    assert "Not pushed yet" in resp.text
    assert "Strength - Tsukiyo calendar only" in resp.text
    assert "Rest day" in resp.text
    assert "Push plan to COROS" in resp.text
    saved = db.get_training_plan(user["id"])
    assert saved["status"] == "active"
    assert len(db.list_plan_days(user["id"], saved["id"])) == 13


def test_calendar_is_owner_scoped(client):
    _register(client, "alan@test.com")
    _confirm(client, _good_plan())
    client.get("/calendar")  # pop the saved-plan flash message
    client.post("/logout")
    _register(client, "adyn@test.com")
    resp = client.get("/calendar")
    assert "No training plan yet" in resp.text
    assert "Frozen Gnome build" not in resp.text


# ---------------------------------------------------------------------------
# AI generate -> review -> confirm
# ---------------------------------------------------------------------------

def test_generate_shows_review_and_stores_nothing(client, monkeypatch):
    user = _register(client)
    monkeypatch.setattr(main, "request_ai_plan",
                        lambda inputs: _good_plan())
    resp = client.post("/plan/generate", data={
        "goal_race_name": "Frozen Gnome 50K",
        "goal_race_date": "", "goal_distance": "50",
        "start_date": _next_monday().isoformat(), "weeks": "4",
        "days_per_week": "5", "weekday_minutes": "60",
        "weekend_long_hours": "4",
        "weekend_long_extra_minutes": "0",
        "experience": "first_ultra"})
    assert resp.status_code == 200
    assert "Review your plan" in resp.text
    assert "Nothing is saved yet" in resp.text
    assert "Confirm plan" in resp.text
    assert db.get_training_plan(user["id"]) is None


def test_generate_validation_failure_stores_nothing(client, monkeypatch):
    user = _register(client)

    def bad(inputs):
        raise AIPlanError("Plan failed validation: weeks must be 4-16")

    monkeypatch.setattr(main, "request_ai_plan", bad)
    resp = client.post("/plan/generate", data={
        "goal_race_name": "", "goal_race_date": "",
        "goal_distance": "50",
        "start_date": _next_monday().isoformat(), "weeks": "4",
        "days_per_week": "5", "weekday_minutes": "60",
        "weekend_long_hours": "4",
        "weekend_long_extra_minutes": "0",
        "experience": "first_ultra"})
    assert resp.status_code == 200
    assert "did not check out" in resp.text
    assert db.get_training_plan(user["id"]) is None


def test_generate_not_configured_message(client, monkeypatch):
    _register(client)

    def missing(inputs):
        raise AIPlanNotConfigured("OPENAI_API_KEY is not set.")

    monkeypatch.setattr(main, "request_ai_plan", missing)
    resp = client.post("/plan/generate", data={
        "goal_race_name": "", "goal_race_date": "",
        "goal_distance": "50",
        "start_date": _next_monday().isoformat(), "weeks": "4",
        "days_per_week": "5", "weekday_minutes": "60",
        "weekend_long_hours": "4",
        "weekend_long_extra_minutes": "0",
        "experience": "first_ultra"})
    assert "not set up on this server" in resp.text


def test_generate_form_does_not_prefill_optional_race(client):
    user = _register(client)
    db.save_race_plan(user["id"], "Frozen Gnome 50K", 50.0, 1250.0,
                      5, 5 * 3600)
    resp = client.get("/plan")
    assert resp.status_code == 200
    assert "Frozen Gnome 50K" not in resp.text
    assert "Race details (optional)" in resp.text


# ---------------------------------------------------------------------------
# Confirm: revalidation, unticked days, replace, delete
# ---------------------------------------------------------------------------

def test_confirm_revalidates_and_rejects_bad_plan(client):
    user = _register(client)
    plan = _good_plan()
    plan["weeks"] = 99
    resp = _confirm(client, plan)
    assert resp.status_code == 200
    assert "did not pass validation" in resp.text
    assert db.get_training_plan(user["id"]) is None


def test_confirm_unticked_days_are_removed(client):
    user = _register(client)
    plan = _good_plan()
    include = [d["date"] for d in plan["days"]
               if d["kind"] != "strength"]
    resp = _confirm(client, plan, include=include)
    assert resp.status_code == 303
    saved = db.get_training_plan(user["id"])
    kinds = [d["kind"] for d in db.list_plan_days(user["id"],
                                                  saved["id"])]
    assert "strength" not in kinds
    assert len(kinds) == 12


def test_confirm_renames_plan(client):
    user = _register(client)
    _confirm(client, _good_plan(), name="Andrews build")
    assert db.get_training_plan(user["id"])["name"] == "Andrews build"


def test_confirm_replaces_previous_plan(client):
    user = _register(client)
    _confirm(client, _good_plan())
    second = _good_plan()
    second["name"] = "Second build"
    _confirm(client, second)
    saved = db.get_training_plan(user["id"])
    assert saved["name"] == "Second build"
    assert len(db.list_plan_days(user["id"], saved["id"])) == 13


def test_delete_plan(client):
    user = _register(client)
    _confirm(client, _good_plan())
    resp = client.post("/plan/delete", follow_redirects=False)
    assert resp.status_code == 303
    assert db.get_training_plan(user["id"]) is None
    resp = client.get("/calendar")
    assert "No training plan yet" in resp.text
    assert "stay on your COROS calendar" in resp.text


def test_plan_routes_require_login(client):
    for path in ("/plan", "/plan/import"):
        resp = client.get(path, follow_redirects=False)
        assert resp.status_code == 303
        assert resp.headers["location"] == "/login"
    for path in ("/plan/push", "/plan/delete", "/plan/confirm"):
        resp = client.post(path, data={}, follow_redirects=False)
        assert resp.status_code == 303
        assert resp.headers["location"] == "/login"
