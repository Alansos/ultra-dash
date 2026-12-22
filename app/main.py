from contextlib import asynccontextmanager
from datetime import date, timedelta
from pathlib import Path
import json

import os
import secrets
import time

from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

from app.auth import create_user, get_or_create_share_token, get_user_by_email, get_user_by_google_id, get_user_by_id, get_user_by_share_token, get_user_by_username, disable_sharing, verify_password, check_password, set_race_date, set_threshold_pace, display_name_for, set_display_name, set_bio, set_username, change_password, reset_password_with_token, login_name_for, search_users, set_ultrasignup_url, set_ultrasignup_age_group, set_units, set_profile_photo, clear_profile_photo, get_profile_photo, has_profile_photo, set_google_id, clear_google_id, invalidate_password, MAX_PHOTO_BYTES
from app.auto_sync import (finish_auto_sync, run_auto_sync_all,
                           should_auto_sync, try_begin_auto_sync)
from app.coros_mcp import CorosMcpError
from app.coros_oauth import (CorosOAuthError, authorization_url, code_challenge,
                             exchange_code, new_code_verifier, new_state,
                             register_client, revoke_token)
from app.google_oauth import (GoogleNotConfigured, GoogleOAuthError,
                              authorization_url as google_authorization_url,
                              exchange_code as exchange_google_code,
                              get_google_credentials, google_configured)
from app.garmin_oauth import (GarminNotConfigured, GarminOAuthError,
                              authorization_url as garmin_authorization_url,
                              code_challenge as garmin_code_challenge,
                              delete_registration as garmin_delete_registration,
                              exchange_code as garmin_exchange_code,
                              fetch_user_id as garmin_fetch_user_id,
                              garmin_configured,
                              get_client_credentials as garmin_client_credentials,
                              new_code_verifier as garmin_new_code_verifier,
                              new_state as garmin_new_state)
from app.garmin_sync import ensure_fresh_token as garmin_ensure_fresh_token
from app.garmin_sync import process_ping as garmin_process_ping
from app.token_crypto import TokenCryptoError
from app.coros_sync import (CorosNotConnected, CorosSyncError,
                            CorosWorkoutAlreadyPushed,
                            backfill_all_users, check_plan_push,
                            plan_push_dry_run_text,
                            plan_push_summary_text, push_plan_to_coros,
                            push_saved_workout_to_coros,
                            sync_recent_activities, sync_summary_text)
from app.workout_course import (WorkoutCourseError, build_course,
                                parse_schedule_date, workout_totals)
from app.ai_feedback import AIFeedbackError, AIFeedbackNotConfigured, build_run_summary, request_ai_feedback
from app.ai_plan import (AIPlanError, AIPlanNotConfigured,
                         EXPERIENCE_LEVELS, MIN_IMPORT_WEEKS,
                         MODEL as AI_PLAN_MODEL,
                         build_plan_inputs, plan_summary,
                         ramp_warnings, recent_weekly_km,
                         request_ai_plan,
                         validate_plan)
from app.plan_import import (MAX_IMPORT_FILE_BYTES, PlanImportError,
                             clean_pasted_text, extract_plan_text,
                             translate_plan_text)
from app.db import init_db, insert_activity, get_all_activities, get_activities_for_user, get_activity_by_id, get_coros_connection, save_coros_connection, delete_coros_connection, get_garmin_connection, save_garmin_connection, delete_garmin_connection, get_fuel_targets, set_fuel_targets, upsert_fuel_log, delete_fuel_log, get_fuel_logs, set_activity_notes, get_ai_feedback, set_ai_feedback, get_sleep_for_user, get_hrv_for_user, follow_user, unfollow_user, is_following, follower_count, following_count, get_following, get_followers, set_email_opt_in, get_fitness_assessment, save_race_plan, get_race_plan, set_coros_auto_sync_enabled, peek_email_token, consume_email_token, set_email_verified, dismiss_onboarding, delete_user, save_push_subscription, get_push_subscriptions, delete_push_subscription, delete_push_subscriptions_for_user, add_upcoming_race, list_upcoming_races, delete_upcoming_race, delete_activity, log_event, get_admin_stats, upload_path, migrate_upload_files, create_saved_workout, get_saved_workout, list_saved_workouts, get_training_plan, save_training_plan, delete_training_plan, set_training_plan_status, save_planned_workouts, list_plan_days
from app.gpx_parser import parse_gpx
from app.fit_parser import parse_fit
from app.parse_limits import TooManyPointsError
from app.metrics import weekly_load, rolling_7day, detect_spikes, detect_back_to_backs, taper_guidance, overtraining_alerts, format_pace, dashboard_stats, acwr_gauge, acute_chronic_ratio, weekly_heatmap, weekly_detail, normalized_graded_pace, rtss, pmc, fade_columns, fade_trend, is_night_fade, fade_label, fuel_hours, missed_fuel_hours, score_fuel_hour, OZ_TO_ML, _day_chunks_for_activity, day_chunks_json, sleep_summary, hrv_trend, format_duration, descent_columns, descent_load_summary, latest_fade_activity, night_timeline
from app.push import (PushNotConfigured, notify_sync_imported,
                      notify_user, send_to_subscription, test_payload,
                      vapid_configured, vapid_public_key, welcome_payload)
from app.weekly_email import EmailError, run_due_weekly_emails, send_weekly_email_for_user, send_password_reset_email, send_verification_email
from app.metrics import race_prep_context, long_runs, race_plan_context, parse_goal_time, suggested_goal_s, search_seeded_races, get_seeded_race, personal_records
from app.runsignup import RunSignupError, runsignup_configured, search_runsignup_races
from app.share_image import TEMPLATES, extract_route_points, render_share_image
from app.ultrasignup import get_ultrasignup_results
from app.units import (UNITS_KM, UNITS_MI, MI_TO_KM, convert_distance, distance_label,
                       format_distance, pace_label, pace_s_per_unit,
                       units_for)
UPLOAD_DIR = Path(__file__).resolve().parent.parent / "data" / "uploads"
# Run files (GPX/FIT) are a few MB at most - a bigger upload is a
# mistake or an abuse attempt, and it is rejected before it is read
# or written (see _check_upload_size / _copy_upload_capped below).
MAX_RUN_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB
RUN_UPLOAD_TOO_BIG_MESSAGE = (
    "That file is over 10 MB - run files are usually a few MB. "
    "Check you picked the right file and try again.")
templates = Jinja2Templates(directory=Path(__file__).resolve().parent / "templates")
STATIC_DIR = Path(__file__).resolve().parent / "static"
# Created at import so the /static mount never fails on a fresh
# checkout where the icons have not been generated yet.
STATIC_DIR.mkdir(parents=True, exist_ok=True)



@asynccontextmanager
async def lifespan(app):
    init_db()
    UPLOAD_DIR.mkdir(exist_ok=True)
    # One-time layout migration (idempotent): pre-fix run files sat
    # flat in uploads/; move each into its owner's folder so the
    # per-user paths below find them. See db.migrate_upload_files.
    migrate_upload_files(UPLOAD_DIR)
    yield


def _secret_key():
    """Session signing key. A real SECRET_KEY must be set on Fly — without
    one, anyone could forge session cookies. Locally (no FLY_APP_NAME),
    fall back to a dev-only key with a loud warning."""
    key = os.environ.get("SECRET_KEY")
    if key:
        return key
    if os.environ.get("FLY_APP_NAME"):
        raise RuntimeError(
            "SECRET_KEY is not set. Set it with: "
            "flyctl secrets set SECRET_KEY=<a long random value>"
        )
    print("WARNING: SECRET_KEY is not set — using a dev-only key. "
          "Set SECRET_KEY before sharing this deployment.")
    return "dev-only-change-me"


app = FastAPI(title="Tsukiyo", lifespan=lifespan)
app.add_middleware(SessionMiddleware, secret_key=_secret_key())
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

# ---------------------------------------------------------------------------
# Rate limiting (abuse brake: login guessing, email spam, AI cost)
# ---------------------------------------------------------------------------
def _rate_limit_key(request: Request) -> str:
    """Client IP for rate limiting. Fly terminates TLS at the edge and
    forwards the real client IP in X-Forwarded-For; the direct peer
    (request.client.host) is always the Fly proxy, so keying on it
    would lump every user into one bucket. A client can spoof the
    first X-Forwarded-For entry to dodge a limit, so this is a flood
    brake, not a security boundary - a correct password is still
    needed to log in, and the real backstop for money is the OpenAI
    spending limit, not this."""
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


limiter = Limiter(key_func=_rate_limit_key)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

# The one admin user for the /admin/stats page: Alan's live user id
# (user 7 on Fly). A beta placeholder until a real admin flag exists
# on the users table - the check below is a plain id comparison, and
# tests override this constant to exercise the gate.
ADMIN_USER_ID = 7

def current_user(request: Request):
    """Return the logged-in user, or None.

    The cookie must carry the user's current session_version.
    Credential changes (password reset/change, Google pre-hijack
    claim) bump the stored version, which revokes every cookie
    issued before the bump. Pre-fix cookies carry no version and
    count as version 0, so they keep working until the first bump
    - the migration itself logs nobody out."""
    user_id = request.session.get("user_id")
    if not user_id:
        return None
    user = get_user_by_id(user_id)
    if user is None:
        return None
    if request.session.get("session_version", 0) != user.get(
            "session_version", 0):
        request.session.pop("user_id", None)
        request.session.pop("session_version", None)
        return None
    return user


def _start_session(request: Request, user_id):
    """Stamp the session cookie with user_id + current
    session_version. Re-reads the row so a version bumped moments
    earlier in the same request (Google claim, password reset) is
    the one stamped - the legitimate session survives the bump
    that kills every older cookie."""
    user = get_user_by_id(user_id)
    request.session["user_id"] = user_id
    request.session["session_version"] = (
        user.get("session_version", 0) if user else 0)


def _is_ajax(request: Request) -> bool:
    """True when a form was submitted in the background (fetch): the
    page expects JSON back instead of a redirect."""
    return request.headers.get("x-requested-with") == "XMLHttpRequest"


def _login_response(request: Request):
    """Not logged in: a normal form post redirects to /login, while a
    background save gets a 401 JSON so the page can send the user
    there instead of showing a confusing error."""
    if _is_ajax(request):
        return JSONResponse({"ok": False, "message": "Please log in again."},
                            status_code=401)
    return RedirectResponse("/login", status_code=303)


def _json_ok(message: str, **data):
    """A successful background save: {"ok": true, "message": ...} plus
    whatever the page needs to update in place."""
    payload = {"ok": True, "message": message}
    payload.update(data)
    return JSONResponse(payload)


def _json_error(message: str, status: int = 400):
    """A failed background save: {"ok": false, "message": ...}."""
    return JSONResponse({"ok": False, "message": message}, status_code=status)


class UploadTooBig(ValueError):
    """An upload over its size cap. A ValueError subclass so the
    existing error paths (which catch ValueError and show the
    message) handle it with no extra plumbing."""


def _upload_size(upload):
    """The file's byte size as counted by the multipart parser while
    the request was received, or None when the framework did not
    report one. By the time a route runs, parsing is finished, so
    this is the exact size - checking it rejects an oversized upload
    before our code reads a byte of it or writes a byte to disk."""
    size = getattr(upload, "size", None)
    return size if isinstance(size, int) else None


def _check_upload_size(upload, limit, message):
    """Fast-path size cap: raise UploadTooBig when the parser already
    knows the file is over the limit. Callers that also stream the
    file must still enforce the cap while reading (see below), in
    case the size was not reported."""
    size = _upload_size(upload)
    if size is not None and size > limit:
        raise UploadTooBig(message)


