"""Tests for the privacy + terms pages: both are public, both return
200, and the landing footer links to them (it used to be plain spans).
Content stays plain and true: one cookie (the login session), COROS
tokens stored in the database, account deletion removes the data."""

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


def _register(client):
    client.post("/register", data={"email": "alan@test.com", "password": "password123"})
    return get_user_by_email("alan@test.com")


# --- Privacy ---

def test_privacy_page_public(client):
    r = client.get("/privacy")
    assert r.status_code == 200
    assert "What Tsukiyo stores" in r.text
    assert "COROS" in r.text
    assert "stored in the database" in r.text
    assert "login session cookie" in r.text
    assert "no tracking cookies" in r.text
    assert "never sold" in r.text
    assert "delete your account" in r.text
    assert "salted hash" in r.text


def test_privacy_page_logged_in_keeps_nav(client):
    _register(client)
    r = client.get("/privacy")
    assert r.status_code == 200
    assert "tab-bar" in r.text  # logged-in sidebar/tab bar still renders
    assert "What Tsukiyo stores" in r.text


# --- Terms ---

def test_terms_page_public(client):
    r = client.get("/terms")
    assert r.status_code == 200
    assert "provided as-is" in r.text
    assert "delete your account" in r.text
    assert "not medical advice" in r.text
    assert "COROS sync depends on COROS" in r.text


def test_terms_page_logged_in_keeps_nav(client):
    _register(client)
    r = client.get("/terms")
    assert r.status_code == 200
    assert "tab-bar" in r.text
    assert "provided as-is" in r.text


# --- Footer links ---

def test_landing_footer_links_to_privacy_and_terms(client):
    r = client.get("/")
    assert r.status_code == 200
    assert 'href="/privacy"' in r.text
    assert 'href="/terms"' in r.text


def test_legal_pages_link_back_home(client):
    for path in ("/privacy", "/terms"):
        r = client.get(path)
        assert r.status_code == 200
        assert 'href="/"' in r.text
