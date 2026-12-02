"""Tests for slice 24: race execution plan. The goal time sets the
average pace on the course; total vert gives a Minetti course factor
(flat-equivalent pace); a measured fade over 15% slows the segments
starting at or after halfway, and the plan total then runs over the
goal - stated plainly, never hidden by speeding up the early miles.
Fuel is the per-hour targets times each segment's duration. Nothing
here is a score, and the course factor and fade adjustment are
estimates, labeled as such in the UI."""

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.auth import get_user_by_email, set_race_date, set_threshold_pace
from app.db import (
    get_race_plan,
    insert_activity,
    save_race_plan,
    upsert_fitness_assessment,
)
from app.main import app
from app.metrics import (
    DEFAULT_FUEL_TARGETS,
    course_cost_factor,
    latest_fade_pct,
    parse_goal_time,
    predict_50k,
    race_plan_context,
    suggested_goal_s,
)

GNOME = {"race_name": "Frozen Gnome 50K", "distance_km": 50.0,
         "vert_m": 1250.0, "loops": 5, "goal_s": 19800}  # 5:30:00
THRESHOLD = 282  # 4:42 /km, Alan's COROS threshold pace

_FITNESS = {
    "vo2max": 56,
    "running_level": 82,
    "threshold_pace_s_per_km": 282,
    "predictions": {"5k": 1356, "10k": 2823, "half": 6296,
                    "marathon": 13215},
}


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _register(client):
    client.post("/register", data={"email": "alan@test.com", "password": "password123"})
    return get_user_by_email("alan@test.com")


def _fade_run(h1=360.0, h2=424.8, start="2026-11-20"):
    """A 60 km long run with stored first/second-half NGPs.
    h1 360 -> h2 424.8 is an 18% fade."""
    return {"start_time": f"{start}T06:00:00", "distance_km": 60.0,
            "duration_s": 8 * 3600, "elev_gain_m": 1500.0,
            "ngp_first_half_s_per_km": h1,
            "ngp_second_half_s_per_km": h2,
            "fade_start_hour": 5}


# --- Goal-time parsing ---

def test_parse_goal_time_forms():
    assert parse_goal_time("5:30:00") == 19800
    assert parse_goal_time("5:30") == 19800  # two parts: hours:minutes
    assert parse_goal_time("19800") == 19800
    assert parse_goal_time("0:45:00") == 2700
    assert parse_goal_time("  4:23:40 ") == 15820


def test_parse_goal_time_empty_is_none():
    assert parse_goal_time("") is None
    assert parse_goal_time(None) is None


def test_parse_goal_time_rejects_bad_input():
    for bad in ("abc", "5:70:00", "5:30:60", "5:30:00:00", "-1:00:00",
                "0:00:30"):
        with pytest.raises(ValueError):
            parse_goal_time(bad)


# --- Goal suggestion + course factor ---

def test_suggested_goal_only_for_50k_with_prediction():
    assert suggested_goal_s(50.0, {"pred_50k_s": 15820}) == 15820
    assert suggested_goal_s(42.195, {"pred_50k_s": 15820}) is None
    assert suggested_goal_s(50.0, None) is None
    assert suggested_goal_s(50.0, {}) is None


def test_course_cost_factor():
    assert course_cost_factor(50.0, 0) == 1.0
    assert course_cost_factor(50.0, 1250.0) == 1.032
    # More vert costs more; the factor never goes below flat.
    assert course_cost_factor(50.0, 2500.0) == 1.128
    assert course_cost_factor(50.0, 1250.0) > 1.0


def test_latest_fade_pct():
    assert latest_fade_pct([]) is None
    assert latest_fade_pct([_fade_run()]) == 18.0
    assert latest_fade_pct([_fade_run(h2=396.0)]) == 10.0
    # A short run has no fade data.
    short = {"start_time": "2026-11-20T06:00:00", "distance_km": 10.0,
             "duration_s": 3600.0}
    assert latest_fade_pct([short]) is None