async def _read_upload_capped(upload, limit, message):
    """Read an upload into memory in chunks, stopping as soon as it
    exceeds limit - never holding more than limit + one chunk. The
    size check is the fast path; the running total is the guard for
    uploads whose size the parser did not report."""
    _check_upload_size(upload, limit, message)
    chunks = []
    total = 0
    while True:
        chunk = await upload.read(256 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise UploadTooBig(message)
        chunks.append(chunk)
    return b"".join(chunks)


def _copy_upload_capped(upload, dest, limit, message):
    """Stream an upload to disk in chunks, stopping as soon as it
    exceeds limit - never writing more than limit + one chunk. The
    caller deletes dest on UploadTooBig, so no partial file is left
    behind."""
    _check_upload_size(upload, limit, message)
    total = 0
    with open(dest, "wb") as f:
        while True:
            chunk = upload.file.read(256 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > limit:
                raise UploadTooBig(message)
            f.write(chunk)
    return total


def _render_fragment(name: str, **ctx) -> str:
    """Render a template include to a string, for a background-save
    response that swaps one block of the page in place."""
    return templates.get_template(name).render(**ctx)


def _race_prep_context(user, acts, units, sleep=None, fitness=None):
    """The race-prep card context, shared by the dashboard and by the
    background saves that change it (race date, threshold pace)."""
    if sleep is None:
        sleep = sleep_summary(get_sleep_for_user(user["id"]))
    if fitness is None:
        fitness = get_fitness_assessment(user["id"])
    return race_prep_context(
        user.get("race_date"), acts,
        {a["id"]: get_fuel_logs(a["id"]) for a in long_runs(acts)},
        get_fuel_targets(user["id"]),
        sleep,
        fitness=fitness,
        threshold_pace_s_per_km=user.get("threshold_pace_s_per_km"),
        units=units,
    )


def _race_prep_fragment(user, units) -> str:
    """The race preparation card, re-rendered after a save that changes it."""
    acts = get_activities_for_user(user["id"])
    return _render_fragment(
        "_race_prep.html",
        race_prep=_race_prep_context(user, acts, units),
        unit_label=distance_label(units),
        pace_label=pace_label(units),
    )


def _taper_fragment(user, units) -> str:
    """The taper guidance block, re-rendered after a race-date save."""
    acts = get_activities_for_user(user["id"])
    race_date = user.get("race_date")
    guidance = taper_guidance(acts, race_date, units=units) if race_date else None
    taper_pct = None
    if guidance and 0 <= guidance["days_to_race"] <= 21:
        taper_pct = round((21 - guidance["days_to_race"]) / 21 * 100)
    return _render_fragment(
        "_taper_guidance.html",
        guidance=guidance, taper_pct=taper_pct, race_date=race_date,
        unit_label=distance_label(units),
    )


def _threshold_fragment(user, units):
    """The threshold-pace status lines under the threshold form.
    Returns (display string or None, rendered fragment)."""
    threshold_pace = user.get("threshold_pace_s_per_km")
    display = (format_pace(pace_s_per_unit(threshold_pace, units), 1)
               if threshold_pace else None)
    return display, _render_fragment(
        "_threshold_status.html",
        threshold_pace_display=display,
        pace_label=pace_label(units),
    )


def _fuel_rows(activity, user):
    """The fuel-log rows for an activity page: one row per hour, each
    scored against the user's targets. Shared by the activity page
    and by the background fuel save."""
    logs = get_fuel_logs(activity["id"])
    targets = get_fuel_targets(user["id"])
    by_hour = {row["hour"]: row for row in logs}
    rows = []
    for h in range(1, fuel_hours(activity["duration_s"]) + 1):
        row = by_hour.get(h) or {}
        score = score_fuel_hour(row if row else None, targets)
        rows.append({
            "hour": h,
            "carbs_g": row.get("carbs_g"),
            "sodium_mg": row.get("sodium_mg"),
            "fluid_ml": row.get("fluid_ml"),
            "notes": row.get("notes") or "",
            "has_log": bool(row),
            "carbs_pct": score["carbs_pct"],
            "sodium_pct": score["sodium_pct"],
            "fluid_pct": score["fluid_pct"],
        })
    return {
        "fuel_rows": rows,
        "fuel_targets": targets,
        "fuel_missed": missed_fuel_hours(logs, activity["duration_s"]),
        "fuel_all_hit": bool(rows) and all(
            r["carbs_pct"] is not None and r["carbs_pct"] >= 100 for r in rows),
    }


def _share_format_availability(activity):
    """Which share-card formats have real data for this run, for
    the share sheet's format picker. Fade needs both half NGPs
    (the same condition that makes fade_pct non-None on the
    card); Fuel needs at least one logged fuel hour (the same
    rows the fuel card draws). The sheet disables the rest with
    a plain reason instead of offering an empty card."""
    return {
        "share_has_fade": bool(
            activity.get("ngp_first_half_s_per_km")
            and activity.get("ngp_second_half_s_per_km")),
        "share_has_fuel": bool(get_fuel_logs(activity["id"])),
    }


def _fuel_log_fragment(activity, user) -> str:
    """The fuel-log card body, re-rendered after a fuel save."""
    ctx = _fuel_rows(activity, user)
    ctx["activity"] = activity
    return _render_fragment("_fuel_log.html", **ctx)


def _share_fragment(share_url) -> str:
    """The share card, re-rendered after sharing is turned on or off."""
    return _render_fragment("_share_card.html", share_url=share_url)


def _photo_fragment(user, cache_buster=None) -> str:
    """The profile-photo card, re-rendered after an upload or removal.
    The cache-buster keeps the browser from showing the old photo (or
    the old 404) after an upload."""
    return _render_fragment(
        "_photo_card.html",
        has_photo=has_profile_photo(user["id"]),
        photo_v=cache_buster,
    )


def _activity_display(a, units=UNITS_KM, prs=None):
    """Add the display strings an activity row needs (pace, NGP, rTSS,
    night-fade quarters). Rows imported before slice 12 (or short runs,
    or runs with no timestamps) have no quarter data and show "-".
    Distances and paces are in the requested display units; everything
    stored (distance_km, NGP seconds per km, rTSS) stays in km.
    prs is the user's personal_records() list; when given, the row
    that currently holds a distance record gets is_pr and its label,
    so the dashboard, the activities list, and the detail page can
    mark it. Without prs the row is simply not a record holder."""
    a["is_pr"] = False
    a["pr_label"] = None
    if prs:
        for pr in prs:
            if pr["activity_id"] is not None and pr["activity_id"] == a.get("id"):
                a["is_pr"] = True
                a["pr_label"] = pr["label"]
                break
    a["pace"] = format_pace(
        a["duration_s"], convert_distance(a["distance_km"], units))
    a["distance_display"] = format_distance(a["distance_km"], units)
    a["hours_display"] = "—" if not a["duration_s"] else f"{round(a['duration_s'] / 3600, 1)} h"
    ngp = a.get("ngp_s_per_km")
    a["ngp_display"] = format_pace(pace_s_per_unit(ngp, units), 1) if ngp else format_pace(None, 1)
    a["rtss_display"] = f"{a['rtss']:.0f}" if a.get("rtss") is not None else "—"
    dl = a.get("descent_load")
    a["has_descent"] = dl is not None
    a["descent_display"] = f"{dl:.0f}" if dl is not None else None
    dv = a.get("descent_vert_m")
    a["descent_vert_display"] = f"{dv:.0f}" if dv is not None else None
    a["quarters"] = [
        {"ngp_display": format_pace(pace_s_per_unit(a.get(f"ngp_q{i}_s_per_km"), units), 1),
         "vert_m": a.get(f"vert_q{i}_m")}
        for i in range(1, 5)
    ]
    a["has_quarters"] = any(a.get(f"ngp_q{i}_s_per_km") for i in range(1, 5))
    if a["has_quarters"]:
        # Bar heights relative to the slowest quarter; quarters >10%
        # slower than the fastest read as fade, the slowest reads worst.
        ngps = [a.get(f"ngp_q{i}_s_per_km") for i in range(1, 5)]
        present = [n for n in ngps if n]
        slowest = max(present)
        fastest = min(present)
        for q, n in zip(a["quarters"], ngps):
            q["height_pct"] = round(n / slowest * 100, 1) if n else 0
            if n and n == slowest and n != fastest:
                q["slow_class"] = "slowest"
            elif n and n > fastest * 1.10:
                q["slow_class"] = "slow"
            else:
                q["slow_class"] = ""
    h1 = a.get("ngp_first_half_s_per_km")
    h2 = a.get("ngp_second_half_s_per_km")
    a["first_half_display"] = format_pace(pace_s_per_unit(h1, units), 1)
    a["second_half_display"] = format_pace(pace_s_per_unit(h2, units), 1)
    a["fade_pct"] = round((h2 - h1) / h1 * 100, 1) if h1 and h2 else None
    a["fade_start_hour"] = a.get("fade_start_hour")
    # Fade is the label always; it earns "night fade" only when the
    # late quarters actually fell at night (10pm-5am).
    a["is_night_fade"] = is_night_fade(a.get("start_time"),
                                       a.get("duration_s"))
    a["fade_label"] = fade_label(a.get("start_time"), a.get("duration_s"))
    stored = a.get("day_chunks")
    chunks = []
    estimated = False
    if stored:
        try:
            chunks = json.loads(stored)
        except (ValueError, TypeError):
            chunks = []
    if not chunks:
        # Runs imported before slice 14 have no stored chunks: derive
        # an estimated time-share split from start + duration (NGP unknown).
        derived = _day_chunks_for_activity(a)
        if len(derived) > 1:
            chunks = [{"date": c["date"], "hours": c["hours"], "km": c["km"],
                       "ngp": None, "vert_m": None, "tss": c["tss"]} for c in derived]
            estimated = True
    a["day_chunks"] = chunks
    a["day_chunks_estimated"] = estimated
    a["is_multi_day"] = len(chunks) > 1
    a["span_days"] = len(chunks)
    first_ngp = next((c["ngp"] for c in chunks if c.get("ngp")), None)
    for c in chunks:
        c["km_display"] = format_distance(c.get("km"), units)
        c["ngp_display"] = format_pace(pace_s_per_unit(c.get("ngp"), units), 1)
        c["tss_display"] = f"{c['tss']:.0f}" if c.get("tss") is not None else format_pace(None, 1)
        if first_ngp and c.get("ngp"):
            c["fade_display"] = f"{round((c['ngp'] - first_ngp) / first_ngp * 100, 1)}%"
        else:
            c["fade_display"] = format_pace(None, 1)
    return a


def _race_prediction_context(fitness, units=UNITS_KM):
    """Display-ready race predictions for the dashboard card, or an
    empty context when nothing is stored yet. Context only: nothing
    here feeds load, fitness, or fatigue math. Paces are in the
    requested display units."""
    empty = {"fitness": None, "pred_50k_display": None,
             "pred_50k_pace_display": None, "threshold_display": None,
             "based_on_label": None, "based_on_display": None,
             "pred_5k_display": None, "pred_10k_display": None,
             "pred_half_display": None, "pred_marathon_display": None}
    if not fitness:
        return empty
    based_on = fitness.get("pred_50k_based_on")
    labels = {"marathon": "Marathon", "half": "Half marathon",
              "10k": "10K", "5k": "5K"}
    source_seconds = {"marathon": fitness.get("pred_marathon_s"),
                      "half": fitness.get("pred_half_s"),
                      "10k": fitness.get("pred_10k_s"),
                      "5k": fitness.get("pred_5k_s")}.get(based_on)
    threshold = fitness.get("threshold_pace_s_per_km")
    pred_50k_s = fitness.get("pred_50k_s")
    return {
        "fitness": fitness,
        "pred_50k_display": format_duration(pred_50k_s),
        "pred_50k_pace_display": (format_pace(
            pred_50k_s, convert_distance(50, units))
            if pred_50k_s else None),
        "threshold_display": (format_pace(
            pace_s_per_unit(threshold, units), 1)
            if threshold else None),
        "based_on_label": labels.get(based_on),
        "based_on_display": format_duration(source_seconds),
        "pred_5k_display": format_duration(fitness.get("pred_5k_s")),
        "pred_10k_display": format_duration(fitness.get("pred_10k_s")),
        "pred_half_display": format_duration(fitness.get("pred_half_s")),
        "pred_marathon_display": format_duration(
            fitness.get("pred_marathon_s")),
    }

@app.get("/manifest.json")
def manifest():
    """The PWA manifest: one file in app/static, served at the root."""
    return FileResponse(
        STATIC_DIR / "manifest.json",
        media_type="application/manifest+json",
    )


@app.get("/sw.js")
def service_worker():
    """The service worker, served at the root so its scope is "/".
    No-cache so updates reach installed browsers."""
    return FileResponse(
        STATIC_DIR / "sw.js",
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache"},
    )



@app.get("/")
def dashboard(request: Request, background_tasks: BackgroundTasks):
    user = current_user(request)
    if user is None:
    # Logged-out visitors get the public landing page, not a
    # redirect to login: this is the front door for new runners.
    # The X-Tsukiyo-Page header is the service worker's guard:
    # it only caches a "/" response carrying this header, so a
    # logged-in dashboard can never land in the cache.
        return templates.TemplateResponse(request, "landing.html", {
        "landing_message": request.session.pop("landing_message", None),
}, headers={"X-Tsukiyo-Page": "landing"})
    units = units_for(user)
    acts = get_activities_for_user(user["id"])
    weekly = weekly_load(acts, units=units)
    race_date = user.get("race_date")
    guidance = taper_guidance(acts, race_date, units=units) if race_date else None
    share_token = user.get("share_token")
    share_url = f"{request.base_url}share/{share_token}" if share_token else None
    threshold_pace = user.get("threshold_pace_s_per_km")
    coros_conn = get_coros_connection(user["id"])
    # Sync-on-open: when this user is connected, auto-sync is on, and
    # nothing (manual or auto) synced in the last 15 minutes, kick
    # off the same background pass the scheduled trigger runs, so a
    # run finished minutes ago is usually there by the next load.
    # The pass runs after the response is sent, so the page never
    # waits on COROS, and the in-process lock keeps two triggers
    # from running at once. The pass itself stamps the attempt, so
    # the next load 30 seconds later does not start another one.
    if (coros_conn and should_auto_sync(coros_conn)
            and try_begin_auto_sync()):
        background_tasks.add_task(_run_auto_sync_in_background)
    sleep = sleep_summary(get_sleep_for_user(user["id"]))
    hrv = hrv_trend(get_hrv_for_user(user["id"]))
    fitness = get_fitness_assessment(user["id"])
    plan_threshold = threshold_pace or (fitness or {}).get("threshold_pace_s_per_km")
    prs = personal_records(acts)
    # Home leads with today, not fade (Dec 13 demotion): the active
    # plan's today summary, same logic as the calendar top card,
    # owner-scoped like the calendar route. Fade trend + night
    # timeline live on the Race page as supporting diagnostics.
    training_plan = get_training_plan(user["id"])
    plan_days = (list_plan_days(user["id"], training_plan["id"])
                 if training_plan else [])
    today = date.today()
    today_summary = _calendar_today_summary(
        training_plan, plan_days, units, today)
    next_workout = None
    for day in plan_days:
        try:
            day_date = date.fromisoformat(day.get("date") or "")
        except ValueError:
            continue
        if day_date > today and day.get("kind") != "rest":
            next_workout = _plan_day_display(
                day, units, today, with_status=True)
            next_workout["date_label"] = (
                day_date.strftime("%A, %B ") + str(day_date.day))
            break

    return templates.TemplateResponse(request, "index.html", {
    "user": user,
    "display_name": display_name_for(user),
    "login_name": login_name_for(user),
    "units": units,
    "unit_label": distance_label(units),
    "pace_label": pace_label(units),
    "spikes": detect_spikes(weekly),
    "back_to_backs": detect_back_to_backs(acts, units=units),
    "activities": [_activity_display(a, units=units, prs=prs) for a in acts[-10:][::-1]],
    "prs": prs,
    "race_date": race_date,
    "threshold_pace": threshold_pace,
    "guidance": guidance,
    "alerts": overtraining_alerts(acts),
    "share_url": share_url,
    "upload_error": request.session.pop("upload_error", None),
    "coros_connected": coros_conn is not None,
    "coros_last_sync": coros_conn.get("last_synced_at") if coros_conn else None,
    "coros_auto_sync_enabled": bool(coros_conn.get("auto_sync_enabled", 1)) if coros_conn else False,
    "coros_last_auto_sync": coros_conn.get("last_auto_sync_at") if coros_conn else None,
    "coros_message": request.session.pop("coros_message", None),
    "dashboard_message": request.session.pop("dashboard_message", None),
    "acwr_gauge": acwr_gauge(acute_chronic_ratio(acts)),
    "pmc": pmc(acts),
    "today_summary": today_summary,
    "next_workout": next_workout,
    "fuel_targets": get_fuel_targets(user["id"]),
    "sleep": sleep,
    "hrv": hrv,
    "race_plan": race_plan_context(
    get_race_plan(user["id"]), plan_threshold, acts,
    get_fuel_targets(user["id"]), units=units),
    "username": user.get("username"),
    "onboarding": {
        # The get-started checklist shows only while the user has no
        # activities and has not dismissed it. A step reads done when
        # its underlying thing exists: a COROS connection, a sync,
        # a threshold pace, a race date.
        "show": not acts and not user.get("onboarding_dismissed"),
        "coros_done": coros_conn is not None,
        "synced": coros_conn is not None and coros_conn.get("last_synced_at") is not None,
        "threshold_done": threshold_pace is not None,
        "race_date_done": race_date is not None,
    },

})

@app.get("/admin/stats")
def admin_stats(request: Request):
    """First-party usage stats, admin only. No third-party analytics
    and no cookies beyond the login session: every number here comes
    from our own database (users, events, activities, connections).
    Logged-out visitors go to /login; logged-in non-admins go back
    to the dashboard with a plain message."""
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    if user["id"] != ADMIN_USER_ID:
        request.session["dashboard_message"] = (
            "Admin stats are only visible to the site admin.")
        return RedirectResponse("/", status_code=303)
    return templates.TemplateResponse(request, "admin_stats.html", {
        "user": user,
        "stats": get_admin_stats(),
    })


@app.get("/privacy")
def privacy_page(request: Request):
    """The privacy page: what Tsukiyo stores, the one cookie, and how
    to delete your data. Public — no login needed, and logged-in
    users keep their sidebar."""
    return templates.TemplateResponse(request, "privacy.html", {
        "user": current_user(request),
    })


@app.get("/terms")
def terms_page(request: Request):
    """The terms page: plain, short, and honest. Public, like /privacy."""
    return templates.TemplateResponse(request, "terms.html", {
        "user": current_user(request),
    })


@app.post("/onboarding/dismiss")
def dismiss_onboarding_route(request: Request):
    """Hide the get-started checklist for good."""
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    dismiss_onboarding(user["id"])
    return RedirectResponse("/", status_code=303)

@app.post("/race-date")
def save_race_date(request: Request, race_date: str = Form("")):
    user = current_user(request)
    if user is None:
        return _login_response(request)
    try:
        updated = set_race_date(user["id"], race_date)
    except ValueError:
        if _is_ajax(request):
            return _json_error("That date isn't valid.")
        return RedirectResponse("/race-plan", status_code=303)
    if _is_ajax(request):
        units = units_for(updated)
        return _json_ok("Race date saved.",
                        race_date=updated.get("race_date"),
                        guidance_html=_taper_fragment(updated, units),
                        race_prep_html=_race_prep_fragment(updated, units))
    return RedirectResponse("/race-plan", status_code=303)


@app.post("/threshold-pace")
def save_threshold_pace(request: Request, threshold_pace: str = Form("")):
    user = current_user(request)
    if user is None:
        return _login_response(request)
    try:
        updated = set_threshold_pace(user["id"], threshold_pace, units_for(user))
    except ValueError as exc:
        if _is_ajax(request):
            return _json_error(str(exc))
        return RedirectResponse("/settings", status_code=303)
    if _is_ajax(request):
        units = units_for(updated)
        display, threshold_html = _threshold_fragment(updated, units)
        return _json_ok("Threshold pace saved.",
                        threshold_pace_display=display,
                        threshold_html=threshold_html,
                        race_prep_html=_race_prep_fragment(updated, units))
    return RedirectResponse("/settings", status_code=303)

def _race_picker_search(query):
    """Seeded-directory + RunSignup race lookup for the picker.
    Shared by the full page (no-JS) and the in-place search."""
    picker_results = search_seeded_races(query) if query else []
    runsignup_results = []
    runsignup_error = None
    if query and runsignup_configured():
        try:
            runsignup_results = search_runsignup_races(query)
        except RunSignupError as exc:
            runsignup_error = str(exc)
    return {"picker_query": query,
            "picker_results": picker_results,
            "runsignup_results": runsignup_results,
            "runsignup_configured": runsignup_configured(),
            "runsignup_error": runsignup_error}


@app.get("/race-plan/search")
def race_picker_search(request: Request, q: str = ""):
    """In-place race lookup: returns just the results fragment as
    JSON so searching never reloads the race-plan page or loses
    what the user typed below. Login required."""
    user = current_user(request)
    if user is None:
        return _login_response(request)
    ctx = _race_picker_search((q or "").strip())
    html = templates.get_template(
        "_race_picker_results.html").render(ctx)
    return _json_ok("", results_html=html)

@app.get("/race-plan")
def race_plan_page(request: Request, q: str = ""):
    """Race execution plan: the inputs form plus the computed plan
    table. Login required. The plan is built for the user's current
    race (users.race_date); the page says so when there is no race
    date, no threshold pace, or no saved plan yet. The ?q= search box
    picks a race from the seeded directory (and RunSignup, when its API
    key is configured) and pre-fills the form; picking saves nothing."""
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    plan = get_race_plan(user["id"])
    fitness = get_fitness_assessment(user["id"])
    threshold = user.get("threshold_pace_s_per_km") or (fitness or {}).get("threshold_pace_s_per_km")
    acts = get_activities_for_user(user["id"])
    units = units_for(user)
    ctx = race_plan_context(plan, threshold, acts,
                           get_fuel_targets(user["id"]), units=units)
    distance = plan["distance_km"] if plan else 50.0
    suggested = suggested_goal_s(distance, fitness)
    query = (q or "").strip()
    picker = _race_picker_search(query)
    picker_results = picker["picker_results"]
    runsignup_results = picker["runsignup_results"]
    runsignup_error = picker["runsignup_error"]
    prefill = request.session.pop("race_pick", None)
    if prefill:
        form_values = {
            "race_name": prefill.get("race_name") or "",
            "distance_km": prefill.get("distance_km"),
            "vert_m": prefill.get("vert_m"),
            "loops": prefill.get("loops"),
    }
    else:
        form_values = {
            "race_name": plan["race_name"] if plan else "",
            "distance_km": plan["distance_km"] if plan else 50,
            "vert_m": plan["vert_m"] if plan else None,
            "loops": plan["loops"] if plan else None,
    }
    race_date = user.get("race_date")
    guidance = taper_guidance(acts, race_date, units=units) if race_date else None
    taper_pct = None
    if guidance and guidance["days_to_race"] is not None and 0 <= guidance["days_to_race"] <= 21:
        taper_pct = round((21 - guidance["days_to_race"]) / 21 * 100)
    sleep = sleep_summary(get_sleep_for_user(user["id"]))
    race_prep = _race_prep_context(user, acts, units, sleep=sleep, fitness=fitness)
    descent = descent_load_summary(acts)
    # Fade demoted to a supporting diagnostic on the Race page
    # (Dec 13): trend + night timeline sit below the plan itself.
    fade_activity = latest_fade_activity(acts)
    fade_timeline = (night_timeline(fade_activity, units=units)
                     if fade_activity else None)
    race_predictions = _race_prediction_context(fitness, units=units)
    return templates.TemplateResponse(request, "race_plan.html", {
        "user": user,
        "display_name": display_name_for(user),
        "race_date": race_date,
        "plan": plan,
        "race_plan": ctx,
        "threshold_pace_display": format_pace(threshold, 1) if threshold else None,
        "unit_label": distance_label(units),
        "elevation_unit_label": "ft" if units == UNITS_MI else "m",
        "pace_label": pace_label(units),
        "guidance": guidance,
        "taper_pct": taper_pct,
        "race_prep": race_prep,
        "descent": descent,
        "fade_trend": fade_trend(acts, units=units),
        "night_timeline": fade_timeline,
        "race_predictions": race_predictions,
        "suggested_goal_s": suggested,
        "suggested_goal_display": format_duration(suggested) if suggested else None,
        "form_values": form_values,
        "picker_query": query,
        "picker_results": picker_results,
        "runsignup_results": runsignup_results,
        "runsignup_configured": runsignup_configured(),
        "runsignup_error": runsignup_error,
        "plan_message": request.session.pop("plan_message", None),
    })

@app.post("/race-plan")
def save_race_plan_route(request: Request, race_name: str = Form(""), distance_km: str = Form(""), vert_m: str = Form(""), loops: str = Form(""), goal_time: str = Form("")):
    """Save the race plan inputs (one row per user, latest wins).
    Bad input leaves the saved plan unchanged and reports the
    problem; the plan itself is computed at render time."""
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    try:
        distance = _parse_float(distance_km)
        if distance is None or not 0 < distance <= 1000:
            raise ValueError("distance must be over 0 km")
        vert = _parse_float(vert_m)
        if vert is None:
            vert = 0.0
        if vert > 30000:
            raise ValueError("vert looks too high (max 30000 m)")
        loop_count = None
        if loops.strip():
            try:
                loop_count = int(loops)
            except ValueError:
                raise ValueError("loops must be a whole number")
            if loop_count < 2 or loop_count > 100:
                raise ValueError("loops must be between 2 and 100")
        goal_s = parse_goal_time(goal_time)
        if goal_s is None:
            raise ValueError("goal time is required (e.g. 5:30:00)")
        save_race_plan(user["id"], race_name.strip() or None,
                       distance, vert, loop_count, goal_s)
        request.session["plan_message"] = "Race plan saved."
    except ValueError as exc:
        request.session["plan_message"] = f"Could not save the plan: {exc}"
    return RedirectResponse("/race-plan", status_code=303)


@app.post("/race-plan/pick")
def pick_race_for_plan(request: Request, source: str = Form(""), key: str = Form(""), race_name: str = Form(""), distance_km: str = Form("")):
    """Fill the plan form from a picked race. Seeded picks are looked up
    server-side by key; RunSignup picks post back the name + distance from
    the search result (RunSignup has no vert, so that stays blank for
    manual fill). Nothing is saved yet - the values pre-fill the form and
    the user still presses Save plan. Login required."""
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    pick = None
    if source == "seeded":
        race = get_seeded_race((key or "").strip())
        if race:
            pick = {"race_name": race["name"],
                    "distance_km": race["distance_km"],
                    "vert_m": race["vert_m"],
                    "loops": race["loops"]}
    elif source == "runsignup":
        distance = _parse_float(distance_km)
        name = (race_name or "").strip()
        if name and distance is not None and 0 < distance <= 1000:
            pick = {"race_name": name, "distance_km": distance,
                    "vert_m": None, "loops": None}
    if pick is not None:
        request.session["race_pick"] = pick
    return RedirectResponse("/race-plan", status_code=303)




# ---------------------------------------------------------------------------
# Workout builder + COROS push (Slice B)
# ---------------------------------------------------------------------------

WORKOUT_KINDS = ("easy", "long", "intervals", "tempo", "recovery")
WORKOUT_SPORTS = ("run", "trail", "cycle")


def _workout_step_summary(step, units):
    """One saved step as a plain line for the detail page."""
    labels = {"warmup": "Warmup", "training": "Training", "run": "Run",
              "interval": "Interval", "recovery": "Recovery",
              "rest": "Recovery", "cooldown": "Cooldown"}
    label = labels.get(step.get("type"), "Step")
    if step.get("free"):
        target = "open-ended"
    elif step.get("duration_s"):
        seconds = int(step["duration_s"])
        target = (f"{seconds // 60} min {seconds % 60} sec"
                  if seconds % 60 else f"{seconds // 60} min")
        if seconds < 60:
            target = f"{seconds} sec"
    elif step.get("duration_min"):
        target = f"{step['duration_min']} min"
    elif step.get("distance_m"):
        target = format_distance(step["distance_m"] / 1000, units)
    elif step.get("distance_km"):
        target = format_distance(step["distance_km"], units)
    elif step.get("climb_m"):
        target = f"{step['climb_m']} m climb"
    else:
        target = "no target"
    repeats = step.get("repeats") or 1
    prefix = f"{repeats} x " if repeats and repeats > 1 else ""
    intensity = step.get("intensity") or {}
    note = ""
    if intensity.get("zone"):
        metric = {"heart_rate": "HR", "pace": "pace",
                  "effort_percent": "effort", "power": "power"}.get(
                      intensity.get("metric"), "intensity")
        note = f" - {metric} zone {intensity['zone']}"
    elif intensity.get("value_start") is not None:
        note = (f" - {intensity.get('metric', 'intensity')} "
                f"{intensity['value_start']}-{intensity['value_end']}")
    elif intensity.get("percent_start") is not None:
        note = (f" - {intensity['percent_start']}-"
                f"{intensity['percent_end']}%")
    elif step.get("target"):
        note = f" - {step['target']}"
    return f"{prefix}{label}: {target}{note}"


def _parse_pace_input(value, units, label):
    """A builder pace field ('5:00' per display unit) as seconds/km."""
    text = (value or "").strip()
    parts = text.split(":")
    if len(parts) != 2:
        raise WorkoutCourseError(
            f"{label} pace must look like 5:00 {pace_label(units)}.")
    try:
        minutes = int(parts[0])
        seconds = int(parts[1])
    except ValueError:
        raise WorkoutCourseError(
            f"{label} pace must look like 5:00 {pace_label(units)}.")
    if minutes < 0 or not 0 <= seconds < 60 or minutes * 60 + seconds <= 0:
        raise WorkoutCourseError(
            f"{label} pace must look like 5:00 {pace_label(units)}.")
    total = minutes * 60 + seconds
    if units == UNITS_MI:
        total = int(round(total / MI_TO_KM))
    return total


def _parse_workout_form(form, units):
    """Builder form arrays -> (name, description, sport, kind, date,
    steps). Raises WorkoutCourseError with a user-facing message;
    build_course does the schema validation after this."""
    name = (form.get("name") or "").strip()
    description = (form.get("description") or "").strip() or None
    sport = (form.get("sport") or "run").strip()
    if sport not in WORKOUT_SPORTS:
        raise WorkoutCourseError(
            "Sport must be running, trail running, or cycling.")
    kind = (form.get("kind") or "easy").strip()
    if kind not in WORKOUT_KINDS:
        kind = "easy"
    chosen_date = parse_schedule_date(form.get("date") or "")

    types = form.getlist("step_type")
    targets = form.getlist("step_target")
    amounts = form.getlist("step_amount")
    repeats_list = form.getlist("step_repeats")
    intensities = form.getlist("step_intensity")
    lows = form.getlist("step_low")
    highs = form.getlist("step_high")
    steps = []
    for i, step_type in enumerate(types):
        label = f"Step {i + 1}"
        target = targets[i] if i < len(targets) else "minutes"
        amount_text = (amounts[i] if i < len(amounts) else "").strip()
        step = {"type": (step_type or "training").strip()}
        if target == "free":
            step["free"] = True
        else:
            try:
                amount = float(amount_text)
            except ValueError:
                raise WorkoutCourseError(
                    f"{label} needs an amount for its target.")
            if amount <= 0:
                raise WorkoutCourseError(
                    f"{label} amount must be over 0.")
            if target == "minutes":
                step["duration_s"] = int(round(amount * 60))
                step["target_mode"] = "duration"
            elif target == "seconds":
                step["duration_s"] = int(round(amount))
                step["target_mode"] = "duration"
            elif target == "distance":
                metres = amount * (1609.344 if units == UNITS_MI else 1000)
                step["distance_m"] = int(round(metres))
                step["target_mode"] = "distance"
            elif target == "distance_m":
                step["distance_m"] = int(round(amount))
                step["target_mode"] = "distance"
            elif target == "climb_m":
                step["climb_m"] = int(round(amount))
                step["target_mode"] = "climb"
            else:
                raise WorkoutCourseError(f"{label} target is not valid.")
        repeats_text = (repeats_list[i]
                        if i < len(repeats_list) else "").strip()
        if repeats_text:
            try:
                repeats = int(repeats_text)
            except ValueError:
                raise WorkoutCourseError(
                    f"{label} repeats must be a whole number.")
            if repeats != 1:
                step["repeats"] = repeats
        intensity_kind = (intensities[i]
                          if i < len(intensities) else "none").strip()
        low = (lows[i] if i < len(lows) else "").strip()
        high = (highs[i] if i < len(highs) else "").strip()
        if intensity_kind != "none":
            zone_metrics = {"hr_zone": "heart_rate",
                            "pace_zone": "pace",
                            "effort_zone": "effort_percent",
                            "power_zone": "power"}
            percent_metrics = {"lthr_percent": "heart_rate",
                               "threshold_percent": "pace",
                               "effort_percent": "effort_percent"}
            if intensity_kind in zone_metrics:
                try:
                    zone = int(low)
                except ValueError:
                    raise WorkoutCourseError(
                        f"{label} zone must be a whole number.")
                step["intensity"] = {
                    "metric": zone_metrics[intensity_kind], "zone": zone}
            elif intensity_kind in percent_metrics:
                try:
                    start, end = int(low), int(high)
                except ValueError:
                    raise WorkoutCourseError(
                        f"{label} percent range needs whole numbers.")
                step["intensity"] = {
                    "metric": percent_metrics[intensity_kind],
                    "percent_start": start, "percent_end": end}
            elif intensity_kind == "pace_range":
                step["intensity"] = {
                    "metric": "pace",
                    "value_start": _parse_pace_input(low, units, label),
                    "value_end": _parse_pace_input(high, units, label)}
            elif intensity_kind in ("hr_range", "power_range"):
                try:
                    start, end = int(low), int(high)
                except ValueError:
                    raise WorkoutCourseError(
                        f"{label} intensity range needs whole numbers.")
                step["intensity"] = {
                    "metric": ("heart_rate" if intensity_kind == "hr_range"
                               else "power"),
                    "value_start": start, "value_end": end}
            else:
                raise WorkoutCourseError(
                    f"{label} intensity choice is not valid.")
        steps.append(step)
    if not steps:
        raise WorkoutCourseError("Add at least one workout step.")
    return name, description, sport, kind, chosen_date, steps


def _workout_page_context(request, user):
    today = date.today()
    return {
        "user": user,
        "display_name": display_name_for(user),
        "units": units_for(user),
        "unit_label": distance_label(units_for(user)),
        "pace_label": pace_label(units_for(user)),
        "coros_connected": get_coros_connection(user["id"]) is not None,
        "today": today.isoformat(),
        "tomorrow": (today + timedelta(days=1)).isoformat(),
        "max_date": (today + timedelta(days=90)).isoformat(),
        "workout_message": request.session.pop("workout_message", None),
    }


@app.get("/workouts")
def workouts_page(request: Request):
    """Saved builder workouts and their COROS push status."""
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    ctx = _workout_page_context(request, user)
    workouts = list_saved_workouts(user["id"])
    for workout in workouts:
        workout["step_lines"] = [
            _workout_step_summary(step, ctx["units"])
            for step in workout.get("steps") or []]
    ctx["workouts"] = workouts
    return templates.TemplateResponse(request, "workouts.html", ctx)


@app.get("/workouts/new")
def workout_builder_page(request: Request):
    """Build a structured workout step by step."""
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    return templates.TemplateResponse(
        request, "workout_builder.html",
        _workout_page_context(request, user))


@app.post("/workouts")
async def create_workout_route(request: Request):
    """Save a built workout, and push it to COROS when asked.

    The course is built and validated before anything is stored, so a
    workout COROS would reject never lands in the ledger. A failed
    push still leaves the saved workout ready to retry."""
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    form = await request.form()
    units = units_for(user)
    try:
        name, description, sport, kind, chosen_date, steps = \
            _parse_workout_form(form, units)
        course = build_course(name, description, sport, steps)
    except WorkoutCourseError as exc:
        request.session["workout_message"] = f"Could not save: {exc}"
        return RedirectResponse("/workouts/new", status_code=303)
    duration_min, distance_km = workout_totals(steps)
    workout = create_saved_workout(
        user["id"], course["courseName"], course["courseDescription"],
        sport, kind, chosen_date.isoformat(), duration_min, distance_km,
        steps)
    if (form.get("action") or "save") == "push":
        return _push_workout_response(request, user, workout["id"],
                                      chosen_date)
    request.session["workout_message"] = (
        f"Saved '{course['courseName']}'. Push it to COROS when ready.")
    return RedirectResponse(f"/workouts/{workout['id']}", status_code=303)


@app.get("/workouts/{workout_id:int}")
def workout_detail_page(request: Request, workout_id: int):
    """One saved workout, its steps, and its push status."""
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    workout = get_saved_workout(user["id"], workout_id)
    if workout is None:
        request.session["workout_message"] = "That workout was not found."
        return RedirectResponse("/workouts", status_code=303)
    ctx = _workout_page_context(request, user)
    workout["step_lines"] = [
        _workout_step_summary(step, ctx["units"])
        for step in workout.get("steps") or []]
    ctx["workout"] = workout
    return templates.TemplateResponse(request, "workout_detail.html", ctx)


def _push_workout_response(request, user, workout_id, chosen_date):
    """Shared push outcome handling for create + detail pushes."""
    try:
        workout = push_saved_workout_to_coros(
            user["id"], workout_id, chosen_date)
    except CorosWorkoutAlreadyPushed as exc:
        request.session["workout_message"] = str(exc)
    except CorosNotConnected as exc:
        request.session["workout_message"] = (
            f"{exc} Your workout is saved here and ready to push "
            "after you connect in Settings.")
    except (CorosSyncError, WorkoutCourseError) as exc:
        request.session["workout_message"] = str(exc)
    except Exception:
        # Same rule as the plan push: never a bare error page that
        # reads as "nothing happened". The library id is recorded
        # before scheduling, so a retry cannot duplicate.
        request.session["workout_message"] = (
            "Something went wrong pushing this workout to COROS. "
            "It is still saved here - push again to retry; a retry "
            "reuses the same COROS library copy, so nothing "
            "duplicates.")
    else:
        request.session["workout_message"] = (
            f"Pushed '{workout['name']}' to COROS for {workout['date']}. "
            "Open the COROS app calendar to check it, then sync your "
            "watch.")
    return RedirectResponse(f"/workouts/{workout_id}", status_code=303)


@app.post("/workouts/{workout_id:int}/push")
def push_workout_route(request: Request, workout_id: int,
                       push_date: str = Form("")):
    """Push a saved workout to COROS on the chosen date."""
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    workout = get_saved_workout(user["id"], workout_id)
    if workout is None:
        request.session["workout_message"] = "That workout was not found."
        return RedirectResponse("/workouts", status_code=303)
    try:
        chosen_date = parse_schedule_date(push_date or workout["date"])
    except WorkoutCourseError as exc:
        request.session["workout_message"] = str(exc)
        return RedirectResponse(f"/workouts/{workout_id}", status_code=303)
    return _push_workout_response(request, user, workout_id, chosen_date)



# ---------------------------------------------------------------------------
# Training calendar + plans (Slice C): AI plan, coach-plan import, push
# ---------------------------------------------------------------------------

def _next_monday(today):
    return today - timedelta(days=today.weekday()) + timedelta(days=7) \
        if today.weekday() else today


def _plan_page_context(request, user):
    today = date.today()
    units = units_for(user)
    return {
        "user": user,
        "display_name": display_name_for(user),
        "units": units,
        "unit_label": distance_label(units),
        "elevation_unit_label": "ft" if units == UNITS_MI else "m",
        "pace_label": pace_label(units),
        "coros_connected": get_coros_connection(user["id"]) is not None,
        "today": today.isoformat(),
        "max_start": (today + timedelta(days=14)).isoformat(),
        "plan_message": request.session.pop("plan_message", None),
    }


def _plan_day_display(day, units, today, with_status=False):
    """One plan day (plan dict day or planned_workouts row) ready for
    the calendar/review templates."""
    out = dict(day)
    try:
        day_date = date.fromisoformat(day.get("date") or "")
    except ValueError:
        day_date = today
    out["weekday"] = day_date.strftime("%a")
    out["is_today"] = day_date == today
    distance_km = day.get("distance_km")
    out["distance_display"] = (
        format_distance(distance_km, units) if distance_km else None)
    out["step_lines"] = [
        _workout_step_summary(step, units)
        for step in day.get("steps") or [] if isinstance(step, dict)]
    if with_status:
        if day.get("kind") == "rest":
            out["status_label"] = "Rest day"
            out["status_class"] = "muted"
        elif day.get("kind") == "strength":
            out["status_label"] = "Strength - Tsukiyo calendar only"
            out["status_class"] = "muted"
        elif day.get("coros_scheduled"):
            out["status_label"] = "On your COROS schedule"
            out["status_class"] = "good"
        elif day.get("coros_library_workout_id"):
            out["status_label"] = ("In your COROS library, not "
                                   "scheduled - push again")
            out["status_class"] = "warn"
        elif day_date < today:
            out["status_label"] = "Past - not pushed"
            out["status_class"] = "muted"
        elif day_date > today + timedelta(days=90):
            out["status_label"] = "Pushes when within 90 days"
            out["status_class"] = "muted"
        else:
            out["status_label"] = "Not pushed yet"
            out["status_class"] = "warn"
    return out


def _plan_weeks_list(days, start_date_iso, units, today,
                     with_status=False):
    """Plan days grouped into Monday-start plan weeks for display."""
    try:
        start = date.fromisoformat(start_date_iso or "")
    except ValueError:
        start = today
    weeks = {}
    for day in days:
        try:
            day_date = date.fromisoformat(day.get("date") or "")
        except ValueError:
            continue
        number = max(1, (day_date - start).days // 7 + 1)
        weeks.setdefault(number, []).append(
            _plan_day_display(day, units, today,
                              with_status=with_status))
    out = []
    for number in sorted(weeks):
        week_start = start + timedelta(days=(number - 1) * 7)
        week_end = week_start + timedelta(days=6)
        label = (f"{week_start:%b} {week_start.day} - "
                 f"{week_end:%b} {week_end.day}")
        out.append({"number": number, "label": label,
                    "days": weeks[number]})
    return out


def _plan_review_response(request, user, plan, source, source_label,
                          import_notes="", goal_race_name="",
                          goal_race_date="", goal_distance_km="",
                          validation_errors=None, retry_url="/plan",
                          plan_ramp_warnings=None, recent_weekly_text=""):
    ctx = _plan_page_context(request, user)
    today = date.today()
    ctx.update({
        "plan": plan,
        "plan_json": json.dumps(plan),
        "source": source,
        "source_label": source_label,
        "import_notes": import_notes,
        "ramp_warnings": plan_ramp_warnings or [],
        "recent_weekly_text": recent_weekly_text,
        "goal_race_name": goal_race_name or "",
        "goal_race_date": goal_race_date or "",
        "goal_distance_km": goal_distance_km or "",
        "validation_errors": validation_errors,
        "retry_url": retry_url,
        "plan_summary_text": plan_summary(plan, ctx["units"])["text"],
        "weeks_list": _plan_weeks_list(
            plan.get("days") or [], plan.get("start_date"),
            ctx["units"], today),
    })
    return templates.TemplateResponse(request, "plan_review.html", ctx)


def _calendar_today_summary(plan, days, units, today):
    """What today holds, for the top of the calendar: the scheduled
    workout (or rest/strength/gap), or where today sits relative to
    the plan (before it starts, after it ends, no plan at all).
    Uses date.today() like every other date in the app."""
    label = today.strftime("%A, %B ") + str(today.day)
    if plan is None:
        return {"state": "no_plan", "today_label": label,
                "headline": "No workout scheduled today",
                "detail": "You do not have a training plan yet. "
                          "Generate one with AI or import your "
                          "coach's plan below.",
                "day": None}
    dated = []
    for day in days:
        try:
            dated.append((date.fromisoformat(day.get("date") or ""), day))
        except ValueError:
            continue
    dated.sort(key=lambda pair: pair[0])
    for day_date, day in dated:
        if day_date == today:
            display = _plan_day_display(day, units, today,
                                         with_status=True)
            if day.get("kind") == "rest":
                headline = "Rest day today"
                detail = "Nothing scheduled - recovery is the workout."
            elif day.get("kind") == "strength":
                headline = "Strength today"
                detail = (display["name"] + " - on your Tsukiyo "
                          "calendar only, COROS workouts cover run, "
                          "cycle, and trail.")
            else:
                headline = "Today: " + display["name"]
                bits = [display["kind"], display["sport"]]
                if display.get("duration_min"):
                    bits.append(str(display["duration_min"]) + " min")
                if display.get("distance_display"):
                    bits.append(display["distance_display"])
                detail = " - ".join(bits) + ". " + display["status_label"] + "."
            return {"state": day.get("kind") or "workout",
                    "today_label": label, "headline": headline,
                    "detail": detail, "day": display}
    if dated and today < dated[0][0]:
        first_date, first = dated[0]
        wait = (first_date - today).days
        when = "tomorrow" if wait == 1 else "in " + str(wait) + " days"
        return {"state": "before_start", "today_label": label,
                "headline": "No workout scheduled today",
                "detail": "Your plan starts " + when + " (" +
                          first_date.strftime("%A, %B ") +
                          str(first_date.day) + ") with " +
                          (first.get("name") or "your first workout") + ".",
                "day": None}
    if dated and today > dated[-1][0]:
        return {"state": "after_end", "today_label": label,
                "headline": "No workout scheduled today",
                "detail": "This plan ended on " +
                          dated[-1][0].isoformat() + ". Generate or "
                          "import the next block when you are ready.",
                "day": None}
    return {"state": "gap", "today_label": label,
            "headline": "No workout scheduled today",
            "detail": "Nothing on the plan for today - it reads as "
                      "an unscheduled rest day.",
            "day": None}


@app.get("/calendar")
def calendar_page(request: Request):
    """The active plan by week, with per-day COROS push status."""
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    ctx = _plan_page_context(request, user)
    plan = get_training_plan(user["id"])
    ctx["plan"] = plan
    ctx["weeks_list"] = []
    ctx["plan_summary_text"] = None
    days = []
    if plan is not None:
        days = list_plan_days(user["id"], plan["id"])
        ctx["weeks_list"] = _plan_weeks_list(
            days, plan["start_date"], ctx["units"], date.today(),
            with_status=True)
        if plan.get("plan"):
            ctx["plan_summary_text"] = plan_summary(
                plan["plan"], ctx["units"])["text"]
    ctx["today_summary"] = _calendar_today_summary(
        plan, days, ctx["units"], date.today())
    return templates.TemplateResponse(request, "calendar.html", ctx)


@app.get("/plan")
def plan_generate_page(request: Request):
    """Simpler AI plan form: training block first, race optional."""
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    ctx = _plan_page_context(request, user)
    ctx["has_plan"] = get_training_plan(user["id"]) is not None
    ctx["values"] = {
        "weeks": 8,
        "goal_distance": "",
        "days_per_week": 5,
        "weekday_minutes": 60,
        "weekend_long_hours": 4,
        "weekend_long_extra_minutes": 0,
        "experience": "first_ultra",
        "start_date": _next_monday(date.today()).isoformat(),
        "goal_race_name": "",
        "goal_race_date": "",
        "goal_elevation": "",
    }
    submitted = request.session.pop("plan_form_values", None)
    if isinstance(submitted, dict):
        ctx["values"].update(submitted)
    return templates.TemplateResponse(request, "plan_generate.html", ctx)


def _form_int_value(value):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


@app.post("/plan/generate")
@limiter.limit("10/hour")
def plan_generate_route(request: Request,
                        weeks: str = Form(""),
                        goal_distance: str = Form(""),
                        days_per_week: str = Form(""),
                        weekday_minutes: str = Form(""),
                        weekend_long_hours: str = Form(""),
                        weekend_long_extra_minutes: str = Form("0"),
                        experience: str = Form(""),
                        start_date: str = Form(""),
                        goal_race_name: str = Form(""),
                        goal_race_date: str = Form(""),
                        goal_elevation: str = Form("")):
    """Generate an AI plan and show it for review. Nothing stored
    until confirm. Required answers are explicit; race details are
    optional and never filled secretly from a stored race plan."""
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    units = units_for(user)
    submitted_values = {
        "weeks": weeks, "goal_distance": goal_distance,
        "days_per_week": days_per_week,
        "weekday_minutes": weekday_minutes,
        "weekend_long_hours": weekend_long_hours,
        "weekend_long_extra_minutes": weekend_long_extra_minutes,
        "experience": experience, "start_date": start_date,
        "goal_race_name": goal_race_name,
        "goal_race_date": goal_race_date,
        "goal_elevation": goal_elevation,
    }
    errors = []
    weeks_value = _form_int_value(weeks)
    if weeks_value is None or not 4 <= weeks_value <= 16:
        errors.append("Plan length must be 4 to 16 weeks.")
    distance_value = _parse_float(goal_distance)
    if distance_value is None or distance_value <= 0:
        errors.append("Goal distance is required.")
        goal_km = None
    else:
        goal_km = (distance_value * MI_TO_KM if units == UNITS_MI
                   else distance_value)
        if goal_km > 500:
            errors.append("Goal distance looks too large; check it.")
    days_value = _form_int_value(days_per_week)
    if days_value is None or not 3 <= days_value <= 7:
        errors.append("Training days per week must be 3 to 7.")
    weekday_value = _form_int_value(weekday_minutes)
    if weekday_value is None or not 20 <= weekday_value <= 240:
        errors.append(
            "Weekday time available must be 20 to 240 minutes.")
    long_hours = _form_int_value(weekend_long_hours)
    long_extra = _form_int_value(weekend_long_extra_minutes)
    weekend_value = None
    if long_hours is None or long_extra is None \
            or not 0 <= long_hours <= 12 \
            or not 0 <= long_extra <= 59:
        errors.append(
            "Weekend long-run time must be entered as hours and "
            "minutes (minutes from 0 to 59).")
    else:
        weekend_value = long_hours * 60 + long_extra
        if not 45 <= weekend_value <= 720:
            errors.append(
                "Weekend long-run time must total 45 minutes to "
                "12 hours.")
        elif weekday_value is not None \
                and weekend_value < weekday_value:
            errors.append(
                "Weekend long-run time should be at least your "
                "weekday time, because long runs are longer.")
    if experience not in EXPERIENCE_LEVELS:
        errors.append("Choose your experience level.")
    today = date.today()
    start_text = start_date.strip()
    if not start_text:
        start_value = _next_monday(today)
        submitted_values["start_date"] = start_value.isoformat()
    else:
        try:
            start_value = date.fromisoformat(start_text)
        except ValueError:
            start_value = None
            errors.append("Start date must be a valid date.")
        else:
            if start_value < today or \
                    (start_value - today).days > 14:
                errors.append(
                    "Start date must be today through 14 days from "
                    "today.")
    race_date_text = goal_race_date.strip()
    if race_date_text:
        try:
            date.fromisoformat(race_date_text)
        except ValueError:
            errors.append("Race date must be a valid date, or blank.")
    elevation_value = None
    if goal_elevation.strip():
        elevation_number = _parse_float(goal_elevation)
        if elevation_number is None or elevation_number < 0:
            errors.append(
                "Race elevation gain must be zero or more, or blank.")
        else:
            elevation_value = (
                elevation_number / 3.28084 if units == UNITS_MI
                else elevation_number)
            if elevation_value > 20000:
                errors.append(
                    "Race elevation gain looks too large; check it.")
    if errors:
        request.session["plan_form_values"] = submitted_values
        request.session["plan_message"] = " ".join(errors)
        return RedirectResponse("/plan", status_code=303)
    form = {
        "weeks": weeks_value,
        "goal_distance_km": goal_km,
        "days_per_week": days_value,
        "weekday_minutes": weekday_value,
        "weekend_long_minutes": weekend_value,
        "experience": experience,
        "start_date": start_value.isoformat(),
        "goal_race_name": goal_race_name.strip() or None,
        "goal_race_date": race_date_text or None,
        "goal_elevation_m": elevation_value,
    }
    inputs = build_plan_inputs(
        user, get_activities_for_user(user["id"]), None,
        get_fitness_assessment(user["id"]), form)
    try:
        plan = request_ai_plan(inputs)
    except AIPlanNotConfigured:
        request.session["plan_form_values"] = submitted_values
        request.session["plan_message"] = (
            "AI plans are not set up on this server yet. "
            "Import a coach plan, or build workouts by hand.")
        return RedirectResponse("/plan", status_code=303)
    except AIPlanError as exc:
        request.session["plan_form_values"] = submitted_values
        if "failed validation" in str(exc):
            request.session["plan_message"] = (
                "The AI plan did not check out, so nothing was "
                "saved. Generate again - it usually lands clean "
                "on a second try.")
        elif "could not read" in str(exc):
            request.session["plan_message"] = str(exc)
        else:
            request.session["plan_message"] = (
                f"Could not generate a plan: {exc}")
        return RedirectResponse("/plan", status_code=303)
    return _plan_review_response(
        request, user, plan, "ai",
        "Generated by the AI from your training numbers.",
        import_notes=inputs.get("race_timing_note") or "",
        goal_race_name=inputs.get("goal_race") or "",
        goal_race_date=inputs.get("goal_race_date") or "",
        goal_distance_km=goal_km)


@app.get("/plan/import")
def plan_import_page(request: Request):
    """Coach-plan import form: paste or upload, then review."""
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    ctx = _plan_page_context(request, user)
    ctx["has_plan"] = get_training_plan(user["id"]) is not None
    ctx["start_date"] = _next_monday(date.today()).isoformat()
    return templates.TemplateResponse(request, "plan_import.html", ctx)


@app.post("/plan/import")
@limiter.limit("10/hour")
async def plan_import_route(request: Request,
                            plan_text: str = Form(""),
                            plan_file: UploadFile = File(None),
                            start_date: str = Form("")):
    """Translate a pasted/uploaded coach plan and show it for review.

    Only the plan text goes to the AI translator. The parsed plan is
    validated strictly; problems are shown on the review page with
    the parsed days, and nothing is stored until confirm."""
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    today = date.today()
    try:
        start = date.fromisoformat(start_date.strip()) \
            if start_date.strip() else _next_monday(today)
    except ValueError:
        start = None
    if start is None or start < today \
            or (start - today).days > 14:
        request.session["plan_message"] = (
            "Pick a start date from today through 14 days out - "
            "that is as far ahead as COROS lets a plan begin.")
        return RedirectResponse("/plan/import", status_code=303)
    try:
        if plan_file is not None and plan_file.filename:
            data = await _read_upload_capped(
                plan_file, MAX_IMPORT_FILE_BYTES,
                "That file is too big to import (limit 5 MB). "
                "Upload just the training-plan pages or sheet.")
            text = extract_plan_text(plan_file.filename, data)
        elif plan_text.strip():
            text = clean_pasted_text(plan_text)
        else:
            raise PlanImportError(
                "Paste the plan or choose a plan file first.")
    except (PlanImportError, UploadTooBig) as exc:
        request.session["plan_message"] = str(exc)
        return RedirectResponse("/plan/import", status_code=303)
    try:
        plan, notes = translate_plan_text(text, start, validate=False)
    except AIPlanNotConfigured:
        request.session["plan_message"] = (
            "Plan import is not set up on this server yet "
            "(no AI translator key).")
        return RedirectResponse("/plan/import", status_code=303)
    except AIPlanError as exc:
        request.session["plan_message"] = (
            f"Could not translate that plan: {exc}")
        return RedirectResponse("/plan/import", status_code=303)
    validation_errors = None
    warnings = []
    recent_text = ""
    try:
        # Import floor is 1 week (coaches send week by week) and
        # the ramp guard warns instead of rejecting: a coach's
        # deliberate big week is theirs to prescribe. The AI door
        # keeps the 4-week floor and the hard ramp guard. See
        # ai_plan.validate_plan.
        validate_plan(plan, min_weeks=MIN_IMPORT_WEEKS,
                      ramp_as_warning=True)
        units = units_for(user)
        warnings = ramp_warnings(plan, units)
        if warnings:
            weekly_km = recent_weekly_km(
                get_activities_for_user(user["id"]))
            if weekly_km:
                recent_text = (
                    "Your recent weeks have been around "
                    f"{round(convert_distance(weekly_km, units), 1)} "
                    f"{distance_label(units)}.")
    except AIPlanError as exc:
        validation_errors = str(exc)
    return _plan_review_response(
        request, user, plan, "import",
        "Translated from your coach's plan.",
        import_notes=notes,
        validation_errors=validation_errors,
        retry_url="/plan/import",
        plan_ramp_warnings=warnings,
        recent_weekly_text=recent_text)


@app.post("/plan/confirm")
async def plan_confirm_route(request: Request):
    """Store a reviewed plan as the active plan.

    The plan comes back from the review form and is re-validated
    here, so what lands in the database is always a plan that passed
    strict validation, with any days the user unticked removed."""
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    form = await request.form()
    raw = form.get("plan_json") or ""
    source = form.get("source") or ""
    retry_url = "/plan/import" if source == "import" else "/plan"
    try:
        if len(raw) > 300000:
            raise ValueError("plan too large")
        plan = json.loads(raw)
        if not isinstance(plan, dict):
            raise ValueError("plan is not an object")
    except ValueError:
        request.session["plan_message"] = (
            "That plan could not be read back. Generate or import "
            "it again.")
        return RedirectResponse(retry_url, status_code=303)
    include = set(form.getlist("include_day"))
    if include:
        plan["days"] = [day for day in plan.get("days") or []
                        if isinstance(day, dict)
                        and day.get("date") in include]
    name = (form.get("plan_name") or "").strip()
    if name:
        plan["name"] = name[:100]
    try:
        # Same rules as the door the plan came through: imported
        # coach plans may be 1 week and a ramp jump only warned at
        # review, so confirm must not re-block it; AI-generated
        # plans stay 4+ weeks with the hard ramp guard.
        if source == "import":
            validate_plan(plan, min_weeks=MIN_IMPORT_WEEKS,
                          ramp_as_warning=True)
        else:
            validate_plan(plan)
    except AIPlanError as exc:
        return _plan_review_response(
            request, user, plan, source,
            "This plan still needs a fix before it can be saved.",
            goal_race_name=form.get("goal_race_name") or "",
            goal_race_date=form.get("goal_race_date") or "",
            goal_distance_km=form.get("goal_distance_km") or "",
            validation_errors=str(exc), retry_url=retry_url)
    goal_km = _parse_float(form.get("goal_distance_km") or "")
    saved = save_training_plan(
        user["id"], plan,
        goal_race_name=(form.get("goal_race_name") or "").strip()
        or None,
        goal_race_date=(form.get("goal_race_date") or "").strip()
        or None,
        goal_distance_km=goal_km,
        ai_model=AI_PLAN_MODEL if source == "ai" else None)
    set_training_plan_status(saved["id"], "active")
    save_planned_workouts(saved["id"], user["id"], plan["days"])
    request.session["plan_message"] = (
        f"Saved '{plan['name']}'. Push it to COROS when ready - "
        "every upcoming workout lands on your watch.")
    return RedirectResponse("/calendar", status_code=303)


@app.post("/plan/push/check")
def plan_push_check_route(request: Request):
    """Dry-run COROS push eligibility for the current user's plan.

    Login-required and owner-scoped through check_plan_push(user id).
    It makes no COROS/network call and writes no push ledger rows.
    """
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    try:
        summary = check_plan_push(user["id"])
    except CorosSyncError as exc:
        request.session["plan_message"] = str(exc)
    else:
        request.session["plan_message"] = plan_push_dry_run_text(summary)
    return RedirectResponse("/calendar", status_code=303)


@app.post("/plan/push")
def plan_push_route(request: Request):
    """Push every upcoming plan day to COROS, skipping what is
    already there. Per-day results come back as one plain message."""
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    try:
        summary = push_plan_to_coros(user["id"])
    except CorosNotConnected as exc:
        request.session["plan_message"] = (
            f"{exc} Connect in Settings, then push again.")
    except CorosSyncError as exc:
        request.session["plan_message"] = str(exc)
    except Exception:
        # A push must never end in a bare error page that reads as
        # "nothing happened". Per-day ledger rows make a retry safe:
        # days that did land are skipped next time.
        request.session["plan_message"] = (
            "Something went wrong pushing the plan to COROS. "
            "Some days may have landed - check the statuses below, "
            "then push again; days already on the watch are "
            "skipped, so nothing duplicates.")
    else:
        request.session["plan_message"] = plan_push_summary_text(summary)
    return RedirectResponse("/calendar", status_code=303)


@app.post("/plan/delete")
def plan_delete_route(request: Request):
    """Delete the saved plan. Workouts already on COROS stay there;
    COROS has no delete through this connection."""
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    if delete_training_plan(user["id"]):
        request.session["plan_message"] = (
            "Plan deleted from Tsukiyo. Workouts already pushed "
            "stay on your COROS calendar - delete those in the "
            "COROS app if you want them gone.")
    else:
        request.session["plan_message"] = "No plan to delete."
    return RedirectResponse("/calendar", status_code=303)


def _coros_redirect_uri(request: Request):
    """Where COROS sends the user back after sign-in. Derived from the
    app's own base URL, so it is the local address on his machine and
    the live address on Fly — no hardcoding either one."""
    return str(request.base_url).rstrip("/") + "/coros/callback"


@app.get("/coros/connect")
def coros_connect(request: Request):
    """Start the COROS OAuth flow: register this app with COROS if needed
    (dynamic client registration — no application or approval), then send
    the user to COROS to sign in and authorize access."""
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    redirect_uri = _coros_redirect_uri(request)
    conn = get_coros_connection(user["id"])
    client_id = conn.get("client_id") if conn and conn.get("redirect_uri") == redirect_uri else None
    if client_id is None:
        try:
            client_id = register_client(redirect_uri)
        except CorosOAuthError as exc:
            request.session["coros_message"] = f"Could not start the COROS connection: {exc}"
            return RedirectResponse("/", status_code=303)
    state = new_state()
    verifier = new_code_verifier()
    request.session["coros_oauth_state"] = state
    request.session["coros_oauth_verifier"] = verifier
    request.session["coros_oauth_client_id"] = client_id
    request.session["coros_oauth_redirect_uri"] = redirect_uri
    return RedirectResponse(
        authorization_url(client_id, redirect_uri, state, code_challenge(verifier)),
        status_code=303,
    )


@app.get("/coros/callback")
def coros_callback(request: Request, code: str = "", state: str = "", error: str = ""):
    """COROS redirects here after sign-in. Verifies the state token, swaps
    the code for access + refresh tokens, and stores them (Fernet-
    encrypted in SQLite - see app/token_crypto.py)."""
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    saved_state = request.session.pop("coros_oauth_state", None)
    verifier = request.session.pop("coros_oauth_verifier", None)
    client_id = request.session.pop("coros_oauth_client_id", None)
    redirect_uri = request.session.pop("coros_oauth_redirect_uri", None)
    if error:
        request.session["coros_message"] = f"COROS connection cancelled: {error}"
        return RedirectResponse("/", status_code=303)
    if not code or not state or state != saved_state or not verifier or not client_id:
        request.session["coros_message"] = "COROS connection failed (bad or expired sign-in attempt) — try again."
        return RedirectResponse("/", status_code=303)
    try:
        tokens = exchange_code(client_id, code, redirect_uri, verifier)
    except CorosOAuthError as exc:
        request.session["coros_message"] = f"COROS connection failed: {exc}"
        return RedirectResponse("/", status_code=303)
    try:
        save_coros_connection(user["id"], tokens, client_id, redirect_uri)
    except TokenCryptoError:
        request.session["coros_message"] = (
            "COROS connection failed: token encryption is not set up yet - "
            "set TOKEN_ENCRYPTION_KEY on the server first.")
        return RedirectResponse("/", status_code=303)
    request.session["coros_message"] = "COROS connected — hit Sync now to pull in your recent runs."
    return RedirectResponse("/", status_code=303)


@app.post("/coros/sync")
def coros_sync(request: Request):
    """Manual sync: pull recent COROS activities and import them.
    If an auto-sync is already running, say so instead of starting
    a second sync for the same user."""
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    if not try_begin_auto_sync():
        request.session["coros_message"] = (
            "A sync is already running - try again in a minute.")
        return RedirectResponse("/", status_code=303)
    try:
        summary = sync_recent_activities(user["id"])
        request.session["coros_message"] = sync_summary_text(summary)
        # A push nudge when runs actually arrived - silent when
        # nothing was new, and never allowed to break the sync.
        notify_sync_imported(user["id"], summary.get("imported", 0))
    except CorosNotConnected:
        request.session["coros_message"] = "Connect your COROS account first."
    except (CorosSyncError, CorosMcpError) as exc:
        request.session["coros_message"] = f"COROS sync failed: {exc}"
    finally:
        finish_auto_sync()
    return RedirectResponse("/", status_code=303)


@app.post("/coros/disconnect")
def coros_disconnect(request: Request):
    """Revoke the COROS token (best effort) and forget the connection."""
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    conn = get_coros_connection(user["id"])
    if conn is not None:
        if conn.get("access_token") and conn.get("client_id"):
            revoke_token(conn["client_id"], conn["access_token"])
        delete_coros_connection(user["id"])
    request.session["coros_message"] = "COROS disconnected."
    return RedirectResponse("/", status_code=303)


def _garmin_redirect_uri(request: Request):
    """Where Garmin sends the user back after authorizing. Derived from
    the app's own base URL, so it is the local address on his machine
    and the live address on Fly - no hardcoding either one."""
    return str(request.base_url).rstrip("/") + "/garmin/callback"


@app.get("/garmin/connect")
def garmin_connect(request: Request):
    """Start the Garmin OAuth 2.0 + PKCE flow: generate a code
    verifier + state, stash them in the session, and send the user to
    Garmin to authorize. No server round-trip happens here - the
    authorize URL is built locally from the client id."""
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    if not garmin_configured():
        request.session["garmin_message"] = (
            "Garmin is not set up yet - the app needs its "
            "GARMIN_CLIENT_ID and GARMIN_CLIENT_SECRET first.")
        return RedirectResponse("/settings", status_code=303)
    redirect_uri = _garmin_redirect_uri(request)
    client_id, _secret = garmin_client_credentials()
    verifier = garmin_new_code_verifier()
    state = garmin_new_state()
    request.session["garmin_code_verifier"] = verifier
    request.session["garmin_oauth_state"] = state
    return RedirectResponse(
        garmin_authorization_url(
            client_id, redirect_uri, state,
            garmin_code_challenge(verifier)),
        status_code=303,
    )


@app.get("/garmin/callback")
def garmin_callback(request: Request, code: str = "", state: str = "",
                    error: str = "", error_description: str = ""):
    """Garmin redirects here after authorization with ?code=<code>
    &state=<state>. Verifies the state against the one stored in the
    session (the PKCE code verifier is what proves this callback
    belongs to the connect attempt that started it), swaps the code
    for an access token + refresh token, and stores them
    (Fernet-encrypted in SQLite - see app/token_crypto.py). A denial
    at Garmin lands here with an error and is shown as a plain
    message, never a crash."""
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    saved_verifier = request.session.pop("garmin_code_verifier", None)
    saved_state = request.session.pop("garmin_oauth_state", None)
    if error:
        request.session["garmin_message"] = (
            "Garmin connection cancelled - you did not authorize Tsukiyo.")
        return RedirectResponse("/settings", status_code=303)
    if not code:
        request.session["garmin_message"] = (
            "Garmin connection cancelled - Garmin did not authorize this "
            "connection. Try again.")
        return RedirectResponse("/settings", status_code=303)
    if not state or state != saved_state or not saved_verifier:
        request.session["garmin_message"] = (
            "Garmin connection failed (bad or expired sign-in attempt) - try again.")
        return RedirectResponse("/settings", status_code=303)
    try:
        tokens = garmin_exchange_code(
            code, _garmin_redirect_uri(request), saved_verifier)
    except (GarminOAuthError, GarminNotConfigured) as exc:
        request.session["garmin_message"] = f"Garmin connection failed: {exc}"
        return RedirectResponse("/settings", status_code=303)
    try:
        # Pings identify the user only by Garmin's userId; without
        # storing it now, activity sync could never map a ping back
        # to this account.
        garmin_user_id = garmin_fetch_user_id(tokens["access_token"])
    except GarminOAuthError as exc:
        request.session["garmin_message"] = f"Garmin connection failed: {exc}"
        return RedirectResponse("/settings", status_code=303)
    try:
        save_garmin_connection(user["id"], tokens["access_token"],
                               tokens.get("refresh_token"),
                               tokens.get("expires_at"),
                               garmin_user_id=garmin_user_id)
    except TokenCryptoError:
        request.session["garmin_message"] = (
            "Garmin connection failed: token encryption is not set up yet - "
            "set TOKEN_ENCRYPTION_KEY on the server first.")
        return RedirectResponse("/settings", status_code=303)
    request.session["garmin_message"] = "Garmin connected."
    return RedirectResponse("/settings", status_code=303)


@app.post("/garmin/disconnect")
def garmin_disconnect(request: Request):
    """Deregister at Garmin (best effort) and forget the tokens."""
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    if get_garmin_connection(user["id"]) is not None:
        try:
            garmin_delete_registration(
                garmin_ensure_fresh_token(user["id"]))
        except Exception:
            pass  # local disconnect proceeds regardless
    delete_garmin_connection(user["id"])
    request.session["garmin_message"] = "Garmin disconnected."
    return RedirectResponse("/settings", status_code=303)


@app.post("/garmin/webhook")
async def garmin_webhook(request: Request, background_tasks: BackgroundTasks):
    """Garmin Activity File ping receiver (public, server-to-server).

    Garmin POSTs {"activityFiles": [...]} here when a connected user
    records a new activity; each entry carries a one-time callback
    URL for the raw FIT file. Answer 200 immediately and process in
    the background - Garmin's ping timeout is 30 seconds and holding
    it open during callbacks is their documented instability cause.
    The garmin-client-id header must match our client id when Garmin
    is configured; payload URLs are allowlist-validated in
    app/garmin_sync.py before any fetch (SSRF guard)."""
    client_id, _secret = garmin_client_credentials()
    if client_id and request.headers.get("garmin-client-id") != client_id:
        return JSONResponse({"ok": False}, status_code=403)
    body = await request.body()
    if len(body) > 1024 * 1024:
        return JSONResponse({"ok": False}, status_code=413)
    try:
        payload = json.loads(body or b"{}")
    except ValueError:
        return JSONResponse({"ok": False}, status_code=400)
    background_tasks.add_task(garmin_process_ping, payload)
    return JSONResponse({"ok": True})



def _run_auto_sync_in_background():
    """Background-task wrapper for the scheduled trigger: run every due
    auto-sync, then release the in-process lock whatever happened.
    The same 15-minute trigger also drives the scheduled weekly
    email (Sundays 10:00 America/Chicago): run_due_weekly_emails
    is a cheap no-op outside that window and claims each user's
    week in the DB before sending, so riding this trigger needs
    no second scheduled Machine and can never double-send. An
    email failure must never break sync, hence its own guard."""
    try:
        run_auto_sync_all()
        try:
            run_due_weekly_emails()
        except Exception as exc:
            print(f"weekly email pass failed: {exc}")
    finally:
        finish_auto_sync()


@app.post("/internal/auto-sync")
def trigger_auto_sync_endpoint(request: Request, background_tasks: BackgroundTasks):
    """15-minute trigger for COROS auto-sync. Called by the Fly scheduled
    Machine (python -m app.auto_sync), which only POSTs here - it
    cannot read the DB itself because a Fly volume attaches to one
    Machine only. Authenticated by a shared secret, never by login:
    the trigger machine is not a user. Returns 202 at once; the sync
    runs in a background task so a slow COROS call cannot hang the
    trigger or hit the proxy timeout. If AUTO_SYNC_SECRET is unset
    the endpoint is closed (503), never open."""
    secret = os.environ.get("AUTO_SYNC_SECRET", "")
    auth = request.headers.get("authorization", "")
    if not secret:
        return JSONResponse({"status": "not-configured"}, status_code=503)
    if not secrets.compare_digest(auth, f"Bearer {secret}"):
        return JSONResponse({"status": "unauthorized"}, status_code=401)
    if not try_begin_auto_sync():
        return JSONResponse({"status": "already-running"}, status_code=202)
    background_tasks.add_task(_run_auto_sync_in_background)
    return JSONResponse({"status": "started"}, status_code=202)

@app.post("/internal/backfill-uploads")
def backfill_uploads_endpoint(request: Request):
    """One-time restore of missing upload files from COROS. Same
    secret gate as /internal/auto-sync: 503 when AUTO_SYNC_SECRET is
    unset, 401 on a bad secret. Runs synchronously, like manual Sync
    now, and returns the merged backfill summary as JSON, so the
    caller sees what was restored. Idempotent: only files missing
    from the volume are downloaded, so a second run restores nothing.
    Takes the sync lock first, so a backfill never runs alongside a
    sync and double-spends the daily FIT cap (202 when one is
    already running)."""
    secret = os.environ.get("AUTO_SYNC_SECRET", "")
    auth = request.headers.get("authorization", "")
    if not secret:
        return JSONResponse({"status": "not-configured"}, status_code=503)
    if not secrets.compare_digest(auth, f"Bearer {secret}"):
        return JSONResponse({"status": "unauthorized"}, status_code=401)
    if not try_begin_auto_sync():
        return JSONResponse({"status": "already-running"}, status_code=202)
    try:
        return JSONResponse(backfill_all_users(), status_code=200)
    finally:
        finish_auto_sync()



@app.post("/upload")
def upload(request: Request, file: UploadFile):
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    try:
        _check_upload_size(file, MAX_RUN_UPLOAD_BYTES,
                           RUN_UPLOAD_TOO_BIG_MESSAGE)
    except UploadTooBig as exc:
        request.session["upload_error"] = str(exc)
        return RedirectResponse("/settings", status_code=303)
    safe_name = Path(file.filename).name
    # Stored under the user's own folder (uploads/<user_id>/): the
    # filename namespace is per-user, so no upload can read, replace,
    # or collide with another user's run file whatever name it
    # arrived with (Dec 11 audit, High 1).
    dest = upload_path(UPLOAD_DIR, user["id"], safe_name)
    # Filename collision within this user's own uploads: the
    # (user_id, filename) constraint would silently drop the new row
    # while the file write replaced the stored run - and the old
    # activity would lose its route. Reject with a clear message
    # instead. (Checked against the DB, not the folder: a file with
    # no activity row behind it is an orphan, and overwriting an
    # orphan loses nothing.)
    existing_names = {a["filename"] for a in get_activities_for_user(user["id"])}
    if safe_name in existing_names:
        request.session["upload_error"] = (
            f"You already uploaded a file called {safe_name} - rename "
            "the file and try again."
        )
        return RedirectResponse("/settings", status_code=303)
    # Parse from a temp file first, like the COROS import does: a bad
    # upload must never delete or replace a good stored file.
    suffix = ".fit" if file.filename.lower().endswith(".fit") else ".gpx"
    tmp = UPLOAD_DIR / f".upload-tmp-{secrets.token_hex(8)}{suffix}"
    try:
        _copy_upload_capped(file, tmp, MAX_RUN_UPLOAD_BYTES,
                            RUN_UPLOAD_TOO_BIG_MESSAGE)
    except UploadTooBig as exc:
        tmp.unlink(missing_ok=True)
        request.session["upload_error"] = str(exc)
        return RedirectResponse("/settings", status_code=303)
    try:
        if file.filename.lower().endswith(".fit"):
            parsed = parse_fit(str(tmp))
        else:
            parsed = parse_gpx(str(tmp))
        if not parsed["distance_km"]:
            raise ValueError("no track points found")
    except TooManyPointsError as exc:
        # Over the parser safety cap: the message is user-facing.
        tmp.unlink(missing_ok=True)
        request.session["upload_error"] = str(exc)
        return RedirectResponse("/settings", status_code=303)
    except Exception:
        tmp.unlink(missing_ok=True)
        request.session["upload_error"] = (
            "That file couldn't be read as a run — check it's a .gpx export "
            "from Strava or Garmin, or a .fit file from your watch, and try again."
        )
        return RedirectResponse("/settings", status_code=303)
    # No-GPS warning: the share image re-reads the stored file for its
    # route, so a file with no track points is a silent surprise later.
    # Warn now, while the user is still looking at the upload. The
    # parser already knows - no second parse of the file.
    has_gps = bool(parsed.get("has_gps"))
    ngp = normalized_graded_pace(parsed.get("points") or [])
    parsed["ngp_s_per_km"] = ngp
    parsed["rtss"] = rtss(parsed["duration_s"], ngp, user.get("threshold_pace_s_per_km"))
    parsed.update(fade_columns(parsed.get("points") or [], parsed["distance_km"], parsed["duration_s"]))
    parsed.update(descent_columns(parsed.get("points") or []))
    parsed["day_chunks"] = day_chunks_json(parsed.get("points") or [], parsed["start_time"], user.get("threshold_pace_s_per_km"))
    if not insert_activity(safe_name, parsed, user["id"]):
        # Lost a same-name race against a concurrent upload of our
        # own: the row was ignored, so the file must not move either.
        tmp.unlink(missing_ok=True)
        request.session["upload_error"] = (
            f"You already uploaded a file called {safe_name} - rename "
            "the file and try again."
        )
        return RedirectResponse("/settings", status_code=303)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp.replace(dest)  # replace, not rename: on Windows rename() fails
    # when the target already exists; replace() overwrites on both.
    log_event(user["id"], "upload")
    if not has_gps:
        request.session["dashboard_message"] = (
            "Saved, but this file has no GPS track - the share image will show stats only."
        )
    return RedirectResponse("/", status_code=303)



@app.get("/activities/{activity_id}")
def activity_detail(request: Request, activity_id: int):
    """One activity, with its night-fade quarters. 404 when the run
    does not exist or belongs to someone else."""
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    a = get_activity_by_id(activity_id)
    if a is None or a.get("user_id") != user["id"]:
        raise HTTPException(status_code=404, detail="Activity not found")
    units = units_for(user)
    prs = personal_records(get_activities_for_user(user["id"]))
    _activity_display(a, units=units, prs=prs)
    fuel = _fuel_rows(a, user)
    # Route map: the share image re-reads the stored file for its
    # route, so mirror the PNG route - GPS only when the stored
    # file actually has track points.
    points = []
    if a.get("filename"):
        points = extract_route_points(
            upload_path(UPLOAD_DIR, a["user_id"], a["filename"]))
    return templates.TemplateResponse(request, "activity.html", {
        "user": user,
        "units": units,
        "unit_label": distance_label(units),
        "elevation_unit_label": "ft" if units == UNITS_MI else "m",
        "pace_label": pace_label(units),
        "activity": a,
        "has_gps": bool(points),
        "fuel_rows": fuel["fuel_rows"],
        "fuel_targets": fuel["fuel_targets"],
        "fuel_missed": fuel["fuel_missed"],
        "fuel_all_hit": fuel["fuel_all_hit"],
        "notes_message": request.session.pop("notes_message", None),
        "ai_feedback_message": request.session.pop("ai_feedback_message", None),
        **_share_format_availability(a),
    })

@app.get("/activities/{activity_id}/share-image.png")
def activity_share_image(request: Request, activity_id: int, style: str = "dark",
                         template: str = "route", download: bool = False):
    """A shareable PNG recap of one run: the GPS route as a moonlight-silver line
    on dark, with distance, time, NGP, vert, rTSS, and night fade for
    long runs. template picks the layout - route (the trace as the
    hero), stats (big distance + stat grid, no route), minimal
    (route + dotted stat list), fade (fade % by quarter), fuel
    (carbs per hour vs target), or story (9:16 portrait for
    Instagram Stories); any unknown value falls back to route.
    style=transparent gives the same card with no background,
    for overlaying on photos or video; any other style value falls
    back to the dark card. Login required; 404 for unknown runs or
    runs that belong to someone else. ?download=1 serves it as a
    named file instead of an inline image, so a phone browser saves
    it with a real filename."""
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    a = get_activity_by_id(activity_id)
    if a is None or a.get("user_id") != user["id"]:
        raise HTTPException(status_code=404, detail="Activity not found")
    units = units_for(user)
    _activity_display(a, units=units)
    # The fuel card needs the run's fuel log and targets: attach
    # them to the display row so the renderer can draw the card
    # (or its honest "no fuel logged" state) from the same dict.
    fuel = _fuel_rows(a, user)
    a["fuel_rows"] = fuel["fuel_rows"]
    a["fuel_targets"] = fuel["fuel_targets"]
    points = []
    if a.get("filename"):
        points = extract_route_points(
            upload_path(UPLOAD_DIR, a["user_id"], a["filename"]))
    t = template if template in TEMPLATES else "route"
    png = render_share_image(a, units, route_points=points, style=style,
                             template=t)
    headers = {}
    if download:
        suffix = "-transparent" if style == "transparent" else ""
        name = f"tsukiyo-run-{activity_id}"
        if t != "route":
            name += f"-{t}"
        headers["Content-Disposition"] = (
            f'attachment; filename="{name}{suffix}.png"')
    return Response(content=png, media_type="image/png", headers=headers)



@app.get("/activities/{activity_id}/share-image")
def activity_share_image_page(request: Request, activity_id: int,
                              style: str = "dark", template: str = "route"):
    """A page that renders the share PNG as an <img>. On a phone,
    long-pressing a rendered image is what iOS offers "Save to
    Photos" on; a bare link to the PNG only offers copy or
    save-as-file, so the activity page links here instead of
    straight to the PNG. The template picker on this page reloads
    it with ?template=, and the image and the Download PNG link
    always show the same card. Same login/404 rules as the PNG
    route."""
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    a = get_activity_by_id(activity_id)
    if a is None or a.get("user_id") != user["id"]:
        raise HTTPException(status_code=404, detail="Activity not found")
    t = template if template in TEMPLATES else "route"
    return templates.TemplateResponse(request, "share_image.html", {
        "user": user,
        "activity": a,
        "style": "transparent" if style == "transparent" else "dark",
        "template": t,
        **_share_format_availability(a),
    })


def _parse_float(value):
    """Form value -> float, or None for empty/bad input. Negatives
    clamp to 0 (there is no negative fuel)."""
    try:
        num = float((value or "").strip())
    except (ValueError, AttributeError):
        return None
    return max(0.0, num)


@app.post("/fuel-targets")
def save_fuel_targets(request: Request, carbs_g: str = Form(""), sodium_mg: str = Form(""), fluid_oz: str = Form("")):
    """Save the user's per-hour fuel targets (fluid entered in oz,
    stored in ml). Empty clears that target back to the default."""
    user = current_user(request)
    if user is None:
        return _login_response(request)
    fluid_oz_num = _parse_float(fluid_oz)
    set_fuel_targets(
        user["id"],
        _parse_float(carbs_g),
        _parse_float(sodium_mg),
        round(fluid_oz_num * OZ_TO_ML, 1) if fluid_oz_num is not None else None,
    )
    if _is_ajax(request):
        return _json_ok("Fuel targets saved.",
                        targets=get_fuel_targets(user["id"]))
    return RedirectResponse("/settings", status_code=303)


@app.post("/activities/{activity_id}/fuel")
async def save_fuel_log(request: Request, activity_id: int):
    """Save the per-hour fuel log from the activity page. Blank hours
    delete their row; everything else upserts."""
    user = current_user(request)
    if user is None:
        return _login_response(request)
    a = get_activity_by_id(activity_id)
    if a is None or a.get("user_id") != user["id"]:
        raise HTTPException(status_code=404, detail="Activity not found")
    form = await request.form()
    for h in range(1, fuel_hours(a["duration_s"]) + 1):
        carbs = _parse_float(form.get(f"carbs_{h}"))
        sodium = _parse_float(form.get(f"sodium_{h}"))
        fluid = _parse_float(form.get(f"fluid_{h}"))
        notes = (form.get(f"notes_{h}") or "").strip()
        if carbs is None and sodium is None and fluid is None and not notes:
            delete_fuel_log(activity_id, h)
        else:
            upsert_fuel_log(activity_id, h, carbs, sodium, fluid, notes)
    if _is_ajax(request):
        return _json_ok("Fuel log saved.",
                        fuel_html=_fuel_log_fragment(a, user))
    return RedirectResponse(f"/activities/{activity_id}", status_code=303)



@app.post("/activities/{activity_id}/notes")
def save_activity_notes(request: Request, activity_id: int, feel: str = Form(""), notes: str = Form("")):
    """Save how the run felt + a comment. Notes only: this never feeds
    load, fitness, or fatigue math - dose stays exact arithmetic."""
    user = current_user(request)
    if user is None:
        return _login_response(request)
    a = get_activity_by_id(activity_id)
    if a is None or a.get("user_id") != user["id"]:
        raise HTTPException(status_code=404, detail="Activity not found")
    try:
        updated = set_activity_notes(activity_id, feel, notes)
        message = "Notes saved."
    except ValueError as exc:
        message = str(exc)
        if _is_ajax(request):
            return _json_error(message)
        request.session["notes_message"] = message
        return RedirectResponse(f"/activities/{activity_id}", status_code=303)
    if _is_ajax(request):
        return _json_ok(message,
                        feel=updated.get("feel") if updated else None,
                        notes=updated.get("notes") if updated else None)
    request.session["notes_message"] = message
    return RedirectResponse(f"/activities/{activity_id}", status_code=303)



@app.post("/activities/{activity_id}/delete")
def delete_activity_route(request: Request, activity_id: int):
    """Delete one run: its activity row, its fuel logs, and the
    uploaded file. Login required and owner-only; a missing run or
    someone else's run just redirects to the Activities list with
    nothing deleted. On success, back to the Activities list."""
    user = current_user(request)
    if user is None:
        return _login_response(request)
    filename = delete_activity(user["id"], activity_id)
    if filename:
        upload_path(UPLOAD_DIR, user["id"], filename).unlink(missing_ok=True)
    return RedirectResponse("/activities", status_code=303)


@app.post("/activities/{activity_id}/ai-feedback")
@limiter.limit("10/hour")
def request_activity_ai_feedback(request: Request, activity_id: int):
    """Get AI coach feedback for a run. Login required. Sends only a
    summary of the run's metrics to OpenAI - never raw GPS points -
    stores the feedback on the activity, and redirects back to it.
    A second request overwrites the stored feedback. A missing key or
    an API failure redirects with a friendly message, never a 500."""
    user = current_user(request)
    if user is None:
        return _login_response(request)
    a = get_activity_by_id(activity_id)
    if a is None or a.get("user_id") != user["id"]:
        raise HTTPException(status_code=404, detail="Activity not found")
    fitness = get_fitness_assessment(user["id"])
    threshold = user.get("threshold_pace_s_per_km") or (fitness or {}).get("threshold_pace_s_per_km")
    summary = build_run_summary(a, threshold, units=units_for(user))
    try:
        text = request_ai_feedback(summary)
    except AIFeedbackNotConfigured:
        request.session["ai_feedback_message"] = "AI feedback is not set up yet - set OPENAI_API_KEY and restart the server."
        return RedirectResponse(f"/activities/{activity_id}", status_code=303)
    except AIFeedbackError:
        request.session["ai_feedback_message"] = "Could not get AI feedback - try again in a bit."
        return RedirectResponse(f"/activities/{activity_id}", status_code=303)
    set_ai_feedback(activity_id, text)
    log_event(user["id"], "ai_feedback")
    request.session["ai_feedback_message"] = "AI feedback ready."
    return RedirectResponse(f"/activities/{activity_id}", status_code=303)



@app.get("/activities")
def activities(request: Request):
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    units = units_for(user)
    acts = get_activities_for_user(user["id"])[::-1]
    prs = personal_records(acts)
    for a in acts:
        _activity_display(a, units=units, prs=prs)
    weekly = weekly_load(acts, units=units)
    # The table shows the 10 most recent runs; ?all=1 shows the lot.
    # Weekly stats, heatmap, and charts still use every activity.
    show_all = request.query_params.get("all") == "1"
    visible = acts if show_all else acts[:10]
    return templates.TemplateResponse(request, "activities.html", {
        "user": user,
        "units": units,
        "unit_label": distance_label(units),
        "elevation_unit_label": "ft" if units == UNITS_MI else "m",
        "pace_label": pace_label(units),
        "activities": visible,
        "show_all": show_all,
        "total_activities": len(acts),
        "prs": prs,
        "weekly": weekly,
        "rolling": rolling_7day(acts, units=units),
        "weekly_detail": weekly_detail(acts, units=units),
        "heatmap": weekly_heatmap(acts, units=units),
        "stats": dashboard_stats(acts, units=units),
    })


@app.get("/api/weekly")
def api_weekly(request: Request):
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    acts = get_activities_for_user(user["id"])
    weekly = weekly_load(acts)
    race_date = user.get("race_date")
    guidance = taper_guidance(acts, race_date) if race_date else None

    return {
        "weekly": weekly,
        "spikes": detect_spikes(weekly),
        "back_to_backs": detect_back_to_backs(acts),
    }

@app.get("/share/{token}")
def shared_profile(request: Request, token: str):
    """Public read-only training profile. No login needed, no email shown, nothing editable - the profile owner is never passed as
    `user`: that name always means the logged-in viewer, so the tab
    bar can link to their own profile. A profile only exists once the user sets a username."""
    user = get_user_by_share_token(token)
    if user is None:
        raise HTTPException(status_code=404, detail="Profile not found")
    acts = get_activities_for_user(user["id"])
    weekly = weekly_load(acts)
    race_date = user.get("race_date")
    guidance = taper_guidance(acts, race_date) if race_date else None

    return templates.TemplateResponse(request, "share.html", {
        "weekly": weekly,
        "rolling": rolling_7day(acts),
        "spikes": detect_spikes(weekly),
        "back_to_backs": detect_back_to_backs(acts),
        "activities": acts[-10:][::-1],
        "race_date": race_date,
        "guidance": guidance,
        "alerts": overtraining_alerts(acts),
    })


@app.get("/users")
def search_users_page(request: Request, q: str = ""):
    """Search public profiles by username or display name. Only users
    with a public username set are ever listed; an empty query shows
    the search box, not every user. No login needed."""
    results = search_users(q) if q.strip() else []
    return templates.TemplateResponse(request, "users.html", {
        "query": q.strip(),
        "user": current_user(request),
        "query": q.strip(),
        "results": results,
    })



@app.get("/u/{username}")
def public_profile(request: Request, username: str):
    """Public profile page at /u/{username}. No login needed, no email
    shown, nothing editable - the user object is never passed to the
    template. A profile only exists once the user sets a username.
    Distances and paces render in the PROFILE OWNER's units: it is
    their page, so their numbers read the way they set them, whoever
    is looking at it."""
    user = get_user_by_username(username)
    if user is None:
        raise HTTPException(status_code=404, detail="Profile not found")
    units = units_for(user)
    acts = get_activities_for_user(user["id"])
    viewer = current_user(request)
    is_own = viewer is not None and viewer["id"] == user["id"]
    ultrasignup_url = user.get("ultrasignup_url") or ""
    ultrasignup_age_group = user.get("ultrasignup_age_group") or ""
    ultrasignup = (get_ultrasignup_results(
                        ultrasignup_url, age_group=ultrasignup_age_group or None)
                    if ultrasignup_url
                    else {"past": [], "upcoming": [], "error": None})
    profile_name = display_name_for(user)
    initials = "".join(
        w[0] for w in profile_name.split() if w)[:2].upper() or "?"
    # Sleep SCORE only, never timing: the latest night's score and
    # its band, via sleep_summary on the owner's sleep rows. Nothing
    # else from the sleep row reaches the template.
    sleep = sleep_summary(get_sleep_for_user(user["id"], days=1))
    upcoming = [{
        "id": r["id"],
        "race_name": r["race_name"],
        "race_date": r["race_date"],
        "distance_display": format_distance(r["distance_km"], units),
    } for r in list_upcoming_races(user["id"])]
    return templates.TemplateResponse(request, "profile.html", {
        "user": viewer,
"pro    file_name": profile_name,
        "profile_name": profile_name,
        "profile_username": user.get("username"),
        "profile_bio": user.get("bio") or "",
        "profile_initials": initials,
        "has_photo": has_profile_photo(user["id"]),
        "member_since": (user.get("created_at") or "")[:10],
        "units": units,
        "unit_label": distance_label(units),
        "elevation_unit_label": "ft" if units == UNITS_MI else "m",
        "pace_label": pace_label(units),
        "stats": dashboard_stats(acts, units=units),
        "run_count": len(acts),
        "activities": [_activity_display(a, units=units) for a in acts[-10:][::-1]],
        "followers": follower_count(user["id"]),
        "following": following_count(user["id"]),
        "is_following": bool(viewer and not is_own and is_following(viewer["id"], user["id"])),
        "is_own": is_own,
        "ultrasignup_url": ultrasignup_url or None,
        "ultrasignup_past": ultrasignup["past"],
        "ultrasignup_upcoming": ultrasignup["upcoming"],
        "ultrasignup_error": ultrasignup["error"],
        "sleep_score": sleep["last_score"],
        "sleep_score_band": sleep["last_score_band"],
        "upcoming_races": upcoming,
    })


def _follow_list_page(request: Request, username: str, kind: str):
    """One shared handler for the two public follow lists: kind is
    "followers" or "following". No login needed, same as the profile
    itself; unknown username 404s."""
    user = get_user_by_username(username)
    if user is None:
        raise HTTPException(status_code=404, detail="Profile not found")
    users = (get_followers(user["id"]) if kind == "followers"
             else get_following(user["id"]))
    viewer = current_user(request)
    viewer_following_ids = ({u["id"] for u in get_following(viewer["id"])}
                            if viewer else set())
    for u in users:
        u["is_self"] = bool(viewer and viewer["id"] == u["id"])
        u["viewer_follows"] = u["id"] in viewer_following_ids
    return templates.TemplateResponse(request, "follow_list.html", {
        "user": viewer,
"pro    file_name": display_name_for(user),
        "profile_name": display_name_for(user),
        "profile_username": user.get("username"),
        "kind": kind,
        "users": users,
    })


@app.get("/u/{username}/followers")
def followers_list(request: Request, username: str):
    """Public list of the users who follow this profile."""
    return _follow_list_page(request, username, "followers")


@app.get("/u/{username}/following")
def following_list(request: Request, username: str):
    """Public list of the users this profile follows."""
    return _follow_list_page(request, username, "following")



@app.post("/u/{username}/follow")
def follow_profile(request: Request, username: str):
    """Follow a public profile. Login required; following yourself is
    a no-op. Redirects back to the profile."""
    viewer = current_user(request)
    if viewer is None:
        return _login_response(request)
    user = get_user_by_username(username)
    if user is None:
        raise HTTPException(status_code=404, detail="Profile not found")
    if user["id"] != viewer["id"]:
        follow_user(viewer["id"], user["id"])
    following = is_following(viewer["id"], user["id"])
    if _is_ajax(request):
        return _json_ok(
            f"Following {display_name_for(user)}." if following
            else "You already follow this profile.",
            following=following,
            followers=follower_count(user["id"]),
            following_count=following_count(user["id"]))
    return RedirectResponse(f"/u/{user.get('username')}", status_code=303)


@app.post("/u/{username}/unfollow")
def unfollow_profile(request: Request, username: str):
    """Unfollow a public profile. Login required. Redirects back."""
    viewer = current_user(request)
    if viewer is None:
        return _login_response(request)
    user = get_user_by_username(username)
    if user is None:
        raise HTTPException(status_code=404, detail="Profile not found")
    if user["id"] != viewer["id"]:
        unfollow_user(viewer["id"], user["id"])
    following = is_following(viewer["id"], user["id"])
    if _is_ajax(request):
        return _json_ok("Unfollowed.",
                        following=following,
                        followers=follower_count(user["id"]),
                        following_count=following_count(user["id"]))
    return RedirectResponse(f"/u/{user.get('username')}", status_code=303)


@app.post("/u/{username}/upcoming-races")
def add_upcoming_race_route(request: Request, username: str,
                            race_name: str = Form(""),
                            race_date: str = Form(""),
                            distance: str = Form("")):
    """Add one upcoming race to the owner's profile. Login required,
    owner-only: the distance is entered in the owner's display units
    and stored in km. Bad input just redirects back - nothing is
    saved. Manual entry only, separate from UltraSignup."""
    viewer = current_user(request)
    if viewer is None:
        return _login_response(request)
    user = get_user_by_username(username)
    if user is None:
        raise HTTPException(status_code=404, detail="Profile not found")
    if viewer["id"] != user["id"]:
        return RedirectResponse(f"/u/{user.get('username')}", status_code=303)
    name = (race_name or "").strip()
    try:
        parsed_date = date.fromisoformat((race_date or "").strip())
    except ValueError:
        parsed_date = None
    try:
        entered = float((distance or "").strip())
    except ValueError:
        entered = None
    if not name or parsed_date is None or entered is None or entered <= 0:
        return RedirectResponse(f"/u/{user.get('username')}", status_code=303)
    units = units_for(user)
    distance_km = entered * MI_TO_KM if units == "mi" else entered
    add_upcoming_race(user["id"], name, parsed_date.isoformat(), distance_km)
    return RedirectResponse(f"/u/{user.get('username')}", status_code=303)


@app.post("/u/{username}/upcoming-races/{race_id}/remove")
def remove_upcoming_race_route(request: Request, username: str, race_id: int):
    """Remove one upcoming race from the owner's profile. Login
    required, owner-only; the delete is scoped to the owner in the
    db, so removing someone else's race is a no-op."""
    viewer = current_user(request)
    if viewer is None:
        return _login_response(request)
    user = get_user_by_username(username)
    if user is None:
        raise HTTPException(status_code=404, detail="Profile not found")
    if viewer["id"] != user["id"]:
        return RedirectResponse(f"/u/{user.get('username')}", status_code=303)
    delete_upcoming_race(user["id"], race_id)
    return RedirectResponse(f"/u/{user.get('username')}", status_code=303)


@app.post("/share/enable")
def enable_sharing(request: Request):
    user = current_user(request)
    if user is None:
        return _login_response(request)
    token = get_or_create_share_token(user["id"])
    if _is_ajax(request):
        share_url = f"{request.base_url}share/{token}" if token else None
        return _json_ok("Sharing on.",
                        share_url=share_url,
                        share_html=_share_fragment(share_url))
    return RedirectResponse("/", status_code=303)


@app.post("/share/disable")
def turn_off_sharing(request: Request):
    user = current_user(request)
    if user is None:
        return _login_response(request)
    disable_sharing(user["id"])
    if _is_ajax(request):
        return _json_ok("Sharing off.",
                        share_url=None,
                        share_html=_share_fragment(None))
    return RedirectResponse("/", status_code=303)


@app.get("/push/vapid-public-key")
def push_public_key(request: Request):
    """The VAPID public key the browser needs to subscribe this
    device (applicationServerKey). 503 until Alan sets the keys -
    see app/push.py."""
    user = current_user(request)
    if user is None:
        return _login_response(request)
    key = vapid_public_key()
    if not key:
        return _json_error("Push notifications are not set up yet.",
                           status=503)
    return JSONResponse({"ok": True, "public_key": key})


@app.post("/push/subscribe")
async def push_subscribe(request: Request):
    """Store this device's push subscription (endpoint + keys, as the
    browser's PushSubscription.toJSON() sends them), then send the
    welcome ping so the user sees the whole path work at once. The
    subscription is stored even when VAPID is not configured yet -
    the welcome just cannot be sent until the keys exist."""
    user = current_user(request)
    if user is None:
        return _login_response(request)
    try:
        data = await request.json()
    except Exception:
        return _json_error("That subscription could not be read.")
    endpoint = (data or {}).get("endpoint") or ""
    keys = (data or {}).get("keys") or {}
    p256dh = keys.get("p256dh") or ""
    auth = keys.get("auth") or ""
    if not endpoint or not p256dh or not auth:
        return _json_error("That subscription is missing its endpoint or keys.")
    save_push_subscription(user["id"], endpoint, p256dh, auth)
    welcome_sent = False
    try:
        result = send_to_subscription(
            {"endpoint": endpoint, "keys": {"p256dh": p256dh, "auth": auth}},
            welcome_payload())
        welcome_sent = result == "sent"
    except PushNotConfigured:
        welcome_sent = False
    except Exception:
        welcome_sent = False
    return _json_ok("Notifications turned on.",
                    subscribed=True, welcome_sent=welcome_sent)


@app.post("/push/unsubscribe")
async def push_unsubscribe(request: Request):
    """Forget a subscription. With an endpoint, just that device;
    without one, every device - the "turn off everywhere" path."""
    user = current_user(request)
    if user is None:
        return _login_response(request)
    try:
        data = await request.json()
    except Exception:
        data = {}
    endpoint = (data or {}).get("endpoint") or ""
    if endpoint:
        delete_push_subscription(user["id"], endpoint)
    else:
        delete_push_subscriptions_for_user(user["id"])
    return _json_ok("Notifications turned off.", subscribed=False)


@app.post("/push/test")
def push_test(request: Request):
    """Send a test notification to every subscribed device of this
    user. 503 until VAPID is configured, 400 when nothing is
    subscribed yet."""
    user = current_user(request)
    if user is None:
        return _login_response(request)
    if not vapid_configured():
        return _json_error("Push notifications are not set up yet.",
                           status=503)
    if not get_push_subscriptions(user["id"]):
        return _json_error("No device is subscribed yet - "
                           "turn notifications on first.")
    sent = notify_user(user["id"], test_payload())
    if not sent:
        return _json_error("The test notification could not be sent.")
    return _json_ok("Test notification sent.", sent=sent)


@app.get("/settings")
def settings_page(request: Request):
    """Account settings: display name + username + change password."""
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    username = user.get("username") or ""
    coros_conn = get_coros_connection(user["id"])
    garmin_conn = get_garmin_connection(user["id"])
    units = units_for(user)
    threshold_pace = user.get("threshold_pace_s_per_km")
    threshold_pace_display = (
        format_pace(pace_s_per_unit(threshold_pace, units), 1)
        if threshold_pace else None
    )
    share_token = user.get("share_token")
    share_url = f"{request.base_url}share/{share_token}" if share_token else None
    return templates.TemplateResponse(request, "settings.html", {
        "user": user,
        "display_name": display_name_for(user),
        "stored_display_name": user.get("display_name") or "",
        "stored_bio": user.get("bio") or "",
        "stored_username": username,
        "stored_ultrasignup_url": user.get("ultrasignup_url") or "",
        "stored_ultrasignup_age_group": user.get("ultrasignup_age_group") or "",
        "units": units,
        "pace_label": pace_label(units),
        "has_photo": has_profile_photo(user["id"]),
        "profile_url": f"/u/{username}" if username else None,
        "email_opt_in": bool(user.get("email_opt_in", 1)),
        "coros_connected": coros_conn is not None,
        "coros_last_sync": coros_conn.get("last_synced_at") if coros_conn else None,
        "coros_last_auto_sync": coros_conn.get("last_auto_sync_at") if coros_conn else None,
        "coros_auto_sync_enabled": bool(coros_conn.get("auto_sync_enabled", 1)) if coros_conn else False,
        "coros_message": request.session.pop("coros_message", None),
        "garmin_connected": garmin_conn is not None,
        "garmin_message": request.session.pop("garmin_message", None),
        "google_connected": bool(user.get("google_id")),
        "google_message": request.session.pop("google_message", None),
        "upload_error": request.session.pop("upload_error", None),
        "threshold_pace_display": threshold_pace_display,
        "fuel_targets": get_fuel_targets(user["id"]),
        "share_url": share_url,
        "push_configured": vapid_configured(),
        "push_subscribed": bool(get_push_subscriptions(user["id"])),
        "auto_sync_enabled": bool(coros_conn.get("auto_sync_enabled", 1)) if coros_conn else False,
        "auto_sync_last": coros_conn.get("last_auto_sync_at") if coros_conn else None,
        "auto_sync_error": coros_conn.get("last_auto_sync_error") if coros_conn else None,
        "settings_message": request.session.pop("settings_message", None),
    })

@app.post("/settings/display-name")
def save_display_name(request: Request, display_name: str = Form("")):
    user = current_user(request)
    if user is None:
        return _login_response(request)
    try:
        updated = set_display_name(user["id"], display_name)
        message = "Display name saved."
    except ValueError as exc:
        message = str(exc)
        if _is_ajax(request):
            return _json_error(message)
        request.session["settings_message"] = message
        return RedirectResponse("/settings", status_code=303)
    if _is_ajax(request):
        return _json_ok(message, display_name=display_name_for(updated))
    request.session["settings_message"] = message
    return RedirectResponse("/settings", status_code=303)


@app.post("/settings/bio")
def save_bio(request: Request, bio: str = Form("")):
    user = current_user(request)
    if user is None:
        return _login_response(request)
    try:
        updated = set_bio(user["id"], bio)
        message = "Bio saved."
    except ValueError as exc:
        message = str(exc)
        if _is_ajax(request):
            return _json_error(message)
        request.session["settings_message"] = message
        return RedirectResponse("/settings", status_code=303)
    if _is_ajax(request):
        return _json_ok(message, bio=updated.get("bio") or "")
    request.session["settings_message"] = message
    return RedirectResponse("/settings", status_code=303)



@app.post("/settings/username")
def save_username(request: Request, username: str = Form("")):
    user = current_user(request)
    if user is None:
        return _login_response(request)
    try:
        updated = set_username(user["id"], username)
        message = "Username saved."
    except ValueError as exc:
        message = str(exc)
        if _is_ajax(request):
            return _json_error(message)
        request.session["settings_message"] = message
        return RedirectResponse("/settings", status_code=303)
    if _is_ajax(request):
        new_username = updated.get("username") or ""
        return _json_ok(message,
                        username=new_username,
                        profile_url=f"/u/{new_username}" if new_username else None)
    request.session["settings_message"] = message
    return RedirectResponse("/settings", status_code=303)


@app.post("/settings/ultrasignup")
def save_ultrasignup_url(request: Request, ultrasignup_url: str = Form("")):
    """Save the user's UltraSignup results URL. Login required; the
    route only ever touches the logged-in user's own row."""
    user = current_user(request)
    if user is None:
        return _login_response(request)
    try:
        set_ultrasignup_url(user["id"], ultrasignup_url)
        message = "UltraSignup link saved."
    except ValueError as exc:
        message = str(exc)
        if _is_ajax(request):
            return _json_error(message)
        request.session["settings_message"] = message
        return RedirectResponse("/settings", status_code=303)
    if _is_ajax(request):
        return _json_ok(message)
    request.session["settings_message"] = message
    return RedirectResponse("/settings", status_code=303)

@app.post("/settings/ultrasignup-age-group")
def save_ultrasignup_age_group(request: Request, ultrasignup_age_group: str = Form("")):
    """Save the user's UltraSignup age-group code. Login required; the
    route only ever touches the logged-in user's own row."""
    user = current_user(request)
    if user is None:
        return _login_response(request)
    try:
        set_ultrasignup_age_group(user["id"], ultrasignup_age_group)
        message = "UltraSignup age group saved."
    except ValueError as exc:
        message = str(exc)
        if _is_ajax(request):
            return _json_error(message)
        request.session["settings_message"] = message
        return RedirectResponse("/settings", status_code=303)
    if _is_ajax(request):
        return _json_ok(message)
    request.session["settings_message"] = message
    return RedirectResponse("/settings", status_code=303)


@app.post("/settings/units")
def save_units(request: Request, units: str = Form("")):
    """Save the user's display units ('km' or 'mi'). Login required;
    the route only ever touches the logged-in user's own row. Stored
    distances stay in km - this only changes how they render."""
    user = current_user(request)
    if user is None:
        return _login_response(request)
    try:
        saved = set_units(user["id"], units)
        label = "miles" if units_for(saved) == "mi" else "kilometres"
        message = f"Units saved - distances now show in {label}."
    except ValueError as exc:
        message = str(exc)
        if _is_ajax(request):
            return _json_error(message)
        request.session["settings_message"] = message
        return RedirectResponse("/settings", status_code=303)
    if _is_ajax(request):
        return _json_ok(message, units=units_for(saved))
    request.session["settings_message"] = message
    return RedirectResponse("/settings", status_code=303)


@app.post("/settings/photo")
async def save_profile_photo_route(request: Request, photo: UploadFile = File(None)):
    """Upload a profile photo. Login required; the bytes are read into
    memory and stored as a BLOB on the user's own row - never a file
    on disk, because the Fly filesystem is ephemeral."""
    user = current_user(request)
    if user is None:
        return _login_response(request)
    try:
        data = (await _read_upload_capped(
            photo, MAX_PHOTO_BYTES, "Photo must be 2 MB or smaller.")
            if photo is not None else b"")
        set_profile_photo(user["id"], data)
        message = "Profile photo saved."
    except ValueError as exc:
        message = str(exc)
        if _is_ajax(request):
            return _json_error(message)
        request.session["settings_message"] = message
        return RedirectResponse("/settings", status_code=303)
    if _is_ajax(request):
        buster = int(time.time())
        return _json_ok(message,
                        photo_url=f"/settings/photo?v={buster}",
                        photo_html=_photo_fragment(user, cache_buster=buster))
    request.session["settings_message"] = message
    return RedirectResponse("/settings", status_code=303)


@app.post("/settings/photo/remove")
def remove_profile_photo_route(request: Request):
    """Remove the user's profile photo. Login required."""
    user = current_user(request)
    if user is None:
        return _login_response(request)
    clear_profile_photo(user["id"])
    message = "Profile photo removed."
    if _is_ajax(request):
        return _json_ok(message, photo_html=_photo_fragment(user))
    request.session["settings_message"] = message
    return RedirectResponse("/settings", status_code=303)


@app.get("/u/{username}/photo")
def public_profile_photo(request: Request, username: str):
    """A user's profile photo bytes, for the public profile page.
    404 when the user or the photo does not exist."""
    user = get_user_by_username(username)
    if user is None:
        raise HTTPException(status_code=404, detail="Profile not found")
    data, content_type = get_profile_photo(user["id"])
    if data is None:
        raise HTTPException(status_code=404, detail="No photo")
    return Response(content=data, media_type=content_type)


@app.get("/settings/photo")
def own_profile_photo(request: Request):
    """The logged-in user's own photo, for the Settings preview.
    Works even before a username is set (the public /u/.../photo URL
    needs one). 404 when no photo is set."""
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    data, content_type = get_profile_photo(user["id"])
    if data is None:
        raise HTTPException(status_code=404, detail="No photo")
    return Response(content=data, media_type=content_type)



@app.post("/settings/auto-sync")
def save_auto_sync(request: Request, auto_sync: str = Form("")):
    """COROS auto-sync on/off. The checkbox only sends a value when it
    is checked, so an empty form value means off. Only applies when a
    COROS account is connected."""
    user = current_user(request)
    if user is None:
        return _login_response(request)
    conn = get_coros_connection(user["id"])
    if conn is None:
        message = "Connect your COROS account first."
        if _is_ajax(request):
            return _json_error(message)
        request.session["settings_message"] = message
        return RedirectResponse("/settings", status_code=303)
    set_coros_auto_sync_enabled(user["id"], auto_sync == "on")
    message = (
        "Auto-sync on - COROS will sync about once an hour."
        if auto_sync == "on" else "Auto-sync off.")
    if _is_ajax(request):
        return _json_ok(message, auto_sync_enabled=(auto_sync == "on"))
    request.session["settings_message"] = message
    return RedirectResponse("/settings", status_code=303)


@app.post("/settings/email-opt-in")
def save_email_opt_in(request: Request, email_opt_in: str = Form("")):
    """Weekly email on/off. The checkbox only sends a value when it is
    checked, so an empty form value means off."""
    user = current_user(request)
    if user is None:
        return _login_response(request)
    set_email_opt_in(user["id"], email_opt_in == "on")
    message = "Weekly email on." if email_opt_in == "on" else "Weekly email off."
    if _is_ajax(request):
        return _json_ok(message, email_opt_in=(email_opt_in == "on"))
    request.session["settings_message"] = message
    return RedirectResponse("/settings", status_code=303)


@app.post("/email/weekly")
def send_weekly_email_now(request: Request):
    """Send my weekly email right now. A manual send is an explicit
    request, so it sends even when the scheduled weekly email is off."""
    user = current_user(request)
    if user is None:
        return _login_response(request)
    try:
        subject, _body = send_weekly_email_for_user(user["id"], force=True)
        message = f"Weekly email sent: {subject}"
    except EmailError as exc:
        message = str(exc)
        if _is_ajax(request):
            return _json_error(message)
        request.session["settings_message"] = message
        return RedirectResponse("/settings", status_code=303)
    if _is_ajax(request):
        return _json_ok(message)
    request.session["settings_message"] = message
    return RedirectResponse("/settings", status_code=303)


@app.post("/settings/password")
@limiter.limit("5/hour")
def save_new_password(request: Request, current_password: str = Form(""), new_password: str = Form(""), confirm_password: str = Form("")):
    user = current_user(request)
    if user is None:
        return _login_response(request)
    try:
        change_password(user["id"], current_password, new_password, confirm_password)
        # change_password bumped session_version, revoking every
        # other cookie; re-stamp this one so the user stays in.
        _start_session(request, user["id"])
        message = "Password changed."
    except ValueError as exc:
        message = str(exc)
        if _is_ajax(request):
            return _json_error(message)
        request.session["settings_message"] = message
        return RedirectResponse("/settings", status_code=303)
    if _is_ajax(request):
        return _json_ok(message)
    request.session["settings_message"] = message
    return RedirectResponse("/settings", status_code=303)



# ---------------------------------------------------------------------------
# Account deletion (slice 32)
# ---------------------------------------------------------------------------

@app.get("/settings/delete-account")
def delete_account_page(request: Request):
    """The delete-account confirmation page. Login required; the page
    lists everything that goes away, and nothing is deleted from
    here - the POST with the current password does that."""
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    return templates.TemplateResponse(request, "delete_account.html", {
        "user": user,
        "error": None,
    })


@app.post("/settings/delete-account")
def delete_account(request: Request, password: str = Form("")):
    """Delete the logged-in user's account and all of their data. A
    full-page form post (not a background save): the current password
    must match, and a wrong password deletes nothing. On success the
    session is cleared, the uploaded run files go with the account,
    and the landing page confirms the deletion."""
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    if not check_password(user["id"], password):
        return templates.TemplateResponse(request, "delete_account.html", {
            "user": user,
            "error": "Current password is incorrect.",
         
        }, status_code=400)
    filenames = [a["filename"] for a in get_activities_for_user(user["id"])]
    delete_user(user["id"])
    for name in filenames:
        upload_path(UPLOAD_DIR, user["id"], name).unlink(missing_ok=True)
    # The user's upload folder itself goes too (empty by now; ignore
    # failure if a stray temp file keeps it non-empty).
    try:
        (UPLOAD_DIR / str(user["id"])).rmdir()
    except OSError:
        pass
    request.session.clear()
    request.session["landing_message"] = (
        "Your account and all of your data have been deleted.")
    return RedirectResponse("/", status_code=303)


@app.get("/register")
def register_page(request: Request):
    return templates.TemplateResponse(request, "register.html", {})


@app.post("/register")
@limiter.limit("5/hour")
def register(request: Request, email: str = Form(...), password: str = Form(...)):
    user = create_user(email, password)
    if user is None:
        return templates.TemplateResponse(
            request, "register.html",
            {"error": "That email is already registered."}, status_code=400,
        )
    log_event(user["id"], "register")
    _start_session(request, user["id"])
    try:
        send_verification_email(user["id"], str(request.base_url))
    except EmailError:
        # Email is a nudge, not a gate: registration still succeeds
        # when sending is not configured (no key yet, or Resend's
        # test sender refusing this address until a domain is
        # verified). The dashboard notice offers a resend.
        pass
    return RedirectResponse("/", status_code=303)


@app.get("/login")
def login_page(request: Request):
    return templates.TemplateResponse(request, "login.html", {
        "login_message": request.session.pop("login_message", None),
    })


@app.get("/auth/google/login")
def google_login(request: Request):
    """Send the user to Google's sign-in page. The redirect URI is
    derived from this request, so it is the live one on Fly and the
    local one on a dev machine - no per-environment config."""
    if not google_configured():
        request.session["login_message"] = (
            "Google sign-in is not set up yet - use your email and "
            "password, or ask the site owner to add the Google keys.")
        return RedirectResponse("/login", status_code=303)
    client_id, _ = get_google_credentials()
    state = secrets.token_urlsafe(24)
    request.session["google_oauth_state"] = state
    return RedirectResponse(
        google_authorization_url(client_id, _google_redirect_uri(request),
                                 state),
        status_code=303)


def _google_redirect_uri(request: Request):
    return str(request.base_url).rstrip("/") + "/auth/google/callback"


@app.get("/auth/google/callback")
def google_callback(request: Request, code: str = "", state: str = "",
                    error: str = ""):
    """Google redirects here after sign-in. Verifies the state token,
    swaps the code for the Google profile, then signs in.

    Linking rules (Dec 11 audit, High 2 - account pre-hijacking): a
    Google identity only ever links by email when Google reports the
    email verified. If the matching account's email is verified too,
    the link is a plain link and the password keeps working. If the
    matching account was registered with that email but never
    verified, Google's verified email proves the mailbox owner just
    arrived - so the account is claimed: email marked verified,
    Google linked, and the pre-existing password invalidated, because
    that password may belong to an attacker who registered the
    victim's email first. A different Google account already linked
    is never silently replaced. Brand-new accounts get a random
    password nobody knows."""
    saved_state = request.session.pop("google_oauth_state", None)
    if error:
        request.session["login_message"] = (
            f"Google sign-in did not complete: {error}")
        return RedirectResponse("/login", status_code=303)
    if not code or not state or state != saved_state:
        request.session["login_message"] = (
            "Google sign-in failed (bad or expired sign-in attempt) - "
            "try again.")
        return RedirectResponse("/login", status_code=303)
    if not google_configured():
        request.session["login_message"] = (
            "Google sign-in is not set up yet.")
        return RedirectResponse("/login", status_code=303)
    client_id, client_secret = get_google_credentials()
    try:
        profile = exchange_google_code(client_id, client_secret, code,
                                       _google_redirect_uri(request))
    except (GoogleOAuthError, GoogleNotConfigured) as exc:
        request.session["login_message"] = f"Google sign-in failed: {exc}"
        return RedirectResponse("/login", status_code=303)
    user = get_user_by_google_id(profile["sub"])
    if user is None:
        if not profile.get("email_verified"):
            # Email is the only bridge to an existing account, and
            # Google does not vouch for this one - never link or
            # create on an unverified claim.
            request.session["login_message"] = (
                "Google sign-in failed: Google has not verified that "
                "email address, so it can't be used to sign in here.")
            return RedirectResponse("/login", status_code=303)
        user = get_user_by_email(profile["email"])
        if user is None:
            user = create_user(profile["email"], secrets.token_urlsafe(32))
            if user is None:
                # Email taken between the check and the insert - re-read
                # it and fall through to the linking rules below.
                user = get_user_by_email(profile["email"])
            else:
                set_email_verified(user["id"])
                set_google_id(user["id"], profile["sub"])
                _start_session(request, user["id"])
                return RedirectResponse("/", status_code=303)
        linked = user.get("google_id")
        if linked and linked != profile["sub"]:
            request.session["login_message"] = (
                "That account is already linked to a different Google "
                "account - sign in with your password instead.")
            return RedirectResponse("/login", status_code=303)
        if not user.get("email_verified"):
            # Claim: the verified mailbox owner is here, but the
            # account was registered unverified - possibly by an
            # attacker planting the victim's email. Evict whoever set
            # that password; the owner can reset it if it was theirs.
            invalidate_password(user["id"])
            set_email_verified(user["id"])
        set_google_id(user["id"], profile["sub"])
    _start_session(request, user["id"])
    return RedirectResponse("/", status_code=303)


@app.post("/google/disconnect")
def google_disconnect(request: Request):
    """Unlink Google from the account. The account still works with
    its email and password - use Forgot password if it was created by
    a Google sign-in and never had a password the user knows."""
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    clear_google_id(user["id"])
    request.session["google_message"] = (
        "Google disconnected. You can still log in with your email and "
        "password - use Forgot password if you never set one.")
    return RedirectResponse("/settings", status_code=303)


@app.post("/login")
@limiter.limit("5/minute")
def login(request: Request, email: str = Form(...), password: str = Form(...)):
    user = get_user_by_email(email)
    if user is None or not verify_password(password, user["password_hash"]):
        return templates.TemplateResponse(
            request, "login.html",
            {"error": "Invalid email or password."}, status_code=400,
        )
    log_event(user["id"], "login")
    _start_session(request, user["id"])
    return RedirectResponse("/", status_code=303)


@app.get("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/", status_code=303)


# ---------------------------------------------------------------------------
# Password reset + email verification (slice 29)
# ---------------------------------------------------------------------------

@app.get("/forgot-password")
def forgot_password_page(request: Request):
    """The "I forgot my password" form."""
    return templates.TemplateResponse(request, "forgot_password.html", {
        "message": request.session.pop("forgot_message", None),
    })


@app.post("/forgot-password")
@limiter.limit("5/hour")
def forgot_password(request: Request, email: str = Form("")):
    """Email a reset link when the address has an account. The reply
    is identical either way: the form never says whether the email
    exists, so it cannot be used to probe for accounts."""
    user = get_user_by_email(email)
    if user is not None:
        try:
            send_password_reset_email(user["id"], str(request.base_url))
        except EmailError:
            # Same as above: a misconfigured sender must not change
            # the reply, or the reply would leak the config state.
            pass
    request.session["forgot_message"] = (
        "If an account exists for that email, a reset link is on its way.")
    return RedirectResponse("/forgot-password", status_code=303)


@app.get("/reset-password/{token}")
def reset_password_page(request: Request, token: str):
    """The new-password form for a reset link. An invalid or expired
    token shows the error instead of the form."""
    valid = peek_email_token(token, "reset") is not None
    return templates.TemplateResponse(request, "reset_password.html", {
        "token": token,
        "valid": valid,
        "error": None if valid else "This reset link is invalid or has expired.",
    })


@app.post("/reset-password/{token}")
@limiter.limit("5/hour")
def reset_password(request: Request, token: str, new_password: str = Form(""), confirm_password: str = Form("")):
    """Set a new password from a reset link. A bad token shows the
    error without the form; a password mistake keeps the link usable
    so the user can retry it."""
    try:
        user = reset_password_with_token(token, new_password, confirm_password)
    except ValueError as exc:
        valid = peek_email_token(token, "reset") is not None
        return templates.TemplateResponse(
            request, "reset_password.html",
            {"token": token, "valid": valid, "error": str(exc)},
            status_code=400 if valid else 404,
        )
    _start_session(request, user["id"])
    request.session["dashboard_message"] = "Password reset. You are logged in."
    return RedirectResponse("/", status_code=303)


@app.get("/verify/{token}")
def verify_email(request: Request, token: str):
    """Consume an email-verification link. A valid link marks the
    email verified and logs the user in (the link proves ownership
    of the address). An invalid or expired link explains itself."""
    user_id = consume_email_token(token, "verify")
    if user_id is None:
        return templates.TemplateResponse(request, "verify_result.html", {
            "ok": False,
            "message": "This verification link is invalid or has expired.",
        })
    set_email_verified(user_id)
    _start_session(request, user_id)
    return templates.TemplateResponse(request, "verify_result.html", {
        "ok": True,
        "message": "Email verified. Thanks - you are logged in.",
    })


@app.post("/verify/resend")
@limiter.limit("5/hour")
def resend_verification_email(request: Request):
    """Send the verification email again (logged-in users only)."""
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    try:
        send_verification_email(user["id"], str(request.base_url))
        request.session["dashboard_message"] = "Verification email sent - check your inbox."
    except EmailError as exc:
        request.session["dashboard_message"] = str(exc)
    return RedirectResponse("/", status_code=303)