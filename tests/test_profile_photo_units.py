"""Tests for slice 27: profile photo + km/miles toggle.

Photo: upload from Settings, stored as a BLOB on the users row (the
Fly filesystem is ephemeral, so the DB is the durable store), served
back at /u/<username>/photo, shown on the public profile, removable.
Units: per-user 'km' (default) or 'mi'; display only - stored
distances stay in km and no load/fatigue math ever sees miles.
"""

from datetime import date

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.auth import (
    clear_profile_photo,
    get_profile_photo,
    get_user_by_email,
    get_user_by_id,
    get_user_by_username,
    has_profile_photo,
    set_display_name,
    set_profile_photo,
    set_threshold_pace,
    set_units,
    set_username,
)
from app.main import app
from app.metrics import dashboard_stats, weekly_load
from app.units import (
    MISSING,
    format_distance,
    pace_s_per_unit,
    units_for,
    validate_units,
)

# Minimal valid images (magic bytes only matter for the sniff, but
# these are real 1x1 files, so the served bytes are genuine images).
PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
    b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)
JPEG_BYTES = (
    b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    b"\xff\xd9"
)
GIF_BYTES = b"GIF89a\x01\x00\x01\x00\x00\x00\x00\x00\x00\x00\x00;"
WEBP_BYTES = b"RIFF\x10\x00\x00\x00WEBPVP8 \x04\x00\x00\x00\x00\x00\x00\x00"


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


def _seed_run(user_id, km=10.0, duration_s=3600.0):
    """A 10 km run in 60 minutes, today: 6:00/km, 9:39/mi, 6.2 mi."""
    db.insert_activity(
        f"run-{user_id}-{km}.gpx",
        {"start_time": f"{date.today()}T08:00:00", "distance_km": km,
         "duration_s": duration_s, "elev_gain_m": 100.0},
        user_id,
    )
    return db.get_activities_for_user(user_id)[-1]


def _upload_photo(client, data=PNG_BYTES, filename="pic.png",
                  content_type="image/png"):
    return client.post(
        "/settings/photo",
        files={"photo": (filename, data, content_type)},
        follow_redirects=False,
    )


# --- Migration + unit helpers ---

def test_migration_adds_photo_and_units_columns(client):
    cols = [r[1] for r in db.get_connection().execute(
        "PRAGMA table_info(users)").fetchall()]
    assert "photo" in cols
    assert "photo_content_type" in cols
    assert "units" in cols


def test_validate_units_accepts_and_defaults():
    assert validate_units("mi") == "mi"
    assert validate_units("KM") == "km"
    assert validate_units("  mi  ") == "mi"
    assert validate_units("") == "km"
    assert validate_units(None) == "km"
    for bad in ("miles", "m", "k", "mi/km"):
        with pytest.raises(ValueError):
            validate_units(bad)


def test_units_for_falls_back_to_km():
    assert units_for({}) == "km"
    assert units_for({"units": None}) == "km"
    assert units_for({"units": "bogus"}) == "km"
    assert units_for({"units": "mi"}) == "mi"


def test_format_distance():
    assert format_distance(10.0, "km") == "10.0 km"
    assert format_distance(10.0, "mi") == "6.2 mi"
    assert format_distance(None, "mi") == MISSING


def test_pace_s_per_unit():
    assert pace_s_per_unit(360.0, "km") == 360.0
    assert pace_s_per_unit(360.0, "mi") == pytest.approx(579.4, abs=0.1)
    assert pace_s_per_unit(None, "mi") is None


def test_dashboard_stats_convert_to_miles():
    run = {"start_time": f"{date.today()}T08:00:00", "distance_km": 10.0}
    assert dashboard_stats([run])["this_week_km"] == 10.0
    assert dashboard_stats([run], units="mi")["this_week_km"] == 6.2
    assert dashboard_stats([run], units="mi")["total_km"] == 6.2


def test_weekly_load_converts_to_miles():
    run = {"start_time": f"{date.today()}T08:00:00", "distance_km": 10.0,
           "duration_s": 3600.0}
    assert weekly_load([run])[0]["km"] == 10.0
    assert weekly_load([run], units="mi")[0]["km"] == 6.2


# --- Photo storage ---

def test_set_profile_photo_stores_bytes_and_type(client):
    user = _register(client)
    assert has_profile_photo(user["id"]) is False
    set_profile_photo(user["id"], PNG_BYTES)
    assert has_profile_photo(user["id"]) is True
    data, content_type = get_profile_photo(user["id"])
    assert data == PNG_BYTES
    assert content_type == "image/png"


def test_set_profile_photo_sniffs_each_type(client):
    user = _register(client)
    for data, mime in ((JPEG_BYTES, "image/jpeg"),
                       (GIF_BYTES, "image/gif"),
                       (WEBP_BYTES, "image/webp")):
        set_profile_photo(user["id"], data)
        assert get_profile_photo(user["id"])[1] == mime


