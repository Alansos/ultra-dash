"""FIT GPS coordinates are semicircles, not degrees.

fitparse returns position_lat/position_long raw: int32 semicircles
(degrees * 2**31 / 180). A point at 41.7N, -88.3W arrives as
497500378, -1053460033. Both consumers - parse_fit's haversine
fallback and extract_route_points - must convert to degrees first,
or distances are nonsense and the drawn route stretches/flips.
"""

import struct
from datetime import datetime, timedelta, timezone

import pytest

from app.fit_parser import _semicircles_to_degrees, parse_fit
from app.share_image import extract_route_points
from test_fit_upload import _build_fit, _crc, _data_msg, _def_msg, EPOCH


def test_semicircles_to_degrees():
    assert _semicircles_to_degrees(497500378) == pytest.approx(41.7, abs=0.01)
    assert _semicircles_to_degrees(-1053460033) == pytest.approx(-88.3, abs=0.01)
    assert _semicircles_to_degrees(0) == 0.0
    assert _semicircles_to_degrees(None) is None


def test_extract_route_points_fit_returns_degrees(tmp_path):
    path = tmp_path / "run.fit"
    path.write_bytes(_build_fit())
    points = extract_route_points(str(path))
    assert len(points) == 61
    assert points[0][0] == pytest.approx(41.7, abs=0.01)
    assert points[0][1] == pytest.approx(-88.3, abs=0.01)
    assert points[-1][0] == pytest.approx(41.81, abs=0.01)
    assert points[-1][1] == pytest.approx(-88.3, abs=0.01)
    for lat, lon in points:
        assert abs(lat) <= 90
        assert abs(lon) <= 180


def _build_fit_no_distance(minutes=60, sec_per_km=300):
    """Same steady run as _build_fit, but with no distance field at
    all, so parse_fit must fall back to haversine between GPS points."""
    start = datetime(2026, 11, 1, 10, 0, 0, tzinfo=timezone.utc)
    msgs = b""
    msgs += _def_msg(0, 0, [(0, 1, 0x00), (1, 2, 0x84), (4, 4, 0x86)])
    msgs += _data_msg(0, struct.pack(
        "<BHI", 4, 98, int((start - EPOCH).total_seconds())))
    msgs += _def_msg(1, 20, [(253, 4, 0x86), (0, 4, 0x85), (1, 4, 0x85),
                              (2, 2, 0x84), (3, 1, 0x02)])
    step_km = 60 / sec_per_km
    for i in range(minutes + 1):
        ts = int(((start + timedelta(minutes=i)) - EPOCH).total_seconds())
        lat = int((41.7 + i * step_km / 111.32) * 2 ** 31 / 180)
        lon = int(-88.3 * 2 ** 31 / 180)
        alt_raw = int((200 + i) * 5 + 2500)
        hr = 150 + (i % 10)
        msgs += _data_msg(1, struct.pack(
            "<IiiHB", ts, lat, lon, alt_raw, hr))
    header_no_crc = struct.pack("<BBHI", 14, 0x20, 2132, len(msgs)) + b".FIT"
    header = header_no_crc + struct.pack("<H", _crc(header_no_crc))
    return header + msgs + struct.pack("<H", _crc(header + msgs))


def test_parse_fit_haversine_fallback_uses_degrees(tmp_path):
    path = tmp_path / "nodist.fit"
    path.write_bytes(_build_fit_no_distance())
    parsed = parse_fit(str(path))
    assert parsed["duration_s"] == 3600
    # 60 legs of 0.2 km each: sane only if the haversine ran on
    # degrees. On raw semicircles it returns nonsense (thousands of km).
    assert parsed["distance_km"] == pytest.approx(12.0, abs=0.5)
