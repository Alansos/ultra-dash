"""Tests for the mobile top safe area: on an iPhone the dashboard
greeting rendered underneath the Dynamic Island / status bar, so
only the bottom half of the text was visible. The page needs top
padding that includes env(safe-area-inset-top) on small screens.
Desktop has no safe-area inset, so env() resolves to 0 there and
the desktop padding must stay unchanged."""

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.main import app


@pytest.fixture
def client(tmp_path):
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _dashboard_html(client):
    client.post("/register", data={"email": "alan@test.com",
                                   "password": "password123"})
    r = client.get("/")
    assert r.status_code == 200
    return r.text


def test_dashboard_has_safe_area_top_padding(client):
    html = _dashboard_html(client)
    # The mobile .main-inner rule adds the iOS top safe-area inset
    # on top of the 20px base padding.
    assert "env(safe-area-inset-top)" in html
    assert "padding:calc(20px + env(safe-area-inset-top)) 16px 32px" in html


def test_dashboard_greeting_still_renders(client):
    html = _dashboard_html(client)
    assert 'id="greeting"' in html
    # display name falls back to the email prefix for a fresh user.
    assert "Hello, alan" in html


def test_viewport_fit_cover_present(client):
    # viewport-fit=cover is what makes the safe-area insets
    # non-zero in a full-screen iOS PWA.
    html = _dashboard_html(client)
    assert "viewport-fit=cover" in html


def test_desktop_padding_unchanged(client):
    # Desktop .main-inner padding has no safe-area term: env()
    # resolves to 0 on desktop, so the desktop rule must stay as-is.
    html = _dashboard_html(client)
    assert "padding:28px 36px 40px" in html
