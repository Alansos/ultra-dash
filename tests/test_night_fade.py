"""Tests for night fade (slice 12): Minetti grade-adjusted NGP, quarter
NGPs, fade %, fade-start hour, and the activity detail page."""

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.auth import get_user_by_email
from app.db import insert_activity
from app.main import _activity_display, app
from app.metrics import (
    _minetti_cost,
    fade_columns,
    fade_trend,
    format_pace,
    normalized_graded_pace,
    quarter_analysis,
)

KM_PER_DEG_LAT = 111.32


def _points(legs):
    """Synthetic per-point series, one point per minute.

    legs: list of (minutes, sec_per_km, ele_gain_per_min)."""
    points = []
    t = 0.0
    dist = 0.0
    ele = 200.0
    for minutes, pace, gain in legs:
        step_km = 60.0 / pace
        for _ in range(minutes):
            points.append({"t": t, "dist_km": dist, "ele": ele})
            t += 60.0
            dist += step_km
            ele += gain
    points.append({"t": t, "dist_km": dist, "ele": ele})
    return points


def _gpx_100k(quarter_paces):
    """A 100 km GPX file: 4 quarters of 25 km at the given paces (s/km),
    one point per minute, flat elevation, starting 06:00."""
    start = datetime(2026, 11, 1, 6, 0, 0)
    lat = 41.7
    t = start
    out = []
    for pace in quarter_paces:
        step_deg = (60 / pace) / KM_PER_DEG_LAT
        minutes = int(round(25 * pace / 60))
        for _ in range(minutes):
            out.append(
                f'<trkpt lat="{lat:.6f}" lon="-88.3"><ele>200</ele>'
                f"<time>{t.strftime('%Y-%m-%dT%H:%M:%SZ')}</time></trkpt>"
            )
            lat += step_deg
            t += timedelta(minutes=1)
    out.append(
        f'<trkpt lat="{lat:.6f}" lon="-88.3"><ele>200</ele>'
        f"<time>{t.strftime('%Y-%m-%dT%H:%M:%SZ')}</time></trkpt>"
    )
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


# --- Minetti grade-cost curve ---

def test_minetti_cost_flat_is_3_6():
    assert _minetti_cost(0.0) == pytest.approx(3.6)


def test_minetti_cost_uphill_costs_more_downhill_less():
    assert _minetti_cost(0.10) == pytest.approx(5.97, abs=0.05)
    assert _minetti_cost(-0.10) == pytest.approx(2.15, abs=0.05)
    assert _minetti_cost(-0.10) < _minetti_cost(0.0) < _minetti_cost(0.10)


def test_minetti_cost_clipped_to_measured_range():
    assert _minetti_cost(1.0) == _minetti_cost(0.45)
    assert _minetti_cost(-1.0) == _minetti_cost(-0.45)


# --- Grade-adjusted NGP ---

def test_ngp_flat_steady_pace_unchanged():
    # Flat ground: the grade factor is exactly 1, so slice 9 behavior holds.
    assert normalized_graded_pace(_points([(60, 300, 0)])) == pytest.approx(300, abs=3)


def test_ngp_uphill_counts_as_faster_flat_pace():
    # 10% climb at a raw 8:20/km costs what ~5:02/km costs on the flat.
    ngp = normalized_graded_pace(_points([(60, 500, 12)]))
    assert ngp == pytest.approx(302, abs=15)


def test_ngp_downhill_counts_as_slower_flat_pace():
    # A -6% descent at a raw 5:00/km is cheap, so the equivalent flat
    # pace is slower (~6:54/km).
    ngp = normalized_graded_pace(_points([(60, 300, -12)]))
    assert ngp == pytest.approx(414, abs=20)


def test_ngp_without_elevation_is_plain_pace():
    pts = [{"t": float(i * 60), "dist_km": i * 0.2, "ele": None} for i in range(61)]
    assert normalized_graded_pace(pts) == pytest.approx(300, abs=3)


# --- Quarter analysis ---

