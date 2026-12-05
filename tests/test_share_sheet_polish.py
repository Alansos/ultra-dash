"""Tests for the share-sheet polish slice: two fixes to the in-page
share sheet.

(a) Save no longer follows the plain download link on iOS, where
Safari / the PWA opens a file-preview screen instead of saving to
Photos. Save now shares the PNG as a file through the Web Share
API when the browser can share files (iOS shows the native sheet
with "Save Image" one tap away, straight to Photos), and falls
back to the plain download link when file sharing is not
supported or the share fails, so Save still downloads on desktop
and Android.

(b) The format picker shows a thumbnail preview of the rendered
card for each of the six formats - the actual PNG for that
format, lazy-loaded - alongside the name and subtitle, so the
runner can see each card before picking it.
"""

import re

import pytest
from fastapi.testclient import TestClient

import app.db as db
import app.main as main_module
from app.main import app
from test_share_image import _register, _seed_run

TEMPLATES = ("route", "stats", "minimal", "fade", "fuel", "story")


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


def _detail_html(client):
    user = _register(client)
    run = _seed_run(client, user["id"], "short.gpx", long_run=False)
    r = client.get(f"/activities/{run['id']}")
    assert r.status_code == 200
    return run, r.text


def _format_button_inner(html, template):
    """The inner HTML of one format-picker button."""
    m = re.search(
        r'<button[^>]*data-template="' + template + r'"[^>]*>(.*?)</button>',
        html, re.S)
    assert m, f"no format button for {template}"
    return m.group(1)


# --- (a) Save shares the file when it can, downloads otherwise ----


def test_save_shares_file_when_can_share(client):
    run, html = _detail_html(client)
    # The Save handler fetches the current format's PNG as a blob,
    # builds a File from it, and shares it only when canShare says
    # the browser can share files - the iOS path to "Save Image".
    assert "navigator.canShare({ files: [file] })" in html
    assert "navigator.share({ files: [file] })" in html
    assert "new File([blob], fileName, { type: 'image/png' })" in html
    # The share path is wired to the Save row, not just to More
    # options: the Save link's own click handler does the share.
    save_handler = html.index("saveLink.addEventListener('click'")
    assert "navigator.share({ files: [file] })" in html[save_handler:]


def test_save_falls_back_to_download_link(client):
    run, html = _detail_html(client)
    # The Save row is still a download link to the current
    # format's PNG, so the fallback has somewhere to go.
    assert (
        f'href="/activities/{run["id"]}/share-image.png'
        '?template=route&amp;style=dark&amp;download=1"'
    ) in html
    assert 'id="share-save"' in html
    # The fallback re-uses that link: a temporary anchor pointed
    # at the Save link's href, clicked to trigger the download.
    assert "fallback.href = saveLink.getAttribute('href')" in html
    assert "setAttribute('download', fileName)" in html
    assert "fallback.click()" in html
    # A cancelled share leaves the sheet alone instead of
    # dropping into the download.
    assert "err.name === 'AbortError'" in html


def test_save_fallback_keeps_per_format_file_name(client):
    run, html = _detail_html(client)
    # setFormat still rewrites the Save link href per format, so
    # the fallback download always matches the picked format.
    assert ("saveLink.setAttribute('href', pngUrl + '&download=1')"
            in html)
    assert "fileName = fileNameFor(template)" in html


# --- (b) every format option previews its rendered card -----------


def test_format_picker_has_thumbnail_for_each_format(client):
    run, html = _detail_html(client)
    assert html.count('class="share-format-thumb"') == 6
    for template in TEMPLATES:
        inner = _format_button_inner(html, template)
        # The actual rendered PNG for that format, lazy-loaded so
        # the six ~100KB cards do not all load up front.
        assert (
            f'src="/activities/{run["id"]}/share-image.png'
            f'?template={template}&amp;style=dark"'
        ) in inner
        assert 'loading="lazy"' in inner
        # Name and subtitle are still there beside the preview.
        assert 'class="share-format-name"' in inner
        assert 'class="share-format-sub"' in inner


