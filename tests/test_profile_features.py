"""Tests for the profile-features slice: sleep SCORE on a profile
(score only, never timing) and manually entered Upcoming Races.

Sleep: the public profile shows the latest night's sleep score and
its band, labelled "Last night". No sleep time, duration, bedtime,
wake time, deep minutes, or REM minutes ever reaches the page.
Upcoming races: manual name + date + distance, shown to anyone
viewing the profile, with the add form and remove buttons only on
the owner's own profile. Distances render in the owner's units.
"""

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.auth import get_user_by_email, set_units, set_username
from app.main import app


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _register(client, email="alan@test.com", password="password123"):
    client.post("/register", data={"email": email, "password": password})
    return get_user_by_email(email)


def _login(client, email="alan@test.com", password="password123"):
    client.post("/login", data={"email": email, "password": password})


def _seed_sleep(user_id, date="2026-12-04", score=82, total_minutes=487,
                deep_minutes=61, rem_minutes=93):
    """One sleep night: 487 min total, 61 deep, 93 REM, score 82.
    The minute values render as 8h 07m / 1h 01m / 1h 33m, so a leak
    test can look for those exact strings."""
    db.upsert_sleep(user_id, [{
        "date": date, "total_minutes": total_minutes,
        "deep_minutes": deep_minutes, "light_minutes": 300,
        "rem_minutes": rem_minutes, "awake_minutes": 20,
        "avg_hr": 48, "score": score,
    }])


def _add_race(client, username, name="Frozen Gnome 50K",
              race_date="2027-01-09", distance="50"):
    return client.post(
        f"/u/{username}/upcoming-races",
        data={"race_name": name, "race_date": race_date,
              "distance": distance},
        follow_redirects=False,
    )


# --- Migration ---

def test_migration_creates_upcoming_races_table(client):
    cols = [r[1] for r in db.get_connection().execute(
        "PRAGMA table_info(upcoming_races)").fetchall()]
    assert cols == ["id", "user_id", "race_name", "race_date",
                    "distance_km", "created_at"]


# --- Feature A: sleep score ---

def test_sleep_score_shows_on_profile_and_no_timing_leaks(client):
    user = _register(client)
    set_username(user["id"], "alan")
    _seed_sleep(user["id"])
    r = client.get("/u/alan")
    assert r.status_code == 200
    # The score renders as the dashboard's coloured bar, not plain text.
    assert 'class="score-fill score-good"' in r.text
    assert 'style="width: 82%"' in r.text
    assert ">82<" in r.text
    assert "good" in r.text
    assert "Last night" in r.text
    # Nothing about the night's timing reaches the page.
    assert "8h 07m" not in r.text
    assert "1h 01m" not in r.text
    assert "1h 33m" not in r.text
    assert "487" not in r.text


def test_sleep_score_uses_latest_night(client):
    user = _register(client)
    set_username(user["id"], "alan")
    _seed_sleep(user["id"], date="2026-12-03", score=70)
    _seed_sleep(user["id"], date="2026-12-04", score=91)
    r = client.get("/u/alan")
    assert 'style="width: 91%"' in r.text
    assert ">91<" in r.text
    assert ">70<" not in r.text


def test_sleep_score_band_follows_score(client):
    user = _register(client)
    set_username(user["id"], "alan")
    _seed_sleep(user["id"], score=55)
    r = client.get("/u/alan")
    assert 'class="score-fill score-poor"' in r.text
    assert 'style="width: 55%"' in r.text
    assert "poor" in r.text


def test_no_sleep_section_without_sleep_data(client):
    user = _register(client)
    set_username(user["id"], "alan")
    r = client.get("/u/alan")
    assert r.status_code == 200
    assert "Sleep score" not in r.text
    assert "<h2>Sleep</h2>" not in r.text


def test_no_sleep_section_when_night_has_no_score(client):
    user = _register(client)
    set_username(user["id"], "alan")
    _seed_sleep(user["id"], score=None)
    r = client.get("/u/alan")
    assert r.status_code == 200
    assert "Sleep score" not in r.text
    assert "<h2>Sleep</h2>" not in r.text


