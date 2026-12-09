"""Tests for the /activities page mobile fix: the All activities table
used to cram seven columns into a phone screen, so dates wrapped
("2026- / 12-04"), times wrapped ("1.8 / h") and Elev gain was cut off
at the right edge. The table now reuses the dashboard's mobile rules
(class "recent-activities"): on phones only Date (short, "Dec 4"),
Distance, Time and NGP show - Pace, rTSS and Elev gain drop out, and
all three live on the activity detail page, one tap away on the date
link. The 7-day rolling line chart had the same smooshed-dots problem
as the dashboard PMC chart, so on phones its markers are hidden and
its x-axis labels are thinned to 4, flat. Desktop keeps all seven
columns, full ISO dates, markers and 8 ticks."""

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


def _seed_run(client, start_time="2026-12-04T08:00:00"):
    client.post("/register", data={"email": "alan@test.com",
                                   "password": "password123"})
    user = get_user_by_email("alan@test.com")
    insert_activity("run.gpx", {
        "start_time": start_time, "distance_km": 20.0,
        "duration_s": 7200.0, "elev_gain_m": 100.0}, user["id"])
    return user


def test_activities_table_has_mobile_compact_markup(client):
    _seed_run(client)
    r = client.get("/activities")
    assert r.status_code == 200
    assert 'class="recent-activities"' in r.text
    # Short date for phones, rendered next to the full date.
    assert '<span class="date-short">Dec 4</span>' in r.text
    assert '<span class="date-full">2026-12-04</span>' in r.text
    # Pace, rTSS and Elev gain are the columns phones drop.
    assert '<th class="col-mobile-hide">Pace</th>' in r.text
    assert ('<th class="col-mobile-hide" title="Running Training Stress'
            ' Score — how hard the run was on your body">rTSS</th>') in r.text
    assert '<th class="col-mobile-hide">Elev gain</th>' in r.text
    assert r.text.count('<th class="col-mobile-hide') == 3
    assert r.text.count('<td class="col-mobile-hide">') == 3
    assert '<td class="col-mobile-hide">100.0 m</td>' in r.text


def test_activities_short_date_drops_leading_zero(client):
    _seed_run(client, start_time="2026-12-04T08:00:00")
    r = client.get("/activities")
    assert r.status_code == 200
    # Day "04" renders as "4", not "04".
    assert '<span class="date-short">Dec 4</span>' in r.text
    assert '<span class="date-full">2026-12-04</span>' in r.text


def test_activities_desktop_seven_column_table_still_renders(client):
    _seed_run(client)
    r = client.get("/activities")
    assert r.status_code == 200
    # All seven desktop headers, in order. NGP and rTSS carry a
    # plain-language title tooltip (cleaner slice).
    ngp_th = ('<th title="Normalized Graded Pace — your pace if the'
              ' course were flat">NGP</th>')
    rtss_th = ('<th class="col-mobile-hide" title="Running Training'
               ' Stress Score — how hard the run was on your body">'
               'rTSS</th>')
    for header in ("<th>Date</th>", "<th>Distance</th>", "<th>Time</th>",
                   '<th class="col-mobile-hide">Pace</th>', ngp_th,
                   rtss_th,
                   '<th class="col-mobile-hide">Elev gain</th>'):
        assert header in r.text
    assert r.text.index("<th>Date</th>") < r.text.index("<th>Distance</th>")
    assert (r.text.index("<th>Distance</th>")
            < r.text.index('<th class="col-mobile-hide">Pace</th>'))
    assert (r.text.index('<th class="col-mobile-hide">Pace</th>')
            < r.text.index(ngp_th))
    assert (r.text.index(ngp_th)
            < r.text.index('<th class="col-mobile-hide">Elev gain</th>'))
    # Full ISO date still in the markup (desktop shows it).
    assert '<span class="date-full">2026-12-04</span>' in r.text
    # Compact values the phone columns keep.
    assert "20.0 km" in r.text
    assert "2.0 h" in r.text


def test_rolling_chart_mobile_and_desktop_config(client):
    _seed_run(client)
    r = client.get("/activities")
    assert r.status_code == 200
    # Mobile flag mirrors the dashboard PMC chart.
    assert ("var isMobileChart = window.matchMedia('(max-width: 640px)')"
            ".matches;") in r.text
    # Rolling dataset: no markers on phones, dots on desktop, hover
    # still shows values on phones. Line style unchanged.
    assert "pointRadius: isMobileChart ? 0 : 3" in r.text
    assert "pointHoverRadius: isMobileChart ? 4 : 3" in r.text
    assert "borderColor: '#A8C7FA', tension: 0.2" in r.text
    # Rolling x-axis: 4 flat ticks on phones, 8 angled on desktop.
    assert "maxTicksLimit: isMobileChart ? 4 : 8" in r.text
    assert "maxRotation: isMobileChart ? 0 : 50" in r.text
    # No sampling: the full rolling series still flows to the chart.
    assert "labels: rolling.map(r => r.date)" in r.text
    assert "data: rolling.map(r => r.km_7day)" in r.text


def test_activities_empty_state_still_renders(client):
    client.post("/register", data={"email": "alan@test.com",
                                   "password": "password123"})
    r = client.get("/activities")
    assert r.status_code == 200
    assert "No runs uploaded yet." in r.text
    assert 'class="recent-activities"' not in r.text
