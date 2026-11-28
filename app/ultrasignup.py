"""UltraSignup profile link: fetch a user's public UltraSignup results
and pull out past races + upcoming events.

UltraSignup has no public API, but the public results page itself loads
its data as JSON from /service/events.svc/historybyname/{first}/{last}/
- so this calls that same endpoint with the first/last name from the
URL the user pastes in Settings. The raw results page HTML contains no
data at all (it is a Knockout.js template), so there is no HTML parsing
here. A pasted URL with no fname/lname in it cannot be resolved to a
person and degrades to link-only. Anything the endpoint returns that
this code does not recognise is skipped, never crashes. When the fetch
fails or the page has no usable rows, the caller gets empty lists plus
an error note and the profile still renders with just the link."""

import re
import time
from datetime import date, datetime
from urllib.parse import parse_qs, quote, urlparse

import httpx

ULTRASIGNUP_HOSTS = ("ultrasignup.com", "www.ultrasignup.com")
MAX_URL_LEN = 500
FETCH_TIMEOUT_S = 10.0
CACHE_TTL_S = 3600
USER_AGENT = "UltraDash (https://ultra-dash.fly.dev)"
HISTORY_URL = ("https://ultrasignup.com/service/events.svc/historybyname/"
               "{fname}/{lname}/")


class UltraSignupError(Exception):
    """The UltraSignup page could not be fetched or read."""


def validate_ultrasignup_url(value):
    """Normalise + validate a pasted UltraSignup results URL. Returns the
    cleaned URL. Raises ValueError when it does not look like one: the
    host must be ultrasignup.com (with or without www), the scheme must
    be http/https, and the path must not be empty. The path itself is
    deliberately not restricted - UltraSignup has several results URL
    forms (participant, event, athlete) and guessing wrong would reject
    a real link."""
    url = (value or "").strip()
    if not url:
        raise ValueError("paste your UltraSignup results URL")
    if len(url) > MAX_URL_LEN:
        raise ValueError("that URL is too long")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(
            "that doesn't look like a web URL - it must start with "
            "http:// or https://"
        )
    host = (parsed.netloc or "").lower().split(":")[0].split("@")[-1]
    if host not in ULTRASIGNUP_HOSTS:
        raise ValueError(
            "that doesn't look like an UltraSignup results URL - "
            "it must be on ultrasignup.com"
        )
    if not parsed.path or parsed.path == "/":
        raise ValueError(
            "that UltraSignup URL has no results page in it - "
            "paste the full results URL"
        )
    return url


_AGE_GROUP_RE = re.compile(r"^[MF]\d{1,3}$")


def validate_ultrasignup_age_group(value):
    """Normalise + validate an age-group code like 'M21'. Returns the
    upper-cased code, or None for a blank value (clears it). Raises
    ValueError otherwise: one letter M or F plus 1-3 digits."""
    code = (value or "").strip().upper()
    if not code:
        return None
    if not _AGE_GROUP_RE.match(code):
        raise ValueError(
            "that age group doesn't look right - use M or F plus "
            "your age, like M21"
        )
    return code


def _names_from_url(url):
    """(first, last) name from a pasted results URL's query params, or
    (None, None) when the URL carries no fname/lname (for example an
    athlete.aspx?id=... link)."""
    params = parse_qs(urlparse(url or "").query)
    first = (params.get("fname") or [None])[0]
    last = (params.get("lname") or [None])[0]
    first = (first or "").strip() or None
    last = (last or "").strip() or None
    if not first or not last:
        return None, None
    return first, last


