"""Tests for the fade-first home screen + night timeline.

The dashboard leads with the fade hero (the Night fade trend
section, moved first and kept bare - mockup C, no card chrome, no
image, no watermark, no edge bar) and a night timeline right under
it: night hours (22:00-05:00) shaded, pace as an ice-blue line, drawn
from the same run's quarter NGP data. The existing cards (Next
race, Fitness, Sleep, Recent activities) stay, only re-ordered
below the hero.
"""

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.main import app
from app.metrics import latest_fade_activity, night_timeline
from test_coros_sync import _register, _user_id


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _seed_miami_like(user_id):
    """A 100-miler starting 06:00, 30:45 long, fading from 5:42 to
    6:46 per quarter - the mockup's numbers. Its second half runs
    through the night (22:00-05:00)."""
    db.insert_activity(
        "miami-100.gpx",
        {"start_time": "2026-09-27T06:00:00", "distance_km": 161.0,
         "duration_s": 110700.0, "elev_gain_m": 3000.0,
         "ngp_q1_s_per_km": 342.0, "ngp_q2_s_per_km": 350.0,
         "ngp_q3_s_per_km": 388.0, "ngp_q4_s_per_km": 406.0,
         "ngp_first_half_s_per_km": 346.0,
         "ngp_second_half_s_per_km": 397.0},
        user_id,
    )


def _seed_day_run(user_id):
    """An 8-hour run in daylight only (08:00-16:00): quarters exist,
    but no night hours are crossed."""
    db.insert_activity(
        "day-run.gpx",
        {"start_time": "2026-10-05T08:00:00", "distance_km": 60.0,
         "duration_s": 28800.0, "elev_gain_m": 500.0,
         "ngp_q1_s_per_km": 360.0, "ngp_q2_s_per_km": 365.0,
         "ngp_q3_s_per_km": 370.0, "ngp_q4_s_per_km": 375.0,
         "ngp_first_half_s_per_km": 362.5,
         "ngp_second_half_s_per_km": 372.5},
        user_id,
    )


def _hero_section(html):
    start = html.index('<section id="fade-hero"')
    return html[start:html.index("</section>", start)]


def _assert_no_card_container(section):
    """No .card container around the fade display: the old markup was
    <section class="card span-4">. The heading's card-icon SVG is
    not a card container, so match the `card` class token itself
    (with a space or closing quote after it), not the bare prefix
    `class="card`, which also matches `class="card-icon"."""
    assert 'class="card ' not in section
    assert 'class="card"' not in section


def _timeline_section(html):
    start = html.index('<section id="night-timeline"')
    return html[start:html.index("</section>", start)]


# ---------------------------------------------------------------------------
# night_timeline: the unit-level shape
# ---------------------------------------------------------------------------

def test_night_timeline_shades_the_one_night():
    tl = night_timeline({
        "start_time": "2026-09-27T06:00:00", "distance_km": 161.0,
        "duration_s": 110700.0,
        "ngp_q1_s_per_km": 342.0, "ngp_q2_s_per_km": 350.0,
        "ngp_q3_s_per_km": 388.0, "ngp_q4_s_per_km": 406.0})
    assert tl is not None
    assert tl["date"] == "2026-09-27"
    assert tl["duration_display"] == "30:45:00"
    assert tl["is_night_fade"] is True
    # One night, 22:00 to 05:00: elapsed 16h to 23h of 30.75h.
    assert len(tl["night_bands"]) == 1
    band = tl["night_bands"][0]
    assert band["label"] == "22:00 – 05:00"
    assert band["x0_pct"] == pytest.approx(16 / 30.75 * 100, abs=0.1)
    assert band["x1_pct"] == pytest.approx(23 / 30.75 * 100, abs=0.1)
    # Quarter paces, slowest last; bars rise with the fade.
    assert [q["pace"] for q in tl["quarters"]] == [
        "5:42", "5:50", "6:28", "6:46"]
    assert [q["bar_pct"] for q in tl["quarters"]] == [84, 86, 96, 100]
    assert tl["quarters"][0]["x_pct"] == 12.5
    assert tl["quarters"][3]["x_pct"] == 87.5
    # Axis carries the start, the night edges, and the finish.
    labels = [a["label"] for a in tl["axis"]]
    assert labels[0] == "06:00"
    assert "22:00" in labels and "05:00" in labels
    assert labels[-1] == "12:45"


