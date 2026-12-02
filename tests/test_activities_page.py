"""Tests for the /activities page (slice 3 of the polish pass): a real
HTML table of every run, newest first, with pace — not raw JSON."""

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.main import app


def _gpx(day):
    return f"""<?xml version="1.0"?>
<gpx version="1.1">
  <trk><trkseg>
    <trkpt lat="41.7" lon="-88.3"><ele>200</ele><time>{day}T10:00:00Z</time></trkpt>
    <trkpt lat="41.8" lon="-88.3"><ele>210</ele><time>{day}T11:00:00Z</time></trkpt>
  </trkseg></trk>
</gpx>""".encode()


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _register(client):
    client.post("/register", data={"email": "alan@test.com", "password": "password123"})


def test_activities_page_lists_all_runs_newest_first(client):
    _register(client)
    client.post("/upload", files={"file": ("old.gpx", _gpx("2026-11-01"), "application/gpx+xml")})
    client.post("/upload", files={"file": ("new.gpx", _gpx("2026-11-05"), "application/gpx+xml")})
    r = client.get("/activities")
    assert r.status_code == 200
    assert "All activities" in r.text
    assert "2026-11-01" in r.text
    assert "2026-11-05" in r.text
    # Newest first: the Nov 5 run appears before the Nov 1 run.
    assert r.text.index("2026-11-05") < r.text.index("2026-11-01")
    # Pace column is present (1 hour for ~11.1 km -> about 5:24 /km).
    assert "/km" in r.text
    # The sidebar carries the Dashboard link now, not a back link.
    assert ">Dashboard</a>" in r.text


def test_activities_page_empty_state(client):
    _register(client)
    r = client.get("/activities")
    assert r.status_code == 200
    assert "No runs uploaded yet." in r.text


def test_activities_page_requires_login(client):
    r = client.get("/activities", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/login"


def test_dashboard_links_to_activities_page(client):
    _register(client)
    r = client.get("/")
    assert r.status_code == 200
    assert 'href="/activities"' in r.text