def test_format_picker_thumbnails_follow_style(client):
    user = _register(client)
    run = _seed_run(client, user["id"], "short.gpx", long_run=False)
    r = client.get(
        f"/activities/{run['id']}/share-image?template=fuel"
        "&style=transparent")
    assert r.status_code == 200
    for template in TEMPLATES:
        inner = _format_button_inner(r.text, template)
        assert (
            f'src="/activities/{run["id"]}/share-image.png'
            f'?template={template}&amp;style=transparent"'
        ) in inner


def test_format_picker_order_and_selection_unchanged(client):
    run, html = _detail_html(client)
    # Six formats, same order, route still the default selected.
    positions = [html.index(f'data-template="{t}"') for t in TEMPLATES]
    assert positions == sorted(positions)
    assert 'class="share-format selected" data-template="route"' in html
    assert 'data-current-template="route"' in html


def test_format_thumbnails_serve_real_pngs(client):
    # The thumbnail URLs are real endpoints, not placeholders.
    run, html = _detail_html(client)
    for template in TEMPLATES:
        r = client.get(
            f"/activities/{run['id']}/share-image.png?template={template}")
        assert r.status_code == 200
        assert r.headers["content-type"] == "image/png"


# --- (d) thumbnails are big enough to read, and show the whole card -
# The picker is a 3-column grid, so each button is only about a
# third of the sheet wide; the old 64px-high strip with
# object-fit: cover cropped the portrait cards top and bottom -
# the Route card's distance ("8.3 mi") was cut off - and was too
# small to read at a glance. The thumbnail is now 160px tall with
# object-fit: contain, so the full card shows (the 4:5 cards fill
# the width, the 9:16 Story card fills the height) on a dark
# background that makes the letterboxing look intentional.


def _thumb_rule(html):
    """The .share-format-thumb CSS rule from the rendered page."""
    m = re.search(r"\.share-format-thumb \{([^}]*)\}", html)
    assert m, "no .share-format-thumb rule in the rendered sheet"
    return m.group(1)


def test_format_thumbnails_are_substantially_larger(client):
    run, html = _detail_html(client)
    rule = _thumb_rule(html)
    m = re.search(r"height:\s*(\d+)px", rule)
    assert m, "thumbnail rule has no pixel height"
    assert int(m.group(1)) >= 140


def test_format_thumbnails_show_the_full_card(client):
    run, html = _detail_html(client)
    rule = _thumb_rule(html)
    # contain shows the whole card; cover cropped the top (the
    # Route card's distance) off the portrait cards.
    assert "object-fit: contain" in rule
    assert "object-fit: cover" not in rule


def test_format_thumbnails_letterbox_on_a_dark_background(client):
    run, html = _detail_html(client)
    rule = _thumb_rule(html)
    # With contain the card letterboxes; a dark background behind
    # it matches the dark card so the bars look intentional.
    assert "background:" in rule


def test_format_thumbnails_still_six_lazy_pngs_after_resize(client):
    # The resize changed only the CSS: all six thumbnails are
    # still the per-format PNGs, still lazy-loaded, still in
    # order with the names and subtitles underneath.
    run, html = _detail_html(client)
    assert html.count('class="share-format-thumb"') == 6
    for template in TEMPLATES:
        inner = _format_button_inner(html, template)
        assert (
            f'src="/activities/{run["id"]}/share-image.png'
            f'?template={template}&amp;style=dark"'
        ) in inner
        assert 'loading="lazy"' in inner
        assert 'class="share-format-name"' in inner
        assert 'class="share-format-sub"' in inner
    positions = [html.index(f'data-template="{t}"') for t in TEMPLATES]
    assert positions == sorted(positions)


# --- (c) the other sheet actions are untouched ---------------------


def test_other_sheet_actions_unchanged(client):
    run, html = _detail_html(client)
    # Copy Link, Copy to Clipboard, Instagram, Snapchat and More
    # options all still present with their original handlers.
    for label in ("Copy Link", "Copy to Clipboard",
                  "Instagram Stories", "Snapchat", "More options"):
        assert label in html
    assert "navigator.clipboard.writeText" in html
    assert "ClipboardItem" in html
    assert "paste it into your story" in html
    assert "moreBtn.hidden = true" in html
    assert "btn.addEventListener('click', openSheet)" in html
