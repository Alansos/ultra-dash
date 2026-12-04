"""Tests for the share sheet (slice 1 of 4): a share-box icon button
on the activity share-image view. On phones it opens the native
share sheet via the Web Share API (Instagram and Snapchat show up
there); browsers without Web Share get an in-page sheet with Save,
Copy Link, Copy to Clipboard, Instagram Stories, and Snapchat.
The share card itself is untouched by this slice."""

import pytest
from fastapi.testclient import TestClient

import app.db as db
import app.main as main_module
from app.main import app
from test_share_image import _register, _seed_run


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


def _viewer_html(client, query=""):
    user = _register(client)
    run = _seed_run(client, user["id"], "short.gpx", long_run=False)
    r = client.get(f"/activities/{run['id']}/share-image{query}")
    assert r.status_code == 200
    return run, r.text


def test_share_button_present_and_is_icon_button(client):
    run, html = _viewer_html(client)
    assert '<button type="button" id="share-btn"' in html
    assert 'aria-label="Share"' in html
    # The button carries the share-box icon, not a text label.
    start = html.index('id="share-btn"')
    end = html.index('</button>', start)
    assert '<svg' in html[start:end]
    assert 'viewBox="0 0 24 24"' in html[start:end]
    # The old "Download PNG" text link is gone: Save is a button
    # in the sheet now, not a text link on the page.
    assert "Download PNG" not in html


def test_share_button_carries_png_and_share_url(client):
    run, html = _viewer_html(client)
    assert (
        f'data-png-url="/activities/{run["id"]}/share-image.png'
        '?template=route&amp;style=dark"'
    ) in html
    assert f'data-file-name="tsukiyo-run-{run["id"]}.png"' in html
    assert (
        f'data-share-url="http://testserver/activities/{run["id"]}'
        '/share-image"'
    ) in html


def test_share_button_follows_template_and_style(client):
    run, html = _viewer_html(client, "?template=stats&style=transparent")
    assert (
        f'data-png-url="/activities/{run["id"]}/share-image.png'
        '?template=stats&amp;style=transparent"'
    ) in html
    assert (
        f'data-file-name="tsukiyo-run-{run["id"]}-stats-transparent.png"'
    ) in html


def test_fallback_sheet_has_all_five_options(client):
    run, html = _viewer_html(client)
    assert 'id="share-sheet"' in html
    for label in ("Save", "Copy Link", "Copy to Clipboard",
                  "Instagram Stories", "Snapchat"):
        assert label in html


def test_fallback_sheet_hidden_until_opened(client):
    run, html = _viewer_html(client)
    assert (
        '<section id="share-sheet" class="share-sheet" role="dialog" '
        'aria-modal="true" aria-label="Share options" hidden>'
    ) in html
    assert '<div id="share-backdrop" class="share-backdrop" hidden>' in html


def test_save_option_is_the_png_download(client):
    run, html = _viewer_html(client)
    assert (
        f'href="/activities/{run["id"]}/share-image.png'
        '?template=route&amp;style=dark&amp;download=1"'
    ) in html
    r = client.get(f"/activities/{run['id']}/share-image.png?download=1")
    assert r.status_code == 200
    assert r.headers["content-disposition"] == (
        f'attachment; filename="tsukiyo-run-{run["id"]}.png"')


def test_web_share_used_when_available_and_sheet_is_fallback(client):
    run, html = _viewer_html(client)
    assert "navigator.share" in html
    assert "navigator.canShare" in html
    # No Web Share: the in-page sheet opens instead.
    assert "if (!navigator.share)" in html
    # The shared file is the PNG this page shows.
    assert "new File(" in html
    assert "files: [file]" in html


def test_copy_link_and_copy_image_use_clipboard(client):
    run, html = _viewer_html(client)
    assert "navigator.clipboard.writeText" in html
    assert "ClipboardItem" in html
    assert "'image/png'" in html


def test_instagram_and_snapchat_fall_back_to_copy_image(client):
    run, html = _viewer_html(client)
    assert 'id="share-instagram"' in html
    assert 'id="share-snapchat"' in html
    # The web cannot hand an image to those apps directly, so the
    # fallback copies the image and tells the runner to paste it.
    assert "paste it into your story" in html


def test_share_card_unchanged(client):
    run, html = _viewer_html(client)
    assert "<img" in html
    assert f"/activities/{run['id']}/share-image.png" in html
    assert "Template:" in html
    assert "Save to Photos" in html


def test_share_sheet_only_on_share_image_view(client):
    user = _register(client)
    run = _seed_run(client, user["id"], "short.gpx", long_run=False)
    r = client.get(f"/activities/{run['id']}")
    assert r.status_code == 200
    assert 'id="share-btn"' not in r.text
    assert 'id="share-sheet"' not in r.text
