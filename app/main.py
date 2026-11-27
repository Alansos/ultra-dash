from contextlib import asynccontextmanager
from pathlib import Path
import shutil

import os
from fastapi import FastAPI, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from app.auth import create_user, get_or_create_share_token, get_user_by_email, get_user_by_id, get_user_by_share_token, disable_sharing, verify_password, set_race_date, set_threshold_pace
from app.coros_mcp import CorosMcpError
from app.coros_oauth import (CorosOAuthError, authorization_url, code_challenge,
                             exchange_code, new_code_verifier, new_state,
                             register_client, revoke_token)
from app.coros_sync import (CorosNotConnected, CorosSyncError,
                            sync_recent_activities, sync_summary_text)
from app.db import init_db, insert_activity, get_all_activities, get_activities_for_user, get_coros_connection, save_coros_connection, delete_coros_connection
from app.gpx_parser import parse_gpx
from app.fit_parser import parse_fit
from app.metrics import weekly_load, rolling_7day, detect_spikes, detect_back_to_backs, taper_guidance, overtraining_alerts, format_pace, dashboard_stats, acwr_gauge, acute_chronic_ratio, weekly_heatmap, weekly_detail, normalized_graded_pace, rtss, pmc

UPLOAD_DIR = Path(__file__).resolve().parent.parent / "uploads"
templates = Jinja2Templates(directory=Path(__file__).resolve().parent / "templates")


@asynccontextmanager
async def lifespan(app):
    init_db()
    UPLOAD_DIR.mkdir(exist_ok=True)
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


app = FastAPI(title="Ultra Dash", lifespan=lifespan)
app.add_middleware(SessionMiddleware, secret_key=_secret_key())

def current_user(request: Request):
    """Return the logged-in user, or None."""
    user_id = request.session.get("user_id")
    return get_user_by_id(user_id) if user_id else None


def _activity_display(a):
    """Add the display strings an activity row needs (pace, NGP, rTSS)."""
    a["pace"] = format_pace(a["duration_s"], a["distance_km"])
    a["hours_display"] = "—" if not a["duration_s"] else f"{round(a['duration_s'] / 3600, 1)} h"
    ngp = a.get("ngp_s_per_km")
    a["ngp_display"] = format_pace(ngp, 1) if ngp else "—"
    a["rtss_display"] = f"{a['rtss']:.0f}" if a.get("rtss") is not None else "—"
    return a




@app.get("/")
def dashboard(request: Request):
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    acts = get_activities_for_user(user["id"])
    weekly = weekly_load(acts)
    race_date = user.get("race_date")
    guidance = taper_guidance(acts, race_date) if race_date else None
    share_token = user.get("share_token")
    share_url = f"{request.base_url}share/{share_token}" if share_token else None
    taper_pct = None
    if guidance and 0 <= guidance["days_to_race"] <= 21:
        taper_pct = round((21 - guidance["days_to_race"]) / 21 * 100)
    threshold_pace = user.get("threshold_pace_s_per_km")
    threshold_pace_display = (
        format_pace(threshold_pace, 1) if threshold_pace else None
    )
    coros_conn = get_coros_connection(user["id"])

    return templates.TemplateResponse(request, "index.html", {
    "user": user,
    "weekly": weekly,
    "rolling": rolling_7day(acts),
    "spikes": detect_spikes(weekly),
    "back_to_backs": detect_back_to_backs(acts),
    "activities": [_activity_display(a) for a in acts[-10:][::-1]],
    "race_date": race_date,
    "threshold_pace": threshold_pace,
    "threshold_pace_display": threshold_pace_display,
    "guidance": guidance,
    "alerts": overtraining_alerts(acts),
    "share_url": share_url,
    "upload_error": request.session.pop("upload_error", None),
    "coros_connected": coros_conn is not None,
    "coros_last_sync": coros_conn.get("last_synced_at") if coros_conn else None,
    "coros_message": request.session.pop("coros_message", None),
    "stats": dashboard_stats(acts),
    "acwr_gauge": acwr_gauge(acute_chronic_ratio(acts)),
    "taper_pct": taper_pct,
    "heatmap": weekly_heatmap(acts),
    "weekly_detail": weekly_detail(acts),
    "pmc": pmc(acts),

})

