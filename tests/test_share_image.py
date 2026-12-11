"""Tests for slice 34: shareable race-recap image.

One tap on an activity page produces a 1080x1350 PNG: the run's own
GPS trace as a moonlight-silver route, the distance as the big anchor number,
and the quiet stats (time, NGP, vert, rTSS, night fade on long runs).
A transparent variant (style=transparent) has no background at all,
for overlaying on photos or video.
"""

import io
from datetime import datetime, timedelta, timezone
from pdb import run

import pytest
from fastapi.testclient import TestClient
from PIL import Image

import app.db as db
import app.main as main_module
from app.auth import get_user_by_email
from app.gpx_parser import parse_gpx
from app.main import app
from app.metrics import (day_chunks_json, descent_columns, fade_columns,
                         normalized_graded_pace, rtss)
from app.share_image import (FADE_BAND, MISSING, ROUTE_BOX,
                             _clean_route, _despike_route, _simplify_route,
                             _smooth_route, _stats_items, render_share_image)

MOONLIGHT = (220, 231, 245)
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


def _register(client, email="alan@test.com", password="password123"):
    client.post("/register", data={"email": email, "password": password})
    return get_user_by_email(email)


def _gpx_text(points):
    """A minimal GPX string. points are (lat, lon, ele, iso_time)."""
    trkpts = "".join(
        f'<trkpt lat="{lat}" lon="{lon}"><ele>{ele}</ele>'
        f"<time>{t}</time></trkpt>"
        for lat, lon, ele, t in points
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<gpx version="1.1" creator="test"><trk><trkseg>{trkpts}'
        "</trkseg></trk></gpx>"
    )


def _loop_points(long_run):
    """18 points around a square loop near 41.75, -88.25. The long
    version spans ~7.8 h (slow second half, so fade is real); the
    short version spans 34 minutes."""
    base_lat, base_lon = 41.75, -88.25
    step = 0.002
    # Square loop: 5 points per side, closing back at the start.
    offsets = []
    for i in range(5):
        offsets.append((0.0, i * step))
    for i in range(1, 5):
        offsets.append((i * step, 4 * step))
    for i in range(1, 5):
        offsets.append((4 * step, (4 - i) * step))
    for i in range(1, 5):
        offsets.append(((4 - i) * step, 0.0))
    offsets.append((0.0, 0.0))
    start = datetime(2026, 9, 27, 6, 0, 0, tzinfo=timezone.utc)
    points = []
    elapsed = 0
    for i, (dlat, dlon) in enumerate(offsets):
        if i > 0:
            # Slow second half: 5 min gaps, then 60 min gaps.
            elapsed += 5 if (long_run and i <= 10) or not long_run else 60
            if not long_run:
                elapsed = i * 2
        points.append((
            base_lat + dlat,
            base_lon + dlon,
            100 + (i % 5) * 10,
            (start + timedelta(minutes=elapsed)).strftime(
                "%Y-%m-%dT%H:%M:%SZ"),
        ))
    return points


def _seed_run(client, user_id, filename, long_run):
    """Write a GPX file to uploads, parse + enrich it the way the
    upload route does, and insert the activity. Returns the row."""
    path = db.upload_path(main_module.UPLOAD_DIR, user_id, filename)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_gpx_text(_loop_points(long_run)), encoding="utf-8")
    parsed = parse_gpx(str(path))
    parsed["ngp_s_per_km"] = normalized_graded_pace(parsed["points"])
    parsed["rtss"] = rtss(parsed["duration_s"], parsed["ngp_s_per_km"], None)
    parsed.update(fade_columns(
        parsed["points"], parsed["distance_km"], parsed["duration_s"]))
    parsed.update(descent_columns(parsed["points"]))
    parsed["day_chunks"] = day_chunks_json(
        parsed["points"], parsed["start_time"], None)
    db.insert_activity(filename, parsed, user_id)
    rows = [a for a in db.get_activities_for_user(user_id)
            if a["filename"] == filename]
    return rows[0]


def _png(response):
    img = Image.open(io.BytesIO(response.content))
    img.load()
    return img


def _is_moonlight(r, g, b):
    """Near moonlight silver (220, 231, 245), excluding white text.

    White (233, 238, 246) sits 13 red-levels above moonlight, so the
    red cap keeps white glyphs out; the blue-minus-red gap (>= 18)
    keeps white's anti-aliased fringes out at any blend, while the
    route's own blends toward the dark background keep a gap of 19+.
    """
    return (180 <= r <= 228 and 190 <= g <= 245 and 200 <= b <= 255
            and (b - r) >= 18)


