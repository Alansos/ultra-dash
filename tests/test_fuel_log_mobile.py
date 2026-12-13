"""Tests for the fuel-log mobile fix: on a phone the fuel table ran
off the right edge - Notes, vs target, and the preset buttons were
cut off past 390px. Below 640px the Notes and vs-target columns
drop out (same col-mobile-hide pattern as the Activities and race
segments tables; notes stay editable on desktop, and the per-hour
strips above the table still show carbs/sodium vs target), the
inputs get narrow fixed columns, and the preset buttons wrap
inside their cell. Desktop keeps the full six-column table, and
the mobile CSS lives in _fuel_log.html itself, so the
background-save swap that re-renders the fragment keeps it."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import ImageFont

import app.db as db
from app.auth import get_user_by_email
from app.db import insert_activity, upsert_fuel_log
from app.main import app

FONT_PATH = (Path(__file__).resolve().parent.parent
             / "app" / "static" / "fonts" / "Inter.ttf")
AJAX = {"x-requested-with": "XMLHttpRequest"}

# Mobile layout numbers, mirroring the CSS in _fuel_log.html and
# base.html: .main-inner pads 16px a side on phones, .card pads
# 22px a side with a 1px border, table cells pad .2rem (3.2px) a
# side, inputs pad .2rem a side with a 1px border, preset buttons
# pad .4rem a side with a 1px border and a .25rem (4px) gap.
MAIN_INNER_PAD = 16
CARD_PAD = 22
CARD_BORDER = 1
CELL_PAD = 3.2
INPUT_PAD = 3.2
INPUT_BORDER = 1
BTN_PAD = 8.0  # .5rem a side
BTN_BORDER = 1
BTN_GAP = 4
HOUR_COL = 26
INPUT_COL = 48


def _font(px):
    """Inter at a whole-pixel size (PIL needs ints; round() of the
    CSS rem size, so the measured widths track the real render).
    Forces the BASIC layout engine: Pillow's default engine is
    platform-dependent - this VM's Pillow has raqm, Alan's Windows
    Pillow does not, and the two measure the same font file up to
    ~9% apart ("SODIUM" at 10px is 40.44px under raqm, 44.0px under
    BASIC). BASIC is the wider, conservative engine, so measuring
    with it makes the test pass identically on both machines and
    guarantees fit under the wider measurement."""
    return ImageFont.truetype(str(FONT_PATH), int(round(px)),
                              layout_engine=ImageFont.Layout.BASIC)


def _usable_width(viewport):
    return viewport - 2 * MAIN_INNER_PAD - 2 * CARD_PAD - 2 * CARD_BORDER


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _seed_run(client, hours=2):
    client.post("/register", data={"email": "alan@test.com",
                                   "password": "password123"})
    user = get_user_by_email("alan@test.com")
    insert_activity(
        "run.gpx",
        {"start_time": "2026-09-27T06:00:00", "distance_km": 20.0,
         "duration_s": float(hours * 3600), "elev_gain_m": 100.0},
        user["id"])
    return db.get_all_activities()[0]["id"]


def _fuel_html(client, act_id):
    r = client.get(f"/activities/{act_id}")
    assert r.status_code == 200
    return r.text


def _fuel_style(html):
    """The fuel fragment's own <style> block (base.html and
    activity.html have style blocks of their own earlier in the
    page)."""
    for block in html.split("<style>")[1:]:
        style = block.split("</style>")[0]
        if "fuel-log-table" in style:
            return style
    raise AssertionError("no fuel-log style block in page")


def test_fuel_log_mobile_markup_hides_notes_and_vs_target(client):
    act_id = _seed_run(client)
    html = _fuel_html(client, act_id)
    assert '<table class="fuel-log-table">' in html
    # Notes and vs target drop out on phones, via the same class the
    # Activities and race segments tables use.
    assert '<th class="col-mobile-hide">Notes</th>' in html
    assert '<th class="col-mobile-hide">vs target</th>' in html
    assert '<td class="col-mobile-hide">' in html
    assert '<td class="muted col-mobile-hide">' in html
    # The hide rule is scoped to phones, inside the media query in
    # the fragment's own style block - not a global rule.
    style = _fuel_style(html)
    assert "@media (max-width:640px)" in style
    assert ".fuel-log-table .col-mobile-hide { display:none; }" in style
    assert ".fuel-log-table { table-layout:fixed; width:100%; }" in style
    # Fixed narrow columns for the hour and the three inputs.
    assert ".fuel-log-table th:nth-child(1) { width:26px; }" in style
    assert ".fuel-log-table th:nth-child(4) { width:48px; }" in style
    # Narrower inputs and smaller preset buttons on phones.
    assert ('.fuel-log-table input[type="number"] { width:100%;'
            ' font-size:.8rem; padding:.3rem .2rem; }') in style
    assert (".fuel-log-table .fuel-presets .preset { font-size:.7rem;"
            " padding:.45rem .5rem; min-height:36px;") in style


def test_fuel_log_mobile_inputs_and_presets_present(client):
    act_id = _seed_run(client)
    html = _fuel_html(client, act_id)
    # Every per-hour input stays usable on mobile.
    for h in (1, 2):
        assert f'name="carbs_{h}"' in html
        assert f'name="sodium_{h}"' in html
        assert f'name="fluid_{h}"' in html
    # The preset buttons live in their wrapping cell, still in the
    # same row as the inputs, so the delegated click handler that
    # walks up to the row keeps working.
    assert '<td class="fuel-presets">' in html
    presets = html.split('<td class="fuel-presets">')[1].split("</td>")[0]
    for label in ("+Tailwind", "+Gel", "+Coke", "+Water"):
        assert label in presets
    assert 'data-carbs="25" data-sodium="310" data-fluid="0"' in presets
    assert 'data-carbs="39" data-sodium="0" data-fluid="355"' in presets
    assert 'data-carbs="0" data-sodium="0" data-fluid="500"' in presets


def test_fuel_log_mobile_measured_width_fits(client):
    """Worst-case row measured with the repo's Inter font under the
    BASIC layout engine (see _font: raqm and BASIC measure ~9%
    apart, and Windows Pillow has no raqm, so BASIC is the
    conservative cross-platform measurement): a 2-digit hour,
    4-digit sodium/fluid values, and the widest preset pair per
    wrapped row. Must fit the card's usable width on a 390px
    phone (312px) and a 360px phone (282px) with no overflow."""
    _seed_run(client)  # renders the table; guards the markup the math assumes
    hour_font = _font(13.6)   # td font-size .85rem
    input_font = _font(12.8)  # input font-size .8rem
    header_font = _font(8.8)  # th font-size .55rem, letter-spacing 0
    btn_font = _font(11.2)    # preset font-size .7rem
    # Hour column: widest hour label plus cell padding.
    hour_w = hour_font.getlength("28") + 2 * CELL_PAD
    assert hour_w <= HOUR_COL
    # Input columns: widest plausible values plus cell padding,
    # input border, and input padding.
    for value in ("1000", "1200"):
        input_w = (input_font.getlength(value) + 2 * CELL_PAD
                   + 2 * INPUT_BORDER + 2 * INPUT_PAD)
        assert input_w <= INPUT_COL
    # Headers wrap, so the widest single word must fit its column.
    assert header_font.getlength("SODIUM") + 2 * CELL_PAD <= INPUT_COL
    assert header_font.getlength("CARBS") + 2 * CELL_PAD <= INPUT_COL
    # Preset buttons wrap inside the leftover column (two per row
    # at 390px, one per row at 360px with the bigger tap targets);
    # the widest single button must always fit, so no button is
    # ever clipped.
    btn_w = {t: btn_font.getlength(t) + 2 * BTN_PAD + 2 * BTN_BORDER
             for t in ("+Tailwind", "+Gel", "+Coke", "+Water")}
    for viewport in (390, 360):
        usable = _usable_width(viewport)
        presets_col = usable - HOUR_COL - 3 * INPUT_COL
        assert presets_col > 0
        for label, w in btn_w.items():
            assert w <= presets_col, (viewport, label, w, presets_col)
        # The fixed columns plus the presets column are the table.
        assert HOUR_COL + 3 * INPUT_COL + presets_col == usable


def test_font_helper_measures_with_basic_layout_engine():
    """Regression: _font() must measure with the BASIC layout
    engine, not Pillow's platform default. The default engine
    differs between machines (raqm here, BASIC on Alan's Windows
    Pillow) and measures the same font file up to ~9% apart, so a
    silent default change would let a width that only fits under
    raqm pass here and overflow on Windows."""
    for text, px in (("SODIUM", 10), ("+Tailwind", 10),
                     ("CARBS", 9), ("1000", 13)):
        expected = ImageFont.truetype(
            str(FONT_PATH), px,
            layout_engine=ImageFont.Layout.BASIC).getlength(text)
        assert _font(px).getlength(text) == expected


def test_fuel_log_desktop_table_contained(client):
    act_id = _seed_run(client)
    upsert_fuel_log(act_id, 1, 75, 450, 650, "gel")
    html = _fuel_html(client, act_id)
    # All six desktop headers, in order, with the notes input and
    # the vs-target text still in the markup (CSS only hides them
    # below 640px).
    headers = ("<th>Hour</th>", "<th>Carbs (g)</th>",
               "<th>Sodium (mg)</th>", "<th>Fluid (ml)</th>",
               '<th class="col-mobile-hide">Notes</th>',
               '<th class="col-mobile-hide">vs target</th>')
    for header in headers:
        assert header in html
    assert [html.index(h) for h in headers] == sorted(
        html.index(h) for h in headers)
    assert 'name="notes_1"' in html
    assert "100.0% carbs" in html
    assert "100.0% sodium" in html
    # Desktop containment rules live outside the media query:
    # fixed layout, percentage columns, shrinkable inputs, and
    # wrapping preset buttons keep vs target and the + buttons
    # inside the card instead of clipping at the right edge.
    style = _fuel_style(html)
    desktop = style.split("@media (max-width:640px)")[0]
    assert ".fuel-log-table { table-layout:fixed; width:100%; }" in desktop
    assert ".fuel-log-table th:nth-child(7) { width:24%; }" in desktop
    assert (".fuel-log-table input { width:100%; min-width:0;"
            " box-sizing:border-box; }") in desktop
    assert "white-space:nowrap" in desktop
    # The vs-target bars above the table are contained too.
    assert ".fuel-strip { max-width:100%; }" in desktop
    assert ".fuel-strip .fuel-bar { min-width:0; }" in desktop


def test_fuel_log_ajax_fragment_keeps_mobile_rules(client):
    """The background save re-renders _fuel_log.html and swaps it
    in, so the fragment must carry the mobile CSS and classes too."""
    act_id = _seed_run(client)
    r = client.post(f"/activities/{act_id}/fuel",
                    data={"carbs_1": "75", "sodium_1": "450",
                          "fluid_1": "650", "notes_1": "gel"},
                    headers=AJAX)
    assert r.status_code == 200
    frag = r.json()["fuel_html"]
    assert '<table class="fuel-log-table">' in frag
    assert ".fuel-log-table .col-mobile-hide { display:none; }" in frag
    assert '<th class="col-mobile-hide">Notes</th>' in frag
    assert '<td class="fuel-presets">' in frag
    assert "+Tailwind" in frag
    assert "100.0% carbs" in frag
