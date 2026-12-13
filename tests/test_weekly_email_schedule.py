"""Tests for the scheduled weekly email: Sundays 10:00
America/Chicago, driven by the 15-minute auto-sync trigger.

No real sending: Resend is mocked with httpx MockTransport and
the API key is a fake. All `now` values are aware UTC datetimes,
exactly what the trigger pass uses.

Reference Sundays (verified): 2026-12-13 is a Sunday (CST, UTC-6,
so 10:00 local = 16:00 UTC). 2026-03-08 is the spring-forward
Sunday (CDT from 02:00 local, 10:00 local = 15:00 UTC).
2026-11-01 is the fall-back Sunday (CST from 02:00 local,
10:00 local = 16:00 UTC).
"""

import json
from datetime import datetime, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.auth import get_user_by_email
from app.main import app
from app.weekly_email import (chicago_local, run_due_weekly_emails,
                              send_weekly_email_for_user,
                              weekly_email_due_week)


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _register(client, email="alan@test.com"):
    client.post("/register",
                data={"email": email, "password": "test-password-1"})
    return get_user_by_email(email)


def _utc(year, month, day, hour=0, minute=0):
    return datetime(year, month, day, hour, minute,
                    tzinfo=timezone.utc)


def _resend_client(sent, fail_for=()):
    """Mock Resend: records payloads, 500s for addresses in
    fail_for."""
    def handler(request):
        payload = json.loads(request.content)
        sent.append(payload)
        if payload["to"][0] in fail_for:
            return httpx.Response(500, json={"error": "boom"})
        return httpx.Response(200, json={"id": "fake"})
    return httpx.Client(transport=httpx.MockTransport(handler))


# Sunday 2026-12-13, 10:00 CST = 16:00 UTC.
SUNDAY_10AM = _utc(2026, 12, 13, 16, 0)


# ---------------------------------------------------------------------------
# Due-window logic
# ---------------------------------------------------------------------------

def test_due_sunday_10am_chicago():
    assert weekly_email_due_week(SUNDAY_10AM) == "2026-12-13"
    # Still due later that Sunday.
    assert weekly_email_due_week(_utc(2026, 12, 13, 23, 45)) \
        == "2026-12-13"


def test_not_due_before_10am_sunday():
    assert weekly_email_due_week(_utc(2026, 12, 13, 15, 59)) is None


def test_not_due_other_days():
    assert weekly_email_due_week(_utc(2026, 12, 12, 16, 0)) is None  # Sat
    assert weekly_email_due_week(_utc(2026, 12, 16, 16, 0)) is None  # Wed
    assert weekly_email_due_week(_utc(2026, 12, 18, 16, 0)) is None  # Fri


def test_catch_up_until_monday_10am_then_skips_week():
    # Monday 09:59 CST: still this week's catch-up.
    assert weekly_email_due_week(_utc(2026, 12, 14, 15, 59)) \
        == "2026-12-13"
    # Monday 10:00 CST: window closed, week skipped.
    assert weekly_email_due_week(_utc(2026, 12, 14, 16, 0)) is None


def test_next_sunday_is_a_new_week():
    assert weekly_email_due_week(_utc(2026, 12, 20, 16, 0)) \
        == "2026-12-20"


def test_dst_spring_forward_sunday():
    # 2026-03-08: clocks jump 02:00 -> 03:00 CDT. 10:00 CDT is
    # 15:00 UTC; 14:59 UTC is 09:59 local, not yet due.
    assert chicago_local(_utc(2026, 3, 8, 15, 0)).hour == 10
    assert weekly_email_due_week(_utc(2026, 3, 8, 14, 59)) is None
    assert weekly_email_due_week(_utc(2026, 3, 8, 15, 0)) == "2026-03-08"
    # The Sunday before was still CST: 10:00 local = 16:00 UTC.
    assert weekly_email_due_week(_utc(2026, 3, 1, 15, 0)) is None
    assert weekly_email_due_week(_utc(2026, 3, 1, 16, 0)) == "2026-03-01"