def test_quarter_analysis_fade_numbers():
    # 100 km, quarters at 5:00, 5:00, 6:00, 7:00 per km.
    pts = _points([(125, 300, 0), (125, 300, 0), (150, 360, 0), (175, 420, 0)])
    result = quarter_analysis(pts, 100.0, 575 * 60)
    assert result is not None
    ngps = [q["ngp"] for q in result["quarters"]]
    assert ngps[0] == pytest.approx(300, abs=5)
    assert ngps[1] == pytest.approx(300, abs=5)
    assert ngps[2] == pytest.approx(360, abs=5)
    assert ngps[3] == pytest.approx(420, abs=5)
    assert result["first_half_ngp"] == pytest.approx(300, abs=5)
    assert result["second_half_ngp"] == pytest.approx(387, abs=8)
    assert 26 < result["fade_pct"] < 32
    # Q3 starts 250 min in (hour 5) and is the first quarter >10%
    # slower than the fastest quarter.
    assert result["fade_start_hour"] == 5


def test_quarter_analysis_climb_is_not_fade():
    # Q2 climbs 10% at a raw 8:20/km. Grade-adjusted it is ~5:02/km,
    # so the run shows almost no fade - without the Minetti correction
    # the same quarter would read as a ~25% slowdown.
    pts = _points([(125, 300, 0), (208, 500, 12), (125, 300, 0), (125, 300, 0)])
    total_km = pts[-1]["dist_km"]
    result = quarter_analysis(pts, total_km, 583 * 60)
    assert result is not None
    ngps = [q["ngp"] for q in result["quarters"]]
    assert ngps[1] == pytest.approx(302, abs=18)
    assert result["quarters"][1]["vert_m"] > 2000
    assert abs(result["fade_pct"]) < 5
    assert result["fade_start_hour"] is None


def test_quarter_analysis_none_for_short_run():
    pts = _points([(120, 300, 0)])  # 24 km in 2 h
    assert quarter_analysis(pts, 24.0, 120 * 60) is None


def test_quarter_analysis_none_without_points():
    assert quarter_analysis([], 100.0, 36000) is None


def test_quarter_analysis_duration_qualifies_without_distance():
    # 40 km in 7 h is long enough by time, even under 50 km.
    pts = _points([(420, 630, 0)])
    assert quarter_analysis(pts, 40.0, 420 * 60) is not None


def test_fade_columns_all_none_for_short_run():
    pts = _points([(120, 300, 0)])
    cols = fade_columns(pts, 24.0, 120 * 60)
    assert all(v is None for v in cols.values())


def test_fade_columns_populated_for_long_run():
    pts = _points([(125, 300, 0), (125, 300, 0), (150, 360, 0), (175, 420, 0)])
    cols = fade_columns(pts, 100.0, 575 * 60)
    assert cols["ngp_q1_s_per_km"] == pytest.approx(300, abs=5)
    assert cols["ngp_q3_s_per_km"] == pytest.approx(360, abs=5)
    assert cols["ngp_first_half_s_per_km"] == pytest.approx(300, abs=5)
    assert cols["fade_start_hour"] == 5


def test_fade_trend_sorted_and_skips_short_runs():
    acts = [
        {"start_time": "2026-09-27T06:00:00", "distance_km": 161.0,
         "ngp_first_half_s_per_km": 330.0, "ngp_second_half_s_per_km": 510.0},
        {"start_time": "2026-08-15T06:00:00", "distance_km": 161.0,
         "ngp_first_half_s_per_km": 300.0, "ngp_second_half_s_per_km": 390.0},
        {"start_time": "2026-10-31T06:00:00", "distance_km": 12.0,
         "ngp_first_half_s_per_km": None, "ngp_second_half_s_per_km": None},
    ]
    trend = fade_trend(acts)
    assert [r["date"] for r in trend] == ["2026-08-15", "2026-09-27"]
    assert trend[0]["fade_pct"] == pytest.approx(30.0)
    assert trend[1]["fade_pct"] == pytest.approx(54.5)


# --- Upload + pages ---

def test_upload_saves_quarter_columns(client):
    _register(client)
    r = client.post(
        "/upload",
        files={"file": ("race.gpx", _gpx_100k([300, 300, 360, 420]), "application/gpx+xml")},
        follow_redirects=False,
    )
    assert r.status_code == 303
    acts = db.get_all_activities()
    assert len(acts) == 1
    a = acts[0]
    assert a["distance_km"] == pytest.approx(100.0, abs=0.5)
    assert a["ngp_q1_s_per_km"] == pytest.approx(300, abs=8)
    assert a["ngp_q3_s_per_km"] == pytest.approx(360, abs=8)
    assert a["ngp_q4_s_per_km"] == pytest.approx(420, abs=8)
    assert a["ngp_first_half_s_per_km"] == pytest.approx(300, abs=8)
    assert a["fade_start_hour"] == 5


