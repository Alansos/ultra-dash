"""Tests for the mobile share-sheet save fix.

Alan's iPhone video (Dec 22, 2026): Save opened Apple's sheet,
he tapped "Save Image", and iOS ended on a generic black PNG
file-preview screen instead of cleanly saving to Photos. The
old handler fetched the PNG inside the Save tap before calling
navigator.share, and any share failure fell back to a download
anchor - the file-preview path. The fix prepares the PNG File
when the sheet opens (and on every format/style change) so the
tap shares synchronously, guards double taps, and never
downloads on iOS: a failed iOS save keeps the sheet open with
a long-press recovery. It also adds a visible Dark /
Transparent toggle, thumbnail loading skeletons, and disables
Fade/Fuel when the run has no data for them.

These tests pin the rendered markup and JS wiring; they cannot
prove Apple's native-sheet behavior, which needs a live
iPhone check.
"""

import re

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


def _detail_html(client, long_run=False):
    user = _register(client)
    run = _seed_run(client, user["id"], "run.gpx", long_run=long_run)
    r = client.get(f"/activities/{run['id']}")
    assert r.status_code == 200
    return run, r.text


def _viewer_html(client, query="", long_run=False):
    user = _register(client)
    run = _seed_run(client, user["id"], "run.gpx", long_run=long_run)
    r = client.get(f"/activities/{run['id']}/share-image{query}")
    assert r.status_code == 200
    return run, r.text


def _segment(html, start_marker, end_marker):
    start = html.index(start_marker)
    end = html.index(end_marker, start)
    return html[start:end]


def _save_handler(html):
    return _segment(html, "saveLink.addEventListener('click'",
                    "share-copy-link")


def _more_handler(html):
    return _segment(html, "moreBtn.addEventListener('click'",
                    "btn.addEventListener('click', openSheet)")


def _format_button_tag(html, template):
    m = re.search(
        r'<button[^>]*data-template="' + template + r'"[^>]*>', html)
    assert m, f"no format button for {template}"
    return m.group(0)


# --- prepared file: preload on open / format / style change ------


def test_file_prepared_when_sheet_opens(client):
    run, html = _detail_html(client)
    open_sheet = _segment(html, "function openSheet()",
                          "function closeSheet()")
    assert "prepareFile();" in open_sheet
    # Preparation fetches the current card and builds the File
    # ahead of the tap, pinned to its format+style key.
    prepare = _segment(html, "function prepareFile()",
                       "function invalidatePrepared()")
    assert "fetch(pngUrl" in prepare
    assert "new File([blob], fileName, { type: 'image/png' })" in prepare
    assert "preparedKey = key" in prepare
    assert "preparingKey = key" in prepare


def test_format_and_style_change_reprepare(client):
    run, html = _detail_html(client)
    set_format = _segment(html, "function setFormat(template)",
                          "function setStyle(style)")
    # Changing format drops the old card's file and prepares the
    # new one while the sheet is open.
    assert "invalidatePrepared();" in set_format
    assert "if (!sheet.hidden) prepareFile();" in set_format
    set_style = _segment(html, "function setStyle(style)",
                         "if (picker) {")
    # Style changes funnel through setFormat, so they retarget
    # and re-prepare too.
    assert "setFormat(picker.getAttribute('data-current-template'))" \
        in set_style


def test_stale_prepared_file_cannot_be_saved(client):
    run, html = _detail_html(client)
    # A fetch that finishes after the card changed is dropped,
    # and only a file pinned to the current key can be shared.
    assert "if (preparingKey !== key) return;" in html
    assert "preparedKey === currentKey()" in html
    assert "function currentPreparedFile()" in html


# --- synchronous share inside the tap ------------------------------