def test_set_profile_photo_rejects_non_image(client):
    user = _register(client)
    with pytest.raises(ValueError):
        set_profile_photo(user["id"], b"hello, this is not an image")
    # A declared image type does not save a non-image either.
    with pytest.raises(ValueError):
        set_profile_photo(user["id"], b"not a png at all")
    assert get_profile_photo(user["id"]) == (None, None)


def test_set_profile_photo_rejects_oversized(client):
    user = _register(client)
    big = b"\x89PNG\r\n\x1a\n" + b"x" * (2 * 1024 * 1024)
    with pytest.raises(ValueError):
        set_profile_photo(user["id"], big)
    assert get_profile_photo(user["id"]) == (None, None)


def test_clear_profile_photo(client):
    user = _register(client)
    set_profile_photo(user["id"], PNG_BYTES)
    clear_profile_photo(user["id"])
    assert has_profile_photo(user["id"]) is False
    assert get_profile_photo(user["id"]) == (None, None)


# --- Photo routes ---

def test_upload_photo_serves_back_and_shows_on_profile(client):
    user = _register(client)
    set_username(user["id"], "alan")
    r = _upload_photo(client)
    assert r.status_code == 303
    assert r.headers["location"].endswith("/settings")
    r = client.get("/settings")
    assert "Profile photo saved." in r.text
    assert 'src="/settings/photo"' in r.text
    r = client.get("/u/alan/photo")
    assert r.status_code == 200
    assert r.content == PNG_BYTES
    assert r.headers["content-type"] == "image/png"
    r = client.get("/settings/photo")
    assert r.status_code == 200
    assert r.content == PNG_BYTES
    r = client.get("/u/alan")
    assert r.status_code == 200
    assert '<img class="profile-photo" src="/u/alan/photo"' in r.text
    assert '<div class="profile-initials"' not in r.text


def test_profile_without_photo_shows_initials_not_img(client):
    user = _register(client)
    set_display_name(user["id"], "Alan Lopez")
    set_username(user["id"], "alan")
    r = client.get("/u/alan")
    assert r.status_code == 200
    assert '<img class="profile-photo"' not in r.text
    assert "/u/alan/photo" not in r.text
    assert '<div class="profile-initials"' in r.text
    assert ">AL<" in r.text
    assert client.get("/u/alan/photo").status_code == 404
    assert client.get("/settings/photo").status_code == 404


def test_upload_photo_rejects_non_image(client):
    user = _register(client)
    set_username(user["id"], "alan")
    r = client.post(
        "/settings/photo",
        files={"photo": ("note.txt", b"hello, not an image", "text/plain")},
        follow_redirects=False,
    )
    assert r.status_code == 303
    r = client.get("/settings")
    assert "not a photo" in r.text
    assert client.get("/u/alan/photo").status_code == 404


def test_upload_photo_rejects_oversized(client):
    user = _register(client)
    set_username(user["id"], "alan")
    big = b"\x89PNG\r\n\x1a\n" + b"x" * (2 * 1024 * 1024)
    r = _upload_photo(client, data=big, filename="big.png")
    assert r.status_code == 303
    r = client.get("/settings")
    assert "2 MB" in r.text
    assert client.get("/u/alan/photo").status_code == 404


def test_upload_photo_requires_login(client):
    r = _upload_photo(client)
    assert r.status_code == 303
    assert r.headers["location"].endswith("/login")


def test_upload_photo_only_touches_owner(client):
    alan = _register(client)
    set_username(alan["id"], "alan")
    bob = _register(client, email="bob@test.com")
    set_username(bob["id"], "bob")
    # Registering Bob logged Bob in; upload as Bob.
    r = _upload_photo(client)
    assert r.status_code == 303
    assert client.get("/u/bob/photo").status_code == 200
    assert client.get("/u/alan/photo").status_code == 404
    # Removing Bob's photo leaves Alan untouched (still none).
    r = client.post("/settings/photo/remove", follow_redirects=False)
    assert r.status_code == 303
    assert client.get("/u/bob/photo").status_code == 404
    assert client.get("/u/alan/photo").status_code == 404


def test_remove_photo_clears(client):
    user = _register(client)
    set_username(user["id"], "alan")
    _upload_photo(client)
    assert client.get("/u/alan/photo").status_code == 200
    r = client.post("/settings/photo/remove", follow_redirects=False)
    assert r.status_code == 303
    r = client.get("/settings")
    assert "Profile photo removed." in r.text
    assert client.get("/u/alan/photo").status_code == 404
    r = client.get("/u/alan")
    assert '<img class="profile-photo"' not in r.text
    assert '<div class="profile-initials"' in r.text


