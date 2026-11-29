"""Tests for slice 30: a public landing page for logged-out visitors
and a first-run onboarding checklist on the dashboard."""

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.auth import get_user_by_email
from app.db import insert_activity
from app.main import app
from test_coros_sync import _save_connection


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _register(client, email="alan@test.com", password="password123"):
    client.post("/register", data={"email": email, "password": password})
    return get_user_by_email(email)


def test_logged_out_root_renders_landing_page(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "ULTRA DASH" in r.text
    assert "fade-mark" in r.text
    assert 'href="/register"' in r.text
    assert 'href="/login"' in r.text
    # The landing page sells the product; it is not the dashboard.
    assert "Training for ultrarunners" in r.text
    assert "Night fade" in r.text
    assert "Fuel log" in r.text
    assert "Descent load" in r.text
    assert "Flat 50K predictor" in r.text
    assert "Race execution plans" in r.text
    assert "Fitness, fatigue, form" in r.text
    assert "Syncs with COROS" in r.text
    assert "Performance management" not in r.text
    assert "Get started" not in r.text


def test_logged_in_root_still_renders_dashboard(client):
    _register(client)
    r = client.get("/")
    assert r.status_code == 200
    assert "Performance management" in r.text
    assert "Training for ultrarunners" not in r.text


def test_onboarding_card_shows_for_fresh_user(client):
    _register(client)
    r = client.get("/")
    assert r.status_code == 200
    assert "Get started" in r.text
    for step in ("Connect COROS", "Sync your runs",
                 "Set your threshold pace", "Set a race date"):
        assert step in r.text
    assert 'action="/onboarding/dismiss"' in r.text
    # No step is done yet (the dashboard has no other "Done" text).
    assert "Done" not in r.text


def test_onboarding_steps_mark_done_when_complete(client):
    user = _register(client)
    _save_connection(user["id"])
    db.set_coros_last_synced(user["id"], "2026-11-29T03:29:05+00:00")
    client.post("/threshold-pace", data={"threshold_pace": "4:30"},
                follow_redirects=False)
    client.post("/race-date", data={"race_date": "2027-01-09"},
                follow_redirects=False)
    r = client.get("/")
    assert r.status_code == 200
    assert "Get started" in r.text
    assert r.text.count('<span class="good">Done</span>') == 4


def test_onboarding_card_hides_after_first_activity(client):
    user = _register(client)
    insert_activity(
        "run-1.gpx",
        {"start_time": "2026-11-28T08:00:00", "distance_km": 10.0,
         "duration_s": 3600.0, "elev_gain_m": 50.0},
        user["id"],
    )
    r = client.get("/")
    assert r.status_code == 200
    assert "Get started" not in r.text
    assert "Performance management" in r.text


def test_dismiss_hides_onboarding_for_good(client):
    _register(client)
    r = client.post("/onboarding/dismiss", follow_redirects=False)
    assert r.status_code == 303
    r = client.get("/")
    assert r.status_code == 200
    assert "Get started" not in r.text
    # Still hidden on the next load: the dismissal is stored.
    r = client.get("/")
    assert "Get started" not in r.text


def test_dismiss_requires_login(client):
    r = client.post("/onboarding/dismiss", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/login"