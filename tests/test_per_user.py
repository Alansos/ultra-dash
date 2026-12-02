"""Tests for per-user activities: login required, users only see their own runs."""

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


def _activity(km=10.0):
    return {"start_time": "2026-11-05T10:00:00", "distance_km": km,
            "duration_s": 3600.0, "elev_gain_m": 100.0}


def test_dashboard_requires_login(client):
    """Logged-out visitors get the public landing page, not the
    dashboard and not a redirect: the dashboard itself stays
    behind login."""
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 200
    assert "Know what the night does to you." in r.text
    assert "Performance management" not in r.text


def test_users_only_see_their_own_activities(client):
    client.post("/register", data={"email": "a@test.com", "password": "password123"})
    user_a = get_user_by_email("a@test.com")
    client.post("/register", data={"email": "b@test.com", "password": "password123"})
    user_b = get_user_by_email("b@test.com")
    insert_activity("a-run.gpx", _activity(km=10.0), user_a["id"])
    insert_activity("b-run.gpx", _activity(km=25.0), user_b["id"])
    # Client is logged in as b (the last register); switch to a.
    client.get("/logout")
    client.post("/login", data={"email": "a@test.com", "password": "password123"})
    r = client.get("/activities")
    assert r.status_code == 200
    assert "10.0 km" in r.text
    assert "25.0 km" not in r.text
