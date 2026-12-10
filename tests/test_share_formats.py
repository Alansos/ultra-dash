"""Tests for the multiple share-card formats slice: three new PNG
templates (fade, fuel, story) plus a format picker in the share
sheet that retargets every sheet action at the picked format.

The fade card is Tsukiyo's signature card - fade % by quarter
with rTSS and rTSS per hour, so a hard negative split reads
differently from an easy jog. The fuel card shows carbs per hour
against the coach-set target, a gut score, and one bar per hour.
The story card is a 9:16 portrait (1080x1920) built for
Instagram Stories. A run with no fade data or no fuel logged gets
an honest empty state on its card, never a fabricated number.
"""

import io

import pytest
from fastapi.testclient import TestClient
from PIL import Image

import app.db as db
import app.main as main_module
from app.main import app
from app.share_image import (EMPTY_STATE_BAND, FADE_VALUE_BAND,
                             FUEL_VALUE_BAND, _fuel_summary,
                             render_share_image)
from test_share_image import (_card_activity, _count_non_bg_pixels,
                              _count_moonlight_pixels, _loop_points, _png,
                              _register, _seed_run)

BG = (6, 10, 19)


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


def _log_fuel(activity_id, hours):
    """Log fuel for the given 1-based hours: {hour: carbs_g}."""
    for hour, carbs in hours.items():
        db.upsert_fuel_log(activity_id, hour, carbs, 400, 600, "")


def _fuel_activity(**overrides):
    """A display activity with a two-hour fuel log against a 75 g
    target: hour 1 hits it (80 g), hour 2 misses it (40 g)."""
    activity = _card_activity(
        duration_s=7200,
        fuel_rows=[
            {"hour": 1, "carbs_g": 80, "sodium_mg": 400,
             "fluid_ml": 600, "has_log": True, "carbs_pct": 106.7},
            {"hour": 2, "carbs_g": 40, "sodium_mg": 300,
             "fluid_ml": 500, "has_log": True, "carbs_pct": 53.3},
        ],
        fuel_targets={"carbs_g": 75.0, "sodium_mg": 450.0,
                      "fluid_ml": 650.0},
    )
    activity.update(overrides)
    return activity


def _rendered(template, **overrides):
    points = [(lat, lon) for lat, lon, _, _ in _loop_points(False)]
    png = render_share_image(
        _fuel_activity(**overrides), "km", route_points=points,
        style="dark", template=template)
    img = Image.open(io.BytesIO(png))
    img.load()
    return img


# --- (a) the new templates render, with honest empty states -------


def test_fade_template_renders_long_run(client):
    user = _register(client)
    run = _seed_run(client, user["id"], "long.gpx", long_run=True)
    r = client.get(f"/activities/{run['id']}/share-image.png?template=fade")
    assert r.status_code == 200
    img = _png(r)
    assert img.size == (1080, 1350)
    assert img.mode == "RGB"
    # The fade % is the big anchor number, drawn in moonlight.
    assert _count_moonlight_pixels(img, FADE_VALUE_BAND) > 1000


def test_fade_template_empty_state_on_short_run(client):
    user = _register(client)
    run = _seed_run(client, user["id"], "short.gpx", long_run=False)
    r = client.get(f"/activities/{run['id']}/share-image.png?template=fade")
    assert r.status_code == 200
    img = _png(r)
    assert img.size == (1080, 1350)
    # No fade number anywhere on the card, and the honest empty
    # state is drawn instead.
    assert _count_moonlight_pixels(img, FADE_VALUE_BAND) == 0
    assert _count_non_bg_pixels(img, EMPTY_STATE_BAND) > 100


def test_fuel_template_renders_with_fuel_logged(client):
    user = _register(client)
    run = _seed_run(client, user["id"], "long.gpx", long_run=True)
    _log_fuel(run["id"], {1: 80, 2: 40, 3: 90})
    r = client.get(f"/activities/{run['id']}/share-image.png?template=fuel")
    assert r.status_code == 200
    img = _png(r)
    assert img.size == (1080, 1350)
    assert img.mode == "RGB"
    # Carbs per hour and the gut score are the big moonlight numbers.
    assert _count_moonlight_pixels(img, FUEL_VALUE_BAND) > 1000


def test_fuel_template_empty_state_when_nothing_logged(client):
    user = _register(client)
    run = _seed_run(client, user["id"], "long.gpx", long_run=True)
    r = client.get(f"/activities/{run['id']}/share-image.png?template=fuel")
    assert r.status_code == 200
    img = _png(r)
    assert img.size == (1080, 1350)
    # No fuel number anywhere on the card, and the honest empty
    # state is drawn instead.
    assert _count_moonlight_pixels(img, FUEL_VALUE_BAND) == 0
    assert _count_non_bg_pixels(img, EMPTY_STATE_BAND) > 100


