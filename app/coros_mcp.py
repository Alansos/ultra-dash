"""Minimal client for COROS's MCP server (Streamable HTTP, JSON-RPC 2.0).

Documented surface (COROS's own docs, verified 2026-11-25):
- MCP endpoint: https://mcp.coros.com/mcp (regional: mcpus / mcpeu / mcpcn)
- Tool Guide (github.com/coroslab/COROS-MCP, docs/en/tools.md):
  - querySportRecords: startDate/endDate (yyyyMMdd), limit (default 20)
  - downloadActivityFitFiles: by labelId+sportType, or by startDate/endDate;
    limit default 5, max 10 per call; FIT downloads share a 50-file /
    24-hour quota per platform user.
  - queryActivityFitFileDownloadUrls: same params, returns download links
    for clients that cannot receive FIT files directly.
  - querySleepHrv: startDate/endDate (yyyyMMdd) or days (default 7,
    max 7 per call); returns daily average HRV in ms, the normal range,
    and COROS's evaluation. HRV does NOT come from activity FIT files:
    the FIT files COROS serves contain no hrv messages (verified on
    every FIT file in data/uploads), so this tool is the only source.

What COROS does NOT publish: the exact shape of a tool result. The Tool
Guide shows querySportRecords rendering as human-readable text, and lap
data as JSON. So every parser here is defensive: it accepts structured
content when present, JSON text when the text parses, and falls back to
regex-parsing the text summary. The sync lists activities with
querySportRecords and downloads each FIT by labelId+sportType, so a
change in the list format cannot break imports - only the summary.

No new dependency: plain httpx (already in the freeze) + stdlib json.
"""

import base64
import json
import re

import httpx

from app.coros_oauth import MCP_URL
from app.workout_course import (WorkoutCourseError, coros_date,
                                parse_schedule_date, validate_course)

PROTOCOL_VERSION = "2025-03-26"

# How many FIT files one sync may pull (COROS caps at 50/day/user).
MAX_FILES_PER_SYNC = 40


class CorosMcpError(Exception):
    """Anything that goes wrong talking to the COROS MCP server."""


def _text_blocks(result):
    """All text content of a tools/call result, concatenated.

    The live server sometimes double-encodes the summary as a JSON string
    (surrounding quotes, literal \\n escapes, zero real newlines). To the
    line-based parsers below that looks like one giant line, so no header
    ever matches and the parse returns []. Unwrap it here so every
    consumer sees real text.
    """
    parts = []
    for block in result.get("content", []) or []:
        if isinstance(block, dict) and block.get("type") == "text":
            parts.append(block.get("text", ""))
    text = "\n".join(parts)
    stripped = text.strip()
    if stripped.startswith('"'):
        try:
            decoded = json.loads(stripped)
        except (ValueError, TypeError):
            decoded = None
        if isinstance(decoded, str):
            return decoded
    return text


def _structured(result):
    """The structuredContent of a tools/call result, if any."""
    data = result.get("structuredContent")
    return data if isinstance(data, dict) else None


def _find_records(data):
    """Pull a list of activity dicts out of structured data, whatever key
    COROS happens to use. Returns [] when nothing list-like is found."""
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("records", "activities", "sportRecords", "sleepRecords",
                    "sleep", "nights", "hrvRecords", "hrv", "data", "items",
                    "result", "response", "output"):
            value = data.get(key)
            if isinstance(value, list):
                return value
            if isinstance(value, dict) and key == "records":
                # A single record under "records", not a list of them.
                return [value]
        # One level into a wrapper dict: {"data": {...}} or
        # {"result": {...}} holding the real payload underneath.
        for key in ("data", "result"):
            value = data.get(key)
            if isinstance(value, dict):
                inner = _find_records(value)
                if inner:
                    return inner
    return []


def _record_from_dict(d):
    """Normalize one activity record dict to our shape. Missing fields
    stay None - the sync never requires more than an identifier."""
    if not isinstance(d, dict):
        return None
    label = d.get("labelId") or d.get("label_id") or d.get("id")
    sport = d.get("sportType") or d.get("sport_type") or d.get("sportTypeCode")
    try:
        sport = int(sport) if sport is not None else None
    except (TypeError, ValueError):
        sport = None
    return {
        "label_id": str(label) if label is not None else None,
        "sport_type": sport,
        "date": d.get("date") or d.get("startDate") or d.get("startTime"),
        "distance_km": d.get("distanceKm") or d.get("distance_km") or d.get("distance"),
        "duration_s": d.get("durationSeconds") or d.get("duration_s") or d.get("duration"),
    }


_DURATION_RE = re.compile(r"(\d+):(\d{2}):(\d{2})")
_DURATION_FLEX_RE = re.compile(r"(\d+):(\d{2})(?::(\d{2}))?")
_HEADER_RE = re.compile(r"^\d+\.\s+.+?\s+(\d{4}-\d{2}-\d{2})")
_LABEL_RE = re.compile(r"LabelId:\s*(\d+)\s*\|\s*SportType:\s*(\d+)")
_DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")
_KM_RE = re.compile(r"(\d+(?:\.\d+)?)\s*km")
_SLEEP_DATE_RE = re.compile(r"(\d{4})-?(\d{2})-?(\d{2})")
_SLEEP_HM_RE = re.compile(r"(\d+)\s*h(?:ours?)?\s*(\d+)?\s*m(?:in(?:utes?)?)?", re.I)
_SLEEP_MIN_RE = re.compile(r"(\d+(?:\.\d+)?)\s*min(?:utes?)?", re.I)
_SLEEP_OVERVIEW_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
# Real querySleepHrv day lines end with a colon ("2026-12-09:"),
# unlike the sleep overview's bare dates above. The colon is optional
# so the older bare-date text still parses.
_HRV_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2}):?$")
_SLEEP_RATIO_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%")
_HRV_MS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*ms", re.I)
_HRV_RANGE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*[-\u2013]\s*(\d+(?:\.\d+)?)\s*ms", re.I)


