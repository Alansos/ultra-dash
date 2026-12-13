"""Tests for the Fitness / PMC chart marker fix: 90 daily CTL/ATL
points with a marker on every point read as a crowded blob of dots
on any screen (Alan, Dec 13). Lines are clean everywhere - no
per-point markers, hover/tap still shows exact daily values - and
small screens thin the x-axis ticks. Full 90-point series kept."""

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


def test_chart_hides_point_markers_everywhere(client):
    # No per-point dots on desktop or phone; hover/tap marker stays
    # so exact daily CTL/ATL values are still one tap away.
    text = _dashboard_html(client)
    assert "window.matchMedia('(max-width: 640px)')" in text
    assert text.count("pointRadius: 0, pointHoverRadius: 4") >= 2
    assert "pointRadius: isMobileChart" not in text
    assert "interaction: { mode: 'index', intersect: false }" in text


def test_mobile_chart_thins_x_axis_labels(client):
    text = _dashboard_html(client)
    assert "maxTicksLimit: isMobileChart ? 4 : 8" in text
    assert "maxRotation: isMobileChart ? 0 : 50" in text


def test_mobile_chart_config_only_in_pmc_chart(client):
    # The mobile x-axis branch belongs to the Fitness chart only.
    text = _dashboard_html(client)
    assert text.count("isMobileChart") == 3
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