def test_activity_detail_shows_fade_strip(client):
    _register(client)
    client.post(
        "/upload",
        files={"file": ("race.gpx", _gpx_100k([300, 300, 360, 420]), "application/gpx+xml")},
        follow_redirects=False,
    )
    act_id = db.get_all_activities()[0]["id"]
    r = client.get(f"/activities/{act_id}")
    assert r.status_code == 200
    # Day run (06:00 start, second half ~10:48-15:35): plain "Fade",
    # never "Night fade".
    assert "<h2>Fade</h2>" in r.text
    assert "Night fade" not in r.text
    assert "6:00 /km" in r.text  # Q3 at 360 s/km
    assert "Fade:" in r.text
    assert "fade-bar" in r.text
    assert "grade-adjusted" in r.text


def test_activity_detail_dash_for_old_run(client):
    user = _register(client)
    insert_activity(
        "old.gpx",
        {"start_time": "2026-09-27T06:00:00", "distance_km": 161.0,
         "duration_s": 110700.0, "elev_gain_m": 3000.0},
        user["id"],
    )
    act_id = db.get_all_activities()[0]["id"]
    r = client.get(f"/activities/{act_id}")
    assert r.status_code == 200
    assert "No fade data for this run" in r.text


def test_activity_detail_404_for_missing_and_other_user(client):
    _register(client)
    r = client.get("/activities/9999")
    assert r.status_code == 404
    other = client.post("/register", data={"email": "other@test.com", "password": "password123"})
    assert other.status_code == 200  # TestClient follows the 303 to the dashboard
    insert_activity(
        "mine.gpx",
        {"start_time": "2026-09-27T06:00:00", "distance_km": 161.0,
         "duration_s": 110700.0, "elev_gain_m": 3000.0},
        1,  # first user (alan@test.com)
    )
    act_id = db.get_all_activities()[0]["id"]
    r = client.get(f"/activities/{act_id}")
    assert r.status_code == 404


def test_race_page_shows_fade_trend(client):
    user = _register(client)
    for day, h1, h2 in (("2026-08-15", 300.0, 390.0), ("2026-09-27", 330.0, 510.0)):
        insert_activity(
            f"race-{day}.gpx",
            {"start_time": f"{day}T06:00:00", "distance_km": 161.0,
             "duration_s": 110700.0, "elev_gain_m": 3000.0,
             "ngp_first_half_s_per_km": h1, "ngp_second_half_s_per_km": h2},
            user["id"],
        )
    r = client.get("/race-plan")
    assert r.status_code == 200
    assert "Night fade trend" in r.text
    # Both runs start 06:00 and run 30.75 h, so their second halves
    # cross 10pm: both are night fades.
    assert "night fade 30.0%" in r.text
    assert "night fade 54.5%" in r.text


def test_race_page_fade_empty_state(client):
    _register(client)
    r = client.get("/race-plan")
    assert r.status_code == 200
    assert "Upload a run over 50 km or 6 hours" in r.text


def test_upload_timestamp_less_shows_dash_for_fade(client):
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
    act_id = db.get_all_activities()[0]["id"]
    r = client.get(f"/activities/{act_id}")
    assert r.status_code == 200
    assert "No fade data for this run" in r.text


def test_activity_display_quarters_dash_for_old_row():
    a = _activity_display({
        "duration_s": 110700, "distance_km": 161.0,
        "ngp_s_per_km": None, "rtss": None,
        "ngp_q1_s_per_km": None, "ngp_q2_s_per_km": None,
        "ngp_q3_s_per_km": None, "ngp_q4_s_per_km": None,
        "vert_q1_m": None, "vert_q2_m": None,
        "vert_q3_m": None, "vert_q4_m": None,
        "ngp_first_half_s_per_km": None,
        "ngp_second_half_s_per_km": None, "fade_start_hour": None,
    })
    assert a["has_quarters"] is False
    assert a["fade_pct"] is None
    # No literal dash character here: handed-over code stays pure ASCII.
    assert all(q["ngp_display"] == format_pace(None, 1) for q in a["quarters"])