# --- Pacing math ---

def test_flat_race_even_pace():
    plan = {"distance_km": 42.195, "vert_m": 0, "loops": None,
            "goal_s": 13215}  # 3:40:15 marathon
    ctx = race_plan_context(plan, THRESHOLD, [], DEFAULT_FUEL_TARGETS)
    assert ctx["course_factor"] == 1.0
    assert ctx["goal_avg_pace_display"] == "5:13"
    assert ctx["flat_equiv_pace_display"] == "5:13"
    assert ctx["effort_ratio"] == 1.11
    assert len(ctx["segments"]) == 5  # 10, 10, 10, 10, 2.2 km
    assert ctx["segments"][-1]["km"] == 2.2
    assert ctx["segments"][0]["label"] == "Km 0-10"
    assert ctx["total_display"] == "3:40:15"
    assert ctx["over_goal_display"] is None
    assert ctx["fade_applied"] is False


def test_gnome_looped_plan():
    ctx = race_plan_context(GNOME, THRESHOLD, [], DEFAULT_FUEL_TARGETS)
    assert ctx["race_name"] == "Frozen Gnome 50K"
    assert ctx["goal_avg_pace_display"] == "6:36"
    assert ctx["flat_equiv_pace_display"] == "6:24"
    assert ctx["course_factor"] == 1.032
    assert ctx["effort_ratio"] == 1.4
    assert ctx["goal_faster_than_threshold"] is False
    assert len(ctx["segments"]) == 5
    assert [s["label"] for s in ctx["segments"]] == [
        "Loop 1", "Loop 2", "Loop 3", "Loop 4", "Loop 5"]
    assert all(s["km"] == 10.0 for s in ctx["segments"])
    assert ctx["segments"][-1]["cum_display"] == "5:30:00"
    assert ctx["total_display"] == "5:30:00"
    assert ctx["over_goal_display"] is None


def test_gnome_fuel_per_loop():
    ctx = race_plan_context(GNOME, THRESHOLD, [], DEFAULT_FUEL_TARGETS)
    loop = ctx["segments"][0]  # 10 km at 6:36/km = 1.1 h
    assert loop["carbs_g"] == 82  # 75 g/h x 1.1 h
    assert loop["sodium_mg"] == 495  # 450 mg/h x 1.1 h
    assert loop["fluid_ml"] == 715  # 650 ml/h x 1.1 h
    assert loop["bottles"] == 2  # 715 ml, 500 ml bottles, rounded up
    assert loop["gels"] == 4  # 82 g, 25 g gels, rounded up
    assert ctx["total_carbs_g"] == 410
    assert ctx["total_sodium_mg"] == 2475
    assert ctx["total_fluid_ml"] == 3575


def test_non_looped_fuel_per_hour():
    plan = {"distance_km": 30.0, "vert_m": 0, "loops": None,
            "goal_s": 10800}  # 3:00:00, exactly 1 h per 10 km
    ctx = race_plan_context(plan, THRESHOLD, [], DEFAULT_FUEL_TARGETS)
    assert len(ctx["segments"]) == 3
    seg = ctx["segments"][0]
    assert seg["carbs_g"] == 75
    assert seg["sodium_mg"] == 450
    assert seg["fluid_ml"] == 650
    assert seg["bottles"] == 2
    assert seg["gels"] == 3


def test_fade_over_15_slows_second_half():
    ctx = race_plan_context(GNOME, THRESHOLD, [_fade_run()],
                            DEFAULT_FUEL_TARGETS)
    assert ctx["fade_pct"] == 18.0
    assert ctx["fade_applied"] is True
    # Loops 1-3 start before halfway (25 km); loops 4-5 slow by 18%.
    assert [s["faded"] for s in ctx["segments"]] == [
        False, False, False, True, True]
    assert ctx["segments"][0]["pace_display"] == "6:36"
    assert ctx["segments"][3]["pace_display"] == "7:47"
    assert ctx["total_display"] == "5:53:46"
    assert ctx["over_goal_display"] == "23:46"
    assert ctx["total_carbs_g"] == 440


