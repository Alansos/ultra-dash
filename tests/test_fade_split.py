"""Tests for the fade / night-fade split: the label is "fade" always and
earns "night fade" only when the late quarters actually fell at night
(v1: the second half of the run overlaps 10pm-5am local). Negative fade
is valid and is always shown paired with rTSS. The >=50 km / >=6 h
gate still holds."""

from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.auth import get_user_by_email, set_race_date
from app.db import get_activities_for_user, insert_activity
from app.main import app
from app.metrics import (
    fade_columns,
    fade_label,
    fade_trend,
    is_night_fade,
    quarter_analysis,
)
from app.share_image import _fade_label

KM_PER_DEG_LAT = 111.32


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _register(client):
    client.post("/register", data={"email": "alan@test.com", "password": "password123"})
    return get_user_by_email("alan@test.com")


def _gpx_100k(quarter_paces, start_hour=6):
    """A 100 km GPX: 4 quarters of 25 km at the given paces (s/km),
    one point per minute, flat, starting at start_hour."""
    start = datetime(2026, 11, 1, start_hour, 0, 0)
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


def _points(minutes, pace=300):
    """Synthetic per-point series, one point per minute, flat."""
    points = []
    t = 0.0
    dist = 0.0
    for _ in range(minutes):
        points.append({"t": t, "dist_km": dist, "ele": 200.0})
        t += 60.0
        dist += 60.0 / pace
    points.append({"t": t, "dist_km": dist, "ele": 200.0})
    return points


# --- The night-window rule ---

def test_day_run_is_not_night_fade():
    # 06:00 start, 10 h: second half 11:00-16:00, all daylight.
    assert is_night_fade("2026-11-01T06:00:00", 10 * 3600) is False
    assert fade_label("2026-11-01T06:00:00", 10 * 3600) == "Fade"


def test_evening_start_is_night_fade():
    # 18:00 start, 10 h: second half 23:00-04:00, inside 10pm-5am.
    assert is_night_fade("2026-11-01T18:00:00", 10 * 3600) is True
    assert fade_label("2026-11-01T18:00:00", 10 * 3600) == "Night fade"


def test_run_crossing_midnight_is_night_fade():
    # 20:00 start, 8 h: second half 00:00-04:00.
    assert is_night_fade("2026-11-01T20:00:00", 8 * 3600) is True


def test_run_ending_before_10pm_is_not_night_fade():
    # 12:00 start, 8 h: second half 16:00-20:00.
    assert is_night_fade("2026-11-01T12:00:00", 8 * 3600) is False


def test_early_morning_first_half_does_not_count():
    # 03:00 start, 6 h: the FIRST half is at night, but the late
    # quarters (06:00-09:00) are not. Only the second half matters.
    assert is_night_fade("2026-11-01T03:00:00", 6 * 3600) is False


def test_missing_data_is_not_night_fade():
    assert is_night_fade(None, 10 * 3600) is False
    assert is_night_fade("2026-11-01T18:00:00", None) is False
    assert is_night_fade("2026-11-01T18:00:00", 0) is False
    assert is_night_fade("not-a-date", 10 * 3600) is False


# --- The gate still holds ---

def test_short_run_has_no_fade_data():
    cols = fade_columns(_points(60), 10.0, 3600)
    assert all(v is None for v in cols.values())
    assert quarter_analysis(_points(60), 10.0, 3600) is None


def test_long_run_has_fade_data():
    analysis = quarter_analysis(_points(600), 100.0, 10 * 3600)
    assert analysis is not None
    assert analysis["fade_pct"] is not None


# --- Trend carries the night flag ---

