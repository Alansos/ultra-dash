"""COROS sync: pull recent activities from the user's COROS account via
the MCP server and import them through the same pipeline as a manual
FIT upload (parse_fit -> NGP/rTSS -> insert_activity).

Flow (manual "Sync now" button; no background polling yet):
  1. Load the stored connection; refresh the access token if it is
     expired (COROS rotates the refresh token on every refresh).
  2. List activities in the window since the last sync (first sync: the
     last 30 days), in 7-day chunks, via querySportRecords. A failed
     list call ends the sync: with no list there is nothing to download.
     On every sync the last 7 days are ALSO re-listed (one extra chunk),
     as a safety net: the window is computed from the last sync's date,
     so a run that reached COROS's cloud after that sync - or on the
     same calendar date as it - is never in the window and would
     otherwise be lost forever. Re-listed activities that are already
     imported are skipped by filename with no download, so the re-list
     costs one list call and no quota.
  3. For each listed activity: skip it with no download at all when
     coros_<labelId>.fit is already imported (that is what saves the
     50-file daily quota). Otherwise download its FIT file by
     labelId+sportType and import it. One bad download does not abort
     the sync: it counts as failed, records the error, and the sync
     moves on to the next activity. One exception: a download that
     fails with the daily FIT cap ('limit'/'quota' in the error) stops
     the sync right there instead of failing every remaining record
     the same way. At most 40 downloads per sync, so
     a manual retry the same day still works.
  4. The filename is coros_<labelId>.fit, so a second sync of the same
     activity is a no-op: INSERT OR IGNORE + an explicit filename check
     count it as "skipped", never a duplicate row.

Do NOT download by date range: downloadActivityFitFiles with
startDate/endDate fails live on COROS's side with a "tool call
anomalies detected" error (seen for both 30-day and 7-day ranges,
2026-11-27). The list-then-download-by-labelId flow is the only
download path that works live.

Token storage is Fernet-encrypted in SQLite (see
app/token_crypto.py). Tokens are never rendered in templates or logs.
"""

import secrets
import tempfile
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from app import db
from app.coros_mcp import MAX_FILES_PER_SYNC, CorosMcpClient, CorosMcpError
from app.coros_oauth import CorosOAuthError, refresh_tokens, token_expired
from app.token_crypto import TokenCryptoError
from app.fit_parser import parse_fit
from app.metrics import day_chunks_json, descent_columns, fade_columns, normalized_graded_pace, rtss
from app.workout_course import (WorkoutCourseError, build_course,
                                classify_target_text,
                                parse_schedule_date)
UPLOAD_DIR = Path(__file__).resolve().parent.parent / "data" / "uploads"

FIRST_SYNC_DAYS = 30
CHUNK_DAYS = 7
LIST_LIMIT = 20  # querySportRecords default; the proven live call used 20
DOWNLOAD_LIMIT = 5  # one activity has one FIT file; 5 leaves headroom
# Serializes workout pushes in this process: two simultaneous push
# clicks must not both pass the ledger check and create two library
# copies. Pushes are rare and short, so one lock for all is fine.
_PUSH_LOCK = threading.Lock()


class CorosNotConnected(Exception):
    """The user has not connected a COROS account (yet)."""


class CorosSyncError(Exception):
    """The sync could not run (auth dead, COROS unreachable, ...)."""


class CorosWorkoutAlreadyPushed(CorosSyncError):
    """This saved workout is already on the COROS schedule.

    Raised instead of pushing again: createScheduledWorkout has no
    documented duplicate protection, so the local ledger is the guard
    against a second copy on the watch."""


def _ensure_access_token(connection, http_client=None):
    """Return a valid access token, refreshing first if it is expired.
    Saves rotated tokens. Raises CorosSyncError when refresh fails."""
    tokens = {
        "access_token": connection["access_token"],
        "refresh_token": connection.get("refresh_token"),
        "expires_at": connection.get("expires_at"),
    }
    if not token_expired(tokens):
        return tokens["access_token"]
    if not tokens["refresh_token"]:
        raise CorosSyncError(
            "Your COROS connection expired and there is no refresh token - "
            "please reconnect your account.")
    try:
        fresh = refresh_tokens(connection["client_id"], tokens["refresh_token"],
                               http_client=http_client)
    except CorosOAuthError as exc:
        raise CorosSyncError(
            f"Could not refresh your COROS login ({exc}) - please reconnect "
            "your account.") from exc
    try:
        db.save_coros_connection(connection["user_id"], fresh,
                                 connection["client_id"], connection.get("redirect_uri"))
    except TokenCryptoError as exc:
        raise CorosSyncError(
            "Could not save your refreshed COROS login - token encryption "
            "is not set up (set TOKEN_ENCRYPTION_KEY on the server first).") from exc
    return fresh["access_token"]