def parse_sport_records(result):
    """Parse a querySportRecords tools/call result into activity dicts.

    Tries, in order: structuredContent, JSON text, the text summary the
    Tool Guide shows (e.g. 'Sport(9807) - 2026-10-03' + 'Duration: 2:12:38
    | Distance: 12.03 km'). A record without an identifier is still
    returned - the sync only uses this list for reporting. A bare
    record dict (structuredContent or JSON text that IS one record,
    with no list wrapper around it) is also accepted, mirroring
    parse_sleep_data / parse_hrv_data.
    """
    structured = _structured(result)
    records = [_record_from_dict(d) for d in _find_records(structured)]
    records = [r for r in records if r]
    if not records and isinstance(structured, dict):
        one = _record_from_dict(structured)
        if one and (one["label_id"] is not None or one["date"] is not None):
            records = [one]
    if records:
        return records

    text = _text_blocks(result)
    if text.strip():
        try:
            parsed = json.loads(text)
            records = [_record_from_dict(d) for d in _find_records(parsed)]
            records = [r for r in records if r]
            if not records and isinstance(parsed, dict):
                one = _record_from_dict(parsed)
                if one and (one["label_id"] is not None
                            or one["date"] is not None):
                    records = [one]
            if records:
                return records
        except (ValueError, TypeError):
            pass

    # Text-summary fallback. Two shapes exist in the wild:
    #  - the Tool Guide example: "Sport(9807) - 2026-10-03" + H:MM:SS durations
    #  - the real server format (seen live 2026-11-26): "1. Outdoor Run -
    #    2026-11-26" + M:SS or H:MM:SS durations + "LabelId: ... | SportType: ..."
    #    lines. The old parser only knew the first shape and returned [] on
    #    the real one - the sync then reported "nothing new" while 20 runs
    #    sat in the cloud.
    out = []
    current = None
    for line in text.splitlines():
        header_m = _HEADER_RE.match(line)
        date_m = _DATE_RE.search(line)
        if header_m:
            if current:
                out.append(current)
            current = {"label_id": None, "sport_type": None,
                       "date": header_m.group(1), "distance_km": None,
                       "duration_s": None}
            continue
        if date_m and "Sport(" in line:
            if current:
                out.append(current)
            current = {"label_id": None, "sport_type": None,
                       "date": date_m.group(1), "distance_km": None,
                       "duration_s": None}
            continue
        if current is None:
            continue
        label_m = _LABEL_RE.search(line)
        if label_m:
            current["label_id"] = label_m.group(1)
            current["sport_type"] = int(label_m.group(2))
        dur_m = _DURATION_FLEX_RE.search(line)
        if dur_m and "uration" in line:
            h_m_s = dur_m.groups()
            if h_m_s[2] is not None:
                current["duration_s"] = (int(h_m_s[0]) * 3600
                                         + int(h_m_s[1]) * 60 + int(h_m_s[2]))
            else:
                current["duration_s"] = int(h_m_s[0]) * 60 + int(h_m_s[1])
        km_m = _KM_RE.search(line)
        if km_m and "istance" in line:
            current["distance_km"] = float(km_m.group(1))
    if current:
        out.append(current)
    return out


def _first(d, keys):
    """First non-None value for any of these keys, or None."""
    for key in keys:
        value = d.get(key)
        if value is not None:
            return value
    return None


def _sleep_date(value):
    """Normalize a date-ish value to 'YYYY-MM-DD', or None."""
    if value is None or isinstance(value, (int, float)):
        return None
    m = _SLEEP_DATE_RE.search(str(value).strip())
    if not m:
        return None
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"


def _sleep_unit(total_raw):
    """Minutes, seconds or hours? Inferred from the total: a sleep total
    over 1500 can only be seconds, under 24 can only be hours."""
    if total_raw is None:
        return "min"
    try:
        value = float(total_raw)
    except (TypeError, ValueError):
        return "min"
    if value > 1500:
        return "s"
    if value < 24:
        return "h"
    return "min"


def _sleep_minutes(value, unit="min"):
    """One duration field to whole minutes, or None."""
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if unit == "s":
        return round(number / 60)
    if unit == "h":
        return round(number * 60)
    return round(number)


def _stage_minutes(value, unit, total):
    """A sleep-stage field to whole minutes. A stage can never exceed
    the night's total, so when the converted value does, the field was
    in minutes all along (mixed units in one record) - read it as such."""
    minutes = _sleep_minutes(value, unit)
    if minutes is None or total is None or minutes <= total:
        return minutes
    return _sleep_minutes(value, "min")


def _sleep_score(value):
    """A sleep score to int 0-100, or None. Accepts 0-1 floats too."""
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if 0 < number <= 1:
        return round(number * 100)
    if 0 <= number <= 100:
        return round(number)
    return None


