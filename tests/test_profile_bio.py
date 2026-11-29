"""Tests for slice 35: profile bio.

A short bio (280 chars max) set in Settings, shown as plain text under
the name on the public profile. Empty clears it; nothing renders when
unset; markup in the bio is escaped, never rendered as HTML.
"""

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.auth import (get_user_by_email, get_user_by_id, set_bio,
                      set_username)
from app.main import app

AJAX = {"X-Requested-With": "XMLHttpRequest"}


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _register(client, email="alan@test.com", password="password123"):
    client.post("/register", data={"email": email, "password": password})
    return get_user_by_email(email)


def test_bio_migration_adds_column(client):
    cols = [r[1] for r in db.get_connection().execute(
        "PRAGMA table_info(users)").fetchall()]
    assert "bio" in cols


def test_set_bio_saves(client):
    user = _register(client)
    saved = set_bio(user["id"], "Ultra runner, chasing Badwater by 2028.")
    assert saved["bio"] == "Ultra runner, chasing Badwater by 2028."
    assert get_user_by_id(user["id"])["bio"] == (
        "Ultra runner, chasing Badwater by 2028.")


def test_set_bio_over_limit_rejected(client):
    user = _register(client)
    with pytest.raises(ValueError):
        set_bio(user["id"], "x" * 281)
    assert get_user_by_id(user["id"])["bio"] is None
    assert set_bio(user["id"], "x" * 280)["bio"] == "x" * 280


def test_set_bio_empty_clears(client):
    user = _register(client)
    set_bio(user["id"], "Ultra runner.")
    assert set_bio(user["id"], "   ")["bio"] is None
    assert get_user_by_id(user["id"])["bio"] is None


def test_bio_shows_on_public_profile(client):
    user = _register(client)
    set_username(user["id"], "alan")
    set_bio(user["id"], "Ultra runner, chasing Badwater by 2028.")
    r = client.get("/u/alan")
    assert r.status_code == 200
    assert "Ultra runner, chasing Badwater by 2028." in r.text


def test_bio_absent_when_unset(client):
    user = _register(client)
    set_username(user["id"], "alan")
    r = client.get("/u/alan")
    assert r.status_code == 200
    assert "Ultra runner, chasing Badwater by 2028." not in r.text


def test_bio_is_escaped_on_public_profile(client):
    user = _register(client)
    set_username(user["id"], "alan")
    set_bio(user["id"], "<script>alert(1)</script>")
    r = client.get("/u/alan")
    assert r.status_code == 200
    # The raw bio must never appear as markup (base.html itself has a
    # <script> tag for the quick-save JS, so check the full bio string).
    assert "<script>alert(1)</script>" not in r.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in r.text


def test_settings_page_shows_bio_field(client):
    user = _register(client)
    set_bio(user["id"], "Ultra runner.")
    r = client.get("/settings")
    assert r.status_code == 200
    assert 'name="bio"' in r.text
    assert 'maxlength="280"' in r.text
    assert "Ultra runner." in r.text


def test_bio_route_saves_via_ajax(client):
    user = _register(client)
    r = client.post("/settings/bio", data={"bio": "Ultra runner."},
                    headers=AJAX)
    assert r.status_code == 200
    assert r.json()["ok"] is True
    assert r.json()["message"] == "Bio saved."
    assert get_user_by_id(user["id"])["bio"] == "Ultra runner."


def test_bio_route_redirects_without_ajax(client):
    user = _register(client)
    r = client.post("/settings/bio", data={"bio": "Ultra runner."},
                    follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/settings"
    assert get_user_by_id(user["id"])["bio"] == "Ultra runner."


def test_bio_route_requires_login(client):
    anon = TestClient(app)
    r = anon.post("/settings/bio", data={"bio": "Hi"},
                  follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/login"