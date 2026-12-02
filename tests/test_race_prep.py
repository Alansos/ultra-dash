"""Tests for slice 22: race-prep dashboard card. Measured pillars only:
no invented scores, and a pillar flags only when a concrete rule fires
(durability fade over 15%, fueling adherence under 50%)."""

from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.auth import get_user_by_email, set_race_date
from app.db import (
    get_activities_for_user,
    insert_activity,
    upsert_fuel_log,
    upsert_sleep,
)
from app.main import app
from app.metrics import (
    DEFAULT_FUEL_TARGETS,
    long_runs,
    race_prep_context,
    sleep_summary,
)


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _register(client):
    client.post("/register", data={"email": "alan@test.com", "password": "password123"})
    return get_user_by_email("alan@test.com")


def _long_run(start, km=60.0, hours=8.0, h1=360.0, h2=420.0, elev=1500.0,
              fade_start_hour=5, run_id=1, rtss=None):
    """One long-run activity dict (no DB needed for pure-function tests)."""
    return {"id": run_id, "start_time": f"{start}T06:00:00",
            "distance_km": km, "duration_s": hours * 3600,
            "elev_gain_m": elev,
            "ngp_first_half_s_per_km": h1,
            "ngp_second_half_s_per_km": h2,
            "fade_start_hour": fade_start_hour, "rtss": rtss}


def _fuel_rows(hours, carbs=75):
    return [{"hour": h, "carbs_g": carbs} for h in hours]


def _ctx(race_date=None, activities=None, fuel_logs=None, today=None):
    return race_prep_context(
        race_date, activities or [], fuel_logs or {}, DEFAULT_FUEL_TARGETS,
        {}, today=today or date.today())


# --- Countdown / empty state ---

def test_no_race_date_empty_state():
    ctx = _ctx()
    assert ctx["has_race"] is False
    assert ctx["days_to_race"] is None


def test_days_to_race_countdown():
    today = date.today()
    race = (today + timedelta(days=30)).isoformat()
    ctx = _ctx(race_date=race, today=today)
    assert ctx["has_race"] is True
    assert ctx["days_to_race"] == 30


def test_past_race_date():
    today = date.today()
    race = (today - timedelta(days=5)).isoformat()
    ctx = _ctx(race_date=race, today=today)
    assert ctx["has_race"] is True
    assert ctx["days_to_race"] == -5


# --- Durability ---

def test_durability_flag_fires():
    today = date.today()
    start = today - timedelta(days=5)
    ctx = _ctx(activities=[_long_run(start)], today=today)
    assert ctx["durability"]["fade_pct"] == 16.7  # (420-360)/360
    assert ctx["durability"]["flagged"] is True
    assert ctx["durability"]["run_date"] == start.isoformat()
    assert ctx["durability"]["longest_30d_km"] == 60.0
    assert ctx["durability"]["longest_30d_date"] == start.isoformat()
    assert any("16.7%" in r and "hour 5" in r
               for r in ctx["recommendations"])


def test_durability_flag_boundary_15_pct_is_not_flagged():
    today = date.today()
    ctx = _ctx(activities=[_long_run(today - timedelta(days=5),
                                      h1=360.0, h2=414.0)], today=today)
    assert ctx["durability"]["fade_pct"] == 15.0
    assert ctx["durability"]["flagged"] is False


def test_durability_no_flag_when_fade_small():
    today = date.today()
    ctx = _ctx(activities=[_long_run(today - timedelta(days=5),
                                      h1=360.0, h2=380.0)], today=today)
    assert ctx["durability"]["fade_pct"] == 5.6
    assert ctx["durability"]["flagged"] is False


def test_durability_no_long_run():
    today = date.today()
    short = {"id": 1, "start_time": f"{today}T06:00:00", "distance_km": 10.0,
             "duration_s": 3600.0, "elev_gain_m": 100.0,
             "ngp_first_half_s_per_km": None,
             "ngp_second_half_s_per_km": None, "fade_start_hour": None,
             "rtss": None}
    ctx = _ctx(activities=[short], today=today)
    assert ctx["durability"]["has_long_run"] is False
    assert ctx["durability"]["fade_pct"] is None
    assert ctx["durability"]["flagged"] is False