def test_fade_under_15_applies_nothing():
    ctx = race_plan_context(GNOME, THRESHOLD, [_fade_run(h2=396.0)],
                            DEFAULT_FUEL_TARGETS)
    assert ctx["fade_pct"] == 10.0
    assert ctx["fade_applied"] is False
    assert ctx["total_display"] == "5:30:00"
    assert ctx["over_goal_display"] is None


def test_goal_faster_than_threshold_flagged():
    plan = {"distance_km": 50.0, "vert_m": 0, "loops": None,
            "goal_s": 10800}  # 3:36/km - faster than a 4:42 threshold
    ctx = race_plan_context(plan, THRESHOLD, [], DEFAULT_FUEL_TARGETS)
    assert ctx["goal_faster_than_threshold"] is True


def test_plan_context_empty_states():
    assert race_plan_context(None, THRESHOLD, [], DEFAULT_FUEL_TARGETS) is None
    assert race_plan_context(GNOME, None, [], DEFAULT_FUEL_TARGETS) is None
    assert race_plan_context({**GNOME, "goal_s": None}, THRESHOLD, [],
                             DEFAULT_FUEL_TARGETS) is None
    assert race_plan_context({**GNOME, "distance_km": 0}, THRESHOLD, [],
                             DEFAULT_FUEL_TARGETS) is None


# --- Storage ---

def test_migration_creates_race_plans_table(client):
    conn = db.get_connection()
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND "
        "name='race_plans'").fetchall()
    conn.close()
    assert len(rows) == 1


def test_save_and_get_race_plan_round_trip(client):
    user = _register(client)
    saved = save_race_plan(user["id"], "Frozen Gnome 50K", 50.0, 1250.0, 5,
                           19800)
    assert saved["race_name"] == "Frozen Gnome 50K"
    assert saved["distance_km"] == 50.0
    assert saved["loops"] == 5
    assert saved["goal_s"] == 19800
    assert get_race_plan(user["id"])["race_name"] == "Frozen Gnome 50K"


def test_save_replaces_previous_plan(client):
    user = _register(client)
    save_race_plan(user["id"], "First", 50.0, 0, None, 19800)
    save_race_plan(user["id"], "Second", 42.195, 500.0, None, 13215)
    plan = get_race_plan(user["id"])
    assert plan["race_name"] == "Second"
    assert plan["distance_km"] == 42.195


def test_get_race_plan_none_when_missing(client):
    user = _register(client)
    assert get_race_plan(user["id"]) is None


# --- The page ---