def _count_moonlight_pixels(img, box):
    """Pixels close to moonlight silver inside box (the drawn route)."""
    region = img.convert("RGB").crop(box)
    count = 0
    for r, g, b in region.get_flattened_data():
        if _is_moonlight(r, g, b):
            count += 1
    return count


def _count_non_bg_pixels(img, box):
    """Pixels that are not the dark-card background inside box."""
    region = img.convert("RGB").crop(box)
    return sum(1 for px in region.get_flattened_data() if px != BG)


def test_dark_card_is_png_1080x1350(client):
    user = _register(client)
    run = _seed_run(client, user["id"], "short.gpx", long_run=False)
    r = client.get(f"/activities/{run['id']}/share-image.png")
    assert r.status_code == 200
    assert "image/png" in r.headers["content-type"]
    assert r.content[:8] == b"\x89PNG\r\n\x1a\n"
    img = _png(r)
    assert img.size == (1080, 1350)
    assert img.mode == "RGB"
    assert img.getpixel((0, 0)) == BG


def test_dark_card_draws_route(client):
    user = _register(client)
    run = _seed_run(client, user["id"], "short.gpx", long_run=False)
    r = client.get(f"/activities/{run['id']}/share-image.png")
    img = _png(r)
    assert _count_moonlight_pixels(img, ROUTE_BOX) > 1000


def test_stats_only_card_when_file_missing(client):
    user = _register(client)
    run = _seed_run(client, user["id"], "short.gpx", long_run=False)
    db.upload_path(main_module.UPLOAD_DIR, user["id"], "short.gpx").unlink()
    r = client.get(f"/activities/{run['id']}/share-image.png")
    assert r.status_code == 200
    img = _png(r)
    assert img.size == (1080, 1350)
    assert _count_moonlight_pixels(img, ROUTE_BOX) == 0


def test_transparent_variant(client):
    user = _register(client)
    run = _seed_run(client, user["id"], "short.gpx", long_run=False)
    r = client.get(
        f"/activities/{run['id']}/share-image.png?style=transparent")
    assert r.status_code == 200
    assert "image/png" in r.headers["content-type"]
    img = _png(r)
    assert img.size == (1080, 1350)
    assert img.mode == "RGBA"
    for corner in [(0, 0), (1079, 0), (0, 1349), (1079, 1349)]:
        assert img.getpixel(corner)[3] == 0
    # The route is still drawn (opaque moonlight pixels in the route box).
    region = img.crop(ROUTE_BOX)
    moonlight = 0
    for px in region.get_flattened_data():
        if px[3] > 0 and _is_moonlight(px[0], px[1], px[2]):
            moonlight += 1
    assert moonlight > 1000
    # And the header text is drawn (opaque pixels in the header band).
    header = img.crop((0, 0, 1080, 150))
    assert sum(1 for px in header.get_flattened_data() if px[3] > 0) > 100


def test_unknown_style_falls_back_to_dark(client):
    user = _register(client)
    run = _seed_run(client, user["id"], "short.gpx", long_run=False)
    r = client.get(f"/activities/{run['id']}/share-image.png?style=banana")
    assert r.status_code == 200
    img = _png(r)
    assert img.mode == "RGB"
    assert img.getpixel((0, 0)) == BG


def test_unknown_activity_404(client):
    _register(client)
    r = client.get("/activities/999/share-image.png")
    assert r.status_code == 404


def test_other_users_activity_404(client):
    alan = _register(client)
    bob = _register(client, email="bob@test.com")
    run = _seed_run(client, bob["id"], "bob.gpx", long_run=False)
    client.post("/login", data={"email": "alan@test.com",
                                "password": "password123"})
    assert alan["id"] != bob["id"]
    r = client.get(f"/activities/{run['id']}/share-image.png")
    assert r.status_code == 404


