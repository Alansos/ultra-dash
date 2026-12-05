"""Tests for feature 2: the weekly email respects the recipient's
units setting (users.units: 'km' or 'mi').

The email's only distance figure is the weekly total (subject +
body); there are no per-run distances or paces in the builder, so
those have nothing to convert. Vert stays in metres, matching the
race plan and race prep pages. Both the plain-text body and the
HTML version must use the recipient's units.

No real sending anywhere: the HTTP call is mocked with httpx
MockTransport, and the API key is a fake.
"""

import json
from datetime import date, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.auth import get_user_by_email, set_units
from app.main import app
from app.units import units_for
from app.weekly_email import (render_weekly_email,
                              render_weekly_email_html,
                              send_weekly_email_for_user)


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


def _seed_run(user_id, day, km=20.0, duration_s=7200.0, vert=100.0):
    parsed = {"start_time": f"{day}T08:00:00", "distance_km": km,
              "duration_s": duration_s, "elev_gain_m": vert}
    db.insert_activity(f"run-{day}-{km}.gpx", parsed, user_id)


def _full_summary():
    return {"week_label": "11/23", "km": 42.3, "hours": 6.5, "runs": 6,
            "vert_m": 5840, "ctl": 61.0, "atl": 72.0, "tsb": -11.0,
            "ctl_prev": 58.0, "ctl_delta": 3.0, "fade_first": 18.0,
            "fade_last": 14.0, "fade_delta": -4.0, "fuel_hit": 5,
            "fuel_total": 6, "fuel_missed": [{"start": 7, "end": 8}],
            "sleep_avg": "7h 10m", "sleep_nights": 6}


def _send_and_capture(user_id):
    """Send one weekly email against a mocked Resend and return the
    payload dict."""
    seen = {}

    def handler(request):
        seen["json"] = request.read().decode()
        return httpx.Response(200, json={"id": "msg-1"})

    send_weekly_email_for_user(
        user_id, api_key="re_test_key",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    return json.loads(seen["json"])


def _seed_week(user_id):
    monday = _monday()
    _seed_run(user_id, monday, km=20.0, duration_s=7200.0, vert=300.0)
    _seed_run(user_id, monday + timedelta(days=2), km=15.0,
              duration_s=5400.0, vert=200.0)


# ---------------------------------------------------------------------------
# Miles user: miles in both versions, no km figures anywhere
# ---------------------------------------------------------------------------

def test_miles_user_email_uses_miles_text_and_html(client):
    user = _register(client)
    set_units(user["id"], "mi")
    _seed_week(user["id"])
    payload = _send_and_capture(user["id"])
    # 35.0 km -> 21.7 mi.
    assert "21.7 mi" in payload["subject"]
    assert "21.7 mi in 2 runs" in payload["text"]
    assert "21.7 mi in 2 runs" in payload["html"]
    assert "km" not in payload["text"]
    assert "km" not in payload["html"]
    assert "km" not in payload["subject"]


def test_render_miles_user(client):
    user = _register(client)
    user = set_units(user["id"], "mi")
    subject, body = render_weekly_email(user, _full_summary())
    html = render_weekly_email_html(user, _full_summary())
    # 42.3 km -> 26.3 mi.
    assert "26.3 mi" in subject
    assert "26.3 mi in 6 runs" in body
    assert "26.3 mi in 6 runs" in html
    assert "km" not in body
    assert "km" not in html


# ---------------------------------------------------------------------------
# Kilometres user: km in both versions
# ---------------------------------------------------------------------------

def test_km_user_email_uses_km_text_and_html(client):
    user = _register(client)
    _seed_week(user["id"])
    payload = _send_and_capture(user["id"])
    assert "35.0 km" in payload["subject"]
    assert "35.0 km in 2 runs" in payload["text"]
    assert "35.0 km in 2 runs" in payload["html"]
    # No miles distance figure anywhere (" mi" alone would also
    # match "missed", so check the distance pattern instead).
    assert " mi in " not in payload["text"]
    assert " mi in " not in payload["html"]
    assert "min/mi" not in payload["text"]
    assert "min/mi" not in payload["html"]


# ---------------------------------------------------------------------------
# Default: no setting stored -> km, the same fallback the site uses
# ---------------------------------------------------------------------------

def test_default_units_is_km_when_setting_missing():
    assert units_for({}) == "km"
    assert units_for({"units": ""}) == "km"
    assert units_for({"units": "bogus"}) == "km"
    assert units_for({"units": "mi"}) == "mi"

    user = {"email": "plain@test.com", "display_name": "Plain"}
    subject, body = render_weekly_email(user, _full_summary())
    html = render_weekly_email_html(user, _full_summary())
    assert "42.3 km" in subject
    assert "42.3 km in 6 runs" in body
    assert "42.3 km in 6 runs" in html
    assert " mi in " not in body
    assert " mi in " not in html


# ---------------------------------------------------------------------------
# Payload: text + html ride together, same numbers in both
# ---------------------------------------------------------------------------

def test_weekly_payload_has_text_and_html_with_same_numbers(client):
    user = _register(client)
    set_units(user["id"], "mi")
    _seed_week(user["id"])
    payload = _send_and_capture(user["id"])
    assert "text" in payload
    assert "html" in payload
    assert "21.7 mi in 2 runs" in payload["text"]
    assert "21.7 mi in 2 runs" in payload["html"]
    # HTML version keeps the pretty template: dark card, volt mark.
    assert "&#26376;" in payload["html"]
    assert "TSUKIYO" in payload["html"]
    assert "#0A0A0A" in payload["html"]
    assert "#BEF264" in payload["html"]
    assert "<style" not in payload["html"].lower()


def test_weekly_html_uses_inline_css_only():
    html = render_weekly_email_html(
        {"email": "a@test.com", "display_name": "A", "units": "km"},
        _full_summary())
    assert "<style" not in html.lower()
    assert "<link" not in html.lower()
    assert "@import" not in html.lower()
    assert "fonts.googleapis" not in html
    assert "<table" in html
    assert 'style="' in html
