"""User accounts for Tsukiyo: password hashing + SQLite user store.

Uses only the standard library (hashlib.scrypt), so no new dependency.
Passwords are never stored — only the salted scrypt hash.
"""

import hashlib
import re
import secrets
import sqlite3
from datetime import datetime

from app.db import consume_email_token, get_connection, peek_email_token
from app.ultrasignup import (
    validate_ultrasignup_age_group,
    validate_ultrasignup_url,
)
from app.units import UNITS_KM, MI_TO_KM, validate_units


def hash_password(password: str) -> str:
    """Hash a password with a random salt. Returns a single storable string."""
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1, dklen=32)
    return f"scrypt$16384$8$1${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    """Check a password against a stored hash. False on any bad input."""
    try:
        _, n, r, p, salt_hex, dk_hex = stored.split("$")
        dk = hashlib.scrypt(
            password.encode(),
            salt=bytes.fromhex(salt_hex),
            n=int(n), r=int(r), p=int(p), dklen=32,
        )
        return secrets.compare_digest(dk.hex(), dk_hex)
    except Exception:
        return False


def create_user(email: str, password: str, race_date: str = None):
    """Create a user. Returns the user (id, email, created_at), or None if the email is taken."""
    email = email.lower().strip()
    conn = get_connection()
    try:
        cur = conn.execute(
            "INSERT INTO users (email, password_hash, race_date) VALUES (?, ?, ?)",
            (email, hash_password(password), race_date),
        )
        conn.commit()
        user_id = cur.lastrowid
    except sqlite3.IntegrityError:
        conn.close()
        return None
    row = conn.execute(
      "SELECT id, email, display_name, username, race_date, share_token, threshold_pace_s_per_km, ultrasignup_url, ultrasignup_age_group, units, email_verified, session_version, created_at FROM users WHERE id = ?", (user_id,)
    ).fetchone()
    conn.close()
    return dict(row)


def get_user_by_email(email: str):
    """Return the full user row (including password_hash) or None."""
    conn = get_connection()
    row = conn.execute(
        "SELECT * FROM users WHERE email = ?", (email.lower().strip(),)
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def get_user_by_google_id(google_id: str):
    """Return the user linked to this Google account, or None."""
    conn = get_connection()
    row = conn.execute(
        "SELECT * FROM users WHERE google_id = ?", (google_id,)
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def set_google_id(user_id: int, google_id: str):
    """Link a Google account to a user. Callers must check first that
    the account has no different Google id linked and that the email
    match is verified on both sides - this setter does not check,
    and the UNIQUE index on google_id rejects a second account
    claiming the same Google identity."""
    conn = get_connection()
    conn.execute(
        "UPDATE users SET google_id = ? WHERE id = ?",
        (google_id, user_id),
    )
    conn.commit()
    conn.close()


def clear_google_id(user_id: int):
    """Unlink Google from a user. The account keeps working with its
    email and password (or a password reset if it was created by a
    Google sign-in and never had a password the user knows)."""
    conn = get_connection()
    conn.execute(
        "UPDATE users SET google_id = NULL WHERE id = ?", (user_id,),
    )
    conn.commit()
    conn.close()


def invalidate_password(user_id: int):
    """Replace the account's password with a random one nobody knows.

    Used when a Google sign-in with a verified email claims an
    account that was registered with that email but never verified:
    the mailbox owner has now proved ownership, so the unverified
    registration's password - possibly an attacker's, planted before
    the real owner arrived (account pre-hijacking) - must stop
    working. The owner can set a fresh password via Forgot password.
    Bumps session_version too, so any session cookie the planter
    already holds dies with the password.
    """
    conn = get_connection()
    conn.execute(
        "UPDATE users SET password_hash = ?, "
        "session_version = session_version + 1 WHERE id = ?",
        (hash_password(secrets.token_urlsafe(32)), user_id),
    )
    conn.commit()
    conn.close()


def bump_session_version(user_id: int):
    """Revoke every session cookie issued so far for this user.

    Cookies carry the session_version they were issued at and
    current_user() rejects any whose version no longer matches the
    stored one. Returns the new version (so a caller keeping the
    current session alive can stamp it), or None if no such user.
    Password change/reset and the Google claim bump inline in their
    UPDATEs; this helper is for a future log-out-everywhere."""
    conn = get_connection()
    cur = conn.execute(
        "UPDATE users SET session_version = session_version + 1 "
        "WHERE id = ?",
        (user_id,),
    )
    conn.commit()
    if cur.rowcount == 0:
        conn.close()
        return None
    row = conn.execute(
        "SELECT session_version FROM users WHERE id = ?", (user_id,)
    ).fetchone()
    conn.close()
    return row["session_version"]


def get_user_by_id(user_id: int):
    """Return the user (id, email, display_name, username, email_opt_in, email_verified, google_id, race_date, share_token, units, created_at, has_photo) or None.

    has_photo is a boolean flag only - the photo bytes are never loaded
    here, so every page can render the sidebar avatar (photo when set,
    initial otherwise) without dragging a BLOB through each request."""
    conn = get_connection()
    row = conn.execute(
      "SELECT id, email, display_name, bio, username, email_opt_in, email_verified, google_id, onboarding_dismissed, race_date, share_token, threshold_pace_s_per_km, ultrasignup_url, ultrasignup_age_group, units, session_version, created_at, (photo IS NOT NULL) AS has_photo FROM users WHERE id = ?", (user_id,)

    ).fetchone()
    conn.close()
    return dict(row) if row else None

def get_or_create_share_token(user_id: int):
    """Return the user's public share token, creating one if sharing is off.
    Returns None if the user doesn't exist. Sharing stays off (NULL token)
    until this is called."""
    user = get_user_by_id(user_id)
    if user is None:
        return None
    conn = get_connection()
    row = conn.execute(
        "SELECT share_token FROM users WHERE id = ?", (user_id,)
    ).fetchone()
    token = row["share_token"] if row else None
    if not token:
        token = secrets.token_urlsafe(24)
        conn.execute(
            "UPDATE users SET share_token = ? WHERE id = ?", (token, user_id)
        )
        conn.commit()
    conn.close()
    return token


def get_user_by_share_token(token: str):
    """Return the user (id, email, race_date, share_token, created_at) for a
    public share token, or None. Never returns the password hash."""
    if not token:
        return None
    conn = get_connection()
    row = conn.execute(
        "SELECT id, email, display_name, race_date, share_token, threshold_pace_s_per_km, created_at FROM users WHERE share_token = ?",
        (token,),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


MAX_DISPLAY_NAME_LEN = 50


def display_name_for(user):
    """The name shown in the greeting: the stored display name, then
    the username, then the part of the email before @ when neither
    is set."""
    if not user:
        return ""
    name = (user.get("display_name") or "").strip()
    if name:
        return name
    username = (user.get("username") or "").strip()
    if username:
        return username
    email = (user.get("email") or "").strip()
    return email.split("@")[0] if email else ""


def login_name_for(user):
    """The name on the 'Logged in as' line: @username when one is set,
    else the display name, else the part of the email before @."""
    if not user:
        return ""
    username = (user.get("username") or "").strip()
    if username:
        return "@" + username
    return display_name_for(user)


def set_display_name(user_id: int, value: str):
    """Save the user's display name. Empty string clears it back to the
    email fallback. Raises ValueError when the name is too long.
    Returns the updated user, or None if the user doesn't exist."""
    name = (value or "").strip()
    if len(name) > MAX_DISPLAY_NAME_LEN:
        raise ValueError(
            f"display name must be {MAX_DISPLAY_NAME_LEN} characters or fewer"
        )
    conn = get_connection()
    conn.execute(
        "UPDATE users SET display_name = ? WHERE id = ?",
        (name or None, user_id),
    )
    conn.commit()
    conn.close()
    return get_user_by_id(user_id)


