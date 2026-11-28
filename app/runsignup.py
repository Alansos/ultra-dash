"""RunSignup race search (GET /rest/races). The search is gated on the
RUNSIGNUP_API_KEY / RUNSIGNUP_API_SECRET env vars: without them the picker
still works from the seeded directory and manual entry, and the page says
so. From Jan 1, 2027 RunSignup also requires API Caller registration
(free); when RUNSIGNUP_API_CALLER_TOKEN is set, its token is sent as the
rsu_api_reg parameter and RUNSIGNUP_API_CALLER_SECRET as the
X-RSU-API-REG-SECRET header. RunSignup returns no vert, so search results
fill name + distance only and vert stays blank for manual fill."""

import os

import httpx

RUNSIGNUP_API_URL = "https://api.runsignup.com/rest/races"
_MI_TO_KM = 1.60934
_YD_TO_KM = 0.0009144


class RunSignupError(Exception):
    """RunSignup search failed (not configured, HTTP error, bad payload)."""


def runsignup_configured():
    """True when both the API key and secret env vars are set."""
    return bool(os.environ.get("RUNSIGNUP_API_KEY")
                and os.environ.get("RUNSIGNUP_API_SECRET"))


def _to_float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _distance_to_km(distance, units):
    """RunSignup event distance -> km. Units are K (km), M (miles),
    y (yards), m (metres); unknown units are treated as km."""
    if distance is None:
        return None
    # Case-sensitive on purpose: "M" is miles, "m" is metres.
    unit = (units or "K").strip()
    if unit == "M":
        return round(distance * _MI_TO_KM, 1)
    if unit == "y":
        return round(distance * _YD_TO_KM, 1)
    if unit == "m":
        return round(distance / 1000.0, 1)
    return round(distance, 1)


def _event_list(raw):
    """A race's events as a list of dicts. The API normally returns a list;
    a single event may arrive as one dict, or under an 'event' key."""
    if isinstance(raw, list):
        return [e for e in raw if isinstance(e, dict)]
    if isinstance(raw, dict):
        inner = raw.get("event")
        if isinstance(inner, list):
            return [e for e in inner if isinstance(e, dict)]
        if isinstance(inner, dict):
            return [inner]
        return [raw]
    return []


def parse_runsignup_races(payload):
    """The /rest/races JSON payload -> a list of race dicts: name,
    race_date, city, state, events [{name, distance_km}]. Defensive:
    anything missing or misshaped is skipped, never crashes."""
    if not isinstance(payload, dict):
        return []
    raw = payload.get("races")
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    races = []
    for item in raw:
        race = item.get("race") if isinstance(item, dict) else None
        if not isinstance(race, dict):
            continue
        name = (race.get("name") or "").strip()
        if not name:
            continue
        address = race.get("address")
        if not isinstance(address, dict):
            address = {}
        events = []
        for event in _event_list(race.get("events")):
            event_name = (event.get("name") or "").strip()
            distance = _distance_to_km(
                _to_float(event.get("distance")),
                event.get("distance_units"))
            events.append({"name": event_name, "distance_km": distance})
        races.append({
            "name": name,
            "race_date": race.get("next_date"),
            "city": (address.get("city") or "").strip() or None,
            "state": (address.get("state") or "").strip() or None,
            "events": events,
        })
    return races


def search_runsignup_races(query):
    """Search upcoming RunSignup races by name. Raises RunSignupError when
    the API key is not configured, the request fails, or the payload is
    not usable JSON. This is the one place that talks to RunSignup, and
    the tests assert the request URL and params here."""
    if not runsignup_configured():
        raise RunSignupError(
            "RunSignup API key not configured: set RUNSIGNUP_API_KEY and "
            "RUNSIGNUP_API_SECRET.")
    params = {
        "api_key": os.environ["RUNSIGNUP_API_KEY"],
        "api_secret": os.environ["RUNSIGNUP_API_SECRET"],
        "format": "json",
        "events": "T",
        "name": (query or "").strip(),
        "start_date": "today",
        "distance_units": "K",
        "results_per_page": 10,
        "sort": "name ASC",
    }
    headers = {}
    caller_token = os.environ.get("RUNSIGNUP_API_CALLER_TOKEN")
    caller_secret = os.environ.get("RUNSIGNUP_API_CALLER_SECRET")
    if caller_token:
        params["rsu_api_reg"] = caller_token
        if caller_secret:
            headers["X-RSU-API-REG-SECRET"] = caller_secret
    try:
        resp = httpx.get(RUNSIGNUP_API_URL, params=params, headers=headers,
                         timeout=10.0)
        resp.raise_for_status()
        payload = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise RunSignupError(f"RunSignup search failed: {exc}")
    if isinstance(payload, dict) and payload.get("error"):
        raise RunSignupError(
            f"RunSignup search failed: {payload['error']}")
    return parse_runsignup_races(payload)