def test_story_template_is_9_16_portrait(client):
    user = _register(client)
    run = _seed_run(client, user["id"], "long.gpx", long_run=True)
    r = client.get(f"/activities/{run['id']}/share-image.png?template=story")
    assert r.status_code == 200
    img = _png(r)
    assert img.size == (1080, 1920)
    assert img.mode == "RGB"
    # The fade % is drawn big in moonlight (band 640-830 on the story).
    assert _count_moonlight_pixels(img, (0, 640, 1080, 830)) > 100


def test_fuel_summary_numbers_are_exact_arithmetic():
    summary = _fuel_summary(_fuel_activity())
    assert summary is not None
    # 120 g over 2 hours is 60 g/hr against a 75 g target.
    assert summary["avg_carbs"] == 60
    assert summary["target_carbs"] == 75.0
    # Hour 1 hit the target, hour 2 did not: gut score 50%.
    assert summary["hit_hours"] == 1
    assert summary["total_hours"] == 2
    assert summary["gut_pct"] == 50
    assert summary["per_hour_carbs"] == [80, 40]


def test_fuel_summary_is_none_when_nothing_logged():
    activity = _fuel_activity(fuel_rows=[])
    assert _fuel_summary(activity) is None
    activity = _fuel_activity(fuel_rows=[
        {"hour": 1, "carbs_g": None, "has_log": False,
         "carbs_pct": 0.0}])
    assert _fuel_summary(activity) is None


def test_fade_card_with_data_direct_render():
    img = _rendered("fade", fade_pct=18.5,
                    first_half_display="5:00",
                    second_half_display="5:55",
                    quarters=[{"ngp_display": "5:00"},
                              {"ngp_display": "5:10"},
                              {"ngp_display": "5:50"},
                              {"ngp_display": "6:00"}],
                    ngp_q1_s_per_km=300, ngp_q2_s_per_km=310,
                    ngp_q3_s_per_km=350, ngp_q4_s_per_km=360)
    assert img.size == (1080, 1350)
    assert _count_moonlight_pixels(img, FADE_VALUE_BAND) > 1000
    # The quarter bars are drawn: moonlight pixels below the value.
    assert _count_moonlight_pixels(img, (0, 600, 1080, 880)) > 100


def test_fuel_card_with_data_direct_render():
    img = _rendered("fuel")
    assert img.size == (1080, 1350)
    assert _count_moonlight_pixels(img, FUEL_VALUE_BAND) > 1000
    # The hourly bars are drawn below the big numbers.
    assert _count_moonlight_pixels(img, (0, 620, 1080, 900)) > 0


def test_transparent_fade_fuel_story_render():
    for template in ("fade", "fuel", "story"):
        points = [(lat, lon) for lat, lon, _, _ in _loop_points(False)]
        png = render_share_image(
            _fuel_activity(fade_pct=12.0), "km", route_points=points,
            style="transparent", template=template)
        img = Image.open(io.BytesIO(png))
        img.load()
        assert img.mode == "RGBA"
        assert img.size == ((1080, 1920) if template == "story"
                            else (1080, 1350))


def test_download_filename_per_format(client):
    user = _register(client)
    run = _seed_run(client, user["id"], "short.gpx", long_run=False)
    for template, suffix in (("fade", "-fade"), ("fuel", "-fuel"),
                             ("story", "-story")):
        r = client.get(
            f"/activities/{run['id']}/share-image.png"
            f"?template={template}&download=1")
        assert r.status_code == 200
        assert r.headers["content-disposition"] == (
            f'attachment; filename="tsukiyo-run-{run["id"]}{suffix}.png"')


# --- (b) the format picker is in the sheet on both pages ----------


def _detail_html(client):
    user = _register(client)
    run = _seed_run(client, user["id"], "short.gpx", long_run=False)
    r = client.get(f"/activities/{run['id']}")
    assert r.status_code == 200
    return run, r.text


def _page_html(client, query=""):
    user = _register(client)
    run = _seed_run(client, user["id"], "short.gpx", long_run=False)
    r = client.get(f"/activities/{run['id']}/share-image{query}")
    assert r.status_code == 200
    return run, r.text


def test_format_picker_on_detail_page(client):
    run, html = _detail_html(client)
    assert 'id="share-format-picker"' in html
    for template in ("route", "stats", "minimal", "fade", "fuel",
                     "story"):
        assert f'data-template="{template}"' in html
    for name in ("Route", "Stats", "Minimal", "Fade", "Fuel", "Story"):
        assert name in html
    # Route is the default on the detail page.
    assert 'class="share-format selected" data-template="route"' in html
    assert 'data-current-template="route"' in html