def test_remove_photo_requires_login(client):
    r = client.post("/settings/photo/remove", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"].endswith("/login")


def test_photo_route_404_unknown_user(client):
    assert client.get("/u/nope/photo").status_code == 404


# --- Units toggle ---

def test_units_default_is_km(client):
    user = _register(client)
    assert get_user_by_id(user["id"])["units"] == "km"
    _seed_run(user["id"])
    r = client.get("/")
    assert r.status_code == 200
    assert "10.0 km" in r.text
    assert "6.2 mi" not in r.text


def test_units_toggle_saves_via_settings(client):
    user = _register(client)
    r = client.post("/settings/units", data={"units": "mi"},
                    follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"].endswith("/settings")
    assert get_user_by_id(user["id"])["units"] == "mi"
    r = client.get("/settings")
    assert "Units saved - distances now show in miles." in r.text
    assert 'value="mi" selected' in r.text


def test_units_toggle_rejects_bad_value(client):
    user = _register(client)
    r = client.post("/settings/units", data={"units": "furlongs"},
                    follow_redirects=False)
    assert r.status_code == 303
    assert get_user_by_id(user["id"])["units"] == "km"
    r = client.get("/settings")
    assert "units must be" in r.text


def test_units_toggle_clears_to_km(client):
    user = _register(client)
    set_units(user["id"], "mi")
    assert get_user_by_id(user["id"])["units"] == "mi"
    client.post("/settings/units", data={"units": "  "})
    assert get_user_by_id(user["id"])["units"] == "km"


def test_units_toggle_requires_login(client):
    r = client.post("/settings/units", data={"units": "mi"},
                    follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"].endswith("/login")


def test_units_toggle_only_touches_owner(client):
    alan = _register(client)
    bob = _register(client, email="bob@test.com")
    # Registering Bob logged Bob in; log back in as Alan before saving.
    _login(client)
    client.post("/settings/units", data={"units": "mi"})
    assert get_user_by_id(alan["id"])["units"] == "mi"
    assert get_user_by_id(bob["id"])["units"] == "km"


# --- Miles rendering ---

def test_miles_dashboard_renders_miles(client):
    user = _register(client)
    set_units(user["id"], "mi")
    _seed_run(user["id"])
    r = client.get("/")
    assert r.status_code == 200
    assert "6.2 mi" in r.text
    assert "10.0 km" not in r.text


def test_miles_activities_list_and_detail(client):
    user = _register(client)
    set_units(user["id"], "mi")
    run = _seed_run(user["id"])
    r = client.get("/activities")
    assert r.status_code == 200
    assert "6.2 mi" in r.text
    assert "9:39 /mi" in r.text
    assert "10.0 km" not in r.text
    r = client.get(f"/activities/{run['id']}")
    assert r.status_code == 200
    assert "6.2 mi" in r.text
    assert "9:39 /mi" in r.text


def test_miles_profile_stats_use_owner_units(client):
    alan = _register(client)
    set_username(alan["id"], "alan")
    set_units(alan["id"], "mi")
    _seed_run(alan["id"])
    bob = _register(client, email="bob@test.com")
    set_username(bob["id"], "bob")
    _seed_run(bob["id"])
    # Bob (km) views Alan's (mi) profile: Alan's page reads in miles.
    r = client.get("/u/alan")
    assert r.status_code == 200
    assert "6.2 mi" in r.text
    assert "10.0 km" not in r.text
    # Alan (mi) views Bob's (km) profile: Bob's page reads in km.
    _login(client)
    r = client.get("/u/bob")
    assert r.status_code == 200
    assert "10.0 km" in r.text
    assert "6.2 mi" not in r.text
    # And Bob's own dashboard (km) is unaffected by Alan's toggle.
    _login(client, email="bob@test.com")
    r = client.get("/")
    assert "10.0 km" in r.text
    assert "6.2 mi" not in r.text


def test_km_profile_renders_km(client):
    user = _register(client)
    set_username(user["id"], "alan")
    _seed_run(user["id"])
    r = client.get("/u/alan")
    assert r.status_code == 200
    assert "10.0 km" in r.text
    assert "6.2 mi" not in r.text


def test_threshold_pace_saved_in_miles_round_trips(client):
    user = _register(client)
    set_units(user["id"], "mi")
    r = client.post("/threshold-pace", data={"threshold_pace": "9:39"},
                    follow_redirects=False)
    assert r.status_code == 303
    # 9:39/mi is 6:00/km stored.
    assert get_user_by_id(user["id"])["threshold_pace_s_per_km"] == pytest.approx(
        360.0, abs=0.5)
    r = client.get("/settings")
    assert "9:39 /mi" in r.text
    assert "Threshold pace (min/mi)" in r.text


def test_threshold_pace_still_km_by_default(client):
    user = _register(client)
    set_threshold_pace(user["id"], "4:30")
    assert get_user_by_id(user["id"])["threshold_pace_s_per_km"] == 270.0
    r = client.get("/settings")
    assert "4:30 /km" in r.text
