"""Tests for the Dec 11, 2026 security audit's three HIGH findings.

High 1 - cross-user upload filename collision: run files live under
uploads/<user_id>/ and filename uniqueness is per-user, so one user's
upload can never read, overwrite, or collide with another's (manual
upload and COROS import alike). Legacy flat files migrate into the
owner's folder at startup.

High 2 - Google auto-link account pre-hijacking: a Google identity
only links by email when Google reports the email verified; claiming
a never-verified account invalidates its pre-existing password, so
an attacker who registered the victim's email first is evicted.

High 3 - parser amplification: GPX/FIT parsing caps track points at
MAX_TRACK_POINTS and rejects over-cap files with a clear error; the
upload route parses once (has_gps comes from the parse).
"""

import sqlite3

import pytest
from fastapi.testclient import TestClient

import app.coros_sync as coros_sync_module
import app.db as db
import app.fit_parser as fit_parser
import app.gpx_parser as gpx_parser
import app.main as main_module
import app.parse_limits as parse_limits
import app.share_image as share_image
from app.auth import create_user, get_user_by_email, set_google_id
from app.coros_sync import _import_fit_file
from app.db import insert_activity, migrate_upload_files, set_email_verified
from app.main import app
from app.parse_limits import TooManyPointsError
from app.share_image import extract_route_points
from test_coros_sync import FIT_BYTES
from test_google_signin import _callback, _google_env, _start_google_login
from test_share_image import _gpx_text


@pytest.fixture
def client(tmp_path, monkeypatch):
    """Throwaway DB and uploads dir (main's and coros_sync's)."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    monkeypatch.setattr(main_module, "UPLOAD_DIR", uploads)
    monkeypatch.setattr(coros_sync_module, "UPLOAD_DIR", uploads)
    return TestClient(app)


def _gpx_at(base_lat):
    """A small valid GPX loop near the given latitude."""
    points = []
    for i in range(6):
        points.append((base_lat + i * 0.001, -88.25, 200,
                       f"2026-09-27T06:{i:02d}:00Z"))
    return _gpx_text(points).encode("utf-8")


def _register(email, password="password123"):
    c = TestClient(app)
    c.post("/register", data={"email": email, "password": password})
    return c, get_user_by_email(email)


def _upload(c, filename, content):
    return c.post("/upload",
                  files={"file": (filename, content, "application/gpx+xml")},
                  follow_redirects=False)


# ---------------------------------------------------------------------------
# High 1: per-user upload storage
# ---------------------------------------------------------------------------

def test_two_users_same_filename_keep_separate_rows_and_files(client):
    alice, alice_user = _register("alice@test.com")
    bob, bob_user = _register("bob@test.com")
    alice_gpx, bob_gpx = _gpx_at(41.75), _gpx_at(35.0)

    r = _upload(alice, "run.gpx", alice_gpx)
    assert r.headers["location"] == "/"
    r = _upload(bob, "run.gpx", bob_gpx)
    assert r.headers["location"] == "/"

    assert len(db.get_activities_for_user(alice_user["id"])) == 1
    assert len(db.get_activities_for_user(bob_user["id"])) == 1
    alice_file = db.upload_path(main_module.UPLOAD_DIR, alice_user["id"],
                                "run.gpx")
    bob_file = db.upload_path(main_module.UPLOAD_DIR, bob_user["id"],
                              "run.gpx")
    assert alice_file.read_bytes() == alice_gpx
    assert bob_file.read_bytes() == bob_gpx


def test_cross_user_upload_cannot_overwrite_or_read_route(client):
    """The audit's plant-and-read sequence: attacker uploads a common
    name first, victim uploads the same name second; the attacker's
    activity must still render the attacker's own route, and the
    victim's file must be untouched by anything the attacker does."""
    attacker, attacker_user = _register("attacker@test.com")
    victim, victim_user = _register("victim@test.com")
    attacker_gpx, victim_gpx = _gpx_at(41.75), _gpx_at(35.0)

    _upload(attacker, "morning-run.gpx", attacker_gpx)
    r = _upload(victim, "morning-run.gpx", victim_gpx)
    assert r.headers["location"] == "/"

    victim_file = db.upload_path(main_module.UPLOAD_DIR, victim_user["id"],
                                 "morning-run.gpx")
    assert victim_file.read_bytes() == victim_gpx

    # The attacker's stored file still holds the attacker's route -
    # the victim's upload did not land in it.
    attacker_file = db.upload_path(main_module.UPLOAD_DIR,
                                   attacker_user["id"], "morning-run.gpx")
    assert attacker_file.read_bytes() == attacker_gpx
    points = extract_route_points(attacker_file)
    assert points and abs(points[0][0] - 41.75) < 0.01

    # And the victim's detail page renders (owner path resolves).
    victim_run = db.get_activities_for_user(victim_user["id"])[0]
    r = victim.get(f"/activities/{victim_run['id']}")
    assert r.status_code == 200


