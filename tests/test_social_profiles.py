"""Tests for slice 21: social profiles + follow.

A profile is opt-in: it only exists once the user sets a username.
No email is ever shown on a public profile.
"""

from datetime import date

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.auth import (display_name_for, get_user_by_email, get_user_by_id,
                      get_user_by_username, set_display_name, set_username)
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


def _login(client, email="alan@test.com", password="password123"):
    client.post("/login", data={"email": email, "password": password})


def _seed_run(user_id, km=20.0):
    db.insert_activity(
        f"run-{user_id}-{km}.gpx",
        {"start_time": f"{date.today()}T08:00:00", "distance_km": km,
         "duration_s": 7200.0, "elev_gain_m": 100.0},
        user_id,
    )


# ---------------------------------------------------------------------------
# Username
# ---------------------------------------------------------------------------

def test_username_migration_adds_column_and_follows_table(client):
    cols = [r[1] for r in db.get_connection().execute(
        "PRAGMA table_info(users)").fetchall()]
    assert "username" in cols
    tables = [r[0] for r in db.get_connection().execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()]
    assert "follows" in tables


def test_set_username_saves_and_lowercases(client):
    user = _register(client)
    saved = set_username(user["id"], "Alan_Runs")
    assert saved["username"] == "alan_runs"
    assert get_user_by_username("ALAN_RUNS")["id"] == user["id"]
    assert get_user_by_username("alan_runs")["email"] == "alan@test.com"


def test_set_username_bad_format_rejected(client):
    user = _register(client)
    for bad in ("ab", "a" * 21, "alan runs", "alan!", "alan@x"):
        with pytest.raises(ValueError):
            set_username(user["id"], bad)
    assert get_user_by_id(user["id"])["username"] is None


def test_set_username_duplicate_rejected_case_insensitive(client):
    alan = _register(client)
    set_username(alan["id"], "alan")
    bob = _register(client, email="bob@test.com")
    with pytest.raises(ValueError):
        set_username(bob["id"], "ALAN")
    # Setting your own current name again is fine.
    assert set_username(alan["id"], "alan")["username"] == "alan"


def test_set_username_empty_clears(client):
    user = _register(client)
    set_username(user["id"], "alan")
    assert set_username(user["id"], "  ")["username"] is None
    assert get_user_by_username("alan") is None


def test_display_name_falls_back_to_username(client):
    user = _register(client)
    set_username(user["id"], "alan")
    assert display_name_for(get_user_by_id(user["id"])) == "alan"
    set_display_name(user["id"], "Alan Lopez")
    assert display_name_for(get_user_by_id(user["id"])) == "Alan Lopez"


# ---------------------------------------------------------------------------
# Public profile page
# ---------------------------------------------------------------------------

def test_profile_page_404_unknown(client):
    assert client.get("/u/nope").status_code == 404


def test_profile_page_shows_name_and_totals_no_email(client):
    user = _register(client)
    set_display_name(user["id"], "Alan Lopez")
    set_username(user["id"], "alan")
    _seed_run(user["id"])
    r = client.get("/u/alan")
    assert r.status_code == 200
    assert "Alan Lopez" in r.text
    assert "@alan" in r.text
    assert "20.0 km" in r.text
    assert "alan@test.com" not in r.text


def test_profile_page_404_when_username_cleared(client):
    user = _register(client)
    set_username(user["id"], "alan")
    assert client.get("/u/alan").status_code == 200
    set_username(user["id"], "")
    assert client.get("/u/alan").status_code == 404


# ---------------------------------------------------------------------------
# Follow
# ---------------------------------------------------------------------------

def test_follow_requires_login(client):
    user = _register(client)
    set_username(user["id"], "alan")
    anon = TestClient(app)
    r = anon.post("/u/alan/follow", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/login"


def test_follow_then_following_button_and_count(client):
    alan = _register(client)
    set_username(alan["id"], "alan")
    bob = _register(client, email="bob@test.com")
    set_username(bob["id"], "bob")
    r = client.post("/u/alan/follow")
    assert r.status_code == 200
    assert "Following" in r.text
    assert "1 follower" in r.text
    assert db.follower_count(alan["id"]) == 1
    assert db.following_count(bob["id"]) == 1


def test_unfollow_back_to_follow(client):
    alan = _register(client)
    set_display_name(alan["id"], "Alan")
    set_username(alan["id"], "alan")
    _register(client, email="bob@test.com")
    client.post("/u/alan/follow")
    r = client.post("/u/alan/unfollow")
    assert r.status_code == 200
    assert "Follow Alan" in r.text
    assert "0 followers" in r.text
    assert db.follower_count(alan["id"]) == 0


def test_self_follow_rejected(client):
    user = _register(client)
    set_username(user["id"], "alan")
    r = client.post("/u/alan/follow")
    assert r.status_code == 200
    assert db.follower_count(user["id"]) == 0
    assert "Edit profile" in r.text  # own profile: no follow button
    assert "Following</button>" not in r.text


def test_duplicate_follow_stays_one(client):
    alan = _register(client)
    set_username(alan["id"], "alan")
    _register(client, email="bob@test.com")
    client.post("/u/alan/follow")
    client.post("/u/alan/follow")
    assert db.follower_count(alan["id"]) == 1


def test_no_following_list_card_on_profile(client):
    alan = _register(client)
    set_display_name(alan["id"], "Alan Lopez")
    set_username(alan["id"], "alan")
    bob = _register(client, email="bob@test.com")
    set_username(bob["id"], "bob")
    client.post("/u/alan/follow")
    # No Following list card on any profile, own or someone else's;
    # the list lives only on its own page behind the count link.
    for path in ("/u/bob", "/u/alan"):
        r = client.get(path)
        assert r.status_code == 200
        assert "<h2>Following</h2>" not in r.text
        assert 'class="follow-row"' not in r.text
    r = client.get("/u/bob")
    assert 'href="/u/bob/following"' in r.text
    assert 'href="/u/bob/followers"' in r.text
    r = client.get("/u/bob/following")
    assert r.status_code == 200
    assert "@alan" in r.text
    assert "Alan Lopez" not in r.text


# ---------------------------------------------------------------------------
# Settings + dashboard + sharing still works
# ---------------------------------------------------------------------------

def test_settings_username_form(client):
    user = _register(client)
    r = client.get("/settings")
    assert r.status_code == 200
    assert 'name="username"' in r.text
    r = client.post("/settings/username", data={"username": "Alan_Runs"})
    assert r.status_code == 200
    assert "Username saved." in r.text
    assert "/u/alan_runs" in r.text
    assert get_user_by_id(user["id"])["username"] == "alan_runs"


def test_share_link_still_works(client):
    from app.auth import get_or_create_share_token
    user = _register(client)
    token = get_or_create_share_token(user["id"])
    r = client.get(f"/share/{token}")
    assert r.status_code == 200
    assert "Shared training profile" in r.text


def test_dashboard_shows_public_profile_link_only_with_username(client):
    user = _register(client)
    assert "/u/alan" not in client.get("/").text
    set_username(user["id"], "alan")
    r = client.get("/")
    assert "/u/alan" in r.text