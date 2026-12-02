"""Tests for slice 23: descent load. Dose, not damage: descent vert x
descent speed summed over downhills steeper than 1%, stored at parse
time, shown against a 4-week baseline. Never a damage score."""

from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.auth import get_user_by_email
from app.coros_sync import _enrich_with_metrics
from app.db import get_activities_for_user, insert_activity
from app.main import app
from app.metrics import descent_columns, descent_load, descent_load_summary

KM_PER_DEG_LAT = 111.32


def _points(segments):
    """Synthetic per-point series, one point per 10 seconds.

    segments: list of (count, speed_mps, ele_delta_m) - each step
    advances 10 s, speed_mps * 10 m, and ele by ele_delta_m."""
    points = [{"t": 0.0, "dist_km": 0.0, "ele": 200.0}]
    t = 0.0
    dist = 0.0
    ele = 200.0
    for count, speed, d_ele in segments:
        for _ in range(count):
            t += 10.0
            dist += speed * 10.0 / 1000.0
            ele += d_ele
            points.append({"t": t, "dist_km": dist, "ele": ele})
    return points


def _step_descent_points():
    """Flat, then one 20 m drop, then flat: 20 m x 3 m/s = 60 load.
    The step shape keeps the smoothing edge losses at zero, so the
    value is exact."""
    return _points([(10, 3.0, 0.0), (1, 3.0, -20.0), (10, 3.0, 0.0)])


def _gpx_step_descent():
    """GPX with the same step descent: 10 s points, 30 m apart, ele
    200 for 11 points then 180 for 11 points."""
    start = datetime(2026, 11, 1, 6, 0, 0)
    lat = 41.7
    out = []
    t = start
    for i in range(22):
        ele = 200 if i <= 10 else 180
        out.append(
            f'<trkpt lat="{lat:.9f}" lon="-88.3"><ele>{ele}</ele>'
            f"<time>{t.strftime('%Y-%m-%dT%H:%M:%SZ')}</time></trkpt>"
        )
        lat += 30.0 / KM_PER_DEG_LAT / 1000.0
        t += timedelta(seconds=10)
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


def _act(day, load, vert=100.0):
    return {"start_time": f"{day}T06:00:00", "distance_km": 10.0,
            "duration_s": 3600.0, "descent_load": load,
            "descent_vert_m": vert}


# --- The dose math ---

def test_step_descent_exact_value():
    result = descent_load(_step_descent_points())
    assert result == {"load": 60.0, "vert_m": 20.0}


def test_linear_descent_edge_loss():
    # 10 segments of 2 m down at 3 m/s: the centered smoothing loses
    # 2 m at each end, so 16 m x 3 m/s = 48.
    result = descent_load(_points([(10, 3.0, -2.0)]))
    assert result == {"load": 48.0, "vert_m": 16.0}


def test_flat_run_scores_zero():
    assert descent_load(_points([(20, 3.0, 0.0)])) == {"load": 0.0, "vert_m": 0.0}


def test_uphill_does_not_count():
    assert descent_load(_points([(20, 3.0, 2.0)])) == {"load": 0.0, "vert_m": 0.0}


def test_uphill_step_does_not_count():
    # Up 20 m in one step, then down 20 m: only the descent counts.
    result = descent_load(_points([(10, 3.0, 0.0), (1, 3.0, 20.0),
                                   (10, 3.0, 0.0), (1, 3.0, -20.0),
                                   (10, 3.0, 0.0)]))
    assert result == {"load": 60.0, "vert_m": 20.0}


def test_gentle_descent_below_floor_does_not_count():
    # 0.2 m down per 30 m = 0.7% grade, under the 1% floor.
    assert descent_load(_points([(20, 3.0, -0.2)])) == {"load": 0.0, "vert_m": 0.0}


def test_no_elevation_returns_none():
    points = [{"t": 0.0, "dist_km": 0.0, "ele": None},
              {"t": 10.0, "dist_km": 0.03, "ele": None}]
    assert descent_load(points) is None


def test_too_few_points_returns_none():
    assert descent_load([]) is None
    assert descent_load([{"t": 0.0, "dist_km": 0.0, "ele": 200.0}]) is None


def test_descent_columns():
    assert descent_columns(_step_descent_points()) == {
        "descent_load": 60.0, "descent_vert_m": 20.0}
    assert descent_columns([]) == {
        "descent_load": None, "descent_vert_m": None}


# --- Baseline ratio ---

def test_summary_ratio_this_week_vs_baseline():
    today = date(2026, 11, 28)
    acts = [
        _act(date(2026, 11, 27), 1000.0, 400.0),
        _act(date(2026, 11, 24), 2000.0, 800.0),
        _act(date(2026, 10, 30), 1500.0, 500.0),
        _act(date(2026, 11, 10), 2500.0, 900.0),
    ]
    s = descent_load_summary(acts, today=today)
    assert s["has_data"] is True
    assert s["this_week_load"] == 3000
    assert s["this_week_vert_m"] == 1200
    assert s["baseline_weekly_load"] == 1000
    assert s["ratio"] == 3.0


