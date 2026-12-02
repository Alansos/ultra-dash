"""Tests for background (no-reload) saves (slice 28): every converted
form answers a fetch-style POST (X-Requested-With: XMLHttpRequest)
with JSON, and a normal POST still redirects exactly as before."""

import time
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.auth import get_user_by_email, get_user_by_id, set_units, set_username
from app.main import app
from app.weekly_email import EmailError

AJAX = {"x-requested-with": "XMLHttpRequest"}

PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
    b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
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


def _ajax(client, method, url, **kwargs):
    """A fetch-style request: same as the browser's background save."""
    headers = dict(kwargs.pop("headers", {}))
    headers.update(AJAX)
    return getattr(client, method)(url, headers=headers, **kwargs)


def _seed_run(user_id, duration_s=7200, distance_km=20.0):
    from app.db import insert_activity
    insert_activity(
        "run.gpx",
        {"start_time": "2026-09-27T06:00:00", "distance_km": distance_km,
         "duration_s": float(duration_s), "elev_gain_m": 100.0},
        user_id,
    )
    return db.get_all_activities()[0]["id"]


def _save_connection(user_id):
    db.save_coros_connection(user_id, {
        "access_token": "tok-access",
        "refresh_token": "tok-refresh",
        "expires_at": int(time.time()) + 30 * 24 * 3600,
    }, "cid-1", "http://testserver/coros/callback")


# --- Normal POSTs still redirect ---

