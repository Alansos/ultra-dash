"""Tests for the activity detail page redesign: a clean title plus
hero stats (Distance, Pace, Time), the route map on the page, and
a Share button that opens the same in-page share sheet as the
share-image page. No activity name is stored anywhere, so the
title stays "Run - <date>". The old "Share image" text links are
gone - sharing is a button now."""

import re

import pytest
from fastapi.testclient import TestClient

import app.db as db
import app.main as main_module
from app.db import get_activities_for_user, insert_activity
from app.main import app
from test_multi_day import _race_30h
from test_share_image import _gpx_text, _register, _seed_run

SHEET_LABELS = ("Save", "Copy Link", "Copy to Clipboard",
                "Instagram Stories", "Snapchat", "More options")


@pytest.fixture
def client(tmp_path, monkeypatch):
    """Point the app at a throwaway SQLite file and start fresh, with
    uploads going to a throwaway dir too."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    monkeypatch.setattr(main_module, "UPLOAD_DIR", uploads)
    return TestClient(app)


def _detail_html(client, run_id):
    r = client.get(f"/activities/{run_id}")
    assert r.status_code == 200
    return r.text


def _seed_no_gps(client, user_id):
    """An activity whose stored file has no track points at all -
    the honest no-GPS case (a treadmill run, or a file whose
    points carry no position)."""
    path = db.upload_path(main_module.UPLOAD_DIR, user_id, "nogps.gpx")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_gpx_text([]), encoding="utf-8")
    insert_activity(
        "nogps.gpx",
        {"start_time": "2026-09-27T08:00:00", "distance_km": 20.0,
         "duration_s": 7200.0, "elev_gain_m": 100.0},
        user_id,
    )
    return get_activities_for_user(user_id)[0]


# --- (a) title + hero stats + share button, no text links ---

def test_detail_renders_title_and_hero_stats(client):
    user = _register(client)
    run = _seed_run(client, user["id"], "short.gpx", long_run=False)
    html = _detail_html(client, run["id"])
    assert "Run \u2014 2026-09-27" in html
    assert 'class="stats hero-stats"' in html
    hero = html[html.index('class="stats hero-stats"'):
                html.index('class="stats stats-secondary"')]
    labels = re.findall(r'class="stat-label">([^<]+)<', hero)
    assert labels == ["Distance", "Pace", "Time"]
    nums = re.findall(r'class="stat-num">([^<]+)<', hero)
    assert len(nums) == 3
    assert all(n.strip() and n.strip() != "\u2014" for n in nums)
    # Secondary stats sit below the hero row, with the explainer.
    assert "Elev gain" in html
    assert "NGP is your pace adjusted for hills" in html
    # Back links stay; the old share text links are gone.
    assert "All activities" in html
    assert "Dashboard" in html
    assert "Share image" not in html
    assert "Share image (transparent)" not in html


def test_detail_share_button_carries_route_png(client):
    user = _register(client)
    run = _seed_run(client, user["id"], "short.gpx", long_run=False)
    html = _detail_html(client, run["id"])
    assert '<button type="button" id="share-btn"' in html
    assert 'class="share-cta"' in html
    start = html.index('id="share-btn"')
    end = html.index("</button>", start)
    assert "<svg" in html[start:end]
    assert "Share" in html[start:end]
    assert (
        f'data-png-url="/activities/{run["id"]}/share-image.png'
        '?template=route"'
    ) in html
    assert f'data-file-name="tsukiyo-run-{run["id"]}.png"' in html
    assert (
        f'data-share-url="http://testserver/activities/{run["id"]}'
        '/share-image"'
    ) in html


# --- (b) the shared sheet partial is on both pages ---

def test_share_sheet_on_detail_and_share_image_pages(client):
    user = _register(client)
    run = _seed_run(client, user["id"], "short.gpx", long_run=False)
    for url in (f"/activities/{run['id']}",
                f"/activities/{run['id']}/share-image"):
        r = client.get(url)
        assert r.status_code == 200
        assert 'id="share-sheet"' in r.text
        assert 'id="share-backdrop"' in r.text
        for label in SHEET_LABELS:
            assert label in r.text, f"{label} missing on {url}"
        assert 'id="share-more"' in r.text
        # The button opens the in-page sheet first, never the
        # native sheet directly, on either page.
        assert "btn.addEventListener('click', openSheet)" in r.text
        assert "shareNative" not in r.text


def test_detail_share_save_is_the_route_png_download(client):
    user = _register(client)
    run = _seed_run(client, user["id"], "short.gpx", long_run=False)
    html = _detail_html(client, run["id"])
    assert (
        f'href="/activities/{run["id"]}/share-image.png'
        '?template=route&amp;style=dark&amp;download=1"'
    ) in html


# --- (c) route map with GPS, honest text state without ---

def test_route_map_present_when_activity_has_gps(client):
    user = _register(client)
    run = _seed_run(client, user["id"], "short.gpx", long_run=False)
    html = _detail_html(client, run["id"])
    assert (
        f'<img src="/activities/{run["id"]}/share-image.png'
        '?template=route"'
    ) in html
    assert "No GPS track for this run" not in html
    # The map links to the full share-image page.
    assert (
        f'href="/activities/{run["id"]}/share-image?template=route"'
    ) in html
    r = client.get(f"/activities/{run['id']}/share-image.png?template=route")
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/png"


def test_no_gps_text_state_without_map_image(client):
    user = _register(client)
    run = _seed_no_gps(client, user["id"])
    html = _detail_html(client, run["id"])
    assert (
        "No GPS track for this run - the share image will show "
        "stats only."
    ) in html
    assert f'<img src="/activities/{run["id"]}/share-image.png' not in html
    # Sharing still works from the no-GPS page: the PNG itself
    # renders its own stats-only state.
    assert '<button type="button" id="share-btn"' in html
    r = client.get(f"/activities/{run['id']}/share-image.png?template=route")
    assert r.status_code == 200


# --- (d) existing detail-page behavior still passes ---

def test_detail_keeps_pr_banner(client):
    user = _register(client)
    insert_activity(
        "pr50k.gpx",
        {"start_time": "2026-11-01T08:00:00", "distance_km": 50.0,
         "duration_s": 21600.0, "elev_gain_m": 100.0},
        user["id"],
    )
    run_id = get_activities_for_user(user["id"])[0]["id"]
    html = _detail_html(client, run_id)
    assert "Personal record" in html
    assert "your fastest 50K" in html


def test_detail_keeps_fade_card_and_ai_feedback(client):
    user = _register(client)
    run = _seed_run(client, user["id"], "long.gpx", long_run=True)
    html = _detail_html(client, run["id"])
    assert "Fade:" in html
    assert "First half" in html
    assert "Second half" in html
    assert "AI feedback" in html
    assert "Get AI feedback" in html


def test_detail_keeps_multi_day_table(client):
    user = _register(client)
    insert_activity("old100.gpx", _race_30h(), user["id"])
    run_id = get_activities_for_user(user["id"])[0]["id"]
    html = _detail_html(client, run_id)
    assert "Per-day breakdown" in html
    assert "Day 1" in html
    assert "Day 2" in html
    assert "Fade vs day 1" in html