def _push_saved_workout_to_coros(user_id, workout_id, chosen_date,
                                client_factory=None, http_client=None,
                                today=None):
    """Push one saved builder workout to the COROS schedule.

    Flow: build + validate the course locally, save it to the COROS
    workout library (createSingleWorkout) unless a library id is
    already recorded, then schedule that library workout on the
    chosen date (scheduleWorkout). Going through the library is the
    duplicate guard: COROS documents that scheduling the same library
    workout on the same day again adds no second copy, while
    createScheduledWorkout has no documented protection. The local
    ledger is the first guard - an already-scheduled workout raises
    CorosWorkoutAlreadyPushed and nothing is sent.

    The library id is stored the moment COROS returns it, before the
    schedule call, so a retry after a schedule failure reuses the
    same library workout. Any failure leaves the saved workout intact
    and retryable. Returns the updated workout row.

    client_factory(access_token) is injectable for tests, same as the
    activity sync. Raises CorosNotConnected, CorosSyncError, or
    WorkoutCourseError (a ValueError with a user-facing message)."""
    workout = db.get_saved_workout(user_id, workout_id)
    if workout is None:
        raise CorosSyncError("That workout was not found.")
    day = parse_schedule_date(chosen_date, today=today)
    if workout.get("coros_scheduled"):
        raise CorosWorkoutAlreadyPushed(
            f"This workout is already on your COROS schedule for "
            f"{workout['date']}. It was not pushed again, so there is "
            "no duplicate on your watch.")
    course = build_course(workout.get("name"), workout.get("description"),
                          workout.get("sport"), workout.get("steps"))
    connection = db.get_coros_connection(user_id)
    if connection is None:
        raise CorosNotConnected(
            "Connect your COROS account first, then push the workout.")
    access_token = _ensure_access_token(connection, http_client=http_client)
    if client_factory is None:
        def client_factory(token, _http_client=http_client):
            return CorosMcpClient(token, http_client=_http_client)
    client = client_factory(access_token)
    library_id = workout.get("coros_library_workout_id")
    try:
        client.initialize()
        if not library_id:
            created = client.create_single_workout(course)
            library_id = created.get("workout_id")
            if not library_id:
                raise CorosSyncError(
                    "COROS answered the library save but did not return "
                    "a workout id, so Tsukiyo cannot schedule it safely. "
                    "Check your COROS workout library before retrying - "
                    "a copy may already be there. Your saved workout "
                    "here is unchanged.")
            db.set_saved_workout_coros_library(
                user_id, workout_id, library_id)
        try:
            scheduled = client.schedule_workout(
                library_id, day, today=today)
        except CorosMcpError as exc:
            raise CorosSyncError(
                f"COROS saved the workout to your library but could "
                f"not schedule it: {exc} Your saved workout is still "
                "here - retry the push and it will reuse the library "
                "copy instead of making another one.") from exc
    except CorosMcpError as exc:
        raise CorosSyncError(
            f"COROS push failed: {exc} Your saved workout is still "
            "here and can be pushed again.") from exc
    finally:
        close = getattr(client, "close", None)
        if callable(close):
            close()
    db.set_saved_workout_scheduled(
        user_id, workout_id, day.isoformat(),
        coros_library_workout_id=library_id,
        coros_scheduled_id=scheduled.get("id_in_plan"))
    db.log_event(user_id, "coros_workout_push")
    return db.get_saved_workout(user_id, workout_id)


def push_saved_workout_to_coros(user_id, workout_id, chosen_date,
                                client_factory=None, http_client=None,
                                today=None):
    """Push a saved workout to COROS (see _push_saved_workout_to_coros).

    Serialized with a process lock so a double-click or two tabs
    cannot race past the duplicate guard."""
    with _PUSH_LOCK:
        return _push_saved_workout_to_coros(
            user_id, workout_id, chosen_date,
            client_factory=client_factory, http_client=http_client,
            today=today)


# ---------------------------------------------------------------------------
# Plan push (Slice C): every upcoming day of the active plan
# ---------------------------------------------------------------------------

PLAN_PUSH_WINDOW_DAYS = 90


def normalize_plan_steps(day):
    """Plan steps made pushable, plus plain notes about any change.

    Descriptive effort targets from AI/coach plans ("easy jog",
    "conversational pace", "RPE 6") cannot be enforced by COROS.
    They are removed from the step target, preserved verbatim in
    the workout description notes, and sent with no invented zone
    or pace. Structured targets pass through. Unknown targets also
    pass through so the course builder can reject them explicitly
    instead of silently changing a maximal/ambiguous instruction.

    COROS trail-running workouts cannot use a time target (distance,
    climb, or open-ended only), but AI and coach plans often write
    trail steps as durations. A duration-only trail step becomes
    open-ended on the watch - the athlete laps it when the planned
    time is up - and the change is reported, never silent. Steps
    that already carry a distance are left alone: the course builder
    prefers distance for trail. Returns (steps, notes)."""
    steps = [dict(step) for step in day.get("steps") or []
             if isinstance(step, dict)]
    notes = []
    for index, step in enumerate(steps, start=1):
        target = step.get("target")
        if classify_target_text(target) == "descriptive":
            step["target"] = None
            notes.append(
                f"Step {index} target {target.strip()!r} is kept "
                "as descriptive guidance; no COROS intensity "
                "target was invented for it.")
    if (day.get("sport") or "run") != "trail":
        return steps, notes
    for step in steps:
        duration = step.get("duration_min")
        if duration is None and step.get("duration_s") is not None:
            duration = round(step["duration_s"] / 60)
        has_distance = (step.get("distance_km") is not None
                        or step.get("distance_m") is not None
                        or step.get("climb_m") is not None
                        or step.get("free"))
        if duration is not None and not has_distance:
            step.pop("duration_min", None)
            step.pop("duration_s", None)
            step["free"] = True
            notes.append(
                f"The {step.get('type', 'training')} step was planned "
                f"as {duration} min; COROS trail steps cannot use "
                "time, so it is open-ended on the watch - press lap "
                "when the time is up.")
    return steps, notes


