
"""SQLite storage for parsed activities. Plain sqlite3, no ORM."""

import json
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.token_crypto import TokenCryptoError, decrypt_token, encrypt_token

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "ultra.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS activities (
  id INTEGER PRIMARY KEY,
  filename TEXT,
  start_time TEXT,
  distance_km REAL,
  duration_s REAL,
  elev_gain_m REAL,
  user_id INTEGER,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(user_id, filename)
);

CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY,
  email TEXT UNIQUE NOT NULL,
  password_hash TEXT NOT NULL,
  race_date TEXT,
  share_token TEXT,
  session_version INTEGER NOT NULL DEFAULT 0,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

"""

def get_connection():
    DB_PATH.parent.mkdir(exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_connection()
    conn.executescript(SCHEMA)
    conn.commit()
    conn.close()
    _migrate_activities_user_id()
    _migrate_users_race_date()
    _migrate_users_share_token()
    _migrate_users_threshold_pace()
    _migrate_activities_ngp_rtss()
    _migrate_activities_fade_quarters()
    _migrate_activities_descent()
    _migrate_activities_day_chunks()
    _migrate_fuel_logs()
    _migrate_users_fuel_targets()
    _migrate_users_display_name()
    _migrate_activities_feel_notes()
    _migrate_activities_ai_feedback()
    _migrate_coros_connections()
    _migrate_garmin_connections()
    _migrate_coros_auto_sync()
    _migrate_sleep()
    _migrate_hrv()
    _migrate_fitness_assessment()
    _migrate_users_username()
    _migrate_follows()
    _migrate_users_email_opt_in()
    _migrate_users_weekly_email_schedule()
    _migrate_race_plans()
    _migrate_users_ultrasignup_url()
    _migrate_users_ultrasignup_age_group()
    _migrate_users_profile_photo()
    _migrate_users_units()
    _migrate_users_email_verified()
    _migrate_email_tokens()
    _migrate_users_onboarding_dismissed()
    _migrate_users_bio()
    _migrate_push_subscriptions()
    _migrate_upcoming_races()
    _migrate_events()
    _migrate_users_google_id()
    _migrate_training_plans()
    _migrate_planned_workouts()
    _migrate_planned_workouts_builder()
    _migrate_activities_filename_unique_per_user()
    _migrate_users_google_id_unique()
    _migrate_users_session_version()



def _migrate_activities_filename_unique_per_user():
    """Replace the global UNIQUE(filename) with UNIQUE(user_id, filename).

    The global constraint made the upload filename namespace shared by
    every user: a cross-user same-name upload silently dropped the new
    row while the file write overwrote the other user's stored run
    (Dec 11 security audit, High 1). Filenames are only unique within
    one user's uploads now, and files live under uploads/<user_id>/.

    SQLite cannot alter a constraint, so the table is rebuilt. The
    stored CREATE statement (which ALTER TABLE ADD COLUMN keeps
    current) is transformed in place so every migrated column and
    default survives exactly. Idempotent: a table already carrying
    the composite constraint is left alone."""
    conn = get_connection()
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' "
        "AND name = 'activities'").fetchone()
    if row is None or "UNIQUE(user_id, filename)" in row[0]:
        conn.close()
        return
    cols = [r[1] for r in
            conn.execute("PRAGMA table_info(activities)").fetchall()]
    create_sql = row[0].replace("filename TEXT UNIQUE", "filename TEXT")
    # Insert the composite constraint before the closing paren.
    create_sql = create_sql.rstrip().rstrip(";")
    assert create_sql.endswith(")"), create_sql
    create_sql = (create_sql[:-1].rstrip().rstrip(",")
                  + ",\n  UNIQUE(user_id, filename)\n)")
    create_sql = create_sql.replace(
        "CREATE TABLE activities", "CREATE TABLE activities_new", 1)
    col_list = ", ".join(cols)
    conn.execute(create_sql)
    conn.execute(
        f"INSERT INTO activities_new ({col_list}) "
        f"SELECT {col_list} FROM activities")
    conn.execute("DROP TABLE activities")
    conn.execute("ALTER TABLE activities_new RENAME TO activities")
    conn.commit()
    conn.close()


def _migrate_users_google_id_unique():
    """Add a UNIQUE index on users.google_id (partial: NULLs exempt).

    One Google identity must map to at most one account (Dec 11 audit,
    High 2). If duplicates somehow already exist, the earliest account
    keeps the link and later ones are cleared - they can re-link from
    a fresh Google sign-in, and get_user_by_google_id stops being
    ambiguous. Idempotent."""
    conn = get_connection()
    cols = [r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
    if "google_id" not in cols:
        conn.close()
        return
    conn.execute(
        "UPDATE users SET google_id = NULL WHERE google_id IS NOT NULL "
        "AND id NOT IN (SELECT MIN(id) FROM users "
        "               WHERE google_id IS NOT NULL GROUP BY google_id)")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_google_id "
        "ON users(google_id) WHERE google_id IS NOT NULL")
    conn.commit()
    conn.close()


def upload_path(upload_dir, user_id, filename):
    """Where one user's stored run file lives: uploads/<user_id>/<name>.

    Per-user namespacing is the High 1 fix: no user's upload can read,
    overwrite, or collide with another user's file, whatever name the
    file arrived with. The basename strip keeps a stored filename
    from ever escaping the user's folder."""
    return Path(upload_dir) / str(user_id) / Path(filename).name


def migrate_upload_files(upload_dir):
    """Move pre-fix flat upload files into their owner's folder.

    Before the per-user layout, every run file sat directly in
    uploads/ under its bare filename. For each activity row whose
    file is still flat and whose per-user path is free, move it.
    Idempotent and safe to run on every startup; a file already in
    place (or missing) is left alone, and an existing per-user file
    is never overwritten. Rows with no owner keep their flat file -
    no route can reach them (owner checks never match NULL)."""
    upload_dir = Path(upload_dir)
    if not upload_dir.is_dir():
        return
    conn = get_connection()
    rows = conn.execute(
        "SELECT user_id, filename FROM activities "
        "WHERE user_id IS NOT NULL AND filename IS NOT NULL").fetchall()
    conn.close()
    for user_id, filename in rows:
        flat = upload_dir / Path(filename).name
        dest = upload_path(upload_dir, user_id, filename)
        if flat.is_file() and not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            flat.replace(dest)