def test_night_timeline_day_run_has_no_bands():
    tl = night_timeline({
        "start_time": "2026-10-05T08:00:00", "distance_km": 60.0,
        "duration_s": 28800.0,
        "ngp_q1_s_per_km": 360.0, "ngp_q2_s_per_km": 365.0,
        "ngp_q3_s_per_km": 370.0, "ngp_q4_s_per_km": 375.0})
    assert tl is not None
    assert tl["night_bands"] == []
    assert tl["is_night_fade"] is False
    assert [a["label"] for a in tl["axis"]] == ["08:00", "16:00"]


def test_night_timeline_none_without_quarter_data():
    assert night_timeline({
        "start_time": "2026-09-27T06:00:00", "distance_km": 161.0,
        "duration_s": 110700.0,
        "ngp_first_half_s_per_km": 346.0,
        "ngp_second_half_s_per_km": 397.0}) is None
    assert night_timeline({
        "start_time": None, "distance_km": 161.0,
        "duration_s": 110700.0,
        "ngp_q1_s_per_km": 342.0, "ngp_q2_s_per_km": 350.0,
        "ngp_q3_s_per_km": 388.0, "ngp_q4_s_per_km": 406.0}) is None


def test_latest_fade_activity_picks_the_newest_with_quarters():
    acts = [
        {"start_time": "2026-08-15T06:00:00",
         "ngp_q1_s_per_km": 300.0, "ngp_q2_s_per_km": 310.0,
         "ngp_q3_s_per_km": 320.0, "ngp_q4_s_per_km": 330.0},
        {"start_time": "2026-09-27T06:00:00",
         "ngp_first_half_s_per_km": 330.0,
         "ngp_second_half_s_per_km": 510.0},
        {"start_time": "2026-10-05T06:00:00",
         "ngp_q1_s_per_km": 340.0, "ngp_q2_s_per_km": 345.0,
         "ngp_q3_s_per_km": 350.0, "ngp_q4_s_per_km": 355.0},
    ]
    assert latest_fade_activity(acts)["start_time"] == "2026-10-05T06:00:00"
    assert latest_fade_activity(acts[1:2]) is None


# ---------------------------------------------------------------------------
# Dashboard: hero first, timeline under it, cards below
# ---------------------------------------------------------------------------

def test_hero_is_first_and_shows_correct_fade_number(client):
    _register(client)
    _seed_miami_like(_user_id(client))
    r = client.get("/")
    assert r.status_code == 200
    html = r.text
    hero = _hero_section(html)
    assert html.index("fade-hero") < html.index("Next race")
    assert hero.startswith('<section id="fade-hero"')
    _assert_no_card_container(hero)
    # (397 - 346) / 346 = 14.7%: the halves formula, unchanged.
    assert "14.7%" in hero
    assert "Second half 14.7% slower than the first half" in hero
    # Quarter bars: the mockup's paces, tallest last.
    assert "5:42" in hero and "6:46" in hero
    assert "Q1" in hero and "Q4" in hero
    assert "NGP pace by quarter" in hero


def test_timeline_renders_night_shading(client):
    _register(client)
    _seed_miami_like(_user_id(client))
    r = client.get("/")
    assert r.status_code == 200
    html = r.text
    assert html.index("night-timeline") > html.index("fade-hero")
    assert html.index("night-timeline") < html.index("Next race")
    section = _timeline_section(html)
    assert "<svg" in section
    assert "NIGHT" in section
    assert "22:00 – 05:00" in section
    assert "<rect" in section  # the shaded night band
    assert "<polyline" in section  # the ice-blue pace line
    assert "06:00" in section and "12:45" in section
    assert "The second half ran at night" in section


def test_timeline_day_run_has_line_but_no_shading(client):
    _register(client)
    _seed_day_run(_user_id(client))
    r = client.get("/")
    assert r.status_code == 200
    section = _timeline_section(r.text)
    assert "<svg" in section
    assert "<polyline" in section
    assert "NIGHT" not in section
    assert "<rect" not in section
    assert "The second half ran at night" not in section


def test_no_long_run_shows_empty_states(client):
    _register(client)
    r = client.get("/")
    assert r.status_code == 200
    hero = _hero_section(r.text)
    assert "Upload a run over 50 km or 6 hours" in hero
    section = _timeline_section(r.text)
    assert "<svg" not in section
    assert "night timeline will show here" in section


def test_existing_cards_still_below_the_hero(client):
    _register(client)
    _seed_miami_like(_user_id(client))
    r = client.get("/")
    assert r.status_code == 200
    html = r.text
    hero_pos = html.index("fade-hero")
    for heading in ("Next race", "Fitness", "Sleep", "Recent activities"):
        assert html.index(heading) > hero_pos, heading
