"""Ultra-specific training metrics. Pure functions: activity dicts in, results out.
No database, no web code here — that keeps every function trivially testable."""

import json
import math
from collections import defaultdict, deque
from datetime import date, datetime, timedelta

from app.units import (KM_TO_MI, UNITS_KM, convert_distance, distance_label,
                       pace_label, pace_s_per_unit)


def format_pace(duration_s, distance_km):
    """Pace as M:SS per km, or '—' when there is no pace to show
    (no distance, or a run with no recorded duration)."""
    if not distance_km or not duration_s:
        return "—"
    total_seconds = duration_s / distance_km
    minutes = int(total_seconds // 60)
    seconds = int(round(total_seconds % 60))
    if seconds == 60:
        minutes += 1
        seconds = 0
    return f"{minutes}:{seconds:02d}"


def _dated(activities):
    """Activities with a usable start_time. Rows imported before the
    timestamp fallback (start_time NULL) are skipped by every metric
    instead of crashing the dashboard."""
    return [a for a in activities if a.get("start_time")]


def dashboard_stats(activities, today=None, units=UNITS_KM):
    """Headline numbers for the dashboard: this week vs last week,
    longest run, and all-time totals. The *_km values are in the
    requested display units (miles when units is 'mi'); the key names
    stay *_km so callers and templates do not churn."""
    if today is None:
        today = date.today()
    monday = today - timedelta(days=today.weekday())
    last_monday = monday - timedelta(days=7)

    def km_between(start, end):
        total = 0.0
        for a in _dated(activities):
            day = datetime.fromisoformat(a["start_time"]).date()
            if start <= day < end:
                total += a["distance_km"]
        return total

    this_week = km_between(monday, today + timedelta(days=1))
    last_week = km_between(last_monday, monday)
    change_pct = round((this_week - last_week) / last_week * 100, 1) if last_week > 0 else None
    longest = max(_dated(activities), key=lambda a: a["distance_km"], default=None)
    return {
        "this_week_km": round(convert_distance(this_week, units), 1),
        "last_week_km": round(convert_distance(last_week, units), 1),
        "change_pct": change_pct,
        "longest_run": (
            {"km": round(convert_distance(longest["distance_km"], units), 1),
             "date": longest["start_time"][:10]}
            if longest else None
        ),
        "total_km": round(convert_distance(
            sum(a["distance_km"] for a in activities), units), 1),
        "total_runs": len(activities),
    }


def acwr_gauge(acwr):
    """Zone + marker position for the ACWR gauge (0–2 scale).
    Returns None when there is no ACWR to show."""
    if acwr is None:
        return None
    if acwr < 0.8:
        label, zone = "Easing off", "low"
    elif acwr <= 1.3:
        label, zone = "Sweet spot", "good"
    elif acwr <= 1.5:
        label, zone = "Climbing fast", "warn"
    else:
        label, zone = "Danger zone", "high"
    return {"value": acwr, "label": label, "zone": zone,
            "marker_pct": round(min(max(acwr, 0.0), 2.0) / 2 * 100, 1)}


def weekly_heatmap(activities, weeks=16, today=None, units=UNITS_KM):
    """Daily km grouped into Mon–Sun weeks for a GitHub-style heatmap.
    Returns {"weeks": [[{date, km, level, runs} x7] ...], "max_km": float}.
    Level 0 is a rest day; 1-4 are quartiles of the biggest day.
    runs lists the activities that STARTED that day (a multi-day run
    counts on its start day only): [{id, km, hours, elev_m}]. The km
    values are in the requested display units."""
    activities = _dated(activities)
    if today is None:
        today = date.today()
    monday = today - timedelta(days=today.weekday())
    start = monday - timedelta(weeks=weeks - 1)
    by_date = defaultdict(float)
    runs_by_date = defaultdict(list)
    for a in sorted(activities, key=lambda x: x["start_time"]):
        day = datetime.fromisoformat(a["start_time"]).date()
        by_date[day] += a["distance_km"]
        runs_by_date[day].append({
            "id": a.get("id"),
            "km": round(convert_distance(a["distance_km"], units), 1),
            "hours": round((a.get("duration_s") or 0) / 3600, 1),
            "elev_m": a.get("elev_gain_m"),
        })
    max_km = max(by_date.values(), default=0.0)
    out_weeks = []
    day = start
    for _ in range(weeks):
        week = []
        for _ in range(7):
            km = round(convert_distance(by_date.get(day, 0.0), units), 1)
            if km == 0 or max_km == 0:
                level = 0
            else:
                ratio = by_date.get(day, 0.0) / max_km
                level = 1 if ratio <= 0.25 else 2 if ratio <= 0.5 else 3 if ratio <= 0.75 else 4
            week.append({"date": str(day), "km": km, "level": level,
                         "runs": runs_by_date.get(day, [])})
            day += timedelta(days=1)
        out_weeks.append(week)
    return {"weeks": out_weeks, "max_km": round(convert_distance(max_km, units), 1)}

def _iso_week_label(key):
    """ISO week key "2026-W44" -> the Monday of that week as M/D,
    "10/26". The label is what the UI shows; grouping still uses the
    ISO key so weeks stay distinct across year boundaries."""
    year_s, week_s = key.split("-W")
    monday = date.fromisocalendar(int(year_s), int(week_s), 1)
    return f"{monday.month}/{monday.day}"


def weekly_detail(activities, units=UNITS_KM):
    """Runs grouped by ISO week, ascending — same order as weekly_load,
    so the chart's bar index lines up with this list. The km values
    are in the requested display units. The "week" value is the
    Monday of that ISO week as M/D, e.g. "10/26"."""
    activities = _dated(activities)
    by_week = defaultdict(list)
    for a in activities:
        dt = datetime.fromisoformat(a["start_time"])
        year, week, _ = dt.isocalendar()
        by_week[f"{year}-W{week:02d}"].append(a)
    return [
        {"week": _iso_week_label(w),
         "runs": [{"date": a["start_time"][:10],
                   "km": round(convert_distance(a["distance_km"], units), 1),
                   "hours": round(a["duration_s"] / 3600, 1),
                   "elev_m": a["elev_gain_m"]}
                  for a in sorted(acts, key=lambda x: x["start_time"])]}
        for w, acts in sorted(by_week.items())
    ]


def _day_chunks_for_activity(a):
    """Split one activity's load across the calendar days it spans, in
    proportion to the hours on each day. A single-day activity comes
    back as one chunk, unchanged. Returns [] without a start_time.
    km and TSS are split by time share too - an approximation when
    pace varies across days, and a Level 3 estimate (labelled as such
    in the UI). This is what keeps one race from nuking the PMC chart
    as a single-day spike."""
    if not a.get("start_time"):
        return []
    start = datetime.fromisoformat(a["start_time"])
    duration = a.get("duration_s") or 0
    if duration <= 0:
        return [{"date": start.date().isoformat(), "hours": 0.0,
                 "km": round(a.get("distance_km") or 0.0, 1),
                 "tss": a.get("rtss")}]
    end = start + timedelta(seconds=duration)
    chunks = []
    day = start.date()
    while day <= end.date():
        day_start = datetime.combine(day, datetime.min.time(), tzinfo=start.tzinfo)
        day_end = day_start + timedelta(days=1)
        overlap_start = max(start, day_start)
        overlap_end = min(end, day_end)
        hours = (overlap_end - overlap_start).total_seconds() / 3600
        if hours > 0:
            share = hours / (duration / 3600)
            chunks.append({
                "date": day.isoformat(),
                "hours": round(hours, 1),
                "km": round((a.get("distance_km") or 0.0) * share, 1),
                "tss": round(a["rtss"] * share, 1) if a.get("rtss") is not None else None,
            })
        day += timedelta(days=1)
    return chunks


def daily_tss(activities):
    """Daily TSS totals, with multi-day activities spread across the
    days they span (time share) instead of landing on the start day."""
    daily = {}
    for a in activities:
        if a.get("rtss") is None:
            continue
        for chunk in _day_chunks_for_activity(a):
            if chunk["tss"] is None:
                continue
            daily[chunk["date"]] = daily.get(chunk["date"], 0.0) + chunk["tss"]
    return daily


def daily_km_hours(activities):
    """Daily km + hours, with multi-day activities spread across the
    days they span (time share)."""
    daily = {}
    for a in _dated(activities):
        for chunk in _day_chunks_for_activity(a):
            entry = daily.setdefault(chunk["date"], {"km": 0.0, "hours": 0.0})
            entry["km"] += chunk["km"]
            entry["hours"] += chunk["hours"]
    return daily


def weekly_load(activities, units=UNITS_KM):
    """Group activities by ISO week -> km and hours (time on feet).
    Multi-day races are split across the days they actually span, so
    a race crossing a week boundary counts in both weeks. The km
    values are in the requested display units. The "week" value is
    the Monday of that ISO week as M/D, e.g. "10/26"."""
    weeks = defaultdict(lambda: {"km": 0.0, "hours": 0.0})
    for day_str, vals in daily_km_hours(activities).items():
        day = date.fromisoformat(day_str)
        year, week, _ = day.isocalendar()
        key = f"{year}-W{week:02d}"
        weeks[key]["km"] += vals["km"]
        weeks[key]["hours"] += vals["hours"]
    return [
        {"week": _iso_week_label(k), "km": round(convert_distance(v["km"], units), 1),
         "hours": round(v["hours"], 1)}
        for k, v in sorted(weeks.items())
    ]
def detect_back_to_backs(activities, threshold_km=25, units=UNITS_KM):
    """Find pairs of long runs on consecutive days — the bread and butter of ultra training.
    The threshold stays in km (it is a load rule, not a display
    number); the returned day km values are in the requested display
    units."""
    activities = _dated(activities)
    by_date = defaultdict(list)
    for a in activities:
        day = datetime.fromisoformat(a["start_time"]).date()
        by_date[day].append(a)

    long_days = sorted(
        d for d, acts in by_date.items()
        if sum(x["distance_km"] for x in acts) >= threshold_km
    )

    pairs = []
    for i in range(len(long_days) - 1):
        if (long_days[i + 1] - long_days[i]).days == 1:
            pairs.append({
                "day1": str(long_days[i]),
                "day2": str(long_days[i + 1]),
                "day1_km": round(convert_distance(sum(x["distance_km"] for x in by_date[long_days[i]]), units), 1),
                "day2_km": round(convert_distance(sum(x["distance_km"] for x in by_date[long_days[i + 1]]), units), 1),
            })
    return pairs
def rolling_7day(activities, units=UNITS_KM):
    """For each date, sum km over the trailing 7 days — your workload trend line.
    The km values are in the requested display units."""
    activities = _dated(activities)
    by_date = defaultdict(float)
    for a in activities:
        day = datetime.fromisoformat(a["start_time"]).date()
        by_date[day] += a["distance_km"]

    if not by_date:
        return []

    result = []
    day = min(by_date)
    while day <= max(by_date):
        window_km = sum(by_date.get(day - timedelta(days=i), 0.0) for i in range(7))
        result.append({"date": str(day),
                       "km_7day": round(convert_distance(window_km, units), 1)})
        day += timedelta(days=1)
    return result


def detect_spikes(weekly, threshold_pct=30):
    """Flag any week jumping more than threshold_pct over the previous week.
    Sudden spikes are where most overuse injuries come from."""
    spikes = []
    for prev, curr in zip(weekly, weekly[1:]):
        if prev["km"] == 0:
            continue
        pct = (curr["km"] - prev["km"]) / prev["km"] * 100
        if pct > threshold_pct:
            spikes.append({
                "week": curr["week"],
                "prev_km": prev["km"],
                "km": curr["km"],
                "jump_pct": round(pct, 1),
            })
    return spikes
def taper_score(activities, race_date):
    """Compare the 3 weeks before race_date against the 3 weeks before that.
    A real taper shows a clear volume drop; this returns the % reduction."""
    activities = _dated(activities)
    race_day = datetime.fromisoformat(race_date).date()
    taper_start = race_day - timedelta(weeks=3)
    base_start = race_day - timedelta(weeks=6)

    def km_between(start, end):
        total = 0.0
        for a in activities:
            day = datetime.fromisoformat(a["start_time"]).date()
            if start <= day < end:
                total += a["distance_km"]
        return total

    base_km = km_between(base_start, taper_start)
    taper_km = km_between(taper_start, race_day)
    if base_km == 0:
        return {"base_km": 0.0, "taper_km": round(taper_km, 1), "drop_pct": None}
    drop_pct = (base_km - taper_km) / base_km * 100
    return {
        "base_km": round(base_km, 1),
        "taper_km": round(taper_km, 1),
        "drop_pct": round(drop_pct, 1),
    }
def taper_guidance(activities, race_date, today=None, units=UNITS_KM):
    """Plain-English taper guidance for the dashboard.

    A normal taper lands 40-60% below the build block over the 3 weeks
    before race day. Because the race is usually still ahead, this only
    counts the taper days that have actually happened so far, and compares
    them against the same number of days in the 3 weeks before that.
    base_km / taper_km are in the requested display units; drop_pct is
    a ratio, so it is the same in either unit.
    """
    activities = _dated(activities)
    race_day = datetime.fromisoformat(race_date).date()
    if today is None:
        today = date.today()
    days_to_race = (race_day - today).days

    if days_to_race < 0:
        return {"status": "done", "days_to_race": days_to_race,
                "drop_pct": None, "base_km": 0.0, "taper_km": 0.0,
                "message": "Race day has passed — set your next race date."}

    if days_to_race > 21:
        weeks = days_to_race // 7
        return {"status": "build", "days_to_race": days_to_race,
                "drop_pct": None, "base_km": 0.0, "taper_km": 0.0,
                "message": f"{weeks} weeks until race day — too early to taper, keep building."}

    taper_start = race_day - timedelta(weeks=3)
    base_start = race_day - timedelta(weeks=6)
    elapsed = min((today - taper_start).days + 1, 21)

    def km_between(start, end):
        total = 0.0
        for a in activities:
            day = datetime.fromisoformat(a["start_time"]).date()
            if start <= day < end:
                total += a["distance_km"]
        return total

    taper_km = km_between(taper_start, today + timedelta(days=1))
    base_km = km_between(base_start, base_start + timedelta(days=elapsed))
    # Display units: converting both keeps drop_pct (a ratio) the same.
    taper_km = convert_distance(taper_km, units)
    base_km = convert_distance(base_km, units)

    if base_km == 0:
        return {"status": "nodata", "days_to_race": days_to_race,
                "drop_pct": None, "base_km": 0.0, "taper_km": round(taper_km, 1),
                "message": "No training logged in your build block — upload runs to see taper guidance."}

    drop_pct = round((base_km - taper_km) / base_km * 100, 1)
    prefix = f"{days_to_race} days to race day. "
    if drop_pct < 0:
        return {"status": "cut_more", "days_to_race": days_to_race,
                "drop_pct": drop_pct, "base_km": round(base_km, 1), "taper_km": round(taper_km, 1),
                "message": prefix + f"Volume is {abs(drop_pct)}% ABOVE your build block — time to ease off."}
    if drop_pct < 40:
        return {"status": "cut_more", "days_to_race": days_to_race,
                "drop_pct": drop_pct, "base_km": round(base_km, 1), "taper_km": round(taper_km, 1),
                "message": prefix + f"Volume is only {drop_pct}% below your build block — ease off more this week."}
    if drop_pct <= 60:
        return {"status": "on_track", "days_to_race": days_to_race,
                "drop_pct": drop_pct, "base_km": round(base_km, 1), "taper_km": round(taper_km, 1),
                "message": prefix + f"On track — volume is {drop_pct}% below your build block."}
    return {"status": "cut_too_much", "days_to_race": days_to_race,
            "drop_pct": drop_pct, "base_km": round(base_km, 1), "taper_km": round(taper_km, 1),
            "message": prefix + f"Volume is {drop_pct}% below your build block — past the usual 40–60% taper range. Keep a few short, sharp runs in."}
def acute_chronic_ratio(activities, today=None):
    """Acute:chronic workload ratio (ACWR): last 7 days vs the 4-week average.

    The standard overtraining gauge. Around 1.0 is steady, 1.3-1.5 is
    climbing fast, above 1.5 is the danger zone. Returns None when there
    is no training in the last 4 weeks to compare against.
    """
    activities = _dated(activities)
    if today is None:
        today = date.today()

    def km_between(start, end):
        total = 0.0
        for a in activities:
            day = datetime.fromisoformat(a["start_time"]).date()
            if start <= day < end:
                total += a["distance_km"]
        return total

    acute_km = km_between(today - timedelta(days=6), today + timedelta(days=1))
    chronic_km = km_between(today - timedelta(days=27), today + timedelta(days=1)) / 4
    if chronic_km == 0:
        return None
    return round(acute_km / chronic_km, 2)


def overtraining_alerts(activities, today=None):
    """Alerts when the load looks risky: ACWR danger zone + weekly spikes."""
    alerts = []
    acwr = acute_chronic_ratio(activities, today)
    if acwr is not None:
        if acwr > 1.5:
            alerts.append({"type": "acwr", "severity": "high",
                "message": f"Workload spiked — the last 7 days are {acwr}x your 4-week average. Back off before it becomes an injury."})
        elif acwr >= 1.3:
            alerts.append({"type": "acwr", "severity": "medium",
                "message": f"Workload is climbing fast — the last 7 days are {acwr}x your 4-week average."})
    for s in detect_spikes(weekly_load(activities)):
        severity = "high" if s["jump_pct"] > 50 else "medium"
        alerts.append({"type": "spike", "severity": severity,
            "message": f"{s['week']}: +{s['jump_pct']}% jump ({s['prev_km']} -> {s['km']} km) in one week."})
    return alerts


def _minetti_cost(grade):
    """Energy cost of running (J/kg/m) at a grade, Minetti et al. 2002
    (J Appl Physiol 93:1039-1046). grade is rise/run as a fraction
    (0.10 = 10% uphill). The curve is U-shaped: cheapest around -10%
    to -20% downhill, steeply more expensive uphill. Clipped to the
    measured -45%..+45% range so noisy elevation can never blow it up."""
    g = max(-0.45, min(0.45, grade))
    return (155.4 * g ** 5 - 30.4 * g ** 4 - 43.3 * g ** 3
            + 46.3 * g ** 2 + 19.5 * g + 3.6)


_MINETTI_FLAT = _minetti_cost(0.0)  # 3.6 J/kg/m on flat ground


def _smooth_elevation(points):
    """Elevation per point, smoothed with a centered ~30 s moving
    average. GPS/baro elevation is noisy point-to-point; without
    smoothing, a 1-second segment's grade would be mostly noise.
    Missing elevations are carried forward from the last known value.
    Returns None when no point has an elevation at all (then the
    grade factor is 1 everywhere). Points are assumed time-ordered."""
    eles = [p.get("ele") for p in points]
    if all(e is None for e in eles):
        return None
    filled = []
    last = None
    for e in eles:
        if e is not None:
            last = e
        filled.append(last)
    first = next(e for e in eles if e is not None)
    filled = [first if v is None else v for v in filled]
    dts = sorted(b["t"] - a["t"] for a, b in zip(points, points[1:])
                 if b["t"] > a["t"])
    median_dt = dts[len(dts) // 2] if dts else 60.0
    half = max(1, int(round(15.0 / median_dt))) if median_dt > 0 else 1
    prefix = [0.0]
    for v in filled:
        prefix.append(prefix[-1] + v)
    n = len(filled)
    return [(prefix[min(n, i + half + 1)] - prefix[max(0, i - half)])
            / (min(n, i + half + 1) - max(0, i - half))
            for i in range(n)]


def normalized_graded_pace(points):
    """Normalized Graded Pace (seconds per km) from per-point GPX data.

    Same idea as cycling's Normalized Power, applied to running speed:
    take the 30-second rolling average of speed, raise each value to the
    4th power, average (time-weighted), take the 4th root. Hard surges
    count more than easy coasting, so NGP is faster than plain average
    pace on a variable run and equals it on a perfectly steady one.
    The rolling window is a sliding window, so this stays linear even
    on a 100-miler with a point per second.

    Grade-adjusted (slice 12): each segment's speed is first converted
    to its flat-ground equivalent with the Minetti 2002 grade-cost
    curve - a 10% climb at 8:20/km costs what ~5:00/km costs on the
    flat, so it counts as 5:00/km, not 8:20. Without this a slow
    quarter on a climb reads as fading when it is really terrain.
    On flat ground the factor is exactly 1, so flat runs are
    unchanged. Returns None when there is too little data.
    """
    if not points or len(points) < 2:
        return None
    points = sorted(points, key=lambda p: p["t"])
    segments = []  # (t_start, t_end, speed_km_per_s, dist_km, point_index)
    for i, (a, b) in enumerate(zip(points, points[1:])):
        dt = b["t"] - a["t"]
        if dt <= 0:
            continue
        dd = b["dist_km"] - a["dist_km"]
        if dd < 0:
            continue
        segments.append((a["t"], b["t"], dd / dt, dd, i))
    if not segments:
        return None
    smoothed = _smooth_elevation(points)
    window = deque()  # entries [s0, s1, speed]; s0 already clipped to the window start
    win_num = 0.0  # sum(speed * overlap) inside the window
    win_den = 0.0  # sum(overlap) inside the window
    fourth_sum = 0.0
    total_time = 0.0
    for (t0, t1, sp, dd, i) in segments:
        adj = sp
        if smoothed is not None and dd > 0:
            grade = (smoothed[i + 1] - smoothed[i]) / (dd * 1000.0)
            adj = sp * _minetti_cost(grade) / _MINETTI_FLAT
        win_start = t1 - 30
        while window and window[0][1] <= win_start:
            s0, s1, osp = window.popleft()
            win_num -= osp * (s1 - s0)
            win_den -= s1 - s0
        if window and window[0][0] < win_start:
            trim = win_start - window[0][0]
            window[0][0] = win_start
            win_num -= window[0][2] * trim
            win_den -= trim
        lo = max(t0, win_start)
        if t1 > lo:
            window.append([lo, t1, adj])
            win_num += adj * (t1 - lo)
            win_den += t1 - lo
        if win_den <= 0:
            continue
        rolling = win_num / win_den
        fourth_sum += (rolling ** 4) * (t1 - t0)
        total_time += t1 - t0
    if total_time <= 0:
        return None
    ngp_speed = (fourth_sum / total_time) ** 0.25  # km/s
    if ngp_speed <= 0:
        return None
    return 1 / ngp_speed  # seconds per km


def _quarterize(points, total_km):
    """Split points into 4 quarters by cumulative distance."""
    quarters = [[], [], [], []]
    for p in points:
        idx = min(3, int(p["dist_km"] / total_km * 4)) if total_km else 0
        quarters[idx].append(p)
    return quarters


def _elev_gain(points):
    """Elevation gain (m) over a point series: sum of positive steps."""
    gain = 0.0
    prev = None
    for p in points:
        ele = p.get("ele")
        if ele is None:
            continue
        if prev is not None and ele > prev:
            gain += ele - prev
        prev = ele
    return gain


LONG_RUN_MIN_KM = 50.0
LONG_RUN_MIN_HOURS = 6.0


def quarter_analysis(points, distance_km, duration_s):
    """Night-fade numbers for one long run, from its per-point series.

    Quarters are split by distance (25% each) and each quarter's NGP
    is grade-adjusted (Minetti), so a slow quarter on a climb does not
    read as fade. Returns None for runs too short to show fade (under
    50 km and under 6 h) or with no usable points (e.g. no timestamps
    in the file). Otherwise a dict with per-quarter NGP + vert, the
    first/second-half NGPs, fade % = (second - first) / first, and the
    hour the fade starts (first quarter >10% slower than the fastest).
    Fade % is descriptive arithmetic on measured data (Level 2
    evidence), not a prediction.
    """
    if not points or len(points) < 2:
        return None
    long_enough = ((distance_km and distance_km >= LONG_RUN_MIN_KM)
                   or (duration_s and duration_s >= LONG_RUN_MIN_HOURS * 3600))
    if not long_enough:
        return None
    quarters = _quarterize(points, distance_km)
    qinfo = []
    for q in quarters:
        ngp = normalized_graded_pace(q) if len(q) >= 2 else None
        qinfo.append({
            "ngp": round(ngp, 1) if ngp else None,
            "vert_m": round(_elev_gain(q), 1),
            "dist_km": round(q[-1]["dist_km"] - q[0]["dist_km"], 2) if len(q) >= 2 else 0.0,
            "duration_s": round(q[-1]["t"] - q[0]["t"], 1) if len(q) >= 2 else 0.0,
            "start_t": q[0]["t"] if q else None,
        })
    first_half = normalized_graded_pace(quarters[0] + quarters[1])
    second_half = normalized_graded_pace(quarters[2] + quarters[3])
    fade_pct = None
    if first_half and second_half:
        fade_pct = round((second_half - first_half) / first_half * 100, 1)
    fade_start_hour = None
    present = [q["ngp"] for q in qinfo if q["ngp"] is not None]
    if present:
        fastest = min(present)
        for q in qinfo:
            if q["ngp"] is not None and q["ngp"] > fastest * 1.10:
                fade_start_hour = int(q["start_t"] // 3600) + 1
                break
    return {
        "quarters": qinfo,
        "first_half_ngp": round(first_half, 1) if first_half else None,
        "second_half_ngp": round(second_half, 1) if second_half else None,
        "fade_pct": fade_pct,
        "fade_start_hour": fade_start_hour,
    }


def fade_columns(points, distance_km, duration_s):
    """The activity-table columns slice 12 stores, from a parsed run's
    point series. All None when the run has no fade data (short run,
    no timestamps, or a row imported before this slice)."""
    cols = {
        "ngp_q1_s_per_km": None, "ngp_q2_s_per_km": None,
        "ngp_q3_s_per_km": None, "ngp_q4_s_per_km": None,
        "vert_q1_m": None, "vert_q2_m": None,
        "vert_q3_m": None, "vert_q4_m": None,
        "ngp_first_half_s_per_km": None,
        "ngp_second_half_s_per_km": None,
        "fade_start_hour": None,
    }
    analysis = quarter_analysis(points, distance_km, duration_s)
    if analysis is None:
        return cols
    for i, q in enumerate(analysis["quarters"], 1):
        cols[f"ngp_q{i}_s_per_km"] = q["ngp"]
        cols[f"vert_q{i}_m"] = q["vert_m"]
    cols["ngp_first_half_s_per_km"] = analysis["first_half_ngp"]
    cols["ngp_second_half_s_per_km"] = analysis["second_half_ngp"]
    cols["fade_start_hour"] = analysis["fade_start_hour"]
    return cols


NIGHT_START_HOUR = 22  # 10pm: the late quarters earn "night fade" only
NIGHT_END_HOUR = 5     # 5am: when they actually fell in this window.


def is_night_fade(start_time, duration_s):
    """True when a run's late quarters (its second half) fell at night.

    v1 rule: the second half of the run overlaps the 10pm-5am local
    clock window. start_time is the run's recorded local start
    ("YYYY-MM-DDTHH:MM:SS"); duration_s the run length in seconds.
    False when there is no start time or no duration. True sunset /
    sunrise is a later upgrade; the clock window is the v1 rule.
    """
    if not start_time or not duration_s:
        return False
    try:
        start = datetime.fromisoformat(start_time)
    except ValueError:
        return False
    # Stored times carry a "Z" from GPX but the app reads them as the
    # run's local clock time everywhere else; drop the tzinfo so the
    # night-window comparison stays naive like the rest of the app.
    if start.tzinfo is not None:
        start = start.replace(tzinfo=None)
    half = start + timedelta(seconds=duration_s / 2)
    end = start + timedelta(seconds=duration_s)
    day = half.date() - timedelta(days=1)
    while day <= end.date():
        night_start = datetime(day.year, day.month, day.day,
                               NIGHT_START_HOUR)
        night_end = night_start + timedelta(
            hours=(NIGHT_END_HOUR + 24 - NIGHT_START_HOUR) % 24)
        if half < night_end and end > night_start:
            return True
        day += timedelta(days=1)
    return False


def fade_label(start_time, duration_s):
    """The label for a run's fade: "Night fade" only when the late
    quarters fell at night, "Fade" otherwise. Fade is the label
    always; night is earned, never assumed."""
    return "Night fade" if is_night_fade(start_time, duration_s) else "Fade"


def fade_trend(activities, units=UNITS_KM):
    """Race-to-race fade trend: long runs with first/second-half NGP,
    oldest first. Each entry is {date, km, fade_pct, is_night_fade}; km is in the
    requested display units."""
    out = []
    for a in _dated(activities):
        h1 = a.get("ngp_first_half_s_per_km")
        h2 = a.get("ngp_second_half_s_per_km")
        if not h1 or not h2:
            continue
        out.append({
            "date": a["start_time"][:10],
            "km": round(convert_distance(a["distance_km"], units), 1),
            "fade_pct": round((h2 - h1) / h1 * 100, 1),
            "is_night_fade": is_night_fade(a.get("start_time"),
                                           a.get("duration_s")),
        })
    return sorted(out, key=lambda r: r["date"])


def latest_fade_activity(activities):
    """The most recent run with quarter NGP data - the fade hero's
    run - or None. Quarters are what the hero chart and the night
    timeline are drawn from."""
    best = None
    for a in _dated(activities):
        if all(a.get(f"ngp_q{i}_s_per_km") for i in range(1, 5)):
            if best is None or a["start_time"] > best["start_time"]:
                best = a
    return best


# SVG geometry for the night timeline (viewBox 0 0 335 190, like the
# mockup): the chart sits inside an 8px left margin and a 14px top
# margin, with the hour axis below it.
_TIMELINE_W = 335
_TIMELINE_X0 = 8
_TIMELINE_WID = 319
_TIMELINE_Y0 = 18
_TIMELINE_H = 118


def _clock_hhmm(dt):
    return f"{dt.hour:02d}:{dt.minute:02d}"


def night_timeline(activity, units=UNITS_KM):
    """Fade-first hero data for one long run: its quarter paces plus a
    day/night timeline, both from data the app already stores.

    Quarters are the four stored NGP values (grade-adjusted pace);
    the timeline plots them at their elapsed midpoints and shades
    the night hours (22:00-05:00) the run actually passed through,
    from the run's recorded start clock time. Returns None when the
    run has no quarter data, no start time, or no duration.

    The returned dict is template-ready: quarter bar heights and
    SVG coordinates are computed here, so the template only renders
    numbers. "bar_pct" is pace relative to the slowest quarter
    (taller bar = slower quarter - the fade, drawn). Night bands
    are exact hour-boundary intervals, merged across midnight.
    """
    quarters_ngp = [activity.get(f"ngp_q{i}_s_per_km") for i in range(1, 5)]
    if not all(quarters_ngp):
        return None
    start_time = activity.get("start_time")
    duration = activity.get("duration_s") or 0
    if not start_time or duration <= 0:
        return None
    try:
        start = datetime.fromisoformat(start_time)
    except ValueError:
        return None
    # Stored times carry a "Z" from GPX but the app reads them as the
    # run's local clock time everywhere else; drop the tzinfo so the
    # night-window comparison stays naive like the rest of the app.
    if start.tzinfo is not None:
        start = start.replace(tzinfo=None)
    end = start + timedelta(seconds=duration)
    paces = [format_pace(pace_s_per_unit(q, units), 1)
             for q in quarters_ngp]
    fastest, slowest = min(quarters_ngp), max(quarters_ngp)
    quarters = []
    for i, (q, pace) in enumerate(zip(quarters_ngp, paces)):
        mid = start + timedelta(seconds=duration * (i + 0.5) / 4)
        x_pct = (i + 0.5) / 4 * 100
        if slowest > fastest:
            y_pct = (slowest - q) / (slowest - fastest) * 70 + 10
        else:
            y_pct = 45.0
        quarters.append({
            "label": f"Q{i + 1}",
            "pace": pace,
            "bar_pct": round(q / slowest * 100),
            "x_pct": round(x_pct, 1),
            "clock": _clock_hhmm(mid),
            "svg_x": round(_TIMELINE_X0 + x_pct / 100 * _TIMELINE_WID, 1),
            "svg_y": round(_TIMELINE_Y0 + y_pct / 100 * _TIMELINE_H, 1),
        })
    # Night bands: walk the run hour by hour; an hour is night when
    # its clock hour is 22, 23, 0, 1, 2, 3 or 4.
    night_hours = set(range(NIGHT_START_HOUR, 24)) | set(
        range(0, NIGHT_END_HOUR))
    spans = []
    hour = start.replace(minute=0, second=0, microsecond=0)
    while hour < end:
        nxt = hour + timedelta(hours=1)
        seg_start = max(start, hour)
        seg_end = min(end, nxt)
        if seg_start < seg_end and hour.hour in night_hours:
            spans.append((seg_start, seg_end))
        hour = nxt
    merged = []
    for s, e in spans:
        if merged and merged[-1][1] == s:
            merged[-1] = (merged[-1][0], e)
        else:
            merged.append((s, e))
    night_bands = []
    for s, e in merged:
        x0 = (s - start).total_seconds() / duration * 100
        x1 = (e - start).total_seconds() / duration * 100
        night_bands.append({
            "x0_pct": round(x0, 1),
            "x1_pct": round(x1, 1),
            "label": f"{_clock_hhmm(s)} – {_clock_hhmm(e)}",
            "svg_x": round(_TIMELINE_X0 + x0 / 100 * _TIMELINE_WID, 1),
            "svg_width": round((x1 - x0) / 100 * _TIMELINE_WID, 1),
        })
    # Axis: start clock, end clock, and each night band's edges.
    axis = [{"x_pct": 0.0, "label": _clock_hhmm(start),
             "svg_x": _TIMELINE_X0},
            {"x_pct": 100.0, "label": _clock_hhmm(end),
             "svg_x": _TIMELINE_X0 + _TIMELINE_WID}]
    for b in night_bands:
        axis.append({"x_pct": b["x0_pct"],
                     "label": b["label"].split(" – ")[0],
                     "svg_x": b["svg_x"]})
        axis.append({"x_pct": b["x1_pct"],
                     "label": b["label"].split(" – ")[1],
                     "svg_x": round(b["svg_x"] + b["svg_width"], 1)})
    axis = sorted(axis, key=lambda a: a["x_pct"])
    seen = set()
    deduped = []
    for a in axis:
        if a["label"] in seen:
            continue
        seen.add(a["label"])
        deduped.append(a)
    return {
        "date": start_time[:10],
        "km": round(convert_distance(activity.get("distance_km") or 0.0,
                                     units), 1),
        "duration_display": format_duration(duration),
        "is_night_fade": is_night_fade(start_time, duration),
        "quarters": quarters,
        "night_bands": night_bands,
        "axis": deduped[:5],
    }

# --- Descent load (slice 23) ---

DESCENT_MIN_GRADE = 0.01  # 1% downhill: gentler segments do not count


def descent_load(points):
    """Descent dose for one run, from its per-point series.

    For each descending segment, dose = descent vert (m) x descent
    speed (m/s), summed over the run. Unit: m^2/s. Uphill segments
    do not count; a flat run scores 0. The dose is exact arithmetic
    on the watch's elevation and distance; what it means for muscle
    damage is NOT measured - descent load is a dose against a rolling
    baseline, never a damage score (Level 3 evidence: Tsukiyo's own
    heuristic, unvalidated).

    Elevation is smoothed with the same ~30 s centered moving average
    NGP uses, and a segment only counts when it is steeper than 1%
    downhill: raw GPS/baro elevation wanders on flat ground, and
    without the floor a flat run would accumulate a phantom dose.
    Returns {"load": ..., "vert_m": ...} (vert_m is the total descent
    in metres), or None when there are too few points or no elevation
    at all.
    """
    if not points or len(points) < 2:
        return None
    points = sorted(points, key=lambda p: p["t"])
    smoothed = _smooth_elevation(points)
    if smoothed is None:
        return None
    load = 0.0
    vert = 0.0
    for i, (a, b) in enumerate(zip(points, points[1:])):
        dt = b["t"] - a["t"]
        if dt <= 0:
            continue
        dd = b["dist_km"] - a["dist_km"]
        if dd <= 0:
            continue
        drop = smoothed[i] - smoothed[i + 1]
        if drop <= 0:
            continue
        grade = drop / (dd * 1000.0)
        if grade < DESCENT_MIN_GRADE:
            continue
        speed = dd * 1000.0 / dt  # m/s
        load += drop * speed
        vert += drop
    return {"load": round(load, 1), "vert_m": round(vert, 1)}

def descent_columns(points):
    """The activity-table columns slice 23 stores, from a parsed run's
    point series. Both None when the run has no descent data (no
    timestamps, no elevation, or a row imported before this slice)."""
    cols = {"descent_load": None, "descent_vert_m": None}
    result = descent_load(points)
    if result is None:
        return cols
    cols["descent_load"] = result["load"]
    cols["descent_vert_m"] = result["vert_m"]
    return cols


def descent_load_summary(activities, today=None):
    """Descent load this week vs the 4-week baseline.

    This week is the 7 days ending today; the baseline is the average
    weekly descent load over the 28 days before that. Runs with no
    stored descent load (imported before slice 23) are left out of
    both sums - their dose is unknown, not zero. The whole activity
    counts on its start date (a multi-day race is not split across
    days for descent). Ratio is this week / baseline, or None when
    there is no baseline to compare against.
    """
    if today is None:
        today = date.today()
    this_start = today - timedelta(days=6)
    base_start = today - timedelta(days=34)
    base_end = today - timedelta(days=7)
    this_load = 0.0
    this_vert = 0.0
    base_load = 0.0
    has_data = False
    for a in _dated(activities):
        load = a.get("descent_load")
        if load is None:
            continue
        day = datetime.fromisoformat(a["start_time"]).date()
        if this_start <= day <= today:
            this_load += load
            this_vert += a.get("descent_vert_m") or 0.0
            has_data = True
        elif base_start <= day <= base_end:
            base_load += load
            has_data = True
    baseline = base_load / 4.0 if base_load > 0 else None
    return {
        "has_data": has_data,
        "this_week_load": round(this_load),
        "this_week_vert_m": round(this_vert),
        "baseline_weekly_load": round(baseline) if baseline is not None else None,
        "ratio": round(this_load / baseline, 1) if baseline else None,
    }



# --- Multi-day view (slice 14) ---

def day_chunks_from_points(points, start_time_iso, threshold_s_per_km=None):
    """Per-calendar-day chunks of one activity from its point series:
    hours, km, grade-adjusted NGP, vert, and TSS per day (TSS needs a
    threshold pace). Each segment is assigned to the day its midpoint
    falls on. Used at upload time; the chunks are stored as JSON
    because points are not persisted. Returns [] for a single-day
    activity (nothing to split) or unusable points."""
    if not points or len(points) < 2 or not start_time_iso:
        return []
    try:
        start_dt = datetime.fromisoformat(start_time_iso)
    except ValueError:
        return []
    points = sorted(points, key=lambda p: p["t"])
    by_day = defaultdict(list)  # date -> points starting a segment that day
    seg_by_day = defaultdict(list)  # date -> [(dist_km, seconds, ele_delta)]
    for a, b in zip(points, points[1:]):
        dt = b["t"] - a["t"]
        if dt <= 0:
            continue
        dd = b["dist_km"] - a["dist_km"]
        if dd < 0:
            continue
        mid = start_dt + timedelta(seconds=(a["t"] + b["t"]) / 2)
        day = mid.date().isoformat()
        ele_delta = 0.0
        if a.get("ele") is not None and b.get("ele") is not None:
            ele_delta = b["ele"] - a["ele"]
        seg_by_day[day].append((dd, dt, ele_delta))
        by_day[day].append(a)
    last_day = (start_dt + timedelta(seconds=points[-1]["t"])).date().isoformat()
    by_day[last_day].append(points[-1])
    if len(seg_by_day) <= 1:
        return []
    chunks = []
    for day in sorted(seg_by_day):
        segs = seg_by_day[day]
        seconds = sum(s[1] for s in segs)
        day_points = by_day[day]
        ngp = normalized_graded_pace(day_points) if len(day_points) >= 2 else None
        chunks.append({
            "date": day,
            "hours": round(seconds / 3600, 1),
            "km": round(sum(s[0] for s in segs), 1),
            "ngp": round(ngp, 1) if ngp else None,
            "vert_m": round(sum(s[2] for s in segs if s[2] > 0), 1),
            "tss": rtss(seconds, ngp, threshold_s_per_km),
        })
    return chunks


def day_chunks_json(points, start_time_iso, threshold_s_per_km=None):
    """JSON string of per-day chunks for storage, or None for a
    single-day activity (or unusable points)."""
    chunks = day_chunks_from_points(points, start_time_iso, threshold_s_per_km)
    if not chunks:
        return None
    return json.dumps(chunks)


# --- Fuel log (slice 13) ---

# Andrew's per-hour targets: the defaults. They live in the users table
# per user and are editable there - never hard-code them as fixed
# constants in the scoring. 22 fl oz = 650 ml.
DEFAULT_FUEL_TARGETS = {"carbs_g": 75.0, "sodium_mg": 450.0, "fluid_ml": 650.0}
OZ_TO_ML = 29.5735


def fuel_hours(duration_s):
    """How many one-hour rows the fuel log has: round up, so a 6 h 10 m
    run has 7 rows (the last hour is partial). 0 when there is no
    duration (e.g. a run with no timestamps)."""
    if not duration_s:
        return 0
    whole = int(duration_s // 3600)
    return whole + (1 if duration_s % 3600 else 0)


def score_fuel_hour(log_row, targets):
    """Score one logged hour against the per-hour targets. Each nutrient
    is exact arithmetic: actual / target as a percent, hit at 100%+.
    A missing log row scores 0 on everything (a missed hour)."""
    out = {}
    for key, target_key in (("carbs", "carbs_g"), ("sodium", "sodium_mg"),
                            ("fluid", "fluid_ml")):
        actual = (log_row or {}).get(target_key)
        target = targets.get(target_key)
        if target:
            pct = round((actual or 0) / target * 100, 1)
        else:
            pct = None
        out[f"{key}_pct"] = pct
        out[f"{key}_hit"] = pct is not None and pct >= 100
    return out


def missed_fuel_hours(logs, duration_s):
    """Ranges of 1-based hours with no carbs logged (no row at all, or
    a row with 0 g). Returns [{"start": h, "end": h}, ...] with
    consecutive missed hours grouped, e.g. hours 7-9 as one range."""
    hours = fuel_hours(duration_s)
    if hours == 0:
        return []
    by_hour = {row["hour"]: row for row in (logs or [])}
    missed = [h for h in range(1, hours + 1)
              if not (by_hour.get(h) or {}).get("carbs_g")]
    ranges = []
    for h in missed:
        if ranges and ranges[-1]["end"] == h - 1:
            ranges[-1]["end"] = h
        else:
            ranges.append({"start": h, "end": h})
    return ranges


def rtss(duration_s, ngp_s_per_km, threshold_s_per_km):
    """Running Training Stress Score for one activity.

    rTSS = IF^2 x hours x 100, where IF = threshold pace / NGP
    (a pace ratio: a faster-than-threshold NGP gives IF > 1). One hour
    exactly at threshold pace scores 100. Returns None without a
    threshold pace or an NGP.
    """
    if not duration_s or not ngp_s_per_km or not threshold_s_per_km:
        return None
    intensity_factor = threshold_s_per_km / ngp_s_per_km
    return round(intensity_factor ** 2 * (duration_s / 3600) * 100, 1)


def pmc(activities, today=None):
    """Performance Management Chart: CTL (fitness), ATL (fatigue), TSB (form).

    Daily TSS comes from each activity's rTSS (slice 9). CTL is the
    42-day exponentially weighted moving average of daily TSS, ATL the
    7-day one, TSB = CTL - ATL. Days with no run count as 0 TSS.
    Starts at 0 on the first logged day, so it takes ~6 weeks to fill
    in - same as TrainingPeaks. A multi-day race has its TSS spread
    across the days it spans (slice 14) instead of landing on one day,
    so one race cannot spike a single day. Returns None when no
    activity has an rTSS.
    """
    daily = daily_tss(activities)
    if not daily:
        return None
    if today is None:
        today = date.today()
    first = min(date.fromisoformat(d) for d in daily)
    ctl = 0.0
    atl = 0.0
    series = []
    day = first
    while day <= today:
        tss = daily.get(day.isoformat(), 0.0)
        ctl += (tss - ctl) / 42
        atl += (tss - atl) / 7
        series.append({
            "date": day.isoformat(),
            "ctl": round(ctl, 1),
            "atl": round(atl, 1),
            "tsb": round(ctl - atl, 1),
        })
        day += timedelta(days=1)
    latest = series[-1]
    return {
        "ctl": latest["ctl"],
        "atl": latest["atl"],
        "tsb": latest["tsb"],
        "series": series[-90:],
    }

def format_sleep(minutes):
    """Minutes of sleep as '7h 23m'; None stays None (the template
    renders the dash) so this module keeps no non-ASCII literals."""
    if minutes is None:
        return None
    return f"{int(minutes) // 60}h {int(minutes) % 60:02d}m"


def score_band(score):
    """Band for a 0-100 sleep score: poor below 60, fair 60-79, good 80
    and up. Tsukiyo's own display bands, not COROS's official bands.
    None stays None."""
    if score is None:
        return None
    if score < 60:
        return "poor"
    if score < 80:
        return "fair"
    return "good"


def sleep_summary(rows):
    """Summarize sleep rows for the dashboard card.

    Returns the last night (raw row + display strings), the 7-day
    average and how many nights it covers, and the 7-day average sleep
    score when COROS reports one, plus the last night's score with a
    display band for each score. Sleep is context only: nothing here
    feeds load, fitness, or fatigue math, by design.
    """
    empty = {"last": None, "last_date": None, "last_total_display": None,
             "last_deep_display": None, "last_rem_display": None,
             "avg_7d_display": None, "nights_7d": 0, "avg_score_7d": None,
             "last_score": None, "last_score_band": None,
             "avg_score_band": None}
    if not rows:
        return empty
    ordered = sorted(rows, key=lambda r: r["date"])
    last = ordered[-1]
    week = ordered[-7:]
    totals = [r["total_minutes"] for r in week
              if r.get("total_minutes") is not None]
    scores = [r["score"] for r in week if r.get("score") is not None]
    avg_7d = round(sum(totals) / len(totals)) if totals else None
    avg_score = round(sum(scores) / len(scores)) if scores else None
    last_score = round(last["score"]) if last.get("score") is not None else None
    return {
        "last": last,
        "last_date": last["date"],
        "last_total_display": format_sleep(last.get("total_minutes")),
        "last_deep_display": format_sleep(last.get("deep_minutes")),
        "last_rem_display": format_sleep(last.get("rem_minutes")),
        "avg_7d_display": format_sleep(avg_7d),
        "nights_7d": len(totals),
        "avg_score_7d": avg_score,
        "last_score": last_score,
        "last_score_band": score_band(last_score),
        "avg_score_band": score_band(avg_score),
    }


def hrv_trend(rows):
    """Summarize nightly HRV rows for the dashboard card.

    Returns the last night, the 7-day and 30-day averages (over the
    nights COROS actually reported - a missing night is a gap, not a
    zero), the last night against its COROS baseline, a trend
    direction, and the per-night series for the 7-day and 30-day
    chart views. HRV is a watch measurement in ms: nothing here feeds
    load, fitness, or fatigue math, by design - same as sleep.

    Direction compares the 7-day average with the 30-day average:
    up when 5% or more above, down when 5% or more below, flat
    otherwise. A single night cannot show a direction (there is no
    30-day average to compare with), so direction is None then.
    """
    empty = {"has_data": False, "last": None, "last_ms": None,
             "last_date": None, "evaluation": None,
             "avg_7d": None, "avg_30d": None,
             "nights_7d": 0, "nights_30d": 0,
             "baseline_ms": None, "vs_baseline_pct": None,
             "direction": None, "series_7d": [], "series_30d": []}
    values = [r for r in rows if r.get("hrv_ms") is not None]
    if not values:
        return empty
    ordered = sorted(values, key=lambda r: r["date"])
    last = ordered[-1]
    week = ordered[-7:]
    month = ordered[-30:]
    avg_7d = round(sum(r["hrv_ms"] for r in week) / len(week))
    avg_30d = round(sum(r["hrv_ms"] for r in month) / len(month))
    baseline = last.get("baseline_ms")
    vs_baseline = None
    if baseline:
        vs_baseline = round((last["hrv_ms"] - baseline) / baseline * 100)
    direction = None
    if len(month) >= 2 and avg_30d:
        pct = (avg_7d - avg_30d) / avg_30d * 100
        if pct >= 5:
            direction = "up"
        elif pct <= -5:
            direction = "down"
        else:
            direction = "flat"
    return {
        "has_data": True,
        "last": last,
        "last_ms": last["hrv_ms"],
        "last_date": last["date"],
        "evaluation": last.get("evaluation"),
        "avg_7d": avg_7d,
        "avg_30d": avg_30d,
        "nights_7d": len(week),
        "nights_30d": len(month),
        "baseline_ms": baseline,
        "vs_baseline_pct": vs_baseline,
        "direction": direction,
        "series_7d": [{"date": r["date"], "hrv_ms": r["hrv_ms"]}
                      for r in week],
        "series_30d": [{"date": r["date"], "hrv_ms": r["hrv_ms"]}
                       for r in month],
    }


def format_duration(seconds):
    """Seconds as '4:23:40' (h:mm:ss) or '22:36' (m:ss) under an hour;
    None stays None."""
    if seconds is None:
        return None
    total = int(round(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


# Personal records (PRs): the fastest time per standard race distance.
# The distance set is the standard road distances plus every distance
# the seeded race directory offers (CMAR, Leadville, Mammoth 200,
# Potawatomi, Kettle Moraine, Frozen Gnome). A PR only exists for a
# distance the user has actually completed at one of these distances;
# a training run at an in-between distance (say 33 km) holds no PR,
# or every run would be a record at its own distance.
PR_DISTANCES_KM = {
    5.0: "5K",
    10.0: "10K",
    21.1: "Half marathon",
    42.2: "Marathon",
    48.3: "30 mi",
    50.0: "50K",
    61.2: "38 mi",
    80.5: "50 mi",
    100.0: "100K",
    160.9: "100 mi",
    241.4: "150 mi",
    321.9: "200 mi",
    351.0: "351K",
}

# How close a watch file must be to count as a standard distance.
# GPS and course measurement never land exactly on the number (a
# 50.4 km file is a 50K, a 10.2 km file is a 10K), so an activity
# matches the nearest standard distance when it is within the
# larger of 0.5 km or 2% of that distance: 0.5 km for a 10K, 1 km
# for a 50K, about 3.2 km for a 100-miler. Two standards never both
# match the same file closely enough to matter (the closest pair,
# 30 mi and 50K, are 1.7 km apart); the nearest one wins.
PR_MIN_TOLERANCE_KM = 0.5
PR_TOLERANCE_PCT = 0.02


def pr_distance_for(distance_km):
    """The standard race distance an activity counts for, or None.
    The nearest standard distance within tolerance wins; anything
    further out (a 33 km training run, a 52 km long run) is not a
    race distance and never holds a PR."""
    if not distance_km:
        return None
    best = None
    best_gap = None
    for standard_km in PR_DISTANCES_KM:
        tolerance = max(PR_MIN_TOLERANCE_KM,
                        standard_km * PR_TOLERANCE_PCT)
        gap = abs(distance_km - standard_km)
        if gap <= tolerance and (best_gap is None or gap < best_gap):
            best = standard_km
            best_gap = gap
    return best


def personal_records(activities):
    """One record per standard distance the user has actually run:
    the fastest time, the run that set it, and its date. Runs are
    read oldest first and a later run only takes the record by
    beating it - an exact tie keeps the earlier run, so the first
    run at a distance is its PR until something faster comes along.
    Runs with no duration, no distance, or no standard-distance
    match are skipped. Sorted shortest distance first."""
    best = {}
    ordered = sorted(activities,
                     key=lambda a: (a.get("start_time") or "",
                                    a.get("id") or 0))
    for a in ordered:
        distance_km = a.get("distance_km")
        duration_s = a.get("duration_s")
        if not distance_km or not duration_s:
            continue
        standard_km = pr_distance_for(distance_km)
        if standard_km is None:
            continue
        current = best.get(standard_km)
        if current is None or duration_s < current["duration_s"]:
            best[standard_km] = {
                "distance_km": standard_km,
                "label": PR_DISTANCES_KM[standard_km],
                "duration_s": duration_s,
                "duration_display": format_duration(duration_s),
                "activity_id": a.get("id"),
                "date": (a.get("start_time") or "")[:10] or None,
                "actual_km": distance_km,
            }
    return [best[km] for km in sorted(best)]


def predict_50k(fitness):
    """Flat-course 50K prediction from COROS race predictions, via
    Riegel's formula: T2 = T1 * (50 / D1) ** 1.06, where T1 is the
    COROS prediction for distance D1 in km. Prefers the longest
    prediction available (marathon, then half, 10K, 5K) because the
    extrapolation is shortest from the longest race.

    Returns {"seconds", "pace_s_per_km", "based_on"} or None when no
    COROS prediction exists. This is a flat-course equivalent only:
    a mountain 50K with big vert and altitude will be much slower.
    Context only: nothing here feeds load, fitness, or fatigue math.
    """
    if not fitness:
        return None
    predictions = fitness.get("predictions") or {}
    for based_on, distance_km in (("marathon", 42.195), ("half", 21.0975),
                                  ("10k", 10.0), ("5k", 5.0)):
        seconds = predictions.get(based_on)
        if seconds is None:
            continue
        try:
            seconds = float(seconds)
        except (TypeError, ValueError):
            continue
        if seconds <= 0:
            continue
        total = round(seconds * (50.0 / distance_km) ** 1.06)
        return {"seconds": total,
                "pace_s_per_km": round(total / 50.0),
                "based_on": based_on}
    return None

# --- Race preparation (slice 22) ---

FADE_FLAG_PCT = 15.0
FUEL_FLAG_PCT = 50.0
HISTORY_GAP_DAYS = 45  # a hole this big in the training history makes the
# fitness numbers unreliable: they are built from recent load, and a
# gap means whole weeks of training are simply missing.


def long_runs(activities):
    """Long runs for the durability/fueling pillars: >= 50 km or >= 6 h,
    dated, most recent first."""
    runs = [a for a in _dated(activities)
            if ((a.get("distance_km") or 0) >= LONG_RUN_MIN_KM
                or (a.get("duration_s") or 0) >= LONG_RUN_MIN_HOURS * 3600)]
    return sorted(runs, key=lambda a: a["start_time"], reverse=True)


def _vert_between(activities, start, end):
    """Total elevation gain (m) of runs starting in [start, end)."""
    total = 0.0
    for a in _dated(activities):
        day = datetime.fromisoformat(a["start_time"]).date()
        if start <= day < end:
            total += a.get("elev_gain_m") or 0.0
    return round(total)


def _ranges_text(ranges):
    """[{"start": 7, "end": 8}] -> "hours 7-8". A single-hour range
    reads "hour 7". Same shape as the weekly email's version, kept
    local so metrics stays free of the email module."""
    parts = []
    for r in ranges:
        if r["start"] == r["end"]:
            parts.append(f"hour {r['start']}")
        else:
            parts.append(f"hours {r['start']}-{r['end']}")
    return ", ".join(parts)

def race_prep_context(race_date, activities, fuel_logs, fuel_targets, sleep,
                      fitness=None, threshold_pace_s_per_km=None, today=None,
                      units=UNITS_KM):
    """Race preparation: measured pillars only, never an invented score.

    race_date is "YYYY-MM-DD" or None (no race set -> the card shows
    its empty state). fuel_logs maps activity id -> that run's fuel log
    rows; sleep is the sleep_summary() dict; fitness is the stored
    fitness assessment row or None. A pillar is flagged only when a
    concrete rule fires: durability fade over 15%, fueling adherence
    under 50%. Elevation, aerobic, and sleep are context numbers only.
    Distance values (durability run_km, longest_30d_km) and the
    threshold pace display are in the requested display units; vert
    stays in metres and CTL/VO2max are unit-free.
    """
    if today is None:
        today = date.today()
    race_day = None
    days_to_race = None
    if race_date:
        try:
            race_day = datetime.fromisoformat(race_date).date()
            days_to_race = (race_day - today).days
        except ValueError:
            race_day = None

    # Durability: fade on the most recent long run, plus the longest
    # run in the last 30 days. No quarter data -> no fade number and
    # no flag; missing data never flags.
    longs = long_runs(activities)
    recent = longs[0] if longs else None
    fade_pct = None
    fade_start_hour = None
    if recent is not None:
        h1 = recent.get("ngp_first_half_s_per_km")
        h2 = recent.get("ngp_second_half_s_per_km")
        if h1 and h2:
            fade_pct = round((h2 - h1) / h1 * 100, 1)
        fade_start_hour = recent.get("fade_start_hour")
    window_start = today - timedelta(days=29)
    recent_30 = [a for a in _dated(activities)
                 if window_start <= datetime.fromisoformat(a["start_time"]).date() <= today]
    longest_30 = max(recent_30, key=lambda a: a["distance_km"], default=None)
    durability = {
        "has_long_run": recent is not None,
        "fade_pct": fade_pct,
        "run_date": recent["start_time"][:10] if recent else None,
        "run_km": (round(convert_distance(recent["distance_km"], units), 1)
                   if recent else None),
        "fade_start_hour": fade_start_hour,
        "flagged": fade_pct is not None and fade_pct > FADE_FLAG_PCT,
        # Fade is always shown with rTSS: a negative fade on a hard
        # run reads differently from an easy jog.
        "rtss_display": (f"{recent['rtss']:.0f}"
                         if recent is not None
                         and recent.get("rtss") is not None else None),
        "longest_30d_km": (round(convert_distance(longest_30["distance_km"], units), 1)
                           if longest_30 else None),
        "longest_30d_date": longest_30["start_time"][:10] if longest_30 else None,
    }

    # History gap: the longest hole between consecutive dated runs.
    # A big gap (a June long run, then nothing until November) means
    # the fitness numbers are built on incomplete history, not on
    # current training — so the card says so instead of letting a
    # stale fade read as a training problem.
    dated = sorted(_dated(activities),
                   key=lambda a: a["start_time"])
    history_gap_days = None
    for prev, nxt in zip(dated, dated[1:]):
        gap = (datetime.fromisoformat(nxt["start_time"]).date()
               - datetime.fromisoformat(prev["start_time"]).date()).days
        if history_gap_days is None or gap > history_gap_days:
            history_gap_days = gap

    # Fueling: adherence on the most recent long run that has any fuel
    # logged (unlogged hours count as missed, same as score_fuel_hour).
    # No fuel logged on any long run is a state, not a score.
    fueling = {"state": "no_long_runs", "adherence_pct": None,
               "hit_hours": None, "total_hours": None, "run_date": None,
               "flagged": False, "missed_text": None,
               "carbs_target_g": (fuel_targets or {}).get("carbs_g")}
    logged_run = None
    for run in longs:
        if (fuel_logs or {}).get(run["id"]):
            logged_run = run
            break
    if longs:
        fueling["state"] = "no_logs" if logged_run is None else "logged"
    if logged_run is not None:
        logs = fuel_logs[logged_run["id"]]
        total = fuel_hours(logged_run["duration_s"])
        by_hour = {row["hour"]: row for row in logs}
        hits = sum(1 for h in range(1, total + 1)
                   if score_fuel_hour(by_hour.get(h), fuel_targets).get("carbs_hit"))
        missed = missed_fuel_hours(logs, logged_run["duration_s"])
        adherence = round(hits / total * 100, 1) if total else None
        fueling.update({
            "adherence_pct": adherence,
            "hit_hours": hits,
            "total_hours": total,
            "run_date": logged_run["start_time"][:10],
            "flagged": adherence is not None and adherence < FUEL_FLAG_PCT,
            "missed_text": _ranges_text(missed) if missed else None,
        })

    # Elevation: vert in the last 4 weeks vs the 4 weeks before that.
    vert_4w = _vert_between(activities, today - timedelta(days=27),
                            today + timedelta(days=1))
    vert_prev = _vert_between(activities, today - timedelta(days=55),
                              today - timedelta(days=27))
    elevation = {
        "vert_4w_m": vert_4w,
        "vert_prev_4w_m": vert_prev,
        "change_pct": (round((vert_4w - vert_prev) / vert_prev * 100, 1)
                       if vert_prev > 0 else None),
    }

    # Aerobic: CTL now vs 7 days ago, plus VO2max / threshold pace from
    # the stored fitness assessment when there is one (falling back to
    # the user's own threshold pace). Context only, never flagged.
    chart = pmc(activities, today)
    ctl_7d_ago = None
    if chart and len(chart["series"]) >= 8:
        ctl_7d_ago = chart["series"][-8]["ctl"]
    fitness = fitness or {}
    threshold = fitness.get("threshold_pace_s_per_km") or threshold_pace_s_per_km
    aerobic = {
        "ctl": chart["ctl"] if chart else None,
        "ctl_7d_ago": ctl_7d_ago,
        "vo2max": fitness.get("vo2max"),
        "threshold_pace_display": (
            format_pace(pace_s_per_unit(threshold, units), 1)
            if threshold else None),
    }

    # Sleep: 7-day average, context only (never feeds any score).
    sleep = sleep or {}
    sleep_pillar = {
        "avg_7d_display": sleep.get("avg_7d_display"),
        "nights_7d": sleep.get("nights_7d", 0),
    }

    # Priority recommendations: one concrete line per flagged pillar.
    recommendations = []
    if durability["flagged"]:
        if durability["fade_start_hour"]:
            recommendations.append(
                f"Fade was {durability['fade_pct']}% on your "
                f"{durability['run_km']} {distance_label(units)} run "
                f"({durability['run_date']}) "
                f"- it started around hour {durability['fade_start_hour']}. "
                "Hold your pace later into your next long run.")
        else:
            recommendations.append(
                f"Fade was {durability['fade_pct']}% on your "
                f"{durability['run_km']} {distance_label(units)} run "
                f"({durability['run_date']}). "
                "Hold your pace later into your next long run.")
    if fueling["flagged"]:
        if fueling["missed_text"]:
            recommendations.append(
                f"Log fuel on your next long run - {fueling['missed_text']} "
                "missed the carb target.")
        else:
            recommendations.append(
                f"Only {fueling['adherence_pct']}% of hours hit the "
                f"{fueling['carbs_target_g']:g}g carb target on your last "
                f"long run ({fueling['run_date']}). Raise carbs per hour.")
    if not recommendations:
        recommendations.append("On track: no weak pillars right now.")

    return {
        "has_race": race_day is not None,
        "race_date": race_date,
        "days_to_race": days_to_race,
        "durability": durability,
        "fueling": fueling,
        "elevation": elevation,
        "aerobic": aerobic,
        "sleep": sleep_pillar,
        "recommendations": recommendations,
        "all_clear": not durability["flagged"] and not fueling["flagged"],
        "history_gap_days": history_gap_days,
        "has_history_gap": (history_gap_days is not None
                            and history_gap_days > HISTORY_GAP_DAYS),
    }
# --- Race execution plan (slice 24) ---

RACE_PLAN_SEGMENT_KM = 10.0  # non-looped races split into 10 km chunks
RACE_PLAN_MAX_SEGMENTS = 12  # chunk size grows past this many segments
RACE_PLAN_FADE_FLAG_PCT = 15.0  # same bar as the race-prep durability flag
BOTTLE_ML = 500.0  # assumed bottle size for the checklist counts
GEL_CARBS_G = 25.0  # assumed carbs per gel for the checklist counts


def parse_goal_time(value):
    """Parse a race goal time into seconds, or None for empty input.

    Accepts "H:MM:SS" (e.g. "5:30:00"), "H:MM" (e.g. "5:30" - race
    goals are hours-long, so two parts read as hours and minutes), or
    plain seconds (e.g. "19800"). Raises ValueError on bad input or a
    total outside 1 minute to 7 days."""
    value = (value or "").strip()
    if not value:
        return None
    if ":" in value:
        parts = value.split(":")
        if len(parts) not in (2, 3):
            raise ValueError(f"bad goal time: {value!r}")
        try:
            nums = [float(p) for p in parts]
        except ValueError:
            raise ValueError(f"bad goal time: {value!r}")
        if any(n < 0 for n in nums):
            raise ValueError(f"bad goal time: {value!r}")
        if any(n >= 60 for n in nums[1:]):
            raise ValueError(f"bad goal time: {value!r}")
        if len(nums) == 2:
            total = nums[0] * 3600 + nums[1] * 60
        else:
            total = nums[0] * 3600 + nums[1] * 60 + nums[2]
    else:
        try:
            total = float(value)
        except ValueError:
            raise ValueError(f"bad goal time: {value!r}")
    if not 60 <= total <= 7 * 24 * 3600:
        raise ValueError(f"goal time out of range (1m-7d): {value!r}")
    return int(total)


def suggested_goal_s(distance_km, fitness):
    """The 50K predictor's value as the goal-time suggestion, when the
    race is a 50K and a fitness assessment with a prediction exists.
    Anything else returns None: the goal is the runner's to set."""
    if distance_km == 50 and (fitness or {}).get("pred_50k_s"):
        return fitness["pred_50k_s"]
    return None


def course_cost_factor(distance_km, vert_m):
    """How much more energy this course costs than flat ground, from
    total vert via the same Minetti 2002 curve NGP uses.

    The course profile is unknown, so the only honest assumption is
    stated here: half the distance climbs at grade 2*vert/distance
    and half descends at the same grade. A flat course costs exactly
    1.0x. This is an estimate, not a measurement."""
    if not distance_km or not vert_m or vert_m <= 0:
        return 1.0
    grade = 2 * vert_m / (distance_km * 1000.0)
    avg_cost = (_minetti_cost(grade) + _minetti_cost(-grade)) / 2
    return round(avg_cost / _MINETTI_FLAT, 3)


def latest_fade_pct(activities):
    """Fade % on the most recent long run (second-half vs first-half
    NGP, slice 12), or None when no long run has quarter data."""
    longs = long_runs(activities)
    recent = longs[0] if longs else None
    if recent is None:
        return None
    h1 = recent.get("ngp_first_half_s_per_km")
    h2 = recent.get("ngp_second_half_s_per_km")
    if not h1 or not h2:
        return None
    return round((h2 - h1) / h1 * 100, 1)


def race_plan_context(plan, threshold_s_per_km, activities, fuel_targets,
                      units=UNITS_KM):
    """A race-day plan from the stored inputs, or None when it cannot
    be built (no plan saved, no threshold pace, no goal, no distance).

    The goal time sets the average pace on the course. The course
    factor (Minetti, from total vert) gives the flat-equivalent pace:
    the even-effort pace the goal asks for. Segments are one per loop
    on a looped course, else 10 km chunks. When the most recent long
    run faded over 15%, segments starting at or after the halfway
    mark run slower by exactly that fade % - the plan total then runs
    over the goal, and the page says so plainly instead of speeding
    up the early segments (running faster early is what causes the
    fade). Fuel is the per-hour targets times each segment's duration.
    Nothing here is a score, and the course factor and fade adjustment
    are estimates, labeled as such.

    Distances and paces render in the display units: the "km" and
    "distance_km" values stay in km (storage and math never see
    miles), while "distance" and the pace displays are converted.
    Vert stays in metres and fuel in g/mg/ml, the nutrition
    standard, in every unit.
    """
    if not plan or not threshold_s_per_km:
        return None
    distance_km = plan.get("distance_km")
    goal_s = plan.get("goal_s")
    if not distance_km or distance_km <= 0 or not goal_s or goal_s <= 0:
        return None
    vert_m = plan.get("vert_m") or 0.0
    loops = plan.get("loops")
    targets = fuel_targets or DEFAULT_FUEL_TARGETS

    goal_avg_pace = goal_s / distance_km
    factor = course_cost_factor(distance_km, vert_m)
    flat_equiv_pace = goal_avg_pace / factor
    fade_pct = latest_fade_pct(activities)
    fade_applied = fade_pct is not None and fade_pct > RACE_PLAN_FADE_FLAG_PCT

    # Segment boundaries: loops, else 10 km chunks (growing past 12).
    if loops and loops >= 2:
        bounds = [(i * distance_km / loops, (i + 1) * distance_km / loops)
                  for i in range(loops)]
        labels = [f"Loop {i + 1}" for i in range(loops)]
    else:
        chunk = RACE_PLAN_SEGMENT_KM
        while distance_km / chunk > RACE_PLAN_MAX_SEGMENTS:
            chunk += RACE_PLAN_SEGMENT_KM
        bounds = []
        start = 0.0
        while start < distance_km:
            bounds.append((start, min(distance_km, start + chunk)))
            start += chunk
        if units == UNITS_KM:
            labels = [f"Km {a:g}-{b:g}" for a, b in bounds]
        else:
            labels = [f"Mi {round(a * KM_TO_MI, 1):g}-"
                      f"{round(b * KM_TO_MI, 1):g}" for a, b in bounds]

    segments = []
    cum_s = 0.0
    total_carbs = total_sodium = total_fluid = 0
    half_km = distance_km / 2
    for (start_km, end_km), label in zip(bounds, labels):
        seg_km = end_km - start_km
        pace = goal_avg_pace
        if fade_applied and start_km >= half_km:
            pace = goal_avg_pace * (1 + fade_pct / 100)
        duration_s = seg_km * pace
        cum_s += duration_s
        hours = duration_s / 3600
        carbs = round(targets["carbs_g"] * hours)
        sodium = round(targets["sodium_mg"] * hours)
        fluid = round(targets["fluid_ml"] * hours)
        total_carbs += carbs
        total_sodium += sodium
        total_fluid += fluid
        segments.append({
            "label": label,
            "km": round(seg_km, 1),
            "distance": round(convert_distance(seg_km, units), 1),
            "pace_display": format_pace(pace_s_per_unit(pace, units), 1),
            "flat_equiv_display": format_pace(
                pace_s_per_unit(flat_equiv_pace, units), 1),
            "duration_display": format_duration(duration_s),
            "cum_display": format_duration(cum_s),
            "carbs_g": carbs,
            "sodium_mg": sodium,
            "fluid_ml": fluid,
            "bottles": math.ceil(fluid / BOTTLE_ML) if fluid > 0 else 0,
            "gels": math.ceil(carbs / GEL_CARBS_G) if carbs > 0 else 0,
            "faded": fade_applied and start_km >= half_km,
        })

    return {
        "race_name": plan.get("race_name"),
        "distance_km": distance_km,
        "distance": round(convert_distance(distance_km, units), 1),
        "unit_label": distance_label(units),
        "pace_label": pace_label(units),
        "vert_m": vert_m,
        "loops": loops,
        "goal_s": goal_s,
        "goal_display": format_duration(goal_s),
        "goal_avg_pace_display": format_pace(
            pace_s_per_unit(goal_avg_pace, units), 1),
        "threshold_pace_display": format_pace(
            pace_s_per_unit(threshold_s_per_km, units), 1),
        "effort_ratio": round(goal_avg_pace / threshold_s_per_km, 2),
        "goal_faster_than_threshold": goal_avg_pace <= threshold_s_per_km,
        "course_factor": factor,
        "flat_equiv_pace_display": format_pace(
            pace_s_per_unit(flat_equiv_pace, units), 1),
        "fade_pct": fade_pct,
        "fade_applied": fade_applied,
        "segments": segments,
        "total_s": int(round(cum_s)),
        "total_display": format_duration(cum_s),
        "over_goal_s": int(round(cum_s - goal_s)) if cum_s > goal_s else None,
        "over_goal_display": (format_duration(cum_s - goal_s)
                              if cum_s > goal_s else None),
        "total_carbs_g": total_carbs,
        "total_sodium_mg": total_sodium,
        "total_fluid_ml": total_fluid,
    }
# --- Race picker: seeded race directory ---

# Distances in km, vert in metres. Vert figures are each race's own
# published number, converted from feet at 0.3048 m/ft. Only races with
# a verified vert are seeded with one - a missing vert stays None and
# the plan form leaves it blank for manual fill.
SEEDED_RACES = [
    # Frozen Gnome 50K, Crystal Lake IL: 5 x 10 km loops, 4,100 ft vert
    # (UltraRunning Magazine race calendar).
    {"key": "frozen-gnome-50k", "name": "Frozen Gnome 50K",
     "distance_km": 50.0, "vert_m": 1250.0, "loops": 5,
     "location": "Crystal Lake, IL"},
    # CMAR 100 (Cry Me a River), Chillicothe IL: four 25-mile loops,
    # 18,500 ft climb (navrun.app course data).
    {"key": "cmar-100", "name": "CMAR 100 (Cry Me a River)",
     "distance_km": 160.9, "vert_m": 5639.0, "loops": 4,
     "location": "Chillicothe, IL"},
    # CMAR also offers a 100K, a 50-miler, and a 50K (2027). The 50
    # is 9,300 ft (UltraRunning Magazine race calendar); the 100K and
    # 50K have no clean published vert figure, so they stay None.
    # The half marathon is not an ultra and is intentionally not seeded.
    {"key": "cmar-100k", "name": "CMAR 100K (Cry Me a River)",
     "distance_km": 100.0, "vert_m": None, "loops": None,
     "location": "Chillicothe, IL"},
    {"key": "cmar-50", "name": "CMAR 50",
     "distance_km": 80.5, "vert_m": 2835.0, "loops": None,
     "location": "Chillicothe, IL"},
    {"key": "cmar-50k", "name": "CMAR 50K (Cry Me a River)",
     "distance_km": 50.0, "vert_m": None, "loops": None,
     "location": "Chillicothe, IL"},
    # Leadville Trail 100, Leadville CO: out-and-back, standard course
    # 15,744 ft gain (Trail Runner Magazine / race press release).
    {"key": "leadville-100", "name": "Leadville Trail 100",
     "distance_km": 160.9, "vert_m": 4799.0, "loops": None,
     "location": "Leadville, CO"},
    # Mammoth 200, Mammoth Lakes CA: single 351 km loop, ~31,000 ft gain
    # (iRunFar / UltraRunning Magazine / Mono County).
    {"key": "mammoth-200", "name": "Mammoth 200",
     "distance_km": 351.0, "vert_m": 9449.0, "loops": None,
     "location": "Mammoth Lakes, CA"},
    # Potawatomi Trail Runs, Pekin IL: 10-mile loop, 1,600 ft gain per
    # loop, Apr 8-11 2027 (UltraRunning Magazine race calendar). One
    # entry per distance offered; the 10-mile "check out the course"
    # fun run is not an ultra and is intentionally not seeded.
    {"key": "potawatomi-200", "name": "Potawatomi 200",
     "distance_km": 321.9, "vert_m": 9754.0, "loops": 20,
     "location": "Pekin, IL"},
    {"key": "potawatomi-150", "name": "Potawatomi 150",
     "distance_km": 241.4, "vert_m": 7315.0, "loops": 15,
     "location": "Pekin, IL"},
    # Potawatomi 100, Pekin IL: 10-mile loop, 1,600 ft per loop, 10 loops
    # (UltraRunning Magazine race calendar).
    {"key": "potawatomi-100", "name": "Potawatomi 100",
     "distance_km": 160.9, "vert_m": 4877.0, "loops": 10,
     "location": "Pekin, IL"},
    {"key": "potawatomi-50", "name": "Potawatomi 50",
     "distance_km": 80.5, "vert_m": 2438.0, "loops": 5,
     "location": "Pekin, IL"},
    {"key": "potawatomi-30", "name": "Potawatomi 30",
     "distance_km": 48.3, "vert_m": 1463.0, "loops": 3,
     "location": "Pekin, IL"},
    # Kettle Moraine 100, La Grange WI: two out-and-back legs, 8,800 ft
    # gain (the race's own figure, via Wikipedia / Trail Runner).
    {"key": "kettle-moraine-100", "name": "Kettle Moraine 100",
     "distance_km": 160.9, "vert_m": 2682.0, "loops": None,
     "location": "La Grange, WI"},
    # Kettle Moraine also offers a 100K, a 50K, and a 38-miler. The
    # 100K vert is not seeded: published figures conflict (7,210 ft
    # old source vs 2,145 ft GPX), so it stays None.
    {"key": "kettle-moraine-100k", "name": "Kettle Moraine 100K",
     "distance_km": 100.0, "vert_m": None, "loops": None,
     "location": "La Grange, WI"},
    {"key": "kettle-moraine-50k", "name": "Kettle Moraine 50K",
     "distance_km": 50.0, "vert_m": None, "loops": None,
     "location": "La Grange, WI"},
    {"key": "kettle-moraine-38", "name": "Kettle Moraine 38",
     "distance_km": 61.2, "vert_m": None, "loops": None,
     "location": "La Grange, WI"},
]


def search_seeded_races(query):
    """Seeded races whose name or location contains the query
    (case-insensitive substring). An empty query returns the whole
    directory, in seed order."""
    needle = (query or "").strip().lower()
    if not needle:
        return list(SEEDED_RACES)
    return [r for r in SEEDED_RACES
            if needle in r["name"].lower()
            or needle in r["location"].lower()]


def get_seeded_race(key):
    """One seeded race by its key, or None."""
    for race in SEEDED_RACES:
        if race["key"] == key:
            return race
    return None