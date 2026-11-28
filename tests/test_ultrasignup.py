"""Tests for the UltraSignup profile link: URL validation + storage,
the results-page parser against fixture HTML, fetch failure degrading
gracefully, and the races showing on the public profile. No live
UltraSignup call is made here - the HTTP layer is mocked and asserts
the request URL; the first live check is pasting a real URL in
Settings and loading the profile."""

from datetime import date

import httpx
import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.auth import (
    get_user_by_email,
    get_user_by_id,
    get_user_by_username,
    set_ultrasignup_url,
    set_username,
)
from app.main import app
from app.ultrasignup import (
    clear_cache,
    get_ultrasignup_results,
    parse_ultrasignup_html,
    validate_ultrasignup_url,
)

URL = ("https://ultrasignup.com/results_participant.aspx"
       "?fname=Alan&lname=Lopez")
TODAY = date(2026, 11, 28)

# Fixture HTML in the shape of a public UltraSignup results page: one
# results table, header row, future + past rows in several date forms,
# a duplicated row, and a dateless nav row. The real page's markup is
# unpublished, so this fixtures the parser's contract, not the site.
FIXTURE_HTML = """
<html><head><title>Alan Lopez - UltraSignup</title></head><body>
<h1>Alan Lopez</h1>
<table>
<tr><th>Event</th><th>Date</th><th>Distance</th><th>Time</th></tr>
<tr><td>Frozen Gnome 50K</td><td>Jan 9, 2027</td><td>50K</td><td>--</td></tr>
<tr><td>Mammoth 200</td><td>Sep 11, 2027</td><td>200M</td><td>--</td></tr>
<tr><td>Chicago Lakefront 50</td><td>10/31/2026</td><td>50M</td><td>9:54:00</td></tr>
<tr><td>Badger 100</td><td>2026-08-01</td><td>100M</td><td>28:35:00</td></tr>
<tr><td>Miami 100</td><td>Sep 27, 2026</td><td>100M</td><td>30:45:00</td></tr>
<tr><td>Badger 100</td><td>2026-08-01</td><td>100M</td><td>28:35:00</td></tr>
<tr><td>Home</td><td>About</td><td></td><td></td></tr>
</table>
</body></html>
"""


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _register(client, email="alan@test.com", password="password123"):
    client.post("/register", data={"email": email, "password": password})
    return get_user_by_email(email)


def _profile_user(client):
    """A user with a username + UltraSignup URL, so /u/alan renders."""
    user = _register(client)
    set_username(user["id"], "alan")
    set_ultrasignup_url(user["id"], URL)
    return user


class _FakeResp:
    def __init__(self, text="", status=200):
        self.text = text
        self._status = status

    def raise_for_status(self):
        if self._status >= 400:
            raise httpx.HTTPStatusError("boom", request=None,
                                        response=None)


def _mock_get(monkeypatch, calls, text=FIXTURE_HTML, status=200):
    def fake_get(url, headers=None, timeout=None, follow_redirects=None):
        calls.append({"url": url, "headers": headers, "timeout": timeout,
                      "follow_redirects": follow_redirects})
        return _FakeResp(text, status)
    monkeypatch.setattr("app.ultrasignup.httpx.get", fake_get)
    clear_cache()


# --- Migration + validation + storage ---

