"""Tests for the HTML transactional emails (verification + password
reset): the HTML layer rides alongside the unchanged plain-text
body in the Resend payload.

No real sending anywhere: the HTTP call is mocked with httpx
MockTransport, and the API key is a fake.
"""

import json

import httpx
import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.auth import get_user_by_email
from app.main import app
from app.weekly_email import (render_password_reset_email_html,
                              render_verification_email_html,
                              send_password_reset_email,
                              send_verification_email)


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


@pytest.fixture(autouse=True)
def _no_resend_key(monkeypatch):
    """No API key in the test env: sending without a mock raises
    EmailError instead of ever touching the network."""
    monkeypatch.delenv("RESEND_API_KEY", raising=False)


def _register(client, email="alan@test.com", password="password123"):
    client.post("/register", data={"email": email, "password": password})
    return get_user_by_email(email)


def _mock_resend(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def _send_and_capture(send_fn, user_id):
    """Run one sender against a mocked Resend and return
    (link, payload dict)."""
    seen = {}

    def handler(request):
        seen["json"] = request.read().decode()
        return httpx.Response(200, json={"id": "msg-1"})

    link = send_fn(user_id, "http://testserver/", api_key="re_test_key",
                   http_client=_mock_resend(handler))
    return link, json.loads(seen["json"])


# The plain-text bodies, exactly as they were before the HTML layer.
RESET_TEXT = (
    "Hi,\n\nSomeone asked to reset the password for this Tsukiyo "
    "account. If that was you, set a new password here (the link "
    "works once and expires in 1 hour):\n\n{link}\n\nIf that was "
    "not you, ignore this email - your password stays as it is.\n")
VERIFY_TEXT = (
    "Hi,\n\nThanks for joining Tsukiyo. Confirm this is your "
    "email by opening this link (it works once and expires in "
    "24 hours):\n\n{link}\n\nIf you did not create this account, "
    "ignore this email.\n")


# ---------------------------------------------------------------------------
# HTML rendering
# ---------------------------------------------------------------------------

def test_render_verification_email_html():
    link = "http://testserver/verify/abc123"
    html = render_verification_email_html(link)
    # CTA button is a real link with the full URL.
    assert f'<a href="{link}"' in html
    assert "Verify your email" in html
    assert "24 hours" in html
    assert "If you did not create this account, ignore this email." in html
    # Brand mark (numeric reference, never a literal moon char) + name.
    assert "&#26376;" in html
    assert "TSUKIYO" in html
    # The plain link is printed below the button for clients that
    # strip buttons.
    assert f">{link}</a>" in html
    assert "{link}" not in html


def test_render_password_reset_email_html():
    link = "http://testserver/reset-password/abc123"
    html = render_password_reset_email_html(link)
    assert f'<a href="{link}"' in html
    assert "Reset your password" in html
    assert "1 hour" in html
    assert ("If that was not you, ignore this email - your password "
            "stays as it is.") in html
    assert "&#26376;" in html
    assert "TSUKIYO" in html
    assert f">{link}</a>" in html
    assert "{link}" not in html


def test_html_uses_inline_css_only():
    """No <style> block, no external stylesheet, no web fonts:
    email clients strip those, so everything rides inline."""
    for html in (render_verification_email_html("http://x/verify/t"),
                 render_password_reset_email_html("http://x/reset/t")):
        assert "<style" not in html.lower()
        assert "<link" not in html.lower()
        assert "@import" not in html.lower()
        assert "fonts.googleapis" not in html
        assert "http://" not in html.replace("http://x/", "")
        # Table layout + inline styles + volt accent + dark background.
        assert "<table" in html
        assert 'style="' in html
        assert "#BEF264" in html
        assert "#0A0A0A" in html


# ---------------------------------------------------------------------------
# Resend payload: text + html, same link in both
# ---------------------------------------------------------------------------

def test_verification_payload_has_text_and_html(client):
    user = _register(client)
    link, payload = _send_and_capture(send_verification_email, user["id"])
    assert payload["to"] == ["alan@test.com"]
    assert payload["subject"] == "Verify your Tsukiyo email"
    assert "/verify/" in link
    assert link in payload["text"]
    assert link in payload["html"]
    assert "Verify your email" in payload["html"]
    assert "&#26376;" in payload["html"]
    assert "{link}" not in payload["html"]


def test_password_reset_payload_has_text_and_html(client):
    user = _register(client)
    link, payload = _send_and_capture(send_password_reset_email,
                                      user["id"])
    assert payload["to"] == ["alan@test.com"]
    assert payload["subject"] == "Reset your Tsukiyo password"
    assert "/reset-password/" in link
    assert link in payload["text"]
    assert link in payload["html"]
    assert "Reset your password" in payload["html"]
    assert "&#26376;" in payload["html"]
    assert "{link}" not in payload["html"]


def test_plain_text_bodies_unchanged(client):
    """The HTML layer is additive: the plain-text fallback is
    byte-identical to what the senders produced before it."""
    user = _register(client)
    link, payload = _send_and_capture(send_verification_email, user["id"])
    assert payload["text"] == VERIFY_TEXT.format(link=link)
    link, payload = _send_and_capture(send_password_reset_email,
                                      user["id"])
    assert payload["text"] == RESET_TEXT.format(link=link)