def _parse_eventdate(value):
    """An eventdate like '10/31/2026 12:00:00 AM' -> date, or None."""
    text = str(value or "").strip()
    if not text:
        return None
    for fmt in ("%m/%d/%Y %I:%M:%S %p", "%m/%d/%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except (ValueError, TypeError):
            continue
    return None


_MONTH_ABBR = ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
               "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _display_date(when):
    """date -> 'Oct 31, 2026', the format UltraSignup itself shows.
    Built by hand rather than strftime so it behaves the same on
    Windows (which does not support %-d) and Linux."""
    return f"{_MONTH_ABBR[when.month - 1]} {when.day}, {when.year}"


_DISTANCE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(km|K|mi|miles|M)\b")
_MILER_RE = re.compile(r"(\d+(?:\.\d+)?)\s*miler?s?\b", re.IGNORECASE)


def _extract_distance(name):
    """First distance token in an event name -> '50M', '100M', '50K',
    or None. '50 Miler' / '100 Miler' read as miles."""
    text = name or ""
    match = _MILER_RE.search(text)
    if match:
        return match.group(1) + "M"
    match = _DISTANCE_RE.search(text)
    if match:
        return match.group(0).replace(" ", "")
    return None


def _person_latest_date(person):
    """Latest result date for a person, or date.min when they have no
    dated results."""
    dates = [_parse_eventdate(r.get("eventdate"))
             for r in (person.get("Results") or [])]
    dates = [d for d in dates if d is not None]
    return max(dates) if dates else date.min


def _select_person(people, age_group=None):
    """Pick one person from the historybyname list. An age-group code
    like 'M21' matches that person's Gender + Age (the per-result age
    can differ - a 20-year-old result can sit under an M21 header -
    so it is never used). No code, or no match: the person whose most
    recent result is newest. Returns None for an empty list."""
    if not people:
        return None
    if age_group:
        code = str(age_group).strip().upper()
        for person in people:
            gender = str(person.get("Gender") or "").upper()
            age = person.get("Age")
            if gender and age is not None and f"{gender}{age}" == code:
                return person
    if len(people) == 1:
        return people[0]
    return max(people, key=_person_latest_date)


# Result statuses, from the results page template: -1 upcoming (a
# registered event with no result yet), 1/4/6 finished, 2 DNF, 3 DNS,
# 5 DQ. DNS and DQ are not races on the record, so they are skipped.
_STATUS_UPCOMING = -1
_STATUS_DNF = 2
_STATUS_FINISHED = (1, 4, 6)
_STATUS_SKIP = (3, 5)


def parse_ultrasignup_json(data, age_group=None):
    """historybyname JSON -> {"past": [...], "upcoming": [...]}.
    Each entry: {"name", "date" ("Oct 31, 2026"), "distance" or None,
    "dnf" bool}. Upcoming is by status (-1), not by date. Past is
    newest first, upcoming soonest first. Unknown shapes yield empty
    lists, never an exception."""
    past = []
    upcoming = []
    seen = set()
    try:
        people = data if isinstance(data, list) else []
        person = _select_person(people, age_group)
        if person is None:
            return {"past": [], "upcoming": []}
        for result in person.get("Results") or []:
            status = result.get("status")
            if status in _STATUS_SKIP:
                continue
            when = _parse_eventdate(result.get("eventdate"))
            if when is None:
                continue
            name = (result.get("eventname") or "").strip()
            if not name:
                continue
            key = (name.lower(), when.isoformat())
            if key in seen:
                continue
            seen.add(key)
            entry = {"name": name, "date": _display_date(when),
                     "distance": _extract_distance(name),
                     "dnf": status == _STATUS_DNF,
                     "_sort": when}
            if status == _STATUS_UPCOMING:
                upcoming.append(entry)
            elif status in _STATUS_FINISHED or status == _STATUS_DNF:
                past.append(entry)
            # Any other status is ignored.
        upcoming.sort(key=lambda e: e["_sort"])
        past.sort(key=lambda e: e["_sort"], reverse=True)
        for entry in past + upcoming:
            del entry["_sort"]
    except Exception:
        return {"past": [], "upcoming": []}
    return {"past": past, "upcoming": upcoming}


def fetch_ultrasignup_json(url, timeout=FETCH_TIMEOUT_S):
    """GET the historybyname JSON for the name in the pasted URL.
    Raises UltraSignupError on any network, HTTP, or JSON failure, and
    when the URL carries no fname/lname to look up."""
    first, last = _names_from_url(url)
    if first is None:
        raise UltraSignupError(
            "that UltraSignup URL has no name in it - paste the full "
            "results URL with your first and last name"
        )
    endpoint = HISTORY_URL.format(fname=quote(first, safe=""),
                                  lname=quote(last, safe=""))
    try:
        resp = httpx.get(endpoint, headers={"User-Agent": USER_AGENT},
                         timeout=timeout, follow_redirects=True)
        resp.raise_for_status()
    except httpx.HTTPError as exc:
        raise UltraSignupError(f"could not load that UltraSignup page: {exc}")
    try:
        return resp.json()
    except ValueError:
        raise UltraSignupError("could not read that UltraSignup page")


_CACHE = {}


def get_ultrasignup_results(url, age_group=None):
    """Fetch + parse one results URL. Never raises: on any failure it
    returns empty lists plus an error note, so a profile page can
    still render with just the link. Successful results are cached in
    memory for an hour per URL + age group so a popular profile does
    not hammer UltraSignup on every view; failures are not cached, so
    the next view retries."""
    if not url:
        return {"past": [], "upcoming": [], "error": None}
    key = (url, (age_group or "").strip().upper())
    now = time.monotonic()
    cached = _CACHE.get(key)
    if cached and now - cached[0] < CACHE_TTL_S:
        return cached[1]
    try:
        data = fetch_ultrasignup_json(url)
        parsed = parse_ultrasignup_json(data, age_group=age_group)
        result = {"past": parsed["past"], "upcoming": parsed["upcoming"],
                  "error": None}
    except UltraSignupError as exc:
        result = {"past": [], "upcoming": [], "error": str(exc)}
    except Exception:
        result = {"past": [], "upcoming": [],
                  "error": "could not read that UltraSignup page"}
    if result["error"] is None:
        _CACHE[key] = (now, result)
    return result


def clear_cache():
    """Drop the in-memory fetch cache (tests)."""
    _CACHE.clear()