def test_sleep_score_visible_to_other_viewers(client):
    alan = _register(client)
    set_username(alan["id"], "alan")
    _seed_sleep(alan["id"])
    _register(client, email="bob@test.com")
    # Bob (logged in) views Alan's profile: the score is public.
    r = client.get("/u/alan")
    assert 'class="score-fill score-good"' in r.text
    assert ">82<" in r.text


# --- Feature B: upcoming races, db helpers ---

def test_add_list_upcoming_races(client):
    user = _register(client)
    race = db.add_upcoming_race(user["id"], "Frozen Gnome 50K",
                                "2027-01-09", 50.0)
    assert race["race_name"] == "Frozen Gnome 50K"
    assert race["race_date"] == "2027-01-09"
    assert race["distance_km"] == 50.0
    rows = db.list_upcoming_races(user["id"])
    assert [r["race_name"] for r in rows] == ["Frozen Gnome 50K"]


def test_list_upcoming_races_soonest_first(client):
    user = _register(client)
    db.add_upcoming_race(user["id"], "Later Race", "2027-07-09", 100.0)
    db.add_upcoming_race(user["id"], "Sooner Race", "2027-01-09", 50.0)
    assert [r["race_name"] for r in db.list_upcoming_races(user["id"])] == [
        "Sooner Race", "Later Race"]


def test_delete_upcoming_race_is_owner_scoped(client):
    user = _register(client)
    race = db.add_upcoming_race(user["id"], "Frozen Gnome 50K",
                                "2027-01-09", 50.0)
    # Someone else's delete is a no-op.
    assert db.delete_upcoming_race(user["id"] + 99, race["id"]) is False
    assert len(db.list_upcoming_races(user["id"])) == 1
    assert db.delete_upcoming_race(user["id"], race["id"]) is True
    assert db.list_upcoming_races(user["id"]) == []


def test_delete_user_removes_upcoming_races(client):
    user = _register(client)
    db.add_upcoming_race(user["id"], "Frozen Gnome 50K",
                         "2027-01-09", 50.0)
    db.delete_user(user["id"])
    assert db.list_upcoming_races(user["id"]) == []


# --- Feature B: routes ---

