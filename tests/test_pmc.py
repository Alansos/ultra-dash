"""Tests for the Performance Management Chart (TrainingPeaks slice 10)."""

from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.main import app
from app.metrics import pmc

BASE = date(2026, 9, 1)


def _acts(n_days, tss, start=BASE):
    """One activity per day at `tss` rTSS, starting on `start`."""
    return [
        {"start_time": (start + timedelta(days=i)).isoformat() + "T10:00:00",
         "rtss": tss}
        for i in range(n_days)
    ]


def _steady_gpx():
    """One hour at a steady 5:00/km: 61 points, one per minute."""
    pts = "".join(
        f'<trkpt lat="{41.7 + i * 0.001796:.6f}" lon="-88.3">'
        f"<ele>200</ele><time>2026-11-01T10:{i:02d}:00Z</time></trkpt>"
        if i < 60 else
        f'<trkpt lat="{41.7 + i * 0.001796:.6f}" lon="-88.3">'
        f"<ele>200</ele><time>2026-11-01T11:00:00Z</time></trkpt>"
        for i in range(61)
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


def test_pmc_constant_load_converges():
    result = pmc(_acts(200, 100), today=BASE + timedelta(days=199))
    assert result is not None
    assert result["ctl"] == pytest.approx(99.2, abs=1)
    assert result["atl"] == pytest.approx(100, abs=1)
    assert abs(result["tsb"]) < 1


def test_pmc_rest_week_raises_form():
    acts = _acts(60, 100) + _acts(7, 0, start=BASE + timedelta(days=60))
    result = pmc(acts, today=BASE + timedelta(days=66))
    assert result is not None
    assert result["tsb"] > 0  # fatigue falls faster than fitness on rest
    assert result["atl"] < result["ctl"]


def test_pmc_none_without_rtss():
    assert pmc([]) is None
    assert pmc([{"start_time": "2026-11-01T10:00:00", "rtss": None}]) is None


def test_pmc_single_activity():
    result = pmc([{"start_time": "2026-11-01T10:00:00", "rtss": 100}],
                 today=date(2026, 11, 1))
    assert result is not None
    assert result["ctl"] == pytest.approx(100 / 42, abs=0.1)
    assert result["atl"] == pytest.approx(100 / 7, abs=0.1)
    assert result["tsb"] < 0  # one hard day: fatigue above fitness


def test_pmc_series_capped_at_90_days():
    result = pmc(_acts(200, 100), today=BASE + timedelta(days=199))
    assert len(result["series"]) == 90
    assert result["series"][-1]["date"] == (BASE + timedelta(days=199)).isoformat()


def test_dashboard_shows_pmc_after_upload(client):
    _register(client)
    client.post("/threshold-pace", data={"threshold_pace": "5:00"})
    r = client.post(
        "/upload",
        files={"file": ("steady.gpx", _steady_gpx(), "application/gpx+xml")},
        follow_redirects=False,
    )
    assert r.status_code == 303
    r = client.get("/")
    assert r.status_code == 200
    assert "Performance management" in r.text
    assert "CTL &middot; Fitness" in r.text


def test_dashboard_shows_pmc_prompt_without_data(client):
    _register(client)
    r = client.get("/")
    assert "about 6 weeks of training" in r.text