def _plan_day_description(plan_name, day, notes):
    kind = (day.get("kind") or "training").replace("_", " ")
    parts = [f"{kind.capitalize()} day from {plan_name}."]
    parts.extend(notes)
    return " ".join(parts)[:1000]


def _prepare_plan_push(user_id, today=None):
    """Classify and locally build every active-plan day.

    This is the single eligibility/normalization/course-building
    path shared by the real push and the dry-run check. It reads
    Tsukiyo's plan/ledger only: no COROS connection, network call,
    or database write happens here.
    """
    if today is None:
        today = date.today()
    plan = db.get_training_plan(user_id)
    if plan is None:
        raise CorosSyncError(
            "No training plan yet. Generate or import a plan first, "
            "then push it to COROS.")
    days = db.list_plan_days(user_id, plan["id"])
    summary = {"pushed": [], "ready": [], "already": [], "rest": [],
               "strength": [], "past": [], "outside_window": [],
               "failed": [], "blocked": [], "normalized": [],
               "adjusted": []}
    pending = []
    window_end = today + timedelta(days=PLAN_PUSH_WINDOW_DAYS)
    for day in days:
        entry = {"date": day["date"], "name": day.get("name") or ""}
        if day.get("kind") == "rest":
            summary["rest"].append(entry)
            continue
        if day.get("kind") == "strength":
            summary["strength"].append(entry)
            continue
        try:
            day_date = date.fromisoformat(day["date"])
        except (TypeError, ValueError):
            blocked = dict(entry, error="This day has an unreadable date.")
            summary["failed"].append(blocked)
            summary["blocked"].append(blocked)
            continue
        if day.get("coros_scheduled"):
            summary["already"].append(entry)
            continue
        if day_date < today:
            summary["past"].append(entry)
            continue
        if day_date > window_end:
            summary["outside_window"].append(entry)
            continue
        try:
            steps, notes = normalize_plan_steps(day)
            course = build_course(
                day.get("name"),
                _plan_day_description(
                    plan.get("name") or "your plan", day, notes),
                day.get("sport"), steps)
        except WorkoutCourseError as exc:
            blocked = dict(entry, error=str(exc))
            summary["failed"].append(blocked)
            summary["blocked"].append(blocked)
            continue
        ready = dict(entry, notes=notes)
        summary["ready"].append(ready)
        if notes:
            summary["normalized"].append(ready)
            summary["adjusted"].append(ready)
        pending.append({
            "day": day, "date": day_date, "entry": entry,
            "notes": notes, "course": course,
        })
    return plan, summary, pending


def check_plan_push(user_id, today=None):
    """Dry-run the active plan's COROS push.

    Returns the shared classification summary. This deliberately
    does not load a COROS connection, create a client, call the
    network, or write the push ledger. It proves only that
    Tsukiyo-side eligibility, normalization, and course payloads
    are valid; live COROS acceptance, token validity, and watch
    sync can only be proven by the real push.
    """
    _plan, summary, _pending = _prepare_plan_push(
        user_id, today=today)
    return summary


def plan_push_dry_run_text(summary):
    """Plain-English dry-run result for the calendar."""
    ready = summary.get("ready") or []
    adjusted = summary.get("adjusted") or []
    blocked = summary.get("blocked") or []
    parts = [
        "COROS push check (dry run - nothing was sent): "
        f"{len(ready)} workout(s) ready to push, "
        f"{len(summary.get('already') or [])} already pushed, "
        f"{len(adjusted)} adjusted for COROS, "
        f"{len(summary.get('past') or [])} past, "
        f"{len(summary.get('outside_window') or [])} outside the "
        "90-day window, "
        f"{len(summary.get('rest') or [])} rest, "
        f"{len(summary.get('strength') or [])} strength, and "
        f"{len(blocked)} blocked."
    ]
    for item in adjusted:
        notes = " ".join(item.get("notes") or [])
        parts.append(
            f"Adjusted {item['date']} ({item['name']}): {notes}")
    for item in blocked:
        parts.append(
            f"Blocked {item['date']} ({item['name']}): "
            f"{item['error']}")
    parts.append(
        "This check proves Tsukiyo can build valid COROS workout "
        "payloads only. It does not prove COROS will accept them, "
        "that your COROS login/token is valid, or that your watch "
        "will sync.")
    return " ".join(parts)


