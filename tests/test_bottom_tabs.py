"""Tests for slice 38: bottom tab bar (Home, Activities, Race,
Profile) - the app's primary navigation on phones.

The bar is fixed to the bottom of the viewport on narrow screens
only, shows only when a user is logged in, and highlights the tab
for the page being viewed. The Profile tab links to the user's own
public profile once they set a username; before that it links to
Settings, where the username is set.
"""

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.auth import get_user_by_email, set_username
from app.db import get_activities_for_user, insert_activity
from app.main import app


@pytest.fixture
def client(tmp_path):
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _register(client, email="alan@test.com", password="password123",
              username=None):
    client.post("/register", data={"email": email, "password": password})
    user = get_user_by_email(email)
    if username:
        set_username(user["id"], username)
    return user


def _tab_bar(r):
    """The tab bar markup, or '' when the page has no tabs."""
    start = r.text.find('<nav class="tab-bar"')
    if start == -1:
        return ""
    return r.text[start:r.text.find("</nav>", start)]


def test_tabs_show_on_dashboard_with_home_active(client):
    _register(client, username="alan")
    r = client.get("/")
    assert r.status_code == 200
    bar = _tab_bar(r)
    assert bar, "dashboard should render the tab bar"
    assert 'href="/" class="active"' in bar
    assert 'href="/activities"' in bar
    assert 'href="/race-plan"' in bar
    assert 'href="/u/alan"' in bar
    # The bar's mobile CSS is in the page, not a separate file.
    assert ".tab-bar {" in r.text
    assert "@media (max-width:640px)" in r.text


def test_tabs_hidden_when_logged_out(client):
    r = client.get("/")
    assert r.status_code == 200
    # The CSS for the bar is always in base.html; the nav itself
    # must not render when nobody is logged in.
    assert '<nav class="tab-bar"' not in r.text


def test_tabs_active_on_activities(client):
    _register(client, username="alan")
    r = client.get("/activities")
    assert r.status_code == 200
    bar = _tab_bar(r)
    assert 'href="/activities" class="active"' in bar
    assert 'href="/" class="active"' not in bar


def test_tabs_active_on_race_plan(client):
    _register(client, username="alan")
    r = client.get("/race-plan")
    assert r.status_code == 200
    bar = _tab_bar(r)
    assert 'href="/race-plan" class="active"' in bar


def test_tabs_active_on_own_profile(client):
    _register(client, username="alan")
    r = client.get("/u/alan")
    assert r.status_code == 200
    bar = _tab_bar(r)
    assert 'href="/u/alan" class="active"' in bar


def test_tabs_profile_links_to_settings_without_username(client):
    _register(client)
    r = client.get("/")
    assert r.status_code == 200
    bar = _tab_bar(r)
    assert bar, "dashboard should render the tab bar"
    assert 'href="/u/' not in bar
    assert 'href="/settings"' in bar


def test_tabs_show_on_users_search(client):
    _register(client, username="alan")
    r = client.get("/users?q=alan")
    assert r.status_code == 200
    assert _tab_bar(r)


def test_tabs_active_on_activity_detail(client):
    user = _register(client, username="alan")
    insert_activity("a-run.gpx", {
        "start_time": "2026-11-05T10:00:00", "distance_km": 10.0,
        "duration_s": 3600.0, "elev_gain_m": 100.0}, user["id"])
    activity_id = get_activities_for_user(user["id"])[0]["id"]
    r = client.get(f"/activities/{activity_id}")
    assert r.status_code == 200
    bar = _tab_bar(r)
    assert 'href="/activities" class="active"' in bar