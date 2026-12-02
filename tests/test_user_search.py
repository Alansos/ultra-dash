"""Tests for user search + 'Logged in as' showing the username.

Search only ever lists users with a public username set (NULL username
= no public profile, never shown). An empty query shows a prompt, not
every user. The dashboard 'Logged in as' line shows @username when one
is set, else the display name, else the email local part.
"""

from fastapi.testclient import TestClient

import app.db as db
from app.auth import (get_user_by_email, get_user_by_id, login_name_for,
                      search_users, set_display_name, set_username)
from app.main import app


import pytest


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _register(client, email="alan@test.com", password="password123"):
    client.post("/register", data={"email": email, "password": password})
    return get_user_by_email(email)


def _login(client, email="alan@test.com", password="password123"):
    client.post("/login", data={"email": email, "password": password})


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------

def test_search_finds_by_username_substring(client):
    alan = _register(client)
    set_username(alan["id"], "alan")
    bob = _register(client, email="bob@test.com")
    set_username(bob["id"], "bobby")
    r = client.get("/users", params={"q": "ala"})
    assert r.status_code == 200
    assert "/u/alan" in r.text
# Bobby is the logged-in viewer here, so the sidebar links to
# his profile - scope the absence check to the main content.
    content = r.text.split("</aside>", 1)[1].split(
        '<nav class="tab-bar"', 1)[0]
    assert "/u/bobby" not in content


def test_search_finds_by_display_name(client):
    alan = _register(client)
    set_display_name(alan["id"], "Alan Lopez")
    set_username(alan["id"], "alan")
    r = client.get("/users", params={"q": "lopez"})
    assert r.status_code == 200
    assert "/u/alan" in r.text
    assert "Alan Lopez" in r.text


def test_search_is_case_insensitive(client):
    alan = _register(client)
    set_username(alan["id"], "alan")
    r = client.get("/users", params={"q": "ALAN"})
    assert r.status_code == 200
    assert "/u/alan" in r.text


def test_search_hides_users_without_username(client):
    alan = _register(client)
    set_username(alan["id"], "alan")
    carl = _register(client, email="carl@test.com")
    set_display_name(carl["id"], "Alan Clone")
    # Carl has no username: his display name matches, but he must
    # never appear in search results. (Carl is the logged-in viewer,
    # so his display name shows in the sidebar foot - scope the
    # absence checks to the main content.)
    r = client.get("/users", params={"q": "alan"})
    assert r.status_code == 200
    content = r.text.split("</aside>", 1)[1].split(
        '<nav class="tab-bar"', 1)[0]
    assert "Alan Clone" not in content
    assert "carl@test.com" not in content
    assert "/u/alan" in r.text


def test_search_empty_query_returns_no_results(client):
    alan = _register(client)
    set_username(alan["id"], "alan")
    r = client.get("/users")
    assert r.status_code == 200
    # Alan is the logged-in viewer, so the sidebar links to his
# profile - scope the absence check to the page content.
    content = r.text.split("</aside>", 1)[1].split(
        '<nav class="tab-bar"', 1)[0]
    assert "/u/alan" not in content
    assert "Search for other runners" in r.text
    r = client.get("/users", params={"q": "   "})
    content = r.text.split("</aside>", 1)[1].split(
        '<nav class="tab-bar"', 1)[0]
    assert "/u/alan" not in content


def test_search_no_match_message(client):
    alan = _register(client)
    set_username(alan["id"], "alan")
    r = client.get("/users", params={"q": "zzzz"})
    assert r.status_code == 200
    assert "No runners found" in r.text


def test_search_is_public_no_login_needed(client):
    alan = _register(client)
    set_username(alan["id"], "alan")
    anon = TestClient(app)
    r = anon.get("/users", params={"q": "alan"})
    assert r.status_code == 200
    assert "/u/alan" in r.text


def test_search_users_function_caps_results(client):
    for i in range(5):
        user = _register(client, email=f"runner{i}@test.com")
        set_username(user["id"], f"runner{i}")
    assert len(search_users("runner")) == 5
    assert len(search_users("runner", limit=2)) == 2
    assert search_users("") == []
    assert search_users("   ") == []


def test_header_search_box_on_dashboard(client):
    _register(client)
    r = client.get("/")
    assert r.status_code == 200
    assert 'action="/users"' in r.text
    assert 'name="q"' in r.text


# ---------------------------------------------------------------------------
# Logged in as username
# ---------------------------------------------------------------------------

def test_dashboard_logged_in_as_username(client):
    user = _register(client)
    set_display_name(user["id"], "Alan Lopez")
    set_username(user["id"], "alan")
    r = client.get("/")
    assert r.status_code == 200
    assert "@alan" in r.text
    assert "alan@test.com" not in r.text


def test_dashboard_logged_in_falls_back_to_display_name(client):
    user = _register(client)
    set_display_name(user["id"], "Alan Lopez")
    r = client.get("/")
    assert "Alan Lopez" in r.text
    assert "alan@test.com" not in r.text


def test_dashboard_logged_in_falls_back_to_email_name(client):
    _register(client)
    r = client.get("/")
    assert 'data-name="alan"' in r.text
    assert "alan@test.com" not in r.text


def test_login_name_for_prefers_username(client):
    user = _register(client)
    set_display_name(user["id"], "Alan Lopez")
    set_username(user["id"], "alan")
    assert login_name_for(get_user_by_id(user["id"])) == "@alan"
    set_username(user["id"], "")
    assert login_name_for(get_user_by_id(user["id"])) == "Alan Lopez"


def test_dashboard_greeting_still_uses_display_name(client):
    user = _register(client)
    set_display_name(user["id"], "Alan Lopez")
    set_username(user["id"], "alan")
    r = client.get("/")
    # The greeting keeps display_name_for (display name first);
    # only the 'Logged in as' line switches to the username.
    assert 'data-name="Alan Lopez"' in r.text