def test_durability_no_quarters_no_flag():
    today = date.today()
    ctx = _ctx(activities=[_long_run(today - timedelta(days=5),
                                      h1=None, h2=None)], today=today)
    assert ctx["durability"]["has_long_run"] is True
    assert ctx["durability"]["fade_pct"] is None
    assert ctx["durability"]["flagged"] is False


def test_long_runs_gate():
    today = date.today()
    too_short = {"id": 1, "start_time": f"{today}T06:00:00",
                 "distance_km": 40.0, "duration_s": 5 * 3600,
                 "elev_gain_m": 0.0}
    just_km = {"id": 2, "start_time": f"{today}T06:00:00",
               "distance_km": 50.0, "duration_s": 4 * 3600,
               "elev_gain_m": 0.0}
    just_hours = {"id": 3, "start_time": f"{today}T06:00:00",
                  "distance_km": 49.0, "duration_s": 6 * 3600,
                  "elev_gain_m": 0.0}
    assert [r["id"] for r in long_runs([too_short, just_km, just_hours])] == [2, 3]


# --- Fueling ---

def test_fueling_flag_fires():
    today = date.today()
    run = _long_run(today - timedelta(days=5))
    ctx = _ctx(activities=[run], fuel_logs={1: _fuel_rows([1, 2, 3])},
               today=today)
    assert ctx["fueling"]["state"] == "logged"
    assert ctx["fueling"]["adherence_pct"] == 37.5  # 3 of 8 hours
    assert ctx["fueling"]["flagged"] is True
    assert ctx["fueling"]["missed_text"] == "hours 4-8"
    assert any("hours 4-8" in r for r in ctx["recommendations"])


def test_fueling_no_flag_when_most_hours_hit():
    today = date.today()
    run = _long_run(today - timedelta(days=5))
    ctx = _ctx(activities=[run], fuel_logs={1: _fuel_rows([1, 2, 3, 4, 5, 6])},
               today=today)
    assert ctx["fueling"]["adherence_pct"] == 75.0
    assert ctx["fueling"]["flagged"] is False


def test_fueling_no_logs_state():
    today = date.today()
    run = _long_run(today - timedelta(days=5))
    ctx = _ctx(activities=[run], fuel_logs={}, today=today)
    assert ctx["fueling"]["state"] == "no_logs"
    assert ctx["fueling"]["adherence_pct"] is None
    assert ctx["fueling"]["flagged"] is False


def test_fueling_no_long_runs_state():
    ctx = _ctx()
    assert ctx["fueling"]["state"] == "no_long_runs"
    assert ctx["fueling"]["flagged"] is False


def test_fueling_flag_with_all_hours_under_target():
    # Every hour logged, but all under target: no missed hours, yet
    # adherence is 0% and the recommendation names the target instead.
    today = date.today()
    run = _long_run(today - timedelta(days=5))
    ctx = _ctx(activities=[run],
               fuel_logs={1: _fuel_rows(range(1, 9), carbs=40)},
               today=today)
    assert ctx["fueling"]["adherence_pct"] == 0.0
    assert ctx["fueling"]["missed_text"] is None
    assert ctx["fueling"]["flagged"] is True
    assert any("0.0%" in r and "75g" in r for r in ctx["recommendations"])


# --- Elevation ---

def test_elevation_totals_and_trend():
    today = date.today()

    def run(days_ago, elev, run_id):
        return {"id": run_id,
                "start_time": f"{today - timedelta(days=days_ago)}T06:00:00",
                "distance_km": 10.0, "duration_s": 3600.0,
                "elev_gain_m": elev}

    ctx = _ctx(activities=[run(10, 1000.0, 1), run(40, 500.0, 2),
                           run(5, 200.0, 3)], today=today)
    assert ctx["elevation"]["vert_4w_m"] == 1200
    assert ctx["elevation"]["vert_prev_4w_m"] == 500
    assert ctx["elevation"]["change_pct"] == 140.0


# --- Aerobic ---

