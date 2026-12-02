"""Tests for slice 17: clicking a heatmap square shows that day's runs."""

from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.db import get_activities_for_user, insert_activity
from app.auth import get_user_by_email
from app.main import app
from app.metrics import weekly_heatmap


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _register(client):
    client.post("/register", data={"email": "alan@test.com", "password": "password123"})
    return get_user_by_email("alan@test.com")


def _seed(user_id, runs):
    """runs: list of (date, km, hours). Inserts one activity per entry."""
    for i, (day, km, hours) in enumerate(runs):
        insert_activity(
            f"run-{i}.gpx",
            {"start_time": f"{day}T08:00:00", "distance_km": km,
             "duration_s": hours * 3600, "elev_gain_m": 100.0},
            user_id,
        )


def _find_day(heat, day_str):
    for week in heat["weeks"]:
        for d in week:
            if d["date"] == day_str:
                return d
    raise AssertionError(f"day {day_str} not in heatmap")


# --- metrics: runs per day ---

def test_heatmap_day_includes_runs():
    acts = [
        {"start_time": "2026-08-03T08:00:00", "distance_km": 40.0, "duration_s": 14400, "elev_gain_m": 500.0},
        {"start_time": "2026-08-03T18:00:00", "distance_km": 10.0, "duration_s": 3600, "elev_gain_m": 50.0},
        {"start_time": "2026-08-04T08:00:00", "distance_km": 20.0, "duration_s": 7200, "elev_gain_m": 100.0},
    ]
    heat = weekly_heatmap(acts, today=date(2026, 11, 20))
    day = _find_day(heat, "2026-08-03")
    assert day["km"] == 50.0
    assert [r["km"] for r in day["runs"]] == [40.0, 10.0]
    assert [r["hours"] for r in day["runs"]] == [4.0, 1.0]
    assert [r["elev_m"] for r in day["runs"]] == [500.0, 50.0]
    other = _find_day(heat, "2026-08-04")
    assert len(other["runs"]) == 1
    assert other["runs"][0]["km"] == 20.0


def test_heatmap_day_runs_sorted_by_start_time():
    acts = [
        {"start_time": "2026-08-03T18:00:00", "distance_km": 10.0, "duration_s": 3600, "elev_gain_m": 0},
        {"start_time": "2026-08-03T08:00:00", "distance_km": 40.0, "duration_s": 14400, "elev_gain_m": 0},
    ]
    heat = weekly_heatmap(acts, today=date(2026, 11, 20))
    day = _find_day(heat, "2026-08-03")
    assert [r["km"] for r in day["runs"]] == [40.0, 10.0]


def test_heatmap_rest_day_has_empty_runs():
    acts = [
        {"start_time": "2026-08-03T08:00:00", "distance_km": 40.0, "duration_s": 14400, "elev_gain_m": 0},
    ]
    heat = weekly_heatmap(acts, today=date(2026, 11, 20))
    assert _find_day(heat, "2026-08-03")["runs"]
    assert _find_day(heat, "2026-08-04")["runs"] == []


def test_heatmap_empty_runs_everywhere():
    heat = weekly_heatmap([], today=date(2026, 11, 20))
    assert all(d["runs"] == [] for w in heat["weeks"] for d in w)


# --- dashboard page ---

def test_dashboard_heatmap_squares_are_clickable(client):
    user = _register(client)
    _seed(user["id"], [(date.today(), 20.0, 2.0)])
    r = client.get("/activities")
    assert r.status_code == 200
    assert 'id="dayDetail"' in r.text
    assert "showDay(" in r.text
    assert 'data-date="' in r.text
    assert 'onclick="showDay(' in r.text
    assert "Click a square to see that day's runs." in r.text


def test_dashboard_heatmap_day_data_includes_run(client):
    user = _register(client)
    today = date.today()
    _seed(user["id"], [(today, 20.0, 2.0)])
    run_id = get_activities_for_user(user["id"])[0]["id"]
    r = client.get("/activities")
    assert r.status_code == 200
    # The heatmap JSON embedded in the page carries the run, so the
    # click handler can link to the activity page.
    assert f'"id": {run_id}' in r.text
    assert "/activities/" in r.text
    assert str(today) in r.text


def test_dashboard_heatmap_empty_state_has_no_day_detail(client):
    _register(client)
    r = client.get("/activities")
    assert r.status_code == 200
    assert 'id="dayDetail"' not in r.text
    assert "No runs logged yet" in r.text


def test_showday_rest_day_message_in_script(client):
    user = _register(client)
    _seed(user["id"], [(date.today(), 20.0, 2.0)])
    r = client.get("/activities")
    assert "Rest day" in r.text