def test_logged_out_redirects_to_login(client):
    anon = TestClient(app)
    r = anon.get("/activities/1/share-image.png", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/login"


def test_fade_shown_on_long_run(client):
    user = _register(client)
    run = _seed_run(client, user["id"], "long.gpx", long_run=True)
    r = client.get(f"/activities/{run['id']}/share-image.png")
    assert r.status_code == 200
    img = _png(r)
    assert _count_non_bg_pixels(img, FADE_BAND) > 1000


def test_fade_absent_on_short_run(client):
    user = _register(client)
    run = _seed_run(client, user["id"], "short.gpx", long_run=False)
    r = client.get(f"/activities/{run['id']}/share-image.png")
    assert r.status_code == 200
    img = _png(r)
    assert _count_non_bg_pixels(img, FADE_BAND) == 0


def test_activity_page_has_share_links(client):
    user = _register(client)
    run = _seed_run(client, user["id"], "short.gpx", long_run=False)
    r = client.get(f"/activities/{run['id']}")
    assert r.status_code == 200
    # The detail page links to the share-image page and embeds the
    # route PNG as its map; the old "Share image (transparent)"
    # text link is gone - sharing is a button now, and the
    # transparent style lives on the share-image page itself.
    assert f"/activities/{run['id']}/share-image" in r.text
    assert f"/activities/{run['id']}/share-image.png" in r.text
    assert "Share image (transparent)" not in r.text

def _card_activity(**overrides):
    """An activity dict as _activity_display produces it, for direct
    render calls (no HTTP round trip)."""
    activity = {
        "start_time": "2026-09-27T06:00:00",
        "distance_display": "10.0 km",
        "duration_s": 3600,
        "ngp_display": "5:00",
        "elev_gain_m": 5,
        "rtss_display": "412",
        "fade_pct": None,
    }
    activity.update(overrides)
    return activity


def test_stats_items_drops_missing_stats():
    # Missing arrives as the em-dash display string for NGP/rTSS,
    # as None for duration, and as a None elev_gain_m.
    items = _stats_items(_card_activity(
        duration_s=None, ngp_display=MISSING, elev_gain_m=None,
        rtss_display=MISSING), "km")
    assert items == []
    items = _stats_items(_card_activity(rtss_display=MISSING), "km")
    assert [label for label, _ in items] == ["TIME", "NGP /KM", "ELEV GAIN"]
    items = _stats_items(_card_activity(ngp_display=MISSING), "km")
    assert [label for label, _ in items] == ["TIME", "ELEV GAIN", "rTSS"]


def test_stats_items_all_four_present():
    items = _stats_items(_card_activity(), "km")
    assert items == [("TIME", "1:00:00"), ("NGP /KM", "5:00"),
                     ("ELEV GAIN", "5 m"), ("rTSS", "412")]
    items = _stats_items(_card_activity(), "mi")
    assert items[1] == ("NGP /MI", "5:00")


def test_rendered_card_draws_no_dash_for_missing_rtss():
    """Alan's Nov 24 run showed 'rTSS -' on the card. With rTSS
    missing the column is gone entirely: the stats value band has
    nothing drawn in the slot the old fourth column occupied.

    The slot is (800, 1050, 1008, 1110): the old rTSS value started
    at x=774, and the y floor of 1050 stays clear of the label row's
    antialiased bottom edge. The positive control (rTSS present)
    proves the slot is where the value lands.
    """
    points = [(lat, lon) for lat, lon, _, _ in _loop_points(False)]
    png = render_share_image(
        _card_activity(rtss_display=MISSING), "km",
        route_points=points, style="dark")
    img = Image.open(io.BytesIO(png))
    img.load()
    assert _count_non_bg_pixels(img, (800, 1050, 1008, 1110)) == 0
    png = render_share_image(
        _card_activity(), "km", route_points=points, style="dark")
    img = Image.open(io.BytesIO(png))
    img.load()
    assert _count_non_bg_pixels(img, (800, 1050, 1008, 1110)) > 1000


def test_supersampled_render_has_blended_edges(client):
    """The card is drawn at 2x and downscaled with LANCZOS: route
    edges are blends, not hard steps. At 1x the route box holds 3
    flat colors (moonlight, background, finish dot); supersampled it
    holds hundreds."""
    user = _register(client)
    run = _seed_run(client, user["id"], "short.gpx", long_run=False)
    r = client.get(f"/activities/{run['id']}/share-image.png")
    img = _png(r)
    region = img.convert("RGB").crop(ROUTE_BOX)
    assert len(region.getcolors(maxcolors=1000000)) > 100


def _transparent_png():
    """A transparent render's pixels, for the no-stroke checks."""
    points = [(lat, lon) for lat, lon, _, _ in _loop_points(False)]
    png = render_share_image(
        _card_activity(), "km", route_points=points, style="transparent")
    img = Image.open(io.BytesIO(png))
    img.load()
    return img


def test_transparent_card_has_no_stroke():
    """Slice 37: the outline is gone. The stroke was the only source
    of fully-opaque near-black pixels on the transparent card: the
    panel fill is translucent, the text is white, the route is moonlight.
    If a stroke ever comes back, (10, 10, 10, 255) pixels reappear
    around the glyphs and this fails."""
    img = _transparent_png()
    dark_opaque = sum(
        1 for px in img.get_flattened_data() if px == (10, 10, 10, 255))
    assert dark_opaque == 0


def test_transparent_card_has_panels():
    """Contrast comes from the translucent panels now: a spot inside
    each panel, clear of any glyph, is dark and part-transparent."""
    img = _transparent_png()
    for spot in [(60, 50), (60, 1000)]:
        r, g, b, a = img.getpixel(spot)
        assert r < 30 and g < 30 and b < 30
        assert 100 < a < 200


def test_transparent_card_has_no_footer_or_rule():
    """Simpler card: no divider rule, no footer URL. The band where
    the rule sat holds no moonlight pixels, and the foot of the card -
    below even the fade panel - is fully transparent."""
    img = _transparent_png()
    rule_band = img.crop((0, 388, 1080, 408)).convert("RGB")
    moonlight = sum(1 for r, g, b in rule_band.get_flattened_data()
                    if _is_moonlight(r, g, b))
    assert moonlight == 0
    foot = img.crop((0, 1310, 1080, 1350))
    assert sum(1 for px in foot.get_flattened_data() if px[3] > 0) == 0


def test_transparent_card_fade_panel():
    """A long run's fade line gets the taller bottom panel: the
    fade value stays on the panel, and the foot below the panel
    stays fully transparent."""
    points = [(lat, lon) for lat, lon, _, _ in _loop_points(False)]
    png = render_share_image(
        _card_activity(fade_pct=18.0), "km", route_points=points,
        style="transparent")
    img = Image.open(io.BytesIO(png))
    img.load()
    fade_band = img.crop(FADE_BAND).convert("RGB")
    moonlight = sum(1 for r, g, b in fade_band.get_flattened_data()
                    if _is_moonlight(r, g, b))
    assert moonlight > 100
    foot = img.crop((0, 1310, 1080, 1350))
    assert sum(1 for px in foot.get_flattened_data() if px[3] > 0) == 0

# --- Slice 39: cleaner route line + template picker ----------------


def test_despike_removes_single_point_glitch():
    # One point jumps 200px off the trail and comes straight back.
    points = [(0, 0), (10, 0), (200, 150), (20, 0), (30, 0)]
    assert _despike_route(points, min_leg=48) == [
        (0, 0), (10, 0), (20, 0), (30, 0)]


def test_despike_keeps_real_turn():
    # A sharp corner has short legs: the watch really did turn.
    points = [(0, 0), (10, 0), (10, 10), (20, 10)]
    assert _despike_route(points, min_leg=48) == points


def test_simplify_collapses_straight_line():
    points = [(0, 0), (10, 0), (20, 0), (30, 0)]
    assert _simplify_route(points, tol=4) == [(0, 0), (30, 0)]


def test_simplify_keeps_corners():
    points = [(0, 0), (50, 0), (50, 50), (100, 50)]
    assert _simplify_route(points, tol=4) == points


def test_smooth_keeps_endpoints():
    points = [(0, 0), (10, 0), (10, 10)]
    smoothed = _smooth_route(points)
    assert smoothed[0] == (0, 0)
    assert smoothed[-1] == (10, 10)
    assert len(smoothed) == 6


def test_clean_route_short_input_unchanged():
    points = [(0, 0), (10, 0)]
    assert _clean_route(points, 2) == points
    assert _clean_route([], 2) == []


def _rendered(template, **overrides):
    points = [(lat, lon) for lat, lon, _, _ in _loop_points(False)]
    png = render_share_image(
        _card_activity(**overrides), "km", route_points=points,
        style="dark", template=template)
    img = Image.open(io.BytesIO(png))
    img.load()
    return img


def test_stats_template_is_png_1080x1350():
    img = _rendered("stats")
    assert img.size == (1080, 1350)
    assert img.mode == "RGB"


def test_stats_template_has_no_route():
    # Below the moonlight rule the stats card holds text only; the
    # route card's trace runs through the same band.
    assert _count_moonlight_pixels(_rendered("stats"), (100, 600, 980, 950)) == 0
    assert _count_moonlight_pixels(_rendered("route"), (100, 600, 980, 950)) > 1000


def test_minimal_template_draws_route():
    img = _rendered("minimal")
    assert img.size == (1080, 1350)
    assert _count_moonlight_pixels(img, (100, 300, 980, 900)) > 1000


def test_unknown_template_falls_back_to_route():
    points = [(lat, lon) for lat, lon, _, _ in _loop_points(False)]
    bogus = render_share_image(
        _card_activity(), "km", route_points=points, style="dark",
        template="bogus")
    route = render_share_image(
        _card_activity(), "km", route_points=points, style="dark",
        template="route")
    assert bogus == route


def test_transparent_stats_and_minimal_render():
    points = [(lat, lon) for lat, lon, _, _ in _loop_points(False)]
    for template in ("stats", "minimal"):
        png = render_share_image(
            _card_activity(), "km", route_points=points,
            style="transparent", template=template)
        img = Image.open(io.BytesIO(png))
        img.load()
        assert img.size == (1080, 1350)
        assert img.mode == "RGBA"
