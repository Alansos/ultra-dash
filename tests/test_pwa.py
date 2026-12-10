"""Tests for slice 33: PWA manifest, service worker, and icons."""

import json
import struct
import zlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.auth import get_user_by_email
from app.main import app

STATIC_DIR = Path(__file__).resolve().parent.parent / "app" / "static"

ICONS = [
    ("icon-192.png", 192),
    ("icon-512.png", 512),
    ("icon-180.png", 180),
]


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _register(client, email="alan@test.com", password="password123"):
    client.post("/register", data={"email": email, "password": password})
    return get_user_by_email(email)


def _png_info(path):
    """Width, height, bit depth, color type from a PNG's IHDR chunk."""
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n", f"{path} is not a PNG"
    length, kind = struct.unpack(">I4s", data[8:16])
    assert kind == b"IHDR", f"{path} has no IHDR chunk"
    width, height, depth, color = struct.unpack(">IIBB", data[16:26])
    return width, height, depth, color


def test_manifest_returns_valid_json(client):
    r = client.get("/manifest.json")
    assert r.status_code == 200
    assert "application/manifest+json" in r.headers["content-type"]
    manifest = json.loads(r.text)
    assert manifest["name"] == "Tsukiyo"
    assert manifest["short_name"] == "Tsukiyo"
    assert manifest["start_url"] == "/"
    assert manifest["display"] == "standalone"
    assert manifest["background_color"] == "#060A13"
    assert manifest["theme_color"] == "#060A13"
    assert "training dashboard for ultrarunners" in manifest["description"].lower()
    icons = {icon["sizes"]: icon for icon in manifest["icons"]}
    assert icons["192x192"]["src"] == "/static/icons/icon-192.png"
    assert icons["192x192"]["type"] == "image/png"
    assert icons["512x512"]["src"] == "/static/icons/icon-512.png"
    assert icons["512x512"]["type"] == "image/png"
    assert "maskable" in icons["512x512"]["purpose"]


def test_manifest_icon_files_exist_and_serve(client):
    r = client.get("/manifest.json")
    manifest = json.loads(r.text)
    for icon in manifest["icons"]:
        path = STATIC_DIR / icon["src"].removeprefix("/static/")
        assert path.is_file(), f"manifest icon missing on disk: {icon['src']}"
        served = client.get(icon["src"])
        assert served.status_code == 200
        assert "image/png" in served.headers["content-type"]


def test_sw_serves_javascript(client):
    r = client.get("/sw.js")
    assert r.status_code == 200
    assert "javascript" in r.headers["content-type"]
    assert "no-cache" in r.headers["cache-control"]
    assert "tsukiyo-pwa-v2" in r.text
    # Only the landing page is ever cached, guarded by the header.
    assert "X-Tsukiyo-Page" in r.text
    assert "caches.match" in r.text
    # Public files are precached; nothing authenticated is listed.
    assert "/manifest.json" in r.text
    assert "/static/icons/icon-192.png" in r.text
    assert "You are offline" in r.text


def test_landing_page_links_manifest_and_icons(client):
    r = client.get("/")
    assert r.status_code == 200
    assert r.headers["x-tsukiyo-page"] == "landing"
    assert '<link rel="manifest" href="/manifest.json">' in r.text
    assert '<meta name="theme-color" content="#060A13">' in r.text
    assert '<link rel="apple-touch-icon" href="/static/icons/icon-180.png">' in r.text
    assert '<meta name="apple-mobile-web-app-capable" content="yes">' in r.text
    assert "serviceWorker" in r.text
    assert 'navigator.serviceWorker.register("/sw.js")' in r.text


def test_dashboard_does_not_carry_landing_header(client):
    _register(client)
    r = client.get("/")
    assert r.status_code == 200
    assert "x-ultradash-page" not in r.headers
    # The PWA links are in base.html, so they appear on every page;
    # the header is what keeps the dashboard out of the cache.
    assert '<link rel="manifest" href="/manifest.json">' in r.text


@pytest.mark.parametrize("name,size", ICONS)
def test_icons_are_valid_pngs(name, size):
    path = STATIC_DIR / "icons" / name
    assert path.is_file(), f"missing icon: {path}"
    width, height, depth, color = _png_info(path)
    assert (width, height) == (size, size)
    assert depth == 8
    assert color == 2  # truecolor RGB


MOONLIGHT = (220, 231, 245)   # #DCE7F5, the Tsukiyo brand mark
OLD_VOLT = (190, 242, 100)    # #BEF264, the retired volt mark
MIDNIGHT = (6, 10, 19)        # #060A13


def _png_pixels(path):
    """Decode an 8-bit RGB PNG (filter-none scanlines) into (w, h, rows)."""
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n", f"{path} is not a PNG"
    pos = 8
    idat = b""
    width = height = None
    while pos < len(data):
        length, kind = struct.unpack(">I4s", data[pos:pos + 8])
        chunk = data[pos + 8:pos + 8 + length]
        if kind == b"IHDR":
            width, height, depth, color = struct.unpack(">IIBB", chunk[:10])
            assert depth == 8 and color == 2, f"{path} is not 8-bit RGB"
        elif kind == b"IDAT":
            idat += chunk
        pos += 12 + length
    raw = zlib.decompress(idat)
    stride = width * 3 + 1
    rows = []
    for y in range(height):
        assert raw[y * stride] == 0, f"{path} uses a PNG filter"
        rows.append(raw[y * stride + 1:(y + 1) * stride])
    return width, height, rows


