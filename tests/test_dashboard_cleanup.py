"""Tests for the Tsukiyo makeover: Home is five blocks (Next race,
Fitness, Sleep, Recent activities, led by the Today hero) and every other
card lives on the page it belongs to - volume on Activities, race
prep/taper/predictions/descent on Race, COROS/upload/threshold/fuel/
share on Settings. The race-plan card is a sibling of the descent
card on the Race page, and COROS sync dates still expose full UTC
ISO timestamps for a local-time JS rewrite."""

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.auth import get_user_by_email
from app.main import app
from test_coros_sync import _save_connection


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _register(client, email="alan@test.com", password="password123"):
    client.post("/register", data={"email": email, "password": password})
    return get_user_by_email(email)


def test_race_plan_card_is_sibling_of_descent_card(client):
    user = _register(client)
    client.post("/threshold-pace", data={"threshold_pace": "4:30"},
                follow_redirects=False)
    client.post("/race-date", data={"race_date": "2027-01-09"},
                follow_redirects=False)
    db.save_race_plan(user["id"], "Frozen Gnome", 50.0, 1250.0, 5, 19800)
    r = client.get("/race-plan")
    assert r.status_code == 200
    html = r.text
    assert "<h2>Frozen Gnome — 50.0 km, 1250.0 m vert</h2>" in html
    assert "<h2>Descent load</h2>" in html
    plan_h2 = html.index("<h2>Frozen Gnome — 50.0 km, 1250.0 m vert</h2>")
    descent_h2 = html.index("<h2>Descent load</h2>")
    # On the Race page the descent card sits above the plan card;
    # they must be siblings, not nested.
    descent_card_open = html.rindex('<div class="card">', 0, descent_h2)
    # The descent card body has no nested divs, so the first close
    # after its heading closes the card.
    descent_card_close = html.index("</div>", descent_h2)
    assert descent_card_close < plan_h2
    # No second card div opens inside the descent card.
    assert '<div class="card">' not in html[
        descent_card_open + len('<div class="card">'):descent_card_close]
    # The plan card is its own card, opened after the descent card
    # closes.
    plan_card_open = html.rindex('<div class="card">', 0, plan_h2)
    assert plan_card_open > descent_card_close


def test_coros_dates_expose_full_iso_timestamp(client):
    user = _register(client)
    _save_connection(user["id"])
    db.set_coros_last_synced(user["id"], "2026-11-29T03:29:05+00:00")
    db.record_auto_sync_attempt(user["id"], "2026-11-29T04:15:00+00:00", None)
    r = client.get("/settings")
    assert r.status_code == 200
    html = r.text
    # Both dates expose the full UTC ISO timestamp for the JS rewrite.
    assert html.count('class="local-date"') == 2
    assert 'data-utc="2026-11-29T03:29:05+00:00"' in html
    assert 'data-utc="2026-11-29T04:15:00+00:00"' in html
    # The JS converter is on the page.
    assert "querySelectorAll('.local-date')" in html
    # The plain UTC date is no longer rendered bare next to the label;
    # the server-rendered date only survives inside the span fallback.
    assert "Last sync: 2026-11-29" not in html
    assert "last run 2026-11-29" not in html


def test_threshold_copy_has_no_coming_next(client):
    _register(client)
    r = client.get("/settings")
    assert r.status_code == 200
    assert "(coming next)" not in r.text
    assert "Set your threshold pace" in r.text
    client.post("/threshold-pace", data={"threshold_pace": "4:30"},
                follow_redirects=False)
    r = client.get("/settings")
    assert r.status_code == 200
    assert "(coming next)" not in r.text
    assert "Current threshold:" in r.text
    assert "Training Stress Score, fitness, fatigue and form." in r.text


def test_home_has_five_blocks_in_order(client):
    _register(client)
    r = client.get("/")
    assert r.status_code == 200
    html = r.text
    fade = html.index("today-hero")
    nxt = html.index("Next race")
    fit = html.index("Fitness")
    sleep = html.index("Sleep")
    recent = html.index("Recent activities")
    # Today-first home: the plan hero leads, the rest drop below it.
    assert fade < nxt < fit < sleep < recent
    assert "Night fade trend" not in html
    # The moved cards are gone from Home.
    for heading in (
        "Training heatmap", "Weekly volume", "Workload gauge",
        "Overtraining alerts", "Race preparation", "Taper guidance",
        "Race predictions", "Descent load", "COROS watch",
        '<h2>Upload a run</h2>', "Threshold pace", "Fuel targets",
        "Share my profile",
    ):
        assert heading not in html, heading


def test_moved_cards_live_on_their_pages(client):
    _register(client)
    r = client.get("/activities")
    assert r.status_code == 200
    for heading in ("Training heatmap", "Weekly volume", "7-day rolling"):
        assert heading in r.text, heading
    assert "This week" in r.text
    r = client.get("/race-plan")
    assert r.status_code == 200
    for heading in ("Race preparation", "Taper guidance",
                    "Race predictions", "Descent load"):
        assert heading in r.text, heading
    r = client.get("/settings")
    assert r.status_code == 200
    for heading in ("COROS watch", "Upload a run", "Threshold pace",
                    "Fuel targets", "Share my profile"):
        assert heading in r.text, heading


def test_home_still_renders_all_cards_somewhere(client):
    """The regroup moved cards; it must not have dropped any."""
    _register(client)
    pages = {
        "/": ("Fitness", "Sleep", "Recent activities"),
        "/activities": ("Training heatmap", "Weekly volume"),
        "/race-plan": ("Race preparation", "Taper guidance",
                       "Race predictions", "Descent load",
                       "Night fade trend"),
        "/settings": ("COROS watch", "Upload a run", "Threshold pace",
                      "Fuel targets", "Share my profile"),
    }
    for path, headings in pages.items():
        r = client.get(path)
        assert r.status_code == 200
        for heading in headings:
            assert heading in r.text, f"{heading} missing from {path}"
    # Workload alerts and flags fold into the Fitness status line.
    r = client.get("/")
    assert "Workload looks steady" in r.text