def _night_from_dict(d):
    """Normalize one sleep-night dict to our shape. Missing fields stay
    None - the sync never requires more than a date and a total."""
    if not isinstance(d, dict):
        return None
    night_date = _sleep_date(_first(d, ("date", "sleepDate", "day", "startDate")))
    if night_date is None:
        return None
    total_raw = _first(d, ("totalMinutes", "totalSleep", "durationMinutes",
                           "duration", "total"))
    unit = _sleep_unit(total_raw)
    total = _sleep_minutes(total_raw, unit)
    deep = _stage_minutes(_first(d, ("deepMinutes", "deep", "deepSleepMinutes",
                                     "deepSleep")), unit, total)
    light = _stage_minutes(_first(d, ("lightMinutes", "light", "lightSleepMinutes",
                                      "lightSleep")), unit, total)
    rem = _stage_minutes(_first(d, ("remMinutes", "rem", "remSleepMinutes",
                                    "remSleep")), unit, total)
    awake = _stage_minutes(_first(d, ("awakeMinutes", "awake", "awakeSleepMinutes",
                                      "awakeSleep")), unit, total)
    avg_hr = _first(d, ("avgHr", "averageHeartRate", "avgHeartRate"))
    try:
        avg_hr = int(avg_hr) if avg_hr is not None else None
    except (TypeError, ValueError):
        avg_hr = None
    score = _sleep_score(_first(d, ("sleepScore", "score", "qualityScore",
                                    "quality")))
    if total is None and deep is None and light is None and rem is None:
        return None
    return {
        "date": night_date,
        "total_minutes": total,
        "deep_minutes": deep,
        "light_minutes": light,
        "rem_minutes": rem,
        "awake_minutes": awake,
        "avg_hr": avg_hr,
        "score": score,
    }


def _nights_from_generic_text(text):
    """Line-based fallback: a line with a date starts a night; later
    lines fill it until the next date line. Totals come from a line
    mentioning sleep/total (or the date line itself) with an Hh Mm or
    N min duration; stages from keyword lines."""
    out = []
    current = None
    for line in text.splitlines():
        date_m = _SLEEP_DATE_RE.search(line)
        if date_m:
            if current:
                out.append(current)
            current = {"date": f"{date_m.group(1)}-{date_m.group(2)}-{date_m.group(3)}",
                       "total_minutes": None, "deep_minutes": None,
                       "light_minutes": None, "rem_minutes": None,
                       "awake_minutes": None, "avg_hr": None, "score": None}
        if current is None:
            continue
        low = line.lower()
        minutes = None
        hm = _SLEEP_HM_RE.search(line)
        if hm:
            minutes = int(hm.group(1)) * 60 + int(hm.group(2) or 0)
        else:
            min_m = _SLEEP_MIN_RE.search(line)
            if min_m:
                minutes = round(float(min_m.group(1)))
        if minutes is None:
            continue
        if "deep" in low:
            current["deep_minutes"] = minutes
        elif "rem" in low:
            current["rem_minutes"] = minutes
        elif "light" in low:
            current["light_minutes"] = minutes
        elif "awake" in low:
            current["awake_minutes"] = minutes
        elif "sleep" in low or "total" in low or date_m:
            if current["total_minutes"] is None:
                current["total_minutes"] = minutes
    if current:
        out.append(current)
    return [n for n in out
            if n["total_minutes"] is not None or n["deep_minutes"] is not None]


def _overview_minutes(line):
    """One '8h 34min' / '58min' / '30 min' duration to whole minutes."""
    hm = _SLEEP_HM_RE.search(line)
    if hm:
        return int(hm.group(1)) * 60 + int(hm.group(2) or 0)
    min_m = _SLEEP_MIN_RE.search(line)
    if min_m:
        return round(float(min_m.group(1)))
    return None


def _nights_from_overview_text(text):
    """Parse the querySleepOverview text summary (live shape, Nov 2026).

    One block per day, dated by wake-up day: a line that is exactly a
    YYYY-MM-DD date starts a block. Fields per block:
      Sleep Score: N            (-1 means no score yet -> None)
      Daily Sleep: 8h 34min (incl. naps)
      Main Sleep (asleep): 8h 34min
      Deep/Light/REM Sleep Ratio: N%
      Awake Time: 30 min
    total_minutes is Main Sleep (asleep) when present, else Daily Sleep
    (a nap-only day has no Main Sleep block). Stage minutes are derived
    from the whole-percent ratios against the main-asleep total, so they
    are approximate to within a few minutes. avg_hr is not in this
    shape. Blocks with no durations at all (e.g. 'Sleep detail for this
    day is not available yet.') are dropped.
    """
    out = []
    current = None

    def flush():
        nonlocal current
        if current is None:
            return
        main = current.pop("_main")
        daily = current.pop("_daily")
        total = main if main is not None else daily
        if total is None:
            current = None
            return
        current["total_minutes"] = total
        for stage in ("deep", "light", "rem"):
            pct = current.pop(f"_{stage}_pct")
            if main is not None and pct is not None:
                current[f"{stage}_minutes"] = round(pct / 100 * main)
        out.append(current)
        current = None

    for raw in text.splitlines():
        line = raw.strip()
        date_m = _SLEEP_OVERVIEW_DATE_RE.match(line)
        if date_m:
            flush()
            current = {"date": f"{date_m.group(1)}-{date_m.group(2)}-{date_m.group(3)}",
                       "total_minutes": None, "deep_minutes": None,
                       "light_minutes": None, "rem_minutes": None,
                       "awake_minutes": None, "avg_hr": None, "score": None,
                       "_daily": None, "_main": None,
                       "_deep_pct": None, "_light_pct": None, "_rem_pct": None}
            continue
        if current is None:
            continue
        low = line.lower()
        if line.startswith("Sleep Score:"):
            try:
                score = int(line.split(":", 1)[1].strip())
            except ValueError:
                score = None
            current["score"] = score if score is not None and score >= 0 else None
        elif line.startswith("Daily Sleep:"):
            current["_daily"] = _overview_minutes(line)
        elif line.startswith("Main Sleep (asleep):"):
            current["_main"] = _overview_minutes(line)
        elif line.startswith("Awake Time:"):
            current["awake_minutes"] = _overview_minutes(line)
        elif "ratio:" in low:
            pct_m = _SLEEP_RATIO_RE.search(line)
            if pct_m:
                for stage in ("deep", "light", "rem"):
                    if stage in low:
                        current[f"_{stage}_pct"] = float(pct_m.group(1))
    flush()
    return out


