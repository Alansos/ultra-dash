"""Tests for the UltraSignup profile link: URL + age-group validation
and storage, the historybyname JSON parser against the REAL endpoint
response (tests/ultrasignup_historybyname.json, captured Nov 28, 2026
from /service/events.svc/historybyname/Alan/Lopez/), fetch failure
degrading gracefully, and the races showing on the public profile. No
live UltraSignup call is made here - the HTTP layer is mocked and
asserts the request URL; the first live check is pasting a real URL in
Settings and loading the profile."""

import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.auth import (
    get_user_by_email,
    get_user_by_id,
    get_user_by_username,
    set_ultrasignup_age_group,
    set_ultrasignup_url,
    set_username,
)
from app.main import app
from app.ultrasignup import (
    clear_cache,
    get_ultrasignup_results,
    parse_ultrasignup_json,
    validate_ultrasignup_age_group,
    validate_ultrasignup_url,
)

URL = ("https://ultrasignup.com/results_participant.aspx"
       "?fname=Alan&lname=Lopez")
ENDPOINT = ("https://ultrasignup.com/service/events.svc/historybyname/"
            "Alan/Lopez/")

# The real endpoint response for Alan Lopez: three people sharing the
# name (M84, M35, M21). The M21 block is Alan.
FIXTURE_DATA = json.loads(
    Path(__file__).with_name("ultrasignup_historybyname.json").read_text()
)


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _register(client, email="alan@test.com", password="password123"):
    client.post("/register", data={"email": email, "password": password})
    return get_user_by_email(email)


def _profile_user(client, age_group="M21"):
    """A user with a username + UltraSignup URL, so /u/alan renders."""
    user = _register(client)
    set_username(user["id"], "alan")
    set_ultrasignup_url(user["id"], URL)
    if age_group is not None:
        set_ultrasignup_age_group(user["id"], age_group)
    return user


class _FakeResp:
    def __init__(self, data=None, status=200):
        self._data = data
        self._status = status

    def raise_for_status(self):
        if self._status >= 400:
            raise httpx.HTTPStatusError("boom", request=None,
                                        response=None)

    def json(self):
        return self._data


def _mock_get(monkeypatch, calls, data=FIXTURE_DATA, status=200):
    def fake_get(url, headers=None, timeout=None, follow_redirects=None):
        calls.append({"url": url, "headers": headers, "timeout": timeout,
                      "follow_redirects": follow_redirects})
        return _FakeResp(data, status)
    monkeypatch.setattr("app.ultrasignup.httpx.get", fake_get)
    clear_cache()


def _person(gender, age, results):
    return {"Gender": gender, "Age": age, "Results": results}


def _result(name, eventdate, status=1):
    return {"eventname": name, "eventdate": eventdate, "status": status}


# --- Migration + validation + storage ---