def test_save_tap_shares_synchronously_without_fetch(client):
    run, html = _detail_html(client)
    handler = _save_handler(html)
    # No fetch and no await before the share: navigator.share is
    # called in the tap itself, with the prepared file.
    assert "fetch" not in handler
    assert "await" not in handler
    assert "var file = currentPreparedFile();" in handler
    assert "navigator.canShare({ files: [file] })" in handler
    assert "navigator.share({ files: [file] })" in handler


def test_more_options_reuses_prepared_file(client):
    run, html = _detail_html(client)
    handler = _more_handler(html)
    assert "fetch" not in handler
    assert "await" not in handler
    assert "var file = currentPreparedFile();" in handler
    assert "navigator.share(" in handler
    assert "{ files: [file], title: 'Tsukiyo run' }" in handler


def test_preparing_state_disables_save(client):
    run, html = _detail_html(client)
    assert "Preparing image..." in html
    assert 'id="share-save-label"' in html
    assert 'id="share-save-sub"' in html
    refresh = _segment(html, "function refreshSaveState()",
                       "function prepareFile()")
    assert "aria-disabled" in refresh
    assert "share-busy" in refresh
    # Tapping Save mid-preparation says so instead of sharing a
    # stale or missing file.
    handler = _save_handler(html)
    assert "preparingKey === currentKey()" in handler
    assert "setStatus('Preparing image...', true);" in handler


def test_double_tap_guard_on_save_and_more(client):
    run, html = _detail_html(client)
    assert "var shareInProgress = false;" in html
    assert "if (shareInProgress) return;" in _save_handler(html)
    assert "if (shareInProgress) return;" in _more_handler(html)
    assert "beginShare();" in _save_handler(html)
    assert "endShare();" in _save_handler(html)
    assert "beginShare();" in _more_handler(html)
    assert "endShare();" in _more_handler(html)


# --- iOS: never the download / file-preview path -------------------


def test_ios_detection_including_ipad_desktop_ua(client):
    run, html = _detail_html(client)
    assert "/iPhone|iPad|iPod/.test(navigator.userAgent)" in html
    assert "navigator.platform === 'MacIntel'" in html
    assert "navigator.maxTouchPoints > 1" in html


def test_ios_save_never_falls_back_to_download(client):
    run, html = _detail_html(client)
    handler = _save_handler(html)
    # Every failure path checks iOS first and shows the recovery;
    # the download fallback is only reached off iOS.
    assert handler.count("if (isIOS) { showIOSRecovery(); return; }") == 3
    assert handler.index("showIOSRecovery") < handler.index(
        "downloadFallback()")
    # The desktop fallback itself is unchanged.
    fallback = _segment(html, "function downloadFallback()",
                        "function beginShare()")
    assert "fallback.href = saveLink.getAttribute('href')" in fallback
    assert "setAttribute('download', fileName)" in fallback
    assert "fallback.click()" in fallback


def test_ios_recovery_long_press_and_open_full_image(client):
    run, html = _detail_html(client)
    recovery = _segment(html, "function showIOSRecovery()",
                        "function downloadFallback()")
    assert "long-press the full card image" in recovery
    assert "Save to Photos" in recovery
    assert "recoveryEl.hidden = false" in recovery
    # From the activity page (no full card image) the recovery
    # offers the share-image viewer for the current card.
    assert 'id="share-recovery"' in html
    assert 'id="share-open-full"' in html
    assert "Open full image" in html
    assert (
        f'href="/activities/{run["id"]}/share-image'
        '?template=route&amp;style=dark"'
    ) in html
    assert "openFullLink.setAttribute('href', viewerUrlFor(template))" \
        in html


def test_save_label_is_save_to_photos_on_ios(client):
    run, html = _detail_html(client)
    # Server markup stays the desktop wording; JS swaps in the
    # iOS wording so the row says what actually happens.
    assert ">Save</span>" in html
    assert "Download the PNG" in html
    assert "saveLabel.textContent = 'Save to Photos';" in html
    assert ("saveSub.textContent = "
            "'Opens the Apple sheet - tap Save Image';") in html


