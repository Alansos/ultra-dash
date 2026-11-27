"""Ultra-specific training metrics. Pure functions: activity dicts in, results out.
No database, no web code here — that keeps every function trivially testable."""

from collections import defaultdict, deque
from datetime import date, datetime, timedelta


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


def dashboard_stats(activities, today=None):
    """Headline numbers for the dashboard: this week vs last week,
    longest run, and all-time totals."""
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
        "this_week_km": round(this_week, 1),
        "last_week_km": round(last_week, 1),
        "change_pct": change_pct,
        "longest_run": (
            {"km": longest["distance_km"], "date": longest["start_time"][:10]}
            if longest else None
        ),
        "total_km": round(sum(a["distance_km"] for a in activities), 1),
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


def weekly_heatmap(activities, weeks=16, today=None):
    """Daily km grouped into Mon–Sun weeks for a GitHub-style heatmap.
    Returns {"weeks": [[{date, km, level} x7] ...], "max_km": float}.
    Level 0 is a rest day; 1–4 are quartiles of the biggest day."""
    activities = _dated(activities)
    if today is None:
        today = date.today()
    monday = today - timedelta(days=today.weekday())
    start = monday - timedelta(weeks=weeks - 1)
    by_date = defaultdict(float)
    for a in activities:
        day = datetime.fromisoformat(a["start_time"]).date()
        by_date[day] += a["distance_km"]
    max_km = max(by_date.values(), default=0.0)
    out_weeks = []
    day = start
    for _ in range(weeks):
        week = []
        for _ in range(7):
            km = round(by_date.get(day, 0.0), 1)
            if km == 0 or max_km == 0:
                level = 0
            else:
                ratio = km / max_km
                level = 1 if ratio <= 0.25 else 2 if ratio <= 0.5 else 3 if ratio <= 0.75 else 4
            week.append({"date": str(day), "km": km, "level": level})
            day += timedelta(days=1)
        out_weeks.append(week)
    return {"weeks": out_weeks, "max_km": round(max_km, 1)}


def weekly_detail(activities):
    """Runs grouped by ISO week, ascending — same order as weekly_load,
    so the chart's bar index lines up with this list."""
    activities = _dated(activities)
    by_week = defaultdict(list)
    for a in activities:
        dt = datetime.fromisoformat(a["start_time"])
        year, week, _ = dt.isocalendar()
        by_week[f"{year}-W{week:02d}"].append(a)
    return [
        {"week": w,
         "runs": [{"date": a["start_time"][:10], "km": a["distance_km"],
                   "hours": round(a["duration_s"] / 3600, 1),
                   "elev_m": a["elev_gain_m"]}
                  for a in sorted(acts, key=lambda x: x["start_time"])]}
        for w, acts in sorted(by_week.items())
    ]


def weekly_load(activities):
    """Group activities by ISO week -> km and hours (time on feet)."""
    activities = _dated(activities)
    weeks = defaultdict(lambda: {"km": 0.0, "hours": 0.0})
    for a in activities:
        dt = datetime.fromisoformat(a["start_time"])
        year, week, _ = dt.isocalendar()
        key = f"{year}-W{week:02d}"
        weeks[key]["km"] += a["distance_km"]
        weeks[key]["hours"] += a["duration_s"] / 3600
    return [
        {"week": k, "km": round(v["km"], 1), "hours": round(v["hours"], 1)}
        for k, v in sorted(weeks.items())
    ]
def detect_back_to_backs(activities, threshold_km=25):
    """Find pairs of long runs on consecutive days — the bread and butter of ultra training."""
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
                "day1_km": round(sum(x["distance_km"] for x in by_date[long_days[i]]), 1),
                "day2_km": round(sum(x["distance_km"] for x in by_date[long_days[i + 1]]), 1),
            })
    return pairs
def rolling_7day(activities):
    """For each date, sum km over the trailing 7 days — your workload trend line."""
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
        result.append({"date": str(day), "km_7day": round(window_km, 1)})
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
def taper_guidance(activities, race_date, today=None):
    """Plain-English taper guidance for the dashboard.

    A normal taper lands 40-60% below the build block over the 3 weeks
    before race day. Because the race is usually still ahead, this only
    counts the taper days that have actually happened so far, and compares
    them against the same number of days in the 3 weeks before that.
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


def normalized_graded_pace(points):
    """Normalized Graded Pace (seconds per km) from per-point GPX data.

    Same idea as cycling's Normalized Power, applied to running speed:
    take the 30-second rolling average of speed, raise each value to the
    4th power, average (time-weighted), take the 4th root. Hard surges
    count more than easy coasting, so NGP is faster than plain average
    pace on a variable run and equals it on a perfectly steady one.
    The rolling window is a sliding window, so this stays linear even
    on a 100-miler with a point per second. Returns None when there is
    too little data to compute it.
    """
    if not points or len(points) < 2:
        return None
    segments = []  # (t_start, t_end, speed_km_per_s)
    for a, b in zip(points, points[1:]):
        dt = b["t"] - a["t"]
        if dt <= 0:
            continue
        dd = b["dist_km"] - a["dist_km"]
        if dd < 0:
            continue
        segments.append((a["t"], b["t"], dd / dt))
    if not segments:
        return None
    window = deque()  # entries [s0, s1, speed]; s0 already clipped to the window start
    win_num = 0.0  # sum(speed * overlap) inside the window
    win_den = 0.0  # sum(overlap) inside the window
    fourth_sum = 0.0
    total_time = 0.0
    for (t0, t1, sp) in segments:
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
            window.append([lo, t1, sp])
            win_num += sp * (t1 - lo)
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
    in — same as TrainingPeaks. Returns None when no activity has an rTSS.
    """
    daily = {}
    for a in activities:
        if a.get("rtss") is None or not a.get("start_time"):
            continue
        day = a["start_time"][:10]
        daily[day] = daily.get(day, 0) + a["rtss"]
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