def test_race_plan_requires_login(client):
    r = client.get("/race-plan", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"].endswith("/login")


def test_race_plan_no_race_date_empty_state(client):
    _register(client)
    r = client.get("/race-plan")
    assert r.status_code == 200
    assert "Set your race date" in r.text


def test_race_plan_no_threshold_empty_state(client):
    user = _register(client)
    set_race_date(user["id"], "2027-01-09")
    r = client.get("/race-plan")
    assert r.status_code == 200
    assert "Set your threshold pace" in r.text


def test_race_plan_no_plan_shows_form(client):
    user = _register(client)
    set_race_date(user["id"], "2027-01-09")
    set_threshold_pace(user["id"], "4:42")
    r = client.get("/race-plan")
    assert r.status_code == 200
    assert "No plan saved yet" in r.text
    assert "Goal time" in r.text


def test_race_plan_suggests_50k_from_predictor(client):
    user = _register(client)
    set_race_date(user["id"], "2027-01-09")
    set_threshold_pace(user["id"], "4:42")
    upsert_fitness_assessment(user["id"], _FITNESS, predict_50k(_FITNESS))
    r = client.get("/race-plan")
    assert r.status_code == 200
    assert "Suggested from your COROS 50K prediction: 4:23:40" in r.text


def test_save_plan_via_post_renders_gnome(client):
    user = _register(client)
    set_race_date(user["id"], "2027-01-09")
    set_threshold_pace(user["id"], "4:42")
    r = client.post("/race-plan", data={
        "race_name": "Frozen Gnome 50K", "distance_km": "50",
        "vert_m": "1250", "loops": "5", "goal_time": "5:30:00"},
        follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"].endswith("/race-plan")
    r = client.get("/race-plan")
    assert "Frozen Gnome 50K" in r.text
    assert "Loop 1" in r.text
    assert "Loop 5" in r.text
    assert "5:30:00" in r.text
    assert "6:24" in r.text  # flat-equivalent pace
    assert "Looped course" in r.text
    assert "Race plan saved." in r.text


def test_save_plan_with_fade_shows_over_goal(client):
    user = _register(client)
    set_race_date(user["id"], "2027-01-09")
    set_threshold_pace(user["id"], "4:42")
    insert_activity("long.gpx", _fade_run(), user["id"])
    client.post("/race-plan", data={
        "race_name": "Frozen Gnome 50K", "distance_km": "50",
        "vert_m": "1250", "loops": "5", "goal_time": "5:30:00"})
    r = client.get("/race-plan")
    assert "5:53:46" in r.text
    assert "23:46" in r.text
    assert "(faded)" in r.text


def test_save_plan_invalid_input_keeps_old_plan(client):
    user = _register(client)
    set_race_date(user["id"], "2027-01-09")
    set_threshold_pace(user["id"], "4:42")
    r = client.post("/race-plan", data={
        "race_name": "Bad", "distance_km": "0",
        "vert_m": "0", "loops": "", "goal_time": "5:30:00"},
        follow_redirects=False)
    assert r.status_code == 303
    r = client.get("/race-plan")
    assert "Could not save the plan" in r.text
    assert get_race_plan(user["id"]) is None
    r = client.post("/race-plan", data={
        "race_name": "Bad", "distance_km": "50",
        "vert_m": "0", "loops": "", "goal_time": "not a time"},
        follow_redirects=False)
    r = client.get("/race-plan")
    assert "Could not save the plan" in r.text
    assert get_race_plan(user["id"]) is None


def test_threshold_from_fitness_assessment_when_unset(client):
    # No threshold pace on the user, but the COROS fitness assessment
    # has one: the plan still builds (same fallback as race prep).
    user = _register(client)
    set_race_date(user["id"], "2027-01-09")
    upsert_fitness_assessment(user["id"], _FITNESS, predict_50k(_FITNESS))
    client.post("/race-plan", data={
        "race_name": "Frozen Gnome 50K", "distance_km": "50",
        "vert_m": "1250", "loops": "5", "goal_time": "5:30:00"})
    r = client.get("/race-plan")
    assert "Frozen Gnome 50K" in r.text
    assert "Threshold 4:42 /km" in r.text


# --- Dashboard card ---

def test_dashboard_hides_card_without_plan(client):
    user = _register(client)
    set_race_date(user["id"], "2027-01-09")
    set_threshold_pace(user["id"], "4:42")
    r = client.get("/")
    assert r.status_code == 200
    assert "Full plan" not in r.text


def test_dashboard_shows_card_with_plan(client):
    user = _register(client)
    set_race_date(user["id"], "2027-01-09")
    set_threshold_pace(user["id"], "4:42")
    save_race_plan(user["id"], "Frozen Gnome 50K", 50.0, 1250.0, 5, 19800)
    r = client.get("/race-plan")
    assert r.status_code == 200
    assert "Race plan" in r.text
    assert "Frozen Gnome 50K" in r.text
    assert "5:30:00" in r.text
    assert "Segments" in r.text