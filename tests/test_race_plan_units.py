"""Tests for the race-plan units fix: the plan renders in the user's
display units. A km user sees exactly what they saw before; a miles
user sees miles and /mi in the header, total, goal-average pace,
threshold pace, flat-equivalent pace, every segment distance and pace,
and the non-looped segment labels. Vert stays in metres and fuel in
g/mg/ml in both units - only distance and pace convert."""

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.auth import (
    get_user_by_email,
    set_race_date,
    set_threshold_pace,
    set_units,
)
from app.db import save_race_plan
from app.main import app
from app.metrics import DEFAULT_FUEL_TARGETS, race_plan_context

GNOME = {"race_name": "Frozen Gnome 50K", "distance_km": 50.0,
         "vert_m": 1250.0, "loops": 5, "goal_s": 19800}  # 5:30:00
THRESHOLD = 282  # 4:42 /km


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _register(client):
    client.post("/register", data={"email": "alan@test.com", "password": "password123"})
    return get_user_by_email("alan@test.com")


def _save_gnome(client):
    user = _register(client)
    set_race_date(user["id"], "2027-01-09")
    set_threshold_pace(user["id"], "4:42")
    client.post("/race-plan", data={
        "race_name": "Frozen Gnome 50K", "distance_km": "50",
        "vert_m": "1250", "loops": "5", "goal_time": "5:30:00"})
    return user


# --- Context: km is the default, unchanged ---

def test_km_default_is_exactly_as_before():
    ctx = race_plan_context(GNOME, THRESHOLD, [], DEFAULT_FUEL_TARGETS)
    assert ctx["distance_km"] == 50.0
    assert ctx["distance"] == 50.0
    assert ctx["unit_label"] == "km"
    assert ctx["pace_label"] == "/km"
    assert ctx["goal_avg_pace_display"] == "6:36"
    assert ctx["threshold_pace_display"] == "4:42"
    assert ctx["flat_equiv_pace_display"] == "6:24"
    assert ctx["segments"][0]["km"] == 10.0
    assert ctx["segments"][0]["distance"] == 10.0
    assert ctx["segments"][0]["pace_display"] == "6:36"
    assert ctx["segments"][0]["label"] == "Loop 1"


def test_km_non_looped_labels_unchanged():
    plan = {"distance_km": 42.195, "vert_m": 0, "loops": None,
            "goal_s": 13215}
    ctx = race_plan_context(plan, THRESHOLD, [], DEFAULT_FUEL_TARGETS)
    assert [s["label"] for s in ctx["segments"]] == [
        "Km 0-10", "Km 10-20", "Km 20-30", "Km 30-40", "Km 40-42.195"]


# --- Context: miles ---

def test_miles_gnome_converts_distance_and_paces():
    ctx = race_plan_context(GNOME, THRESHOLD, [], DEFAULT_FUEL_TARGETS,
                            units="mi")
    # Stored km values never change; only the display values convert.
    assert ctx["distance_km"] == 50.0
    assert ctx["segments"][0]["km"] == 10.0
    assert ctx["distance"] == 31.1
    assert ctx["unit_label"] == "mi"
    assert ctx["pace_label"] == "/mi"
    # 6:36/km -> 10:37/mi; 4:42/km -> 7:34/mi; 6:24/km -> 10:18/mi.
    assert ctx["goal_avg_pace_display"] == "10:37"
    assert ctx["threshold_pace_display"] == "7:34"
    assert ctx["flat_equiv_pace_display"] == "10:18"
    assert ctx["segments"][0]["distance"] == 6.2
    assert ctx["segments"][0]["pace_display"] == "10:37"
    assert ctx["segments"][0]["flat_equiv_display"] == "10:18"
    assert ctx["segments"][0]["label"] == "Loop 1"
    # Fuel is per-hour, so it does not change with the display units.
    loop = ctx["segments"][0]
    assert loop["carbs_g"] == 82
    assert loop["sodium_mg"] == 495
    assert loop["fluid_ml"] == 715
    assert ctx["total_carbs_g"] == 410


def test_miles_non_looped_labels_use_miles():
    plan = {"distance_km": 42.195, "vert_m": 0, "loops": None,
            "goal_s": 13215}
    ctx = race_plan_context(plan, THRESHOLD, [], DEFAULT_FUEL_TARGETS,
                            units="mi")
    assert [s["label"] for s in ctx["segments"]] == [
        "Mi 0-6.2", "Mi 6.2-12.4", "Mi 12.4-18.6", "Mi 18.6-24.9",
        "Mi 24.9-26.2"]
    assert ctx["segments"][-1]["distance"] == 1.4


# --- The page ---

def test_race_plan_page_km_user(client):
    _save_gnome(client)
    r = client.get("/race-plan")
    assert r.status_code == 200
    assert "50.0 km" in r.text
    assert "6:36 /km" in r.text
    assert "Threshold 4:42 /km" in r.text
    assert "Flat-equivalent pace 6:24 /km" in r.text
    assert "10.0 km" in r.text


def test_race_plan_page_miles_user(client):
    user = _save_gnome(client)
    set_units(user["id"], "mi")
    r = client.get("/race-plan")
    assert r.status_code == 200
    assert "31.1 mi" in r.text
    assert "10:37 /mi" in r.text
    assert "Threshold 7:34 /mi" in r.text
    assert "Flat-equivalent pace 10:18 /mi" in r.text
    assert "6.2 mi" in r.text
    # No plan number is left in km.
    assert "10.0 km" not in r.text
    assert "6:36 /km" not in r.text
    assert "50.0 km" not in r.text
    # The entry form still takes the race's official distance in km.
    assert "Distance (km)" in r.text


def test_race_plan_page_miles_user_non_looped_labels(client):
    user = _register(client)
    set_race_date(user["id"], "2027-01-09")
    set_threshold_pace(user["id"], "4:42")
    set_units(user["id"], "mi")
    client.post("/race-plan", data={
        "race_name": "Marathon", "distance_km": "42.195",
        "vert_m": "0", "loops": "", "goal_time": "3:40:15"})
    r = client.get("/race-plan")
    assert r.status_code == 200
    assert "Mi 0-6.2" in r.text
    assert "Mi 24.9-26.2" in r.text
    assert "Km 0-10" not in r.text


# --- The dashboard race card ---

def test_dashboard_race_card_miles_user(client):
    user = _save_gnome(client)
    set_units(user["id"], "mi")
    r = client.get("/")
    assert r.status_code == 200
    assert "31.1 mi" in r.text
    assert "50.0 km" not in r.text


def test_dashboard_race_card_km_user(client):
    _save_gnome(client)
    r = client.get("/")
    assert r.status_code == 200
    assert "50.0 km" in r.text
