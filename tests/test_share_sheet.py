"""Tests for the share sheet (slice 1 of 4, mobile polish): a
full-width labeled Share button under the card on the activity
share-image view. Tapping it always opens the in-page sheet
first, on every device, with Save, Copy Link, Copy to Clipboard,
Instagram Stories, and Snapchat, plus a More options row that
opens the system share sheet (Web Share API) for anything else.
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


def test_share_button_is_a_labeled_button_under_the_card(client):
    run, html = _viewer_html(client)
    assert '<button type="button" id="share-btn"' in html
    assert 'aria-label="Share"' in html
    assert 'class="share-cta"' in html
    # The button carries the share-box icon AND a text label, and
    # sits below the card image - not a small icon in a corner.
    start = html.index('id="share-btn"')
    end = html.index('</button>', start)
    assert '<svg' in html[start:end]
    assert 'viewBox="0 0 24 24"' in html[start:end]
    assert 'Share' in html[start:end]
    assert html.index('<img') < start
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


def test_fallback_sheet_has_all_five_options_plus_more(client):
    run, html = _viewer_html(client)
    assert 'id="share-sheet"' in html
    for label in ("Save", "Copy Link", "Copy to Clipboard",
                  "Instagram Stories", "Snapchat", "More options"):
        assert label in html
    assert 'id="share-more"' in html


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


def test_share_button_opens_the_in_page_sheet_first(client):
    run, html = _viewer_html(client)
    # The button opens the in-page sheet on every device, every
    # time - it never jumps straight to the native share sheet.
    assert "btn.addEventListener('click', openSheet)" in html
    assert "shareNative" not in html
    assert "addEventListener('click', shareNative)" not in html


def test_more_options_row_triggers_system_share(client):
    run, html = _viewer_html(client)
    assert 'id="share-more"' in html
    assert "More options" in html
    # The system share (Web Share API) is only reached from the
    # More options row inside the sheet.
    assert "navigator.share" in html
    assert "navigator.canShare" in html
    # The shared file is the PNG this page shows.
    assert "new File(" in html
    assert "files: [file]" in html
    # No Web Share: the More row is hidden, the sheet still works.
    assert "if (!navigator.share)" in html
    assert "moreBtn.hidden = true" in html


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


def test_share_sheet_also_on_activity_detail(client):
    # The detail-page redesign puts the same share button + sheet
    # on the activity page, so the sheet is no longer confined to
    # the share-image view.
    user = _register(client)
    run = _seed_run(client, user["id"], "short.gpx", long_run=False)
    r = client.get(f"/activities/{run['id']}")
    assert r.status_code == 200
    assert 'id="share-btn"' in r.text
    assert 'id="share-sheet"' in r.text
    for label in ("Save", "Copy Link", "Copy to Clipboard",
                  "Instagram Stories", "Snapchat", "More options"):
        assert label in r.text