def test_migration_adds_ultrasignup_url_column(tmp_path):
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    conn = db.get_connection()
    cols = [r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
    conn.close()
    assert "ultrasignup_url" in cols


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


# --- Parser ---

def test_parse_fixture_splits_past_and_upcoming():
    result = parse_ultrasignup_html(FIXTURE_HTML, today=TODAY)
    assert [e["name"] for e in result["upcoming"]] == [
        "Frozen Gnome 50K", "Mammoth 200"]
    assert [e["name"] for e in result["past"]] == [
        "Chicago Lakefront 50", "Miami 100", "Badger 100"]
    assert result["upcoming"][0]["date"] == "Jan 9, 2027"
    assert result["upcoming"][0]["distance"] == "50K"
    assert result["upcoming"][1]["distance"] == "200M"
    assert result["past"][0]["distance"] == "50M"
    assert result["past"][2]["date"] == "2026-08-01"


def test_parse_skips_headers_dateless_rows_and_dupes():
    result = parse_ultrasignup_html(FIXTURE_HTML, today=TODAY)
    names = [e["name"] for e in result["past"] + result["upcoming"]]
    assert "Event" not in names
    assert "Home" not in names
    assert names.count("Badger 100") == 1
    assert len(result["past"]) + len(result["upcoming"]) == 5


def test_parse_month_year_only_date():
    html = ("<table><tr><td>Spring Ultra</td><td>Mar 2027</td>"
            "<td>50K</td></tr></table>")
    result = parse_ultrasignup_html(html, today=TODAY)
    assert len(result["upcoming"]) == 1
    assert result["upcoming"][0]["name"] == "Spring Ultra"
    assert result["upcoming"][0]["date"] == "Mar 2027"


def test_parse_date_first_cell_uses_next_cell_as_name():
    html = ("<table><tr><td>Jan 9, 2027</td><td>Frozen Gnome 50K</td>"
            "<td>50K</td></tr></table>")
    result = parse_ultrasignup_html(html, today=TODAY)
    assert result["upcoming"][0]["name"] == "Frozen Gnome 50K"


def test_parse_unknown_markup_returns_empty():
    assert parse_ultrasignup_html("", today=TODAY) == {
        "past": [], "upcoming": []}
    assert parse_ultrasignup_html("<html><body>hello</body></html>",
                                  today=TODAY) == {"past": [], "upcoming": []}
    assert parse_ultrasignup_html("<table><tr><td>no dates here</td>"
                                  "</tr></table>", today=TODAY) == {
        "past": [], "upcoming": []}
    assert parse_ultrasignup_html(None, today=TODAY) == {
        "past": [], "upcoming": []}


def test_parse_row_without_distance_has_none():
    html = ("<table><tr><td>Trail Fest</td><td>Jan 9, 2027</td>"
            "<td></td></tr></table>")
    result = parse_ultrasignup_html(html, today=TODAY)
    assert result["upcoming"][0]["distance"] is None


# --- Fetch ---

def test_fetch_success_parses_and_asserts_request(monkeypatch):
    calls = []
    _mock_get(monkeypatch, calls)
    result = get_ultrasignup_results(URL, today=TODAY)
    assert len(calls) == 1
    assert calls[0]["url"] == URL
    assert calls[0]["timeout"] == 10.0
    assert calls[0]["follow_redirects"] is True
    assert "UltraDash" in calls[0]["headers"]["User-Agent"]
    assert result["error"] is None
    assert [e["name"] for e in result["upcoming"]] == [
        "Frozen Gnome 50K", "Mammoth 200"]


def test_fetch_caches_success(monkeypatch):
    calls = []
    _mock_get(monkeypatch, calls)
    get_ultrasignup_results(URL, today=TODAY)
    get_ultrasignup_results(URL, today=TODAY)
    assert len(calls) == 1


def test_fetch_http_error_degrades(monkeypatch):
    def failing_get(url, headers=None, timeout=None, follow_redirects=None):
        raise httpx.HTTPError("boom")
    monkeypatch.setattr("app.ultrasignup.httpx.get", failing_get)
    clear_cache()
    result = get_ultrasignup_results(URL, today=TODAY)
    assert result["past"] == [] and result["upcoming"] == []
    assert result["error"] is not None
    assert "could not load" in result["error"]


def test_fetch_non_200_degrades(monkeypatch):
    calls = []
    _mock_get(monkeypatch, calls, text="not found", status=404)
    result = get_ultrasignup_results(URL, today=TODAY)
    assert result["past"] == [] and result["upcoming"] == []
    assert result["error"] is not None


def test_fetch_empty_url_never_calls(monkeypatch):
    calls = []
    _mock_get(monkeypatch, calls)
    result = get_ultrasignup_results("", today=TODAY)
    assert result == {"past": [], "upcoming": [], "error": None}
    assert calls == []


# --- Profile page ---

def test_profile_shows_races(client, monkeypatch):
    _profile_user(client)
    calls = []
    _mock_get(monkeypatch, calls)
    r = client.get("/u/alan")
    assert r.status_code == 200
    assert "Frozen Gnome 50K" in r.text
    assert "Mammoth 200" in r.text
    assert "Chicago Lakefront 50" in r.text
    assert "Upcoming events" in r.text
    assert "Past races" in r.text
    assert "Full results on UltraSignup" in r.text
    assert "results_participant.aspx" in r.text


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