def test_normal_post_race_date_still_redirects(client):
    _register(client)
    r = client.post("/race-date", data={"race_date": "2027-01-09"},
                    follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/race-plan"
    assert get_user_by_email("alan@test.com")["race_date"] == "2027-01-09"


def test_normal_post_display_name_still_redirects_and_shows_message(client):
    _register(client)
    r = client.post("/settings/display-name", data={"display_name": "Alan"},
                    follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/settings"
    r = client.get("/settings")
    assert "Display name saved." in r.text


# --- Background saves need a login ---

def test_ajax_race_date_requires_login(client):
    anon = TestClient(app)
    r = _ajax(anon, "post", "/race-date", data={"race_date": "2027-01-09"})
    assert r.status_code == 401
    assert r.json() == {"ok": False, "message": "Please log in again."}


def test_ajax_settings_requires_login(client):
    anon = TestClient(app)
    r = _ajax(anon, "post", "/settings/display-name",
              data={"display_name": "Alan"})
    assert r.status_code == 401
    assert r.json()["ok"] is False


def test_ajax_share_requires_login(client):
    anon = TestClient(app)
    r = _ajax(anon, "post", "/share/enable")
    assert r.status_code == 401


# --- Race date ---

def test_ajax_race_date_saves_and_returns_fresh_guidance(client):
    _register(client)
    race_day = str(date.today() + timedelta(days=10))
    r = _ajax(client, "post", "/race-date", data={"race_date": race_day})
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is True
    assert data["message"] == "Race date saved."
    assert data["race_date"] == race_day
    # The taper block is re-rendered with the NEW date, not the old one.
    assert "10 days to race day" in data["guidance_html"]
    assert "Taper progress: 52%" in data["guidance_html"]
    assert "No training logged in your build block" in data["guidance_html"]
    assert "10 days to race day" in data["race_prep_html"]
    # And the Race page itself shows the same guidance afterwards.
    r = client.get("/race-plan")
    assert "10 days to race day" in r.text
    assert f'value="{race_day}"' in r.text


def test_ajax_race_date_far_out_shows_build_message(client):
    _register(client)
    race_day = str(date.today() + timedelta(days=30))
    r = _ajax(client, "post", "/race-date", data={"race_date": race_day})
    data = r.json()
    assert data["ok"] is True
    assert "4 weeks until race day" in data["guidance_html"]
    assert "too early to taper" in data["guidance_html"]
    assert "Taper progress" not in data["guidance_html"]


def test_ajax_race_date_clear_shows_empty_state(client):
    user = _register(client)
    _ajax(client, "post", "/race-date",
          data={"race_date": str(date.today() + timedelta(days=10))})
    r = _ajax(client, "post", "/race-date", data={"race_date": ""})
    data = r.json()
    assert data["ok"] is True
    assert data["race_date"] is None
    assert "Set your next race date to see taper guidance." in data["guidance_html"]
    assert "Set your race date below." in data["race_prep_html"]
    assert get_user_by_id(user["id"])["race_date"] is None


def test_ajax_race_date_bad_date_400_and_unchanged(client):
    _register(client)
    good = str(date.today() + timedelta(days=10))
    _ajax(client, "post", "/race-date", data={"race_date": good})
    r = _ajax(client, "post", "/race-date", data={"race_date": "not-a-date"})
    assert r.status_code == 400
    assert r.json() == {"ok": False, "message": "That date isn't valid."}
    assert get_user_by_email("alan@test.com")["race_date"] == good


# --- Threshold pace ---

def test_ajax_threshold_saves_and_returns_display(client):
    _register(client)
    r = _ajax(client, "post", "/threshold-pace",
              data={"threshold_pace": "4:30"})
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is True
    assert data["message"] == "Threshold pace saved."
    assert data["threshold_pace_display"] == "4:30"
    assert "Current threshold: <strong>4:30 /km</strong>" in data["threshold_html"]
    r = client.get("/settings")
    assert "Current threshold" in r.text
    assert "4:30 /km" in r.text


def test_ajax_threshold_bad_pace_400(client):
    _register(client)
    r = _ajax(client, "post", "/threshold-pace",
              data={"threshold_pace": "abc"})
    assert r.status_code == 400
    assert r.json()["ok"] is False
    assert "bad pace" in r.json()["message"]


def test_ajax_threshold_clear(client):
    _register(client)
    _ajax(client, "post", "/threshold-pace", data={"threshold_pace": "4:30"})
    r = _ajax(client, "post", "/threshold-pace", data={"threshold_pace": ""})
    data = r.json()
    assert data["ok"] is True
    assert data["threshold_pace_display"] is None
    assert "Set your threshold pace" in data["threshold_html"]


def test_ajax_threshold_miles_converts(client):
    user = _register(client)
    set_units(user["id"], "mi")
    r = _ajax(client, "post", "/threshold-pace",
              data={"threshold_pace": "7:15"})
    data = r.json()
    assert data["ok"] is True
    assert data["threshold_pace_display"] == "7:15"
    stored = get_user_by_id(user["id"])["threshold_pace_s_per_km"]
    assert abs(stored - 270.3) < 0.5  # 7:15/mi stored as s/km


# --- Fuel targets ---

def test_ajax_fuel_targets_save(client):
    _register(client)
    r = _ajax(client, "post", "/fuel-targets",
              data={"carbs_g": "90", "sodium_mg": "500", "fluid_oz": "22"})
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is True
    assert data["message"] == "Fuel targets saved."
    assert data["targets"]["carbs_g"] == 90.0
    assert data["targets"]["sodium_mg"] == 500.0
    assert data["targets"]["fluid_ml"] == 650.6  # 22 oz in ml
    r = client.get("/settings")
    assert 'id="carbs_g" name="carbs_g" value="90"' in r.text


def test_ajax_fuel_targets_bad_input_resets_that_field(client):
    user = _register(client)
    r = _ajax(client, "post", "/fuel-targets",
              data={"carbs_g": "abc", "sodium_mg": "500", "fluid_oz": "22"})
    assert r.json()["ok"] is True
    assert r.json()["targets"]["carbs_g"] == 75.0  # default
    assert db.get_fuel_targets(user["id"])["carbs_g"] == 75.0


# --- Fuel log on the activity page ---

def test_ajax_fuel_log_saves_and_returns_fragment(client):
    user = _register(client)
    act_id = _seed_run(user["id"])
    r = _ajax(client, "post", f"/activities/{act_id}/fuel", data={
        "carbs_1": "75", "sodium_1": "450", "fluid_1": "650",
        "notes_1": "gel"})
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is True
    assert data["message"] == "Fuel log saved."
    assert "100.0% carbs" in data["fuel_html"]  # hour 1 hit the target
    assert 'name="carbs_1" value="75.0"' in data["fuel_html"]
    r = client.get(f"/activities/{act_id}")
    assert "Missed fuel hours: hours 2" in r.text  # hour 2 still empty


def test_ajax_fuel_log_all_hit(client):
    user = _register(client)
    act_id = _seed_run(user["id"])
    r = _ajax(client, "post", f"/activities/{act_id}/fuel", data={
        "carbs_1": "75", "sodium_1": "450", "fluid_1": "650",
        "carbs_2": "80", "sodium_2": "500", "fluid_2": "700"})
    assert "Every hour hit the carb target." in r.json()["fuel_html"]


def test_ajax_fuel_log_blank_deletes_row(client):
    user = _register(client)
    act_id = _seed_run(user["id"])
    _ajax(client, "post", f"/activities/{act_id}/fuel", data={
        "carbs_1": "75", "sodium_1": "450", "fluid_1": "650"})
    r = _ajax(client, "post", f"/activities/{act_id}/fuel", data={})
    data = r.json()
    assert data["ok"] is True
    assert 'name="carbs_1" value=""' in data["fuel_html"]
    assert "Missed fuel hours: hours 1-2" in data["fuel_html"]


# --- Activity notes ---

def test_ajax_notes_save(client):
    user = _register(client)
    act_id = _seed_run(user["id"])
    r = _ajax(client, "post", f"/activities/{act_id}/notes",
              data={"feel": "Hard", "notes": "Felt strong"})
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is True
    assert data["message"] == "Notes saved."
    assert data["feel"] == "Hard"
    assert data["notes"] == "Felt strong"
    r = client.get(f"/activities/{act_id}")
    assert 'value="Hard" selected' in r.text
    assert ">Felt strong</textarea>" in r.text
def test_ajax_notes_bad_feel_400(client):
    user = _register(client)
    act_id = _seed_run(user["id"])
    r = _ajax(client, "post", f"/activities/{act_id}/notes",
              data={"feel": "Brutal", "notes": ""})
    assert r.status_code == 400
    assert r.json()["ok"] is False
    assert "feel must be one of" in r.json()["message"]


# --- Follow / unfollow ---

def test_ajax_follow_and_unfollow(client):
    alan = _register(client)
    bob = _register(client, email="bob@test.com")
    set_username(bob["id"], "bob")
    # Registering bob logged us in as bob; switch back to alan.
    client.post("/login", data={"email": "alan@test.com",
                                "password": "password123"})
    r = _ajax(client, "post", "/u/bob/follow")
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is True
    assert data["following"] is True
    assert data["followers"] == 1
    assert data["following_count"] == 0
    r = client.get("/u/bob")
    assert "Following</button>" in r.text
    assert "1 follower" in r.text
    r = _ajax(client, "post", "/u/bob/unfollow")
    data = r.json()
    assert data["ok"] is True
    assert data["following"] is False
    assert data["followers"] == 0
    r = client.get("/u/bob")
    assert "Follow bob" in r.text


def test_ajax_follow_unknown_404(client):
    _register(client)
    r = _ajax(client, "post", "/u/nobody/follow")
    assert r.status_code == 404


def test_ajax_self_follow_noop(client):
    user = _register(client)
    set_username(user["id"], "alan")
    r = _ajax(client, "post", "/u/alan/follow")
    data = r.json()
    assert data["ok"] is True
    assert data["following"] is False
    assert data["followers"] == 0


# --- Share toggle ---

def test_ajax_share_enable_disable(client):
    _register(client)
    r = _ajax(client, "post", "/share/enable")
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is True
    assert data["message"] == "Sharing on."
    assert "/share/" in data["share_url"]
    assert "Copy link" in data["share_html"]
    assert "/share/disable" in data["share_html"]
    r = client.get("/settings")
    assert data["share_url"] in r.text
    token = data["share_url"].rsplit("/share/", 1)[1]
    assert client.get(f"/share/{token}").status_code == 200
    r = _ajax(client, "post", "/share/disable")
    data = r.json()
    assert data["ok"] is True
    assert data["message"] == "Sharing off."
    assert data["share_url"] is None
    assert "Enable sharing" in data["share_html"]
    r = client.get("/settings")
    assert "Enable sharing" in r.text
    assert client.get(f"/share/{token}").status_code == 404


# --- Settings ---

def test_ajax_display_name_save_and_too_long(client):
    _register(client)
    r = _ajax(client, "post", "/settings/display-name",
              data={"display_name": "Alan"})
    data = r.json()
    assert data["ok"] is True
    assert data["message"] == "Display name saved."
    assert data["display_name"] == "Alan"
    r = client.get("/settings")
    assert 'id="display-name-current">Alan</strong>' in r.text
    r = _ajax(client, "post", "/settings/display-name",
              data={"display_name": "x" * 51})
    assert r.status_code == 400
    assert "50 characters or fewer" in r.json()["message"]


def test_ajax_username_save_and_clear(client):
    _register(client)
    r = _ajax(client, "post", "/settings/username",
              data={"username": "alan"})
    data = r.json()
    assert data["ok"] is True
    assert data["username"] == "alan"
    assert data["profile_url"] == "/u/alan"
    r = client.get("/settings")
    assert 'href="/u/alan"' in r.text
    r = _ajax(client, "post", "/settings/username", data={"username": ""})
    data = r.json()
    assert data["ok"] is True
    assert data["username"] == ""
    assert data["profile_url"] is None
    r = client.get("/settings")
    assert "Set a username to get a public profile" in r.text


def test_ajax_username_bad_format_400(client):
    _register(client)
    r = _ajax(client, "post", "/settings/username",
              data={"username": "Alan!"})
    assert r.status_code == 400
    assert r.json()["ok"] is False


def test_ajax_ultrasignup_save_and_error(client):
    _register(client)
    url = "https://ultrasignup.com/results_participant.aspx?fname=Alan&lname=Lopez"
    r = _ajax(client, "post", "/settings/ultrasignup",
              data={"ultrasignup_url": url})
    assert r.json() == {"ok": True, "message": "UltraSignup link saved."}
    assert get_user_by_email("alan@test.com")["ultrasignup_url"] == url
    r = _ajax(client, "post", "/settings/ultrasignup",
              data={"ultrasignup_url": "not-a-url"})
    assert r.status_code == 400
    assert r.json()["ok"] is False


def test_ajax_age_group_save_and_error(client):
    _register(client)
    r = _ajax(client, "post", "/settings/ultrasignup-age-group",
              data={"ultrasignup_age_group": "M21"})
    assert r.json() == {"ok": True, "message": "UltraSignup age group saved."}
    r = _ajax(client, "post", "/settings/ultrasignup-age-group",
              data={"ultrasignup_age_group": "XX"})
    assert r.status_code == 400
    assert r.json()["ok"] is False


def test_ajax_units_save_and_error(client):
    _register(client)
    r = _ajax(client, "post", "/settings/units", data={"units": "mi"})
    data = r.json()
    assert data["ok"] is True
    assert data["units"] == "mi"
    assert "miles" in data["message"]
    assert get_user_by_email("alan@test.com")["units"] == "mi"
    r = _ajax(client, "post", "/settings/units", data={"units": "furlongs"})
    assert r.status_code == 400
    assert r.json()["ok"] is False


def test_ajax_photo_upload_and_remove(client):
    _register(client)
    r = _ajax(client, "post", "/settings/photo",
              files={"photo": ("pic.png", PNG_BYTES, "image/png")})
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is True
    assert data["message"] == "Profile photo saved."
    assert data["photo_url"].startswith("/settings/photo?v=")
    assert "Remove photo" in data["photo_html"]
    assert 'src="/settings/photo?v=' in data["photo_html"]
    assert client.get("/settings/photo").status_code == 200
    r = _ajax(client, "post", "/settings/photo/remove")
    data = r.json()
    assert data["ok"] is True
    assert data["message"] == "Profile photo removed."
    assert "No photo yet" in data["photo_html"]
    assert client.get("/settings/photo").status_code == 404


def test_ajax_photo_bad_file_400(client):
    _register(client)
    r = _ajax(client, "post", "/settings/photo",
              files={"photo": ("note.txt", b"hello, not an image", "text/plain")})
    assert r.status_code == 400
    assert "not a photo" in r.json()["message"]


def test_ajax_photo_no_file_400(client):
    _register(client)
    r = _ajax(client, "post", "/settings/photo", data={})
    assert r.status_code == 400
    assert r.json() == {"ok": False, "message": "Choose a photo file first."}


def test_ajax_auto_sync_no_connection_400(client):
    _register(client)
    r = _ajax(client, "post", "/settings/auto-sync",
              data={"auto_sync": "on"})
    assert r.status_code == 400
    assert r.json() == {"ok": False,
                        "message": "Connect your COROS account first."}


def test_ajax_auto_sync_toggle(client):
    user = _register(client)
    _save_connection(user["id"])
    r = _ajax(client, "post", "/settings/auto-sync",
              data={"auto_sync": "on"})
    data = r.json()
    assert data["ok"] is True
    assert "Auto-sync on" in data["message"]
    assert db.get_coros_connection(user["id"])["auto_sync_enabled"] == 1
    r = _ajax(client, "post", "/settings/auto-sync", data={})
    data = r.json()
    assert data["ok"] is True
    assert data["message"] == "Auto-sync off."
    assert db.get_coros_connection(user["id"])["auto_sync_enabled"] == 0


def test_ajax_email_opt_in(client):
    user = _register(client)
    r = _ajax(client, "post", "/settings/email-opt-in",
              data={"email_opt_in": "on"})
    assert r.json() == {"ok": True, "message": "Weekly email on.",
                        "email_opt_in": True}
    assert get_user_by_id(user["id"])["email_opt_in"] == 1
    r = _ajax(client, "post", "/settings/email-opt-in", data={})
    assert r.json() == {"ok": True, "message": "Weekly email off.",
                        "email_opt_in": False}
    assert get_user_by_id(user["id"])["email_opt_in"] == 0


def test_ajax_weekly_email_send_and_error(client, monkeypatch):
    _register(client)
    monkeypatch.setattr(
        "app.main.send_weekly_email_for_user",
        lambda user_id, force=False: ("Your week: 35.0 km", "body"))
    r = _ajax(client, "post", "/email/weekly")
    assert r.status_code == 200
    assert r.json() == {"ok": True,
                        "message": "Weekly email sent: Your week: 35.0 km"}

    def _fail(user_id, force=False):
        raise EmailError("Email is not configured (RESEND_API_KEY is missing).")

    monkeypatch.setattr("app.main.send_weekly_email_for_user", _fail)
    r = _ajax(client, "post", "/email/weekly")
    assert r.status_code == 400
    assert "RESEND_API_KEY is missing" in r.json()["message"]


def test_ajax_password_change(client):
    _register(client)
    r = _ajax(client, "post", "/settings/password", data={
        "current_password": "password123", "new_password": "newpass123",
        "confirm_password": "newpass123"})
    assert r.status_code == 200
    assert r.json() == {"ok": True, "message": "Password changed."}
    r = client.post("/login", data={"email": "alan@test.com",
                                    "password": "newpass123"},
                    follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/"


def test_ajax_password_wrong_current_400(client):
    _register(client)
    r = _ajax(client, "post", "/settings/password", data={
        "current_password": "wrong", "new_password": "newpass123",
        "confirm_password": "newpass123"})
    assert r.status_code == 400
    assert r.json() == {"ok": False,
                        "message": "Current password is incorrect."}


def test_ajax_password_mismatch_400(client):
    _register(client)
    r = _ajax(client, "post", "/settings/password", data={
        "current_password": "password123", "new_password": "newpass123",
        "confirm_password": "different"})
    assert r.status_code == 400
    assert r.json()["message"] == "New passwords do not match."


# --- Pages wire the forms for background saves ---

def test_pages_render_ajax_forms(client):
    bob = _register(client, email="bob@test.com")
    set_username(bob["id"], "bob")
    user = _register(client)  # session is alan's again
    act_id = _seed_run(user["id"])
    r = client.get("/")
    assert "data-ajax" in r.text
    assert "ajax-msg" in r.text
    assert "TsukiyoAjax" in r.text
    r = client.get("/settings")
    assert "data-ajax" in r.text
    r = client.get(f"/activities/{act_id}")
    assert "data-ajax" in r.text
    r = client.get("/u/bob")
    assert "data-ajax" in r.text