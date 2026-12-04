"""COROS auto-sync polling: 15-minute background sync for connected users.

How it runs on Fly: a Fly scheduled Machine fires every 15 minutes
and does ONE thing - POST to /internal/auto-sync with a shared secret
(see `python -m app.auto_sync` below). That Machine is stateless on
purpose: the SQLite DB lives on the ultra_data volume, and a Fly
volume attaches to exactly one Machine, so no second Machine can
read it. The web Machine owns the volume, so the web app itself runs
the sync, in a background task, and answers 202 at once.

Opening Home also checks: when a connected user loads the dashboard
and their last sync (manual or auto) is more than 15 minutes old,
the dashboard kicks off the same background pass, so a run finished
minutes ago is usually there by the time the page loads. The check
is just a list call (cheap, no FIT quota); the pass itself still
skips already-imported activities, so checking often costs nothing.

Per-user behaviour:
  - Only users with a COROS connection and auto_sync_enabled set.
    Default is ON for connected users: the point of the slice is not
    having to press Sync now, and the 50-file daily COROS cap plus the
    skip-if-recently-synced rule below make that safe.
  - Skip a user synced (manual or auto) within the last 15 minutes.
  - last_auto_sync_at is stamped at the START of every attempt, and
    last_auto_sync_error records the first error (or NULL on success):
    a failed run never causes a retry storm, and a failure never
    touches last_synced_at (that still means "clean sync").
  - One user's failure never blocks the next user.
  - The same sync path as manual Sync now: same window, same caps,
    same sleep + fitness pull, same summary keys.

This module's top level imports stdlib only, so the scheduled
Machine's trigger starts fast without importing the web app.
Everything heavy (db, coros_sync) is imported lazily inside the
functions that run in the web process.
"""

import json
import os
import sys
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

AUTO_SYNC_INTERVAL = timedelta(minutes=15)
AUTO_SYNC_URL_ENV = "AUTO_SYNC_URL"
AUTO_SYNC_SECRET_ENV = "AUTO_SYNC_SECRET"
DEFAULT_AUTO_SYNC_URL = "https://ultra-dash.fly.dev/internal/auto-sync"
TRIGGER_TIMEOUT_S = 30

_RUNNING = threading.Lock()


