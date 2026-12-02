"""Tests for the race picker: the seeded race directory, the RunSignup
search (mocked HTTP - the mock asserts the request URL and params), and
picking a race to pre-fill the plan form. Picking saves nothing - the
user still presses Save plan."""

import httpx
import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.auth import get_user_by_email, set_race_date, set_threshold_pace
from app.db import get_race_plan
from app.main import app
from app.metrics import SEEDED_RACES, get_seeded_race, search_seeded_races
from app.runsignup import (
    RUNSIGNUP_API_URL,
    RunSignupError,
    parse_runsignup_races,
    runsignup_configured,
    search_runsignup_races,
)


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _register(client):
    client.post("/register", data={"email": "alan@test.com", "password": "password123"})
    return get_user_by_email("alan@test.com")


def _ready_user(client):
    """A logged-in user with a race date and threshold pace, so the
    plan form (and the picker above it) renders."""
    user = _register(client)
    set_race_date(user["id"], "2027-01-09")
    set_threshold_pace(user["id"], "4:42")
    return user


class _FakeResp:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


def _fake_get_factory(calls, payload):
    def fake_get(url, params=None, headers=None, timeout=None):
        calls.append({"url": url, "params": params, "headers": headers})
        return _FakeResp(payload)
    return fake_get


def _set_runsignup_env(monkeypatch):
    monkeypatch.setenv("RUNSIGNUP_API_KEY", "test-key")
    monkeypatch.setenv("RUNSIGNUP_API_SECRET", "test-secret")


def _clear_runsignup_env(monkeypatch):
    monkeypatch.delenv("RUNSIGNUP_API_KEY", raising=False)
    monkeypatch.delenv("RUNSIGNUP_API_SECRET", raising=False)
    monkeypatch.delenv("RUNSIGNUP_API_CALLER_TOKEN", raising=False)
    monkeypatch.delenv("RUNSIGNUP_API_CALLER_SECRET", raising=False)


# --- Seeded directory ---

def test_search_seeded_races_by_name():
    assert [r["key"] for r in search_seeded_races("gnome")] == ["frozen-gnome-50k"]
    assert [r["key"] for r in search_seeded_races("LEADVILLE")] == ["leadville-100"]
    assert [r["key"] for r in search_seeded_races("Pekin")] == [
        "potawatomi-200", "potawatomi-150", "potawatomi-100",
        "potawatomi-50", "potawatomi-30"]
    assert [r["key"] for r in search_seeded_races("cmar")] == [
        "cmar-100", "cmar-100k", "cmar-50", "cmar-50k"]


def test_search_seeded_races_empty_query_returns_all():
    assert len(search_seeded_races("")) == 16
    assert len(search_seeded_races("  ")) == 16


def test_search_seeded_races_no_match():
    assert search_seeded_races("zzz-no-such-race") == []


def test_get_seeded_race_by_key():
    race = get_seeded_race("kettle-moraine-100")
    assert race["name"] == "Kettle Moraine 100"
    assert race["vert_m"] == 2682.0
    assert race["loops"] is None
    assert get_seeded_race("nope") is None


def test_potawatomi_all_distances_seeded():
    """Every Potawatomi ultra distance is its own pickable entry."""
    assert [r["key"] for r in search_seeded_races("potawatomi")] == [
        "potawatomi-200", "potawatomi-150", "potawatomi-100",
        "potawatomi-50", "potawatomi-30"]


def test_potawatomi_50_values():
    race = get_seeded_race("potawatomi-50")
    assert race["name"] == "Potawatomi 50"
    assert race["distance_km"] == 80.5
    assert race["vert_m"] == 2438.0
    assert race["loops"] == 5
    assert race["location"] == "Pekin, IL"


def test_potawatomi_200_values():
    race = get_seeded_race("potawatomi-200")
    assert race["name"] == "Potawatomi 200"
    assert race["distance_km"] == 321.9
    assert race["vert_m"] == 9754.0
    assert race["loops"] == 20


def test_potawatomi_150_and_30_values():
    race = get_seeded_race("potawatomi-150")
    assert race["distance_km"] == 241.4
    assert race["vert_m"] == 7315.0
    assert race["loops"] == 15
    race = get_seeded_race("potawatomi-30")
    assert race["distance_km"] == 48.3
    assert race["vert_m"] == 1463.0
    assert race["loops"] == 3