def test_same_user_same_name_reupload_still_rejected_cleanly(client):
    """Dec 4 behavior preserved: re-uploading your own filename is
    rejected with a clear message; original row and file survive."""
    alice, alice_user = _register("alice@test.com")
    original = _gpx_at(41.75)
    _upload(alice, "run.gpx", original)
    r = _upload(alice, "run.gpx", _gpx_at(35.0))
    assert r.headers["location"] == "/settings"
    r = alice.get("/settings")
    assert "already uploaded" in r.text
    assert len(db.get_activities_for_user(alice_user["id"])) == 1
    stored = db.upload_path(main_module.UPLOAD_DIR, alice_user["id"],
                            "run.gpx")
    assert stored.read_bytes() == original


def test_coros_import_same_label_two_users_no_collision(client):
    """COROS filenames are predictable (coros_<labelId>.fit): two
    users importing the same label id get separate rows and files."""
    _, alice_user = _register("alice@test.com")
    _, bob_user = _register("bob@test.com")
    assert _import_fit_file(alice_user["id"], None, "coros_123.fit",
                            FIT_BYTES) == "imported"
    assert _import_fit_file(bob_user["id"], None, "coros_123.fit",
                            FIT_BYTES) == "imported"
    for user in (alice_user, bob_user):
        rows = db.get_activities_for_user(user["id"])
        assert len(rows) == 1
        stored = db.upload_path(coros_sync_module.UPLOAD_DIR, user["id"],
                                "coros_123.fit")
        assert stored.read_bytes() == FIT_BYTES
    # Same user re-importing is still a dedupe skip.
    assert _import_fit_file(alice_user["id"], None, "coros_123.fit",
                            FIT_BYTES) == "skipped"


def test_delete_one_users_activity_keeps_other_users_same_name_file(client):
    alice, alice_user = _register("alice@test.com")
    bob, bob_user = _register("bob@test.com")
    _upload(alice, "run.gpx", _gpx_at(41.75))
    _upload(bob, "run.gpx", _gpx_at(35.0))
    alice_run = db.get_activities_for_user(alice_user["id"])[0]
    alice.post(f"/activities/{alice_run['id']}/delete",
               follow_redirects=False)
    assert not db.upload_path(main_module.UPLOAD_DIR, alice_user["id"],
                              "run.gpx").exists()
    assert db.upload_path(main_module.UPLOAD_DIR, bob_user["id"],
                          "run.gpx").exists()
    assert len(db.get_activities_for_user(bob_user["id"])) == 1


def test_account_deletion_keeps_other_users_same_name_file(client):
    alice, alice_user = _register("alice@test.com")
    bob, bob_user = _register("bob@test.com")
    _upload(alice, "run.gpx", _gpx_at(41.75))
    _upload(bob, "run.gpx", _gpx_at(35.0))
    alice.post("/settings/delete-account",
               data={"password": "password123"})
    assert not db.upload_path(main_module.UPLOAD_DIR, alice_user["id"],
                              "run.gpx").exists()
    assert db.upload_path(main_module.UPLOAD_DIR, bob_user["id"],
                          "run.gpx").exists()


def test_legacy_flat_file_migrates_into_owner_folder(client):
    _, alice_user = _register("alice@test.com")
    insert_activity("legacy.gpx",
                    {"start_time": "2026-09-27T06:00:00",
                     "distance_km": 10.0, "duration_s": 3600.0,
                     "elev_gain_m": 50.0},
                    alice_user["id"])
    flat = main_module.UPLOAD_DIR / "legacy.gpx"
    flat.write_bytes(b"legacy bytes")
    migrate_upload_files(main_module.UPLOAD_DIR)
    stored = db.upload_path(main_module.UPLOAD_DIR, alice_user["id"],
                            "legacy.gpx")
    assert stored.read_bytes() == b"legacy bytes"
    assert not flat.exists()
    # Idempotent: a second run changes nothing.
    migrate_upload_files(main_module.UPLOAD_DIR)
    assert stored.read_bytes() == b"legacy bytes"


def test_legacy_migration_never_overwrites_existing_per_user_file(client):
    _, alice_user = _register("alice@test.com")
    insert_activity("run.gpx",
                    {"start_time": "2026-09-27T06:00:00",
                     "distance_km": 10.0, "duration_s": 3600.0,
                     "elev_gain_m": 50.0},
                    alice_user["id"])
    stored = db.upload_path(main_module.UPLOAD_DIR, alice_user["id"],
                            "run.gpx")
    stored.parent.mkdir(parents=True, exist_ok=True)
    stored.write_bytes(b"current bytes")
    (main_module.UPLOAD_DIR / "run.gpx").write_bytes(b"stale flat bytes")
    migrate_upload_files(main_module.UPLOAD_DIR)
    assert stored.read_bytes() == b"current bytes"