def _nights_from_text(text):
    """Text summary to night dicts: the querySleepOverview day-block
    format first, the older generic line-based summary as a fallback
    when the text has no overview day blocks."""
    nights = _nights_from_overview_text(text)
    if nights:
        return nights
    return _nights_from_generic_text(text)



def _dedupe_nights(nights):
    """One row per date (first wins), oldest first."""
    seen = {}
    for night in nights:
        seen.setdefault(night["date"], night)
    return [seen[d] for d in sorted(seen)]


def parse_sleep_data(result):
    """Parse a querySleepOverview tools/call result into night dicts.

COROS publishes no result shape for this tool (same as sport
records), so this is defensive in the same way: structuredContent
first, JSON text next, a line-based text summary last. The text
path parses the live overview format (confirmed Nov 2026): one
block per day dated by wake-up day, with a sleep score, daily and
main-sleep durations, and whole-percent stage ratios. A miss here
shows up as an empty night list, never a crash.
"""
    structured = _structured(result)
    nights = [_night_from_dict(d) for d in _find_records(structured)]
    nights = [n for n in nights if n]
    if not nights and isinstance(structured, dict):
        one = _night_from_dict(structured)
        if one:
            nights = [one]
    if nights:
        return _dedupe_nights(nights)

    text = _text_blocks(result)
    if text.strip():
        try:
            parsed = json.loads(text)
            nights = [_night_from_dict(d) for d in _find_records(parsed)]
            nights = [n for n in nights if n]
            if nights:
                return _dedupe_nights(nights)
        except (ValueError, TypeError):
            pass
        nights = _nights_from_text(text)
        if nights:
            return _dedupe_nights(nights)
    return []


def _hrv_ms(value):
    """An HRV reading to whole milliseconds, or None. Accepts numbers
    and '62 ms' strings; anything unparseable stays None."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return int(round(value))
    match = _HRV_MS_RE.search(str(value))
    if match:
        return int(round(float(match.group(1))))
    try:
        return int(round(float(str(value).strip())))
    except (TypeError, ValueError):
        return None


def _hrv_range_from(d):
    """(low_ms, high_ms) for a record's normal range, or (None, None).

    Accepts a nested dict ({low, high} / {min, max}), a '45-78 ms'
    string, or flat rangeLow/rangeHigh fields on the record itself."""
    raw = _first(d, ("normalRange", "normal_range", "range", "baselineRange"))
    low = high = None
    if isinstance(raw, dict):
        low = _hrv_ms(_first(raw, ("low", "min", "minimum", "from")))
        high = _hrv_ms(_first(raw, ("high", "max", "maximum", "to")))
    elif isinstance(raw, str):
        match = _HRV_RANGE_RE.search(raw)
        if match:
            low = int(round(float(match.group(1))))
            high = int(round(float(match.group(2))))
    if low is None:
        low = _hrv_ms(_first(d, ("rangeLow", "range_low", "minHrv",
                                 "min_hrv", "rangeMin")))
    if high is None:
        high = _hrv_ms(_first(d, ("rangeHigh", "range_high", "maxHrv",
                                  "max_hrv", "rangeMax")))
    return low, high


def _hrv_from_dict(d):
    """One HRV record dict to our shape. Field names are guesses from
    the usual COROS vocabulary - the Tool Guide publishes no result
    shape for querySleepHrv - so anything missing stays None. A row
    needs a date and at least an HRV value to be kept."""
    if not isinstance(d, dict):
        return None
    hrv_date = _sleep_date(_first(d, ("date", "sleepDate", "day", "startDate")))
    if hrv_date is None:
        return None
    hrv = _hrv_ms(_first(d, ("avgHrv", "averageHrv", "hrv", "hrvMs",
                             "dailyHrv", "avg_hrv", "value")))
    if hrv is None:
        return None
    baseline = _hrv_ms(_first(d, ("baseline", "baselineHrv",
                                  "baseline_hrv", "normalHrv")))
    low, high = _hrv_range_from(d)
    evaluation = _first(d, ("evaluation", "assessment", "status", "level"))
    if evaluation is not None:
        evaluation = str(evaluation).strip() or None
    return {
        "date": hrv_date,
        "hrv_ms": hrv,
        "baseline_ms": baseline,
        "range_low_ms": low,
        "range_high_ms": high,
        "evaluation": evaluation,
    }


def _hrv_from_text(text):
    """Text summary to HRV dicts: one block per day dated by wake-up
    day, in the real layout COROS returns (seen live 2026-12-10):

        Sleep HRV - 2026-12-04 to 2026-12-10
        ...
        HRV Assessment - Last 7 days
        ...
        2026-12-09:
          HRV Avg: 64 ms - Normal
          Normal Range: 50 - 70 ms
          Baseline: 60 ms

    Date lines end with a colon - the old parser only matched a bare
    date, so it found 0 rows. The status rides on the HRV Avg line
    after an em dash (U+2014). Parsing stops at the "Sleep HRV Time
    Series" section: its date blocks repeat the same dates with
    per-reading timestamp/hrv lines, which are single readings, not
    nightly averages, and must not overwrite the assessment rows.
    Blocks with no HRV reading are dropped."""
    out = []
    current = None

    def flush():
        nonlocal current
        if current is not None and current["hrv_ms"] is not None:
            out.append(current)
        current = None

    for raw in text.splitlines():
        line = raw.strip()
        if line.lower().startswith("sleep hrv time series"):
            break
        date_m = _HRV_DATE_RE.match(line)
        if date_m:
            flush()
            current = {"date": f"{date_m.group(1)}-{date_m.group(2)}-{date_m.group(3)}",
                       "hrv_ms": None, "baseline_ms": None,
                       "range_low_ms": None, "range_high_ms": None,
                       "evaluation": None}
            continue
        if current is None:
            continue
        low = line.lower()
        if low.startswith("evaluation:") or low.startswith("assessment:"):
            current["evaluation"] = line.split(":", 1)[1].strip() or None
        elif "baseline" in low:
            value = _hrv_ms(line)
            if value is not None:
                current["baseline_ms"] = value
        elif "normal range" in low or "range" in low:
            match = _HRV_RANGE_RE.search(line)
            if match:
                current["range_low_ms"] = int(round(float(match.group(1))))
                current["range_high_ms"] = int(round(float(match.group(2))))
        elif "hrv" in low:
            value = _hrv_ms(line)
            if value is not None and current["hrv_ms"] is None:
                current["hrv_ms"] = value
            if current["evaluation"] is None:
                for sep in ("\u2014", "\u2013"):
                    if sep in line:
                        status = line.split(sep, 1)[1].strip()
                        if status:
                            current["evaluation"] = status
                        break
    flush()
    return out


def _dedupe_hrv(rows):
    """One row per date (first wins), oldest first."""
    seen = {}
    for row in rows:
        seen.setdefault(row["date"], row)
    return [seen[d] for d in sorted(seen)]


def parse_hrv_data(result):
    """Parse a querySleepHrv tools/call result into HRV dicts.

    COROS publishes no result shape for this tool, so this is
    defensive in the same way as parse_sleep_data: structuredContent
    first, JSON text next, a line-based text summary last. The text
    path parses the real layout COROS returns (seen live 2026-12-10):
    day blocks dated by wake-up day with a colon-suffixed date line,
    an "HRV Avg: N ms - Status" line, a normal range, and a baseline.
    Parsing stops at the "Sleep HRV Time Series" section, whose
    per-reading lines are not nightly averages. A miss here shows
    up as an empty list, never a crash - and never a fabricated
    number: rows only exist when COROS returned a reading.
    """
    structured = _structured(result)
    rows = [_hrv_from_dict(d) for d in _find_records(structured)]
    rows = [r for r in rows if r]
    if not rows and isinstance(structured, dict):
        one = _hrv_from_dict(structured)
        if one:
            rows = [one]
    if rows:
        return _dedupe_hrv(rows)

    text = _text_blocks(result)
    if text.strip():
        try:
            parsed = json.loads(text)
            rows = [_hrv_from_dict(d) for d in _find_records(parsed)]
            rows = [r for r in rows if r]
            if rows:
                return _dedupe_hrv(rows)
        except (ValueError, TypeError):
            pass
        rows = _hrv_from_text(text)
        if rows:
            return _dedupe_hrv(rows)
    return []


def _parse_clock(value):
    """A '4:42' or '1:44:56' clock reading to seconds. Numbers pass
    through as seconds; anything unparseable stays None."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value)
    match = re.search(r"(\d+):(\d{2})(?::(\d{2}))?", str(value))
    if not match:
        return None
    hours = int(match.group(1)) if match.group(3) else 0
    minutes = int(match.group(1)) if not match.group(3) else int(match.group(2))
    seconds = int(match.group(2)) if not match.group(3) else int(match.group(3))
    if match.group(3):
        return hours * 3600 + minutes * 60 + seconds
    return minutes * 60 + seconds


