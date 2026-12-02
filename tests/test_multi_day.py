"""Tests for the multi-day view (slice 14): per-day splits, TSS spread
across spanned days, weekly load across week boundaries, and the
per-day breakdown on the activity page."""

import json
from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.auth import get_user_by_email
from app.db import insert_activity
from app.main import app
from app.metrics import (
    _day_chunks_for_activity,
    daily_tss,
    day_chunks_from_points,
    day_chunks_json,
    pmc,
    weekly_load,
)

KM_PER_DEG_LAT = 111.32


def _race_30h(rtss=1080.0):
    """A 100-miler: Fri 2026-09-25 06:00, 30 h, 161 km."""
    return {"start_time": "2026-09-25T06:00:00", "distance_km": 161.0,
            "duration_s": 30 * 3600.0, "elev_gain_m": 3000.0, "rtss": rtss}


def _points_30h():
    """61 points, one per 30 min, steady pace over 30 h, flat."""
    points = []
    t = 0.0
    dist = 0.0
    for _ in range(61):
        points.append({"t": t, "dist_km": dist, "ele": 200.0})
        t += 1800.0
        dist += 161.0 / 60
    return points


def _gpx_30h():
    """A 30-hour, 161 km GPX file: one point per 10 min, flat,
    starting Fri 2026-09-25 06:00."""
    start = datetime(2026, 9, 25, 6, 0, 0)
    lat = 41.7
    t = start
    out = []
    step_deg = (161.0 / 180) / KM_PER_DEG_LAT
    for _ in range(181):
        out.append(
            f'<trkpt lat="{lat:.6f}" lon="-88.3"><ele>200</ele>'
            f"<time>{t.strftime('%Y-%m-%dT%H:%M:%SZ')}</time></trkpt>"
        )
        lat += step_deg
        t += timedelta(minutes=10)
    return (
        '<?xml version="1.0"?>\n<gpx version="1.1"><trk><trkseg>'
        + "".join(out)
        + "</trkseg></trk></gpx>"
    ).encode()


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _register(client):
    client.post("/register", data={"email": "alan@test.com", "password": "password123"})
    return get_user_by_email("alan@test.com")


# --- Time-share split ---

def test_day_chunks_split_by_calendar_day():
    chunks = _day_chunks_for_activity(_race_30h())
    assert len(chunks) == 2
    assert chunks[0] == {"date": "2026-09-25", "hours": 18.0,
                         "km": 96.6, "tss": 648.0}
    assert chunks[1] == {"date": "2026-09-26", "hours": 12.0,
                         "km": 64.4, "tss": 432.0}


def test_day_chunks_single_day_unchanged():
    a = {"start_time": "2026-09-25T06:00:00", "distance_km": 20.0,
         "duration_s": 7200.0, "rtss": 100.0}
    assert _day_chunks_for_activity(a) == [{"date": "2026-09-25", "hours": 2.0,
                                            "km": 20.0, "tss": 100.0}]


def test_day_chunks_guards():
    assert _day_chunks_for_activity({}) == []
    assert _day_chunks_for_activity({"distance_km": 10.0}) == []
    no_rtss = _race_30h(rtss=None)
    chunks = _day_chunks_for_activity(no_rtss)
    assert [c["tss"] for c in chunks] == [None, None]
    no_duration = {"start_time": "2026-09-25T06:00:00", "distance_km": 12.0,
                   "duration_s": 0, "rtss": 50.0}
    assert _day_chunks_for_activity(no_duration) == [
        {"date": "2026-09-25", "hours": 0.0, "km": 12.0, "tss": 50.0}]


def test_daily_tss_spreads_race():
    assert daily_tss([_race_30h()]) == {"2026-09-25": 648.0, "2026-09-26": 432.0}


def test_weekly_load_splits_across_week_boundary():
    # Sun 2026-09-27 20:00 + 30 h ends Tue 02:00: Sun 4 h, Mon 24 h, Tue 2 h.
    a = {"start_time": "2026-09-27T20:00:00", "distance_km": 100.0,
         "duration_s": 30 * 3600.0, "rtss": 900.0}
    weeks = weekly_load([a])
    assert weeks == [{"week": "2026-W39", "km": 13.3, "hours": 4.0},
                     {"week": "2026-W40", "km": 86.7, "hours": 26.0}]


def test_pmc_spreads_race_so_one_day_does_not_crater():
    spread = pmc([_race_30h()], today=date(2026, 9, 26))
    single_day = pmc([{"start_time": "2026-09-25T06:00:00", "distance_km": 161.0,
                       "duration_s": 3600.0, "rtss": 1080.0}],
                     today=date(2026, 9, 26))
    assert spread["series"][0]["date"] == "2026-09-25"
    assert spread["series"][0]["tsb"] == pytest.approx(-77.1, abs=1)
    assert single_day["series"][0]["tsb"] == pytest.approx(-128.6, abs=1)
    assert spread["series"][0]["tsb"] > single_day["series"][0]["tsb"]


# --- Per-day chunks from points ---

