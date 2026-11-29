"""Tests for the dashboard cleanup slice: cards grouped into labeled
sections in a fixed order, the race-plan card no longer nested inside
the descent-load card, COROS sync dates exposed as full UTC ISO
timestamps for a local-time JS rewrite, and the stale "(coming next)"
threshold copy removed."""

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


def _section_pos(html, title):
    """Index of a section heading in the rendered dashboard."""
    return html.index(f'<h2 class="section-title">{title}</h2>')


def test_race_plan_card_is_sibling_of_descent_card(client):
    user = _register(client)
    client.post("/threshold-pace", data={"threshold_pace": "4:30"},
                follow_redirects=False)
    db.save_race_plan(user["id"], "Frozen Gnome", 50.0, 1250.0, 5, 19800)
    r = client.get("/")
    assert r.status_code == 200
    html = r.text
    assert "<h2>Race plan</h2>" in html
    assert "<h2>Descent load</h2>" in html
    race_h2 = html.index("<h2>Race plan</h2>")
    descent_h2 = html.index("<h2>Descent load</h2>")
    race_card_open = html.rindex('<div class="card">', 0, race_h2)
    # The race-plan card body has no nested divs, so the first close
    # after its heading closes the card.
    race_card_close = html.index("</div>", race_h2)
    assert race_card_close < descent_h2
    # No second card div opens inside the race-plan card.
    assert '<div class="card">' not in html[
        race_card_open + len('<div class="card">'):race_card_close]
    # The descent card is its own card, opened after the race-plan
    # card closes.
    descent_card_open = html.rindex('<div class="card">', 0, descent_h2)
    assert descent_card_open > race_card_close


def test_coros_dates_expose_full_iso_timestamp(client):
    user = _register(client)
    _save_connection(user["id"])
    db.set_coros_last_synced(user["id"], "2026-11-29T03:29:05+00:00")
    db.record_auto_sync_attempt(user["id"], "2026-11-29T04:15:00+00:00", None)
    r = client.get("/")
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
    r = client.get("/")
    assert r.status_code == 200
    assert "(coming next)" not in r.text
    assert "Set your threshold pace" in r.text
    client.post("/threshold-pace", data={"threshold_pace": "4:30"},
                follow_redirects=False)
    r = client.get("/")
    assert r.status_code == 200
    assert "(coming next)" not in r.text
    assert "Current threshold:" in r.text
    assert "Training Stress Score, fitness, fatigue and form." in r.text


def test_section_headings_render_in_order(client):
    _register(client)
    r = client.get("/")
    assert r.status_code == 200
    html = r.text
    training = _section_pos(html, "Training")
    race = _section_pos(html, "Race")
    setup = _section_pos(html, "Recovery &amp; setup")
    assert training < race < setup
    # Training cards sit between the Training and Race headings.
    assert training < html.index("<h2>Performance management</h2>") < race
    assert training < html.index("<h2>Training heatmap</h2>") < race
    assert training < html.index("<h2>Recent activities</h2>") < race
    # Race cards sit between the Race and Recovery headings.
    assert race < html.index("<h2>Race preparation</h2>") < setup
    assert race < html.index("<h2>Taper guidance</h2>") < setup
    assert race < html.index("<h2>Descent load</h2>") < setup
    # Setup cards sit after the Recovery heading.
    assert setup < html.index("<h2>Sleep</h2>")
    assert setup < html.index("<h2>COROS watch</h2>")
    assert setup < html.index("<h2>Upload a run</h2>")
    assert setup < html.index("<h2>Threshold pace</h2>")
    assert setup < html.index("<h2>Share my profile</h2>")
    # The stats row stays above every section.
    assert html.index("This week") < training


def test_dashboard_still_renders_all_cards(client):
    """The regroup moved cards; it must not have dropped any."""
    _register(client)
    r = client.get("/")
    assert r.status_code == 200
    for heading in (
        "Performance management", "Night fade trend", "Training heatmap",
        "Weekly volume", "Workload gauge", "Overtraining alerts", "Flags",
        "Recent activities", "Race preparation", "Taper guidance",
        "Race predictions", "Descent load", "Sleep", "COROS watch",
        "Upload a run", "Threshold pace", "Fuel targets",
        "Share my profile",
    ):
        assert f"<h2>{heading}</h2>" in r.text, heading