def _fitness_from_dict(d):
    """One fitness-assessment dict to our shape. Field names are
    guesses from the usual COROS vocabulary; anything missing stays
    None. A predictions value may be a clock string or seconds."""
    if not isinstance(d, dict):
        return None
    preds = d.get("predictions") or d.get("racePredictions") or {}
    if not isinstance(preds, dict):
        preds = {}
    out = {
        "vo2max": _first(d, ("vo2max", "VO2max", "vo2_max")),
        "running_level": _first(d, ("runningLevel", "running_level")),
        "threshold_pace_s_per_km": _parse_clock(
            _first(d, ("thresholdPace", "threshold_pace",
                       "thresholdPaceSPerKm", "threshold_pace_s_per_km"))),
        "predictions": {
            "5k": _parse_clock(_first(preds, ("5k", "5km", "fiveKm"))),
            "10k": _parse_clock(_first(preds, ("10k", "10km", "tenKm"))),
            "half": _parse_clock(_first(preds, ("half", "halfMarathon",
                                              "half_marathon"))),
            "marathon": _parse_clock(_first(preds, ("marathon",))),
        },
    }
    try:
        out["vo2max"] = int(out["vo2max"]) if out["vo2max"] is not None else None
    except (TypeError, ValueError):
        out["vo2max"] = None
    try:
        out["running_level"] = (int(out["running_level"])
                                if out["running_level"] is not None else None)
    except (TypeError, ValueError):
        out["running_level"] = None
    return out


def _fitness_from_text(text):
    """Parse the queryFitnessAssessmentOverview text summary (live
    shape, Nov 2026): one line per field, e.g. 'VO2max: 56',
    'Threshold Pace: 4:42 /km', 'Marathon Prediction: 3:40:15'."""
    out = {"vo2max": None, "running_level": None,
           "threshold_pace_s_per_km": None,
           "predictions": {"5k": None, "10k": None, "half": None,
                           "marathon": None}}
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        low = line.lower()
        if "vo2max" in low:
            try:
                out["vo2max"] = int(line.split(":", 1)[1].strip())
            except (IndexError, ValueError):
                pass
        elif "running level" in low:
            try:
                out["running_level"] = int(line.split(":", 1)[1].strip())
            except (IndexError, ValueError):
                pass
        elif "threshold pace" in low:
            out["threshold_pace_s_per_km"] = _parse_clock(line)
        elif "half marathon prediction" in low:
            out["predictions"]["half"] = _parse_clock(line)
        elif "marathon prediction" in low:
            out["predictions"]["marathon"] = _parse_clock(line)
        elif "5 km prediction" in low or "5k prediction" in low:
            out["predictions"]["5k"] = _parse_clock(line)
        elif "10 km prediction" in low or "10k prediction" in low:
            out["predictions"]["10k"] = _parse_clock(line)
    return out