def _closest_pixel(width, height, rows, target):
    """The pixel closest to target, and its squared distance."""
    best = None
    best_dist = None
    for row in rows:
        for x in range(width):
            px = (row[x * 3], row[x * 3 + 1], row[x * 3 + 2])
            dist = sum((c - v) ** 2 for c, v in zip(px, target))
            if best_dist is None or dist < best_dist:
                best, best_dist = px, dist
    return best, best_dist


def _assert_mark_is_moonlight(name, width, height, rows):
    """The glyph's full-coverage pixels are moonlight silver (#DCE7F5),
    not the old volt. A corner is the midnight background."""
    assert tuple(rows[0][:3]) == MIDNIGHT, f"{name} background is not midnight"
    best, _ = _closest_pixel(width, height, rows, MOONLIGHT)
    assert best is not None
    assert all(abs(c - v) <= 15 for c, v in zip(best, MOONLIGHT)), (
        f"{name} mark pixel {best} is not moonlight {MOONLIGHT}")
    assert not all(abs(c - v) <= 15 for c, v in zip(best, OLD_VOLT)), (
        f"{name} mark is still the old volt {OLD_VOLT}")


@pytest.mark.parametrize("name,size", ICONS)
def test_icon_mark_is_moonlight(name, size):
    """The moon mark is moonlight silver (#DCE7F5), not the old volt."""
    path = STATIC_DIR / "icons" / name
    width, height, rows = _png_pixels(path)
    assert (width, height) == (size, size)
    _assert_mark_is_moonlight(name, width, height, rows)


def test_icon_mask_is_high_resolution():
    """The moon mask is 256x256, not the old coarse 64x64.

    A 64x64 mask upscaled to 180/192/512px leaves faceted, jaggy edges
    on the moon's curves (the moonlight-on-black contrast makes every rough
    edge pop). The 256x256 mask keeps the same glyph, weight and
    centering, just with smooth edges.
    """
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "gen_icons", Path(__file__).resolve().parent.parent
        / "scripts" / "generate_pwa_icons.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.MASK_N == 256, f"mask is {mod.MASK_N}x{mod.MASK_N}, expected 256x256"
    assert len(mod.MASK) == 256 * 256


def _load_icon_generator():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "gen_icons", Path(__file__).resolve().parent.parent
        / "scripts" / "generate_pwa_icons.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_home_screen_icons_have_padding():
    """The moon is inset, not full-bleed, so iOS's rounded corners
    never clip it.

    At inset 0.0 the glyph filled the icon edge-to-edge and the
    top-right (where the vertical stroke and hook reach the corner)
    looked cut off by the rounded corner. Inset >= 0.10 keeps the
    glyph in the central ~80% with breathing room on all sides.
    The 32px favicon stays full-bleed (0.0) so it stays bold and
    readable in a browser tab.
    """
    mod = _load_icon_generator()
    insets = dict((name, inset) for name, _size, inset in mod.ICONS)
    for name in ("icon-192.png", "icon-512.png", "icon-180.png"):
        assert insets[name] >= 0.10, (
            f"{name} inset is {insets[name]}, expected >= 0.10")
    assert mod.FAVICON[2] == 0.0, "favicon should stay full-bleed"


@pytest.mark.parametrize("name,size", ICONS)
def test_icon_glyph_clears_the_edges(name, size):
    """The rendered glyph occupies the central ~two-thirds, with a
    clear midnight margin on every side (no ink near the edge)."""
    path = STATIC_DIR / "icons" / name
    width, height, rows = _png_pixels(path)
    assert (width, height) == (size, size)
    margin = max(1, int(size * 0.10))
    for y in (0, margin - 1, height - margin, height - 1):
        for x in range(width):
            assert tuple(rows[y][x * 3:x * 3 + 3]) == MIDNIGHT, (
                f"{name} has glyph ink {margin}px from the top/bottom edge")
    for x in (0, margin - 1, width - margin, width - 1):
        for y in range(height):
            assert tuple(rows[y][x * 3:x * 3 + 3]) == MIDNIGHT, (
                f"{name} has glyph ink {margin}px from the left/right edge")


def test_favicon_file_is_valid_moonlight_png():
    """The browser-tab favicon exists, is a 32x32 PNG, moonlight mark."""
    path = STATIC_DIR / "favicon.png"
    assert path.is_file(), f"missing favicon: {path}"
    width, height, rows = _png_pixels(path)
    assert (width, height) == (32, 32)
    _assert_mark_is_moonlight("favicon.png", width, height, rows)


def test_landing_page_links_favicon(client):
    r = client.get("/")
    assert r.status_code == 200
    assert '<link rel="icon" href="/static/favicon.png" type="image/png">' in r.text


def test_favicon_served(client):
    r = client.get("/static/favicon.png")
    assert r.status_code == 200
    assert "image/png" in r.headers["content-type"]
    assert len(r.content) > 100


@pytest.mark.parametrize("name,size", ICONS)
def test_icons_served_from_static(client, name, size):
    r = client.get(f"/static/icons/{name}")
    assert r.status_code == 200
    assert "image/png" in r.headers["content-type"]
    assert len(r.content) > 100