def test_format_picker_on_share_image_page(client):
    run, html = _page_html(client)
    assert 'id="share-format-picker"' in html
    for template in ("route", "stats", "minimal", "fade", "fuel",
                     "story"):
        assert f'data-template="{template}"' in html
    for name in ("Route", "Stats", "Minimal", "Fade", "Fuel", "Story"):
        assert name in html
    assert 'class="share-format selected" data-template="route"' in html


def test_format_picker_follows_page_template(client):
    run, html = _page_html(client, "?template=fuel")
    assert 'class="share-format selected" data-template="fuel"' in html
    assert 'data-current-template="fuel"' in html
    run, html = _page_html(client, "?template=story")
    assert 'class="share-format selected" data-template="story"' in html


# --- (c) picking a format retargets every sheet action -------------


def test_sheet_js_retargets_png_url_and_file_name(client):
    run, html = _detail_html(client)
    # One function rewrites the single source of truth (pngUrl +
    # fileName) and the Save link, so no action can use a stale
    # format: fetch (Copy/Instagram/Snapchat/More) reads pngUrl,
    # More reads fileName, Save reads its own href.
    assert "function setFormat(template)" in html
    assert "pngUrl = pngUrlFor(template)" in html
    assert "fileName = fileNameFor(template)" in html
    assert ("saveLink.setAttribute('href', pngUrl + '&download=1')"
            in html)
    assert "btn.setAttribute('data-png-url', pngUrl)" in html
    assert "btn.setAttribute('data-file-name', fileName)" in html
    # Per-format URL and file name are built from the template,
    # with the route template un-suffixed and transparent kept.
    assert "share-image.png?template=' + template" in html
    assert "if (template !== 'route') name += '-' + template" in html
    assert "name += '-transparent'" in html


def test_sheet_default_is_route_on_detail_page(client):
    run, html = _detail_html(client)
    assert (
        f'data-png-url="/activities/{run["id"]}/share-image.png'
        '?template=route"'
    ) in html
    assert f'data-file-name="tsukiyo-run-{run["id"]}.png"' in html
    assert (
        f'href="/activities/{run["id"]}/share-image.png'
        '?template=route&amp;style=dark&amp;download=1"'
    ) in html


def test_sheet_picker_wires_every_format_button(client):
    run, html = _detail_html(client)
    assert "querySelectorAll('.share-format')" in html
    assert "setFormat(this.getAttribute('data-template'))" in html


# --- (d) the page picker and the sheet picker stay in sync --------


def test_share_image_page_picker_lists_all_six_formats(client):
    run, html = _page_html(client)
    assert 'id="share-template-picker"' in html
    assert 'id="share-card-img"' in html
    for template in ("route", "stats", "minimal", "fade", "fuel",
                     "story"):
        assert f'data-template="{template}"' in html
    # The current format is strong text, the rest are links.
    assert "<strong>Route</strong>" in html
    assert "share-image?template=fade" in html
    assert "share-image?template=story" in html


def test_share_image_page_picker_sync_js(client):
    run, html = _page_html(client)
    assert "function syncPagePicker(template)" in html
    assert "cardImg.setAttribute('src', pngUrl)" in html
    assert "pagePicker.querySelectorAll('[data-template]')" in html
    assert "setFormat(template)" in html


def test_share_image_page_shows_picked_format_image(client):
    run, html = _page_html(client, "?template=story")
    assert (
        f'src="/activities/{run["id"]}/share-image.png'
        '?template=story&amp;style=dark"'
    ) in html
    assert "<strong>Story</strong>" in html


# --- (e) existing templates still work -----------------------------


def test_existing_templates_still_render(client):
    user = _register(client)
    run = _seed_run(client, user["id"], "short.gpx", long_run=False)
    for template in ("route", "stats", "minimal"):
        r = client.get(
            f"/activities/{run['id']}/share-image.png?template={template}")
        assert r.status_code == 200
        assert _png(r).size == (1080, 1350)


def test_unknown_template_still_falls_back_to_route(client):
    user = _register(client)
    run = _seed_run(client, user["id"], "short.gpx", long_run=False)
    bogus = client.get(
        f"/activities/{run['id']}/share-image.png?template=bogus")
    route = client.get(f"/activities/{run['id']}/share-image.png")
    assert bogus.status_code == 200
    assert bogus.content == route.content


def test_unknown_template_falls_back_on_page_too(client):
    run, html = _page_html(client, "?template=bogus")
    assert 'class="share-format selected" data-template="route"' in html
    assert "<strong>Route</strong>" in html
