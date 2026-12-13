"""Garmin activity sync: receive Activity File pings, download the FIT
file once, and import it through the same pipeline as COROS/manual
uploads (parse_fit -> NGP/rTSS -> insert_activity).

Garmin's model (Activity API 1.2.5, developerportal.garmin.com):
- Activity Files are Ping-only, never Push. Garmin POSTs
  {"activityFiles": [{userId, summaryId, fileType, callbackURL,
  activityType, activityId, ...}]} to the endpoint configured in
  Garmin's Endpoint Configuration Tool.
- The callbackURL (https://apis.garmin.com/wellnessapi/rest/
  activityFile?id=...&token=...) downloads the raw FIT/TCX/GPX file.
  It is valid for 24 hours and can be downloaded ONCE; a duplicate
  download is rejected with HTTP 410. So dedupe by filename BEFORE
  downloading: a re-sent ping for an imported activity must not
  burn the one download.
- The ping must be answered HTTP 200 quickly (30s timeout); the
  callback fetch happens after, in a background task.
- There is no historical backfill on the current tier: only
  activities recorded after connecting arrive.

Security: the webhook is public, so payload URLs are never fetched
blindly. A callbackURL is only fetched when it is https, host
apis.garmin.com, path /wellnessapi/rest/activityFile (SSRF guard
from the Dec 11 audit). The userId must map to a stored Garmin
connection; unknown users are ignored. Downloads are size-capped.
"""

import re
import time
from urllib.parse import urlparse

import httpx

from app import db
from app.auth import get_user_by_id
from app.coros_sync import _import_fit_file
from app.garmin_oauth import GarminOAuthError, refresh_access_token

CALLBACK_HOST = "apis.garmin.com"
CALLBACK_PATH = "/wellnessapi/rest/activityFile"
MAX_FILE_BYTES = 10 * 1024 * 1024  # same cap as manual run uploads
MAX_ENTRIES_PER_PING = 50
RUNNING_TYPES = {
    "RUNNING", "INDOOR_RUNNING", "STREET_RUNNING", "TRACK_RUNNING",
    "TRAIL_RUNNING", "TREADMILL_RUNNING", "ULTRA_RUN", "VIRTUAL_RUN",
    "OBSTACLE_RUN",
}


class GarminSyncError(Exception):
    """A Garmin ping could not be processed."""


def valid_callback_url(url):
    """True only for Garmin's documented Activity File callback shape."""
    if not isinstance(url, str) or len(url) > 2048:
        return False
    try:
        parts = urlparse(url)
    except ValueError:
        return False
    return (parts.scheme == "https"
            and parts.hostname == CALLBACK_HOST
            and parts.path == CALLBACK_PATH
            and not parts.username and not parts.password)


def _filename_for(entry):
    """Stable per-activity filename so re-pings dedupe before download."""
    activity_id = entry.get("activityId")
    if isinstance(activity_id, int) and activity_id > 0:
        return f"garmin_{activity_id}.fit"
    summary_id = re.sub(r"[^A-Za-z0-9_-]", "", str(entry.get("summaryId") or ""))
    if summary_id:
        return f"garmin_{summary_id}.fit"
    return None


def ensure_fresh_token(user_id, http_client=None):
    """Return a usable access token, refreshing (and storing the
    rotated refresh token) when the stored one has expired."""
    conn = db.get_garmin_connection(user_id)
    if conn is None:
        raise GarminSyncError("Garmin is not connected.")
    if conn.get("expires_at") and conn["expires_at"] > int(time.time()):
        return conn["access_token"]
    if not conn.get("refresh_token"):
        raise GarminSyncError("Garmin connection expired - reconnect in Settings.")
    tokens = refresh_access_token(conn["refresh_token"], http_client=http_client)
    db.save_garmin_connection(
        user_id, tokens["access_token"], tokens.get("refresh_token"),
        tokens.get("expires_at"), garmin_user_id=conn.get("garmin_user_id"))
    return tokens["access_token"]


def _download_file(url, http_client=None):
    """GET the one-time callback URL with a hard size cap. No redirects:
    a redirect off apis.garmin.com would defeat the SSRF allowlist."""
    client = http_client or httpx.Client(timeout=60, follow_redirects=False)
    try:
        with client.stream("GET", url) as resp:
            if resp.status_code != 200:
                raise GarminSyncError(
                    f"Garmin file download failed ({resp.status_code}).")
            chunks, total = [], 0
            for chunk in resp.iter_bytes():
                total += len(chunk)
                if total > MAX_FILE_BYTES:
                    raise GarminSyncError("Garmin activity file too large.")
                chunks.append(chunk)
            return b"".join(chunks)
    finally:
        if http_client is None:
            client.close()


def process_ping(payload, http_client=None):
    """Process one Garmin ping/push payload. Returns a summary dict.
    Never raises for a single bad entry: it is counted and skipped,
    because Garmin retries non-200s and one poison entry must not
    block the rest."""
    summary = {"imported": 0, "skipped": 0, "failed": 0, "ignored": 0}
    if not isinstance(payload, dict):
        summary["failed"] += 1
        return summary

    for key in ("deregistrations", "userPermissionsChange"):
        for entry in payload.get(key) or []:
            if isinstance(entry, dict) and entry.get("userId"):
                conn = db.get_garmin_connection_by_garmin_user_id(
                    str(entry["userId"]))
                if conn is not None:
                    db.delete_garmin_connection(conn["user_id"])
                    summary["ignored"] += 1

    entries = payload.get("activityFiles") or []
    if not isinstance(entries, list):
        summary["failed"] += 1
        return summary
    for entry in entries[:MAX_ENTRIES_PER_PING]:
        try:
            result = _process_entry(entry, http_client=http_client)
        except Exception:
            result = "failed"
        summary[result] = summary.get(result, 0) + 1
    return summary


def _process_entry(entry, http_client=None):
    if not isinstance(entry, dict):
        return "failed"
    if str(entry.get("fileType") or "").upper() != "FIT":
        return "ignored"  # Tsukiyo imports FIT; TCX/GPX files skipped
    activity_type = str(entry.get("activityType") or "").upper()
    if activity_type and activity_type not in RUNNING_TYPES:
        return "ignored"
    if not valid_callback_url(entry.get("callbackURL")):
        return "failed"
    conn = db.get_garmin_connection_by_garmin_user_id(
        str(entry.get("userId") or ""))
    if conn is None:
        return "ignored"  # unknown Garmin user: not ours to import
    user_id = conn["user_id"]
    filename = _filename_for(entry)
    if filename is None:
        return "failed"
    existing = {a["filename"] for a in db.get_activities_for_user(user_id)}
    if filename in existing:
        return "skipped"  # before download: the URL works only once
    data = _download_file(entry["callbackURL"], http_client=http_client)
    user = get_user_by_id(user_id) or {}
    return _import_fit_file(
        user_id, user.get("threshold_pace_s_per_km"), filename, data)
