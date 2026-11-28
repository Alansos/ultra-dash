"""Tests for slice 18: "how did it feel?" + comments on a run.

Notes only: feel + comments are stored on the activity and shown on
its page, and never feed load, fitness, or fatigue math."""

from datetime import date

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.db import (
    FEEL_CHOICES,
    get_activities_for_user,
    get_activity_by_id,
    insert_activity,
    set_activity_notes,
)
from app.auth import get_user_by_email
from app.main import app


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _register(client, email="alan@test.com"):
    client.post("/register", data={"email": email, "password": "password123"})
    return get_user_by_email(email)


def _seed_run(user_id, day=None):
    day = day or date.today()
    insert_activity(
        "run-1.gpx",
        {"start_time": f"{day}T08:00:00", "distance_km": 20.0,
         "duration_s": 7200.0, "elev_gain_m": 100.0},
        user_id,
    )
    return get_activities_for_user(user_id)[0]["id"]


# --- migration + setter ---

def test_migration_adds_feel_and_notes_columns(tmp_path):
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    conn = db.get_connection()
    cols = [r[1] for r in conn.execute("PRAGMA table_info(activities)").fetchall()]
    conn.close()
    assert "feel" in cols
    assert "notes" in cols


def test_set_activity_notes_saves_and_strips(client):
    user = _register(client)
    run_id = _seed_run(user["id"])
    updated = set_activity_notes(run_id, "  Hard  ", "  Ate too much before it.  ")
    assert updated["feel"] == "Hard"
    assert updated["notes"] == "Ate too much before it."
    assert get_activity_by_id(run_id)["feel"] == "Hard"


def test_set_activity_notes_empty_clears(client):
    user = _register(client)
    run_id = _seed_run(user["id"])
    set_activity_notes(run_id, "Hard", "Felt rough.")
    updated = set_activity_notes(run_id, "", "   ")
    assert updated["feel"] is None
    assert updated["notes"] is None


def test_set_activity_notes_invalid_feel_rejected(client):
    user = _register(client)
    run_id = _seed_run(user["id"])
    set_activity_notes(run_id, "Easy", "Good day.")
    with pytest.raises(ValueError):
        set_activity_notes(run_id, "Brutal", "Too much.")
    stored = get_activity_by_id(run_id)
    assert stored["feel"] == "Easy"
    assert stored["notes"] == "Good day."


def test_feel_choices_are_the_five_labels():
    assert FEEL_CHOICES == ("Very easy", "Easy", "Moderate", "Hard", "Very hard")


# --- notes route + page ---

def test_notes_route_requires_login(client):
    user = _register(client)
    run_id = _seed_run(user["id"])
    client.get("/logout")
    r = client.post(f"/activities/{run_id}/notes",
                    data={"feel": "Hard", "notes": "x"}, follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/login"


def test_notes_route_404_for_other_users_activity(client):
    user = _register(client)
    run_id = _seed_run(user["id"])
    client.get("/logout")
    _register(client, email="bob@test.com")
    r = client.post(f"/activities/{run_id}/notes",
                    data={"feel": "Hard", "notes": "x"}, follow_redirects=False)
    assert r.status_code == 404


def test_post_notes_shows_on_activity_page(client):
    user = _register(client)
    run_id = _seed_run(user["id"])
    r = client.post(f"/activities/{run_id}/notes",
                    data={"feel": "Hard", "notes": "Ate too much before it."},
                    follow_redirects=False)
    assert r.status_code == 303
    r = client.get(f"/activities/{run_id}")
    assert r.status_code == 200
    assert "Notes saved." in r.text
    assert 'value="Hard" selected' in r.text
    assert "Ate too much before it." in r.text
    assert "How did it feel?" in r.text
    assert "never changes your load" in r.text


def test_post_notes_empty_clears(client):
    user = _register(client)
    run_id = _seed_run(user["id"])
    client.post(f"/activities/{run_id}/notes",
                data={"feel": "Hard", "notes": "Felt rough."})
    client.post(f"/activities/{run_id}/notes",
                data={"feel": "", "notes": ""}, follow_redirects=False)
    r = client.get(f"/activities/{run_id}")
    assert 'value="Hard" selected' not in r.text
    assert "Felt rough." not in r.text


def test_post_notes_invalid_feel_leaves_unchanged(client):
    user = _register(client)
    run_id = _seed_run(user["id"])
    client.post(f"/activities/{run_id}/notes",
                data={"feel": "Easy", "notes": "Good day."})
    client.post(f"/activities/{run_id}/notes",
                data={"feel": "Brutal", "notes": "Too much."},
                follow_redirects=False)
    r = client.get(f"/activities/{run_id}")
    assert "feel must be one of" in r.text
    assert 'value="Easy" selected' in r.text
    assert "Good day." in r.text


def test_notes_html_escaped(client):
    user = _register(client)
    run_id = _seed_run(user["id"])
    client.post(f"/activities/{run_id}/notes",
                data={"feel": "Moderate", "notes": "<script>alert(1)</script>"})
    r = client.get(f"/activities/{run_id}")
    assert "&lt;script&gt;" in r.text
    assert "<script>alert(1)</script>" not in r.text


def test_notes_do_not_change_dashboard_numbers(client):
    user = _register(client)
    run_id = _seed_run(user["id"])
    before = client.get("/").text
    assert "20.0 km" in before  # all-time total
    set_activity_notes(run_id, "Very hard", "Worst run ever.")
    after = client.get("/").text
    assert "20.0 km" in after