# --- Dark / Transparent toggle -------------------------------------


def test_style_toggle_markup_follows_page_style(client):
    run, html = _viewer_html(client, "?style=transparent")
    assert 'data-style-option="dark"' in html
    assert 'data-style-option="transparent"' in html
    assert ('class="share-style-option selected" '
            'data-style-option="transparent"') in html
    assert 'data-style="transparent"' in html
    run, html = _detail_html(client)
    assert ('class="share-style-option selected" '
            'data-style-option="dark"') in html


def test_style_toggle_retargets_everything(client):
    run, html = _viewer_html(client, "?style=transparent")
    set_style = _segment(html, "function setStyle(style)",
                         "if (picker) {")
    # Picker state, thumbnails, page picker, and the page's
    # style link all follow; setFormat then retargets pngUrl,
    # fileName (transparent suffix), Save, and the prepared
    # file, so Copy/Instagram/Snapchat/More share the new card.
    assert "picker.setAttribute('data-style', style)" in set_style
    assert "pngUrlFor(thumbs[j].getAttribute('data-template'))" \
        in set_style
    assert "pagePicker.setAttribute('data-style', style)" in set_style
    assert "Transparent version" in set_style
    assert "Dark version" in set_style
    assert "name += '-transparent'" in html
    assert "querySelectorAll('[data-style-option]')" in html
    assert "setStyle(this.getAttribute('data-style-option'))" in html


# --- thumbnail loading skeleton ------------------------------------


def test_thumbnails_have_loading_skeleton(client):
    run, html = _detail_html(client)
    assert html.count('class="share-format-thumb-wrap"') == 6
    assert "@keyframes share-thumb-skeleton" in html
    assert "animation: share-thumb-skeleton" in html
    assert ".share-format-thumb.loaded { opacity: 1; }" in html
    assert "onload=\"this.classList.add('loaded')" in html
    # Style changes reset thumbnails to the skeleton state.
    set_style = _segment(html, "function setStyle(style)",
                         "if (picker) {")
    assert "img.classList.remove('loaded')" in set_style


# --- Fade / Fuel disabled without data ------------------------------


def test_fade_and_fuel_disabled_without_data(client):
    # Short run, no fuel log: both formats disabled with the
    # plain reason, on the activity page and the viewer page.
    run, html = _detail_html(client)
    assert "disabled" in _format_button_tag(html, "fade")
    assert "disabled" in _format_button_tag(html, "fuel")
    assert "No fade data" in html
    assert "No fuel logged" in html
    # The other formats stay selectable.
    for template in ("route", "stats", "minimal", "story"):
        assert "disabled" not in _format_button_tag(html, template)


def test_fade_and_fuel_disabled_on_viewer_page(client):
    run, html = _viewer_html(client)
    assert "disabled" in _format_button_tag(html, "fade")
    assert "disabled" in _format_button_tag(html, "fuel")
    assert "No fade data" in html
    assert "No fuel logged" in html


def test_fade_and_fuel_enabled_with_data(client):
    user = _register(client)
    run = _seed_run(client, user["id"], "long.gpx", long_run=True)
    db.upsert_fuel_log(run["id"], 1, 75, 400, 600, "")
    for url in (f"/activities/{run['id']}",
                f"/activities/{run['id']}/share-image"):
        r = client.get(url)
        assert r.status_code == 200
        assert "disabled" not in _format_button_tag(r.text, "fade")
        assert "disabled" not in _format_button_tag(r.text, "fuel")
        assert "Fade by quarter" in r.text
        assert "Fuel vs target" in r.text


def test_disabled_current_format_falls_back_to_route(client):
    run, html = _viewer_html(client, "?template=fuel")
    # The sheet will not offer to save the empty fuel card even
    # when the page was opened on that format.
    assert "currentBtn.disabled" in html
    assert "setFormat('route')" in html
    assert "if (this.disabled) return;" in html
