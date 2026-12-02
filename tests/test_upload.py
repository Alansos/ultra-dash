"""Tests for GPX upload: valid file saves a run, bad file shows a
friendly error instead of crashing (slice 1 of the polish pass)."""

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.main import app

VALID_GPX = b"""<?xml version="1.0"?>
<gpx version="1.1">
  <trk><trkseg>
    <trkpt lat="41.7" lon="-88.3"><ele>200</ele><time>2026-11-01T10:00:00Z</time></trkpt>
    <trkpt lat="41.8" lon="-88.3"><ele>210</ele><time>2026-11-01T11:00:00Z</time></trkpt>
  </trkseg></trk>
</gpx>"""

EMPTY_GPX = b"""<?xml version="1.0"?>
<gpx version="1.1"><trk><trkseg></trkseg></trk></gpx>"""


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _register(client):
    client.post("/register", data={"email": "alan@test.com", "password": "password123"})


def test_valid_gpx_upload_saves_activity(client):
    _register(client)
    r = client.post(
        "/upload",
        files={"file": ("morning-run.gpx", VALID_GPX, "application/gpx+xml")},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert r.headers["location"] == "/"
    acts = db.get_all_activities()
    assert len(acts) == 1
    assert acts[0]["filename"] == "morning-run.gpx"
    assert acts[0]["distance_km"] > 0


def test_garbage_file_shows_error_not_crash(client):
    _register(client)
    r = client.post(
        "/upload",
        files={"file": ("not-a-run.gpx", b"this is not a gpx file", "text/plain")},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert r.headers["location"] == "/settings"
    assert db.get_all_activities() == []
    r = client.get("/settings")
    assert r.status_code == 200
    # (Jinja escapes the apostrophe in "couldn't", so match the plain part.)
    assert "read as a run" in r.text


def test_gpx_with_no_track_points_rejected(client):
    _register(client)
    r = client.post(
        "/upload",
        files={"file": ("empty.gpx", EMPTY_GPX, "application/gpx+xml")},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert db.get_all_activities() == []
    r = client.get("/settings")
    assert "read as a run" in r.text


def test_upload_requires_login(client):
    r = client.post(
        "/upload",
        files={"file": ("morning-run.gpx", VALID_GPX, "application/gpx+xml")},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert r.headers["location"] == "/login"
    assert db.get_all_activities() == []
