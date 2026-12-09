"""Tests for the Settings button-spacing fix.

Buttons stacked vertically in Settings cards were touching with no
gap (seen on Alan's iPhone): COROS Sync now / Disconnect, Push
on-off / Send test, Upload Choose file / Upload, Photo Choose /
Upload photo. The fix is two shared helpers in settings.html itself
(base.html untouched): .settings-btn-stack (always-stacked column)
and .settings-btn-row (wrapping row), both with a 10px vertical gap.
"""

import re
import time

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


@pytest.fixture
def vapid_env(monkeypatch):
    """Fake VAPID keys so the Push notifications card renders its buttons."""
    monkeypatch.setenv("VAPID_PRIVATE_KEY", "test-private-key")
    monkeypatch.setenv("VAPID_PUBLIC_KEY", "test-public-key")


def _register(client, email="alan@test.com", password="password123"):
    client.post("/register", data={"email": email, "password": password})
    return get_user_by_email(email)


def _connect_coros(user_id):
    db.save_coros_connection(user_id, {
        "access_token": "tok-access",
        "refresh_token": "tok-refresh",
        "expires_at": int(time.time()) + 30 * 24 * 3600,
    }, "cid-1", "http://testserver/coros/callback")


def _settings_html(client):
    r = client.get("/settings")
    assert r.status_code == 200
    return r.text


def _style_block(html):
    """The scoped <style> block settings.html carries (base.html untouched).

    The page has base.html's big <style> first, so pick the block that
    carries the settings helpers.
    """
    blocks = re.findall(r"<style>(.*?)</style>", html, re.S)
    for block in blocks:
        if "settings-btn" in block:
            return block
    raise AssertionError(
        "no settings <style> block found on the settings page")


def _row_gap_px(css):
    """The vertical gap of a rule, in px: gap:<row>px <col> or gap:<n>px."""
    m = re.search(r"gap:\s*(\d+)px", css)
    assert m, "no px gap found in the spacing rules"
    return int(m.group(1))


# --- The spacing rule itself ---

def test_spacing_rule_exists_with_10px_vertical_gap(client):
    _register(client)
    css = _style_block(_settings_html(client))
    assert ".settings-btn-stack" in css
    assert ".settings-btn-row" in css
    assert "#photo-card form" in css
    assert _row_gap_px(css) == 10
    assert 8 <= _row_gap_px(css) <= 12


def test_stack_is_a_column_and_row_wraps(client):
    _register(client)
    css = _style_block(_settings_html(client))
    stack = re.search(r"\.settings-btn-stack\s*\{([^}]*)\}", css).group(1)
    assert "flex-direction:column" in stack.replace(" ", "")
    row = re.search(
        r"\.settings-btn-row[^{]*\{([^}]*)\}", css).group(1)
    assert "flex-wrap:wrap" in row.replace(" ", "")
    # Side-by-side spacing is unchanged: the column gap stays the
    # whitespace-sized .25rem the buttons already had.
    assert ".25rem" in row


# --- Each of the four stacked spots is covered ---

def test_coros_sync_and_disconnect_share_the_stack(client):
    user = _register(client)
    _connect_coros(user["id"])
    html = _settings_html(client)
    assert "Connected to your COROS account" in html
    m = re.search(
        r'<div class="settings-btn-stack">(.*?)</div>', html, re.S)
    assert m, "COROS buttons must sit inside the stack wrapper"
    assert 'action="/coros/sync"' in m.group(1)
    assert 'action="/coros/disconnect"' in m.group(1)
    assert ">Sync now<" in m.group(1)
    assert ">Disconnect<" in m.group(1)


def test_push_buttons_share_the_wrapping_row(client, vapid_env):
    _register(client)
    html = _settings_html(client)
    m = re.search(
        r'<p class="settings-btn-row">(.*?)</p>', html, re.S)
    assert m, "push buttons must sit inside the wrapping row"
    assert 'id="push-toggle-btn"' in m.group(1)
    assert 'id="push-test-btn"' in m.group(1)


def test_push_buttons_not_shown_without_vapid(client):
    _register(client)
    html = _settings_html(client)
    # The buttons themselves are not rendered (the push script at the
    # bottom still mentions the id, so check for the element, not the id).
    assert 'id="push-toggle-btn"' not in html
    assert 'id="push-test-btn"' not in html


def test_upload_choose_and_upload_share_the_row(client):
    _register(client)
    html = _settings_html(client)
    m = re.search(
        r'<form action="/upload"[^>]*class="settings-btn-row"[^>]*>(.*?)</form>',
        html, re.S)
    assert m, "upload form must carry the wrapping row class"
    assert "Choose a run file" in m.group(1)
    assert ">Upload<" in m.group(1)
    # The "No file chosen" label next to Choose is untouched.
    assert 'id="fileName"' in m.group(1)
    assert "No file chosen" in m.group(1)


def test_photo_choose_and_upload_covered_by_the_rule(client):
    _register(client)
    html = _settings_html(client)
    css = _style_block(html)
    assert "#photo-card form" in css
    assert _row_gap_px(css) == 10
    m = re.search(
        r'<form action="/settings/photo"[^>]*>(.*?)</form>', html, re.S)
    assert m, "photo card form must render on the settings page"
    assert "Choose a photo" in m.group(1)
    assert ">Upload photo<" in m.group(1)
    assert 'id="photoName"' in m.group(1)


# --- Single buttons and side-by-side pairs are unaffected ---

def test_spacing_classes_appear_only_on_the_four_spots(client, vapid_env):
    user = _register(client)
    _connect_coros(user["id"])
    html = _settings_html(client)
    assert html.count('class="settings-btn-row"') == 2  # push <p> + upload form
    assert html.count('class="settings-btn-stack"') == 1  # COROS wrapper
    # The photo card form is covered by the #photo-card selector, so
    # it needs no class of its own.
    assert 'action="/settings/photo"' in html


def test_units_dropdown_and_save_pair_unchanged(client):
    _register(client)
    html = _settings_html(client)
    m = re.search(
        r'<form action="/settings/units"[^>]*>(.*?)</form>', html, re.S)
    assert m
    assert 'id="units"' in m.group(1)
    assert ">Save<" in m.group(1)
    assert "settings-btn-row" not in m.group(0)
    assert "settings-btn-stack" not in m.group(0)


def test_single_buttons_unchanged(client):
    _register(client)
    html = _settings_html(client)
    # Weekly email: one button, its own form, no spacing class.
    m = re.search(
        r'<form action="/email/weekly"[^>]*>(.*?)</form>', html, re.S)
    assert m
    assert "Send my weekly email now" in m.group(1)
    assert "settings-btn-row" not in m.group(0)
    assert "settings-btn-stack" not in m.group(0)
    # Garmin connect (not connected): a single link-button, untouched.
    assert 'href="/garmin/connect"' in html
    assert ">Connect Garmin<" in html
    # COROS connect (not connected here): single link-button too.
    assert 'href="/coros/connect"' in html
    assert ">Connect COROS<" in html


def test_button_labels_order_and_routes_unchanged(client, vapid_env):
    user = _register(client)
    _connect_coros(user["id"])
    html = _settings_html(client)
    # Order preserved in every stacked spot.
    assert html.index("Sync now") < html.index("Disconnect")
    assert html.index("push-toggle-btn") < html.index("push-test-btn")
    assert html.index("Choose a run file") < html.index(">Upload<")
    assert html.index("Choose a photo") < html.index(">Upload photo<")
    # Routes preserved.
    for action in ("/coros/sync", "/coros/disconnect", "/upload",
                   "/settings/photo"):
        assert f'action="{action}"' in html