def test_summary_window_boundaries():
    # 7 days ago is baseline, 6 days ago is this week.
    today = date(2026, 11, 28)
    acts = [
        _act(date(2026, 11, 21), 400.0, 100.0),
        _act(date(2026, 11, 22), 800.0, 200.0),
        _act(date(2026, 11, 1), 3600.0, 900.0),
    ]
    s = descent_load_summary(acts, today=today)
    assert s["this_week_load"] == 800
    assert s["baseline_weekly_load"] == 1000  # (400 + 3600) / 4
    assert s["ratio"] == 0.8


def test_summary_no_baseline():
    today = date(2026, 11, 28)
    s = descent_load_summary([_act(date(2026, 11, 27), 1000.0)], today=today)
    assert s["has_data"] is True
    assert s["baseline_weekly_load"] is None
    assert s["ratio"] is None


def test_summary_pre_slice_runs_are_not_data():
    today = date(2026, 11, 28)
    acts = [{"start_time": "2026-11-27T06:00:00", "distance_km": 10.0,
             "duration_s": 3600.0, "descent_load": None,
             "descent_vert_m": None}]
    s = descent_load_summary(acts, today=today)
    assert s["has_data"] is False
    assert s["this_week_load"] == 0
    assert s["ratio"] is None


def test_summary_flat_week_ratio_zero():
    today = date(2026, 11, 28)
    acts = [
        _act(date(2026, 11, 27), 0.0, 0.0),
        _act(date(2026, 11, 10), 4000.0, 1000.0),
    ]
    s = descent_load_summary(acts, today=today)
    assert s["has_data"] is True
    assert s["this_week_load"] == 0
    assert s["baseline_weekly_load"] == 1000
    assert s["ratio"] == 0.0


# --- Storage + both import paths ---

def test_migration_adds_columns(client):
    conn = db.get_connection()
    cols = [r[1] for r in conn.execute("PRAGMA table_info(activities)").fetchall()]
    conn.close()
    assert "descent_load" in cols
    assert "descent_vert_m" in cols


def test_insert_activity_round_trip(client):
    user = _register(client)
    insert_activity("run.gpx", {
        "start_time": "2026-11-20T06:00:00", "distance_km": 20.0,
        "duration_s": 7200.0, "elev_gain_m": 300.0,
        "descent_load": 1200.0, "descent_vert_m": 400.0}, user["id"])
    acts = get_activities_for_user(user["id"])
    assert acts[0]["descent_load"] == 1200.0
    assert acts[0]["descent_vert_m"] == 400.0


def test_upload_stores_descent_load(client):
    _register(client)
    r = client.post("/upload",
                    files={"file": ("downhill.gpx", _gpx_step_descent(),
                                    "application/gpx+xml")},
                    follow_redirects=False)
    assert r.status_code == 303
    acts = db.get_all_activities()
    assert len(acts) == 1
    assert acts[0]["descent_load"] == pytest.approx(60.0, abs=0.5)
    assert acts[0]["descent_vert_m"] == 20.0


def test_enrich_with_metrics_adds_descent():
    # The COROS sync path: same computation as the upload route.
    parsed = {"points": _step_descent_points(), "distance_km": 0.63,
              "duration_s": 210.0, "start_time": "2026-11-01T06:00:00"}
    _enrich_with_metrics(parsed, None)
    assert parsed["descent_load"] == 60.0
    assert parsed["descent_vert_m"] == 20.0


# --- Dashboard + activity page ---

def test_dashboard_shows_descent_card(client):
    user = _register(client)
    today = date.today()
    insert_activity("this-week.gpx", {
        "start_time": f"{today - timedelta(days=1)}T06:00:00",
        "distance_km": 20.0, "duration_s": 7200.0, "elev_gain_m": 300.0,
        "descent_load": 3000.0, "descent_vert_m": 1200.0}, user["id"])
    insert_activity("baseline.gpx", {
        "start_time": f"{today - timedelta(days=14)}T06:00:00",
        "distance_km": 20.0, "duration_s": 7200.0, "elev_gain_m": 300.0,
        "descent_load": 4000.0, "descent_vert_m": 1000.0}, user["id"])
    r = client.get("/race-plan")
    assert r.status_code == 200
    assert "Descent load" in r.text
    assert "3.0x your normal week" in r.text
    assert "not a validated damage score" in r.text


def test_dashboard_no_descent_data_empty_state(client):
    _register(client)
    r = client.get("/race-plan")
    assert r.status_code == 200
    assert "No descent data yet" in r.text


def test_activity_page_shows_descent(client):
    user = _register(client)
    insert_activity("downhill.gpx", {
        "start_time": "2026-11-20T06:00:00", "distance_km": 20.0,
        "duration_s": 7200.0, "elev_gain_m": 300.0,
        "descent_load": 1200.0, "descent_vert_m": 400.0}, user["id"])
    act_id = get_activities_for_user(user["id"])[0]["id"]
    r = client.get(f"/activities/{act_id}")
    assert r.status_code == 200
    assert "Descent load" in r.text
    assert "1200" in r.text
    assert "400 m" in r.text


def test_activity_page_pre_slice_shows_no_descent(client):
    user = _register(client)
    insert_activity("old.gpx", {
        "start_time": "2026-11-20T06:00:00", "distance_km": 20.0,
        "duration_s": 7200.0, "elev_gain_m": 300.0}, user["id"])
    act_id = get_activities_for_user(user["id"])[0]["id"]
    r = client.get(f"/activities/{act_id}")
    assert r.status_code == 200
    assert "No descent data for this run" in r.text