"""Tests for slice 15: weekly client email.

Provider: Resend (free tier). No real sending anywhere: the HTTP call
is mocked with httpx MockTransport, and the API key is a fake.
"""

from datetime import date, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.auth import get_user_by_email, get_user_by_id
from app.main import app
from app.weekly_email import (EmailError, render_weekly_email,
                              send_all_weekly_emails, send_email,
                              send_weekly_email_for_user, weekly_summary)


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _register(client, email="alan@test.com", password="password123"):
    client.post("/register", data={"email": email, "password": password})
    return get_user_by_email(email)


def _monday(today=None):
    today = today or date.today()
    return today - timedelta(days=today.weekday())


def _seed_run(user_id, day, km=20.0, duration_s=7200.0, vert=100.0,
              rtss=None, halves=None, filename=None):
    parsed = {"start_time": f"{day}T08:00:00", "distance_km": km,
              "duration_s": duration_s, "elev_gain_m": vert}
    if rtss is not None:
        parsed["rtss"] = rtss
    if halves:
        parsed["ngp_first_half_s_per_km"] = halves[0]
        parsed["ngp_second_half_s_per_km"] = halves[1]
    db.insert_activity(filename or f"run-{day}-{km}.gpx", parsed, user_id)


# ---------------------------------------------------------------------------
# Summary numbers
# ---------------------------------------------------------------------------

def test_weekly_summary_this_week_numbers(client):
    user = _register(client)
    monday = _monday()
    _seed_run(user["id"], monday, km=20.0, duration_s=7200.0, vert=300.0)
    _seed_run(user["id"], monday + timedelta(days=2), km=15.0,
              duration_s=5400.0, vert=200.0)
    _seed_run(user["id"], monday - timedelta(days=3), km=10.0,
              duration_s=3600.0, vert=100.0)  # last week: excluded
    summary = weekly_summary(user["id"])
    assert summary["km"] == 35.0
    assert summary["runs"] == 2
    assert summary["hours"] == 3.5
    assert summary["vert_m"] == 500


def test_weekly_summary_ctl_delta(client):
    user = _register(client)
    today = date.today()
    _seed_run(user["id"], today - timedelta(days=10), km=20.0, rtss=100.0)
    _seed_run(user["id"], today, km=20.0, rtss=100.0)
    summary = weekly_summary(user["id"], today=today)
    assert summary["ctl"] is not None
    assert summary["ctl_prev"] is not None
    assert summary["ctl_delta"] is not None
    assert summary["atl"] is not None
    assert summary["tsb"] is not None


def test_weekly_summary_fade_first_last(client):
    user = _register(client)
    monday = _monday()
    _seed_run(user["id"], monday, km=30.0, duration_s=10800.0,
              halves=(300, 354))  # 18% fade
    _seed_run(user["id"], monday + timedelta(days=3), km=32.0,
              duration_s=11520.0, halves=(300, 342))  # 14% fade
    summary = weekly_summary(user["id"])
    assert summary["fade_first"] == 18.0
    assert summary["fade_last"] == 14.0
    assert summary["fade_delta"] == -4.0


def test_weekly_summary_fuel_adherence_longest_run(client):
    user = _register(client)
    monday = _monday()
    _seed_run(user["id"], monday, km=50.0, duration_s=21600.0,
              filename="long-run.gpx")
    run_id = db.get_activities_for_user(user["id"])[0]["id"]
    for hour in range(1, 6):
        db.upsert_fuel_log(run_id, hour, 80, 450, 650, "")
    # Hour 6: no row at all -> missed.
    summary = weekly_summary(user["id"])
    assert summary["fuel_total"] == 6
    assert summary["fuel_hit"] == 5
    assert summary["fuel_missed"] == [{"start": 6, "end": 6}]


def test_weekly_summary_sleep_average(client):
    user = _register(client)
    today = date.today()
    db.upsert_sleep(user["id"], [
        {"date": today.isoformat(), "total_minutes": 443},
        {"date": (today - timedelta(days=1)).isoformat(),
         "total_minutes": 400},
    ])
    summary = weekly_summary(user["id"])
    assert summary["sleep_avg"] == "7h 02m"
    assert summary["sleep_nights"] == 2


# ---------------------------------------------------------------------------
# Render
# ---------------------------------------------------------------------------

def _full_summary():
    return {"week_label": "2026-W48", "km": 42.3, "hours": 6.5, "runs": 6,
            "vert_m": 5840, "ctl": 61.0, "atl": 72.0, "tsb": -11.0,
            "ctl_prev": 58.0, "ctl_delta": 3.0, "fade_first": 18.0,
            "fade_last": 14.0, "fade_delta": -4.0, "fuel_hit": 5,
            "fuel_total": 6, "fuel_missed": [{"start": 7, "end": 8}],
            "sleep_avg": "7h 10m", "sleep_nights": 6}