def test_migration_adds_ultrasignup_columns(tmp_path):
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    conn = db.get_connection()
    cols = [r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
    conn.close()
    assert "ultrasignup_url" in cols
    assert "ultrasignup_age_group" in cols


def test_validate_ultrasignup_url_accepts_forms():
    assert validate_ultrasignup_url(URL) == URL
    assert validate_ultrasignup_url(
        "http://www.ultrasignup.com/results_event.aspx?did=123"
    ) == "http://www.ultrasignup.com/results_event.aspx?did=123"
    assert validate_ultrasignup_url(
        "  https://ultrasignup.com/athlete.aspx?id=9  "
    ) == "https://ultrasignup.com/athlete.aspx?id=9"


def test_validate_ultrasignup_url_rejects_other_hosts():
    for bad in (
        "https://www.strava.com/athletes/123",
        "https://runsignup.com/Race/IL/CrystalLake/FrozenGnome",
        "https://ultrasignup.evil.com/results",
        "https://notultrasignup.com/results",
        "https://google.com/search?q=ultrasignup",
    ):
        with pytest.raises(ValueError):
            validate_ultrasignup_url(bad)


def test_validate_ultrasignup_url_rejects_bad_shape():
    for bad in (
        "",
        "   ",
        "ultrasignup.com/results",
        "ftp://ultrasignup.com/results",
        "javascript:alert(1)",
        "https://ultrasignup.com",
        "https://ultrasignup.com/",
        "https://ultrasignup.com" + "/x" * 600,
    ):
        with pytest.raises(ValueError):
            validate_ultrasignup_url(bad)


def test_validate_ultrasignup_age_group_accepts():
    assert validate_ultrasignup_age_group("M21") == "M21"
    assert validate_ultrasignup_age_group("f35") == "F35"
    assert validate_ultrasignup_age_group("  m21  ") == "M21"
    assert validate_ultrasignup_age_group("F120") == "F120"


def test_validate_ultrasignup_age_group_clears_blank():
    assert validate_ultrasignup_age_group("") is None
    assert validate_ultrasignup_age_group("   ") is None
    assert validate_ultrasignup_age_group(None) is None


def test_validate_ultrasignup_age_group_rejects():
    for bad in ("21", "M", "M21x", "X21", "M1234", "MM21", "M-21"):
        with pytest.raises(ValueError):
            validate_ultrasignup_age_group(bad)


def test_set_ultrasignup_url_saves_and_clears(client):
    user = _register(client)
    updated = set_ultrasignup_url(user["id"], URL)
    assert updated["ultrasignup_url"] == URL
    assert get_user_by_id(user["id"])["ultrasignup_url"] == URL
    assert get_user_by_username("alan") is None  # no username yet
    updated = set_ultrasignup_url(user["id"], "   ")
    assert updated["ultrasignup_url"] is None


def test_set_ultrasignup_url_rejects_bad_url(client):
    user = _register(client)
    with pytest.raises(ValueError):
        set_ultrasignup_url(user["id"], "https://strava.com/athletes/1")
    assert get_user_by_id(user["id"])["ultrasignup_url"] is None


def test_set_ultrasignup_age_group_saves_and_clears(client):
    user = _register(client)
    updated = set_ultrasignup_age_group(user["id"], "m21")
    assert updated["ultrasignup_age_group"] == "M21"
    assert get_user_by_id(user["id"])["ultrasignup_age_group"] == "M21"
    updated = set_ultrasignup_age_group(user["id"], "   ")
    assert updated["ultrasignup_age_group"] is None


def test_set_ultrasignup_age_group_rejects_bad_code(client):
    user = _register(client)
    with pytest.raises(ValueError):
        set_ultrasignup_age_group(user["id"], "21")
    assert get_user_by_id(user["id"])["ultrasignup_age_group"] is None


# --- JSON parser: real fixture ---

def test_parse_real_fixture_selects_m21():
    result = parse_ultrasignup_json(FIXTURE_DATA, age_group="M21")
    assert [e["name"] for e in result["past"]] == [
        "Chicago Lakefront: Fall Version - 50 Miler",
        "Miami 100 - 100 Miler",
        "Badger Trail Races by Ten Junk Miles Racing - 100 Miler",
        "CMAR Trail Races: Cry Me A River - 100 Miler"]
    assert [e["date"] for e in result["past"]] == [
        "Oct 31, 2026", "Sep 26, 2026", "Aug 1, 2026", "Jul 17, 2026"]
    assert [e["distance"] for e in result["past"]] == [
        "50M", "100M", "100M", "100M"]
    assert [e["dnf"] for e in result["past"]] == [False, False, False, True]
    assert result["upcoming"] == []


def test_parse_age_group_case_insensitive():
    result = parse_ultrasignup_json(FIXTURE_DATA, age_group="m21")
    assert result["past"][0]["name"].startswith("Chicago Lakefront")
    assert len(result["past"]) == 4


def test_parse_selects_other_people():
    m84 = parse_ultrasignup_json(FIXTURE_DATA, age_group="M84")
    assert len(m84["past"]) == 4
    assert m84["past"][0]["name"] == "Western States - 100 Miler"
    assert m84["past"][0]["date"] == "Jun 26, 1982"
    assert m84["past"][1]["distance"] == "50M"
    m35 = parse_ultrasignup_json(FIXTURE_DATA, age_group="M35")
    assert [e["name"] for e in m35["past"]] == ["River's Edge - 50K"]
    assert m35["past"][0]["distance"] == "50K"


def test_parse_no_code_falls_back_to_most_recent():
    result = parse_ultrasignup_json(FIXTURE_DATA)
    assert result["past"][0]["name"].startswith("Chicago Lakefront")
    assert len(result["past"]) == 4


def test_parse_unknown_code_falls_back_to_most_recent():
    result = parse_ultrasignup_json(FIXTURE_DATA, age_group="F40")
    assert result["past"][0]["name"].startswith("Chicago Lakefront")


def test_parse_upcoming_and_skipped_statuses():
    data = [_person("M", 21, [
        _result("Frozen Gnome 50K", "1/9/2027 12:00:00 AM", status=-1),
        _result("Ghost Race 50K", "2/1/2027 12:00:00 AM", status=3),
        _result("Cheater 100M", "3/1/2027 12:00:00 AM", status=5),
        _result("Old Race 50K", "1/1/2026 12:00:00 AM", status=1),
        _result("Alt Finish 50K", "2/1/2026 12:00:00 AM", status=4),
        _result("Alt Finish 2 50K", "3/1/2026 12:00:00 AM", status=6),
    ])]
    result = parse_ultrasignup_json(data, age_group="M21")
    assert [e["name"] for e in result["upcoming"]] == ["Frozen Gnome 50K"]
    assert result["upcoming"][0]["date"] == "Jan 9, 2027"
    assert result["upcoming"][0]["distance"] == "50K"
    assert [e["name"] for e in result["past"]] == [
        "Alt Finish 2 50K", "Alt Finish 50K", "Old Race 50K"]
    names = [e["name"] for e in result["past"] + result["upcoming"]]
    assert "Ghost Race 50K" not in names
    assert "Cheater 100M" not in names


def test_parse_unknown_shapes_return_empty():
    empty = {"past": [], "upcoming": []}
    assert parse_ultrasignup_json(None) == empty
    assert parse_ultrasignup_json({}) == empty
    assert parse_ultrasignup_json("junk") == empty
    assert parse_ultrasignup_json([_person("M", 21, [
        _result("No Date Race", "not a date", status=1),
        {"eventname": "", "eventdate": "1/1/2026 12:00:00 AM", "status": 1},
        {"eventdate": "1/1/2026 12:00:00 AM", "status": 1},
    ])]) == empty


def test_parse_dedupes_identical_rows():
    row = _result("Same Race 50K", "1/1/2026 12:00:00 AM", status=1)
    data = [_person("M", 21, [row, dict(row)])]
    result = parse_ultrasignup_json(data, age_group="M21")
    assert len(result["past"]) == 1


def test_parse_distance_forms():
    data = [_person("M", 21, [
        _result("Alpha - 50 Miler", "1/1/2026 12:00:00 AM"),
        _result("Beta - 100 Miler", "1/2/2026 12:00:00 AM"),
        _result("Gamma - 50K", "1/3/2026 12:00:00 AM"),
        _result("Delta - 50 Mile", "1/4/2026 12:00:00 AM"),
        _result("Epsilon 200", "1/5/2026 12:00:00 AM"),
    ])]
    result = parse_ultrasignup_json(data, age_group="M21")
    assert [e["distance"] for e in result["past"]] == [
        None, "50M", "50K", "100M", "50M"]


# --- Fetch ---

def test_fetch_success_parses_and_asserts_request(monkeypatch):
    calls = []
    _mock_get(monkeypatch, calls)
    result = get_ultrasignup_results(URL)
    assert len(calls) == 1
    assert calls[0]["url"] == ENDPOINT
    assert calls[0]["timeout"] == 10.0
    assert calls[0]["follow_redirects"] is True
    assert "UltraDash" in calls[0]["headers"]["User-Agent"]
    assert result["error"] is None
    assert len(result["past"]) == 4
    assert result["past"][0]["name"].startswith("Chicago Lakefront")


def test_fetch_age_group_selects_person(monkeypatch):
    calls = []
    _mock_get(monkeypatch, calls)
    m84 = get_ultrasignup_results(URL, age_group="M84")
    assert m84["past"][0]["name"] == "Western States - 100 Miler"
    m21 = get_ultrasignup_results(URL, age_group="M21")
    assert m21["past"][0]["name"].startswith("Chicago Lakefront")
    # Different age groups are cached separately.
    assert len(calls) == 2


def test_fetch_caches_success(monkeypatch):
    calls = []
    _mock_get(monkeypatch, calls)
    get_ultrasignup_results(URL)
    get_ultrasignup_results(URL)
    assert len(calls) == 1


def test_fetch_http_error_degrades(monkeypatch):
    def failing_get(url, headers=None, timeout=None, follow_redirects=None):
        raise httpx.HTTPError("boom")
    monkeypatch.setattr("app.ultrasignup.httpx.get", failing_get)
    clear_cache()
    result = get_ultrasignup_results(URL)
    assert result["past"] == [] and result["upcoming"] == []
    assert result["error"] is not None
    assert "could not load" in result["error"]


def test_fetch_non_200_degrades(monkeypatch):
    calls = []
    _mock_get(monkeypatch, calls, data="not found", status=404)
    result = get_ultrasignup_results(URL)
    assert result["past"] == [] and result["upcoming"] == []
    assert result["error"] is not None


def test_fetch_url_without_name_degrades_without_calling(monkeypatch):
    calls = []
    _mock_get(monkeypatch, calls)
    result = get_ultrasignup_results(
        "https://ultrasignup.com/athlete.aspx?id=9")
    assert result["past"] == [] and result["upcoming"] == []
    assert result["error"] is not None
    assert "no name in it" in result["error"]
    assert calls == []


def test_fetch_empty_url_never_calls(monkeypatch):
    calls = []
    _mock_get(monkeypatch, calls)
    result = get_ultrasignup_results("")
    assert result == {"past": [], "upcoming": [], "error": None}
    assert calls == []


# --- Profile page ---

def test_profile_shows_races(client, monkeypatch):
    _profile_user(client)
    calls = []
    _mock_get(monkeypatch, calls)
    r = client.get("/u/alan")
    assert r.status_code == 200
    assert "Chicago Lakefront" in r.text
    assert "Miami 100" in r.text
    assert "Badger Trail Races" in r.text
    assert "CMAR Trail Races" in r.text
    assert "Past races" in r.text
    assert "Full results on UltraSignup" in r.text
    assert "results_participant.aspx" in r.text


def test_profile_shows_dnf(client, monkeypatch):
    _profile_user(client)
    calls = []
    _mock_get(monkeypatch, calls)
    r = client.get("/u/alan")
    assert r.status_code == 200
    assert "DNF" in r.text
    assert "CMAR Trail Races" in r.text


def test_profile_uses_stored_age_group(client, monkeypatch):
    _profile_user(client, age_group="M84")
    calls = []
    _mock_get(monkeypatch, calls)
    r = client.get("/u/alan")
    assert r.status_code == 200
    assert "Western States" in r.text
    assert "Chicago Lakefront" not in r.text


def test_profile_without_url_shows_no_card(client):
    user = _register(client)
    set_username(user["id"], "alan")
    r = client.get("/u/alan")
    assert r.status_code == 200
    assert "UltraSignup" not in r.text


def test_profile_fetch_failure_shows_link_not_error(client, monkeypatch):
    _profile_user(client)

    def failing_get(url, headers=None, timeout=None, follow_redirects=None):
        raise httpx.HTTPError("boom")
    monkeypatch.setattr("app.ultrasignup.httpx.get", failing_get)
    clear_cache()
    r = client.get("/u/alan")
    assert r.status_code == 200
    assert "Couldn't load the results right now" in r.text
    assert "results_participant.aspx" in r.text


# --- Settings ---

def test_settings_save_url_as_owner(client):
    user = _register(client)
    r = client.post("/settings/ultrasignup",
                    data={"ultrasignup_url": URL}, follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"].endswith("/settings")
    assert get_user_by_id(user["id"])["ultrasignup_url"] == URL
    r = client.get("/settings")
    assert "UltraSignup link saved." in r.text
    assert "results_participant.aspx" in r.text


def test_settings_save_url_rejects_other_host(client):
    user = _register(client)
    r = client.post("/settings/ultrasignup",
                    data={"ultrasignup_url": "https://strava.com/athletes/1"},
                    follow_redirects=False)
    assert r.status_code == 303
    assert get_user_by_id(user["id"])["ultrasignup_url"] is None
    r = client.get("/settings")
    assert "ultrasignup.com" in r.text


def test_settings_save_url_clears(client):
    user = _register(client)
    set_ultrasignup_url(user["id"], URL)
    client.post("/settings/ultrasignup", data={"ultrasignup_url": "  "})
    assert get_user_by_id(user["id"])["ultrasignup_url"] is None


def test_settings_ultrasignup_requires_login(client):
    r = client.post("/settings/ultrasignup", data={"ultrasignup_url": URL},
                    follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"].endswith("/login")


def test_settings_url_only_touches_own_row(client):
    user_a = _register(client, email="alan@test.com")
    user_b = _register(client, email="other@test.com")
    # Registering B logged B in; log back in as A before saving.
    client.post("/login", data={"email": "alan@test.com",
                                "password": "password123"})
    client.post("/settings/ultrasignup", data={"ultrasignup_url": URL})
    assert get_user_by_id(user_a["id"])["ultrasignup_url"] == URL
    assert get_user_by_id(user_b["id"])["ultrasignup_url"] is None


def test_settings_save_age_group_as_owner(client):
    user = _register(client)
    r = client.post("/settings/ultrasignup-age-group",
                    data={"ultrasignup_age_group": "m21"},
                    follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"].endswith("/settings")
    assert get_user_by_id(user["id"])["ultrasignup_age_group"] == "M21"
    r = client.get("/settings")
    assert "UltraSignup age group saved." in r.text
    assert 'value="M21"' in r.text


def test_settings_save_age_group_rejects_bad_code(client):
    user = _register(client)
    r = client.post("/settings/ultrasignup-age-group",
                    data={"ultrasignup_age_group": "21"},
                    follow_redirects=False)
    assert r.status_code == 303
    assert get_user_by_id(user["id"])["ultrasignup_age_group"] is None
    r = client.get("/settings")
    assert "like M21" in r.text


def test_settings_save_age_group_clears(client):
    user = _register(client)
    set_ultrasignup_age_group(user["id"], "M21")
    client.post("/settings/ultrasignup-age-group",
                data={"ultrasignup_age_group": "  "})
    assert get_user_by_id(user["id"])["ultrasignup_age_group"] is None


def test_settings_age_group_requires_login(client):
    r = client.post("/settings/ultrasignup-age-group",
                    data={"ultrasignup_age_group": "M21"},
                    follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"].endswith("/login")


def test_settings_age_group_only_touches_own_row(client):
    user_a = _register(client, email="alan@test.com")
    user_b = _register(client, email="other@test.com")
    # Registering B logged B in; log back in as A before saving.
    client.post("/login", data={"email": "alan@test.com",
                                "password": "password123"})
    client.post("/settings/ultrasignup-age-group",
                data={"ultrasignup_age_group": "M21"})
    assert get_user_by_id(user_a["id"])["ultrasignup_age_group"] == "M21"
    assert get_user_by_id(user_b["id"])["ultrasignup_age_group"] is None