"""Tests for the mobile Fitness / PMC chart fix: on a phone the 90
daily CTL/ATL points smoosh into a blob of overlapping markers with
crowded angled x-axis labels. On small screens the chart hides the
point markers and thins the x-axis ticks; desktop keeps the dots
and the full 90-point series."""

import json
import re
from datetime import date, timedelta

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


def _seed_100_days(user_id):
    """One run a day at 100 rTSS for the last 100 days, so the PMC
    series is capped at the full 90 daily points."""
    for i in range(100):
        day = date.today() - timedelta(days=99 - i)
        insert_activity(
            f"run-{i}.gpx",
            {"start_time": f"{day}T08:00:00", "distance_km": 10.0,
             "duration_s": 3600.0, "elev_gain_m": 50.0, "rtss": 100.0},
            user_id,
        )


def _dashboard_html(client):
    user = _register(client)
    _seed_100_days(user["id"])
    r = client.get("/")
    assert r.status_code == 200
    assert "Performance management" in r.text
    return r.text


def test_mobile_chart_hides_point_markers(client):
    # The mobile branch is a matchMedia check; markers are off (0)
    # on small screens and stay on (3) on desktop.
    text = _dashboard_html(client)
    assert "window.matchMedia('(max-width: 640px)')" in text
    assert "pointRadius: isMobileChart ? 0 : 3" in text
    # Hover still shows a marker so tapping a point on the phone
    # still reveals its values.
    assert "pointHoverRadius: isMobileChart ? 4 : 3" in text


def test_mobile_chart_thins_x_axis_labels(client):
    text = _dashboard_html(client)
    assert "maxTicksLimit: isMobileChart ? 4 : 8" in text
    assert "maxRotation: isMobileChart ? 0 : 50" in text


def test_mobile_chart_config_only_in_pmc_chart(client):
    # The mobile branch belongs to the Fitness chart only; the HRV
    # and fade charts are untouched.
    text = _dashboard_html(client)
    assert text.count("isMobileChart") == 7
    pmc_block = text.index("if (pmcSeries.length)")
    assert "isMobileChart" not in text[:pmc_block]


def test_desktop_still_gets_full_90_point_series(client):
    # The server still passes the whole series to the template; the
    # mobile fix only changes how it is drawn, never the data.
    text = _dashboard_html(client)
    match = re.search(r"const pmcSeries = (\[.*?\]);", text, re.DOTALL)
    assert match is not None
    series = json.loads(match.group(1))
    assert len(series) == 90
    for point in series:
        assert set(point) == {"date", "ctl", "atl", "tsb"}
