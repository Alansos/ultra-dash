"""Tests for the viewport fix: without a viewport meta tag, mobile
browsers render the page at a desktop-width layout viewport (~980px)
and shrink it to fit, so the phone shows a squeezed desktop page
and the 640px stacking media query never fires. With the tag, the
layout viewport is the device width and the mobile CSS applies."""

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.auth import get_or_create_share_token, get_user_by_email
from app.db import insert_activity
from app.main import app


@pytest.fixture
def client(tmp_path):
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


VIEWPORT_META = ('<meta name="viewport" content="width=device-width, '
                 'initial-scale=1, viewport-fit=cover">')


def test_landing_has_viewport_meta(client):
    r = client.get("/")
    assert r.status_code == 200
    assert VIEWPORT_META in r.text


def test_auth_pages_have_viewport_meta(client):
    # login.html and register.html are standalone pages with their
    # own <head> - they do not extend base.html, so they need the
    # tag in their own files. A new user lands on these first.
    for path in ("/login", "/register"):
        r = client.get(path)
        assert r.status_code == 200
        assert VIEWPORT_META in r.text


def _setup_shared_user(client):
    client.post("/register", data={"email": "alan@test.com",
                                   "password": "password123"})
    user = get_user_by_email("alan@test.com")
    insert_activity("a-run.gpx", {
        "start_time": "2026-11-05T10:00:00", "distance_km": 10.0,
        "duration_s": 3600.0, "elev_gain_m": 100.0}, user["id"])
    token = get_or_create_share_token(user["id"])
    client.get("/logout")  # prove the page needs no login
    return token


def test_share_page_has_viewport_meta(client):
    # share.html is standalone too, and it is a public page people
    # open from a link on their phone.
    token = _setup_shared_user(client)
    r = client.get(f"/share/{token}")
    assert r.status_code == 200
    assert VIEWPORT_META in r.text

def test_landing_grids_stack_on_mobile(client):
    # The fade section and the race-results row were inline two/three-column
    # grids with no breakpoint: on a phone the fade copy squeezed to half
    # the screen. Both now carry a class with a 640px stacking rule.
    r = client.get("/")
    assert r.status_code == 200
    assert 'class="fade-grid"' in r.text
    assert 'class="race-grid"' in r.text
    assert "grid-template-columns:1fr" in r.text
