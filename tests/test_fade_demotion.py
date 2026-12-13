"""Dec 13 fade demotion: plan and fuel lead, fade is supporting
evidence. Alan's reasoning: a shrinking fade percentage can just
mean a fitter runner, and elites do not need an app to tell them
they slow down late in a race.

Home leads with today's workout from the active plan (or rest, or
the no-plan state pointing at import / AI plan). The Night fade
trend and night timeline live on the Race page. The landing page
leads with plan-to-watch and fuel; the fade section sits below
them with its Miami numbers unchanged.
"""

from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.auth import get_user_by_email
from app.main import app


@pytest.fixture
def client(tmp_path):
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _register(client, email="alan@test.com"):
    client.post("/register",
                data={"email": email, "password": "password123"})
    return get_user_by_email(email)


def _day(offset, name, kind="easy", minutes=30, km=5.0):
    start = date.today()
    return {"date": (start + timedelta(days=offset)).isoformat(),
            "name": name, "kind": kind, "sport": "run",
            "duration_min": minutes, "distance_km": km,
            "steps": ([{"type": "run", "duration_min": minutes,
                        "distance_km": km, "target": None,
                        "repeats": None}] if kind != "rest" else [])}


def _save_plan(user, days, start_offset=0):
    start = date.today() + timedelta(days=start_offset)
    plan = {"name": "Test block", "weeks": 4,
            "start_date": start.isoformat(), "days": days}
    saved = db.save_training_plan(user["id"], plan)
    db.set_training_plan_status(saved["id"], "active")
    db.save_planned_workouts(saved["id"], user["id"], days)


def _hero(html):
    start = html.index('<section id="today-hero"')
    return html[start:html.index("</section>", start)]


# --- Home slot states -------------------------------------------------------

def test_home_hero_shows_todays_workout(client):
    user = _register(client)
    _save_plan(user, [_day(0, "Easy shakeout"),
                      _day(2, "Long run", "long", 90, 16.0)])
    r = client.get("/")
    assert r.status_code == 200
    hero = _hero(r.text)
    assert "Today: Easy shakeout" in hero
    assert "Not pushed yet" in hero
    assert 'href="/calendar"' in hero
    assert r.text.index("today-hero") < r.text.index("Next race")


def test_home_hero_rest_day_names_next_workout(client):
    user = _register(client)
    _save_plan(user, [_day(0, "Rest", "rest", None, None),
                      _day(1, "Tempo Tuesday", "tempo", 45, 8.0)])
    r = client.get("/")
    assert r.status_code == 200
    hero = _hero(r.text)
    assert "Rest day today" in hero
    assert "Next workout:" in hero
    assert "Tempo Tuesday" in hero


def test_home_hero_before_plan_start(client):
    user = _register(client)
    _save_plan(user, [_day(1, "Walk 20 min", "recovery", 20, None)],
               start_offset=1)
    r = client.get("/")
    assert r.status_code == 200
    hero = _hero(r.text)
    assert "No workout scheduled today" in hero
    assert "starts tomorrow" in hero
    assert "Walk 20 min" in hero


def test_home_hero_no_plan_points_at_import_and_ai(client):
    _register(client)
    r = client.get("/")
    assert r.status_code == 200
    hero = _hero(r.text)
    assert "No workout scheduled today" in hero
    assert 'href="/plan/import"' in hero
    assert 'href="/plan"' in hero
    assert "Import a coach plan" in hero
    assert "Build me an AI plan" in hero


def test_home_has_no_fade_hero_or_timeline(client):
    _register(client)
    r = client.get("/")
    assert "fade-hero" not in r.text
    assert "Night fade trend" not in r.text
    assert "night-timeline" not in r.text
    assert "fadeChart" not in r.text


# --- Race page: fade as supporting card ------------------------------------

def test_race_page_fade_card_below_plan_cards(client):
    _register(client)
    r = client.get("/race-plan")
    assert r.status_code == 200
    assert 'id="fade-trend"' in r.text
    assert "supporting diagnostic" in r.text
    # Below the plan machinery, not leading the page.
    assert r.text.index("Descent load") < r.text.index("fade-trend")


# --- Landing: plan + fuel lead, fade below ---------------------------------

def test_landing_hero_leads_with_plan_and_fuel(client):
    r = client.get("/")
    assert r.status_code == 200
    html = r.text
    assert "Your plan, on your watch." in html
    assert "push it to your COROS watch" in html
    assert "score your fuel against your targets" in html
    assert 'href="#plan"' in html
    assert "See the fade" not in html
    assert "The fade is the race." not in html


def test_landing_section_order_plan_fuel_then_fade(client):
    r = client.get("/")
    html = r.text
    assert html.index('id="plan"') < html.index('id="fuel"')
    assert html.index('id="fuel"') < html.index('id="fade"')
    # Fade numbers stay accurate wherever they remain.
    assert "12.7%" in html
    assert "Miami 100" in html
    assert "second half vs first, grade-adjusted" in html
    for q in ("Q1", "Q2", "Q3", "Q4"):
        assert q in html
    # Mobile stacking for the fade grid is intact.
    assert 'class="fade-grid"' in html
    assert "@media (max-width:640px)" in html
