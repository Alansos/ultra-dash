"""Tests for slice 33: PWA manifest, service worker, and icons."""

import json
import struct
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
    assert manifest["name"] == "UltraDash"
    assert manifest["short_name"] == "UltraDash"
    assert manifest["start_url"] == "/"
    assert manifest["display"] == "standalone"
    assert manifest["background_color"] == "#0E0E0E"
    assert manifest["theme_color"] == "#0E0E0E"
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
    assert "ultradash-pwa-v1" in r.text
    # Only the landing page is ever cached, guarded by the header.
    assert "X-UltraDash-Page" in r.text
    assert "caches.match" in r.text
    # Public files are precached; nothing authenticated is listed.
    assert "/manifest.json" in r.text
    assert "/static/icons/icon-192.png" in r.text
    assert "You are offline" in r.text


def test_landing_page_links_manifest_and_icons(client):
    r = client.get("/")
    assert r.status_code == 200
    assert r.headers["x-ultradash-page"] == "landing"
    assert '<link rel="manifest" href="/manifest.json">' in r.text
    assert '<meta name="theme-color" content="#0E0E0E">' in r.text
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


@pytest.mark.parametrize("name,size", ICONS)
def test_icons_served_from_static(client, name, size):
    r = client.get(f"/static/icons/{name}")
    assert r.status_code == 200
    assert "image/png" in r.headers["content-type"]
    assert len(r.content) > 100