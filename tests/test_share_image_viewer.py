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
    assert "Download PNG" in r.text
    assert "download=1" in r.text


def test_viewer_transparent_variant(client):
    user = _register(client)
    run = _seed_run(client, user["id"], "short.gpx", long_run=False)
    r = client.get(f"/activities/{run['id']}/share-image?style=transparent")
    assert r.status_code == 200
    assert "share-image.png?style=transparent" in r.text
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
        f'attachment; filename="ultradash-run-{run["id"]}.png"')


def test_png_download_header_transparent(client):
    user = _register(client)
    run = _seed_run(client, user["id"], "short.gpx", long_run=False)
    r = client.get(
        f"/activities/{run['id']}/share-image.png?style=transparent&download=1")
    assert r.status_code == 200
    assert r.headers["content-disposition"] == (
        f'attachment; filename="ultradash-run-{run["id"]}-transparent.png"')


def test_png_no_download_header_by_default(client):
    user = _register(client)
    run = _seed_run(client, user["id"], "short.gpx", long_run=False)
    r = client.get(f"/activities/{run['id']}/share-image.png")
    assert r.status_code == 200
    assert "content-disposition" not in r.headers