def parse_fitness_assessment(result):
    """Parse a queryFitnessAssessmentOverview tools/call result into
    {"vo2max", "running_level", "threshold_pace_s_per_km",
    "predictions": {"5k", "10k", "half", "marathon"}} (prediction
    values are seconds, or None when COROS reports none).

    Same defensive shape as the other parsers: structuredContent
    first, JSON text next, the line-based text summary last. The text
    path parses the live format (confirmed Nov 2026). A result with
    no recognizable fields returns all-None, never a crash.
    """
    structured = _structured(result)
    if isinstance(structured, dict):
        parsed = _fitness_from_dict(structured)
        if parsed and (parsed["vo2max"] is not None
                       or parsed["running_level"] is not None
                       or parsed["threshold_pace_s_per_km"] is not None
                       or any(v is not None
                              for v in parsed["predictions"].values())):
            return parsed
    text = _text_blocks(result)
    if text.strip():
        try:
            parsed = json.loads(text)
        except (ValueError, TypeError):
            parsed = None
        if isinstance(parsed, dict):
            from_dict = _fitness_from_dict(parsed)
            if from_dict and (from_dict["vo2max"] is not None
                              or from_dict["running_level"] is not None
                              or from_dict["threshold_pace_s_per_km"] is not None
                              or any(v is not None for v in
                                     from_dict["predictions"].values())):
                return from_dict
        return _fitness_from_text(text)
    return {"vo2max": None, "running_level": None,
            "threshold_pace_s_per_km": None,
            "predictions": {"5k": None, "10k": None, "half": None,
                            "marathon": None}}



def _file_from_dict(d):
    """Normalize one FIT file entry to {label_id, filename, data, url}."""
    if not isinstance(d, dict):
        return None
    url = d.get("fileUrl") or d.get("downloadUrl") or d.get("url")
    label = d.get("labelId") or d.get("label_id") or d.get("id")
    data = d.get("data") or d.get("file") or d.get("content")
    if isinstance(data, str):
        try:
            data = base64.b64decode(data)
        except Exception:
            data = None
    return {
        "label_id": str(label) if label is not None else None,
        "filename": d.get("fileName") or d.get("filename"),
        "data": data if isinstance(data, bytes) else None,
        "url": url,
    }


_URL_RE = re.compile(r"https?://\S+")


def extract_fit_files(result):
    """Parse a downloadActivityFitFiles tools/call result into file dicts.

    Handles, in order: embedded resource blobs (base64), structured/JSON
    entries with download URLs, and plain-text containing URLs. A file
    entry with neither bytes nor a URL is dropped.
    """
    files = []
    for block in result.get("content", []) or []:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "resource":
            resource = block.get("resource", {}) or {}
            blob = resource.get("blob")
            text = resource.get("text")
            data = None
            if isinstance(blob, str):
                try:
                    data = base64.b64decode(blob)
                except Exception:
                    data = None
            url = resource.get("uri") if isinstance(resource.get("uri"), str) and resource["uri"].startswith("http") else None
            if data is not None or url:
                files.append({
                    "label_id": None,
                    "filename": resource.get("name"),
                    "data": data,
                    "url": url,
                })
            elif isinstance(text, str):
                for found in _URL_RE.findall(text):
                    files.append({"label_id": None, "filename": None,
                                  "data": None, "url": found})
        elif block.get("type") == "text":
            text = block.get("text", "")
            if not text.strip():
                continue
            try:
                parsed = json.loads(text)
            except (ValueError, TypeError):
                parsed = None
            if parsed is not None:
                for entry in _find_records(parsed):
                    f = _file_from_dict(entry)
                    if f and (f["data"] is not None or f["url"]):
                        files.append(f)
                continue
            for found in _URL_RE.findall(text):
                files.append({"label_id": None, "filename": None,
                              "data": None, "url": found})

    for entry in _find_records(_structured(result)):
        f = _file_from_dict(entry)
        if f and (f["data"] is not None or f["url"]):
            files.append(f)
    return files


_WORKOUT_ID_KEYS = ("workoutId", "workout_id")
_SCHEDULED_ID_KEYS = ("idInPlan", "id_in_plan", "scheduledWorkoutId",
                      "scheduled_workout_id")
_WORKOUT_ID_TEXT_RE = re.compile(
    r"(?:workout\s*id|workoutId)\s*[:#]?\s*(\d+)", re.I)
_SCHEDULED_ID_TEXT_RE = re.compile(
    r"(?:idInPlan|scheduled\s*(?:workout\s*)?id)\s*[:#]?\s*(\d+)", re.I)


def _id_from_value(value):
    """A COROS id as a decimal string, or None. Ids are 64-bit, so
    they travel as strings, never JSON numbers."""
    if isinstance(value, bool) or value is None:
        return None
    text = str(value).strip()
    return text if text.isdigit() and int(text) > 0 else None


