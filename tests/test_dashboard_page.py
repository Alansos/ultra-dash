"""Tests for the redesigned dashboard (slice 4 of the polish pass):
stat cards, ACWR workload gauge, taper countdown."""

from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.db import insert_activity
from app.auth import get_user_by_email
from app.main import app


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _register(client):
    client.post("/register", data={"email": "alan@test.com", "password": "password123"})
    return get_user_by_email("alan@test.com")


def _seed_steady_weeks(user_id):
    """20 km in each of the last 4 weeks -> ACWR 1.0, the sweet spot."""
    for weeks_ago in (3, 2, 1, 0):
        day = date.today() - timedelta(weeks=weeks_ago)
        insert_activity(
            f"run-{weeks_ago}.gpx",
            {"start_time": f"{day}T08:00:00", "distance_km": 20.0,
             "duration_s": 7200.0, "elev_gain_m": 100.0},
            user_id,
        )


def test_dashboard_shows_stat_cards_and_gauge(client):
    user = _register(client)
    _seed_steady_weeks(user["id"])
    r = client.get("/activities")
    assert r.status_code == 200
    assert "This week" in r.text
    assert "Last week" in r.text
    assert "Longest run" in r.text
    assert "All time" in r.text
    assert "80.0 km" in r.text  # all-time total
    r = client.get("/")
    assert r.status_code == 200
    assert "Sweet spot" in r.text
    assert "gauge-marker" in r.text


def test_dashboard_empty_state(client):
    _register(client)
    r = client.get("/")
    assert r.status_code == 200
    assert "Not enough training logged yet" in r.text
    assert "No runs logged yet" in r.text
    r = client.get("/activities")
    assert r.status_code == 200
    assert "Longest run" in r.text
    assert "No runs logged yet" in r.text


def test_dashboard_shows_heatmap_and_clickable_chart(client):
    user = _register(client)
    _seed_steady_weeks(user["id"])
    r = client.get("/activities")
    assert r.status_code == 200
    assert "Training heatmap" in r.text
    assert "heat-4" in r.text  # every seeded day is the max day
    assert "Click a bar to see that week" in r.text
    assert 'id="weekDetail"' in r.text
    assert "weeklyDetail" in r.text or "weekDetail" in r.text


def test_dashboard_shows_taper_countdown(client):
    _register(client)
    race_day = (date.today() + timedelta(days=10)).isoformat()
    client.post("/race-date", data={"race_date": race_day}, follow_redirects=False)
    r = client.get("/race-plan")
    assert r.status_code == 200
    assert "10 days to race day" in r.text
    assert "Taper progress" in r.text