def _push_plan_to_coros(user_id, client_factory=None, http_client=None,
                        today=None):
    """Push the active plan's upcoming days to the COROS schedule.

    Eligibility, normalization, and course building come from
    _prepare_plan_push, the same path as check_plan_push. Only
    ready days reach COROS, through the library+schedule flow so
    the duplicate guard holds per day.
    """
    if today is None:
        today = date.today()
    _plan, summary, pending = _prepare_plan_push(user_id, today=today)
    if not pending:
        return summary
    connection = db.get_coros_connection(user_id)
    if connection is None:
        raise CorosNotConnected(
            "Connect your COROS account first, then push the plan. "
            f"{len(pending)} workout(s) are ready to push.")
    access_token = _ensure_access_token(
        connection, http_client=http_client)
    if client_factory is None:
        def client_factory(token, _http_client=http_client):
            return CorosMcpClient(token, http_client=_http_client)
    client = client_factory(access_token)
    try:
        try:
            client.initialize()
        except CorosMcpError as exc:
            raise CorosSyncError(
                f"Could not reach COROS to push the plan: {exc} "
                "Nothing was pushed; try again.") from exc
        for item in pending:
            day = item["day"]
            entry = item["entry"]
            try:
                library_id = day.get("coros_library_workout_id")
                if not library_id:
                    created = client.create_single_workout(item["course"])
                    library_id = created.get("workout_id")
                    if not library_id:
                        raise CorosSyncError(
                            "COROS saved the workout to your library "
                            "but did not return a workout id, so it "
                            "cannot be scheduled safely. Check your "
                            "COROS library before retrying - a copy "
                            "may already be there.")
                    db.set_plan_day_coros_library(
                        user_id, day["id"], library_id)
                scheduled = client.schedule_workout(
                    library_id, item["date"], today=today)
            except (CorosMcpError, CorosSyncError,
                    WorkoutCourseError) as exc:
                failed = dict(entry, error=str(exc))
                summary["failed"].append(failed)
                summary["blocked"].append(failed)
                continue
            db.set_plan_day_scheduled(
                user_id, day["id"],
                coros_library_workout_id=library_id,
                coros_scheduled_id=scheduled.get("id_in_plan"))
            summary["pushed"].append(entry)
    finally:
        close = getattr(client, "close", None)
        if callable(close):
            close()
    if summary["pushed"]:
        db.log_event(user_id, "coros_plan_push")
    return summary


def push_plan_to_coros(user_id, client_factory=None, http_client=None,
                       today=None):
    """Push the active plan to COROS (see _push_plan_to_coros).

    Serialized with the same lock as single-workout pushes so two
    clicks cannot race past the per-day ledger checks."""
    with _PUSH_LOCK:
        return _push_plan_to_coros(
            user_id, client_factory=client_factory,
            http_client=http_client, today=today)


def plan_push_summary_text(summary):
    """A plan push result as one plain message for the calendar."""
    parts = []
    pushed = len(summary.get("pushed") or [])
    if pushed:
        parts.append(
            f"Pushed {pushed} workout(s) to your COROS schedule.")
    already = len(summary.get("already") or [])
    if already:
        parts.append(
            f"{already} day(s) were already on the watch and were "
            "not pushed again.")
    outside = summary.get("outside_window") or []
    if outside:
        parts.append(
            f"{len(outside)} day(s) are outside COROS's 90-day "
            "window and will push when they come into range - push "
            "again closer to those dates.")
    past = summary.get("past") or []
    if past:
        parts.append(f"{len(past)} past day(s) were skipped.")
    strength = len(summary.get("strength") or [])
    if strength:
        parts.append(
            f"{strength} strength day(s) stay on the Tsukiyo "
            "calendar; COROS workouts cover run, cycle, and trail "
            "only.")
    rest = len(summary.get("rest") or [])
    if rest:
        parts.append(f"{rest} rest day(s) need no push.")
    failed = summary.get("failed") or []
    if failed:
        first = failed[0]
        parts.append(
            f"{len(failed)} day(s) failed, starting with "
            f"{first['date']} ({first['name']}): {first['error']} "
            "Push again to retry just the missing days.")
    pushed_keys = {(d.get("date"), d.get("name"))
                   for d in summary.get("pushed") or []}
    normalized = [d for d in summary.get("normalized") or []
                  if (d.get("date"), d.get("name")) in pushed_keys]
    if normalized:
        parts.append(
            f"{len(normalized)} day(s) had step(s) adjusted for "
            "COROS; the original guidance is preserved in the "
            "workout description on the watch.")
    if not parts:
        return "Nothing to push: every plan day is already handled."
    return " ".join(parts)


def _is_fit_limit_error(exc):
    """True when a COROS error looks like the daily FIT-download cap.
    COROS publishes no error code for it, so this matches the error
    text: 'limit', 'quota', or 'too many'. A limit error means every
    further download in this sync would fail the same way, so the
    sync stops right there instead of failing each remaining record."""
    msg = str(exc).lower()
    return "limit" in msg or "quota" in msg or "too many" in msg


def _sync_window(connection, today, days=FIRST_SYNC_DAYS):
    """(start, end) dates for this sync. First sync: the last `days` days.
    Later syncs: from the day after the last sync, so nothing is missed."""
    end = today
    last = connection.get("last_synced_at")
    if last:
        try:
            start = datetime.fromisoformat(last).date() + timedelta(days=1)
        except ValueError:
            start = end - timedelta(days=days)
        if start > end:
            start = end
    else:
        start = end - timedelta(days=days)
    return start, end


def _chunks(start, end, chunk_days=CHUNK_DAYS):
    """Split a date range into chunk_days-long (start, end) pairs."""
    cursor = start
    while cursor <= end:
        chunk_end = min(cursor + timedelta(days=chunk_days - 1), end)
        yield cursor, chunk_end
        cursor = chunk_end + timedelta(days=1)


