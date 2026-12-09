"""Tests for the mobile Recent Activities table: on phones the
dashboard table used to cram six columns into ~360px, so dates
wrapped ("2026- / 11-26"), times wrapped ("0.9 / h") and the
"Elev gain" header wrapped. The table now keeps all six columns
on desktop but on phones shows only Date (short, "Nov 26"),
Distance, Time and NGP - Elev gain and rTSS drop out, and both
live on the activity detail page, one tap away on the date link.
Cells never wrap, and there is no horizontal scroll."""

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


def _seed_run(client, start_time="2026-11-26T08:00:00"):
    client.post("/register", data={"email": "alan@test.com",
                                   "password": "password123"})
    user = get_user_by_email("alan@test.com")
    insert_activity("run.gpx", {
        "start_time": start_time, "distance_km": 20.0,
        "duration_s": 7200.0, "elev_gain_m": 100.0}, user["id"])
    return user


def test_dashboard_table_has_mobile_compact_markup(client):
    _seed_run(client)
    r = client.get("/")
    assert r.status_code == 200
    assert 'class="recent-activities"' in r.text
    # Short date for phones, rendered next to the full date.
    assert '<span class="date-short">Nov 26</span>' in r.text
    # Elev gain and rTSS are the columns phones drop.
    assert '<th class="col-mobile-hide">Elev gain</th>' in r.text
    assert ('<th class="col-mobile-hide" title="Running Training Stress'
            ' Score — how hard the run was on your body">rTSS</th>') in r.text
    assert '<td class="col-mobile-hide">100.0 m</td>' in r.text


def test_mobile_css_hides_optional_columns_and_shortens_date(client):
    _seed_run(client)
    r = client.get("/")
    assert r.status_code == 200
    # Scoped to the activities table, inside the phone media query.
    assert "@media (max-width:640px)" in r.text
    assert ".recent-activities .col-mobile-hide { display:none; }" in r.text
    assert ".recent-activities .date-full { display:none; }" in r.text
    assert ".recent-activities .date-short { display:inline; }" in r.text
    # No wrapping anywhere in the mobile table, and no scroll fix.
    assert (".recent-activities th, .recent-activities td "
            "{ white-space:nowrap;") in r.text


def test_desktop_six_column_table_still_renders(client):
    _seed_run(client)
    r = client.get("/")
    assert r.status_code == 200
    # All six desktop headers, in order. NGP carries a plain-language
    # title tooltip (cleaner slice).
    for header in ("<th>Date</th>", "<th>Distance</th>", "<th>Time</th>",
                   "Elev gain",
                   ('<th title="Normalized Graded Pace — your pace if'
                    ' the course were flat">NGP</th>'), "rTSS"):
        assert header in r.text
    # Full ISO date still in the markup (desktop shows it).
    assert '<span class="date-full">2026-11-26</span>' in r.text
    # Compact values the phone columns keep.
    assert "20.0 km" in r.text
    assert "2.0 h" in r.text


def test_short_date_drops_leading_zero(client):
    _seed_run(client, start_time="2026-11-05T08:00:00")
    r = client.get("/")
    assert r.status_code == 200
    assert '<span class="date-short">Nov 5</span>' in r.text
    assert '<span class="date-full">2026-11-05</span>' in r.text


def test_empty_dashboard_has_no_activities_table(client):
    client.post("/register", data={"email": "alan@test.com",
                                   "password": "password123"})
    r = client.get("/")
    assert r.status_code == 200
    assert 'class="recent-activities"' not in r.text
    assert "No runs logged yet" in r.text
