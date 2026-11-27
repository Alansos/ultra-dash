"""Tests for the upload crash fix: GPX files with no timestamps must not
take the dashboard down with a NULL start_time."""

from datetime import datetime

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.gpx_parser import parse_gpx
from app.main import app
from app.metrics import dashboard_stats, weekly_load

NO_TIME_GPX = b"""<?xml version="1.0"?>
<gpx version="1.1">
  <trk><trkseg>
    <trkpt lat="41.7" lon="-88.3"><ele>200</ele></trkpt>
    <trkpt lat="41.8" lon="-88.3"><ele>210</ele></trkpt>
  </trkseg></trk>
</gpx>"""


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _register(client):
    client.post("/register", data={"email": "alan@test.com", "password": "password123"})


def test_parse_gpx_without_timestamps_falls_back_to_file_date(tmp_path):
    path = tmp_path / "notime.gpx"
    path.write_bytes(NO_TIME_GPX)
    parsed = parse_gpx(str(path))
    assert isinstance(parsed["start_time"], str)
    datetime.fromisoformat(parsed["start_time"])  # parses as a real date
    assert parsed["duration_s"] == 0
    assert parsed["distance_km"] > 0


def test_weekly_load_skips_timestamp_less_activities():
    acts = [
        {"start_time": None, "distance_km": 12.0, "duration_s": 0},
        {"start_time": "2026-11-01T10:00:00", "distance_km": 10.0, "duration_s": 3600},
    ]
    weeks = weekly_load(acts)
    assert len(weeks) == 1
    assert weeks[0]["km"] == 10.0


def test_dashboard_stats_skips_null_start_time():
    acts = [
        {"start_time": None, "distance_km": 12.0, "duration_s": 0},
        {"start_time": "2026-11-01T10:00:00", "distance_km": 10.0, "duration_s": 3600},
    ]
    stats = dashboard_stats(acts, today=datetime(2026, 11, 3).date())
    assert stats["total_runs"] == 2
    assert stats["total_km"] == 22.0
    assert stats["longest_run"]["date"] == "2026-11-01"


def test_dashboard_renders_with_null_start_time_activity(client):
    _register(client)
    from app.auth import get_user_by_email
    alan = get_user_by_email("alan@test.com")
    db.insert_activity("notime.gpx", {
        "start_time": None, "distance_km": 12.0,
        "duration_s": 0, "elev_gain_m": 0.0,
    }, alan["id"])
    r = client.get("/")
    assert r.status_code == 200
    r = client.get("/activities")
    assert r.status_code == 200


def test_upload_timestamp_less_gpx_saves_with_file_date(client, tmp_path):
    _register(client)
    path = tmp_path / "notime.gpx"
    path.write_bytes(NO_TIME_GPX)
    r = client.post(
        "/upload",
        files={"file": ("notime.gpx", NO_TIME_GPX, "application/gpx+xml")},
        follow_redirects=False,
    )
    assert r.status_code == 303
    acts = db.get_all_activities()
    assert len(acts) == 1
    assert isinstance(acts[0]["start_time"], str)
    r = client.get("/")
    assert r.status_code == 200