def test_potawatomi_100_unchanged():
    race = get_seeded_race("potawatomi-100")
    assert race["name"] == "Potawatomi 100"
    assert race["distance_km"] == 160.9
    assert race["vert_m"] == 4877.0
    assert race["loops"] == 10


def test_potawatomi_50_found_by_distance_query():
    assert [r["key"] for r in search_seeded_races("potawatomi 50")] == [
        "potawatomi-50"]


def test_cmar_all_distances_seeded():
    """Every CMAR ultra distance is its own pickable entry."""
    assert [r["key"] for r in search_seeded_races("cmar")] == [
        "cmar-100", "cmar-100k", "cmar-50", "cmar-50k"]


def test_cmar_100k_values():
    race = get_seeded_race("cmar-100k")
    assert race["name"] == "CMAR 100K (Cry Me a River)"
    assert race["distance_km"] == 100.0
    assert race["vert_m"] is None
    assert race["loops"] is None
    assert race["location"] == "Chillicothe, IL"


def test_cmar_50_values():
    race = get_seeded_race("cmar-50")
    assert race["name"] == "CMAR 50"
    assert race["distance_km"] == 80.5
    assert race["vert_m"] == 2835.0
    assert race["loops"] is None
    assert race["location"] == "Chillicothe, IL"


def test_cmar_50k_values():
    race = get_seeded_race("cmar-50k")
    assert race["name"] == "CMAR 50K (Cry Me a River)"
    assert race["distance_km"] == 50.0
    assert race["vert_m"] is None
    assert race["loops"] is None


def test_cmar_100_unchanged():
    race = get_seeded_race("cmar-100")
    assert race["name"] == "CMAR 100 (Cry Me a River)"
    assert race["distance_km"] == 160.9
    assert race["vert_m"] == 5639.0
    assert race["loops"] == 4


def test_kettle_moraine_all_distances_seeded():
    """Every Kettle Moraine ultra distance is its own pickable entry."""
    assert [r["key"] for r in search_seeded_races("kettle")] == [
        "kettle-moraine-100", "kettle-moraine-100k",
        "kettle-moraine-50k", "kettle-moraine-38"]


def test_kettle_moraine_100k_values():
    race = get_seeded_race("kettle-moraine-100k")
    assert race["name"] == "Kettle Moraine 100K"
    assert race["distance_km"] == 100.0
    assert race["vert_m"] is None
    assert race["loops"] is None
    assert race["location"] == "La Grange, WI"


def test_kettle_moraine_50k_values():
    race = get_seeded_race("kettle-moraine-50k")
    assert race["name"] == "Kettle Moraine 50K"
    assert race["distance_km"] == 50.0
    assert race["vert_m"] is None
    assert race["loops"] is None


def test_kettle_moraine_38_values():
    race = get_seeded_race("kettle-moraine-38")
    assert race["name"] == "Kettle Moraine 38"
    assert race["distance_km"] == 61.2
    assert race["vert_m"] is None
    assert race["loops"] is None
    assert race["location"] == "La Grange, WI"


def test_kettle_moraine_100_unchanged():
    race = get_seeded_race("kettle-moraine-100")
    assert race["name"] == "Kettle Moraine 100"
    assert race["distance_km"] == 160.9
    assert race["vert_m"] == 2682.0
    assert race["loops"] is None


def test_seeded_races_have_sane_values():
    keys = [r["key"] for r in SEEDED_RACES]
    assert len(keys) == len(set(keys))  # keys unique
    for race in SEEDED_RACES:
        assert race["distance_km"] > 0
        assert race["vert_m"] is None or race["vert_m"] > 0
        assert race["loops"] is None or 2 <= race["loops"] <= 100
        assert race["location"]
    gnome = get_seeded_race("frozen-gnome-50k")
    assert gnome["distance_km"] == 50.0
    assert gnome["vert_m"] == 1250.0
    assert gnome["loops"] == 5


# --- RunSignup client ---