def _parse_time(value):
    """An ISO timestamp string -> aware datetime, or None when the
    value is missing or unparseable (treated as 'never synced')."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def should_auto_sync(connection, now=None):
    """True when this connection is due an auto-sync: the toggle is on
    and neither a manual nor an auto sync ran within the last
    15 minutes."""
    if not connection.get("auto_sync_enabled", 1):
        return False
    if now is None:
        now = datetime.now(timezone.utc)
    latest = None
    for key in ("last_synced_at", "last_auto_sync_at"):
        parsed = _parse_time(connection.get(key))
        if parsed is not None and (latest is None or parsed > latest):
            latest = parsed
    if latest is not None and now - latest < AUTO_SYNC_INTERVAL:
        return False
    return True


def try_begin_auto_sync():
    """Take the in-process sync lock (non-blocking). False when a sync
    - manual or auto - is already running."""
    return _RUNNING.acquire(blocking=False)


def finish_auto_sync():
    """Release the in-process sync lock, if held."""
    if _RUNNING.locked():
        _RUNNING.release()


def run_auto_sync_all(now=None, client_factory=None, http_client=None):
    """Run one auto-sync pass over every connected user. Never raises:
    a per-user failure is recorded on that user's connection and the
    pass moves on; a DB failure is reported in the result instead.

    Returns {"attempted", "synced", "partial", "skipped", "failed",
    "details"} where each detail is {"status", "summary", "error"} and
    status is one of "synced" (clean run), "partial" (ran, but the
    sync reported errors - e.g. the FIT cap), "failed" (raised),
    "skipped" (synced within the last 15 minutes) or "disabled" (toggle off).
    """
    from app import db
    from app.coros_sync import sync_recent_activities

    if now is None:
        now = datetime.now(timezone.utc)
    result = {"attempted": 0, "synced": 0, "partial": 0, "skipped": 0,
              "failed": 0, "details": {}}
    try:
        connections = db.list_coros_connections()
    except Exception as exc:
        result["error"] = str(exc)
        return result
    for connection in connections:
        user_id = connection["user_id"]
        if not connection.get("auto_sync_enabled", 1):
            result["details"][user_id] = {"status": "disabled",
                                          "summary": None, "error": None}
            continue
        if not should_auto_sync(connection, now=now):
            result["skipped"] += 1
            result["details"][user_id] = {"status": "skipped",
                                          "summary": None, "error": None}
            continue
        result["attempted"] += 1
        # Stamp the attempt BEFORE running: even a crashed run counts
        # as attempted, so it cannot retry-storm for 15 minutes.
        db.record_auto_sync_attempt(user_id, now.isoformat(), None)
        try:
            summary = sync_recent_activities(
                user_id, client_factory=client_factory,
                http_client=http_client, today=now.date())
        except Exception as exc:
            db.record_auto_sync_attempt(user_id, now.isoformat(), str(exc))
            result["failed"] += 1
            result["details"][user_id] = {"status": "failed",
                                          "summary": None,
                                          "error": str(exc)}
            continue
        # A push nudge when runs actually arrived - silent when
        # nothing was new, and never allowed to break the sync.
        # Imported lazily like db and coros_sync above: this module's
        # top level stays stdlib-only so the trigger starts fast.
        if summary.get("imported"):
            from app.push import notify_sync_imported
            notify_sync_imported(user_id, summary["imported"])
        if summary.get("errors"):
            error = summary["errors"][0]
            db.record_auto_sync_attempt(user_id, now.isoformat(), error)
            result["partial"] += 1
            result["details"][user_id] = {"status": "partial",
                                          "summary": summary, "error": error}
        else:
            result["synced"] += 1
            result["details"][user_id] = {"status": "synced",
                                          "summary": summary, "error": None}
    return result


def trigger_auto_sync(url=None, secret=None, timeout=TRIGGER_TIMEOUT_S):
    """POST the 15-minute trigger to the web app. Returns {"ok", "status",
    "body"} and never raises on an HTTP failure; raises ValueError
    only when no secret is configured (the endpoint must never run
    unauthenticated)."""
    url = url or os.environ.get(AUTO_SYNC_URL_ENV, DEFAULT_AUTO_SYNC_URL)
    if secret is None:
        secret = os.environ.get(AUTO_SYNC_SECRET_ENV, "")
    if not secret:
        raise ValueError(
            f"set the {AUTO_SYNC_SECRET_ENV} secret "
            "(flyctl secrets set AUTO_SYNC_SECRET=...), then retry.")
    req = urllib.request.Request(
        url, data=b"", method="POST",
        headers={"Authorization": f"Bearer {secret}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", "replace")
            try:
                payload = json.loads(body)
            except ValueError:
                payload = {"raw": body}
            return {"ok": 200 <= resp.status < 300,
                    "status": resp.status, "body": payload}
    except urllib.error.HTTPError as exc:
        return {"ok": False, "status": exc.code,
                "body": exc.read().decode("utf-8", "replace")[:500]}
    except urllib.error.URLError as exc:
        return {"ok": False, "status": None, "body": str(exc)}


def main(argv=None):
    """CLI entry for the Fly scheduled Machine. Exit 0 when the web
    app accepted the trigger (202 started, or already-running), 1 when
    the trigger failed - the next run retries in 15 minutes, Fly does not
    restart it (--restart no)."""
    try:
        result = trigger_auto_sync()
    except ValueError as exc:
        print(f"auto-sync trigger: {exc}", file=sys.stderr)
        return 2
    print(f"auto-sync trigger: HTTP {result['status']} {result['body']}")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())