def _enrich_with_metrics(parsed, threshold_s_per_km):
    """Same NGP/rTSS/fade/day-chunk computation as the manual upload route."""
    ngp = normalized_graded_pace(parsed.get("points") or [])
    parsed["ngp_s_per_km"] = ngp
    parsed["rtss"] = rtss(parsed["duration_s"], ngp, threshold_s_per_km)
    parsed.update(fade_columns(parsed.get("points") or [],
                               parsed["distance_km"], parsed["duration_s"]))
    parsed.update(descent_columns(parsed.get("points") or []))
    parsed["day_chunks"] = day_chunks_json(parsed.get("points") or [],
                                           parsed["start_time"], threshold_s_per_km)
    return parsed


def _filename_for(label_id, parsed):
    """Stable filename so re-syncs dedupe: prefer the COROS activity id,
    fall back to the run's start time."""
    if label_id:
        return f"coros_{label_id}.fit"
    slug = parsed["start_time"].replace("-", "").replace(":", "")[:15]
    return f"coros_{slug}.fit"


def _import_fit_file(user_id, threshold_s_per_km, filename, data):
    """Write FIT bytes to uploads, parse, enrich, insert. Returns
    'imported', 'skipped' (already in the DB), or 'failed'.

    The file lands in the user's own folder (uploads/<user_id>/):
    COROS filenames are predictable (coros_<labelId>.fit), and in the
    old flat layout one user's import could overwrite another user's
    stored run (Dec 11 audit, High 1). Enrichment runs before the
    file is moved into place, and the move only happens when the row
    actually inserted - a failure deletes only the temp file, never
    a stored run."""
    existing = {a["filename"] for a in db.get_activities_for_user(user_id)}
    if filename in existing:
        return "skipped"
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    tmp = UPLOAD_DIR / f".coros-tmp-{secrets.token_hex(8)}.fit"
    tmp.write_bytes(data)
    try:
        parsed = parse_fit(str(tmp))
    except ValueError:
        tmp.unlink(missing_ok=True)
        return "failed"
    filename = _filename_for(None, parsed) if filename is None else filename
    if filename in existing:
        tmp.unlink(missing_ok=True)
        return "skipped"
    try:
        _enrich_with_metrics(parsed, threshold_s_per_km)
    except Exception:
        tmp.unlink(missing_ok=True)
        return "failed"
    if not db.insert_activity(filename, parsed, user_id):
        tmp.unlink(missing_ok=True)
        return "skipped"
    dest = db.upload_path(UPLOAD_DIR, user_id, filename)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp.replace(dest)  # replace, not rename: on Windows rename() fails when
    # the target already exists (e.g. re-sync after deleting the DB while
    # the file is still in uploads/); replace() overwrites on both platforms.
    return "imported"


