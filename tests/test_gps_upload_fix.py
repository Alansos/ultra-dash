"""Tests for the manual-upload GPS fix (50K runs showing NO GPS).

The old upload route wrote the file to its final path BEFORE parsing,
and on parse failure deleted whatever sat at that path - including a
good file from an earlier upload with the same name. Combined with
INSERT OR IGNORE on the filename UNIQUE column, a second upload under
the same name silently replaced the file on disk while dropping the
new activity row, and the old activity's share image lost its route.
The route is never stored in the DB - it is re-read from the stored
file on every share-image render - so a replaced or deleted file is
exactly "NO GPS TRACK" on a run that was uploaded fine.

The fix: parse from a temp file and only move it into place on
success; reject a filename collision with a clear message; warn at
upload time when the saved file has no GPS track.
"""

import struct
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

import app.db as db
import app.main as main_module
from app.main import app
from app.share_image import ROUTE_BOX
from test_fit_upload import _crc, _data_msg, _def_msg, EPOCH
from test_share_image import _count_moonlight_pixels, _gpx_text, _loop_points, _png

VALID_GPX = _gpx_text(_loop_points(long_run=False)).encode("utf-8")
NO_TIME_GPX = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<gpx version="1.1"><trk><trkseg>'
    '<trkpt lat="41.7" lon="-88.3"><ele>200</ele></trkpt>'
    '<trkpt lat="41.8" lon="-88.3"><ele>210</ele></trkpt>'
    '<trkpt lat="41.8" lon="-88.2"><ele>205</ele></trkpt>'
    '<trkpt lat="41.7" lon="-88.2"><ele>200</ele></trkpt>'
    '</trkseg></trk></gpx>'
).encode("utf-8")


def _build_fit_no_gps(minutes=60, sec_per_km=300):
    """A FIT with a distance field but no position_lat/long at all -
    a treadmill-style file: it parses and saves, but has no route."""
    start = datetime(2026, 11, 1, 10, 0, 0, tzinfo=timezone.utc)
    msgs = b""
    msgs += _def_msg(0, 0, [(0, 1, 0x00), (1, 2, 0x84), (4, 4, 0x86)])
    msgs += _data_msg(0, struct.pack(
        "<BHI", 4, 98, int((start - EPOCH).total_seconds())))
    msgs += _def_msg(1, 20, [(253, 4, 0x86), (5, 4, 0x86),
                              (2, 2, 0x84), (3, 1, 0x02)])
    step_km = 60 / sec_per_km
    for i in range(minutes + 1):
        ts = int(((start + timedelta(minutes=i)) - EPOCH).total_seconds())
        dist_cm = int(i * step_km * 100000)
        alt_raw = int((200 + i) * 5 + 2500)
        hr = 150 + (i % 10)
        msgs += _data_msg(1, struct.pack("<IIHB", ts, dist_cm, alt_raw, hr))
    header_no_crc = struct.pack("<BBHI", 14, 0x20, 2132, len(msgs)) + b".FIT"
    header = header_no_crc + struct.pack("<H", _crc(header_no_crc))
    return header + msgs + struct.pack("<H", _crc(header + msgs))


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


def _register(client):
    client.post("/register", data={"email": "alan@test.com", "password": "password123"})


def _upload(client, filename, content, content_type="application/gpx+xml"):
    return client.post(
        "/upload",
        files={"file": (filename, content, content_type)},
        follow_redirects=False,
    )


def _stored_path(filename):
    """Where the single seeded activity's file lives on disk:
    uploads/<user_id>/<filename> (per-user layout)."""
    user_id = db.get_all_activities()[0]["user_id"]
    return db.upload_path(main_module.UPLOAD_DIR, user_id, filename)


def _activity_id(client):
    acts = db.get_all_activities()
    assert len(acts) == 1
    return acts[0]["id"]


