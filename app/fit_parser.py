"""Parse FIT run files (Coros, Garmin, ...) into the same summary dicts
parse_gpx returns, so the rest of the app treats them identically:
distance_km, duration_s, elev_gain_m, start_time, and the per-point
series NGP needs (seconds from start, cumulative km, elevation, heart rate)."""

import io
import math
from datetime import timezone

from fitparse import FitFile

from app.parse_limits import MAX_TRACK_POINTS, TooManyPointsError


def _haversine_km(lat1, lon1, lat2, lon2):
    """Great-circle distance in km between two lat/lon points in degrees."""
    r = math.radians
    dlat = r(lat2 - lat1)
    dlon = r(lon2 - lon1)
    a = (math.sin(dlat / 2) ** 2
         + math.cos(r(lat1)) * math.cos(r(lat2)) * math.sin(dlon / 2) ** 2)
    return 2 * 6371.0 * math.asin(math.sqrt(a))


def _semicircles_to_degrees(value):
    """FIT stores position_lat/position_long as int32 semicircles
    (degrees * 2**31 / 180), not degrees. fitparse returns them raw,
    so convert at the point of reading - feeding semicircles into
    haversine or a route projection gives garbage. None stays None."""
    return None if value is None else value * 180.0 / (2 ** 31)


def parse_fit(path):
    """Parse a .fit file. Raises ValueError on anything that isn't a
    readable FIT activity with record messages, and
    TooManyPointsError when the record count exceeds the safety cap
    (checked during iteration, so a crafted file is rejected before
    it can exhaust memory)."""
    try:
        # Read the file into memory first and hand fitparse a BytesIO.
        # FitFile opens the path itself and, when the header is garbage,
        # raises before it ever closes that handle - the traceback keeps
        # it alive, and on Windows an open handle blocks deleting the
        # file (the upload route unlinks bad files). BytesIO is in-memory,
        # so the on-disk file is never held open by anyone.
        with open(path, "rb") as f:
            data = f.read()
        fit = FitFile(io.BytesIO(data))
        # Tuples, not dicts: (time, lat, lon, dist_m, ele, hr). At the
        # 300k cap the per-record overhead is the memory bill, and a
        # tuple costs a fraction of a dict.
        records = []
        has_gps = False
        seen = 0
        for msg in fit.get_messages("record"):
            seen += 1
            if seen > MAX_TRACK_POINTS:
                raise TooManyPointsError(seen)
            ts = msg.get_value("timestamp")
            if ts is None:
                continue
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            lat = _semicircles_to_degrees(msg.get_value("position_lat"))
            lon = _semicircles_to_degrees(msg.get_value("position_long"))
            if lat is not None and lon is not None:
                has_gps = True
            records.append((
                ts,
                lat,
                lon,
                # fitparse applies scale: distance arrives in metres.
                msg.get_value("distance"),
                msg.get_value("altitude"),
                msg.get_value("heart_rate"),
            ))
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"could not parse FIT file: {exc}") from exc
    if not records:
        raise ValueError("no record messages found")

    start_time = min(r[0] for r in records)
    end_time = max(r[0] for r in records)
    duration_s = (end_time - start_time).total_seconds()

    # Distance: prefer the watch's own cumulative distance field; fall back
    # to haversine between consecutive GPS points when it is absent.
    has_dist_field = any(r[3] is not None for r in records)
    elev_gain_m = 0.0
    prev_ele = None
    points = []
    cum_dist_km = 0.0
    prev_latlon = None
    last_dist_km = 0.0
    for ts, lat, lon, dist_m, ele, hr in records:
        if ele is not None:
            if prev_ele is not None and ele > prev_ele:
                elev_gain_m += ele - prev_ele
            prev_ele = ele
        if has_dist_field and dist_m is not None:
            cum_dist_km = dist_m / 1000
        elif lat is not None and lon is not None:
            if prev_latlon is not None:
                cum_dist_km += _haversine_km(
                    prev_latlon[0], prev_latlon[1], lat, lon)
            prev_latlon = (lat, lon)
        last_dist_km = max(last_dist_km, cum_dist_km)
        points.append({
            "t": (ts - start_time).total_seconds(),
            "dist_km": cum_dist_km,
            "ele": ele,
            "hr": hr,
        })

    return {
        "distance_km": round(last_dist_km, 2),
        "duration_s": duration_s,
        "elev_gain_m": round(elev_gain_m, 1),
        "start_time": start_time.isoformat(),
        "points": points,
        "has_gps": has_gps,
    }