def sync_recent_activities(user_id, client_factory=None, http_client=None,
                           days=FIRST_SYNC_DAYS, max_files=MAX_FILES_PER_SYNC,
                           today=None):
    """Sync the user's recent COROS activities. Returns a summary dict:
    {"imported": n, "skipped": n, "failed": n, "errors": [str, ...]}.

    client_factory(access_token) -> an object with initialize(),
    list_activities(start_date, end_date, limit),
    download_fit_files(label_id, sport_type, limit) and
    download_file_bytes(url). query_sleep_data(start_date, end_date)
    is optional: when the client has it, the same sync also pulls the
    user's sleep nights for the last 7 days - always, not just for the
    sync window, so a night missed because a sync ran before the data
    was ready is picked up the next day (a sleep failure never fails
    the activity sync - it is recorded in summary["sleep_errors"]).
    query_hrv_data is likewise optional: when the client has it, the
    sync also pulls nightly HRV for the last 7 days in the same way
    (querySleepHrv caps at 7 days per call) and stores it
    (an HRV failure is recorded in summary["hrv_errors"] and never
    fails the activity sync).
    On every sync the last 7 days of activities are also re-listed in
    addition to the sync window, so a run the window missed (it
    reached COROS's cloud after the last sync, or on the same
    calendar date as it) is picked up on the next sync; already
    imported activities are skipped by filename with no download.
    query_fitness_assessment is likewise optional: when the client
    has it, the sync also pulls the COROS fitness assessment and
    stores the flat 50K prediction (a fitness failure is recorded
    in summary["fitness_errors"] and never fails the activity sync).
    Tests inject a fake; the default builds a real CorosMcpClient.
    Raises CorosNotConnected when no COROS account is linked,
    CorosSyncError when auth is dead or COROS is unreachable.
    """
    from app.auth import get_user_by_id

    if today is None:
        today = date.today()
    connection = db.get_coros_connection(user_id)
    if connection is None:
        raise CorosNotConnected("Connect your COROS account first.")
    user = get_user_by_id(user_id)
    if user is None:
        raise CorosSyncError("User not found.")
    threshold = user.get("threshold_pace_s_per_km")

    access_token = _ensure_access_token(connection, http_client=http_client)
    if client_factory is None:
        def client_factory(token, _http_client=http_client):
            return CorosMcpClient(token, http_client=_http_client)
    client = client_factory(access_token)

    summary = {"imported": 0, "skipped": 0, "failed": 0, "errors": [],
               "sleep_nights": 0, "sleep_errors": [], "hrv_nights": 0,
               "hrv_errors": [], "fitness_errors": []}
    start, end = _sync_window(connection, today, days=days)
    existing = {a["filename"] for a in db.get_activities_for_user(user_id)}
    downloads = 0
    limit_reached = False
    # The window chunks first, then the last-7-days safety net chunk.
    # The re-list overlaps the window whenever the window already
    # covers recent days, so records are deduped by label id (or, for
    # the rare record with no id, by date + sport + distance +
    # duration) and a record listed twice in one sync is counted once.
    chunks = list(_chunks(start, end))
    relist_start = today - timedelta(days=CHUNK_DAYS - 1)
    for chunk in _chunks(relist_start, end):
        if chunk not in chunks:
            chunks.append(chunk)
    seen = set()
    try:
        client.initialize()
        for chunk_start, chunk_end in chunks:
            if downloads >= max_files or limit_reached:
                break
            try:
                records = client.list_activities(
                    start_date=chunk_start.strftime("%Y%m%d"),
                    end_date=chunk_end.strftime("%Y%m%d"),
                    limit=LIST_LIMIT,
                )
            except CorosMcpError as exc:
                summary["errors"].append(str(exc))
                break
            for record in records:
                if downloads >= max_files or limit_reached:
                    break
                label_id = record.get("label_id")
                # A record listed twice in this sync (window chunk and
                # re-list chunk overlap) is processed once only.
                key = label_id
                if key is None:
                    key = ("no-id", record.get("date"),
                           record.get("sport_type"),
                           record.get("distance_km"),
                           record.get("duration_s"))
                if key in seen:
                    continue
                seen.add(key)
                if not label_id:
                    # Without an id there is nothing to download by, and
                    # the date-range download path is broken on COROS's
                    # side, so this record cannot be imported at all.
                    summary["failed"] += 1
                    summary["errors"].append(
                        "COROS listed an activity with no id; skipping it.")
                    continue
                filename = f"coros_{label_id}.fit"
                if filename in existing:
                    # Already imported: skip the download entirely, which
                    # is what saves the 50-file daily quota.
                    summary["skipped"] += 1
                    continue
                try:
                    files = client.download_fit_files(
                        label_id=label_id,
                        sport_type=record.get("sport_type"),
                        limit=DOWNLOAD_LIMIT,
                    )
                except CorosMcpError as exc:
                    summary["failed"] += 1
                    summary["errors"].append(str(exc))
                    if _is_fit_limit_error(exc):
                    # The daily FIT cap is spent: stop now instead
                    # of failing every remaining record the same way.
                        limit_reached = True
                        break
                    continue
                downloads += 1
                if not files:
                    summary["failed"] += 1
                    summary["errors"].append(
                        f"COROS returned no FIT file for activity {label_id}.")
                    continue
                item = files[0]
                data = item.get("data")
                if data is None and item.get("url"):
                    try:
                        data = client.download_file_bytes(item["url"])
                    except CorosMcpError as exc:
                        summary["failed"] += 1
                        summary["errors"].append(str(exc))
                        if _is_fit_limit_error(exc):
                            limit_reached = True
                            break
                        continue
                if data is None:
                    summary["failed"] += 1
                    summary["errors"].append(
                        "COROS returned a file with no data and no download link.")
                    continue
                outcome = _import_fit_file(user_id, threshold, filename, data)
                summary[outcome] += 1
                if outcome == "imported":
                    existing.add(filename)
        _sync_sleep(client, user_id, today, summary)
        _sync_hrv(client, user_id, today, summary)
        _sync_fitness(client, user_id, summary)
    finally:
        close = getattr(client, "close", None)
        if callable(close):
            close()

    if not summary["errors"]:
        db.set_coros_last_synced(user_id, datetime.now(timezone.utc).isoformat())
    # First-party analytics: one row per completed sync, whether it
    # was started by the Sync button, sync-on-open, or the schedule.
    db.log_event(user_id, "coros_sync")
    return summary


def _sync_sleep(client, user_id, today, summary):
    """Pull sleep nights for the last 7 days and store them.

    Always the last 7 days (today - 6 days through today), never just
    the sync window: a night can be missing from the window when a
    sync ran before the data was ready (e.g. an hourly auto-sync at
    3am while the user is still asleep), and upsert is idempotent, so
    re-fetching nights already stored just overwrites them.

    A sleep failure is recorded, never raised: the activity sync
    already ran, and a bad sleep call must not fail it or block the
    last-synced update. A client without query_sleep_data (older
    fakes) simply skips sleep.
    """
    fetch = getattr(client, "query_sleep_data", None)
    if fetch is None:
        return
    start = today - timedelta(days=CHUNK_DAYS - 1)
    nights = []
    for chunk_start, chunk_end in _chunks(start, today):
        try:
            nights.extend(fetch(
                start_date=chunk_start.strftime("%Y%m%d"),
                end_date=chunk_end.strftime("%Y%m%d"),
            ))
        except CorosMcpError as exc:
            summary["sleep_errors"].append(str(exc))
            return
    if nights:
        db.upsert_sleep(user_id, nights)
        summary["sleep_nights"] = len({n["date"] for n in nights})


