"""Tests for upload-size caps.

Two holes: /settings/photo read the whole upload into memory before
the 2 MB check in set_profile_photo, and /upload streamed GPX/FIT
to disk with no cap at all. Both now reject oversized uploads
before reading them in full: the multipart parser already counts
the size, so the fast path never touches the bytes, and a chunked
streaming guard behind it covers uploads whose size was not
reported. A rejected upload leaves no partial file and no activity
behind.

The existing oversized-photo test (test_profile_photo_units) still
covers the user-visible behaviour; these tests cover the new
property: the bytes are never read or written in the first place.
"""

import asyncio
import io

import pytest
from fastapi.testclient import TestClient
from starlette.datastructures import UploadFile

import app.db as db
from app.auth import set_username
from app.main import (
    MAX_RUN_UPLOAD_BYTES,
    UPLOAD_DIR,
    UploadTooBig,
    _copy_upload_capped,
    _read_upload_capped,
    app,
)
from test_upload import VALID_GPX

SMALL_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 100


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _register(client, email="alan@test.com"):
    client.post("/register", data={"email": email, "password": "password123"})
    from app.auth import get_user_by_email
    return get_user_by_email(email)


def _upload_dir_snapshot():
    if not UPLOAD_DIR.exists():
        return set()
    return {p.name for p in UPLOAD_DIR.iterdir()}


# ---------------------------------------------------------------------------
# /upload: 10 MB cap
# ---------------------------------------------------------------------------

def test_run_upload_over_10mb_rejected_and_nothing_saved(client):
    _register(client)
    before = _upload_dir_snapshot()
    big = b"x" * (MAX_RUN_UPLOAD_BYTES + 1)
    r = client.post(
        "/upload",
        files={"file": ("huge-run.gpx", big, "application/gpx+xml")},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert r.headers["location"] == "/settings"
    assert db.get_all_activities() == []
    assert _upload_dir_snapshot() == before  # no file, no temp leftover
    r = client.get("/settings")
    assert "over 10 MB" in r.text


def test_run_upload_over_10mb_never_reaches_parser(client, monkeypatch):
    """The size check fires before the temp file is even parsed:
    patch the parser to explode if it is ever called."""
    _register(client)

    def _boom(*args, **kwargs):
        raise AssertionError("parser must not run for an oversized upload")

    monkeypatch.setattr("app.main.parse_gpx", _boom)
    big = b"x" * (MAX_RUN_UPLOAD_BYTES + 1)
    r = client.post(
        "/upload",
        files={"file": ("huge-run.gpx", big, "application/gpx+xml")},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert r.headers["location"] == "/settings"
    assert db.get_all_activities() == []


def test_run_upload_under_cap_still_works(client):
    """The capped copy path must not break a normal upload."""
    _register(client)
    r = client.post(
        "/upload",
        files={"file": ("morning-run.gpx", VALID_GPX, "application/gpx+xml")},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert r.headers["location"] == "/"
    acts = db.get_all_activities()
    assert len(acts) == 1
    assert acts[0]["filename"] == "morning-run.gpx"


# ---------------------------------------------------------------------------
# /settings/photo: 2 MB cap, before reading into memory
# ---------------------------------------------------------------------------

def test_photo_over_2mb_rejected_before_set_profile_photo(
        client, monkeypatch):
    """The photo bytes are never handed to set_profile_photo: patch
    it to explode if it is ever called."""
    user = _register(client)
    set_username(user["id"], "alan")

    def _boom(*args, **kwargs):
        raise AssertionError("set_profile_photo must not run for a big photo")

    monkeypatch.setattr("app.main.set_profile_photo", _boom)
    big = b"\x89PNG\r\n\x1a\n" + b"x" * (2 * 1024 * 1024)
    r = client.post(
        "/settings/photo",
        files={"photo": ("big.png", big, "image/png")},
        follow_redirects=False,
    )
    assert r.status_code == 303
    r = client.get("/settings")
    assert "2 MB" in r.text
    assert client.get("/u/alan/photo").status_code == 404


def test_photo_under_cap_still_saves_via_capped_read(client):
    """The chunked read must return the exact bytes for a small photo."""
    user = _register(client)
    set_username(user["id"], "alan")
    r = client.post(
        "/settings/photo",
        files={"photo": ("pic.png", SMALL_PNG, "image/png")},
        follow_redirects=False,
    )
    assert r.status_code == 303
    r = client.get("/settings")
    assert "Profile photo saved." in r.text
    r = client.get("/u/alan/photo")
    assert r.status_code == 200
    assert r.content == SMALL_PNG


# ---------------------------------------------------------------------------
# The streaming guards, with the size unreported (size=None)
# ---------------------------------------------------------------------------

def test_copy_capped_stops_when_size_unreported(tmp_path):
    """The running total is the backstop when the parser did not
    report a size: nothing over the limit is written."""
    dest = tmp_path / "out.gpx"
    big = UploadFile(file=io.BytesIO(b"x" * 3000), size=None,
                     filename="big.gpx")
    with pytest.raises(UploadTooBig):
        _copy_upload_capped(big, dest, 1000, "too big")
    assert dest.read_bytes() == b""  # opened, but nothing written
    small = UploadFile(file=io.BytesIO(b"y" * 500), size=None,
                       filename="small.gpx")
    assert _copy_upload_capped(small, dest, 1000, "too big") == 500
    assert dest.read_bytes() == b"y" * 500


def test_read_capped_stops_when_size_unreported():
    """Same backstop for the in-memory read: over the limit it raises
    without ever holding the full upload."""
    big = UploadFile(file=io.BytesIO(b"x" * 3000), size=None,
                     filename="big.png")
    with pytest.raises(UploadTooBig):
        asyncio.run(_read_upload_capped(big, 1000, "too big"))
    small = UploadFile(file=io.BytesIO(b"y" * 500), size=None,
                       filename="small.png")
    assert asyncio.run(_read_upload_capped(small, 1000, "too big")) == b"y" * 500
