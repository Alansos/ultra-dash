"""Parse GPX run files into plain summary dicts. No database, no web - just parsing."""

import io
import os
from datetime import datetime, timezone

import gpxpy

from app.parse_limits import MAX_TRACK_POINTS, TooManyPointsError

# Tags that become point objects in gpxpy's tree. Counting them in the
# raw bytes before parsing bounds the tree gpxpy is about to build -
# checking after the parse would be too late, the memory is already
# spent. Namespaced GPX still contains the literal "<trkpt" prefix.
_POINT_TAGS = (b"<trkpt", b"<rtept", b"<wpt")


def parse_gpx(path):
    with open(path, "rb") as f:
        data = f.read()
    point_tags = sum(data.count(tag) for tag in _POINT_TAGS)
    if point_tags > MAX_TRACK_POINTS:
        raise TooManyPointsError(point_tags)
    gpx = gpxpy.parse(io.BytesIO(data))

    # Total distance in meters, converted to km
    distance_km = gpx.length_2d() / 1000

    # Walk every point once, collecting start/end time, elevation gain,
    # and the raw per-point series NGP needs (time, cumulative km, elevation).
    # Points are converted to seconds-from-start after the walk, so the
    # origin is the true earliest time even if points arrive out of order.
    start_time = None
    end_time = None
    elev_gain_m = 0.0
    prev_ele = None
    raw_points = []
    has_gps = False

    for track in gpx.tracks:
        for segment in track.segments:
            prev_point = None
            cum_dist_km = 0.0
            for point in segment.points:
                if point.latitude is not None and point.longitude is not None:
                    has_gps = True
                if point.time:
                    if start_time is None or point.time < start_time:
                        start_time = point.time
                    if end_time is None or point.time > end_time:
                        end_time = point.time
                if point.elevation is not None:
                    if prev_ele is not None and point.elevation > prev_ele:
                        elev_gain_m += point.elevation - prev_ele
                    prev_ele = point.elevation
                if point.time:
                    if prev_point is not None:
                        cum_dist_km += point.distance_2d(prev_point) / 1000
                    raw_points.append((point.time, cum_dist_km, point.elevation))
                prev_point = point

    duration_s = (end_time - start_time).total_seconds() if start_time and end_time else 0

    if start_time is None:
        # Some exports carry no timestamps at all. Fall back to the file's
        # own date so the run still lands on the dashboard instead of
        # crashing it with a NULL start_time. Points stay empty, so NGP
        # is simply unknown for such a file.
        start_time = datetime.fromtimestamp(os.path.getmtime(path), tz=timezone.utc)

    points = [
        {
            "t": (t - start_time).total_seconds(),
            "dist_km": d,
            "ele": ele,
        }
        for (t, d, ele) in raw_points
    ] if start_time else []

    return {
        "distance_km": round(distance_km, 2),
        "duration_s": duration_s,
        "elev_gain_m": round(elev_gain_m, 1),
        "start_time": start_time.isoformat(),
        "points": points,
        "has_gps": has_gps,
    }