def test_aerobic_ctl_vs_week_ago():
    today = date.today()

    def run(days_ago, rtss, run_id):
        return {"id": run_id,
                "start_time": f"{today - timedelta(days=days_ago)}T06:00:00",
                "distance_km": 10.0, "duration_s": 3600.0,
                "elev_gain_m": 100.0, "rtss": rtss}

    ctx = _ctx(activities=[run(10, 100.0, 1), run(0, 50.0, 2)], today=today)
    assert ctx["aerobic"]["ctl"] is not None
    assert ctx["aerobic"]["ctl_7d_ago"] is not None


def test_aerobic_no_data():
    ctx = _ctx()
    assert ctx["aerobic"]["ctl"] is None
    assert ctx["aerobic"]["ctl_7d_ago"] is None


def test_aerobic_fitness_passthrough():
    ctx = race_prep_context(
        None, [], {}, DEFAULT_FUEL_TARGETS, {},
        fitness={"vo2max": 56, "threshold_pace_s_per_km": 282},
        today=date.today())
    assert ctx["aerobic"]["vo2max"] == 56
    assert ctx["aerobic"]["threshold_pace_display"] == "4:42"


def test_aerobic_threshold_falls_back_to_user_setting():
    ctx = race_prep_context(
        None, [], {}, DEFAULT_FUEL_TARGETS, {},
        threshold_pace_s_per_km=300, today=date.today())
    assert ctx["aerobic"]["threshold_pace_display"] == "5:00"


# --- Sleep ---

def test_sleep_passthrough():
    today = date.today()
    summary = sleep_summary([
        {"date": (today - timedelta(days=i)).isoformat(),
         "total_minutes": 450, "score": 80} for i in (2, 1, 0)])
    ctx = race_prep_context(None, [], {}, DEFAULT_FUEL_TARGETS, summary,
                            today=today)
    assert ctx["sleep"]["avg_7d_display"] == "7h 30m"
    assert ctx["sleep"]["nights_7d"] == 3


# --- Recommendations / all-clear ---

def test_all_clear_message_when_nothing_flagged():
    ctx = _ctx()
    assert ctx["all_clear"] is True
    assert ctx["recommendations"] == ["On track: no weak pillars right now."]


# --- Dashboard rendering ---

def _seed_long_run_db(client, user_id, days_ago=5, h1=360.0, h2=420.0):
    start = date.today() - timedelta(days=days_ago)
    insert_activity(
        "long.gpx",
        {"start_time": f"{start}T06:00:00", "distance_km": 60.0,
         "duration_s": 8 * 3600, "elev_gain_m": 1500.0, "rtss": 400.0,
         "ngp_first_half_s_per_km": h1, "ngp_second_half_s_per_km": h2,
         "fade_start_hour": 5},
        user_id,
    )
    acts = [a for a in get_activities_for_user(user_id)
            if a["start_time"][:10] == start.isoformat()]
    return acts[0]["id"], start


def test_dashboard_shows_race_prep_card(client):
    user = _register(client)
    set_race_date(user["id"], (date.today() + timedelta(days=42)).isoformat())
    run_id, start = _seed_long_run_db(client, user["id"])
    for h in (1, 2, 3, 4, 5, 6):
        upsert_fuel_log(run_id, h, 75, 450, 650, "")
    upsert_sleep(user["id"], [
        {"date": (date.today() - timedelta(days=i)).isoformat(),
         "total_minutes": 450, "score": 80} for i in (2, 1, 0)])
    r = client.get("/race-plan")
    assert r.status_code == 200
    assert "Race preparation" in r.text
    assert "42 days to race day" in r.text
    assert "fade 16.7%" in r.text
    assert "Needs attention" in r.text  # durability flagged; fueling is fine
    assert "Durability" in r.text
    assert "Fueling" in r.text
    assert "Elevation" in r.text
    assert "Aerobic" in r.text
    assert "Priority" in r.text


def test_dashboard_race_prep_empty_state(client):
    _register(client)
    r = client.get("/race-plan")
    assert r.status_code == 200
    assert "Race preparation" in r.text
    assert "Set your race date below." in r.text
    assert "days to race day" not in r.text


def test_dashboard_race_prep_all_clear(client):
    user = _register(client)
    set_race_date(user["id"], (date.today() + timedelta(days=42)).isoformat())
    r = client.get("/race-plan")
    assert r.status_code == 200
    assert "On track: no weak pillars right now." in r.text
    assert "Needs attention" not in r.text