@app.post("/race-date")
def save_race_date(request: Request, race_date: str = Form("")):
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    try:
        set_race_date(user["id"], race_date)
    except ValueError:
        pass  # bad date from the form; leave the saved date unchanged
    return RedirectResponse("/", status_code=303)


@app.post("/threshold-pace")
def save_threshold_pace(request: Request, threshold_pace: str = Form("")):
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    try:
        set_threshold_pace(user["id"], threshold_pace)
    except ValueError:
        pass  # bad pace from the form; leave the saved pace unchanged
    return RedirectResponse("/", status_code=303)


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
    the code for access + refresh tokens, and stores them (plaintext
    SQLite — see app/db.py)."""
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
    save_coros_connection(user["id"], tokens, client_id, redirect_uri)
    request.session["coros_message"] = "COROS connected — hit Sync now to pull in your recent runs."
    return RedirectResponse("/", status_code=303)


@app.post("/coros/sync")
def coros_sync(request: Request):
    """Manual sync: pull recent COROS activities and import them.
    No background polling yet — the user hits the button."""
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    try:
        summary = sync_recent_activities(user["id"])
    except CorosNotConnected:
        request.session["coros_message"] = "Connect your COROS account first."
        return RedirectResponse("/", status_code=303)
    except (CorosSyncError, CorosMcpError) as exc:
        request.session["coros_message"] = f"COROS sync failed: {exc}"
        return RedirectResponse("/", status_code=303)
    request.session["coros_message"] = sync_summary_text(summary)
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



@app.post("/upload")
def upload(request: Request, file: UploadFile):
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    safe_name = Path(file.filename).name
    dest = UPLOAD_DIR / safe_name
    with open(dest, "wb") as f:
        shutil.copyfileobj(file.file, f)
    try:
        if file.filename.lower().endswith(".fit"):
            parsed = parse_fit(str(dest))
        else:
            parsed = parse_gpx(str(dest))
        if not parsed["distance_km"]:
            raise ValueError("no track points found")
    except Exception:
        dest.unlink(missing_ok=True)
        request.session["upload_error"] = (
            "That file couldn't be read as a run — check it's a .gpx export "
            "from Strava or Garmin, or a .fit file from your watch, and try again."
        )
        return RedirectResponse("/", status_code=303)
    ngp = normalized_graded_pace(parsed.get("points") or [])
    parsed["ngp_s_per_km"] = ngp
    parsed["rtss"] = rtss(parsed["duration_s"], ngp, user.get("threshold_pace_s_per_km"))
    insert_activity(safe_name, parsed, user["id"])
    return RedirectResponse("/", status_code=303)



@app.get("/activities")
def activities(request: Request):
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    acts = get_activities_for_user(user["id"])[::-1]
    for a in acts:
        _activity_display(a)
    return templates.TemplateResponse(request, "activities.html", {
        "user": user,
        "activities": acts,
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
    """Public read-only training profile. No login needed, no email shown,
    nothing editable — the user object is never passed to the template."""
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


@app.post("/share/enable")
def enable_sharing(request: Request):
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    get_or_create_share_token(user["id"])
    return RedirectResponse("/", status_code=303)


@app.post("/share/disable")
def turn_off_sharing(request: Request):
    user = current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    disable_sharing(user["id"])
    return RedirectResponse("/", status_code=303)


@app.get("/register")
def register_page(request: Request):
    return templates.TemplateResponse(request, "register.html", {})


@app.post("/register")
def register(request: Request, email: str = Form(...), password: str = Form(...)):
    user = create_user(email, password)
    if user is None:
        return templates.TemplateResponse(
            request, "register.html",
            {"error": "That email is already registered."}, status_code=400,
        )
    request.session["user_id"] = user["id"]
    return RedirectResponse("/", status_code=303)


@app.get("/login")
def login_page(request: Request):
    return templates.TemplateResponse(request, "login.html", {})


@app.post("/login")
def login(request: Request, email: str = Form(...), password: str = Form(...)):
    user = get_user_by_email(email)
    if user is None or not verify_password(password, user["password_hash"]):
        return templates.TemplateResponse(
            request, "login.html",
            {"error": "Invalid email or password."}, status_code=400,
        )
    request.session["user_id"] = user["id"]
    return RedirectResponse("/", status_code=303)


@app.get("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/", status_code=303)