def _sync_hrv(client, user_id, today, summary):
    """Pull nightly HRV for the last 7 days and store it.

    Always the last 7 days (today - 6 days through today), never just
    the sync window - same reason as _sync_sleep: a night can be
    missing from the window when a sync ran before the data was
    ready, and upsert is idempotent, so re-fetching rows already
    stored just overwrites them.

    Same shape as _sync_sleep: an HRV failure is recorded, never
    raised, and a client without query_hrv_data (older fakes)
    simply skips HRV. querySleepHrv caps at 7 days per call, so the
    range is fetched in the same 7-day chunks as sleep.
    """
    fetch = getattr(client, "query_hrv_data", None)
    if fetch is None:
        return
    start = today - timedelta(days=CHUNK_DAYS - 1)
    rows = []
    for chunk_start, chunk_end in _chunks(start, today):
        try:
            rows.extend(fetch(
                start_date=chunk_start.strftime("%Y%m%d"),
                end_date=chunk_end.strftime("%Y%m%d"),
            ))
        except CorosMcpError as exc:
            summary["hrv_errors"].append(str(exc))
            return
    if rows:
        db.upsert_hrv(user_id, rows)
        summary["hrv_nights"] = len({r["date"] for r in rows})


def _sync_fitness(client, user_id, summary):
    """Pull the COROS fitness assessment and store the flat 50K
    prediction with it.

    A fitness failure is recorded, never raised: the activity sync
    already ran, and a bad fitness call must not fail it or block
    the last-synced update. A client without
    query_fitness_assessment (older fakes) simply skips fitness.
    """
    from app.metrics import predict_50k

    fetch = getattr(client, "query_fitness_assessment", None)
    if fetch is None:
        return
    try:
        fitness = fetch()
    except CorosMcpError as exc:
        summary["fitness_errors"].append(str(exc))
        return
    db.upsert_fitness_assessment(user_id, fitness, predict_50k(fitness))



def sync_summary_text(summary):
    """One line for the dashboard after a sync."""
    parts = []
    if summary["imported"]:
        parts.append(f"{summary['imported']} new run{'s' if summary['imported'] != 1 else ''} from COROS")
    if summary["skipped"]:
        parts.append(f"{summary['skipped']} already imported")
    if summary["failed"]:
        parts.append(f"{summary['failed']} failed")
    if summary.get("sleep_nights"):
        nights = summary["sleep_nights"]
        parts.append(f"{nights} night{'s' if nights != 1 else ''} of sleep")
    if summary.get("hrv_nights"):
        nights = summary["hrv_nights"]
        parts.append(f"HRV for {nights} night{'s' if nights != 1 else ''}")
    if not parts:
        return "COROS sync: nothing new since your last sync."
    text = "COROS sync: " + ", ".join(parts) + "."
    if summary["errors"]:
        text += " " + summary["errors"][0]
    if summary.get("sleep_errors"):
        text += " Sleep sync failed: " + summary["sleep_errors"][0]
    if summary.get("hrv_errors"):
        text += " HRV sync failed: " + summary["hrv_errors"][0]
    if summary.get("fitness_errors"):
        text += " Fitness sync failed: " + summary["fitness_errors"][0]
    return text

def _label_id_for_filename(filename):
    """The COROS labelId embedded in 'coros_<labelId>.fit', or None
    when the filename is not a COROS file (a manual GPX/FIT upload
    keeps its original name, and COROS never had it)."""
    name = Path(filename or "").name
    if name.startswith("coros_") and name.endswith(".fit"):
        label = name[len("coros_"):-len(".fit")]
        return label or None
    return None


def _list_sport_types(client, start, end):
    """{label_id: sport_type} for the user's COROS activities in the
    window, listed in 7-day chunks exactly like sync_recent_activities.

    The backfill needs this because COROS requires sportType with
    labelId on downloadActivityFitFiles and the DB stores no sport
    type. Raises CorosSyncError when a list call fails: with no list
    there is no way to learn a sport type, so the run cannot proceed."""
    sport_types = {}
    for chunk_start, chunk_end in _chunks(start, end):
        try:
            records = client.list_activities(
                start_date=chunk_start.strftime("%Y%m%d"),
                end_date=chunk_end.strftime("%Y%m%d"),
                limit=LIST_LIMIT,
            )
        except CorosMcpError as exc:
            raise CorosSyncError(
                "Could not list COROS activities to find sport types: "
                f"{exc}") from exc
        for record in records:
            label_id = record.get("label_id")
            sport_type = record.get("sport_type")
            if label_id and sport_type is not None:
                sport_types[label_id] = sport_type
    return sport_types


