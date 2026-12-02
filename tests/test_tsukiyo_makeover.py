"""Tests for the Tsukiyo rename + v2 makeover: the sidebar shell,
server-rendered nav states, the five-block Home, and the renamed
surface (manifest, service worker header, download filename)."""

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.auth import get_user_by_email, set_username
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


def test_sidebar_nav_present_when_logged_in(client):
    _register(client)
    r = client.get("/")
    assert r.status_code == 200
    assert 'class="sidebar"' in r.text
    assert 'href="/activities"' in r.text
    assert 'href="/race-plan"' in r.text
    assert 'href="/settings"' in r.text
    # The public header is only for logged-out visitors.
    assert 'class="site-header"' not in r.text


def test_sidebar_marks_active_page(client):
    _register(client)
    r = client.get("/activities")
    assert 'class="nav-item active" href="/activities"' in r.text
    assert 'class="nav-item" href="/"' in r.text
    r = client.get("/race-plan")
    assert 'class="nav-item active" href="/race-plan"' in r.text


def test_sidebar_profile_link_falls_back_to_settings(client):
    user = _register(client)
    r = client.get("/")
    assert ('<a class="nav-item" href="/settings"><span class="dot">'
            '</span>Profile</a>') in r.text
    set_username(user["id"], "alan")
    r = client.get("/")
    assert 'href="/u/alan"' in r.text


def test_logged_out_pages_show_public_header_not_sidebar(client):
    r = client.get("/")
    assert r.status_code == 200
    assert 'class="site-header"' in r.text
    assert 'class="sidebar"' not in r.text
    assert "Get started" in r.text


def test_mobile_tab_bar_present_on_dashboard(client):
    _register(client)
    r = client.get("/")
    assert r.status_code == 200
    assert 'class="tab-bar"' in r.text
    assert 'href="/activities"' in r.text
    assert 'href="/race-plan"' in r.text


def test_home_topbar_has_greeting_and_upload_link(client):
    _register(client)
    r = client.get("/")
    assert r.status_code == 200
    assert 'data-name=' in r.text
    assert 'href="/settings#upload"' in r.text


def test_activities_page_has_volume_cards(client):
    _register(client)
    r = client.get("/activities")
    assert r.status_code == 200
    assert "Training heatmap" in r.text
    assert "Weekly volume" in r.text
    assert "7-day rolling" in r.text
    assert "This week" in r.text


def test_landing_footer_links_to_live_privacy_and_terms(client):
    # The makeover shipped the footer labels as plain spans because the
    # pages did not exist yet. The privacy slice made them real links,
    # so the footer must now point at pages that return 200.
    r = client.get("/")
    assert r.status_code == 200
    assert 'href="/privacy"' in r.text
    assert 'href="/terms"' in r.text
    assert client.get("/privacy").status_code == 200
    assert client.get("/terms").status_code == 200
