"""Tests for deleting an activity: the run, its fuel logs, and its
uploaded file go together; only the owner can do it, and only after
a confirmation step."""

import pytest
from fastapi.testclient import TestClient

import app.db as db
import app.main as main
from app.auth import get_user_by_email
from app.db import (
    delete_activity,
    get_activity_by_id,
    get_fuel_logs,
    insert_activity,
    upsert_fuel_log,
)
from app.main import app


@pytest.fixture
def client(tmp_path, monkeypatch):
    """Point the app at a throwaway SQLite file and uploads dir."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    monkeypatch.setattr(main, "UPLOAD_DIR", uploads)
    return TestClient(app)


def _register(client, email):
    client.post("/register",
                data={"email": email, "password": "password123"})
    return get_user_by_email(email)


def _seed_run(user_id, filename="race.gpx"):
    insert_activity(
        filename,
        {"start_time": "2026-09-27T06:00:00", "distance_km": 100.0,
         "duration_s": 36000.0, "elev_gain_m": 3000.0},
        user_id,
    )
    return db.get_all_activities()[0]["id"]


def _seed_run_with_file(client, user_id, filename="race.gpx"):
    """A run with a stored upload file and two fuel log hours."""
    activity_id = _seed_run(user_id, filename)
    stored = db.upload_path(main.UPLOAD_DIR, user_id, filename)
    stored.parent.mkdir(parents=True, exist_ok=True)
    stored.write_bytes(b"fake gpx")
    upsert_fuel_log(activity_id, 1, 75, 450, 650, "")
    upsert_fuel_log(activity_id, 2, 75, 450, 650, "")
    return activity_id


# --- (a) delete removes the activity, its fuel logs, and the file ---

def test_delete_removes_activity_fuel_logs_and_file(client):
    user = _register(client, "alan@test.com")
    activity_id = _seed_run_with_file(client, user["id"])
    resp = client.post(f"/activities/{activity_id}/delete",
                       follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/activities"
    assert get_activity_by_id(activity_id) is None
    assert get_fuel_logs(activity_id) == []
    assert not db.upload_path(main.UPLOAD_DIR, user["id"], "race.gpx").exists()


def test_delete_db_function_returns_filename_and_is_owner_scoped(client):
    user = _register(client, "alan@test.com")
    activity_id = _seed_run(user["id"])
    assert delete_activity(user["id"] + 999, activity_id) is None
    assert get_activity_by_id(activity_id) is not None
    assert delete_activity(user["id"], activity_id) == "race.gpx"
    assert get_activity_by_id(activity_id) is None


# --- (b) non-owner cannot delete ---

def test_non_owner_cannot_delete(client):
    owner = _register(client, "alan@test.com")
    activity_id = _seed_run_with_file(client, owner["id"])
    other = TestClient(app)
    other.post("/register",
               data={"email": "other@test.com", "password": "password123"})
    resp = other.post(f"/activities/{activity_id}/delete",
                      follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/activities"
    assert get_activity_by_id(activity_id) is not None
    assert get_fuel_logs(activity_id) != []
    assert db.upload_path(main.UPLOAD_DIR, owner["id"], "race.gpx").exists()


# --- (c) login required ---

def test_delete_requires_login(client):
    user = _register(client, "alan@test.com")
    activity_id = _seed_run(user["id"])
    anon = TestClient(app)
    resp = anon.post(f"/activities/{activity_id}/delete",
                     follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/login"
    assert get_activity_by_id(activity_id) is not None


# --- (d) the confirmation is present in the UI ---

def test_activity_page_has_two_step_delete_confirmation(client):
    user = _register(client, "alan@test.com")
    activity_id = _seed_run(user["id"])
    resp = client.get(f"/activities/{activity_id}")
    assert resp.status_code == 200
    assert "Delete this run" in resp.text
    assert "Are you sure?" in resp.text
    assert f"/activities/{activity_id}/delete" in resp.text
    assert "Yes, delete this run permanently" in resp.text
    assert "Cancel" in resp.text
    # The run is still there after only viewing the page.
    assert get_activity_by_id(activity_id) is not None


# --- (e) deleting a nonexistent activity is handled gracefully ---

def test_delete_nonexistent_activity_redirects_and_deletes_nothing(client):
    user = _register(client, "alan@test.com")
    kept_id = _seed_run_with_file(client, user["id"])
    resp = client.post("/activities/999999/delete",
                       follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/activities"
    assert get_activity_by_id(kept_id) is not None
    assert get_fuel_logs(kept_id) != []
    assert db.upload_path(main.UPLOAD_DIR, user["id"], "race.gpx").exists()