def _find_id_in_obj(obj, keys):
    if isinstance(obj, dict):
        for key in keys:
            found = _id_from_value(obj.get(key))
            if found:
                return found
        for value in obj.values():
            found = _find_id_in_obj(value, keys)
            if found:
                return found
    elif isinstance(obj, list):
        for item in obj:
            found = _find_id_in_obj(item, keys)
            if found:
                return found
    return None


def parse_workout_write_result(result):
    """IDs out of a workout-write tools/call result.

    COROS publishes no result shape for the write tools (the live
    schema only says createSingleWorkout returns a Workout ID and the
    scheduling tools return the scheduled copy's idInPlan), so this
    checks structuredContent, JSON text, and labelled text, in that
    order. A plain "id" is never trusted: it could be anything.
    Returns {"workout_id", "id_in_plan", "message"} with None for
    whichever id COROS did not report."""
    workout_id = None
    id_in_plan = None
    structured = _structured(result)
    if structured is not None:
        workout_id = _find_id_in_obj(structured, _WORKOUT_ID_KEYS)
        id_in_plan = _find_id_in_obj(structured, _SCHEDULED_ID_KEYS)
    text = _text_blocks(result)
    if text.strip() and (workout_id is None or id_in_plan is None):
        try:
            parsed = json.loads(text)
        except (ValueError, TypeError):
            parsed = None
        if parsed is not None:
            workout_id = workout_id or _find_id_in_obj(
                parsed, _WORKOUT_ID_KEYS)
            id_in_plan = id_in_plan or _find_id_in_obj(
                parsed, _SCHEDULED_ID_KEYS)
    if workout_id is None:
        match = _WORKOUT_ID_TEXT_RE.search(text)
        if match:
            workout_id = _id_from_value(match.group(1))
    if id_in_plan is None:
        match = _SCHEDULED_ID_TEXT_RE.search(text)
        if match:
            id_in_plan = _id_from_value(match.group(1))
    return {"workout_id": workout_id, "id_in_plan": id_in_plan,
            "message": text.strip()}