def _migrate_users_google_id():
    """Add the google_id column to a pre-existing users table.

    google_id is the Google subject id for the account that signed
    in with Google (NULL when the user never has). Uniqueness is
    enforced by the partial UNIQUE index added in
    _migrate_users_google_id_unique, so a pre-existing DB migrates
    without a table rebuild.
    """
    conn = get_connection()
    cols = [r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
    if "google_id" not in cols:
        conn.execute("ALTER TABLE users ADD COLUMN google_id TEXT")
        conn.commit()
    conn.close()


def _migrate_users_session_version():
    """Add the session_version column to a pre-existing users table.

    Session cookies carry the version they were issued at; bumping
    the stored version (password reset/change, Google pre-hijack
    claim) revokes every cookie issued before the bump. Existing
    rows start at 0, and pre-fix cookies (which carry no version)
    are treated as version 0, so nobody is logged out by the
    migration itself - only by a later credential change.
    Idempotent."""
    conn = get_connection()
    cols = [r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
    if "session_version" not in cols:
        conn.execute(
            "ALTER TABLE users ADD COLUMN session_version "
            "INTEGER NOT NULL DEFAULT 0")
        conn.commit()
    conn.close()


def _migrate_events():
    """Create the first-party analytics table: one row per event
    (register, login, coros_sync, upload, ai_feedback). No third
    party ever sees this table; it exists so the admin stats page
    can answer "is anyone using this?" from our own database."""
    conn = get_connection()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS events (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          user_id INTEGER NOT NULL,
          event TEXT NOT NULL,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.commit()
    conn.close()


def log_event(user_id, event):
    """Record one analytics event for a user. Never raises: analytics
    must not break the request that triggered it."""
    try:
        conn = get_connection()
        conn.execute(
            "INSERT INTO events (user_id, event) VALUES (?, ?)",
            (user_id, event),
        )
        conn.commit()
        conn.close()
    except Exception:
        pass


def get_admin_stats():
    """Counts for the admin stats page, all from our own tables.
    Logins count distinct users (a rough daily/weekly active user
    number); everything else counts rows. Windows use SQLite's
    datetime('now'), which is UTC like CURRENT_TIMESTAMP."""
    conn = get_connection()

    def one(sql, params=()):
        return conn.execute(sql, params).fetchone()[0]

    stats = {
        "total_users": one("SELECT COUNT(*) FROM users"),
        "signups_7d": one(
            "SELECT COUNT(*) FROM users"
            " WHERE created_at >= datetime('now', '-7 days')"),
        "signups_30d": one(
            "SELECT COUNT(*) FROM users"
            " WHERE created_at >= datetime('now', '-30 days')"),
        "logins_7d": one(
            "SELECT COUNT(DISTINCT user_id) FROM events"
            " WHERE event = 'login'"
            " AND created_at >= datetime('now', '-7 days')"),
        "logins_30d": one(
            "SELECT COUNT(DISTINCT user_id) FROM events"
            " WHERE event = 'login'"
            " AND created_at >= datetime('now', '-30 days')"),
        "syncs_7d": one(
            "SELECT COUNT(*) FROM events"
            " WHERE event = 'coros_sync'"
            " AND created_at >= datetime('now', '-7 days')"),
        "uploads_7d": one(
            "SELECT COUNT(*) FROM events"
            " WHERE event = 'upload'"
            " AND created_at >= datetime('now', '-7 days')"),
        "total_activities": one("SELECT COUNT(*) FROM activities"),
        "coros_connections": one(
            "SELECT COUNT(*) FROM coros_connections"),
        "garmin_connections": one(
            "SELECT COUNT(*) FROM garmin_connections"),
    }
    conn.close()
    return stats


def _migrate_users_display_name():
    """Add the display_name column to a pre-existing users table.
    NULL means "fall back to the email name" (see app.auth)."""
    conn = get_connection()
    cols = [r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
    if "display_name" not in cols:
        conn.execute("ALTER TABLE users ADD COLUMN display_name TEXT")
        conn.commit()
    conn.close()

def _migrate_users_bio():
    """Add the bio column to a pre-existing users table.
    NULL means no bio set - nothing shows on the profile."""
    conn = get_connection()
    cols = [r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
    if "bio" not in cols:
        conn.execute("ALTER TABLE users ADD COLUMN bio TEXT")
        conn.commit()
    conn.close()



def _migrate_users_ultrasignup_url():
    """Add the ultrasignup_url column to a pre-existing users table.
    NULL means no UltraSignup link set yet."""
    conn = get_connection()
    cols = [r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
    if "ultrasignup_url" not in cols:
        conn.execute("ALTER TABLE users ADD COLUMN ultrasignup_url TEXT")
        conn.commit()
    conn.close()

def _migrate_users_ultrasignup_age_group():
    """Add the ultrasignup_age_group column to a pre-existing users
    table. NULL means no age group set - the most recently active
    person with that name is used instead."""
    conn = get_connection()
    cols = [r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
    if "ultrasignup_age_group" not in cols:
        conn.execute("ALTER TABLE users ADD COLUMN ultrasignup_age_group TEXT")
        conn.commit()
    conn.close()


def _migrate_users_profile_photo():
    """Add the profile photo columns to a pre-existing users table.
    The photo lives as a BLOB in the DB (the Fly filesystem is
    ephemeral, so the DB is the durable store): photo is the image
    bytes, photo_content_type its MIME type. NULL photo means no
    photo set yet."""
    conn = get_connection()
    cols = [r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
    if "photo" not in cols:
        conn.execute("ALTER TABLE users ADD COLUMN photo BLOB")
    if "photo_content_type" not in cols:
        conn.execute("ALTER TABLE users ADD COLUMN photo_content_type TEXT")
    conn.commit()
    conn.close()


def _migrate_users_units():
    """Add the display-units column to a pre-existing users table.
    'km' (default) or 'mi'. NULL means km - the column predates this
    slice for every existing user, and km is what they already see."""
    conn = get_connection()
    cols = [r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
    if "units" not in cols:
        conn.execute(
            "ALTER TABLE users ADD COLUMN units TEXT NOT NULL DEFAULT 'km'")
        conn.commit()
    conn.close()


def _migrate_activities_ai_feedback():
    """Add the AI-feedback column to a pre-existing activities table.
    NULL means no feedback has been generated for the run yet."""
    conn = get_connection()
    cols = [r[1] for r in conn.execute("PRAGMA table_info(activities)").fetchall()]
    if "ai_feedback" not in cols:
        conn.execute("ALTER TABLE activities ADD COLUMN ai_feedback TEXT")
    conn.commit()
    conn.close()


def _migrate_activities_feel_notes():
    """Add the slice-18 feel + notes columns to a pre-existing
    activities table. NULL means "not answered yet". Notes only:
    feel never feeds load, fitness, or fatigue math."""
    conn = get_connection()
    cols = [r[1] for r in conn.execute("PRAGMA table_info(activities)").fetchall()]
    if "feel" not in cols:
        conn.execute("ALTER TABLE activities ADD COLUMN feel TEXT")
    if "notes" not in cols:
        conn.execute("ALTER TABLE activities ADD COLUMN notes TEXT")
    conn.commit()
    conn.close()


def _migrate_activities_fade_quarters():
    """Add the slice-12 night-fade columns to a pre-existing activities
    table. All nullable: runs imported before this slice (and short
    runs, and runs with no timestamps) simply show "-" for quarters."""
    conn = get_connection()
    cols = [r[1] for r in conn.execute("PRAGMA table_info(activities)").fetchall()]
    for name in ("ngp_q1_s_per_km", "ngp_q2_s_per_km", "ngp_q3_s_per_km",
                 "ngp_q4_s_per_km", "vert_q1_m", "vert_q2_m", "vert_q3_m",
                 "vert_q4_m", "ngp_first_half_s_per_km",
                 "ngp_second_half_s_per_km"):
        if name not in cols:
            conn.execute(f"ALTER TABLE activities ADD COLUMN {name} REAL")
    if "fade_start_hour" not in cols:
        conn.execute("ALTER TABLE activities ADD COLUMN fade_start_hour INTEGER")
    conn.commit()
    conn.close()

def _migrate_activities_descent():
    """Add the slice-23 descent-load columns to a pre-existing
    activities table. All nullable: runs imported before this slice
    simply show "-" for descent load."""
    conn = get_connection()
    cols = [r[1] for r in conn.execute("PRAGMA table_info(activities)").fetchall()]
    if "descent_load" not in cols:
        conn.execute("ALTER TABLE activities ADD COLUMN descent_load REAL")
    if "descent_vert_m" not in cols:
        conn.execute("ALTER TABLE activities ADD COLUMN descent_vert_m REAL")
    conn.commit()
    conn.close()



def _migrate_activities_day_chunks():
    """Add the slice-14 per-day chunks column (JSON text) to a
    pre-existing activities table. NULL for single-day runs and for
    runs imported before this slice (those get an estimated time-share
    split at display time instead)."""
    conn = get_connection()
    cols = [r[1] for r in conn.execute("PRAGMA table_info(activities)").fetchall()]
    if "day_chunks" not in cols:
        conn.execute("ALTER TABLE activities ADD COLUMN day_chunks TEXT")
    conn.commit()
    conn.close()


def _migrate_fuel_logs():
    """Create the slice-13 fuel log table (one row per hour of a run)."""
    conn = get_connection()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS fuel_logs (
          id INTEGER PRIMARY KEY,
          activity_id INTEGER NOT NULL,
          hour INTEGER NOT NULL,
          carbs_g REAL,
          sodium_mg REAL,
          fluid_ml REAL,
          notes TEXT,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP,
          UNIQUE(activity_id, hour)
        )
    """)
    conn.commit()
    conn.close()


def _migrate_upcoming_races():
    """Create the manually entered upcoming-races table (one row per
    race the user is registered for). Separate from the UltraSignup
    integration, which scrapes results - this is what the user says
    they are racing next."""
    conn = get_connection()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS upcoming_races (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          user_id INTEGER NOT NULL,
          race_name TEXT NOT NULL,
          race_date TEXT NOT NULL,
          distance_km REAL,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.commit()
    conn.close()


def add_upcoming_race(user_id, race_name, race_date, distance_km):
    """Save one upcoming race for a user. Returns the saved row."""
    conn = get_connection()
    cur = conn.execute(
        """INSERT INTO upcoming_races
           (user_id, race_name, race_date, distance_km)
           VALUES (?, ?, ?, ?)""",
        (user_id, race_name, race_date, distance_km),
    )
    race_id = cur.lastrowid
    conn.commit()
    conn.close()
    return get_upcoming_race(race_id)


def get_upcoming_race(race_id):
    """One upcoming race by id, or None."""
    conn = get_connection()
    row = conn.execute(
        "SELECT * FROM upcoming_races WHERE id = ?", (race_id,),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def list_upcoming_races(user_id):
    """A user's upcoming races, soonest first."""
    conn = get_connection()
    rows = conn.execute(
        """SELECT * FROM upcoming_races
           WHERE user_id = ? ORDER BY race_date ASC, id ASC""",
        (user_id,),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def delete_upcoming_race(user_id, race_id):
    """Remove one upcoming race. Scoped to the owner, so deleting
    someone else's race is a no-op. Returns True when a row went."""
    conn = get_connection()
    cur = conn.execute(
        "DELETE FROM upcoming_races WHERE id = ? AND user_id = ?",
        (race_id, user_id),
    )
    conn.commit()
    conn.close()
    return cur.rowcount > 0


def _migrate_training_plans():
    """Create the AI training-plan table (one active plan per user,
    latest wins). The validated plan JSON is stored whole; the
    planned_workouts table is the per-day index built from it."""
    conn = get_connection()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS training_plans (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          user_id INTEGER NOT NULL UNIQUE,
          name TEXT,
          goal_race_name TEXT,
          goal_race_date TEXT,
          goal_distance_km REAL,
          weeks INTEGER NOT NULL,
          start_date TEXT NOT NULL,
          status TEXT NOT NULL DEFAULT 'draft',
          coros_plan_id TEXT,
          plan_json TEXT,
          ai_model TEXT,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP,
          updated_at TEXT
        )
    """)
    conn.commit()
    conn.close()


def save_training_plan(user_id, plan, name=None, goal_race_name=None,
                       goal_race_date=None, goal_distance_km=None,
                       ai_model=None):
    """Save a validated plan (insert, or replace the row for this user).
    The plan dict must already have passed ai_plan.validate_plan.
    Saving a new plan resets the row to draft and clears the COROS
    plan id: the old push no longer matches the new plan. The plan's
    own weeks/start_date win over any passed values. Returns the
    saved row."""
    conn = get_connection()
    conn.execute(
        """INSERT INTO training_plans
           (user_id, name, goal_race_name, goal_race_date,
            goal_distance_km, weeks, start_date, status, plan_json,
            ai_model, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, 'draft', ?, ?, ?)
           ON CONFLICT(user_id) DO UPDATE SET
             name = excluded.name,
             goal_race_name = excluded.goal_race_name,
             goal_race_date = excluded.goal_race_date,
             goal_distance_km = excluded.goal_distance_km,
             weeks = excluded.weeks,
             start_date = excluded.start_date,
             status = 'draft',
             coros_plan_id = NULL,
             plan_json = excluded.plan_json,
             ai_model = excluded.ai_model,
             updated_at = excluded.updated_at""",
        (user_id, name or plan.get("name"), goal_race_name,
         goal_race_date, goal_distance_km, plan["weeks"],
         plan["start_date"], json.dumps(plan), ai_model,
         datetime.now(timezone.utc).isoformat()),
    )
    conn.commit()
    conn.close()
    return get_training_plan(user_id)


def get_training_plan(user_id):
    """The user's saved training plan, or None. The parsed plan dict
    is attached as row["plan"]."""
    conn = get_connection()
    row = conn.execute(
        "SELECT * FROM training_plans WHERE user_id = ?",
        (user_id,)).fetchone()
    conn.close()
    if not row:
        return None
    out = dict(row)
    out["plan"] = json.loads(out["plan_json"]) if out.get("plan_json") else None
    return out


def delete_training_plan(user_id):
    """Delete the user's plan and its workout rows. Returns True when
    a plan row went."""
    conn = get_connection()
    plan = conn.execute(
        "SELECT id FROM training_plans WHERE user_id = ?",
        (user_id,)).fetchone()
    if plan:
        conn.execute("DELETE FROM planned_workouts WHERE plan_id = ?",
                     (plan["id"],))
    cur = conn.execute("DELETE FROM training_plans WHERE user_id = ?",
                       (user_id,))
    conn.commit()
    conn.close()
    return cur.rowcount > 0


def set_training_plan_coros(plan_id, coros_plan_id):
    """Record the COROS plan id returned by createTrainingPlan."""
    conn = get_connection()
    conn.execute(
        "UPDATE training_plans SET coros_plan_id = ? WHERE id = ?",
        (coros_plan_id, plan_id),
    )
    conn.commit()
    conn.close()


def set_training_plan_status(plan_id, status):
    """Set a plan's status: draft, active, or completed."""
    if status not in ("draft", "active", "completed"):
        raise ValueError(f"unknown plan status: {status}")
    conn = get_connection()
    conn.execute(
        "UPDATE training_plans SET status = ? WHERE id = ?",
        (status, plan_id),
    )
    conn.commit()
    conn.close()


def _migrate_planned_workouts():
    """Create the per-day plan index: one row per day of the saved
    plan, including rest days (so the calendar shows them). The rows
    are also the COROS push ledger: coros_workout_id and
    coros_scheduled say what actually landed on the watch."""
    conn = get_connection()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS planned_workouts (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          plan_id INTEGER,
          user_id INTEGER NOT NULL,
          date TEXT NOT NULL,
          name TEXT,
          description TEXT,
          sport TEXT NOT NULL DEFAULT 'run',
          kind TEXT NOT NULL DEFAULT 'easy',
          duration_min INTEGER,
          distance_km REAL,
          steps_json TEXT,
          coros_workout_id TEXT,
          coros_library_workout_id TEXT,
          coros_scheduled_id TEXT,
          coros_scheduled INTEGER NOT NULL DEFAULT 0,
          coros_pushed_at TEXT,
          status TEXT NOT NULL DEFAULT 'planned',
          created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.commit()
    conn.close()


def _migrate_planned_workouts_builder():
    """Let planned_workouts also hold standalone builder workouts.

    Slice A made plan_id NOT NULL because every row came from a plan.
    A workout built by hand has no plan, so plan_id becomes nullable
    (NULL = built in the workout builder). The builder also needs the
    description shown in COROS and both COROS ids: the library id
    (so a retry never creates a second library copy) and the
    scheduled copy's idInPlan. coros_workout_id stays as the Slice A
    ledger field and mirrors whichever id proves the push landed.

    SQLite cannot drop a NOT NULL constraint, so the table is rebuilt
    from its stored CREATE statement, preserving every column."""
    conn = get_connection()
    cols = [r[1] for r in
            conn.execute("PRAGMA table_info(planned_workouts)").fetchall()]
    for name in ("description", "coros_library_workout_id",
                 "coros_scheduled_id", "coros_pushed_at"):
        if name not in cols:
            conn.execute(
                f"ALTER TABLE planned_workouts ADD COLUMN {name} TEXT")
    conn.commit()
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' "
        "AND name = 'planned_workouts'").fetchone()
    if row is None or "plan_id INTEGER NOT NULL" not in row[0]:
        conn.close()
        return
    cols = [r[1] for r in
            conn.execute("PRAGMA table_info(planned_workouts)").fetchall()]
    create_sql = row[0].replace("plan_id INTEGER NOT NULL",
                                "plan_id INTEGER", 1)
    create_sql = create_sql.replace(
        "CREATE TABLE planned_workouts",
        "CREATE TABLE planned_workouts_new", 1)
    col_list = ", ".join(cols)
    conn.execute(create_sql)
    conn.execute(
        f"INSERT INTO planned_workouts_new ({col_list}) "
        f"SELECT {col_list} FROM planned_workouts")
    conn.execute("DROP TABLE planned_workouts")
    conn.execute(
        "ALTER TABLE planned_workouts_new RENAME TO planned_workouts")
    conn.commit()
    conn.close()


def _planned_workout_row(row):
    """One planned_workouts row as a dict with parsed steps."""
    if row is None:
        return None
    out = dict(row)
    out["steps"] = (json.loads(out["steps_json"])
                    if out.get("steps_json") else [])
    return out


def save_planned_workouts(plan_id, user_id, days):
    """Replace a plan's workout rows with the days of a validated plan.
    days is the plan's "days" list. Returns the saved rows."""
    conn = get_connection()
    conn.execute("DELETE FROM planned_workouts WHERE plan_id = ?",
                 (plan_id,))
    for day in days:
        conn.execute(
            """INSERT INTO planned_workouts
               (plan_id, user_id, date, name, sport, kind,
                duration_min, distance_km, steps_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (plan_id, user_id, day["date"], day.get("name"),
             day.get("sport", "run"), day.get("kind", "easy"),
             day.get("duration_min"), day.get("distance_km"),
             json.dumps(day.get("steps") or [])),
        )
    conn.commit()
    conn.close()
    return list_planned_workouts(user_id)


def list_planned_workouts(user_id, start_date=None, end_date=None):
    """A user's planned workouts, earliest first, optionally within
    a date range. Each row carries its parsed step list as
    row["steps"]."""
    conn = get_connection()
    sql = "SELECT * FROM planned_workouts WHERE user_id = ?"
    params = [user_id]
    if start_date:
        sql += " AND date >= ?"
        params.append(start_date)
    if end_date:
        sql += " AND date <= ?"
        params.append(end_date)
    sql += " ORDER BY date ASC, id ASC"
    rows = conn.execute(sql, params).fetchall()
    conn.close()
    return [_planned_workout_row(r) for r in rows]


def get_planned_workout(workout_id):
    """One planned workout by id, or None. Steps parsed as row["steps"]."""
    conn = get_connection()
    row = conn.execute(
        "SELECT * FROM planned_workouts WHERE id = ?", (workout_id,),
    ).fetchone()
    conn.close()
    return _planned_workout_row(row)


def set_planned_workout_coros(user_id, workout_id, coros_workout_id,
                              scheduled=True):
    """Record a COROS workout id for a planned workout, and whether it
    is scheduled on the COROS calendar. Owner-scoped: returns False
    when the workout is not this user's."""
    conn = get_connection()
    cur = conn.execute(
        """UPDATE planned_workouts
           SET coros_workout_id = ?, coros_scheduled = ?
           WHERE id = ? AND user_id = ?""",
        (coros_workout_id, 1 if scheduled else 0, workout_id, user_id),
    )
    conn.commit()
    conn.close()
    return cur.rowcount > 0


def set_planned_workout_status(user_id, workout_id, status):
    """Mark a planned workout planned, done, or skipped. Owner-scoped:
    returns False when the workout is not this user's."""
    if status not in ("planned", "done", "skipped"):
        raise ValueError(f"unknown workout status: {status}")
    conn = get_connection()
    cur = conn.execute(
        """UPDATE planned_workouts SET status = ?
           WHERE id = ? AND user_id = ?""",
        (status, workout_id, user_id),
    )
    conn.commit()
    conn.close()
    return cur.rowcount > 0


def list_plan_days(user_id, plan_id):
    """One plan's workout rows, earliest first. Owner-scoped: another
    user's plan id returns nothing. Steps parsed as row["steps"]."""
    conn = get_connection()
    rows = conn.execute(
        """SELECT * FROM planned_workouts
           WHERE user_id = ? AND plan_id = ?
           ORDER BY date ASC, id ASC""",
        (user_id, plan_id)).fetchall()
    conn.close()
    return [_planned_workout_row(r) for r in rows]


def set_plan_day_coros_library(user_id, workout_id,
                               coros_library_workout_id):
    """Record the COROS library id for a plan day, as soon as
    createSingleWorkout succeeds and before scheduling, so a retry
    reuses the same library copy. Owner-scoped, plan rows only;
    returns False for another user's day or a builder workout."""
    conn = get_connection()
    cur = conn.execute(
        """UPDATE planned_workouts
           SET coros_library_workout_id = ?
           WHERE id = ? AND user_id = ? AND plan_id IS NOT NULL""",
        (coros_library_workout_id, workout_id, user_id),
    )
    conn.commit()
    conn.close()
    return cur.rowcount > 0


def set_plan_day_scheduled(user_id, workout_id,
                           coros_library_workout_id=None,
                           coros_scheduled_id=None):
    """Mark a plan day scheduled on COROS. The plan date never moves:
    a plan day pushes on its own date or not at all. Owner-scoped,
    plan rows only; returns False for another user's day."""
    ledger_id = coros_scheduled_id or coros_library_workout_id
    conn = get_connection()
    cur = conn.execute(
        """UPDATE planned_workouts
           SET coros_workout_id = ?,
               coros_library_workout_id = COALESCE(?, coros_library_workout_id),
               coros_scheduled_id = ?, coros_scheduled = 1,
               coros_pushed_at = ?
           WHERE id = ? AND user_id = ? AND plan_id IS NOT NULL""",
        (ledger_id, coros_library_workout_id, coros_scheduled_id,
         datetime.now(timezone.utc).isoformat(), workout_id, user_id),
    )
    conn.commit()
    conn.close()
    return cur.rowcount > 0


def create_saved_workout(user_id, name, description, sport, kind,
                         workout_date, duration_min, distance_km, steps):
    """Save one standalone builder workout (plan_id NULL).

    The row is both the saved workout and its COROS push ledger: the
    coros_* columns start empty and fill in as the push progresses, so
    a failed push leaves the workout saved and retryable. Returns the
    saved row."""
    conn = get_connection()
    cur = conn.execute(
        """INSERT INTO planned_workouts
           (plan_id, user_id, date, name, description, sport, kind,
            duration_min, distance_km, steps_json)
           VALUES (NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (user_id, workout_date, name, description, sport, kind,
         duration_min, distance_km, json.dumps(steps or [])),
    )
    workout_id = cur.lastrowid
    conn.commit()
    conn.close()
    return get_saved_workout(user_id, workout_id)


def get_saved_workout(user_id, workout_id):
    """One standalone builder workout, owner-scoped, or None."""
    conn = get_connection()
    row = conn.execute(
        """SELECT * FROM planned_workouts
           WHERE id = ? AND user_id = ? AND plan_id IS NULL""",
        (workout_id, user_id),
    ).fetchone()
    conn.close()
    return _planned_workout_row(row)


def list_saved_workouts(user_id):
    """A user's standalone builder workouts, newest first."""
    conn = get_connection()
    rows = conn.execute(
        """SELECT * FROM planned_workouts
           WHERE user_id = ? AND plan_id IS NULL
           ORDER BY id DESC""",
        (user_id,),
    ).fetchall()
    conn.close()
    return [_planned_workout_row(r) for r in rows]


def set_saved_workout_coros_library(user_id, workout_id,
                                    coros_library_workout_id):
    """Record the COROS library id for a builder workout.

    Written as soon as createSingleWorkout succeeds, before the
    schedule call, so a retry after a schedule failure reuses the
    same library workout instead of creating a second copy.
    Owner-scoped; returns False for another user's workout."""
    conn = get_connection()
    cur = conn.execute(
        """UPDATE planned_workouts
           SET coros_library_workout_id = ?
           WHERE id = ? AND user_id = ? AND plan_id IS NULL""",
        (coros_library_workout_id, workout_id, user_id),
    )
    conn.commit()
    conn.close()
    return cur.rowcount > 0


def set_saved_workout_scheduled(user_id, workout_id, workout_date,
                                coros_library_workout_id=None,
                                coros_scheduled_id=None):
    """Mark a builder workout scheduled on COROS for a date.

    coros_workout_id (the Slice A ledger field) mirrors the scheduled
    copy's id when COROS reported one, else the library id. The date
    becomes the pushed date, so the ledger always says what landed
    where. Owner-scoped; returns False for another user's workout."""
    ledger_id = coros_scheduled_id or coros_library_workout_id
    conn = get_connection()
    cur = conn.execute(
        """UPDATE planned_workouts
           SET date = ?, coros_workout_id = ?,
               coros_library_workout_id = COALESCE(?, coros_library_workout_id),
               coros_scheduled_id = ?, coros_scheduled = 1,
               coros_pushed_at = ?
           WHERE id = ? AND user_id = ? AND plan_id IS NULL""",
        (workout_date, ledger_id, coros_library_workout_id,
         coros_scheduled_id,
         datetime.now(timezone.utc).isoformat(), workout_id, user_id),
    )
    conn.commit()
    conn.close()
    return cur.rowcount > 0


def _migrate_users_fuel_targets():
    """Add the per-hour fuel target columns to a pre-existing users
    table. NULL means "use Andrew's defaults" (see app.metrics)."""
    conn = get_connection()
    cols = [r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
    for name in ("fuel_carbs_g_per_h", "fuel_sodium_mg_per_h",
                 "fuel_fluid_ml_per_h"):
        if name not in cols:
            conn.execute(f"ALTER TABLE users ADD COLUMN {name} REAL")
    conn.commit()
    conn.close()

def _migrate_coros_connections():
    """Create the COROS link table (one row per user).

    NOTE: tokens are Fernet-encrypted at rest (see
    app/token_crypto.py) - the values in this table are ciphertext,
    and only decrypt with TOKEN_ENCRYPTION_KEY.
    """
    conn = get_connection()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS coros_connections (
          user_id INTEGER PRIMARY KEY,
          access_token TEXT NOT NULL,
          refresh_token TEXT,
          expires_at INTEGER,
          client_id TEXT,
          redirect_uri TEXT,
          last_synced_at TEXT,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP,
          updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.commit()
    conn.close()


def get_coros_connection(user_id):
    """The user's stored COROS tokens, or None when not connected.
    Tokens are decrypted on read. A stored Fernet token with no (or
    a wrong) key reads as "not connected" - the tokens stay stored,
    nothing is lost, and the user can reconnect once the key is set.
    Plaintext legacy tokens read back unchanged."""
    conn = get_connection()
    row = conn.execute(
        "SELECT * FROM coros_connections WHERE user_id = ?", (user_id,)
    ).fetchone()
    conn.close()
    if row is None:
        return None
    data = dict(row)
    try:
        data["access_token"] = decrypt_token(data.get("access_token"))
        data["refresh_token"] = decrypt_token(data.get("refresh_token"))
    except TokenCryptoError:
        return None
    return data


def save_coros_connection(user_id, tokens, client_id, redirect_uri):
    """Insert or replace the user's COROS tokens (e.g. after a refresh,
    which rotates the refresh token). Tokens are encrypted before
    they are stored; without TOKEN_ENCRYPTION_KEY this raises
    TokenCryptoError (a plain error) instead of saving plaintext."""
    conn = get_connection()
    conn.execute(
        """INSERT INTO coros_connections
           (user_id, access_token, refresh_token, expires_at, client_id,
            redirect_uri, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
           ON CONFLICT(user_id) DO UPDATE SET
             access_token = excluded.access_token,
             refresh_token = excluded.refresh_token,
             expires_at = excluded.expires_at,
             client_id = excluded.client_id,
             redirect_uri = excluded.redirect_uri,
             updated_at = CURRENT_TIMESTAMP""",
        (user_id, encrypt_token(tokens["access_token"]),
         encrypt_token(tokens.get("refresh_token")),
         tokens.get("expires_at"), client_id, redirect_uri),
    )
    conn.commit()
    conn.close()


def delete_coros_connection(user_id):
    conn = get_connection()
    conn.execute("DELETE FROM coros_connections WHERE user_id = ?", (user_id,))
    conn.commit()
    conn.close()


def _migrate_garmin_connections():
    """Create the Garmin link table (one row per user).

    NOTE: tokens are Fernet-encrypted at rest (see
    app/token_crypto.py), like the COROS tokens in coros_connections.
    The values in this table are ciphertext, and only decrypt with
    TOKEN_ENCRYPTION_KEY.

    OAuth 2.0 shape (2026-12-10, replacing the OAuth 1.0a
    access_token_secret): access_token + refresh_token + expires_at
    (unix time the access token stops being usable). Tables created
    before that still carry the old access_token_secret column; it
    is ignored on read and never written again.
    """
    conn = get_connection()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS garmin_connections (
          user_id INTEGER PRIMARY KEY,
          access_token TEXT NOT NULL,
          refresh_token TEXT,
          expires_at INTEGER,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP,
          updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)
    cols = [r[1] for r in conn.execute(
        "PRAGMA table_info(garmin_connections)").fetchall()]
    if "refresh_token" not in cols:
        conn.execute("ALTER TABLE garmin_connections ADD COLUMN refresh_token TEXT")
    if "expires_at" not in cols:
        conn.execute("ALTER TABLE garmin_connections ADD COLUMN expires_at INTEGER")
    if "garmin_user_id" not in cols:
        # Activity File pings identify the user only by Garmin's
        # userId; stored at connect time to map pings to accounts.
        conn.execute(
            "ALTER TABLE garmin_connections ADD COLUMN garmin_user_id TEXT")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_garmin_user_id "
        "ON garmin_connections(garmin_user_id) "
        "WHERE garmin_user_id IS NOT NULL")
    conn.commit()
    conn.close()


def get_garmin_connection(user_id):
    """The user's stored Garmin tokens, or None when not connected.
    Tokens are decrypted on read; a stored Fernet token with no (or
    a wrong) key reads as "not connected", same as COROS. Plaintext
    legacy tokens read back unchanged. Rows saved by the old OAuth
    1.0a flow have no refresh token or expiry and read back with
    both as None."""
    conn = get_connection()
    row = conn.execute(
        "SELECT * FROM garmin_connections WHERE user_id = ?", (user_id,)
    ).fetchone()
    conn.close()
    if row is None:
        return None
    data = dict(row)
    try:
        access_token = decrypt_token(data.get("access_token"))
        refresh_token = decrypt_token(data.get("refresh_token"))
    except TokenCryptoError:
        return None
    return {
        "user_id": data["user_id"],
        "access_token": access_token,
        "refresh_token": refresh_token,
        "expires_at": data.get("expires_at"),
        "garmin_user_id": data.get("garmin_user_id"),
        "created_at": data.get("created_at"),
        "updated_at": data.get("updated_at"),
    }


def save_garmin_connection(user_id, access_token, refresh_token=None,
                           expires_at=None, garmin_user_id=None):
    """Insert or replace the user's Garmin access token + refresh
    token + expiry. Both tokens are encrypted before they are
    stored; without TOKEN_ENCRYPTION_KEY this raises TokenCryptoError
    (a plain error) instead of saving plaintext."""
    conn = get_connection()
    conn.execute(
        """INSERT INTO garmin_connections
           (user_id, access_token, refresh_token, expires_at,
            garmin_user_id, updated_at)
           VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
           ON CONFLICT(user_id) DO UPDATE SET
             access_token = excluded.access_token,
             refresh_token = excluded.refresh_token,
             expires_at = excluded.expires_at,
             garmin_user_id = COALESCE(excluded.garmin_user_id,
                                       garmin_connections.garmin_user_id),
             updated_at = CURRENT_TIMESTAMP""",
        (user_id, encrypt_token(access_token),
         encrypt_token(refresh_token), expires_at, garmin_user_id),
    )
    conn.commit()
    conn.close()


def get_garmin_connection_by_garmin_user_id(garmin_user_id):
    """The connection row for a Garmin userId from a ping, or None."""
    if not garmin_user_id:
        return None
    conn = get_connection()
    row = conn.execute(
        "SELECT user_id FROM garmin_connections WHERE garmin_user_id = ?",
        (garmin_user_id,)).fetchone()
    conn.close()
    if row is None:
        return None
    return get_garmin_connection(row[0])


def delete_garmin_connection(user_id):
    conn = get_connection()
    conn.execute("DELETE FROM garmin_connections WHERE user_id = ?", (user_id,))
    conn.commit()
    conn.close()


def _migrate_coros_auto_sync():
    """Add the auto-sync columns to coros_connections. auto_sync_enabled
    is 1 (on) by default: the point of auto-sync is not having to press
    Sync now, and the daily COROS cap plus the skip-if-recently-synced
    rule make that safe. last_auto_sync_at stamps every attempt (so a
    failed run never causes a retry storm); last_auto_sync_error holds
    the first error of the last attempt, or NULL when it was clean."""
    conn = get_connection()
    cols = [r[1] for r in conn.execute("PRAGMA table_info(coros_connections)").fetchall()]
    for name, ddl in (
        ("auto_sync_enabled", "ALTER TABLE coros_connections ADD COLUMN auto_sync_enabled INTEGER NOT NULL DEFAULT 1"),
        ("last_auto_sync_at", "ALTER TABLE coros_connections ADD COLUMN last_auto_sync_at TEXT"),
        ("last_auto_sync_error", "ALTER TABLE coros_connections ADD COLUMN last_auto_sync_error TEXT"),
    ):
        if name not in cols:
            conn.execute(ddl)
    conn.commit()
    conn.close()


def list_coros_connections():
    """All COROS connections (one row per connected user)."""
    conn = get_connection()
    rows = conn.execute("SELECT * FROM coros_connections ORDER BY user_id").fetchall()
    conn.close()
    return [dict(row) for row in rows]


def set_coros_auto_sync_enabled(user_id, enabled):
    """Turn hourly auto-sync on (True) or off (False) for one user."""
    conn = get_connection()
    conn.execute(
        "UPDATE coros_connections SET auto_sync_enabled = ?, updated_at = CURRENT_TIMESTAMP WHERE user_id = ?",
        (1 if enabled else 0, user_id),
    )
    conn.commit()
    conn.close()


def record_auto_sync_attempt(user_id, when_iso, error):
    """Stamp an auto-sync attempt: when it ran + the first error (None
    when the run was clean). Called at the START of the attempt too,
    so even a crashed run counts as attempted and cannot retry-storm."""
    conn = get_connection()
    conn.execute(
        "UPDATE coros_connections SET last_auto_sync_at = ?, last_auto_sync_error = ?, updated_at = CURRENT_TIMESTAMP WHERE user_id = ?",
        (when_iso, error, user_id),
    )
    conn.commit()
    conn.close()


def set_coros_last_synced(user_id, when_iso):
    conn = get_connection()
    conn.execute(
        "UPDATE coros_connections SET last_synced_at = ?, updated_at = CURRENT_TIMESTAMP WHERE user_id = ?",
        (when_iso, user_id),
    )
    conn.commit()
    conn.close()


def _migrate_sleep():
    """Create the per-day sleep table (one row per user per night)."""
    conn = get_connection()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS sleep (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          user_id INTEGER NOT NULL,
          date TEXT NOT NULL,
          total_minutes INTEGER,
          deep_minutes INTEGER,
          light_minutes INTEGER,
          rem_minutes INTEGER,
          awake_minutes INTEGER,
          avg_hr INTEGER,
          score INTEGER,
          UNIQUE(user_id, date)
        )
    """)
    conn.commit()
    conn.close()


def upsert_sleep(user_id, nights):
    """Save sleep nights (insert, or replace the row for that date)."""
    conn = get_connection()
    for night in nights:
        conn.execute(
            """INSERT INTO sleep
               (user_id, date, total_minutes, deep_minutes, light_minutes,
                rem_minutes, awake_minutes, avg_hr, score)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(user_id, date) DO UPDATE SET
                 total_minutes = excluded.total_minutes,
                 deep_minutes = excluded.deep_minutes,
                 light_minutes = excluded.light_minutes,
                 rem_minutes = excluded.rem_minutes,
                 awake_minutes = excluded.awake_minutes,
                 avg_hr = excluded.avg_hr,
                 score = excluded.score""",
            (user_id, night["date"], night.get("total_minutes"),
             night.get("deep_minutes"), night.get("light_minutes"),
             night.get("rem_minutes"), night.get("awake_minutes"),
             night.get("avg_hr"), night.get("score")),
        )
    conn.commit()
    conn.close()


def get_sleep_for_user(user_id, days=30):
    """Sleep rows for a user, oldest first (latest `days` nights)."""
    conn = get_connection()
    rows = conn.execute(
        "SELECT * FROM sleep WHERE user_id = ? ORDER BY date DESC LIMIT ?",
        (user_id, days),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows][::-1]


def get_latest_sleep(user_id):
    """The user's most recent sleep night, or None."""
    rows = get_sleep_for_user(user_id, days=1)
    return rows[-1] if rows else None


def _migrate_hrv():
    """Create the per-night HRV table (one row per user per night).

    HRV comes from COROS's querySleepHrv tool (nightly average HRV
    in ms, the normal range, and COROS's evaluation), pulled by the
    sync alongside sleep. It is a watch measurement, stored as
    returned - never computed or fabricated here.
    """
    conn = get_connection()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS hrv (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          user_id INTEGER NOT NULL,
          date TEXT NOT NULL,
          hrv_ms INTEGER,
          baseline_ms INTEGER,
          range_low_ms INTEGER,
          range_high_ms INTEGER,
          evaluation TEXT,
          UNIQUE(user_id, date)
        )
    """)
    conn.commit()
    conn.close()


def upsert_hrv(user_id, rows):
    """Save HRV nights (insert, or replace the row for that date)."""
    conn = get_connection()
    for row in rows:
        conn.execute(
            """INSERT INTO hrv
               (user_id, date, hrv_ms, baseline_ms, range_low_ms,
                range_high_ms, evaluation)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(user_id, date) DO UPDATE SET
                 hrv_ms = excluded.hrv_ms,
                 baseline_ms = excluded.baseline_ms,
                 range_low_ms = excluded.range_low_ms,
                 range_high_ms = excluded.range_high_ms,
                 evaluation = excluded.evaluation""",
            (user_id, row["date"], row.get("hrv_ms"),
             row.get("baseline_ms"), row.get("range_low_ms"),
             row.get("range_high_ms"), row.get("evaluation")),
        )
    conn.commit()
    conn.close()


def get_hrv_for_user(user_id, days=30):
    """HRV rows for a user, oldest first (latest `days` nights)."""
    conn = get_connection()
    rows = conn.execute(
        "SELECT * FROM hrv WHERE user_id = ? ORDER BY date DESC LIMIT ?",
        (user_id, days),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows][::-1]


def _migrate_fitness_assessment():
    """Create the per-user fitness assessment table (one row per user,
    replaced on every COROS sync)."""
    conn = get_connection()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS fitness_assessment (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          user_id INTEGER NOT NULL UNIQUE,
          vo2max INTEGER,
          running_level INTEGER,
          threshold_pace_s_per_km INTEGER,
          pred_5k_s INTEGER,
          pred_10k_s INTEGER,
          pred_half_s INTEGER,
          pred_marathon_s INTEGER,
          pred_50k_s INTEGER,
          pred_50k_based_on TEXT,
          updated_at TEXT
        )
    """)
    conn.commit()
    conn.close()


def upsert_fitness_assessment(user_id, fitness, pred_50k=None):
    """Save a fitness assessment (insert, or replace the user's row).
    fitness is the parse_fitness_assessment shape; pred_50k is the
    predict_50k result (or None when no prediction exists)."""
    predictions = (fitness or {}).get("predictions") or {}
    conn = get_connection()
    conn.execute(
        """INSERT INTO fitness_assessment
           (user_id, vo2max, running_level, threshold_pace_s_per_km,
            pred_5k_s, pred_10k_s, pred_half_s, pred_marathon_s,
            pred_50k_s, pred_50k_based_on, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(user_id) DO UPDATE SET
             vo2max = excluded.vo2max,
             running_level = excluded.running_level,
             threshold_pace_s_per_km = excluded.threshold_pace_s_per_km,
             pred_5k_s = excluded.pred_5k_s,
             pred_10k_s = excluded.pred_10k_s,
             pred_half_s = excluded.pred_half_s,
             pred_marathon_s = excluded.pred_marathon_s,
             pred_50k_s = excluded.pred_50k_s,
             pred_50k_based_on = excluded.pred_50k_based_on,
             updated_at = excluded.updated_at""",
        (user_id, (fitness or {}).get("vo2max"),
         (fitness or {}).get("running_level"),
         (fitness or {}).get("threshold_pace_s_per_km"),
         predictions.get("5k"), predictions.get("10k"),
         predictions.get("half"), predictions.get("marathon"),
         (pred_50k or {}).get("seconds"),
         (pred_50k or {}).get("based_on"),
         datetime.now(timezone.utc).isoformat()),
    )
    conn.commit()
    conn.close()


def get_fitness_assessment(user_id):
    """The user's stored fitness assessment row, or None."""
    conn = get_connection()
    row = conn.execute(
        "SELECT * FROM fitness_assessment WHERE user_id = ?",
        (user_id,)).fetchone()
    conn.close()
    return dict(row) if row else None



def _migrate_users_username():
    """Add the username column to a pre-existing users table.
    NULL means "no public profile" (see slice 21)."""
    conn = get_connection()
    cols = [r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
    if "username" not in cols:
        conn.execute("ALTER TABLE users ADD COLUMN username TEXT")
        conn.commit()
    conn.close()


def _migrate_follows():
    """Create the follows table (one row per follower -> followed pair)."""
    conn = get_connection()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS follows (
          follower_id INTEGER NOT NULL,
          followed_id INTEGER NOT NULL,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP,
          UNIQUE(follower_id, followed_id)
        )
    """)
    conn.commit()
    conn.close()


def follow_user(follower_id, followed_id):
    """Follow someone. Returns True when a new follow was created,
    False when it already existed."""
    conn = get_connection()
    cur = conn.execute(
        "INSERT OR IGNORE INTO follows (follower_id, followed_id) VALUES (?, ?)",
        (follower_id, followed_id),
    )
    conn.commit()
    conn.close()
    return cur.rowcount == 1


def unfollow_user(follower_id, followed_id):
    """Unfollow someone. Returns True when a follow was removed."""
    conn = get_connection()
    cur = conn.execute(
        "DELETE FROM follows WHERE follower_id = ? AND followed_id = ?",
        (follower_id, followed_id),
    )
    conn.commit()
    conn.close()
    return cur.rowcount == 1


def is_following(follower_id, followed_id):
    """Whether follower_id follows followed_id."""
    conn = get_connection()
    row = conn.execute(
        "SELECT 1 FROM follows WHERE follower_id = ? AND followed_id = ?",
        (follower_id, followed_id),
    ).fetchone()
    conn.close()
    return row is not None


def follower_count(user_id):
    """How many users follow this user."""
    conn = get_connection()
    row = conn.execute(
        "SELECT COUNT(*) FROM follows WHERE followed_id = ?",
        (user_id,),
    ).fetchone()
    conn.close()
    return row[0]


def following_count(user_id):
    """How many users this user follows."""
    conn = get_connection()
    row = conn.execute(
        "SELECT COUNT(*) FROM follows WHERE follower_id = ?",
        (user_id,),
    ).fetchone()
    conn.close()
    return row[0]


def get_following(user_id):
    """The users this user follows, as [{id, display_name, username,
    has_photo}] - has_photo is True when the user has a profile photo."""
    conn = get_connection()
    rows = conn.execute(
        """SELECT u.id, u.display_name, u.username, (u.photo IS NOT NULL) AS has_photo FROM users u
           JOIN follows f ON f.followed_id = u.id
           WHERE f.follower_id = ? ORDER BY u.username""",
        (user_id,),
    ).fetchall()
    conn.close()
    return [{**dict(r), "has_photo": bool(r["has_photo"])} for r in rows]

def get_followers(user_id):
    """The users who follow this user, as [{id, display_name, username,
    has_photo}] - has_photo is True when the user has a profile photo."""
    conn = get_connection()
    rows = conn.execute(
        """SELECT u.id, u.display_name, u.username, (u.photo IS NOT NULL) AS has_photo FROM users u
           JOIN follows f ON f.follower_id = u.id
           WHERE f.followed_id = ? ORDER BY u.username""",
        (user_id,),
    ).fetchall()
    conn.close()
    return [{**dict(r), "has_photo": bool(r["has_photo"])} for r in rows]



def _migrate_push_subscriptions():
    """Web Push subscriptions, one row per user per device/browser.
    endpoint is the push service URL the browser gave us; p256dh and
    auth are the browser's encryption keys for that subscription.
    UNIQUE(user_id, endpoint): re-subscribing the same device updates
    the row instead of duplicating it."""
    conn = get_connection()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS push_subscriptions (
          id INTEGER PRIMARY KEY,
          user_id INTEGER NOT NULL,
          endpoint TEXT NOT NULL,
          p256dh TEXT NOT NULL,
          auth TEXT NOT NULL,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP,
          UNIQUE(user_id, endpoint)
        )
    """)
    conn.commit()
    conn.close()


def save_push_subscription(user_id, endpoint, p256dh, auth):
    """Store (or refresh) one device's subscription. Returns the row id."""
    conn = get_connection()
    cur = conn.execute(
        "INSERT INTO push_subscriptions (user_id, endpoint, p256dh, auth)"
        " VALUES (?, ?, ?, ?)"
        " ON CONFLICT(user_id, endpoint) DO UPDATE SET"
        " p256dh = excluded.p256dh, auth = excluded.auth",
        (user_id, endpoint, p256dh, auth))
    conn.commit()
    row_id = cur.lastrowid
    conn.close()
    return row_id


def get_push_subscriptions(user_id):
    """Every stored subscription for one user (one per device)."""
    conn = get_connection()
    rows = conn.execute(
        "SELECT * FROM push_subscriptions WHERE user_id = ?"
        " ORDER BY created_at",
        (user_id,)).fetchall()
    conn.close()
    return rows


def delete_push_subscription(user_id, endpoint):
    """Forget one device's subscription. Returns True when a row was
    deleted - False when that endpoint was not stored for this user."""
    conn = get_connection()
    cur = conn.execute(
        "DELETE FROM push_subscriptions WHERE user_id = ? AND endpoint = ?",
        (user_id, endpoint))
    conn.commit()
    conn.close()
    return cur.rowcount == 1


def delete_push_subscriptions_for_user(user_id):
    """Forget every subscription for one user (the "turn off on all
    devices" path). Returns how many rows were deleted."""
    conn = get_connection()
    cur = conn.execute(
        "DELETE FROM push_subscriptions WHERE user_id = ?", (user_id,))
    conn.commit()
    conn.close()
    return cur.rowcount


def _migrate_users_email_opt_in():
    """Add the weekly-email opt-in column. 1 (on) by default: the
    weekly email goes to the user themself, and they can turn it off
    in Settings."""
    conn = get_connection()
    cols = [r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
    if "email_opt_in" not in cols:
        conn.execute(
            "ALTER TABLE users ADD COLUMN email_opt_in INTEGER DEFAULT 1")
        conn.commit()
    conn.close()


def set_email_opt_in(user_id, opted_in):
    """Turn the scheduled weekly email on (True) or off (False)."""
    conn = get_connection()
    conn.execute(
        "UPDATE users SET email_opt_in = ? WHERE id = ?",
        (1 if opted_in else 0, user_id),
    )
    conn.commit()
    conn.close()


def _migrate_users_weekly_email_schedule():
    """Add the scheduled-weekly-email bookkeeping columns.
    weekly_email_last_sent_week holds the week key (the Sunday's
    date, ISO) of the last scheduled send, so the 15-minute trigger
    can fire any number of times and each user still gets exactly
    one email per week. weekly_email_last_attempt_at stamps the
    last scheduled attempt (success or failure) so a failing send
    retries at most every few hours, never every trigger."""
    conn = get_connection()
    cols = [r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
    for col in ("weekly_email_last_sent_week",
                "weekly_email_last_attempt_at"):
        if col not in cols:
            conn.execute(
                f"ALTER TABLE users ADD COLUMN {col} TEXT")
    conn.commit()
    conn.close()


def claim_weekly_email_attempt(user_id, week_key, now_iso, retry_cutoff_iso):
    """Atomically claim this week's scheduled send for one user.

    Succeeds (returns True) only when the user is opted in, this
    week has not been sent yet, and no attempt was made after
    retry_cutoff_iso. The claim stamps the attempt time in the same
    UPDATE, so two triggers racing (or an app restart mid-send) can
    never both send: exactly one claim wins. A failed send keeps
    its attempt stamp, so the next retry waits for the cutoff
    instead of storming every 15 minutes."""
    conn = get_connection()
    cur = conn.execute(
        "UPDATE users SET weekly_email_last_attempt_at = ? "
        "WHERE id = ? AND email_opt_in = 1 "
        "AND (weekly_email_last_sent_week IS NULL "
        "     OR weekly_email_last_sent_week != ?) "
        "AND (weekly_email_last_attempt_at IS NULL "
        "     OR weekly_email_last_attempt_at <= ?)",
        (now_iso, user_id, week_key, retry_cutoff_iso),
    )
    conn.commit()
    claimed = cur.rowcount == 1
    conn.close()
    return claimed


def mark_weekly_email_sent(user_id, week_key):
    """Record that this week's scheduled email went out."""
    conn = get_connection()
    conn.execute(
        "UPDATE users SET weekly_email_last_sent_week = ? WHERE id = ?",
        (week_key, user_id),
    )
    conn.commit()
    conn.close()

def _migrate_race_plans():
    """Create the race execution plan table (one row per user, latest
    wins). Only the inputs are stored - the plan itself is computed
    at render time from the current threshold, fade, and fuel targets,
    so it stays live when any of those change."""
    conn = get_connection()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS race_plans (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          user_id INTEGER NOT NULL UNIQUE,
          race_name TEXT,
          distance_km REAL NOT NULL,
          vert_m REAL DEFAULT 0,
          loops INTEGER,
          goal_s INTEGER NOT NULL,
          updated_at TEXT
        )
    """)
    conn.commit()
    conn.close()


def save_race_plan(user_id, race_name, distance_km, vert_m, loops, goal_s):
    """Save the user's race plan inputs (insert, or replace the row).
    Returns the saved row."""
    conn = get_connection()
    conn.execute(
        """INSERT INTO race_plans
           (user_id, race_name, distance_km, vert_m, loops, goal_s, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(user_id) DO UPDATE SET
             race_name = excluded.race_name,
             distance_km = excluded.distance_km,
             vert_m = excluded.vert_m,
             loops = excluded.loops,
             goal_s = excluded.goal_s,
             updated_at = excluded.updated_at""",
        (user_id, race_name, distance_km, vert_m, loops, goal_s,
         datetime.now(timezone.utc).isoformat()),
    )
    conn.commit()
    conn.close()
    return get_race_plan(user_id)


def get_race_plan(user_id):
    """The user's stored race plan inputs, or None."""
    conn = get_connection()
    row = conn.execute(
        "SELECT * FROM race_plans WHERE user_id = ?",
        (user_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def _migrate_activities_ngp_rtss():
    """Add the ngp_s_per_km and rtss columns to a pre-existing activities table."""
    conn = get_connection()
    cols = [r[1] for r in conn.execute("PRAGMA table_info(activities)").fetchall()]
    if "ngp_s_per_km" not in cols:
        conn.execute("ALTER TABLE activities ADD COLUMN ngp_s_per_km REAL")
    if "rtss" not in cols:
        conn.execute("ALTER TABLE activities ADD COLUMN rtss REAL")
    conn.commit()
    conn.close()

def _migrate_users_threshold_pace():
    """Add the threshold_pace_s_per_km column to a pre-existing users table."""
    conn = get_connection()
    cols = [r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
    if "threshold_pace_s_per_km" not in cols:
        conn.execute("ALTER TABLE users ADD COLUMN threshold_pace_s_per_km REAL")
        conn.commit()
    conn.close()

def _migrate_users_race_date():
    """Add the race_date column to a pre-existing users table."""
    conn = get_connection()
    cols = [r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
    if "race_date" not in cols:
        conn.execute("ALTER TABLE users ADD COLUMN race_date TEXT")
        conn.commit()
    conn.close()

def _migrate_activities_user_id():
    """Add the user_id column to a pre-existing activities table."""
    conn = get_connection()
    cols = [r[1] for r in conn.execute("PRAGMA table_info(activities)").fetchall()]
    if "user_id" not in cols:
        conn.execute("ALTER TABLE activities ADD COLUMN user_id INTEGER")
        conn.commit()
    conn.close()


def _migrate_users_share_token():
    """Add the share_token column to a pre-existing users table."""
    conn = get_connection()
    cols = [r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
    if "share_token" not in cols:
        conn.execute("ALTER TABLE users ADD COLUMN share_token TEXT")
        conn.commit()
    conn.close()


def insert_activity(filename, parsed, user_id):
    """Insert one activity row. Returns True when the row was
    inserted, False when INSERT OR IGNORE skipped it because this
    user already has an activity under that filename - callers must
    check before writing the file, so an ignored insert can never
    overwrite a stored run."""
    conn = get_connection()
    cur = conn.execute(
        "INSERT OR IGNORE INTO activities (filename, start_time, distance_km, duration_s, elev_gain_m, ngp_s_per_km, rtss, "
        "ngp_q1_s_per_km, ngp_q2_s_per_km, ngp_q3_s_per_km, ngp_q4_s_per_km, "
        "vert_q1_m, vert_q2_m, vert_q3_m, vert_q4_m, "
        "ngp_first_half_s_per_km, ngp_second_half_s_per_km, fade_start_hour, day_chunks, descent_load, descent_vert_m, user_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (filename, parsed["start_time"], parsed["distance_km"], parsed["duration_s"], parsed["elev_gain_m"], parsed.get("ngp_s_per_km"), parsed.get("rtss"),
         parsed.get("ngp_q1_s_per_km"), parsed.get("ngp_q2_s_per_km"), parsed.get("ngp_q3_s_per_km"), parsed.get("ngp_q4_s_per_km"),
         parsed.get("vert_q1_m"), parsed.get("vert_q2_m"), parsed.get("vert_q3_m"), parsed.get("vert_q4_m"),
         parsed.get("ngp_first_half_s_per_km"), parsed.get("ngp_second_half_s_per_km"), parsed.get("fade_start_hour"), parsed.get("day_chunks"), parsed.get("descent_load"), parsed.get("descent_vert_m"), user_id),
    )
    inserted = cur.rowcount == 1
    conn.commit()
    conn.close()
    return inserted

def get_activities_for_user(user_id):
    conn = get_connection()
    rows = conn.execute(
        "SELECT * FROM activities WHERE user_id = ? ORDER BY start_time", (user_id,)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]

def get_activity_by_id(activity_id):
    conn = get_connection()
    row = conn.execute(
        "SELECT * FROM activities WHERE id = ?", (activity_id,)
    ).fetchone()
    conn.close()
    return dict(row) if row else None


FEEL_CHOICES = ("Very easy", "Easy", "Moderate", "Hard", "Very hard")


def set_activity_notes(activity_id, feel, notes):
    """Save how a run felt + a comment. Empty feel/notes clear them.
    Raises ValueError on a feel outside FEEL_CHOICES; the saved values
    are left unchanged. Returns the updated activity, or None."""
    feel = (feel or "").strip()
    notes = (notes or "").strip()
    if feel and feel not in FEEL_CHOICES:
        raise ValueError(f"feel must be one of: {', '.join(FEEL_CHOICES)}")
    conn = get_connection()
    conn.execute(
        "UPDATE activities SET feel = ?, notes = ? WHERE id = ?",
        (feel or None, notes or None, activity_id),
    )
    conn.commit()
    conn.close()
    return get_activity_by_id(activity_id)


def set_ai_feedback(activity_id, text):
    """Store AI feedback text for an activity. Empty text clears it.
    Returns the updated activity, or None."""
    text = (text or "").strip()
    conn = get_connection()
    conn.execute(
        "UPDATE activities SET ai_feedback = ? WHERE id = ?",
        (text or None, activity_id),
    )
    conn.commit()
    conn.close()
    return get_activity_by_id(activity_id)


def get_ai_feedback(activity_id):
    """The stored AI feedback text for an activity, or None."""
    a = get_activity_by_id(activity_id)
    return a.get("ai_feedback") if a else None


def get_fuel_targets(user_id):
    """The user's per-hour fuel targets, with Andrew's defaults filling
    any column left NULL. Returns {carbs_g, sodium_mg, fluid_ml}."""
    from app.metrics import DEFAULT_FUEL_TARGETS
    conn = get_connection()
    row = conn.execute(
        "SELECT fuel_carbs_g_per_h, fuel_sodium_mg_per_h, fuel_fluid_ml_per_h "
        "FROM users WHERE id = ?", (user_id,)
    ).fetchone()
    conn.close()
    stored = dict(row) if row else {}
    return {
        "carbs_g": stored.get("fuel_carbs_g_per_h") or DEFAULT_FUEL_TARGETS["carbs_g"],
        "sodium_mg": stored.get("fuel_sodium_mg_per_h") or DEFAULT_FUEL_TARGETS["sodium_mg"],
        "fluid_ml": stored.get("fuel_fluid_ml_per_h") or DEFAULT_FUEL_TARGETS["fluid_ml"],
    }


def set_fuel_targets(user_id, carbs_g, sodium_mg, fluid_ml):
    """Save the user's per-hour fuel targets. None clears that target
    back to the default."""
    conn = get_connection()
    conn.execute(
        "UPDATE users SET fuel_carbs_g_per_h = ?, fuel_sodium_mg_per_h = ?, "
        "fuel_fluid_ml_per_h = ? WHERE id = ?",
        (carbs_g, sodium_mg, fluid_ml, user_id),
    )
    conn.commit()
    conn.close()


def upsert_fuel_log(activity_id, hour, carbs_g, sodium_mg, fluid_ml, notes):
    """Save one hour's fuel log row (insert, or replace the row for
    that hour when it already exists)."""
    conn = get_connection()
    conn.execute(
        """INSERT INTO fuel_logs
           (activity_id, hour, carbs_g, sodium_mg, fluid_ml, notes)
           VALUES (?, ?, ?, ?, ?, ?)
           ON CONFLICT(activity_id, hour) DO UPDATE SET
             carbs_g = excluded.carbs_g,
             sodium_mg = excluded.sodium_mg,
             fluid_ml = excluded.fluid_ml,
             notes = excluded.notes""",
        (activity_id, hour, carbs_g, sodium_mg, fluid_ml, notes),
    )
    conn.commit()
    conn.close()


def delete_fuel_log(activity_id, hour):
    """Remove one hour's fuel log row (a blank hour on the form)."""
    conn = get_connection()
    conn.execute(
        "DELETE FROM fuel_logs WHERE activity_id = ? AND hour = ?",
        (activity_id, hour),
    )
    conn.commit()
    conn.close()


def get_fuel_logs(activity_id):
    """All fuel log rows for an activity, in hour order."""
    conn = get_connection()
    rows = conn.execute(
        "SELECT * FROM fuel_logs WHERE activity_id = ? ORDER BY hour",
        (activity_id,),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def delete_activity(user_id, activity_id):
    """Delete one activity and its fuel logs. Scoped to the owner, so
    deleting someone else's run is a no-op. Returns the deleted
    activity's stored filename (so the caller can remove the
    uploaded file too), or None when nothing was deleted."""
    conn = get_connection()
    row = conn.execute(
        "SELECT filename FROM activities WHERE id = ? AND user_id = ?",
        (activity_id, user_id),
    ).fetchone()
    if row is None:
        conn.close()
        return None
    filename = row["filename"]
    conn.execute(
        "DELETE FROM fuel_logs WHERE activity_id = ?", (activity_id,))
    conn.execute(
        "DELETE FROM activities WHERE id = ? AND user_id = ?",
        (activity_id, user_id),
    )
    conn.commit()
    conn.close()
    return filename


def get_all_activities():
    conn = get_connection()
    rows = conn.execute("SELECT * FROM activities ORDER BY start_time").fetchall()
    conn.close()
    return [dict(r) for r in rows]

def _migrate_users_email_verified():
    """Add the email_verified flag to a pre-existing users table.
    0 (unverified) by default: verification only starts with this
    slice, so no existing account can claim a confirmed email. The
    flag is a nudge, never a login gate (see app.main)."""
    conn = get_connection()
    cols = [r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
    if "email_verified" not in cols:
        conn.execute(
            "ALTER TABLE users ADD COLUMN email_verified INTEGER NOT NULL DEFAULT 0")
        conn.commit()
    conn.close()


def set_email_verified(user_id):
    """Mark the user's email verified."""
    conn = get_connection()
    conn.execute(
        "UPDATE users SET email_verified = 1 WHERE id = ?",
        (user_id,),
    )
    conn.commit()
    conn.close()


def _migrate_email_tokens():
    """Create the email token table (password reset + email
    verification). One row per (user, purpose); issuing a new token
    replaces the old one, so only the latest link ever works.

    NOTE: tokens are stored in plaintext SQLite, like the COROS
    tokens in coros_connections. That is fine for a single-user app
    on his own machine, but it is NOT production-hardened - a real
    multi-user deployment should store only a hash of each token.
    Tokens are short-lived (reset 1h, verify 24h) and single-use.
    """
    conn = get_connection()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS email_tokens (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          user_id INTEGER NOT NULL,
          purpose TEXT NOT NULL,
          token TEXT NOT NULL UNIQUE,
          expires_at TEXT NOT NULL,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP,
          UNIQUE(user_id, purpose)
        )
    """)
    conn.commit()
    conn.close()


def issue_email_token(user_id, purpose, ttl_seconds):
    """Issue a single-use token for one user + purpose ('reset' or
    'verify'). Any earlier token for the same user + purpose is
    replaced, so only the latest link works. Returns the token."""
    token = secrets.token_urlsafe(32)
    expires_at = (datetime.now(timezone.utc)
                  + timedelta(seconds=ttl_seconds)).isoformat()
    conn = get_connection()
    conn.execute(
        """INSERT INTO email_tokens (user_id, purpose, token, expires_at)
           VALUES (?, ?, ?, ?)
           ON CONFLICT(user_id, purpose) DO UPDATE SET
             token = excluded.token,
             expires_at = excluded.expires_at""",
        (user_id, purpose, token, expires_at),
    )
    conn.commit()
    conn.close()
    return token


def peek_email_token(token, purpose):
    """The token row for a (token, purpose) pair, or None when there
    is no such token or it has expired. Does not consume the token."""
    if not token:
        return None
    conn = get_connection()
    row = conn.execute(
        "SELECT * FROM email_tokens WHERE token = ? AND purpose = ?",
        (token, purpose),
    ).fetchone()
    conn.close()
    if row is None:
        return None
    token_row = dict(row)
    try:
        expires = datetime.fromisoformat(token_row["expires_at"])
    except ValueError:
        return None
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    if datetime.now(timezone.utc) > expires:
        return None
    return token_row


def consume_email_token(token, purpose):
    """Use a token: returns the user id when the token exists for
    this purpose and has not expired, and deletes it so it can never
    be used again. Returns None otherwise."""
    row = peek_email_token(token, purpose)
    if row is None:
        return None
    conn = get_connection()
    conn.execute("DELETE FROM email_tokens WHERE id = ?", (row["id"],))
    conn.commit()
    conn.close()
    return row["user_id"]


def get_email_token_for_user(user_id, purpose):
    """The live token string for one user + purpose, or None. Used by
    tests to follow a link the app emailed; the routes never expose
    tokens this way."""
    conn = get_connection()
    row = conn.execute(
        "SELECT token FROM email_tokens WHERE user_id = ? AND purpose = ?",
        (user_id, purpose),
    ).fetchone()
    conn.close()
    return row["token"] if row else None

def _migrate_users_onboarding_dismissed():
    """Add the onboarding-dismissed flag. 0 (not dismissed) by default:
    a new user sees the get-started checklist until they dismiss it
    or log their first run."""
    conn = get_connection()
    cols = [r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
    if "onboarding_dismissed" not in cols:
        conn.execute(
            "ALTER TABLE users ADD COLUMN onboarding_dismissed INTEGER DEFAULT 0")
        conn.commit()
    conn.close()


def dismiss_onboarding(user_id):
    """Hide the get-started checklist for good."""
    conn = get_connection()
    conn.execute(
        "UPDATE users SET onboarding_dismissed = 1 WHERE id = ?",
        (user_id,),
    )
    conn.commit()
    conn.close()



def delete_user(user_id: int):
    """Delete a user and ALL of their data: runs and their fuel logs,
    COROS connection, sleep, fitness assessment, race plan, email
    tokens, and follows in both directions. The profile photo lives
    on the users row, so it goes with the row. No foreign keys are
    declared, so every table is deleted explicitly, in one
    transaction. Returns True when a user row was deleted."""
    conn = get_connection()
    conn.execute(
        "DELETE FROM fuel_logs WHERE activity_id IN "
        "(SELECT id FROM activities WHERE user_id = ?)",
        (user_id,),
    )
    conn.execute("DELETE FROM activities WHERE user_id = ?", (user_id,))
    conn.execute(
        "DELETE FROM coros_connections WHERE user_id = ?", (user_id,))
    conn.execute(
        "DELETE FROM garmin_connections WHERE user_id = ?", (user_id,))
    conn.execute("DELETE FROM sleep WHERE user_id = ?", (user_id,))
    conn.execute(
        "DELETE FROM upcoming_races WHERE user_id = ?", (user_id,))
    conn.execute(
        "DELETE FROM fitness_assessment WHERE user_id = ?", (user_id,))
    conn.execute(
        "DELETE FROM follows WHERE follower_id = ? OR followed_id = ?",
        (user_id, user_id),
    )
    conn.execute("DELETE FROM race_plans WHERE user_id = ?", (user_id,))
    conn.execute(
        "DELETE FROM planned_workouts WHERE user_id = ?", (user_id,))
    conn.execute(
        "DELETE FROM training_plans WHERE user_id = ?", (user_id,))
    conn.execute("DELETE FROM email_tokens WHERE user_id = ?", (user_id,))
    conn.execute(
        "DELETE FROM push_subscriptions WHERE user_id = ?", (user_id,))
    cur = conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
    conn.commit()
    conn.close()
    return cur.rowcount == 1