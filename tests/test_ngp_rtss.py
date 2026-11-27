"""Tests for NGP + rTSS (TrainingPeaks slice 9)."""

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.gpx_parser import parse_gpx
from app.main import _activity_display, app
from app.metrics import normalized_graded_pace, rtss

KM_PER_DEG_LAT = 111.32


def _points_at_pace(sec_per_km, minutes):
    """Synthetic per-point series: one point per minute at a steady pace."""
    step_km = 60 / sec_per_km
    return [
        {"t": float(i * 60), "dist_km": i * step_km, "ele": 200.0}
        for i in range(minutes + 1)
    ]


def _gpx_at_pace(sec_per_km, minutes=60):
    """A GPX file: one point per minute at a steady pace, starting 10:00."""
    step_deg = (60 / sec_per_km) / KM_PER_DEG_LAT
    start = datetime(2026, 11, 1, 10, 0, 0)
    pts = "".join(
        f'<trkpt lat="{41.7 + i * step_deg:.6f}" lon="-88.3">'
        f"<ele>200</ele><time>{(start + timedelta(minutes=i)).strftime('%Y-%m-%dT%H:%M:%SZ')}</time></trkpt>"
        for i in range(minutes + 1)
    )
    return f"""<?xml version="1.0"?>
<gpx version="1.1"><trk><trkseg>{pts}</trkseg></trk></gpx>""".encode()


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _register(client):
    client.post("/register", data={"email": "alan@test.com", "password": "password123"})


def test_ngp_steady_pace_equals_average_pace():
    ngp = normalized_graded_pace(_points_at_pace(300, 60))
    assert ngp is not None
    assert abs(ngp - 300) < 2


def test_ngp_variable_pace_faster_than_average():
    # 30 min at 4:00/km then 30 min at 6:00/km: average pace is 5:00/km,
    # but the 4th-power weighting makes NGP faster than the average.
    fast = _points_at_pace(240, 30)
    slow_start = fast[-1]
    slow = [
        {"t": slow_start["t"] + i * 60,
         "dist_km": slow_start["dist_km"] + i * (60 / 360),
         "ele": 200.0}
        for i in range(1, 31)
    ]
    ngp = normalized_graded_pace(fast + slow)
    assert ngp is not None
    assert 240 < ngp < 300


def test_ngp_too_little_data():
    assert normalized_graded_pace([]) is None
    assert normalized_graded_pace([{"t": 0.0, "dist_km": 0.0, "ele": 200.0}]) is None


def test_rtss_one_hour_at_threshold():
    assert rtss(3600, 300, 300) == 100.0


def test_rtss_scales_with_intensity_and_time():
    assert rtss(3600, 600, 300) == 25.0  # half the intensity -> quarter the stress
    assert rtss(1800, 300, 300) == 50.0  # half the time -> half the stress


def test_rtss_none_without_threshold_or_ngp():
    assert rtss(3600, 300, None) is None
    assert rtss(3600, None, 300) is None
    assert rtss(0, 300, 300) is None


def test_parse_gpx_returns_points(tmp_path):
    path = tmp_path / "run.gpx"
    path.write_bytes(_gpx_at_pace(300, 60))
    parsed = parse_gpx(str(path))
    assert len(parsed["points"]) == 61
    assert parsed["points"][0]["t"] == 0.0
    assert parsed["points"][-1]["t"] == 3600.0
    assert parsed["distance_km"] == pytest.approx(12.0, abs=0.1)


def test_upload_saves_ngp_and_rtss(client):
    _register(client)
    client.post("/threshold-pace", data={"threshold_pace": "5:00"})
    r = client.post(
        "/upload",
        files={"file": ("steady.gpx", _gpx_at_pace(300, 60), "application/gpx+xml")},
        follow_redirects=False,
    )
    assert r.status_code == 303
    acts = db.get_all_activities()
    assert len(acts) == 1
    assert abs(acts[0]["ngp_s_per_km"] - 300) < 3
    assert abs(acts[0]["rtss"] - 100) < 3
    r = client.get("/activities")
    assert "5:00 /km" in r.text


def test_upload_without_threshold_saves_ngp_not_rtss(client):
    _register(client)
    client.post(
        "/upload",
        files={"file": ("steady.gpx", _gpx_at_pace(300, 60), "application/gpx+xml")},
        follow_redirects=False,
    )
    acts = db.get_all_activities()
    assert len(acts) == 1
    assert abs(acts[0]["ngp_s_per_km"] - 300) < 3
    assert acts[0]["rtss"] is None


def test_activity_display_hours_dash_when_no_duration():
    a = _activity_display({"duration_s": 0, "distance_km": 12.0, "ngp_s_per_km": None, "rtss": None})
    assert a["hours_display"] == "—"
    assert a["pace"] == "—"
    b = _activity_display({"duration_s": 5400, "distance_km": 12.0, "ngp_s_per_km": 300.0, "rtss": 100.0})
    assert b["hours_display"] == "1.5 h"


def test_upload_timestamp_less_gpx_renders_dash_hours(client):
    _register(client)
    no_time = b"""<?xml version="1.0"?>
<gpx version="1.1"><trk><trkseg>
<trkpt lat="41.7" lon="-88.3"><ele>200</ele></trkpt>
<trkpt lat="41.8" lon="-88.3"><ele>210</ele></trkpt>
</trkseg></trk></gpx>"""
    r = client.post(
        "/upload",
        files={"file": ("notime.gpx", no_time, "application/gpx+xml")},
        follow_redirects=False,
    )
    assert r.status_code == 303
    acts = db.get_all_activities()
    assert len(acts) == 1
    assert acts[0]["ngp_s_per_km"] is None
    assert acts[0]["rtss"] is None
    r = client.get("/")
    assert r.status_code == 200
    assert "0.0 h" not in r.text