def test_render_subject_and_body_specific(client):
    user = _register(client)
    subject, body = render_weekly_email(user, _full_summary())
    assert "42.3 km" in subject
    assert "CTL 61" in subject
    assert "42.3 km in 6 runs" in body
    assert "5840 m vert" in body
    assert "CTL 61 (was 58)" in body
    assert "18.0% -> 14.0% (improving)" in body
    assert "5 of 6 hours hit the carb target" in body
    assert "hours 7-8 missed" in body
    assert "7h 10m" in body
    assert "good week" not in body.lower()


def test_render_missing_data_says_so(client):
    user = _register(client)
    empty = {"week_label": "2026-W48", "km": 0.0, "hours": 0.0, "runs": 0,
             "vert_m": 0, "ctl": None, "atl": None, "tsb": None,
             "ctl_prev": None, "ctl_delta": None, "fade_first": None,
             "fade_last": None, "fade_delta": None, "fuel_hit": None,
             "fuel_total": None, "fuel_missed": [], "sleep_avg": None,
             "sleep_nights": 0}
    _subject, body = render_weekly_email(user, empty)
    assert "not enough training logged yet" in body
    assert "no long runs with fade data" in body
    assert "no fuel logged" in body
    assert "no sleep data" in body


# ---------------------------------------------------------------------------
# Sending (mocked HTTP)
# ---------------------------------------------------------------------------

def _mock_resend(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_send_email_posts_to_resend():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["headers"] = dict(request.headers)
        seen["json"] = request.read().decode()
        return httpx.Response(200, json={"id": "msg-1"})

    import json
    send_email("re_test_key", "alan@test.com", "Subject", "Body",
               http_client=_mock_resend(handler))
    assert seen["url"] == "https://api.resend.com/emails"
    assert seen["headers"]["authorization"] == "Bearer re_test_key"
    payload = json.loads(seen["json"])
    assert payload["from"] == "onboarding@resend.dev"
    assert payload["to"] == ["alan@test.com"]
    assert payload["subject"] == "Subject"
    assert payload["text"] == "Body"


def test_send_email_non_2xx_raises():
    def handler(request):
        return httpx.Response(400, json={"message": "bad key"})

    with pytest.raises(EmailError):
        send_email("bad-key", "alan@test.com", "Subject", "Body",
                   http_client=_mock_resend(handler))


def test_send_weekly_email_for_user_missing_key(client, monkeypatch):
    user = _register(client)
    monkeypatch.delenv("RESEND_API_KEY", raising=False)
    with pytest.raises(EmailError, match="RESEND_API_KEY"):
        send_weekly_email_for_user(user["id"])


def test_send_weekly_email_for_user_opt_out_returns_none(client):
    user = _register(client)
    db.set_email_opt_in(user["id"], False)
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"id": "msg-1"})

    result = send_weekly_email_for_user(
        user["id"], api_key="re_test_key", http_client=_mock_resend(handler))
    assert result is None
    assert calls == []


def test_send_all_skips_opted_out(client):
    alan = _register(client)
    bob = _register(client, email="bob@test.com")
    db.set_email_opt_in(bob["id"], False)
    sent_to = []

    def handler(request):
        import json
        sent_to.append(json.loads(request.read().decode())["to"])
        return httpx.Response(200, json={"id": "msg-1"})

    results = send_all_weekly_emails(
        api_key="re_test_key", http_client=_mock_resend(handler))
    assert sent_to == [["alan@test.com"]]
    assert isinstance(results[alan["id"]], tuple)
    assert bob["id"] not in results


# ---------------------------------------------------------------------------
# Routes + settings
# ---------------------------------------------------------------------------

def test_settings_opt_in_toggle(client):
    user = _register(client)
    assert get_user_by_id(user["id"])["email_opt_in"] == 1
    r = client.post("/settings/email-opt-in", data={})
    assert "Weekly email off." in r.text
    assert get_user_by_id(user["id"])["email_opt_in"] == 0
    r = client.post("/settings/email-opt-in", data={"email_opt_in": "on"})
    assert "Weekly email on." in r.text
    assert get_user_by_id(user["id"])["email_opt_in"] == 1


def test_email_weekly_route_requires_login(client):
    anon = TestClient(app)
    r = anon.post("/email/weekly", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/login"


def test_email_weekly_route_sends_when_configured(client, monkeypatch):
    _register(client)
    monkeypatch.setattr(
        "app.main.send_weekly_email_for_user",
        lambda user_id, force=False: ("Your week: 35.0 km", "body"))
    r = client.post("/email/weekly")
    assert "Weekly email sent: Your week: 35.0 km" in r.text


def test_email_weekly_route_shows_error_when_unconfigured(client, monkeypatch):
    _register(client)

    def _fail(user_id, force=False):
        raise EmailError("Email is not configured (RESEND_API_KEY is missing).")

    monkeypatch.setattr("app.main.send_weekly_email_for_user", _fail)
    r = client.post("/email/weekly")
    assert "RESEND_API_KEY is missing" in r.text


def test_settings_shows_weekly_email_card(client):
    _register(client)
    r = client.get("/settings")
    assert "Weekly email" in r.text
    assert 'name="email_opt_in"' in r.text
    assert "Send my weekly email now" in r.text