def backfill_missing_uploads(user_id, client_factory=None, http_client=None,
                             max_files=MAX_FILES_PER_SYNC, today=None):
    """Re-download FIT files for DB activities whose file is missing
    from UPLOAD_DIR. Returns {"restored", "skipped", "failed",
    "limit_reached", "errors"}.

    Why this exists: uploads/ used to live outside the Fly volume, so
    a deploy wiped every stored file while the DB rows survived. The
    regular sync never re-downloads a DB-known activity, so the files
    stay missing until this runs. It only writes bytes - the DB is
    never touched, so a restored file can never duplicate a row.

    Only coros_<labelId>.fit files can be restored: the labelId is in
    the filename. COROS requires sportType alongside labelId on
    downloadActivityFitFiles, and the DB stores no sport type, so the
    run lists the user's activities first - in 7-day chunks from the
    oldest missing activity's start date (or the last 30 days when no
    start date parses) to today - and downloads each missing file by
    labelId+sportType. An activity COROS no longer lists cannot be
    restored: it counts as failed and the run moves on without ever
    guessing a sport type. A failed list call aborts the whole run:
    with no list there is nothing to download by. Manual/GPX uploads
    are skipped (COROS never had them) and present files are skipped,
    and when nothing is missing no COROS call is made at all. A daily
    FIT-cap error stops the run (limit_reached) instead of failing
    every remaining file, and at most max_files are downloaded per
    run."""
    if today is None:
        today = date.today()
    connection = db.get_coros_connection(user_id)
    if connection is None:
        raise CorosNotConnected("Connect your COROS account first.")
    access_token = _ensure_access_token(connection, http_client=http_client)
    if client_factory is None:
        def client_factory(token, _http_client=http_client):
            return CorosMcpClient(token, http_client=_http_client)
    client = client_factory(access_token)
    summary = {"restored": 0, "skipped": 0, "failed": 0,
               "limit_reached": False, "errors": []}
    downloads = 0
    try:
        client.initialize()
        UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
        # First pass: sort the DB rows into skipped (not a COROS
        # file, or the file is already there) and missing.
        missing = []
        for activity in db.get_activities_for_user(user_id):
            filename = activity.get("filename") or ""
            label_id = _label_id_for_filename(filename)
            if label_id is None:
                # A manual upload: COROS never had this file.
                summary["skipped"] += 1
                continue
            dest = db.upload_path(UPLOAD_DIR, user_id, filename)
            if dest.exists():
                summary["skipped"] += 1
                continue
            missing.append((label_id, filename,
                            activity.get("start_time")))
        if not missing:
            # Nothing to restore: no COROS calls at all.
            return summary
        # The DB stores no sport type, and COROS requires sportType
        # with labelId, so list the window covering the missing runs
        # and learn each label's sport type first.
        start_days = []
        for _, _, start_time in missing:
            if not start_time:
                continue
            try:
                start_days.append(datetime.fromisoformat(start_time).date())
            except ValueError:
                continue
        if start_days:
            start = min(start_days)
        else:
            start = today - timedelta(days=FIRST_SYNC_DAYS)
        sport_types = _list_sport_types(client, start, today)
        for label_id, filename, _start_time in missing:
            if downloads >= max_files or summary["limit_reached"]:
                break
            sport_type = sport_types.get(label_id)
            if sport_type is None:
                summary["failed"] += 1
                summary["errors"].append(
                    f"COROS no longer lists activity {label_id}; cannot "
                    "determine its sport type.")
                continue
            dest = db.upload_path(UPLOAD_DIR, user_id, filename)
            try:
                files = client.download_fit_files(
                    label_id=label_id, sport_type=sport_type,
                    limit=DOWNLOAD_LIMIT)
            except CorosMcpError as exc:
                summary["failed"] += 1
                summary["errors"].append(str(exc))
                if _is_fit_limit_error(exc):
                    summary["limit_reached"] = True
                    break
                continue
            downloads += 1
            if not files:
                summary["failed"] += 1
                summary["errors"].append(
                    f"COROS returned no FIT file for activity {label_id}.")
                continue
            item = files[0]
            data = item.get("data")
            if data is None and item.get("url"):
                try:
                    data = client.download_file_bytes(item["url"])
                except CorosMcpError as exc:
                    summary["failed"] += 1
                    summary["errors"].append(str(exc))
                    if _is_fit_limit_error(exc):
                        summary["limit_reached"] = True
                        break
                    continue
            if data is None:
                summary["failed"] += 1
                summary["errors"].append(
                    "COROS returned a file with no data and no download link.")
                continue
            tmp = UPLOAD_DIR / f".coros-tmp-{secrets.token_hex(8)}.fit"
            tmp.write_bytes(data)
            try:
                parse_fit(str(tmp))
            except ValueError:
                tmp.unlink(missing_ok=True)
                summary["failed"] += 1
                summary["errors"].append(
                    f"COROS returned an unreadable FIT file for activity {label_id}.")
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp.replace(dest)  # replace, not rename: see _import_fit_file.
            summary["restored"] += 1
    finally:
        close = getattr(client, "close", None)
        if callable(close):
            close()
    return summary


def backfill_all_users(client_factory=None, http_client=None):
    """Backfill missing upload files for every COROS-connected user.
    One user's failure never blocks the next. Returns a merged
    summary {"restored", "skipped", "failed", "limit_reached",
    "errors", "users": {user_id: summary}}."""
    merged = {"restored": 0, "skipped": 0, "failed": 0,
              "limit_reached": False, "errors": [], "users": {}}
    for connection in db.list_coros_connections():
        user_id = connection["user_id"]
        try:
            summary = backfill_missing_uploads(
                user_id, client_factory=client_factory,
                http_client=http_client)
        except (CorosNotConnected, CorosSyncError, CorosMcpError) as exc:
            merged["failed"] += 1
            merged["errors"].append(f"user {user_id}: {exc}")
            merged["users"][user_id] = {"status": "failed",
                                        "error": str(exc)}
            continue
        merged["restored"] += summary["restored"]
        merged["skipped"] += summary["skipped"]
        merged["failed"] += summary["failed"]
        merged["limit_reached"] = (merged["limit_reached"]
                                   or summary["limit_reached"])
        merged["errors"].extend(summary["errors"])
        merged["users"][user_id] = summary
    return merged