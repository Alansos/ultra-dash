"""Tests for the mobile Race plan segments table: on a phone the
eight-column table (Segment, Distance, Target pace, Flat equiv.,
Cumulative, Carbs, Sodium, Fluid) was wider than the viewport, so
the right-hand columns ran off the right edge and were cut off.
On phones the table now shows only the four pacing columns -
Segment, Distance, Target pace, Cumulative - and the Flat equiv.,
Carbs, Sodium and Fluid columns drop out. Nothing is lost: the
fuel numbers live in the Checklist card below the table, and the
flat pace is in the plan summary above it. Desktop keeps all
eight columns, and the table fits the viewport with no horizontal
scroll. The Race page also gets the same safe-area top padding as
the dashboard (same base.html .main-inner wrapper), so the top
cutoff in the screenshot was a scrolled screenshot, not a
padding gap."""

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.auth import get_user_by_email, set_race_date, set_threshold_pace
from app.main import app


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _save_gnome_plan(client):
    """Register, set race date + threshold, save a 5-loop plan."""
    client.post("/register", data={"email": "alan@test.com",
                                   "password": "password123"})
    user = get_user_by_email("alan@test.com")
    set_race_date(user["id"], "2027-01-09")
    set_threshold_pace(user["id"], "4:42")
    r = client.post("/race-plan", data={
        "race_name": "Frozen Gnome 50K", "distance_km": "50",
        "vert_m": "1250", "loops": "5", "goal_time": "5:30:00"},
        follow_redirects=False)
    assert r.status_code == 303
    r = client.get("/race-plan")
    assert r.status_code == 200
    return r.text


def _table_html(html):
    start = html.index('<table class="segments-table">')
    end = html.index("</table>", start)
    return html[start:end]


def test_segments_table_has_mobile_compact_markup(client):
    html = _save_gnome_plan(client)
    table = _table_html(html)
    # The four pacing columns stay visible on phones.
    assert "<th>Segment</th>" in table
    assert "<th>Distance</th>" in table
    # Long headers shorten on phones (full label kept in markup).
    assert ('<span class="th-full">Target pace</span>'
            '<span class="th-short">Pace</span>') in table
    assert ('<span class="th-full">Cumulative</span>'
            '<span class="th-short">Time</span>') in table
    # Flat equiv. and the three fuel columns drop out on phones.
    for header in ('<th class="col-mobile-hide">Flat equiv.</th>',
                   '<th class="col-mobile-hide">Carbs</th>',
                   '<th class="col-mobile-hide">Sodium</th>',
                   '<th class="col-mobile-hide">Fluid</th>'):
        assert header in table
    # Every row hides the same four columns: 4 header cells +
    # 5 segment rows x 4 + total row x 4 = 28 hidden cells.
    assert table.count('class="col-mobile-hide"') == 28
    # Pacing values still render in the visible columns.
    assert "Loop 1" in table
    assert "10.0 km" in table


def test_mobile_css_hides_fuel_columns_and_keeps_table_in_viewport(client):
    html = _save_gnome_plan(client)
    # Scoped to the segments table, inside the phone media query.
    assert "@media (max-width:640px)" in html
    assert ".segments-table .col-mobile-hide { display:none; }" in html
    # No wrapping in the mobile table, and the table is full-width
    # of its container (the global table rule), so with only four
    # columns it cannot run past the right edge of the viewport.
    assert (".segments-table th, .segments-table td "
            "{ white-space:nowrap; padding:.5rem .25rem;") in html
    assert ".segments-table { font-size:.85rem; }" in html
    # The four kept columns still measure ~350px at default sizing,
    # wider than the ~312px inside the card on a 390px phone, so
    # the mobile table shrinks and shortens two headers - measured
    # ~275px worst case, inside what even a 360px phone leaves.
    assert ".segments-table th { font-size:.7rem; letter-spacing:.04em; }" in html
    assert ".segments-table .th-full { display:none; }" in html
    assert ".segments-table .th-short { display:inline; }" in html
    # Desktop shows the full labels, not the short ones.
    assert ".segments-table .th-short { display:none; }" in html
    assert "table { width:100%; border-collapse:collapse; }" in html


def test_desktop_eight_column_table_still_renders(client):
    html = _save_gnome_plan(client)
    table = _table_html(html)
    # All eight desktop headers, in order.
    for header in ("Segment", "Distance", "Target pace", "Flat equiv.",
                   "Cumulative", "Carbs", "Sodium", "Fluid"):
        assert header in table
    # Fuel values still in the markup (desktop shows them).
    assert " ml</td>" in table
    assert " mg</td>" in table
    assert " g</td>" in table
    assert "<strong>Total</strong>" in table


def test_checklist_still_shows_per_loop_fuel(client):
    html = _save_gnome_plan(client)
    checklist = html.split("<h2>Checklist</h2>", 1)[1]
    # One fuel line per loop, with bottles, gels and sodium each.
    for n in range(1, 6):
        assert f"<strong>Loop {n}</strong>" in checklist
    assert checklist.count("g carbs)") == 5
    assert checklist.count("bottle (") + checklist.count("bottles (") == 5
    assert checklist.count("gel (") + checklist.count("gels (") == 5
    assert checklist.count("mg sodium") == 5


def test_race_page_has_safe_area_top_padding(client):
    # Same base.html .main-inner wrapper as the dashboard, so the
    # Race page gets the same iOS top safe-area padding.
    client.post("/register", data={"email": "alan@test.com",
                                   "password": "password123"})
    r = client.get("/race-plan")
    assert r.status_code == 200
    assert "padding:calc(20px + env(safe-area-inset-top)) 16px 32px" in r.text
    assert "viewport-fit=cover" in r.text
    assert "<h1>Race plan</h1>" in r.text


def test_no_plan_page_has_no_segments_table(client):
    client.post("/register", data={"email": "alan@test.com",
                                   "password": "password123"})
    user = get_user_by_email("alan@test.com")
    set_race_date(user["id"], "2027-01-09")
    set_threshold_pace(user["id"], "4:42")
    r = client.get("/race-plan")
    assert r.status_code == 200
    assert "No plan saved yet" in r.text
    assert 'class="segments-table"' not in r.text
