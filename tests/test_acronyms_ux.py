"""Tests for the beta-week acronyms slice: plain-language glosses for
NGP and rTSS wherever they appear, and a history-gap message in place
of the bare "Needs attention" when the training history has a big hole
(Adyn: a June long run, then only November runs synced)."""

from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.auth import get_user_by_email, set_race_date
from app.db import get_activities_for_user, insert_activity
from app.main import app
from app.metrics import (
    DEFAULT_FUEL_TARGETS,
    race_prep_context,
)

GLOSS_NGP = "NGP is your pace adjusted for hills"
GLOSS_RTSS = "rTSS is how hard the run was for you"


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _register(client):
    client.post("/register", data={"email": "alan@test.com", "password": "password123"})
    return get_user_by_email("alan@test.com")


def _run(start, km=10.0, hours=1.0, h1=None, h2=None):
    """One activity dict for pure-function tests."""
    run = {"id": 1, "start_time": f"{start}T06:00:00",
           "distance_km": km, "duration_s": hours * 3600,
           "elev_gain_m": 200.0}
    if h1 and h2:
        run["ngp_first_half_s_per_km"] = h1
        run["ngp_second_half_s_per_km"] = h2
        run["fade_start_hour"] = 5
    return run


def _ctx(activities, today=None):
    return race_prep_context(
        (date.today() + timedelta(days=42)).isoformat(),
        activities, {}, DEFAULT_FUEL_TARGETS, {},
        today=today or date.today())


def _seed(client, user_id, runs):
    for i, run in enumerate(runs):
        insert_activity(f"run{i}.gpx", run, user_id)


# --- History gap: pure function ---

def test_adyn_shape_flags_history_gap():
    # A June long run with an 18% fade, then only November short runs:
    # the June-November hole is 141 days.
    acts = [
        _run("2026-06-15", km=60.0, hours=8.0, h1=360.0, h2=424.8),
        _run("2026-11-03"),
        _run("2026-11-05"),
        _run("2026-11-07"),
    ]
    ctx = _ctx(acts, today=date(2026, 11, 10))
    assert ctx["history_gap_days"] == 141
    assert ctx["has_history_gap"] is True
    assert ctx["durability"]["flagged"] is True  # 18% fade still flags
    assert ctx["durability"]["run_date"] == "2026-06-15"


def test_continuous_training_has_no_gap():
    acts = [_run(f"2026-11-0{i}") for i in (1, 3, 5, 7, 9)]
    ctx = _ctx(acts, today=date(2026, 11, 10))
    assert ctx["history_gap_days"] == 2
    assert ctx["has_history_gap"] is False


def test_gap_needs_two_dated_runs():
    assert _ctx([])["history_gap_days"] is None
    assert _ctx([])["has_history_gap"] is False
    assert _ctx([_run("2026-11-01")])["history_gap_days"] is None
    assert _ctx([_run("2026-11-01")])["has_history_gap"] is False


# --- History gap: rendered ---

def test_race_plan_shows_gap_message_for_adyn_shape(client):
    user = _register(client)
    set_race_date(user["id"], (date.today() + timedelta(days=42)).isoformat())
    _seed(client, user["id"], [
        {"start_time": "2026-06-15T06:00:00", "distance_km": 60.0,
         "duration_s": 8 * 3600, "elev_gain_m": 1500.0, "rtss": 400.0,
         "ngp_first_half_s_per_km": 360.0,
         "ngp_second_half_s_per_km": 424.8, "fade_start_hour": 5},
        {"start_time": "2026-11-03T06:00:00", "distance_km": 10.0,
         "duration_s": 3600, "elev_gain_m": 200.0, "rtss": 60.0},
        {"start_time": "2026-11-05T06:00:00", "distance_km": 10.0,
         "duration_s": 3600, "elev_gain_m": 200.0, "rtss": 60.0},
    ])
    r = client.get("/race-plan")
    assert r.status_code == 200
    assert "Needs attention" in r.text  # the fade itself still flags
    assert "training history has a 141-day gap" in r.text
    assert "based on incomplete history" in r.text


def test_race_plan_no_gap_message_for_continuous_training(client):
    user = _register(client)
    set_race_date(user["id"], (date.today() + timedelta(days=42)).isoformat())
    today = date.today()
    _seed(client, user["id"], [
        {"start_time": f"{(today - timedelta(days=i)).isoformat()}T06:00:00",
         "distance_km": 10.0, "duration_s": 3600, "elev_gain_m": 200.0,
         "rtss": 60.0}
        for i in (1, 3, 5, 7, 9)])
    r = client.get("/race-plan")
    assert r.status_code == 200
    assert "training history has a" not in r.text
    assert "based on incomplete history" not in r.text


# --- NGP / rTSS glosses: rendered ---

def test_dashboard_glosses_ngp_and_rtss(client):
    user = _register(client)
    _seed(client, user["id"], [
        {"start_time": "2026-11-09T06:00:00", "distance_km": 10.0,
         "duration_s": 3600, "elev_gain_m": 200.0, "rtss": 60.0,
         "ngp_s_per_km": 330.0}])
    r = client.get("/")
    assert r.status_code == 200
    assert GLOSS_NGP in r.text
    assert GLOSS_RTSS in r.text


def test_activities_page_glosses_ngp_and_rtss(client):
    user = _register(client)
    _seed(client, user["id"], [
        {"start_time": "2026-11-09T06:00:00", "distance_km": 10.0,
         "duration_s": 3600, "elev_gain_m": 200.0, "rtss": 60.0,
         "ngp_s_per_km": 330.0}])
    r = client.get("/activities")
    assert r.status_code == 200
    assert GLOSS_NGP in r.text
    assert GLOSS_RTSS in r.text


def test_activity_page_glosses_ngp_and_rtss(client):
    user = _register(client)
    _seed(client, user["id"], [
        {"start_time": "2026-11-09T06:00:00", "distance_km": 10.0,
         "duration_s": 3600, "elev_gain_m": 200.0, "rtss": 60.0,
         "ngp_s_per_km": 330.0}])
    act_id = get_activities_for_user(user["id"])[0]["id"]
    r = client.get(f"/activities/{act_id}")
    assert r.status_code == 200
    assert GLOSS_NGP in r.text
    assert GLOSS_RTSS in r.text


def test_race_plan_defines_ngp(client):
    user = _register(client)
    r = client.get("/race-plan")
    assert r.status_code == 200
    assert "NGP — your pace adjusted for hills" in r.text