def test_runsignup_search_parses_events_and_converts_units(monkeypatch):
    _set_runsignup_env(monkeypatch)
    calls = []
    payload = {"races": [{"race": {
        "race_id": 1, "name": "Leadville Trail 100 Run",
        "next_date": "2027-08-21",
        "address": {"city": "Leadville", "state": "CO"},
        "events": [
            {"event_id": 10, "name": "100M", "distance": 100,
             "distance_units": "M"},
            {"event_id": 11, "name": "50K", "distance": 50,
             "distance_units": "K"},
            {"event_id": 12, "name": "10K", "distance": 10000,
             "distance_units": "m"},
        ]}}]}
    monkeypatch.setattr("app.runsignup.httpx.get",
                        _fake_get_factory(calls, payload))
    races = search_runsignup_races("leadville")
    assert len(calls) == 1
    assert calls[0]["url"] == RUNSIGNUP_API_URL
    params = calls[0]["params"]
    assert params["name"] == "leadville"
    assert params["format"] == "json"
    assert params["events"] == "T"
    assert params["api_key"] == "test-key"
    assert params["api_secret"] == "test-secret"
    assert params["distance_units"] == "K"
    assert params["start_date"] == "today"
    assert len(races) == 1
    race = races[0]
    assert race["name"] == "Leadville Trail 100 Run"
    assert race["city"] == "Leadville"
    assert race["state"] == "CO"
    assert race["race_date"] == "2027-08-21"
    assert [e["distance_km"] for e in race["events"]] == [160.9, 50.0, 10.0]


def test_runsignup_search_requires_configuration(monkeypatch):
    _clear_runsignup_env(monkeypatch)
    assert runsignup_configured() is False
    with pytest.raises(RunSignupError):
        search_runsignup_races("leadville")


def test_runsignup_search_http_error(monkeypatch):
    _set_runsignup_env(monkeypatch)

    def failing_get(url, params=None, headers=None, timeout=None):
        raise httpx.HTTPError("boom")

    monkeypatch.setattr("app.runsignup.httpx.get", failing_get)
    with pytest.raises(RunSignupError):
        search_runsignup_races("leadville")


def test_runsignup_search_bad_json(monkeypatch):
    _set_runsignup_env(monkeypatch)

    class BadJsonResp(_FakeResp):
        def json(self):
            raise ValueError("not json")

    monkeypatch.setattr("app.runsignup.httpx.get",
                        lambda *a, **k: BadJsonResp({}))
    with pytest.raises(RunSignupError):
        search_runsignup_races("leadville")


def test_runsignup_search_sends_caller_token_when_set(monkeypatch):
    _set_runsignup_env(monkeypatch)
    monkeypatch.setenv("RUNSIGNUP_API_CALLER_TOKEN", "caller-tok")
    monkeypatch.setenv("RUNSIGNUP_API_CALLER_SECRET", "caller-sec")
    calls = []
    monkeypatch.setattr("app.runsignup.httpx.get",
                        _fake_get_factory(calls, {"races": []}))
    assert search_runsignup_races("leadville") == []
    assert calls[0]["params"]["rsu_api_reg"] == "caller-tok"
    assert calls[0]["headers"]["X-RSU-API-REG-SECRET"] == "caller-sec"


def test_parse_runsignup_races_defensive():
    assert parse_runsignup_races(None) == []
    assert parse_runsignup_races({}) == []
    assert parse_runsignup_races({"races": "nope"}) == []
    # A single race as one dict (not a list), and a nameless race skipped.
    parsed = parse_runsignup_races({"races": {"race": {
        "name": "Solo", "events": []}}})
    assert len(parsed) == 1
    assert parsed[0]["name"] == "Solo"
    assert parsed[0]["events"] == []
    assert parsed[0]["city"] is None
    parsed = parse_runsignup_races({"races": [{"race": {"events": []}}]})
    assert parsed == []
    # An event with an unparseable distance keeps the event, distance None.
    parsed = parse_runsignup_races({"races": [{"race": {
        "name": "X", "events": [{"name": "100M", "distance": "far"}]}}]})
    assert parsed[0]["events"][0]["distance_km"] is None


# --- The picker on the page ---

def test_picker_page_shows_seeded_results(client, monkeypatch):
    _clear_runsignup_env(monkeypatch)
    _ready_user(client)
    r = client.get("/race-plan", params={"q": "gnome"})
    assert r.status_code == 200
    assert "Frozen Gnome 50K" in r.text
    assert "1250.0" in r.text
    assert "Use this race" in r.text


def test_picker_page_no_key_note(client, monkeypatch):
    _clear_runsignup_env(monkeypatch)
    _ready_user(client)
    r = client.get("/race-plan", params={"q": "leadville"})
    assert r.status_code == 200
    assert "Leadville Trail 100" in r.text
    assert "RunSignup API key" in r.text