class CorosMcpClient:
    """A small MCP client for one COROS user, over Streamable HTTP.

    Usage: client = CorosMcpClient(access_token); client.initialize();
    client.list_activities(...); client.download_fit_files(...).
    Pass http_client (an httpx.Client, e.g. with a MockTransport) in tests.
    """

    def __init__(self, access_token, base_url=MCP_URL, http_client=None):
        # base_url is the FULL MCP endpoint URL - MCP_URL already ends in
        # "/mcp", so nothing is appended here. (An earlier version added
        # "/mcp" again and posted to /mcp/mcp, which COROS 404s with
        # "Static resource not found" - invisible in tests because the
        # mock transport never checked the request path.)
        self.mcp_url = base_url.rstrip("/")
        self.access_token = access_token
        self._http = http_client or httpx.Client(timeout=60)
        self._owns_http = http_client is None
        self._request_id = 0
        self._session_id = None
        self._initialized = False

    def close(self):
        if self._owns_http:
            self._http.close()

    def _headers(self):
        headers = {
            "Authorization": f"Bearer {self.access_token}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        return headers

    def _parse_response(self, resp):
        """A Streamable HTTP response is either one JSON object, or an
        SSE stream of `data:` lines. Returns the last JSON-RPC message
        with a result/error, or None for an empty (202 notification) reply."""
        if resp.status_code in (202, 204) or not resp.content:
            return None
        if "mcp-session-id" in resp.headers:
            self._session_id = resp.headers["mcp-session-id"]
        content_type = resp.headers.get("content-type", "")
        if "text/event-stream" in content_type:
            message = None
            for line in resp.text.splitlines():
                if line.startswith("data:"):
                    try:
                        parsed = json.loads(line[5:].strip())
                    except ValueError:
                        continue
                    if isinstance(parsed, dict) and ("result" in parsed or "error" in parsed):
                        message = parsed
            return message
        try:
            return resp.json()
        except ValueError:
            raise CorosMcpError(f"Unparseable MCP response ({resp.status_code}): {resp.text[:200]}")

    def _post(self, payload):
        try:
            resp = self._http.post(self.mcp_url, json=payload, headers=self._headers())
        except httpx.HTTPError as exc:
            raise CorosMcpError(f"Could not reach the COROS MCP server: {exc}") from exc
        if resp.status_code == 401:
            raise CorosMcpError("COROS rejected the access token (401) - reconnect your account.")
        if resp.status_code >= 400:
            raise CorosMcpError(f"COROS MCP server error ({resp.status_code}): {resp.text[:200]}")
        return self._parse_response(resp)

    def _rpc(self, method, params=None):
        self._request_id += 1
        payload = {"jsonrpc": "2.0", "id": self._request_id, "method": method}
        if params is not None:
            payload["params"] = params
        message = self._post(payload)
        if message is None:
            raise CorosMcpError(f"No reply from COROS for {method}")
        if "error" in message:
            err = message["error"]
            detail = err.get("message") if isinstance(err, dict) else str(err)
            raise CorosMcpError(f"COROS MCP error on {method}: {detail}")
        return message.get("result", {})

    def initialize(self):
        """MCP handshake. Safe to call twice (second call is a no-op)."""
        if self._initialized:
            return
        self._rpc("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "ultra-dash", "version": "0.1.0"},
        })
        # Notification: no id, no reply expected.
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self._initialized = True

    def call_tool(self, name, arguments):
        """Call one MCP tool; returns the raw result dict. Raises on
        isError results."""
        self.initialize()
        result = self._rpc("tools/call", {"name": name, "arguments": arguments})
        if result.get("isError"):
            raise CorosMcpError(f"COROS tool {name} failed: {_text_blocks(result)[:200]}")
        return result

    def list_tools(self):
        """The server's tool list (names, descriptions, input schemas).

        Read-only. Used by the workout-write probe
        (scripts/probe_coros_write_tools.py) to learn the exact wire
        format of the write tools from the live server before any
        write is attempted - COROS's public docs do not publish the
        `course` schema, so it can only come from here.
        """
        self.initialize()
        return self._rpc("tools/list").get("tools", [])

    def list_activities(self, start_date=None, end_date=None, limit=20):
        """Activities in a date window (dates as 'yyyyMMdd')."""
        args = {"limit": limit}
        if start_date:
            args["startDate"] = start_date
        if end_date:
            args["endDate"] = end_date
        return parse_sport_records(self.call_tool("querySportRecords", args))
    
    def query_fitness_assessment(self):
        """VO2max, running level, threshold pace, and COROS race
        predictions. The live probe (Nov 2026) showed this tool takes
        no arguments."""
        return parse_fitness_assessment(
            self.call_tool("queryFitnessAssessmentOverview", {}))

    def query_sleep_data(self, start_date=None, end_date=None):
        """Sleep nights in a date window (dates as 'yyyyMMdd')."""
        args = {}
        if start_date:
            args["startDate"] = start_date
        if end_date:
            args["endDate"] = end_date
        return parse_sleep_data(self.call_tool("querySleepOverview", args))

    def query_hrv_data(self, start_date=None, end_date=None, days=7):
        """Nightly HRV in a date window (dates as 'yyyyMMdd').

        Calls querySleepHrv: daily average HRV in ms, the normal
        range, and COROS's evaluation. The tool caps a recent-days
        query at 7 days, so callers pass explicit dates in 7-day
        chunks (the sync already chunks that way). When no dates are
        given, `days` (default 7) is passed through.
        """
        args = {}
        if start_date:
            args["startDate"] = start_date
        if end_date:
            args["endDate"] = end_date
        if not start_date and not end_date:
            args["days"] = days
        result = self.call_tool("querySleepHrv", args)
        return parse_hrv_data(result)

    def download_fit_files(self, start_date=None, end_date=None,
                           label_id=None, sport_type=None, limit=5):
        """FIT files for one activity (labelId+sportType) or a date range.
        Returns [{label_id, filename, data, url}] - data is bytes when the
        server embedded the file, url when it only gave a download link.

        The date-range form is NOT used by the sync: live on COROS's
        side it fails with a "tool call anomalies detected" error (seen
        for both 30-day and 7-day ranges, 2026-11-27), so the sync
        lists first and downloads by labelId instead. Kept here only
        because the tool documents the form; do not call it from sync."""
        args = {"limit": limit}
        if label_id:
            args["labelId"] = label_id
            if sport_type is not None:
                args["sportType"] = sport_type
        else:
            if start_date:
                args["startDate"] = start_date
            if end_date:
                args["endDate"] = end_date
        return extract_fit_files(self.call_tool("downloadActivityFitFiles", args))

    def create_single_workout(self, course):
        """Save one workout to the COROS workout library.

        Wire format from the live tools/list schema (Dec 11, 2026):
        arguments {"course": {...}} only. The course is validated
        against that schema before anything is sent. Returns
        parse_workout_write_result's dict; workout_id is the library
        id schedule_workout needs, or None when COROS did not report
        one."""
        try:
            validate_course(course)
        except WorkoutCourseError as exc:
            raise CorosMcpError(str(exc)) from exc
        result = self.call_tool("createSingleWorkout", {"course": course})
        return parse_workout_write_result(result)

    def create_scheduled_workout(self, course, chosen_date, today=None):
        """Create one workout directly on a COROS schedule date.

        Arguments {"date": "yyyyMMdd", "course": {...}}; the date must
        be today through today + 90 days. Nothing is added to the
        workout library. Returns the write-result dict; id_in_plan is
        the scheduled copy's id when COROS reports it."""
        try:
            validate_course(course)
            day = parse_schedule_date(chosen_date, today=today)
        except WorkoutCourseError as exc:
            raise CorosMcpError(str(exc)) from exc
        result = self.call_tool("createScheduledWorkout", {
            "date": coros_date(day),
            "course": course,
        })
        return parse_workout_write_result(result)

    def schedule_workout(self, workout_id, chosen_date, today=None):
        """Put a library workout on a COROS schedule date.

        Arguments {"workoutId": "<decimal string>", "date":
        "yyyyMMdd"}. COROS documents that scheduling the same library
        workout on the same day again adds no second copy, which is
        why the builder push goes through the library. Returns the
        write-result dict with the scheduled copy's id_in_plan when
        COROS reports it."""
        clean_id = _id_from_value(workout_id)
        if clean_id is None:
            raise CorosMcpError(
                "A COROS library workout id is required to schedule.")
        try:
            day = parse_schedule_date(chosen_date, today=today)
        except WorkoutCourseError as exc:
            raise CorosMcpError(str(exc)) from exc
        result = self.call_tool("scheduleWorkout", {
            "workoutId": clean_id,
            "date": coros_date(day),
        })
        return parse_workout_write_result(result)

    def download_file_bytes(self, url):
        """Fetch a FIT file from a download URL the MCP server returned.
        Tries with the bearer token first, then without (some links are
        pre-signed and reject extra auth)."""
        for headers in ({"Authorization": f"Bearer {self.access_token}"}, {}):
            try:
                resp = self._http.get(url, headers=headers, follow_redirects=True)
            except httpx.HTTPError as exc:
                raise CorosMcpError(f"Could not download {url}: {exc}") from exc
            if resp.status_code == 200:
                return resp.content
            if resp.status_code in (401, 403) and headers:
                continue
            raise CorosMcpError(f"Download failed ({resp.status_code}): {url}")
        raise CorosMcpError(f"Download failed: {url}")