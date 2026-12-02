"""Tests for threshold pace setting (TrainingPeaks slice 8)."""

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.auth import get_user_by_email, parse_threshold_pace, set_threshold_pace
from app.main import app


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _register(client):
    client.post("/register", data={"email": "alan@test.com", "password": "password123"})


def test_parse_threshold_pace():
    assert parse_threshold_pace("4:30") == 270.0
    assert parse_threshold_pace("270") == 270.0
    assert parse_threshold_pace("4:30/km") == 270.0
    assert parse_threshold_pace(" 5:00 ") == 300.0
    assert parse_threshold_pace("") is None
    assert parse_threshold_pace(None) is None


def test_parse_threshold_pace_rejects_bad_input():
    for bad in ["abc", "4:60", "4:30:00", "1:00", "20:00", "0", "-4:30"]:
        with pytest.raises(ValueError):
            parse_threshold_pace(bad)


def test_set_threshold_pace_saves_and_clears(client):
    _register(client)
    user = get_user_by_email("alan@test.com")
    updated = set_threshold_pace(user["id"], "4:30")
    assert updated["threshold_pace_s_per_km"] == 270.0
    cleared = set_threshold_pace(user["id"], "")
    assert cleared["threshold_pace_s_per_km"] is None


def test_dashboard_shows_threshold_prompt_when_unset(client):
    _register(client)
    r = client.get("/settings")
    assert r.status_code == 200
    assert "Threshold pace" in r.text
    assert "10K race pace" in r.text


def test_save_threshold_pace_shows_on_dashboard(client):
    _register(client)
    r = client.post("/threshold-pace", data={"threshold_pace": "4:30"}, follow_redirects=False)
    assert r.status_code == 303
    r = client.get("/settings")
    assert "4:30 /km" in r.text
    user = get_user_by_email("alan@test.com")
    assert user["threshold_pace_s_per_km"] == 270.0


def test_bad_threshold_pace_leaves_saved_value_unchanged(client):
    _register(client)
    client.post("/threshold-pace", data={"threshold_pace": "4:30"})
    r = client.post("/threshold-pace", data={"threshold_pace": "not a pace"}, follow_redirects=False)
    assert r.status_code == 303
    user = get_user_by_email("alan@test.com")
    assert user["threshold_pace_s_per_km"] == 270.0


def test_clear_threshold_pace_from_dashboard(client):
    _register(client)
    client.post("/threshold-pace", data={"threshold_pace": "4:30"})
    client.post("/threshold-pace", data={"threshold_pace": ""})
    r = client.get("/settings")
    assert "4:30 /km" not in r.text
    assert "10K race pace" in r.text


def test_save_threshold_pace_requires_login(client):
    r = client.post("/threshold-pace", data={"threshold_pace": "4:30"}, follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/login"