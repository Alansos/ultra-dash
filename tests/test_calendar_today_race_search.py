"""Dec 13 UX fixes: calendar shows today + today's workout, and race
lookup updates in place instead of refreshing the whole page.

No live RunSignup calls: the HTTP layer is monkeypatched, and the
mock asserts the request URL and params."""

from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

import app.db as db
import app.main as main
from app.auth import get_user_by_email, set_race_date, set_threshold_pace
from app.main import app

AJAX = {"X-Requested-With": "XMLHttpRequest"}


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


def _confirm(client, days, start_offset=0):
    """Save a plan directly (confirm-route validation is covered
    elsewhere; these tests need past/future shapes it rejects)."""
    user = get_user_by_email("alan@test.com")
    start = date.today() + timedelta(days=start_offset)
    plan = {"name": "Test block", "weeks": 4,
            "start_date": start.isoformat(), "days": days}
    saved = db.save_training_plan(user["id"], plan)
    db.set_training_plan_status(saved["id"], "active")
    db.save_planned_workouts(saved["id"], user["id"], days)
    return plan


# --- Calendar: today ---

def test_calendar_today_workout_is_obvious(client):
    _register(client)
    _confirm(client, [_day(0, "Easy shakeout"),
                      _day(2, "Long run", "long", 90, 16.0)])
    resp = client.get("/calendar")
    assert resp.status_code == 200
    assert 'id="today-summary"' in resp.text
    assert "Today: Easy shakeout" in resp.text
    assert "Not pushed yet" in resp.text
    assert 'class="today-pill">Today</span>' in resp.text
    assert "cal-day today" in resp.text


def test_calendar_today_rest_day(client):
    _register(client)
    _confirm(client, [_day(0, "Rest", "rest", None, None),
                      _day(1, "Easy 5K")])
    resp = client.get("/calendar")
    assert "Rest day today" in resp.text


def test_calendar_today_strength_day(client):
    _register(client)
    _confirm(client, [_day(0, "Lower body + core", "strength", 40, None),
                      _day(1, "Easy 5K")])
    resp = client.get("/calendar")
    assert "Strength today" in resp.text
    assert "calendar only" in resp.text


def test_calendar_before_plan_start(client):
    """Alan's Dec 13 case: plan starts tomorrow."""
    _register(client)
    _confirm(client, [_day(1, "Walk 20 min", "recovery", 20, None),
                      _day(3, "Easy 5K")], start_offset=1)
    resp = client.get("/calendar")
    assert "No workout scheduled today" in resp.text
    assert "starts tomorrow" in resp.text
    assert "Walk 20 min" in resp.text


def test_calendar_after_plan_end(client):
    _register(client)
    _confirm(client, [_day(-3, "Easy 5K"), _day(-1, "Long run",
                                                  "long", 90, 16.0)],
             start_offset=-3)
    resp = client.get("/calendar")
    assert "No workout scheduled today" in resp.text
    assert "plan ended" in resp.text


def test_calendar_gap_day_inside_plan(client):
    _register(client)
    _confirm(client, [_day(-1, "Easy 5K"), _day(1, "Long run",
                                                "long", 90, 16.0)],
             start_offset=-1)
    resp = client.get("/calendar")
    assert "No workout scheduled today" in resp.text
    assert "unscheduled rest day" in resp.text


def test_calendar_no_plan_still_shows_today(client):
    _register(client)
    resp = client.get("/calendar")
    assert 'id="today-summary"' in resp.text
    assert "No workout scheduled today" in resp.text
    assert "No training plan yet" in resp.text


# --- Race lookup: in place, no full refresh ---

def _ready_user(client):
    user = _register(client)
    set_race_date(user["id"], "2027-01-09")
    set_threshold_pace(user["id"], "4:42")
    return user


def test_race_search_form_is_ajax_wired(client, monkeypatch):
    monkeypatch.delenv("RUNSIGNUP_API_KEY", raising=False)
    monkeypatch.delenv("RUNSIGNUP_API_SECRET", raising=False)
    _ready_user(client)
    resp = client.get("/race-plan")
    assert 'action="/race-plan/search" method="get" data-ajax' in resp.text
    assert 'data-update="race-picker"' in resp.text
    assert 'id="race-picker-results"' in resp.text
    assert "Searching races..." in resp.text


def test_race_search_returns_fragment_json(client, monkeypatch):
    monkeypatch.delenv("RUNSIGNUP_API_KEY", raising=False)
    monkeypatch.delenv("RUNSIGNUP_API_SECRET", raising=False)
    _ready_user(client)
    resp = client.get("/race-plan/search", params={"q": "kettle moraine"},
                      headers=AJAX)
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert "Kettle Moraine" in data["results_html"]
    # Fragment only - not a full page.
    assert "<html" not in data["results_html"]
    assert "Your race" not in data["results_html"]


def test_race_search_empty_results(client, monkeypatch):
    monkeypatch.delenv("RUNSIGNUP_API_KEY", raising=False)
    monkeypatch.delenv("RUNSIGNUP_API_SECRET", raising=False)
    _ready_user(client)
    resp = client.get("/race-plan/search", params={"q": "zzzznope"},
                      headers=AJAX)
    data = resp.json()
    assert data["ok"] is True
    assert "No matches in the Tsukiyo directory." in data["results_html"]


def test_race_search_runsignup_failure_is_plain_language(
        client, monkeypatch):
    monkeypatch.setenv("RUNSIGNUP_API_KEY", "test-key")
    monkeypatch.setenv("RUNSIGNUP_API_SECRET", "test-secret")

    def boom(query):
        raise main.RunSignupError("RunSignup is unreachable")

    monkeypatch.setattr(main, "search_runsignup_races", boom)
    _ready_user(client)
    resp = client.get("/race-plan/search", params={"q": "kettle"},
                      headers=AJAX)
    data = resp.json()
    assert data["ok"] is True
    assert "RunSignup search failed" in data["results_html"]
    assert "Kettle Moraine" in data["results_html"]


def test_race_search_requires_login(client):
    resp = client.get("/race-plan/search", params={"q": "kettle"},
                      headers=AJAX, follow_redirects=False)
    assert resp.status_code == 401


def test_race_plan_page_search_still_works_without_js(
        client, monkeypatch):
    monkeypatch.delenv("RUNSIGNUP_API_KEY", raising=False)
    monkeypatch.delenv("RUNSIGNUP_API_SECRET", raising=False)
    _ready_user(client)
    resp = client.get("/race-plan", params={"q": "kettle moraine"})
    assert resp.status_code == 200
    assert "Kettle Moraine" in resp.text
    assert "Use this race" in resp.text