def test_garbage_reupload_same_name_keeps_original_file_and_route(client):
    """The sharp end of the bug: a bad file uploaded under the name of
    a good run must not destroy the good run's file or route."""
    _register(client)
    r = _upload(client, "loop.gpx", VALID_GPX)
    assert r.status_code == 303 and r.headers["location"] == "/"
    run_id = _activity_id(client)
    uploads = main_module.UPLOAD_DIR
    assert _stored_path("loop.gpx").read_bytes() == VALID_GPX
    r = client.get(f"/activities/{run_id}/share-image.png")
    assert _count_moonlight_pixels(_png(r), ROUTE_BOX) > 1000

    r = _upload(client, "loop.gpx", b"this is not a gpx file", "text/plain")
    assert r.status_code == 303
    assert r.headers["location"] == "/settings"
    r = client.get("/settings")
    assert "already uploaded" in r.text
    assert "loop.gpx" in r.text
    # The original file, activity, and route all survive untouched.
    assert len(db.get_all_activities()) == 1
    assert _stored_path("loop.gpx").read_bytes() == VALID_GPX
    user_dir = _stored_path("loop.gpx").parent
    assert [p.name for p in uploads.iterdir()] == [user_dir.name]
    assert [p.name for p in user_dir.iterdir()] == ["loop.gpx"]
    r = client.get(f"/activities/{run_id}/share-image.png")
    assert _count_moonlight_pixels(_png(r), ROUTE_BOX) > 1000


def test_bad_upload_new_name_leaves_no_orphan_file(client):
    """A failed upload must not leave a file behind - the temp file
    is unlinked, and nothing is ever written to the final path."""
    _register(client)
    r = _upload(client, "junk.gpx", b"this is not a gpx file", "text/plain")
    assert r.status_code == 303
    assert r.headers["location"] == "/settings"
    assert db.get_all_activities() == []
    assert list(main_module.UPLOAD_DIR.iterdir()) == []
    r = client.get("/settings")
    assert "read as a run" in r.text


def test_same_valid_gpx_twice_rejected_with_clear_message(client):
    """A second upload under an existing name is rejected, not
    silently dropped - and the stored file's bytes are unchanged."""
    _register(client)
    r = _upload(client, "loop.gpx", VALID_GPX)
    assert r.status_code == 303 and r.headers["location"] == "/"
    r = _upload(client, "loop.gpx", VALID_GPX)
    assert r.status_code == 303
    assert r.headers["location"] == "/settings"
    r = client.get("/settings")
    assert "already uploaded" in r.text
    assert "loop.gpx" in r.text
    assert len(db.get_all_activities()) == 1
    assert _stored_path("loop.gpx").read_bytes() == VALID_GPX


def test_gps_less_fit_upload_warns_user(client):
    """A file that parses and saves but carries no GPS track is saved
    with a warning on the dashboard - never a silent surprise on the
    share image later."""
    _register(client)
    r = _upload(client, "treadmill.fit", _build_fit_no_gps(),
                "application/octet-stream")
    assert r.status_code == 303
    assert r.headers["location"] == "/"
    assert len(db.get_all_activities()) == 1
    assert _stored_path("treadmill.fit").exists()
    r = client.get("/")
    assert r.status_code == 200
    assert "has no GPS track" in r.text


def test_gpx_without_timestamps_still_draws_route(client):
    """Timestamps are not needed for the route: a GPX with points but
    no <time> elements saves, and its share image still draws."""
    _register(client)
    r = _upload(client, "notime.gpx", NO_TIME_GPX)
    assert r.status_code == 303
    assert r.headers["location"] == "/"
    run_id = _activity_id(client)
    r = client.get(f"/activities/{run_id}/share-image.png")
    assert r.status_code == 200
    assert _count_moonlight_pixels(_png(r), ROUTE_BOX) > 0
    # And no warning: the file does have GPS.
    r = client.get("/")
    assert "has no GPS track" not in r.text
