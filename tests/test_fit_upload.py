"""Tests for FIT upload (TrainingPeaks slice 11).

The FIT fixtures are built byte-by-byte here: a minimal but valid FIT
file with a file_id message and one record message per minute.
"""

import struct
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.fit_parser import parse_fit
from app.main import app

EPOCH = datetime(1989, 12, 31, tzinfo=timezone.utc)


def _crc(data, crc=0):
    """FIT CRC-16 (reflected, poly 0xA001)."""
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def _def_msg(local, global_num, fields):
    out = bytes([0x40 | local, 0x00, 0x00]) + struct.pack("<H", global_num)
    out += bytes([len(fields)])
    for num, size, base in fields:
        out += bytes([num, size, base])
    return out


def _data_msg(local, payload):
    return bytes([local]) + payload


def _build_fit(minutes=60, sec_per_km=300):
    """One record per minute at a steady pace, altitude +1 m/min, HR ~150."""
    start = datetime(2026, 11, 1, 10, 0, 0, tzinfo=timezone.utc)
    msgs = b""
    msgs += _def_msg(0, 0, [(0, 1, 0x00), (1, 2, 0x84), (4, 4, 0x86)])
    msgs += _data_msg(0, struct.pack(
        "<BHI", 4, 98, int((start - EPOCH).total_seconds())))
    msgs += _def_msg(1, 20, [(253, 4, 0x86), (0, 4, 0x85), (1, 4, 0x85),
                              (5, 4, 0x86), (2, 2, 0x84), (3, 1, 0x02)])
    step_km = 60 / sec_per_km
    for i in range(minutes + 1):
        ts = int(((start + timedelta(minutes=i)) - EPOCH).total_seconds())
        lat = int((41.7 + i * step_km / 111.32) * 2 ** 31 / 180)
        lon = int(-88.3 * 2 ** 31 / 180)
        dist_cm = int(i * step_km * 100000)
        alt_raw = int((200 + i) * 5 + 2500)
        hr = 150 + (i % 10)
        msgs += _data_msg(1, struct.pack(
            "<IiiIHB", ts, lat, lon, dist_cm, alt_raw, hr))
    header_no_crc = struct.pack("<BBHI", 14, 0x20, 2132, len(msgs)) + b".FIT"
    header = header_no_crc + struct.pack("<H", _crc(header_no_crc))
    return header + msgs + struct.pack("<H", _crc(header + msgs))


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _register(client):
    client.post("/register", data={"email": "alan@test.com", "password": "password123"})


def test_parse_fit_returns_summary_and_points(tmp_path):
    path = tmp_path / "run.fit"
    path.write_bytes(_build_fit())
    parsed = parse_fit(str(path))
    assert parsed["distance_km"] == pytest.approx(12.0, abs=0.1)
    assert parsed["duration_s"] == 3600
    assert parsed["elev_gain_m"] == pytest.approx(60.0, abs=0.5)
    assert parsed["start_time"].startswith("2026-11-01T10:00:00")
    assert len(parsed["points"]) == 61
    assert parsed["points"][0]["t"] == 0.0
    assert parsed["points"][-1]["t"] == 3600.0
    assert parsed["points"][0]["hr"] == 150


def test_parse_fit_rejects_garbage(tmp_path):
    path = tmp_path / "bad.fit"
    path.write_bytes(b"this is not a fit file")
    with pytest.raises(ValueError):
        parse_fit(str(path))


def test_fit_upload_saves_activity_with_ngp_rtss(client):
    _register(client)
    client.post("/threshold-pace", data={"threshold_pace": "5:00"})
    r = client.post(
        "/upload",
        files={"file": ("steady.fit", _build_fit(), "application/octet-stream")},
        follow_redirects=False,
    )
    assert r.status_code == 303
    acts = db.get_all_activities()
    assert len(acts) == 1
    assert acts[0]["filename"] == "steady.fit"
    # The fixture climbs 60 m over 12 km (a 0.5% grade), so since slice 12
    # the grade-adjusted NGP is ~292, not the raw 300 - and rTSS follows.
    assert abs(acts[0]["ngp_s_per_km"] - 292) < 3
    assert abs(acts[0]["rtss"] - 105.5) < 3


def test_fit_upload_without_threshold_saves_ngp_not_rtss(client):
    _register(client)
    client.post(
        "/upload",
        files={"file": ("steady.fit", _build_fit(), "application/octet-stream")},
        follow_redirects=False,
    )
    acts = db.get_all_activities()
    assert len(acts) == 1
    # Grade-adjusted for the fixture's 0.5% climb (see above).
    assert abs(acts[0]["ngp_s_per_km"] - 292) < 3
    assert acts[0]["rtss"] is None


def test_garbage_fit_shows_error_not_crash(client):
    _register(client)
    r = client.post(
        "/upload",
        files={"file": ("bad.fit", b"this is not a fit file", "application/octet-stream")},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert db.get_all_activities() == []
    r = client.get("/settings")
    assert "read as a run" in r.text


def test_fit_upload_requires_login(client):
    r = client.post(
        "/upload",
        files={"file": ("steady.fit", _build_fit(), "application/octet-stream")},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert r.headers["location"] == "/login"