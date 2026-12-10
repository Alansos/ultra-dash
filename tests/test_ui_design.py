"""Tests for the Tsukiyo makeover: every page carries the 月 mark +
TSUKIYO wordmark, and ice-blue stays the data accent. (Slice 20's
fade-mark identity is superseded - the mark is now the kanji.)"""

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.auth import get_or_create_share_token, get_user_by_email, set_username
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


def test_all_pages_carry_wordmark(client):
    _register(client)
    for path in ("/", "/activities", "/settings", "/login", "/register"):
        r = client.get(path)
        assert r.status_code == 200
        assert "TSUKIYO" in r.text
        assert "月" in r.text
        assert "ULTRA DASH" not in r.text


def test_public_profile_carries_wordmark(client):
    user = _register(client)
    set_username(user["id"], "alan")
    r = client.get("/u/alan")
    assert r.status_code == 200
    assert "TSUKIYO" in r.text
    assert "月" in r.text
    assert "@alan" in r.text


def test_share_page_carries_wordmark(client):
    user = _register(client)
    token = get_or_create_share_token(user["id"])
    r = client.get(f"/share/{token}")
    assert r.status_code == 200
    assert "TSUKIYO" in r.text
    assert "月" in r.text
    assert "Shared training profile" in r.text


def test_login_page_carries_wordmark_anonymous(client):
    anon = TestClient(app)
    r = anon.get("/login")
    assert r.status_code == 200
    assert "TSUKIYO" in r.text
    assert "月" in r.text


def test_dashboard_profile_link_with_and_without_username(client):
    user = _register(client)
    r = client.get("/")
    assert "TSUKIYO" in r.text
    assert "/u/alan" not in r.text
    set_username(user["id"], "alan")
    r = client.get("/")
    assert "TSUKIYO" in r.text
    assert "/u/alan" in r.text


def test_ice_blue_is_the_data_accent(client):
    _register(client)
    r = client.get("/")
    assert r.status_code == 200
    assert "月" in r.text
    assert "#8FB6E4" in r.text
    assert "#BEF264" not in r.text


def test_dashboard_sleep_score_bars(client):
    user = _register(client)
    db.upsert_sleep(user["id"], [
        {"date": "2026-11-25", "total_minutes": 400, "deep_minutes": 60,
         "light_minutes": 220, "rem_minutes": 80, "awake_minutes": 10,
         "avg_hr": 49, "score": 55},
        {"date": "2026-11-26", "total_minutes": 443, "deep_minutes": 70,
         "light_minutes": 240, "rem_minutes": 90, "awake_minutes": 15,
         "avg_hr": 48, "score": 82},
    ])
    r = client.get("/")
    assert r.status_code == 200
    assert "Last night score" in r.text
    assert "7-day avg score" in r.text
    assert "score-bar" in r.text
    assert "score-good" in r.text  # last night 82
    assert "score-fair" in r.text  # 7-day avg (55 + 82) / 2 = 68
    assert "width: 82%" in r.text
    assert "width: 68%" in r.text