def test_add_list_remove_upcoming_race_via_profile(client):
    user = _register(client)
    set_username(user["id"], "alan")
    r = _add_race(client, "alan")
    assert r.status_code == 303
    assert r.headers["location"].endswith("/u/alan")
    r = client.get("/u/alan")
    assert "Frozen Gnome 50K" in r.text
    assert "2027-01-09" in r.text
    assert "50.0 km" in r.text
    race_id = db.list_upcoming_races(user["id"])[0]["id"]
    r = client.post(f"/u/alan/upcoming-races/{race_id}/remove",
                    follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"].endswith("/u/alan")
    r = client.get("/u/alan")
    assert "Frozen Gnome 50K" not in r.text
    assert "No upcoming races yet." in r.text


def test_upcoming_races_visible_to_other_viewers(client):
    alan = _register(client)
    set_username(alan["id"], "alan")
    _add_race(client, "alan")
    _register(client, email="bob@test.com")
    r = client.get("/u/alan")
    assert r.status_code == 200
    assert "Frozen Gnome 50K" in r.text
    assert "50.0 km" in r.text


def test_add_form_and_remove_only_on_own_profile(client):
    alan = _register(client)
    set_username(alan["id"], "alan")
    _add_race(client, "alan")
    # Own profile: form + remove button.
    r = client.get("/u/alan")
    assert "Add race" in r.text
    assert ">Remove</button>" in r.text
    assert 'name="race_name"' in r.text
    assert "/upcoming-races/" in r.text
    # Someone else's profile: the race shows, the controls do not.
    _register(client, email="bob@test.com")
    set_username(get_user_by_email("bob@test.com")["id"], "bob")
    r = client.get("/u/alan")
    assert "Frozen Gnome 50K" in r.text
    assert "Add race" not in r.text
    assert ">Remove</button>" not in r.text
    assert "/upcoming-races/" not in r.text
    assert 'name="race_name"' not in r.text


def test_add_upcoming_race_requires_login(client):
    user = _register(client)
    set_username(user["id"], "alan")
    client.cookies.clear()
    r = _add_race(client, "alan")
    assert r.status_code == 303
    assert r.headers["location"].endswith("/login")
    assert db.list_upcoming_races(user["id"]) == []


def test_add_upcoming_race_only_owner(client):
    alan = _register(client)
    set_username(alan["id"], "alan")
    _register(client, email="bob@test.com")
    # Bob tries to add to Alan's profile.
    r = _add_race(client, "alan")
    assert r.status_code == 303
    assert db.list_upcoming_races(alan["id"]) == []


def test_remove_upcoming_race_only_owner(client):
    alan = _register(client)
    set_username(alan["id"], "alan")
    _add_race(client, "alan")
    race_id = db.list_upcoming_races(alan["id"])[0]["id"]
    _register(client, email="bob@test.com")
    # Bob tries to remove Alan's race.
    r = client.post(f"/u/alan/upcoming-races/{race_id}/remove",
                    follow_redirects=False)
    assert r.status_code == 303
    assert len(db.list_upcoming_races(alan["id"])) == 1


def test_remove_upcoming_race_requires_login(client):
    user = _register(client)
    set_username(user["id"], "alan")
    _add_race(client, "alan")
    race_id = db.list_upcoming_races(user["id"])[0]["id"]
    client.cookies.clear()
    r = client.post(f"/u/alan/upcoming-races/{race_id}/remove",
                    follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"].endswith("/login")
    assert len(db.list_upcoming_races(user["id"])) == 1


def test_add_upcoming_race_rejects_bad_input(client):
    user = _register(client)
    set_username(user["id"], "alan")
    for data in (
        {"race_name": "", "race_date": "2027-01-09", "distance": "50"},
        {"race_name": "No Date", "race_date": "not-a-date",
         "distance": "50"},
        {"race_name": "No Distance", "race_date": "2027-01-09",
         "distance": "zero"},
        {"race_name": "Zero", "race_date": "2027-01-09", "distance": "0"},
    ):
        r = client.post("/u/alan/upcoming-races", data=data,
                        follow_redirects=False)
        assert r.status_code == 303
    assert db.list_upcoming_races(user["id"]) == []


def test_add_upcoming_race_404_unknown_user(client):
    _register(client)
    r = _add_race(client, "nope")
    assert r.status_code == 404


# --- Feature B: units ---

def test_upcoming_race_distance_in_owner_units(client):
    alan = _register(client)
    set_username(alan["id"], "alan")
    set_units(alan["id"], "mi")
    db.add_upcoming_race(alan["id"], "Frozen Gnome 50K",
                         "2027-01-09", 50.0)
    r = client.get("/u/alan")
    assert "31.1 mi" in r.text
    assert "50.0 km" not in r.text


def test_upcoming_race_distance_km_by_default(client):
    user = _register(client)
    set_username(user["id"], "alan")
    db.add_upcoming_race(user["id"], "Frozen Gnome 50K",
                         "2027-01-09", 50.0)
    r = client.get("/u/alan")
    assert "50.0 km" in r.text
    assert "31.1 mi" not in r.text


def test_add_upcoming_race_converts_miles_to_km(client):
    user = _register(client)
    set_username(user["id"], "alan")
    set_units(user["id"], "mi")
    r = _add_race(client, "alan", distance="31.1")
    assert r.status_code == 303
    # 31.1 mi entered in miles is stored as ~50 km.
    stored = db.list_upcoming_races(user["id"])[0]
    assert stored["distance_km"] == pytest.approx(50.0, abs=0.2)
    r = client.get("/u/alan")
    assert "31.1 mi" in r.text
