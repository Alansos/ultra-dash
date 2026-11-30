"""Tests for slice 37: landing page with a background-video hero.

Logged-out / renders a full-bleed video hero (autoplay, muted, loop,
playsinline) with a big uppercase statement and one short line over
it, then one capability per section with spec numbers as callouts.
No slideshow anywhere: the video is the hero.
"""

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.main import app


@pytest.fixture
def client(tmp_path):
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def test_logged_out_landing_has_video_hero(client):
    r = client.get("/")
    assert r.status_code == 200
    assert ('<video autoplay muted loop playsinline '
            'poster="/static/video/hero-poster.jpg">' in r.text)
    assert 'src="/static/video/hero.mp4"' in r.text
    # The Vertix grammar: one big statement + one short line.
    assert "Training for ultrarunners" in r.text
    assert "numbers that decide a 100-mile race" in r.text
    assert 'href="/register"' in r.text
    assert 'href="/login"' in r.text


def test_landing_has_no_slideshow(client):
    r = client.get("/")
    assert "slideshow" not in r.text.lower()
    assert 'class="slide' not in r.text
    assert "carousel" not in r.text.lower()


def test_landing_spec_strip(client):
    r = client.get("/")
    for spec in ("50K", "100 MI", "200 MI"):
        assert spec in r.text
    # The capability cards are still there, one idea each.
    for card in ("Night fade", "Fuel log", "Descent load",
                 "Flat 50K predictor", "Race execution plans",
                 "Fitness, fatigue, form", "Syncs with COROS"):
        assert card in r.text


def test_hero_video_files_served(client):
    r = client.get("/static/video/hero.mp4")
    assert r.status_code == 200
    assert "video/mp4" in r.headers["content-type"]
    assert len(r.content) > 1_000_000
    r = client.get("/static/video/hero-poster.jpg")
    assert r.status_code == 200
    assert "image/jpeg" in r.headers["content-type"]
    assert len(r.content) > 10_000


def test_reduced_motion_hides_video(client):
    # With reduced motion preferred the poster is the hero: the
    # video element is hidden by CSS, not by JS.
    r = client.get("/")
    assert "prefers-reduced-motion" in r.text