"""Tests for the Activities page cap: the All activities table shows
the 10 most recent runs with a "See all" link at the bottom. ?all=1
shows the full list with no link, and 10 or fewer runs show no link
either. Weekly stats, heatmap, and charts still use every run - only
the table is capped."""

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.auth import get_user_by_email
from app.db import insert_activity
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


def _run(day, distance_km=10.0):
    return {"start_time": f"2026-11-{day:02d}T10:00:00",
            "distance_km": distance_km, "duration_s": 3600.0,
            "elev_gain_m": 100.0}


def _add_runs(client, user_id, count):
    for i in range(1, count + 1):
        insert_activity(f"run{i}.gpx", _run(i), user_id)


def _table_rows(html):
    """One row per activity: each starts with a link to its detail page."""
    return html.count('<tr><td><a href="/activities/')


def test_default_shows_ten_newest_plus_see_all(client):
    user = _register(client)
    _add_runs(client, user["id"], 12)
    r = client.get("/activities")
    assert r.status_code == 200
    assert _table_rows(r.text) == 10
    assert "See all" in r.text
    assert 'href="/activities?all=1"' in r.text
    # The 10 most recent are Nov 3-12; the two oldest are hidden.
    # (Check the table's date cells, not the raw page: the charts'
    # embedded JSON still carries every run's date.)
    assert '<span class="date-full">2026-11-03</span>' in r.text
    assert '<span class="date-full">2026-11-12</span>' in r.text
    assert '<span class="date-full">2026-11-01</span>' not in r.text
    assert '<span class="date-full">2026-11-02</span>' not in r.text
    # Stats still count every run.
    assert "12 runs" in r.text


def test_see_all_shows_every_row_and_no_link(client):
    user = _register(client)
    _add_runs(client, user["id"], 12)
    r = client.get("/activities?all=1")
    assert r.status_code == 200
    assert _table_rows(r.text) == 12
    assert "See all" not in r.text
    assert 'href="/activities?all=1"' not in r.text
    assert "2026-11-01" in r.text
    assert "2026-11-12" in r.text


def test_ten_or_fewer_shows_no_see_all(client):
    user = _register(client)
    _add_runs(client, user["id"], 3)
    r = client.get("/activities")
    assert r.status_code == 200
    assert _table_rows(r.text) == 3
    assert "See all" not in r.text
    assert 'href="/activities?all=1"' not in r.text


def test_exactly_ten_shows_no_see_all(client):
    user = _register(client)
    _add_runs(client, user["id"], 10)
    r = client.get("/activities")
    assert r.status_code == 200
    assert _table_rows(r.text) == 10
    assert "See all" not in r.text