def test_day_chunks_from_points():
    chunks = day_chunks_from_points(_points_30h(), "2026-09-25T06:00:00", 300)
    assert len(chunks) == 2
    assert chunks[0]["date"] == "2026-09-25"
    assert chunks[0]["hours"] == pytest.approx(18.0)
    assert chunks[0]["km"] == pytest.approx(96.7, abs=0.2)
    assert chunks[0]["ngp"] == pytest.approx(670, abs=5)
    assert chunks[0]["tss"] == pytest.approx(361, abs=5)
    assert chunks[1]["date"] == "2026-09-26"
    assert chunks[1]["hours"] == pytest.approx(12.0)
    assert chunks[1]["km"] == pytest.approx(64.5, abs=0.2)
    assert chunks[1]["tss"] == pytest.approx(241, abs=5)


def test_day_chunks_from_points_single_day_is_empty():
    pts = [{"t": 0.0, "dist_km": 0.0, "ele": 200.0},
           {"t": 3600.0, "dist_km": 12.0, "ele": 200.0}]
    assert day_chunks_from_points(pts, "2026-09-25T06:00:00", 300) == []
    assert day_chunks_from_points([], "2026-09-25T06:00:00", 300) == []
    assert day_chunks_json(_points_30h(), "2026-09-25T06:00:00", 300) is not None
    assert day_chunks_json(pts, "2026-09-25T06:00:00", 300) is None


def test_day_chunks_from_points_slower_second_day():
    # Day 2 at half the speed: its NGP is ~2x day 1. Points are
    # synthetic (pace is what matters, not realistic distance):
    # 12 km/h until hour 18, then 6 km/h.
    def _dist_at(t_h):
        if t_h <= 18:
            return 12.0 * t_h
        return 216.0 + 6.0 * (t_h - 18)
    points = [{"t": h * 1800.0, "dist_km": _dist_at(h * 0.5), "ele": 200.0}
              for h in range(61)]
    chunks = day_chunks_from_points(points, "2026-09-25T06:00:00", 300)
    assert len(chunks) == 2
    assert chunks[0]["ngp"] == pytest.approx(300, abs=5)
    assert chunks[1]["ngp"] == pytest.approx(600, abs=5)


# --- Upload + pages ---

def test_upload_saves_day_chunks(client):
    _register(client)
    client.post("/threshold-pace", data={"threshold_pace": "5:00"})
    r = client.post(
        "/upload",
        files={"file": ("race30h.gpx", _gpx_30h(), "application/gpx+xml")},
        follow_redirects=False,
    )
    assert r.status_code == 303
    acts = db.get_all_activities()
    assert len(acts) == 1
    assert acts[0]["distance_km"] == pytest.approx(161.0, abs=0.5)
    chunks = json.loads(acts[0]["day_chunks"])
    assert len(chunks) == 2
    assert chunks[0]["date"] == "2026-09-25"
    assert chunks[1]["date"] == "2026-09-26"
    assert chunks[0]["tss"] == pytest.approx(361, abs=10)


def test_activity_detail_shows_per_day_breakdown(client):
    _register(client)
    client.post("/threshold-pace", data={"threshold_pace": "5:00"})
    client.post(
        "/upload",
        files={"file": ("race30h.gpx", _gpx_30h(), "application/gpx+xml")},
        follow_redirects=False,
    )
    act_id = db.get_all_activities()[0]["id"]
    r = client.get(f"/activities/{act_id}")
    assert r.status_code == 200
    assert "Per-day breakdown" in r.text
    assert "Day 1" in r.text
    assert "Day 2" in r.text
    assert "2026-09-25" in r.text
    assert "2026-09-26" in r.text
    assert "Fade vs day 1" in r.text
    assert "Estimated split" not in r.text


def test_activity_detail_estimated_split_for_old_run(client):
    user = _register(client)
    insert_activity("old100.gpx", _race_30h(), user["id"])
    act_id = db.get_all_activities()[0]["id"]
    r = client.get(f"/activities/{act_id}")
    assert r.status_code == 200
    assert "Per-day breakdown" in r.text
    assert "Estimated split" in r.text
    assert "Day 1" in r.text
    assert "Day 2" in r.text
    assert "648" in r.text  # day 1 TSS from the time-share split


def test_activity_detail_no_per_day_card_for_single_day(client):
    user = _register(client)
    insert_activity(
        "short.gpx",
        {"start_time": "2026-09-25T06:00:00", "distance_km": 20.0,
         "duration_s": 7200.0, "elev_gain_m": 100.0},
        user["id"],
    )
    act_id = db.get_all_activities()[0]["id"]
    r = client.get(f"/activities/{act_id}")
    assert r.status_code == 200
    assert "Per-day breakdown" not in r.text


def test_activities_page_marks_multi_day(client):
    user = _register(client)
    insert_activity("old100.gpx", _race_30h(), user["id"])
    r = client.get("/activities")
    assert r.status_code == 200
    assert "(2 days)" in r.text


def test_dashboard_renders_with_multi_day_race(client):
    user = _register(client)
    insert_activity(
        "weekend.gpx",
        {"start_time": "2026-09-27T20:00:00", "distance_km": 100.0,
         "duration_s": 30 * 3600.0, "elev_gain_m": 1000.0, "rtss": 900.0},
        user["id"],
    )
    r = client.get("/activities")
    assert r.status_code == 200
    assert "2026-W39" in r.text
    assert "2026-W40" in r.text