def test_activities_table_migration_replaces_global_unique(client, tmp_path):
    """A pre-fix DB (global UNIQUE(filename)) rebuilds to the per-user
    constraint with rows and migrated columns preserved."""
    db.DB_PATH = tmp_path / "old.db"
    conn = sqlite3.connect(db.DB_PATH)
    conn.execute(
        "CREATE TABLE activities ("
        "  id INTEGER PRIMARY KEY,"
        "  filename TEXT UNIQUE,"
        "  start_time TEXT, distance_km REAL, duration_s REAL,"
        "  elev_gain_m REAL, user_id INTEGER,"
        "  created_at TEXT DEFAULT CURRENT_TIMESTAMP,"
        "  ngp_s_per_km REAL)")
    conn.execute(
        "INSERT INTO activities (id, filename, start_time, distance_km,"
        " duration_s, elev_gain_m, user_id, ngp_s_per_km) VALUES"
        " (1, 'run.gpx', '2026-09-27T06:00:00', 10.0, 3600.0, 50.0, 1, 300.0),"
        " (2, 'other.gpx', '2026-09-28T06:00:00', 12.0, 4000.0, 60.0, 2, 310.0)")
    conn.commit()
    conn.close()

    db.init_db()

    rows = db.get_all_activities()
    assert len(rows) == 2
    assert {r["filename"] for r in rows} == {"run.gpx", "other.gpx"}
    parsed = {"start_time": "2026-09-29T06:00:00", "distance_km": 5.0,
              "duration_s": 1800.0, "elev_gain_m": 10.0}
    # Same filename, different user: inserts now.
    assert insert_activity("run.gpx", parsed, 2) is True
    # Same filename, same user: still ignored, and reported as such.
    assert insert_activity("run.gpx", parsed, 1) is False
    # Re-running init_db is a no-op for the constraint.
    db.init_db()
    assert len(db.get_all_activities()) == 3


# ---------------------------------------------------------------------------
# High 2: Google pre-hijacking
# ---------------------------------------------------------------------------

def test_pre_hijack_sequence_no_longer_grants_attacker_access(
        client, monkeypatch):
    """Attacker registers the victim's email unverified; the victim
    Google-signs-in with the verified email and lands in the account;
    the attacker's password must stop working."""
    _google_env(monkeypatch)
    attacker, _ = _register("victim@test.com", password="attacker-pass")

    victim = TestClient(app)
    state = _start_google_login(victim)
    r = _callback(victim, monkeypatch, state, profile={
        "sub": "google-victim", "email": "victim@test.com",
        "email_verified": True})
    assert r.headers["location"] == "/"
    assert victim.get("/").status_code == 200

    user = get_user_by_email("victim@test.com")
    assert user["google_id"] == "google-victim"
    assert user["email_verified"] == 1

    # The planted password is dead.
    fresh = TestClient(app)
    r = fresh.post("/login", data={"email": "victim@test.com",
                                   "password": "attacker-pass"})
    assert r.status_code == 400
    assert "Invalid email or password." in r.text


def test_google_unverified_email_cannot_link_or_create(client, monkeypatch):
    _google_env(monkeypatch)
    _, user = _register("alice@test.com")
    set_email_verified(user["id"])

    c = TestClient(app)
    state = _start_google_login(c)
    r = _callback(c, monkeypatch, state, profile={
        "sub": "google-x", "email": "alice@test.com",
        "email_verified": False})
    assert r.headers["location"] == "/login"
    assert get_user_by_email("alice@test.com")["google_id"] is None

    # And no account is created for an unverified claim either.
    state = _start_google_login(c)
    r = _callback(c, monkeypatch, state, profile={
        "sub": "google-y", "email": "new@test.com",
        "email_verified": False})
    assert r.headers["location"] == "/login"
    assert get_user_by_email("new@test.com") is None


