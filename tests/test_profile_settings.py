"""Tests for the profile + settings page (slice 16): display name with
an email fallback, a time-aware greeting on the dashboard, and changing
the password from settings."""

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.auth import (
    change_password,
    display_name_for,
    get_user_by_email,
    get_user_by_id,
    set_display_name,
    verify_password,
)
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


# --- display_name_for + setters ---

def test_migration_adds_display_name_column(tmp_path):
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    conn = db.get_connection()
    cols = [r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
    conn.close()
    assert "display_name" in cols


def test_display_name_for_falls_back_to_email_name():
    assert display_name_for({"email": "alan@test.com", "display_name": None}) == "alan"
    assert display_name_for({"email": "alan@test.com"}) == "alan"
    assert display_name_for({"email": "", "display_name": None}) == ""
    assert display_name_for(None) == ""


def test_display_name_for_uses_stored_name():
    user = {"email": "alan@test.com", "display_name": "  Alan  "}
    assert display_name_for(user) == "Alan"


def test_display_name_for_blank_stored_falls_back():
    user = {"email": "alan@test.com", "display_name": "   "}
    assert display_name_for(user) == "alan"


def test_set_display_name_saves_and_strips(client):
    user = _register(client)
    updated = set_display_name(user["id"], "  Alan  ")
    assert updated["display_name"] == "Alan"
    assert get_user_by_id(user["id"])["display_name"] == "Alan"


def test_set_display_name_empty_clears(client):
    user = _register(client)
    set_display_name(user["id"], "Alan")
    updated = set_display_name(user["id"], "   ")
    assert updated["display_name"] is None
    assert display_name_for(get_user_by_id(user["id"])) == "alan"


def test_set_display_name_too_long_rejected(client):
    user = _register(client)
    set_display_name(user["id"], "Alan")
    with pytest.raises(ValueError):
        set_display_name(user["id"], "x" * 51)
    assert get_user_by_id(user["id"])["display_name"] == "Alan"


# --- settings page ---

def test_settings_requires_login(client):
    r = client.get("/settings", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/login"


def test_settings_page_shows_email_and_name(client):
    _register(client)
    r = client.get("/settings")
    assert r.status_code == 200
    assert "alan@test.com" in r.text
    assert "alan" in r.text
    assert "Display name" in r.text
    assert "Change password" in r.text


def test_post_display_name_updates_greeting(client):
    _register(client)
    r = client.post("/settings/display-name", data={"display_name": "Alan"},
                    follow_redirects=False)
    assert r.status_code == 303
    r = client.get("/settings")
    assert "Display name saved." in r.text
    r = client.get("/")
    assert r.status_code == 200
    assert "Hello, Alan" in r.text
    assert 'id="greeting"' in r.text
    assert 'data-name="Alan"' in r.text
    assert "Good morning" in r.text  # time-aware greeting script
    assert "Good evening" in r.text


def test_post_display_name_empty_clears_to_fallback(client):
    _register(client)
    client.post("/settings/display-name", data={"display_name": "Alan"})
    client.post("/settings/display-name", data={"display_name": ""})
    r = client.get("/")
    assert "Hello, alan" in r.text


def test_post_display_name_too_long_shows_error(client):
    _register(client)
    client.post("/settings/display-name", data={"display_name": "x" * 51},
                follow_redirects=False)
    r = client.get("/settings")
    assert "50 characters or fewer" in r.text
    r = client.get("/")
    assert "Hello, alan" in r.text


def test_display_name_html_escaped(client):
    _register(client)
    client.post("/settings/display-name", data={"display_name": "<b>Bob</b>"})
    r = client.get("/")
    assert "&lt;b&gt;Bob&lt;/b&gt;" in r.text
    assert "<b>Bob</b>" not in r.text


# --- change password ---

def test_change_password_wrong_current_rejected(client):
    user = _register(client)
    with pytest.raises(ValueError):
        change_password(user["id"], "wrongpass", "newpass456", "newpass456")
    stored = get_user_by_email("alan@test.com")
    assert verify_password("password123", stored["password_hash"])


def test_change_password_success(client):
    user = _register(client)
    change_password(user["id"], "password123", "newpass456", "newpass456")
    stored = get_user_by_email("alan@test.com")
    assert not verify_password("password123", stored["password_hash"])
    assert verify_password("newpass456", stored["password_hash"])


def test_change_password_via_settings_page(client):
    _register(client)
    r = client.post("/settings/password", data={
        "current_password": "password123",
        "new_password": "newpass456",
        "confirm_password": "newpass456",
    }, follow_redirects=False)
    assert r.status_code == 303
    r = client.get("/settings")
    assert "Password changed." in r.text
    client.get("/logout")
    r = client.post("/login", data={"email": "alan@test.com", "password": "password123"},
                    follow_redirects=False)
    assert r.status_code == 400
    r = client.post("/login", data={"email": "alan@test.com", "password": "newpass456"},
                    follow_redirects=False)
    assert r.status_code == 303


def test_change_password_wrong_current_via_page(client):
    _register(client)
    client.post("/settings/password", data={
        "current_password": "wrongpass",
        "new_password": "newpass456",
        "confirm_password": "newpass456",
    }, follow_redirects=False)
    r = client.get("/settings")
    assert "Current password is incorrect." in r.text
    client.get("/logout")
    r = client.post("/login", data={"email": "alan@test.com", "password": "password123"},
                    follow_redirects=False)
    assert r.status_code == 303


def test_change_password_mismatch_rejected(client):
    user = _register(client)
    with pytest.raises(ValueError):
        change_password(user["id"], "password123", "newpass456", "different")
    stored = get_user_by_email("alan@test.com")
    assert verify_password("password123", stored["password_hash"])


def test_change_password_empty_new_rejected(client):
    user = _register(client)
    with pytest.raises(ValueError):
        change_password(user["id"], "password123", "   ", "   ")
    stored = get_user_by_email("alan@test.com")
    assert verify_password("password123", stored["password_hash"])

def test_settings_page_has_log_out_link(client):
    # The sidebar (with the only Log out link) is hidden on phones, so
    # Settings carries a Log out button reachable from the mobile tab bar
    # via Profile -> Edit profile.
    _register(client)
    r = client.get("/settings")
    assert r.status_code == 200
    assert 'href="/logout"' in r.text
    assert "Log out" in r.text