MAX_BIO_LEN = 280


def set_bio(user_id: int, value: str):
    """Save the user's profile bio. Empty or whitespace-only clears
    it back to NULL (no bio on the profile). Raises ValueError when
    the bio is too long. Returns the updated user, or None if the
    user doesn't exist."""
    bio = (value or "").strip()
    if len(bio) > MAX_BIO_LEN:
        raise ValueError(
            f"bio must be {MAX_BIO_LEN} characters or fewer"
        )
    conn = get_connection()
    conn.execute(
        "UPDATE users SET bio = ? WHERE id = ?",
        (bio or None, user_id),
    )
    conn.commit()
    conn.close()
    return get_user_by_id(user_id)



def get_user_by_username(username: str):
    """Return the public profile user (no password hash, no share token)
    for a username, or None. Case-insensitive; usernames are stored
    lowercase."""
    if not username:
        return None
    conn = get_connection()
    row = conn.execute(
        "SELECT id, email, display_name, bio, username, race_date, ultrasignup_url, ultrasignup_age_group, units, created_at FROM users WHERE LOWER(username) = LOWER(?)", (username.strip(),)
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def search_users(query: str, limit: int = 20):
    """Public users whose username or display name contains the query,
    case-insensitive. Only users with a public username set are ever
    returned; an empty query returns no results."""
    q = (query or "").strip()
    if not q:
        return []
    like = f"%{q}%"
    conn = get_connection()
    rows = conn.execute(
        "SELECT id, display_name, username, created_at, (photo IS NOT NULL) AS has_photo FROM users "
        "WHERE username IS NOT NULL AND username != '' "
        "AND (LOWER(username) LIKE LOWER(?) OR LOWER(display_name) LIKE LOWER(?)) "
        "ORDER BY username LIMIT ?",
        (like, like, limit)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_all_users():
    """All users (id, email, display_name, username, email_opt_in,
    weekly_email_last_sent_week, weekly_email_last_attempt_at),
    for the scheduled weekly email."""
    conn = get_connection()
    rows = conn.execute(
        "SELECT id, email, display_name, username, email_opt_in, "
        "weekly_email_last_sent_week, weekly_email_last_attempt_at "
        "FROM users ORDER BY id"
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


USERNAME_RE = re.compile(r"^[a-z0-9_]{3,20}$")
MAX_USERNAME_LEN = 20


def set_username(user_id: int, value: str):
    """Save the user's public username. Empty string clears it (no
    public profile). Raises ValueError on a bad format (3-20 chars,
    lowercase letters, digits, underscore only) or a name another
    user already has. Returns the updated user, or None if the user
    doesn't exist."""
    name = (value or "").strip().lower()
    if not name:
        conn = get_connection()
        conn.execute(
            "UPDATE users SET username = NULL WHERE id = ?",
            (user_id,),
        )
        conn.commit()
        conn.close()
        return get_user_by_id(user_id)
    if not USERNAME_RE.match(name):
        raise ValueError(
            "username must be 3-20 characters: lowercase letters, digits, or underscore"
        )
    conn = get_connection()
    row = conn.execute(
        "SELECT id FROM users WHERE LOWER(username) = ? AND id != ?",
        (name, user_id),
    ).fetchone()
    if row is not None:
        conn.close()
        raise ValueError("that username is already taken")
    conn.execute(
        "UPDATE users SET username = ? WHERE id = ?",
        (name, user_id),
    )
    conn.commit()
    conn.close()
    return get_user_by_id(user_id)


def set_ultrasignup_url(user_id: int, value: str):
    """Save the user's UltraSignup results URL. Empty string clears it.
    Raises ValueError when the URL does not look like an UltraSignup
    results page (see app.ultrasignup.validate_ultrasignup_url).
    Returns the updated user, or None if the user doesn't exist."""
    url = (value or "").strip()
    if url:
        url = validate_ultrasignup_url(url)
    conn = get_connection()
    conn.execute(
        "UPDATE users SET ultrasignup_url = ? WHERE id = ?",
        (url or None, user_id),
    )
    conn.commit()
    conn.close()
    return get_user_by_id(user_id)

def set_ultrasignup_age_group(user_id: int, value: str):
    """Save (or clear) the user's UltraSignup age-group code. Empty
    string clears it. Raises ValueError when the code does not look
    like an age group (see
    app.ultrasignup.validate_ultrasignup_age_group). Returns the
    updated user, or None if the user doesn't exist."""
    code = validate_ultrasignup_age_group(value)
    conn = get_connection()
    conn.execute(
        "UPDATE users SET ultrasignup_age_group = ? WHERE id = ?",
        (code, user_id),
    )
    conn.commit()
    conn.close()
    return get_user_by_id(user_id)


MAX_PHOTO_BYTES = 2 * 1024 * 1024  # 2 MB


def _sniff_photo_type(data: bytes):
    """The image type from the file's magic bytes, or None when the
    bytes are not a JPEG, PNG, GIF, or WebP. The sniff is the
    authority, not the client-declared content type - a text file
    renamed .png is still rejected."""
    if not data:
        return None
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def set_profile_photo(user_id: int, data: bytes):
    """Save the user's profile photo (bytes + sniffed content type).
    Raises ValueError on empty data, a file over 2 MB, or bytes that
    are not a JPEG, PNG, GIF, or WebP; the saved photo is left
    unchanged. Returns the updated user, or None if the user doesn't
    exist."""
    if not data:
        raise ValueError("Choose a photo file first.")
    if len(data) > MAX_PHOTO_BYTES:
        raise ValueError("Photo must be 2 MB or smaller.")
    content_type = _sniff_photo_type(data)
    if content_type is None:
        raise ValueError(
            "That file is not a photo - use a JPEG, PNG, WebP, or GIF.")
    conn = get_connection()
    conn.execute(
        "UPDATE users SET photo = ?, photo_content_type = ? WHERE id = ?",
        (data, content_type, user_id),
    )
    conn.commit()
    conn.close()
    return get_user_by_id(user_id)


def clear_profile_photo(user_id: int):
    """Remove the user's profile photo (back to the no-photo state).
    Returns the updated user, or None if the user doesn't exist."""
    conn = get_connection()
    conn.execute(
        "UPDATE users SET photo = NULL, photo_content_type = NULL "
        "WHERE id = ?",
        (user_id,),
    )
    conn.commit()
    conn.close()
    return get_user_by_id(user_id)


def get_profile_photo(user_id: int):
    """The user's photo as (bytes, content_type), or (None, None)
    when no photo is set."""
    conn = get_connection()
    row = conn.execute(
        "SELECT photo, photo_content_type FROM users WHERE id = ?",
        (user_id,),
    ).fetchone()
    conn.close()
    if row is None or row["photo"] is None:
        return None, None
    return bytes(row["photo"]), row["photo_content_type"]


def has_profile_photo(user_id: int):
    """Whether the user has a photo set (without reading the bytes)."""
    conn = get_connection()
    row = conn.execute(
        "SELECT photo IS NOT NULL AS has_photo FROM users WHERE id = ?",
        (user_id,),
    ).fetchone()
    conn.close()
    return bool(row and row["has_photo"])


def set_units(user_id: int, value: str):
    """Save the user's display units ('km' or 'mi'). Empty string
    clears back to the default 'km'. Raises ValueError on anything
    else; the saved value is left unchanged. Returns the updated
    user, or None if the user doesn't exist."""
    units = validate_units(value)
    conn = get_connection()
    conn.execute(
        "UPDATE users SET units = ? WHERE id = ?",
        (units, user_id),
    )
    conn.commit()
    conn.close()
    return get_user_by_id(user_id)


def check_password(user_id: int, password: str) -> bool:
    """Whether the password matches the user's stored hash. False
    when the user does not exist or the password is wrong."""
    conn = get_connection()
    row = conn.execute(
        "SELECT password_hash FROM users WHERE id = ?", (user_id,)
    ).fetchone()
    conn.close()
    return bool(row) and verify_password(password or "", row["password_hash"])


def change_password(user_id: int, current_password: str, new_password: str,
                    confirm_password: str):
    """Change the user's password. Verifies the current password first.
    Raises ValueError on a wrong current password, an empty new
    password, or a confirmation mismatch; the saved password is left
    unchanged. Returns the updated user."""
    conn = get_connection()
    row = conn.execute(
        "SELECT * FROM users WHERE id = ?", (user_id,)
    ).fetchone()
    conn.close()
    if row is None:
        raise ValueError("Account not found.")
    if not verify_password(current_password or "", row["password_hash"]):
        raise ValueError("Current password is incorrect.")
    if not (new_password or "").strip():
        raise ValueError("New password cannot be empty.")
    if new_password != confirm_password:
        raise ValueError("New passwords do not match.")
    conn = get_connection()
    conn.execute(
        "UPDATE users SET password_hash = ?, "
        "session_version = session_version + 1 WHERE id = ?",
        (hash_password(new_password), user_id),
    )
    conn.commit()
    conn.close()
    return get_user_by_id(user_id)


def disable_sharing(user_id: int):
    """Turn sharing off: clear the token so the old link stops working.
    Returns the updated user, or None if the user doesn't exist."""
    conn = get_connection()
    conn.execute("UPDATE users SET share_token = NULL WHERE id = ?", (user_id,))
    conn.commit()
    conn.close()
    return get_user_by_id(user_id)


def set_race_date(user_id: int, race_date: str):
    """Save the user's next race date (YYYY-MM-DD). Empty string clears it.
    Returns the updated user, or None if the user doesn't exist."""
    if race_date:
        datetime.fromisoformat(race_date)  # raises ValueError on a bad date
    else:
        race_date = None
    conn = get_connection()
    conn.execute("UPDATE users SET race_date = ? WHERE id = ?", (race_date, user_id))
    conn.commit()
    conn.close()
    return get_user_by_id(user_id)


def parse_threshold_pace(value: str, units: str = UNITS_KM):
    """Parse a threshold pace into seconds per km, or None for empty input.

    Accepts 'M:SS' (e.g. '4:30') or plain seconds (e.g. '270'). A trailing
    '/km' or '/mi' is stripped. The input is read in the given display
    units and converted to seconds per km, so a pace typed as min/mi
    saves as the same effort in s/km. Raises ValueError on bad input
    or a pace outside 2:00-15:00 per km.
    """
    value = (value or "").strip()
    if not value:
        return None
    if value.lower().endswith("/km"):
        value = value[:-3].strip()
    elif value.lower().endswith("/mi"):
        value = value[:-3].strip()
    if ":" in value:
        parts = value.split(":")
        if len(parts) != 2:
            raise ValueError(f"bad pace: {value!r}")
        minutes, seconds = parts
        try:
            seconds_per_unit = float(minutes) * 60 + float(seconds)
        except ValueError:
            raise ValueError(f"bad pace: {value!r}")
        if float(seconds) >= 60:
            raise ValueError(f"bad pace: {value!r}")
    else:
        try:
            seconds_per_unit = float(value)
        except ValueError:
            raise ValueError(f"bad pace: {value!r}")
    seconds_per_km = (seconds_per_unit if units == UNITS_KM
                      else seconds_per_unit / MI_TO_KM)
    if not 120 <= seconds_per_km <= 900:
        raise ValueError(f"pace out of range (2:00-15:00/km): {value!r}")
    return seconds_per_km


def set_threshold_pace(user_id: int, value: str, units: str = UNITS_KM):
    """Save the user's threshold pace (M:SS in the display units).
    Empty string clears it. Returns the updated user, or None if the
    user doesn't exist. Raises ValueError on a bad pace; the saved
    value is left unchanged."""
    seconds_per_km = parse_threshold_pace(value, units)
    conn = get_connection()
    conn.execute(
        "UPDATE users SET threshold_pace_s_per_km = ? WHERE id = ?",
        (seconds_per_km, user_id),
    )
    conn.commit()
    conn.close()
    return get_user_by_id(user_id)

def reset_password_with_token(token: str, new_password: str,
                              confirm_password: str):
    """Reset a password with a reset link token. The token must exist
    and be unexpired; the new password follows the same rules as
    change_password (non-empty, confirmation must match). The token
    is consumed only when the password is actually changed, so a
    typo lets the user retry the same link. Raises ValueError on a
    bad token or a bad new password; the saved password is left
    unchanged. Returns the updated user."""
    if peek_email_token(token, "reset") is None:
        raise ValueError("This reset link is invalid or has expired.")
    if not (new_password or "").strip():
        raise ValueError("New password cannot be empty.")
    if new_password != confirm_password:
        raise ValueError("New passwords do not match.")
    user_id = consume_email_token(token, "reset")
    if user_id is None:
        raise ValueError("This reset link is invalid or has expired.")
    conn = get_connection()
    conn.execute(
        "UPDATE users SET password_hash = ?, "
        "session_version = session_version + 1 WHERE id = ?",
        (hash_password(new_password), user_id),
    )
    conn.commit()
    conn.close()
    return get_user_by_id(user_id)