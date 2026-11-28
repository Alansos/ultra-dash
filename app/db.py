"""SQLite storage for parsed activities. Plain sqlite3, no ORM."""

import sqlite3
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "ultra.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS activities (
  id INTEGER PRIMARY KEY,
  filename TEXT UNIQUE,
  start_time TEXT,
  distance_km REAL,
  duration_s REAL,
  elev_gain_m REAL,
  user_id INTEGER,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY,
  email TEXT UNIQUE NOT NULL,
  password_hash TEXT NOT NULL,
  race_date TEXT,
  share_token TEXT,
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
    _migrate_activities_day_chunks()
    _migrate_fuel_logs()
    _migrate_users_fuel_targets()
    _migrate_users_display_name()
    _migrate_coros_connections()

def _migrate_users_display_name():
    """Add the display_name column to a pre-existing users table.
    NULL means "fall back to the email name" (see app.auth)."""
    conn = get_connection()
    cols = [r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
    if "display_name" not in cols:
        conn.execute("ALTER TABLE users ADD COLUMN display_name TEXT")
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

    NOTE: tokens are stored in plaintext SQLite. That is fine for a
    single-user app on his own machine, but it is NOT production-hardened
    — a real multi-user deployment should encrypt these at rest.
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
    """The user's stored COROS tokens, or None when not connected."""
    conn = get_connection()
    row = conn.execute(
        "SELECT * FROM coros_connections WHERE user_id = ?", (user_id,)
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def save_coros_connection(user_id, tokens, client_id, redirect_uri):
    """Insert or replace the user's COROS tokens (e.g. after a refresh,
    which rotates the refresh token)."""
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
        (user_id, tokens["access_token"], tokens.get("refresh_token"),
         tokens.get("expires_at"), client_id, redirect_uri),
    )
    conn.commit()
    conn.close()


def delete_coros_connection(user_id):
    conn = get_connection()
    conn.execute("DELETE FROM coros_connections WHERE user_id = ?", (user_id,))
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
    conn = get_connection()
    conn.execute(
        "INSERT OR IGNORE INTO activities (filename, start_time, distance_km, duration_s, elev_gain_m, ngp_s_per_km, rtss, "
        "ngp_q1_s_per_km, ngp_q2_s_per_km, ngp_q3_s_per_km, ngp_q4_s_per_km, "
        "vert_q1_m, vert_q2_m, vert_q3_m, vert_q4_m, "
        "ngp_first_half_s_per_km, ngp_second_half_s_per_km, fade_start_hour, day_chunks, user_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (filename, parsed["start_time"], parsed["distance_km"], parsed["duration_s"], parsed["elev_gain_m"], parsed.get("ngp_s_per_km"), parsed.get("rtss"),
         parsed.get("ngp_q1_s_per_km"), parsed.get("ngp_q2_s_per_km"), parsed.get("ngp_q3_s_per_km"), parsed.get("ngp_q4_s_per_km"),
         parsed.get("vert_q1_m"), parsed.get("vert_q2_m"), parsed.get("vert_q3_m"), parsed.get("vert_q4_m"),
         parsed.get("ngp_first_half_s_per_km"), parsed.get("ngp_second_half_s_per_km"), parsed.get("fade_start_hour"), parsed.get("day_chunks"), user_id),
    )
    conn.commit()
    conn.close()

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


def get_all_activities():
    conn = get_connection()
    rows = conn.execute("SELECT * FROM activities ORDER BY start_time").fetchall()
    conn.close()
    return [dict(r) for r in rows]