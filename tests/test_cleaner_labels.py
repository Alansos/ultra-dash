"""Tests for the cleaner slice: plain-language labels/tooltips and the
fade trend card's plain-language copy (the card itself moved to
the Race page Dec 13 when fade was demoted from the Home hero).

Adyn's Dec 2 feedback was that normal runners do not understand
NGP/rTSS. Every jargon metric now carries a one-line plain-language
meaning, on the dashboard and on the activities pages.
"""

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.main import app
from test_coros_sync import _register, _user_id
from test_night_fade import _gpx_100k
from test_pmc import _steady_gpx


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _seed_long_runs(user_id):
    for day, h1, h2 in (("2026-08-15", 300.0, 390.0),
                        ("2026-09-27", 330.0, 510.0)):
        db.insert_activity(
            f"race-{day}.gpx",
            {"start_time": f"{day}T06:00:00", "distance_km": 161.0,
             "duration_s": 110700.0, "elev_gain_m": 3000.0,
             "ngp_first_half_s_per_km": h1,
             "ngp_second_half_s_per_km": h2},
            user_id,
        )


def _fade_section(html):
    """The fade trend card block on the Race page (demoted from the
    Home hero Dec 13), anchored on its opening tag."""
    start = html.index('<div class="card" id="fade-trend">')
    end = html.index('id="night-timeline"', start)
    return html[start:end]


# ---------------------------------------------------------------------------
# Fade trend card on the Race page
# ---------------------------------------------------------------------------

def test_race_page_fade_card_plain_language(client):
    _register(client)
    from app.auth import get_user_by_email
    user_id = get_user_by_email("alan@test.com")["id"]
    _seed_long_runs(user_id)
    r = client.get("/race-plan")
    assert r.status_code == 200
    section = _fade_section(r.text)
    assert section.startswith('<div class="card" id="fade-trend">')
    assert "watermark" not in section.lower()
    assert "fadeChart" in section
    # Supporting-card number, not the old 56px hero number.
    assert "font-size:34px" in section
    assert "font-size:56px" not in section
    # Plain-language meaning of the number, last long run first.
    assert "Second half 54.5% slower than the first half" in r.text
    assert ("title=\"Fade - how much slower your second half was"
            " than your first half\"") in r.text


def test_race_page_fade_negative_reads_faster(client):
    _register(client)
    from app.auth import get_user_by_email
    user_id = get_user_by_email("alan@test.com")["id"]
    db.insert_activity(
        "race.gpx",
        {"start_time": "2026-09-27T06:00:00", "distance_km": 161.0,
         "duration_s": 110700.0, "elev_gain_m": 3000.0,
         "ngp_first_half_s_per_km": 400.0,
         "ngp_second_half_s_per_km": 360.0},
        user_id,
    )
    r = client.get("/race-plan")
    assert r.status_code == 200
    assert "Second half 10.0% faster than the first half" in r.text


def test_race_page_fade_card_empty_state(client):
    _register(client)
    r = client.get("/race-plan")
    assert r.status_code == 200
    section = _fade_section(r.text)
    assert section.startswith('<div class="card" id="fade-trend">')
    assert "Upload a run over 50 km or 6 hours" in r.text


# ---------------------------------------------------------------------------
# Plain-language labels
# ---------------------------------------------------------------------------

def test_dashboard_fitness_plain_language(client):
    _register(client)
    client.post("/threshold-pace", data={"threshold_pace": "5:00"})
    r = client.post(
        "/upload",
        files={"file": ("steady.gpx", _steady_gpx(),
                        "application/gpx+xml")},
        follow_redirects=False,
    )
    assert r.status_code == 303
    r = client.get("/")
    assert r.status_code == 200
    assert "CTL is your long-term fitness" in r.text
    assert "above zero means fresh, below zero means tired" in r.text
    assert 'title="Chronic Training Load' in r.text
    assert 'title="Acute Training Load' in r.text
    assert 'title="Training Stress Balance' in r.text


def test_dashboard_recent_activities_ngp_rtss_titles(client):
    _register(client)
    client.post(
        "/upload",
        files={"file": ("steady.gpx", _steady_gpx(),
                        "application/gpx+xml")},
        follow_redirects=False,
    )
    r = client.get("/")
    assert r.status_code == 200
    assert ('title="Normalized Graded Pace — your pace if the course'
            ' were flat"') in r.text
    assert ('title="Running Training Stress Score — how hard the run'
            ' was on your body"') in r.text
    # The existing plain-language line under the table still renders.
    assert "your flat-ground pace" in r.text


def test_activities_page_ngp_rtss_titles(client):
    _register(client)
    client.post(
        "/upload",
        files={"file": ("steady.gpx", _steady_gpx(),
                        "application/gpx+xml")},
        follow_redirects=False,
    )
    r = client.get("/activities")
    assert r.status_code == 200
    assert ('title="Normalized Graded Pace — your pace if the course'
            ' were flat"') in r.text
    assert ('title="Running Training Stress Score — how hard the run'
            ' was on your body"') in r.text


def test_activity_detail_fade_plain_language(client):
    _register(client)
    client.post(
        "/upload",
        files={"file": ("race.gpx", _gpx_100k([300, 300, 360, 420]),
                        "application/gpx+xml")},
        follow_redirects=False,
    )
    act_id = db.get_all_activities()[0]["id"]
    r = client.get(f"/activities/{act_id}")
    assert r.status_code == 200
    # The [300, 300, 360, 420] quarters grade-adjust to a 28.9% fade.
    assert "your second half was 28.9% slower than your first half" in r.text
    assert ('title="Normalized Graded Pace — your pace if the course'
            ' were flat"') in r.text
