"""Tests for slice 37: the share-image viewer page and the download
link. On a phone, long-pressing a rendered <img> is what iOS offers
"Save to Photos" on; a bare link to the PNG only offers copy or
save-as-file. The viewer page renders the PNG as an image, and
?download=1 serves it as a named file."""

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


def test_viewer_page_renders_image(client):
    user = _register(client)
    run = _seed_run(client, user["id"], "short.gpx", long_run=False)
    r = client.get(f"/activities/{run['id']}/share-image")
    assert r.status_code == 200
    assert "<img" in r.text
    assert f"/activities/{run['id']}/share-image.png" in r.text
    assert "Save to Photos" in r.text
    # Slice 41 (share sheet): the "Download PNG" text link is gone -
    # Save is a button in the share sheet now, still pointing at
    # the same ?download=1 URL.
    assert "Download PNG" not in r.text
    assert 'id="share-save"' in r.text
    assert "download=1" in r.text


def test_viewer_transparent_variant(client):
    user = _register(client)
    run = _seed_run(client, user["id"], "short.gpx", long_run=False)
    r = client.get(f"/activities/{run['id']}/share-image?style=transparent")
    assert r.status_code == 200
    assert "share-image.png?template=route&amp;style=transparent" in r.text
    assert "Dark version" in r.text


def test_viewer_requires_login(client):
    anon = TestClient(app)
    r = anon.get("/activities/1/share-image", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/login"


def test_viewer_404_other_users_run(client):
    alan = _register(client)
    bob = _register(client, email="bob@test.com")
    run = _seed_run(client, bob["id"], "bob.gpx", long_run=False)
    client.post("/login", data={"email": "alan@test.com",
                                "password": "password123"})
    assert alan["id"] != bob["id"]
    r = client.get(f"/activities/{run['id']}/share-image")
    assert r.status_code == 404


def test_viewer_404_unknown(client):
    _register(client)
    r = client.get("/activities/999/share-image")
    assert r.status_code == 404


def test_png_download_header_dark(client):
    user = _register(client)
    run = _seed_run(client, user["id"], "short.gpx", long_run=False)
    r = client.get(f"/activities/{run['id']}/share-image.png?download=1")
    assert r.status_code == 200
    assert r.headers["content-disposition"] == (
        f'attachment; filename="tsukiyo-run-{run["id"]}.png"')


def test_png_download_header_transparent(client):
    user = _register(client)
    run = _seed_run(client, user["id"], "short.gpx", long_run=False)
    r = client.get(
        f"/activities/{run['id']}/share-image.png?style=transparent&download=1")
    assert r.status_code == 200
    assert r.headers["content-disposition"] == (
        f'attachment; filename="tsukiyo-run-{run["id"]}-transparent.png"')


def test_png_no_download_header_by_default(client):
    user = _register(client)
    run = _seed_run(client, user["id"], "short.gpx", long_run=False)
    r = client.get(f"/activities/{run['id']}/share-image.png")
    assert r.status_code == 200
    assert "content-disposition" not in r.headers

# --- Slice 39: template picker --------------------------------------


def test_viewer_template_picker_links(client):
    user = _register(client)
    run = _seed_run(client, user["id"], "short.gpx", long_run=False)
    r = client.get(f"/activities/{run['id']}/share-image")
    assert r.status_code == 200
    assert "Template:" in r.text
    assert "template=stats" in r.text
    assert "template=minimal" in r.text
    assert "template=route" in r.text


def test_viewer_stats_template_renders(client):
    user = _register(client)
    run = _seed_run(client, user["id"], "short.gpx", long_run=False)
    r = client.get(f"/activities/{run['id']}/share-image?template=stats")
    assert r.status_code == 200
    assert "share-image.png?template=stats" in r.text


def test_viewer_unknown_template_falls_back(client):
    user = _register(client)
    run = _seed_run(client, user["id"], "short.gpx", long_run=False)
    r = client.get(f"/activities/{run['id']}/share-image?template=bogus")
    assert r.status_code == 200
    assert "share-image.png?template=route" in r.text


def test_png_template_stats_is_png(client):
    user = _register(client)
    run = _seed_run(client, user["id"], "short.gpx", long_run=False)
    r = client.get(f"/activities/{run['id']}/share-image.png?template=stats")
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/png"
    assert r.content[:8] == b"\x89PNG\r\n\x1a\n"


def test_png_template_differs_from_route(client):
    user = _register(client)
    run = _seed_run(client, user["id"], "short.gpx", long_run=False)
    stats = client.get(
        f"/activities/{run['id']}/share-image.png?template=stats").content
    route = client.get(
        f"/activities/{run['id']}/share-image.png?template=route").content
    minimal = client.get(
        f"/activities/{run['id']}/share-image.png?template=minimal").content
    assert stats != route
    assert minimal != route
    assert minimal != stats


def test_png_download_header_stats(client):
    user = _register(client)
    run = _seed_run(client, user["id"], "short.gpx", long_run=False)
    r = client.get(
        f"/activities/{run['id']}/share-image.png?template=stats&download=1")
    assert r.status_code == 200
    assert r.headers["content-disposition"] == (
        f'attachment; filename="tsukiyo-run-{run["id"]}-stats.png"')


def test_png_download_header_minimal_transparent(client):
    user = _register(client)
    run = _seed_run(client, user["id"], "short.gpx", long_run=False)
    r = client.get(
        f"/activities/{run['id']}/share-image.png"
        "?template=minimal&style=transparent&download=1")
    assert r.status_code == 200
    assert r.headers["content-disposition"] == (
        f'attachment; filename="tsukiyo-run-{run["id"]}'
        '-minimal-transparent.png"')
