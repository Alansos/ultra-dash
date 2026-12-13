"""Push feedback: a COROS push must never look like it did nothing.

Adyn's Dec 12 report: press Push plan to COROS, no visible change.
The push is sequential COROS calls (two per day) with no loading
state, the summary rendered as small muted text, and any unexpected
exception ended in a bare error page. These tests pin every outcome
to a visible message and the slow-submit feedback on the buttons.
No live COROS calls: the push functions are monkeypatched.
"""

from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.db as db
import app.main as main
from app.auth import get_user_by_email
from app.coros_sync import (CorosNotConnected, CorosSyncError,
                            plan_push_summary_text)
from app.main import app

TEMPLATES = Path(__file__).resolve().parent.parent / "app" / "templates"


@pytest.fixture
def client(tmp_path):
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _register(client, email="adyn@test.com"):
    client.post("/register",
                data={"email": email, "password": "password123"})
    return get_user_by_email(email)


def _summary(**overrides):
    summary = {"pushed": [], "already": [], "rest": [],
               "strength": [], "outside_window": [], "failed": [],
               "normalized": []}
    summary.update(overrides)
    return summary


# ---------------------------------------------------------------------------
# Plan push route: every outcome lands as a visible notice
# ---------------------------------------------------------------------------

def test_plan_push_success_summary_is_a_notice(client, monkeypatch):
    _register(client)
    monkeypatch.setattr(
        main, "push_plan_to_coros",
        lambda user_id: _summary(
            pushed=[{"date": "2026-12-14", "name": "Walk"}],
            rest=[{"date": "2026-12-20", "name": "Rest"}]))
    response = client.post("/plan/push")
    assert response.status_code == 200
    assert 'class="notice"' in response.text
    assert "Pushed 1 workout(s) to your COROS schedule." in response.text
    assert "1 rest day(s) need no push." in response.text


def test_plan_push_zero_pushable_still_explains(client, monkeypatch):
    _register(client)
    monkeypatch.setattr(
        main, "push_plan_to_coros",
        lambda user_id: _summary(
            already=[{"date": "2026-12-14", "name": "Walk"}],
            strength=[{"date": "2026-12-15", "name": "Lower"}],
            rest=[{"date": "2026-12-20", "name": "Rest"}]))
    response = client.post("/plan/push")
    assert response.status_code == 200
    assert "already on the watch" in response.text
    assert "strength day(s) stay" in response.text
    assert "rest day(s) need no push" in response.text


def test_plan_push_not_connected_message(client, monkeypatch):
    _register(client)

    def _raise(user_id):
        raise CorosNotConnected("Connect your COROS account first.")
    monkeypatch.setattr(main, "push_plan_to_coros", _raise)
    response = client.post("/plan/push")
    assert response.status_code == 200
    assert "Connect your COROS account first." in response.text
    assert "Connect in Settings, then push again." in response.text


def test_plan_push_expired_token_message(client, monkeypatch):
    _register(client)

    def _raise(user_id):
        raise CorosSyncError(
            "Your COROS connection expired - please reconnect.")
    monkeypatch.setattr(main, "push_plan_to_coros", _raise)
    response = client.post("/plan/push")
    assert response.status_code == 200
    assert "connection expired" in response.text


def test_plan_push_unexpected_error_is_not_a_bare_500(client,
                                                       monkeypatch):
    _register(client)

    def _raise(user_id):
        raise RuntimeError("boom")
    monkeypatch.setattr(main, "push_plan_to_coros", _raise)
    response = client.post("/plan/push")
    assert response.status_code == 200
    assert "Something went wrong pushing the plan to COROS." in \
        response.text
    assert "push again" in response.text


# ---------------------------------------------------------------------------
# Single-workout push route: same guarantee
# ---------------------------------------------------------------------------

def _saved_workout(user_id):
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    return db.create_saved_workout(
        user_id, "Easy run + strides", "Run easy, then strides.",
        "run", "easy", tomorrow, 31, None,
        [{"type": "training", "duration_s": 1200,
          "target_mode": "duration"}])


def test_workout_push_unexpected_error_is_not_a_bare_500(client,
                                                         monkeypatch):
    user = _register(client)
    workout = _saved_workout(user["id"])

    def _raise(user_id, workout_id, chosen_date):
        raise RuntimeError("boom")
    monkeypatch.setattr(main, "push_saved_workout_to_coros", _raise)
    response = client.post(f"/workouts/{workout['id']}/push",
                           data={"push_date": workout["date"]})
    assert response.status_code == 200
    assert "Something went wrong pushing this workout to COROS." in \
        response.text


# ---------------------------------------------------------------------------
# Slow-submit feedback + summary text
# ---------------------------------------------------------------------------

def test_push_buttons_carry_slow_label_and_handler():
    calendar = (TEMPLATES / "calendar.html").read_text()
    detail = (TEMPLATES / "workout_detail.html").read_text()
    builder = (TEMPLATES / "workout_builder.html").read_text()
    base = (TEMPLATES / "base.html").read_text()
    assert 'data-slow-label="Pushing to COROS..."' in calendar
    assert 'data-slow-label="Pushing to COROS..."' in detail
    assert 'data-slow-label="Saving + pushing to COROS..."' in builder
    # The plain Save button must not claim to push.
    assert builder.count("data-slow-label") == 1
    # Handler: label swap, double-submit guard, deferred disable so
    # the button's name/value still rides along in the form data.
    assert "data-slow-label" in base
    assert "slowSubmitted" in base
    assert "setTimeout" in base
    # Calendar sets the wait expectation in words too.
    assert "can take a minute or two" in calendar
    assert "Keep this page open" in calendar


def test_summary_text_rest_only_plan():
    text = plan_push_summary_text(
        _summary(rest=[{"date": "2026-12-20", "name": "Rest"}]))
    assert text == "1 rest day(s) need no push."
