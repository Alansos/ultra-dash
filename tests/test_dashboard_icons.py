"""Tests for the dashboard card icons: every home dashboard card heading
carries one small colourful inline SVG icon next to it (COROS Today-page
style), with no external images and no emoji used as icons."""

import re

import pytest
from fastapi.testclient import TestClient

import app.db as db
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


# (heading text as rendered on the dashboard, data-card value on its icon)
# A fresh user sees all nine: the two conditional cards (unverified email,
# onboarding) plus the seven always-rendered grid cards.
EXPECTED_ICONS = [
    ("Verify your email", "verify-email"),
    ("Get started", "get-started"),
    ("Next race", "next-race"),
    ("Fitness", "fitness"),
    ("Night fade trend", "night-fade"),
    ("Sleep", "sleep"),
    ("HRV trend", "hrv"),
    ("Personal records", "personal-records"),
    ("Recent activities", "recent-activities"),
]


def _home_html(client):
    _register(client)
    r = client.get("/")
    assert r.status_code == 200
    return r.text


def test_every_home_card_heading_has_inline_svg_icon(client):
    html = _home_html(client)
    for heading, card in EXPECTED_ICONS:
        # The icon sits directly before its heading text, inside the
        # same heading element.
        pattern = re.compile(
            r'<svg class="card-icon" data-card="%s"[^>]*>.*?</svg>\s*%s'
            % (re.escape(card), re.escape(heading)),
            re.DOTALL,
        )
        assert pattern.search(html), "no inline SVG icon before %r" % heading
    # Exactly one icon per card - no extras, none missing.
    assert html.count('<svg class="card-icon"') == len(EXPECTED_ICONS)


def test_icons_are_inline_svg_not_images_or_emoji(client):
    html = _home_html(client)
    # No external images anywhere on the home dashboard.
    assert "<img" not in html
    blocks = re.findall(
        r'<svg class="card-icon"[^>]*>.*?</svg>', html, re.DOTALL)
    assert len(blocks) == len(EXPECTED_ICONS)
    for block in blocks:
        # Inline SVG only: plain ASCII paths, no emoji, no external refs.
        assert block.isascii(), "icon SVG must be ASCII, no emoji: %r" % block
        assert "http" not in block
        assert "<img" not in block
        assert "width=\"22\"" in block or 'width="22"' in block
    # Each icon carries its own colour - nine icons, nine distinct colours.
    colours = re.findall(
        r'<svg class="card-icon"[^>]*stroke="(#[0-9A-Fa-f]{6})"', html)
    assert len(colours) == len(EXPECTED_ICONS)
    assert len(set(colours)) == len(EXPECTED_ICONS)


def test_dashboard_content_unchanged(client):
    """Adding the icons must not change any card's data or copy."""
    html = _home_html(client)
    for text in (
        "Next race",
        "Fitness",
        "Night fade trend",
        "Sleep",
        "HRV trend",
        "Personal records",
        "Recent activities",
        "No race on the calendar yet",
        "Not enough training logged yet",
        "No sleep data yet",
        "No HRV data yet",
        "No personal records yet",
        "No runs logged yet",
        "Workload looks steady",
    ):
        assert text in html, "%r missing from dashboard" % text


def test_icons_survive_when_conditional_cards_hide(client):
    """Once the email is verified and onboarding dismissed, the seven
    grid-card icons are still all there (the two conditional cards and
    their icons go away with them)."""
    user = _register(client)
    db.set_email_verified(user["id"])
    client.post("/onboarding/dismiss", follow_redirects=False)
    r = client.get("/")
    assert r.status_code == 200
    html = r.text
    assert "Verify your email" not in html
    assert "Get started" not in html
    assert html.count('<svg class="card-icon"') == 7
    for heading, card in EXPECTED_ICONS[2:]:
        pattern = re.compile(
            r'<svg class="card-icon" data-card="%s"[^>]*>.*?</svg>\s*%s'
            % (re.escape(card), re.escape(heading)),
            re.DOTALL,
        )
        assert pattern.search(html), "no inline SVG icon before %r" % heading