def test_fade_trend_marks_night_runs():
    acts = [
        {"start_time": "2026-08-15T06:00:00", "distance_km": 100.0,
         "duration_s": 10 * 3600,
         "ngp_first_half_s_per_km": 300.0, "ngp_second_half_s_per_km": 360.0},
        {"start_time": "2026-09-27T18:00:00", "distance_km": 100.0,
         "duration_s": 10 * 3600,
         "ngp_first_half_s_per_km": 300.0, "ngp_second_half_s_per_km": 390.0},
    ]
    trend = fade_trend(acts)
    assert [r["is_night_fade"] for r in trend] == [False, True]
    assert [r["fade_pct"] for r in trend] == [20.0, 30.0]


# --- Activity page: label + fade paired with rTSS ---

def test_night_run_activity_page_says_night_fade(client):
    _register(client)
    client.post(
        "/upload",
        files={"file": ("race.gpx", _gpx_100k([300, 300, 360, 420],
                                             start_hour=18),
                       "application/gpx+xml")},
        follow_redirects=False,
    )
    act_id = db.get_all_activities()[0]["id"]
    r = client.get(f"/activities/{act_id}")
    assert r.status_code == 200
    assert "<h2>Night fade</h2>" in r.text


def test_negative_fade_shown_with_rtss(client):
    user = _register(client)
    insert_activity(
        "neg.gpx",
        {"start_time": "2026-11-02T06:00:00", "distance_km": 60.0,
         "duration_s": 8 * 3600, "elev_gain_m": 1500.0, "rtss": 300.0,
         "ngp_q1_s_per_km": 420.0, "ngp_q2_s_per_km": 400.0,
         "ngp_q3_s_per_km": 380.0, "ngp_q4_s_per_km": 360.0,
         "ngp_first_half_s_per_km": 420.0,
         "ngp_second_half_s_per_km": 360.0, "fade_start_hour": None},
        user["id"],
    )
    act_id = get_activities_for_user(user["id"])[0]["id"]
    r = client.get(f"/activities/{act_id}")
    assert r.status_code == 200
    # Negative fade is valid, and it is shown with the rTSS so a hard
    # negative split reads differently from an easy jog.
    assert "Fade:" in r.text
    assert "-14.3%" in r.text
    assert "rTSS 300" in r.text


def test_race_prep_durability_shows_fade_with_rtss(client):
    user = _register(client)
    set_race_date(user["id"], (date.today() + timedelta(days=42)).isoformat())
    insert_activity(
        "long.gpx",
        {"start_time": f"{(date.today() - timedelta(days=5)).isoformat()}T06:00:00",
         "distance_km": 60.0, "duration_s": 8 * 3600,
         "elev_gain_m": 1500.0, "rtss": 400.0,
         "ngp_first_half_s_per_km": 360.0,
         "ngp_second_half_s_per_km": 420.0, "fade_start_hour": 5},
        user["id"],
    )
    r = client.get("/race-plan")
    assert r.status_code == 200
    assert "fade 16.7%" in r.text
    assert "rTSS 400" in r.text


# --- Share card label ---

def test_share_card_label_follows_the_night_rule():
    day = {"start_time": "2026-11-01T06:00:00", "duration_s": 10 * 3600,
           "fade_pct": 18.0}
    night = {"start_time": "2026-11-01T18:00:00", "duration_s": 10 * 3600,
             "fade_pct": 18.0}
    assert _fade_label(day) == "FADE"
    assert _fade_label(night) == "NIGHT FADE"
    assert _fade_label({}) == "FADE"


def test_share_png_renders_for_night_run(client):
    user = _register(client)
    insert_activity(
        "night.gpx",
        {"start_time": "2026-11-01T18:00:00", "distance_km": 100.0,
         "duration_s": 10 * 3600, "elev_gain_m": 1500.0, "rtss": 500.0,
         "ngp_first_half_s_per_km": 300.0,
         "ngp_second_half_s_per_km": 360.0, "fade_start_hour": 5},
        user["id"],
    )
    act_id = get_activities_for_user(user["id"])[0]["id"]
    r = client.get(f"/activities/{act_id}/share-image.png")
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/png"