def test_dst_fall_back_sunday():
    # 2026-11-01: clocks fall back 02:00 CDT -> 01:00 CST.
    # 10:00 CST is 16:00 UTC; 15:00 UTC is 09:00 local.
    assert chicago_local(_utc(2026, 11, 1, 16, 0)).hour == 10
    assert weekly_email_due_week(_utc(2026, 11, 1, 15, 0)) is None
    assert weekly_email_due_week(_utc(2026, 11, 1, 16, 0)) == "2026-11-01"
    # The Sunday before was still CDT: 10:00 local = 15:00 UTC.
    assert weekly_email_due_week(_utc(2026, 10, 25, 15, 0)) \
        == "2026-10-25"


# ---------------------------------------------------------------------------
# The scheduled pass
# ---------------------------------------------------------------------------

def test_pass_outside_window_sends_nothing(client):
    _register(client)
    sent = []
    results = run_due_weekly_emails(
        now=_utc(2026, 12, 16, 16, 0), api_key="fake",
        http_client=_resend_client(sent))
    assert results == {}
    assert sent == []


def test_pass_sends_once_however_often_trigger_fires(client):
    user = _register(client)
    sent = []
    http = _resend_client(sent)
    first = run_due_weekly_emails(now=SUNDAY_10AM, api_key="fake",
                                  http_client=http)
    assert user["id"] in first
    assert len(sent) == 1
    assert sent[0]["to"] == ["alan@test.com"]
    # The 15-minute trigger keeps firing all Sunday and into the
    # Monday catch-up: never a second email for the same week.
    for now in (_utc(2026, 12, 13, 16, 15), _utc(2026, 12, 13, 22, 0),
                _utc(2026, 12, 14, 15, 0)):
        assert run_due_weekly_emails(now=now, api_key="fake",
                                     http_client=http) == {}
    assert len(sent) == 1
    # Next Sunday sends again.
    run_due_weekly_emails(now=_utc(2026, 12, 20, 16, 0),
                          api_key="fake", http_client=http)
    assert len(sent) == 2


def test_opted_out_user_skipped(client):
    user = _register(client)
    db.set_email_opt_in(user["id"], False)
    sent = []
    results = run_due_weekly_emails(
        now=SUNDAY_10AM, api_key="fake",
        http_client=_resend_client(sent))
    assert results == {}
    assert sent == []


def test_manual_send_does_not_block_scheduled(client):
    user = _register(client)
    sent = []
    http = _resend_client(sent)
    # Saturday manual send-now (force, as the Settings button does).
    send_weekly_email_for_user(user["id"], api_key="fake",
                               http_client=http, force=True)
    assert len(sent) == 1
    # Sunday's scheduled email still comes.
    run_due_weekly_emails(now=SUNDAY_10AM, api_key="fake",
                          http_client=http)
    assert len(sent) == 2


def test_one_failure_isolated_and_retries_after_cutoff(client):
    bad = _register(client, "bad@test.com")
    good = _register(client, "good@test.com")
    sent = []
    http = _resend_client(sent, fail_for={"bad@test.com"})
    results = run_due_weekly_emails(now=SUNDAY_10AM, api_key="fake",
                                    http_client=http)
    # The failure is reported, the other user still got theirs.
    assert isinstance(results[bad["id"]], str)
    assert isinstance(results[good["id"]], tuple)
    # 15 minutes later: no retry storm for the failed user.
    sent.clear()
    assert run_due_weekly_emails(now=_utc(2026, 12, 13, 16, 15),
                                 api_key="fake",
                                 http_client=http) == {}
    assert sent == []
    # After the 6-hour cutoff, still inside the catch-up window,
    # the failed user retries (and succeeds once Resend recovers).
    sent.clear()
    recovered = _resend_client(sent)
    results = run_due_weekly_emails(now=_utc(2026, 12, 13, 22, 30),
                                    api_key="fake",
                                    http_client=recovered)
    assert isinstance(results[bad["id"]], tuple)
    assert [p["to"] for p in sent] == [["bad@test.com"]]


def test_settings_shows_sunday_10am(client):
    _register(client)
    page = client.get("/settings")
    assert page.status_code == 200
    assert "Sundays at 10am Central (America/Chicago)" in page.text