def test_picker_page_shows_directory_hint_without_query(client, monkeypatch):
    _clear_runsignup_env(monkeypatch)
    _ready_user(client)
    r = client.get("/race-plan")
    assert r.status_code == 200
    assert "Directory:" in r.text
    assert "Frozen Gnome" in r.text


def test_picker_page_shows_manual_entry_hint(client, monkeypatch):
    """The manual-entry hint is always visible - with or without a
    search - so a race or distance missing from the directory is
    still plainly usable through the form below."""
    _clear_runsignup_env(monkeypatch)
    _ready_user(client)
    r = client.get("/race-plan")
    assert r.status_code == 200
    assert "Any race works" in r.text
    assert "change the distance" in r.text
    r = client.get("/race-plan", params={"q": "gnome"})
    assert r.status_code == 200
    assert "Any race works" in r.text


def test_pick_seeded_prefills_form(client):
    user = _ready_user(client)
    r = client.post("/race-plan/pick",
                    data={"source": "seeded", "key": "frozen-gnome-50k"},
                    follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"].endswith("/race-plan")
    r = client.get("/race-plan")
    assert r.status_code == 200
    assert 'value="Frozen Gnome 50K"' in r.text
    assert 'value="50.0"' in r.text
    assert 'value="1250.0"' in r.text
    assert 'value="5"' in r.text
    assert "Race plan saved." not in r.text
    assert get_race_plan(user["id"]) is None  # picking saves nothing


def test_pick_runsignup_prefills_without_vert(client):
    _ready_user(client)
    r = client.post("/race-plan/pick",
                    data={"source": "runsignup", "race_name": "Some Ultra",
                          "distance_km": "100"},
                    follow_redirects=False)
    assert r.status_code == 303
    r = client.get("/race-plan")
    assert 'value="Some Ultra"' in r.text
    assert 'value="100.0"' in r.text
    assert 'name="vert_m" value=""' in r.text  # RunSignup has no vert


def test_pick_invalid_ignored(client):
    user = _ready_user(client)
    r = client.post("/race-plan/pick",
                    data={"source": "seeded", "key": "bogus"},
                    follow_redirects=False)
    assert r.status_code == 303
    r = client.get("/race-plan")
    assert 'name="race_name" value=""' in r.text
    r = client.post("/race-plan/pick",
                    data={"source": "runsignup", "race_name": "X",
                          "distance_km": "abc"},
                    follow_redirects=False)
    assert r.status_code == 303
    r = client.get("/race-plan")
    assert 'name="race_name" value=""' in r.text
    assert get_race_plan(user["id"]) is None


def test_picker_requires_login(client):
    r = client.get("/race-plan", params={"q": "gnome"}, follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"].endswith("/login")
    r = client.post("/race-plan/pick",
                    data={"source": "seeded", "key": "frozen-gnome-50k"},
                    follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"].endswith("/login")


def test_runsignup_results_shown_when_configured(client, monkeypatch):
    _set_runsignup_env(monkeypatch)
    calls = []
    payload = {"races": [{"race": {
        "race_id": 1, "name": "Leadville Trail 100 Run",
        "next_date": "2027-08-21",
        "address": {"city": "Leadville", "state": "CO"},
        "events": [{"event_id": 10, "name": "100M", "distance": 100,
                    "distance_units": "M"}]}}]}
    monkeypatch.setattr("app.runsignup.httpx.get",
                        _fake_get_factory(calls, payload))
    _ready_user(client)
    r = client.get("/race-plan", params={"q": "leadville"})
    assert r.status_code == 200
    assert "Leadville Trail 100 Run" in r.text
    assert "160.9" in r.text
    assert "Use this race" in r.text
    assert "Online search needs a RunSignup API key" not in r.text


def test_runsignup_search_error_shown_on_page(client, monkeypatch):
    _set_runsignup_env(monkeypatch)

    def failing_get(url, params=None, headers=None, timeout=None):
        raise httpx.HTTPError("boom")

    monkeypatch.setattr("app.runsignup.httpx.get", failing_get)
    _ready_user(client)
    r = client.get("/race-plan", params={"q": "leadville"})
    assert r.status_code == 200
    assert "RunSignup search failed" in r.text