"""UltraSignup profile link: fetch a user's public UltraSignup results
page and pull out past races + upcoming events.

UltraSignup has no public API, so this scrapes the public results page
the user pastes in Settings. The parser is deliberately generic: it
reads table rows, keeps rows that carry a recognisable date, and sorts
them into past vs upcoming by that date. Anything it does not
recognise is skipped, never crashes. When the fetch fails or the page
has no usable rows, the caller gets empty lists plus an error note and
the profile still renders with just the link."""

import re
import time
from datetime import date
from html.parser import HTMLParser
from urllib.parse import urlparse

import httpx

ULTRASIGNUP_HOSTS = ("ultrasignup.com", "www.ultrasignup.com")
MAX_URL_LEN = 500
FETCH_TIMEOUT_S = 10.0
CACHE_TTL_S = 3600
USER_AGENT = "UltraDash (https://ultra-dash.fly.dev)"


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


_MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7,
    "july": 7, "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12,
    "december": 12,
}
_MONTH_RE = "|".join(sorted(_MONTHS, key=len, reverse=True))

_DATE_PATTERNS = [
    # 01/09/2027 (US month/day/year - UltraSignup is a US site)
    re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})"),
    # 2027-01-09
    re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})"),
    # Jan 9, 2027 / January 9, 2027
    re.compile(r"(" + _MONTH_RE + r")\s+(\d{1,2}),?\s+(\d{4})", re.IGNORECASE),
    # 9 Jan 2027
    re.compile(r"(\d{1,2})\s+(" + _MONTH_RE + r")\s+(\d{4})", re.IGNORECASE),
    # Jan 2027 (month + year only - treated as the 1st)
    re.compile(r"(" + _MONTH_RE + r")\s+(\d{4})", re.IGNORECASE),
]


def _parse_date(text):
    """First recognisable date in text -> (date, raw matched string),
    or None. Tries US numeric, ISO, then month-name forms."""
    for index, pattern in enumerate(_DATE_PATTERNS):
        match = pattern.search(text or "")
        if not match:
            continue
        groups = match.groups()
        try:
            if index == 0:
                month, day, year = int(groups[0]), int(groups[1]), int(groups[2])
            elif index == 1:
                year, month, day = int(groups[0]), int(groups[1]), int(groups[2])
            elif index == 2:
                month = _MONTHS[groups[0].lower()]
                day, year = int(groups[1]), int(groups[2])
            elif index == 3:
                day = int(groups[0])
                month = _MONTHS[groups[1].lower()]
                year = int(groups[2])
            else:
                month = _MONTHS[groups[0].lower()]
                day, year = 1, int(groups[1])
            return date(year, month, day), match.group(0).strip()
        except ValueError:
            continue
    return None


_DISTANCE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(km|K|mi|miles|M)\b")


class _TableParser(HTMLParser):
    """Collects every table row as a list of cell texts. Nested tables
    flatten into the same row list - good enough for a generic results
    page, and anything odd is dropped later."""

    def __init__(self):
        super().__init__()
        self.rows = []
        self._row = None
        self._cell = None
        self._table_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self._table_depth += 1
        elif tag == "tr" and self._table_depth:
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._cell is not None:
            self._row.append(" ".join("".join(self._cell).split()))
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if any(self._row):
                self.rows.append(self._row)
            self._row = None
        elif tag == "table" and self._table_depth:
            self._table_depth -= 1


def parse_ultrasignup_html(html, today=None):
    """A results page's HTML -> {"past": [...], "upcoming": [...]}.
    Each entry: {"name", "date" (raw text as shown), "distance" or None}.
    Rows without a recognisable date are skipped (headers, nav, ads).
    A date on/after today is upcoming, before today is past. Unknown
    markup yields empty lists, never an exception."""
    today = today or date.today()
    past = []
    upcoming = []
    seen = set()
    try:
        parser = _TableParser()
        parser.feed(html or "")
        rows = parser.rows
    except Exception:
        return {"past": [], "upcoming": []}
    for row in rows:
        cells = [c for c in row if c]
        if not cells:
            continue
        joined = " | ".join(cells)
        found = _parse_date(joined)
        if found is None:
            continue
        when, raw_date = found
        name = cells[0]
        if _parse_date(name) is not None:
            # First cell is the date itself - the name is the next cell.
            name = cells[1] if len(cells) > 1 else ""
            if not name:
                continue
        key = (name.lower(), when.isoformat())
        if key in seen:
            continue
        seen.add(key)
        without_date = joined.replace(raw_date, "", 1)
        match = _DISTANCE_RE.search(without_date)
        distance = match.group(0).replace(" ", "") if match else None
        entry = {"name": name, "date": raw_date, "distance": distance,
                 "_sort": when}
        (upcoming if when >= today else past).append(entry)
    upcoming.sort(key=lambda e: e["_sort"])
    past.sort(key=lambda e: e["_sort"], reverse=True)
    for entry in past + upcoming:
        del entry["_sort"]
    return {"past": past, "upcoming": upcoming}


def fetch_ultrasignup_html(url, timeout=FETCH_TIMEOUT_S):
    """GET the public results page. Raises UltraSignupError on any
    network or HTTP failure."""
    try:
        resp = httpx.get(url, headers={"User-Agent": USER_AGENT},
                         timeout=timeout, follow_redirects=True)
        resp.raise_for_status()
    except httpx.HTTPError as exc:
        raise UltraSignupError(f"could not load that UltraSignup page: {exc}")
    return resp.text


_CACHE = {}


def get_ultrasignup_results(url, today=None):
    """Fetch + parse one results URL. Never raises: on any failure it
    returns empty lists plus an error note, so a profile page can
    still render with just the link. Successful results are cached in
    memory for an hour per URL so a popular profile does not hammer
    UltraSignup on every view; failures are not cached, so the next
    view retries."""
    if not url:
        return {"past": [], "upcoming": [], "error": None}
    now = time.monotonic()
    cached = _CACHE.get(url)
    if cached and now - cached[0] < CACHE_TTL_S:
        return cached[1]
    try:
        html = fetch_ultrasignup_html(url)
        parsed = parse_ultrasignup_html(html, today=today)
        result = {"past": parsed["past"], "upcoming": parsed["upcoming"],
                  "error": None}
    except UltraSignupError as exc:
        result = {"past": [], "upcoming": [], "error": str(exc)}
    except Exception:
        result = {"past": [], "upcoming": [],
                  "error": "could not read that UltraSignup page"}
    if result["error"] is None:
        _CACHE[url] = (now, result)
    return result


def clear_cache():
    """Drop the in-memory fetch cache (tests)."""
    _CACHE.clear()