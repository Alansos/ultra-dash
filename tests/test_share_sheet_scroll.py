"""Tests for the share-sheet scroll fix: the sheet (format picker
plus six options) is taller than most viewports, desktop and
mobile alike. Before the fix it had no height cap and no
internal scrolling, so its top clipped off-screen while wheel
and touch scrolling moved the page behind it and the lower
cards/options were unreachable. The sheet now caps its height
inside the viewport (dvh with vh fallback for mobile Safari),
scrolls internally with overscroll containment, and locks body
scroll while open, restoring the exact scroll position on
close. Mobile correctness is a standing requirement."""

import pytest
from fastapi.testclient import TestClient

import app.db as db
import app.main as main_module
from app.main import app
from test_share_image import _register, _seed_run


@pytest.fixture
def client(tmp_path, monkeypatch):
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    monkeypatch.setattr(main_module, "UPLOAD_DIR", uploads)
    return TestClient(app)


def _viewer_html(client):
    user = _register(client)
    run = _seed_run(client, user["id"], "short.gpx", long_run=False)
    r = client.get(f"/activities/{run['id']}/share-image")
    assert r.status_code == 200
    return r.text


def _activity_html(client):
    user = _register(client)
    run = _seed_run(client, user["id"], "short.gpx", long_run=False)
    r = client.get(f"/activities/{run['id']}")
    assert r.status_code == 200
    return r.text


def test_sheet_height_capped_inside_viewport_with_dvh(client):
    html = _viewer_html(client)
    # vh fallback first, dvh second so mobile Safari tracks its
    # collapsing browser chrome instead of clipping the sheet.
    assert "max-height:calc(100vh - 24px)" in html
    assert "max-height:calc(100dvh - 24px)" in html
    assert html.index("max-height:calc(100vh") < html.index(
        "max-height:calc(100dvh")


def test_sheet_scrolls_internally_without_chaining(client):
    html = _viewer_html(client)
    assert "overflow-y:auto" in html
    # Scrolling at the sheet's edge must not chain to the page.
    assert "overscroll-behavior:contain" in html
    assert "-webkit-overflow-scrolling:touch" in html
    # Padding counts inside the capped height/width.
    assert "box-sizing:border-box" in html


def test_body_scroll_lock_css_present(client):
    html = _viewer_html(client)
    assert "body.share-open { overflow:hidden; }" in html


def test_open_locks_body_and_close_restores_scroll(client):
    html = _viewer_html(client)
    assert "function lockBodyScroll()" in html
    assert "function unlockBodyScroll()" in html
    assert "document.body.classList.add('share-open')" in html
    assert "document.body.classList.remove('share-open')" in html
    # iOS Safari needs the fixed-body pin, not just overflow.
    assert "document.body.style.position = 'fixed'" in html
    assert "window.scrollTo(0, y)" in html
    # Open locks, close unlocks: every close path (backdrop,
    # close button, Escape, Save, More options) funnels through
    # closeSheet, so the lock always releases.
    open_fn = html[html.index("function openSheet()"):]
    open_fn = open_fn[:open_fn.index("function closeSheet()")]
    assert "lockBodyScroll()" in open_fn
    close_fn = html[html.index("function closeSheet()"):]
    close_fn = close_fn[:close_fn.index("async function fetchPngBlob")]
    assert "unlockBodyScroll()" in close_fn


def test_activity_page_sheet_has_same_scroll_fix(client):
    # The sheet is included on the activity detail page too
    # (where the bug was filmed), not just the share-image view.
    html = _activity_html(client)
    assert 'id="share-sheet"' in html
    assert "max-height:calc(100dvh - 24px)" in html
    assert "overscroll-behavior:contain" in html
    assert "function lockBodyScroll()" in html
