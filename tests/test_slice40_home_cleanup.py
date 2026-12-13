"""Slice 40 (Home cleanup): Home renders exactly five sections, in
the spec order - Today hero, Next race, Fitness, Sleep, Recent
activities - and nothing else. (Fade trend moved to the Race page
Dec 13; the Today hero took its slot.) The sections that used to live on Home
(heatmap + weekly volume, race prep + plan, setup) live on the pages
they belong to: Activities, Race, Settings.

Deliberately NOT removed from Home: the topbar "Upload run" link
(href="/settings#upload") is navigation chrome, not a setup section -
the upload form itself lives in Settings, and the link is how a
runner gets there from Home. The onboarding "Get started" card and
the verify-email nudge are conditional, transient elements (new or
unverified users only), not Home sections; they stay.
"""

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.db import insert_activity
from app.auth import get_user_by_email
from app.main import app


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _register(client, email="alan@test.com", password="password123"):
    client.post("/register", data={"email": email, "password": password})
    return get_user_by_email(email)


def _seed_populated(client, user):
    """A dashboard with something in every section: a race plan, a
    threshold pace, two long runs (so the fade trend shows), and a
    normal run for Recent activities."""
    client.post("/threshold-pace", data={"threshold_pace": "4:30"},
                follow_redirects=False)
    client.post("/race-date", data={"race_date": "2027-01-09"},
                follow_redirects=False)
    db.save_race_plan(user["id"], "Frozen Gnome", 50.0, 1250.0, 5, 19800)
    for day, h1, h2 in (("2026-08-15", 300.0, 390.0),
                        ("2026-09-27", 330.0, 510.0)):
        insert_activity(
            f"race-{day}.gpx",
            {"start_time": f"{day}T06:00:00", "distance_km": 161.0,
             "duration_s": 110700.0, "elev_gain_m": 3000.0,
             "ngp_first_half_s_per_km": h1,
             "ngp_second_half_s_per_km": h2},
            user["id"],
        )
    insert_activity(
        "easy.gpx",
        {"start_time": "2026-10-05T08:00:00", "distance_km": 12.0,
         "duration_s": 3600.0, "elev_gain_m": 80.0},
        user["id"],
    )


def _order(html):
    """Positions of the five Home sections, in page order."""
    return (
        html.index("today-hero"),
        html.index("Next race"),
        html.index("Fitness"),
        html.index("Sleep"),
        html.index("Recent activities"),
    )


def test_home_has_five_sections_in_spec_order(client):
    _register(client)
    r = client.get("/")
    assert r.status_code == 200
    today, nxt, fit, sleep, recent = _order(r.text)
    # Today-first home: the plan hero leads, the rest drop below it.
    assert today < nxt < fit < sleep < recent
    assert "Night fade trend" not in r.text


def test_home_sections_in_order_with_data(client):
    user = _register(client)
    _seed_populated(client, user)
    r = client.get("/")
    assert r.status_code == 200
    html = r.text
    # Every section actually renders its content, not just its heading.
    assert "Frozen Gnome" in html
    assert "CTL" in html
    assert "night fade 30.0%" not in html
    assert "No sleep data yet" in html
    assert "Recent activities" in html
    today, nxt, fit, sleep, recent = _order(html)
    assert today < nxt < fit < sleep < recent


def test_home_has_no_moved_sections(client):
    _register(client)
    r = client.get("/")
    assert r.status_code == 200
    html = r.text
    for heading in (
        # Activities page.
        "Training heatmap", "Weekly volume", "7-day rolling",
        # Race page.
        "Race preparation", "Taper guidance", "Race predictions",
        "Descent load",
        # Settings page (headings, not the topbar link below).
        "COROS watch", "<h2>Upload a run</h2>", "Threshold pace",
        "Fuel targets", "Share my profile",
        # Old dashboard sections, folded into Fitness status.
        "Workload gauge", "Overtraining alerts",
    ):
        assert heading not in html, heading
    # The topbar Upload run link is navigation to Settings, not a
    # setup section on Home, so it stays.
    assert 'href="/settings#upload"' in html


def test_relocated_sections_live_on_their_pages(client):
    _register(client)
    r = client.get("/activities")
    assert r.status_code == 200
    for heading in ("Training heatmap", "Weekly volume", "7-day rolling"):
        assert heading in r.text, heading
    r = client.get("/race-plan")
    assert r.status_code == 200
    for heading in ("Race preparation", "Taper guidance",
                    "Race predictions", "Descent load",
                    "Night fade trend"):
        assert heading in r.text, heading
    r = client.get("/settings")
    assert r.status_code == 200
    for heading in ("COROS watch", "Upload a run", "Threshold pace",
                    "Fuel targets", "Share my profile"):
        assert heading in r.text, heading