def test_google_link_into_verified_account_keeps_password(
        client, monkeypatch):
    """The normal path is unchanged: verified account + verified
    Google email links, and the password keeps working."""
    _google_env(monkeypatch)
    _, user = _register("alice@test.com", password="alice-pass-1")
    set_email_verified(user["id"])

    c = TestClient(app)
    state = _start_google_login(c)
    r = _callback(c, monkeypatch, state, profile={
        "sub": "google-alice", "email": "alice@test.com",
        "email_verified": True})
    assert r.headers["location"] == "/"
    assert get_user_by_email("alice@test.com")["google_id"] == "google-alice"

    fresh = TestClient(app)
    r = fresh.post("/login", data={"email": "alice@test.com",
                                   "password": "alice-pass-1"},
                   follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/"


def test_different_linked_google_id_is_not_overwritten(client, monkeypatch):
    _google_env(monkeypatch)
    _, user = _register("alice@test.com")
    set_email_verified(user["id"])
    set_google_id(user["id"], "google-a")

    c = TestClient(app)
    state = _start_google_login(c)
    r = _callback(c, monkeypatch, state, profile={
        "sub": "google-b", "email": "alice@test.com",
        "email_verified": True})
    assert r.headers["location"] == "/login"
    assert get_user_by_email("alice@test.com")["google_id"] == "google-a"


def test_google_id_unique_index_rejects_second_account(client):
    one = create_user("one@test.com", "password123")
    two = create_user("two@test.com", "password123")
    set_google_id(one["id"], "google-shared")
    with pytest.raises(sqlite3.IntegrityError):
        set_google_id(two["id"], "google-shared")


def test_google_id_migration_clears_pre_existing_duplicates(client):
    one = create_user("one@test.com", "password123")
    two = create_user("two@test.com", "password123")
    conn = db.get_connection()
    conn.execute("DROP INDEX idx_users_google_id")
    conn.execute("UPDATE users SET google_id = 'google-dup'")
    conn.commit()
    conn.close()

    db._migrate_users_google_id_unique()

    assert get_user_by_email("one@test.com")["google_id"] == "google-dup"
    assert get_user_by_email("two@test.com")["google_id"] is None
    # Index is back: a fresh duplicate is rejected again.
    with pytest.raises(sqlite3.IntegrityError):
        set_google_id(two["id"], "google-dup")


# ---------------------------------------------------------------------------
# High 3: parser point cap
# ---------------------------------------------------------------------------

def test_over_cap_gpx_rejected_before_parsing(client, tmp_path, monkeypatch):
    monkeypatch.setattr(gpx_parser, "MAX_TRACK_POINTS", 10)
    path = tmp_path / "big.gpx"
    path.write_bytes(_gpx_at(41.75))  # 6 points: under a cap of 10
    assert gpx_parser.parse_gpx(str(path))["has_gps"] is True
    points = [(41.75 + i * 0.001, -88.25, 200,
               f"2026-09-27T06:{i:02d}:00Z") for i in range(20)]
    path.write_text(_gpx_text(points), encoding="utf-8")
    with pytest.raises(TooManyPointsError):
        gpx_parser.parse_gpx(str(path))


def test_over_cap_fit_rejected_during_parsing(client, tmp_path, monkeypatch):
    path = tmp_path / "run.fit"
    path.write_bytes(FIT_BYTES)
    parsed = fit_parser.parse_fit(str(path))
    assert parsed["distance_km"] > 0
    # Cap below the fixture's record count: rejection mid-iteration.
    monkeypatch.setattr(fit_parser, "MAX_TRACK_POINTS", 5)
    with pytest.raises(TooManyPointsError):
        fit_parser.parse_fit(str(path))


def test_cap_has_real_headroom_for_ultras():
    # 30 h at 1-second recording is ~108k points; the cap must clear
    # a 200-miler at 1 Hz (~83 h) - see app/parse_limits.py.
    assert parse_limits.MAX_TRACK_POINTS >= 300_000


def test_over_cap_upload_shows_clear_error_and_saves_nothing(
        client, monkeypatch):
    monkeypatch.setattr(gpx_parser, "MAX_TRACK_POINTS", 5)
    alice, alice_user = _register("alice@test.com")
    r = _upload(alice, "big.gpx", _gpx_at(41.75))  # 6 points > cap of 5
    assert r.headers["location"] == "/settings"
    r = alice.get("/settings")
    assert "too many GPS points" in r.text
    assert db.get_activities_for_user(alice_user["id"]) == []
    # No stored file and no temp file left behind.
    assert list(main_module.UPLOAD_DIR.iterdir()) == []


def test_normal_upload_still_parses_and_warns_only_without_gps(client):
    alice, alice_user = _register("alice@test.com")
    r = _upload(alice, "run.gpx", _gpx_at(41.75))
    assert r.headers["location"] == "/"
    rows = db.get_activities_for_user(alice_user["id"])
    assert len(rows) == 1
    assert rows[0]["distance_km"] > 0
    r = alice.get("/")
    assert "has no GPS track" not in r.text


def test_extract_route_points_caps_collection(client, tmp_path, monkeypatch):
    monkeypatch.setattr(share_image, "MAX_TRACK_POINTS", 5)
    path = tmp_path / "stored.gpx"
    path.write_bytes(_gpx_at(41.75))  # 6 points
    points = extract_route_points(path)
    assert len(points) == 5
