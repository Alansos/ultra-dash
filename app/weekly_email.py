"""Weekly client email (slice 15): a specific-numbers summary per user.

The spec's bar for "specific": "42.3 mi, 6 runs, 5,840 ft vert;
CTL 58 -> 61 (+3), ATL 72, TSB -11; night fade 18% -> 14%
(improving); fueling: 5 of 6 long-run hours hit the carb target,
hours 7-8 missed." Nothing vague, nothing invented: a number that
isn't there is reported as missing, never estimated.

Provider: Resend (free tier: 3,000/month, 100/day, no credit card).
One API key in the RESEND_API_KEY env var (a Fly secret on deploy);
the sender is onboarding@resend.dev until a domain is verified
(RESEND_FROM env var). No new dependency: plain httpx, already in
the freeze.

Delivery: Sundays at 10:00 America/Chicago (Alan's pick, Dec 13).
There is no separate cron: the Fly scheduled Machine that POSTs
/internal/auto-sync every 15 minutes for COROS sync also drives
this - the background pass calls `run_due_weekly_emails()`, which
sends only inside the Sunday 10:00 window (with a catch-up day if
the app was down) and claims each user's week in the DB first, so
any number of triggers still means exactly one email per user per
week. There is also a "send now" button in Settings, for testing.
The opt-in governs the scheduled send only: a manual send is an
explicit request, so it sends even when the weekly send is off,
and it does NOT consume the week's scheduled slot - Sunday's
email still comes.

Timezone limitation, stated plainly: no per-user timezone is
stored, so everyone is on America/Chicago. Fine while beta users
are mostly US; a timezone setting is a later slice, not this one.
"""

import os
from datetime import date, datetime, timedelta, timezone

import httpx

from app import db
from app.auth import get_user_by_id
from app.metrics import (fade_trend, fuel_hours, missed_fuel_hours,
                         pmc, score_fuel_hour, sleep_summary, weekly_load)
from app.units import format_distance, units_for

RESEND_API_URL = "https://api.resend.com/emails"
DEFAULT_FROM = "onboarding@resend.dev"


class EmailError(Exception):
    """The weekly email could not be assembled or sent."""


def _dated(activities):
    """Activities with a real start date, oldest first."""
    out = []
    for a in activities:
        start = a.get("start_time")
        if not start:
            continue
        try:
            day = datetime.fromisoformat(start).date()
        except ValueError:
            continue
        out.append((day, a))
    return sorted(out, key=lambda pair: pair[0])


def _week_bounds(today):
    """(monday, next monday) for the week containing today."""
    monday = today - timedelta(days=today.weekday())
    return monday, monday + timedelta(days=7)


def _fmt_delta(value):
    """A signed integer delta (+3 / -2 / 0), or None when unknown."""
    if value is None:
        return None
    return f"{value:+.0f}" if value else "0"


def weekly_summary(user_id, today=None):
    """Specific numbers for the week ending today.

    km/hours/runs/vert for this week; CTL/ATL/TSB now and 7 days ago;
    night fade on the first vs last long run with fade data; fuel
    adherence on the week's longest run; sleep 7-day average. Any
    number with no data behind it stays None.
    """
    if today is None:
        today = date.today()
    acts = db.get_activities_for_user(user_id)
    monday, next_monday = _week_bounds(today)
    week_acts = [a for day, a in _dated(acts) if monday <= day < next_monday]

    km = round(sum(a["distance_km"] for a in week_acts), 1)
    hours = round(sum(a["duration_s"] or 0 for a in week_acts) / 3600, 1)
    vert_m = round(sum(a["elev_gain_m"] or 0 for a in week_acts))

    fitness = pmc(acts, today=today)
    ctl = fitness["ctl"] if fitness else None
    atl = fitness["atl"] if fitness else None
    tsb = fitness["tsb"] if fitness else None
    ctl_prev = None
    if fitness and len(fitness["series"]) >= 8:
        ctl_prev = fitness["series"][-8]["ctl"]
    ctl_delta = (round(ctl - ctl_prev, 1)
                 if ctl is not None and ctl_prev is not None else None)

    fades = [f for f in fade_trend(acts)
             if monday <= date.fromisoformat(f["date"]) < next_monday]
    fade_first = fades[0]["fade_pct"] if fades else None
    fade_last = fades[-1]["fade_pct"] if fades else None
    fade_delta = (round(fade_last - fade_first, 1)
                  if fade_first is not None and fade_last is not None else None)

    fuel_hit = None
    fuel_total = None
    fuel_missed = []
    if week_acts:
        longest = max(week_acts, key=lambda a: a["duration_s"] or 0)
        total_hours = fuel_hours(longest["duration_s"])
        if total_hours:
            targets = db.get_fuel_targets(user_id)
            logs = db.get_fuel_logs(longest["id"])
            by_hour = {row["hour"]: row for row in logs}
            fuel_total = total_hours
            fuel_hit = sum(
                1 for h in range(1, total_hours + 1)
                if score_fuel_hour(by_hour.get(h), targets).get("carbs_hit")
            )
            fuel_missed = missed_fuel_hours(logs, longest["duration_s"])

    sleep = sleep_summary(db.get_sleep_for_user(user_id))

    week_label = f"{monday.month}/{monday.day}"
    return {
        "week_label": week_label,
        "km": km,
        "hours": hours,
        "runs": len(week_acts),
        "vert_m": vert_m,
        "ctl": ctl,
        "atl": atl,
        "tsb": tsb,
        "ctl_prev": ctl_prev,
        "ctl_delta": ctl_delta,
        "fade_first": fade_first,
        "fade_last": fade_last,
        "fade_delta": fade_delta,
        "fuel_hit": fuel_hit,
        "fuel_total": fuel_total,
        "fuel_missed": fuel_missed,
        "sleep_avg": sleep["avg_7d_display"],
        "sleep_nights": sleep["nights_7d"],
    }


def _missed_ranges_text(ranges):
    """[{"start": 7, "end": 8}] -> "hours 7-8"."""
    parts = []
    for r in ranges:
        if r["start"] == r["end"]:
            parts.append(f"hour {r['start']}")
        else:
            parts.append(f"hours {r['start']}-{r['end']}")
    return ", ".join(parts)


def _weekly_email_content(user, summary):
    """Shared content for the plain-text and HTML renderers:
    (name, subject, heading, lines). Both versions render exactly
    these numbers, so they can never drift apart.

    Distance is in the recipient's display units (users.units:
    'km' or 'mi'). Runs are stored in km; the setting only changes
    display. units_for() falls back to 'km' when the setting is
    unset or unrecognised - the same fallback the site uses
    everywhere else (app.units.units_for). Vert stays in metres,
    matching the race plan and race prep pages, which never
    convert vert.
    """
    from app.auth import display_name_for

    name = display_name_for(user)
    units = units_for(user)
    distance = format_distance(summary["km"], units)
    runs = summary["runs"]
    run_word = "run" if runs == 1 else "runs"
    ctl = summary["ctl"]
    ctl_part = f"CTL {ctl:.0f}" if ctl is not None else "CTL -"
    if summary["ctl_delta"] is not None:
        ctl_part += f" ({_fmt_delta(summary['ctl_delta'])})"
    subject = f"Your week: {distance}, {runs} {run_word}, {ctl_part}"
    heading = f"Week {summary['week_label']} in numbers"

    lines = [f"{distance} in {runs} {run_word}, "
             f"{summary['hours']} hours on feet, "
             f"{summary['vert_m']} m vert."]
    if ctl is not None:
        prev = (f" (was {summary['ctl_prev']:.0f})"
                if summary["ctl_prev"] is not None else "")
        lines.append(
            f"Fitness: CTL {ctl:.0f}{prev}, ATL {summary['atl']:.0f}, "
            f"TSB {summary['tsb']:.0f}."
        )
    else:
        lines.append(
            "Fitness: not enough training logged yet for CTL/ATL/TSB.")
    if summary["fade_first"] is not None:
        direction = ("improving" if summary["fade_delta"] < 0
                     else "getting worse" if summary["fade_delta"] > 0
                     else "flat")
        lines.append(
            f"Fade: {summary['fade_first']}% -> "
            f"{summary['fade_last']}% ({direction})."
        )
    else:
        lines.append("Fade: no long runs with fade data this week.")
    if summary["fuel_total"]:
        missed = _missed_ranges_text(summary["fuel_missed"])
        line = (f"Fueling (longest run): {summary['fuel_hit']} of "
                f"{summary['fuel_total']} hours hit the carb target")
        if missed:
            line += f"; {missed} missed"
        lines.append(line + ".")
    else:
        lines.append("Fueling: no fuel logged for the longest run this week.")
    if summary["sleep_avg"]:
        lines.append(
            f"Sleep: 7-day average {summary['sleep_avg']} over "
            f"{summary['sleep_nights']} night"
            f"{'s' if summary['sleep_nights'] != 1 else ''}."
        )
    else:
        lines.append("Sleep: no sleep data this week.")
    return name, subject, heading, lines


def render_weekly_email(user, summary):
    """(subject, plain-text body) for one user's weekly summary."""
    name, subject, heading, lines = _weekly_email_content(user, summary)
    body_lines = [f"Hi {name},", "", f"{heading}:", ""]
    body_lines += [f"- {line}" for line in lines]
    body_lines += ["", "Tsukiyo - numbers only, no advice.",
                   "Turn the weekly email off in Settings any time."]
    return subject, "\n".join(body_lines)


def render_weekly_email_html(user, summary):
    """HTML version of the weekly email: the same numbers, in the
    same display units, as the plain-text body, in the same dark
    card / volt style as the token emails (inline CSS and table
    layout only - email clients strip <style> blocks and external
    stylesheets). The moon is the numeric character reference
    &#26376; so the file stays pure ASCII."""
    name, _subject, heading, lines = _weekly_email_content(user, summary)
    # Stat circles: the headline numbers, one per circle. The
    # distance reuses the formatted value _weekly_email_content
    # already computed (lines[0] opens with it, e.g. "42.3 km"), so
    # the circle is in the recipient's display units by construction.
    # Three 80px circles fit a phone-width email (3 x 80 + gaps =
    # 264px inside ~280px of content width on a 375px phone); four
    # would not fit cleanly at this size, so hours on feet stays in
    # the detail lines below. CTL with no data shows a dash, never
    # a made-up number. Table layout + inline CSS only, like the
    # rest of this email; old Outlook desktop renders the circles
    # as squares, which is acceptable - the plain-text body is the
    # fallback.
    distance_str = lines[0].split(" in ", 1)[0]
    distance_num, distance_unit = distance_str.rsplit(" ", 1)
    ctl = summary["ctl"]
    stats = [(distance_num, distance_unit.upper()),
             (str(summary["runs"]),
              "RUN" if summary["runs"] == 1 else "RUNS"),
             (f"{ctl:.0f}" if ctl is not None else "-", "CTL")]
    font = ("font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',"
            "Helvetica,Arial,sans-serif;")
    cells = "".join(
        '<td align="center" style="padding:0 6px;">'
        '<table role="presentation" cellpadding="0" cellspacing="0">'
        '<tr><td align="center" valign="middle" width="80" height="80" '
        'style="width:80px;height:80px;border:1px solid #BEF264;'
        'border-radius:50%;">'
        f'<div style="color:#BEF264;{font}font-size:20px;font-weight:700;'
        f'line-height:1.2;">{number}</div>'
        f'<div style="color:#A3A3A3;{font}font-size:10px;font-weight:700;'
        f'letter-spacing:2px;line-height:1.4;padding-top:2px;">{label}</div>'
        '</td></tr></table></td>'
        for number, label in stats)
    circles = (
        '<div style="padding:24px 0 8px 0;">'
        '<table role="presentation" align="center" cellpadding="0" '
        'cellspacing="0"><tr>'
        f'{cells}'
        '</tr></table></div>')
    items = "".join(
        '<p style="color:#D4D4D4;font-family:-apple-system,'
        'BlinkMacSystemFont,\'Segoe UI\',Helvetica,Arial,sans-serif;'
        'font-size:16px;line-height:1.6;margin:12px 0 0 0;">'
        f'{line}</p>'
        for line in lines)
    return (
        '<!DOCTYPE html>'
        '<html><body style="margin:0;padding:0;background-color:#0A0A0A;">'
        '<table role="presentation" width="100%" cellpadding="0" '
        'cellspacing="0" style="background-color:#0A0A0A;">'
        '<tr><td align="center" style="padding:32px 16px;">'
        '<table role="presentation" width="600" cellpadding="0" '
        'cellspacing="0" style="width:100%;max-width:600px;'
        'background-color:#161616;border:1px solid #262626;'
        'border-radius:12px;">'
        # Header: moon mark + wordmark.
        '<tr><td align="center" style="padding:32px 24px 0 24px;">'
        '<div style="color:#BEF264;font-size:40px;line-height:1;">'
        '&#26376;</div>'
        '<div style="color:#F5F5F5;font-family:-apple-system,'
        'BlinkMacSystemFont,\'Segoe UI\',Helvetica,Arial,sans-serif;'
        'font-size:15px;font-weight:700;letter-spacing:6px;'
        'padding-top:12px;">TSUKIYO</div>'
        '</td></tr>'
        # Body: greeting, heading, the week's numbers.
        '<tr><td style="padding:24px 32px 8px 32px;">'
        f'<div style="color:#F5F5F5;font-family:-apple-system,'
        f'BlinkMacSystemFont,\'Segoe UI\',Helvetica,Arial,sans-serif;'
        f'font-size:22px;font-weight:700;line-height:1.3;">{heading}</div>'
        f'<p style="color:#D4D4D4;font-family:-apple-system,'
        f'BlinkMacSystemFont,\'Segoe UI\',Helvetica,Arial,sans-serif;'
        f'font-size:16px;line-height:1.6;margin:16px 0 0 0;">'
        f'Hi {name},</p>'
        f'{circles}'
        f'{items}'
        '</td></tr>'
        # Footer: brand line + opt-out note.
        '<tr><td align="center" style="padding:32px 24px 24px 24px;">'
        '<div style="border-top:1px solid #262626;padding-top:16px;'
        'color:#737373;font-family:-apple-system,BlinkMacSystemFont,'
        '\'Segoe UI\',Helvetica,Arial,sans-serif;font-size:12px;'
        'line-height:1.6;">Tsukiyo - numbers only, no advice.<br>'
        'Turn the weekly email off in Settings any time.</div>'
        '<div style="color:#737373;font-family:-apple-system,'
        'BlinkMacSystemFont,\'Segoe UI\',Helvetica,Arial,sans-serif;'
        'font-size:12px;letter-spacing:4px;padding-top:16px;">'
        'TSUKIYO &#26376;</div>'
        '</td></tr>'
        '</table></td></tr></table></body></html>'
    )


def send_email(api_key, to_email, subject, body, http_client=None,
               from_email=None, html_body=None):
    """Send one email via Resend. Raises EmailError unless Resend
    answers 2xx. body is the plain-text version; html_body, when
    given, is sent alongside as the "html" field and clients that
    render HTML show it instead (plain text stays the fallback)."""
    sender = from_email or os.environ.get("RESEND_FROM") or DEFAULT_FROM
    payload = {"from": sender, "to": [to_email],
               "subject": subject, "text": body}
    if html_body is not None:
        payload["html"] = html_body
    headers = {"Authorization": f"Bearer {api_key}",
               "Content-Type": "application/json"}
    if http_client is None:
        http_client = httpx.Client(timeout=30)
        close = True
    else:
        close = False
    try:
        resp = http_client.post(RESEND_API_URL, json=payload, headers=headers)
    finally:
        if close:
            http_client.close()
    if resp.status_code < 200 or resp.status_code >= 300:
        raise EmailError(
            f"Resend refused the email (HTTP {resp.status_code}).")
    return resp


def send_weekly_email_for_user(user_id, api_key=None, http_client=None,
                               today=None, force=False):
    """Assemble + send one user's weekly email. Respects the opt-in:
    returns None without sending when the weekly email is off, unless
    force is set (the manual "send now" button is an explicit request).
    Returns (subject, body). Raises EmailError when the user is
    unknown or no API key is configured."""
    user = get_user_by_id(user_id)
    if user is None:
        raise EmailError("User not found.")
    if not force and not user.get("email_opt_in", 1):
        return None
    key = api_key or os.environ.get("RESEND_API_KEY")
    if not key:
        raise EmailError(
            "Email is not configured (RESEND_API_KEY is missing).")
    summary = weekly_summary(user_id, today=today)
    subject, body = render_weekly_email(user, summary)
    html_body = render_weekly_email_html(user, summary)
    send_email(key, user["email"], subject, body, http_client=http_client,
               html_body=html_body)
    return subject, body


def send_all_weekly_emails(api_key=None, http_client=None, today=None):
    """Manual all-send: every opted-in user, right now, ignoring
    the schedule and the once-a-week claim. Kept for operator use;
    the scheduled path is run_due_weekly_emails() below.
    Returns {user_id: (subject, body) or an error string}."""
    from app.auth import get_all_users

    results = {}
    for user in get_all_users():
        if not user.get("email_opt_in", 1):
            continue
        try:
            results[user["id"]] = send_weekly_email_for_user(
                user["id"], api_key=api_key, http_client=http_client,
                today=today)
        except EmailError as exc:
            results[user["id"]] = str(exc)
    return results


# ---------------------------------------------------------------------------
# Scheduled send: Sundays 10:00 America/Chicago
# ---------------------------------------------------------------------------

WEEKLY_EMAIL_SEND_HOUR = 10  # 10:00 local, Sundays
# If the app or trigger is down at 10:00 Sunday, the email still
# goes out when things recover, up to this long after the slot.
# Past that the week is skipped rather than sending a stale
# summary mid-week; next Sunday sends normally.
WEEKLY_EMAIL_CATCH_UP = timedelta(hours=24)
# A failed scheduled send retries no sooner than this after the
# last attempt, so a broken Resend config cannot storm every
# 15-minute trigger. Within the 24-hour catch-up window that still
# allows a few retries for a transient outage.
WEEKLY_EMAIL_RETRY_AFTER = timedelta(hours=6)


def _nth_weekday(year, month, weekday, n):
    """Date of the n-th weekday (Mon=0) of a month."""
    first = date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    return first + timedelta(days=offset + 7 * (n - 1))


def chicago_local(now):
    """An aware UTC datetime -> naive America/Chicago wall time.

    Hand-rolled US Central rules instead of zoneinfo: the Fly image
    is python:3.11-slim with no tzdata, and adding the tzdata
    package just for one fixed zone is not worth a dependency (or
    a pip install on Alan's machine). Rules, unchanged since 2007:
    CDT (UTC-5) from the second Sunday of March at 02:00 local
    (08:00 UTC) to the first Sunday of November at 02:00 local
    (07:00 UTC); CST (UTC-6) the rest of the year. One code path
    everywhere, so tests here prove behaviour on Fly."""
    utc = now.astimezone(timezone.utc).replace(tzinfo=None)
    dst_start = datetime.combine(
        _nth_weekday(utc.year, 3, 6, 2), datetime.min.time()) \
        + timedelta(hours=8)
    dst_end = datetime.combine(
        _nth_weekday(utc.year, 11, 6, 1), datetime.min.time()) \
        + timedelta(hours=7)
    offset = timedelta(hours=-5) if dst_start <= utc < dst_end \
        else timedelta(hours=-6)
    return utc + offset


def weekly_email_due_week(now):
    """The week key (that Sunday's date, ISO) when a scheduled
    send is due at aware datetime `now`, else None.

    Due from Sunday 10:00 Chicago through the catch-up window
    (Monday 10:00). The summary itself covers the Monday-Sunday
    week ending that Sunday, so a Monday-morning catch-up still
    summarises the week that just ended."""
    local = chicago_local(now)
    days_since_sunday = (local.weekday() + 1) % 7
    sunday = local.date() - timedelta(days=days_since_sunday)
    slot = datetime.combine(sunday, datetime.min.time()) \
        + timedelta(hours=WEEKLY_EMAIL_SEND_HOUR)
    if slot <= local < slot + WEEKLY_EMAIL_CATCH_UP:
        return sunday.isoformat()
    return None


def run_due_weekly_emails(now=None, api_key=None, http_client=None):
    """The scheduled pass, called from the 15-minute auto-sync
    background task. Outside the Sunday window this is a cheap
    no-op ({}). Inside it, each opted-in user is claimed in the DB
    before sending (exactly one send per user per week, however
    often the trigger fires), failures are isolated per user and
    logged, and a failed user retries only after
    WEEKLY_EMAIL_RETRY_AFTER. Returns
    {user_id: (subject, body) or an error string} for users
    attempted this pass."""
    from app.auth import get_all_users

    if now is None:
        now = datetime.now(timezone.utc)
    week_key = weekly_email_due_week(now)
    if week_key is None:
        return {}
    today = chicago_local(now).date()
    # A Monday catch-up summarises the week that ended Sunday,
    # not the new week that started today.
    if today.isoformat() != week_key:
        today = date.fromisoformat(week_key)
    now_iso = now.astimezone(timezone.utc).isoformat()
    retry_cutoff_iso = (now - WEEKLY_EMAIL_RETRY_AFTER) \
        .astimezone(timezone.utc).isoformat()

    results = {}
    for user in get_all_users():
        if not user.get("email_opt_in", 1):
            continue
        if not db.claim_weekly_email_attempt(
                user["id"], week_key, now_iso, retry_cutoff_iso):
            continue
        try:
            result = send_weekly_email_for_user(
                user["id"], api_key=api_key, http_client=http_client,
                today=today)
        except Exception as exc:  # one user never blocks the rest
            print(f"weekly email: user {user['id']} failed - {exc}")
            results[user["id"]] = str(exc)
            continue
        if result is None:  # opted out between listing and claiming
            continue
        db.mark_weekly_email_sent(user["id"], week_key)
        print(f"weekly email: user {user['id']} sent - {result[0]}")
        results[user["id"]] = result
    return results


if __name__ == "__main__":
    # Operator entry point: run the same due-check the trigger
    # runs, so a manual invocation can never double-send a week.
    db.init_db()
    for user_id, result in run_due_weekly_emails().items():
        if isinstance(result, tuple):
            print(f"user {user_id}: sent - {result[0]}")
        else:
            print(f"user {user_id}: failed - {result}")


# ---------------------------------------------------------------------------
# Password reset + email verification (slice 29)
# ---------------------------------------------------------------------------

RESET_TOKEN_TTL_SECONDS = 3600  # 1 hour
VERIFY_TOKEN_TTL_SECONDS = 24 * 3600  # 24 hours


def _token_email_html(link, heading, intro, button_label, expiry,
                      ignore_note):
    """Shared HTML shell for the two token emails: dark card, volt
    button, text moon mark, table layout and inline CSS only (email
    clients strip <style> blocks and external stylesheets, and
    ignore web fonts, so the font stack is system fonts with
    fallbacks). The moon is the numeric character reference
    &#26376; so the file stays pure ASCII and the mark renders as
    text in every client."""
    return (
        '<!DOCTYPE html>'
        '<html><body style="margin:0;padding:0;background-color:#0A0A0A;">'
        '<table role="presentation" width="100%" cellpadding="0" '
        'cellspacing="0" style="background-color:#0A0A0A;">'
        '<tr><td align="center" style="padding:32px 16px;">'
        '<table role="presentation" width="600" cellpadding="0" '
        'cellspacing="0" style="width:100%;max-width:600px;'
        'background-color:#161616;border:1px solid #262626;'
        'border-radius:12px;">'
        # Header: moon mark + wordmark.
        '<tr><td align="center" style="padding:32px 24px 0 24px;">'
        '<div style="color:#BEF264;font-size:40px;line-height:1;">'
        '&#26376;</div>'
        '<div style="color:#F5F5F5;font-family:-apple-system,'
        'BlinkMacSystemFont,\'Segoe UI\',Helvetica,Arial,sans-serif;'
        'font-size:15px;font-weight:700;letter-spacing:6px;'
        'padding-top:12px;">TSUKIYO</div>'
        '</td></tr>'
        # Body: heading, intro, button, expiry, plain link, ignore.
        '<tr><td style="padding:24px 32px 8px 32px;">'
        f'<div style="color:#F5F5F5;font-family:-apple-system,'
        f'BlinkMacSystemFont,\'Segoe UI\',Helvetica,Arial,sans-serif;'
        f'font-size:22px;font-weight:700;line-height:1.3;">{heading}</div>'
        f'<p style="color:#D4D4D4;font-family:-apple-system,'
        f'BlinkMacSystemFont,\'Segoe UI\',Helvetica,Arial,sans-serif;'
        f'font-size:16px;line-height:1.6;margin:16px 0 0 0;">{intro}</p>'
        '</td></tr>'
        '<tr><td align="center" style="padding:24px 32px 8px 32px;">'
        '<table role="presentation" cellpadding="0" cellspacing="0">'
        '<tr><td align="center" style="background-color:#BEF264;'
        'border-radius:8px;">'
        f'<a href="{link}" style="display:inline-block;padding:14px 28px;'
        f'color:#111111;font-family:-apple-system,BlinkMacSystemFont,'
        f'\'Segoe UI\',Helvetica,Arial,sans-serif;font-size:16px;'
        f'font-weight:700;text-decoration:none;">{button_label}</a>'
        '</td></tr></table></td></tr>'
        '<tr><td style="padding:16px 32px 0 32px;">'
        f'<p style="color:#A3A3A3;font-family:-apple-system,'
        f'BlinkMacSystemFont,\'Segoe UI\',Helvetica,Arial,sans-serif;'
        f'font-size:14px;line-height:1.6;margin:0;">{expiry}</p>'
        '<p style="color:#A3A3A3;font-family:-apple-system,'
        'BlinkMacSystemFont,\'Segoe UI\',Helvetica,Arial,sans-serif;'
        'font-size:14px;line-height:1.6;margin:16px 0 0 0;">'
        'If the button does not work, copy and paste this link into '
        'your browser:</p>'
        f'<p style="color:#BEF264;font-family:-apple-system,'
        f'BlinkMacSystemFont,\'Segoe UI\',Helvetica,Arial,sans-serif;'
        f'font-size:14px;line-height:1.6;word-break:break-all;'
        f'margin:8px 0 0 0;"><a href="{link}" style="color:#BEF264;'
        f'text-decoration:underline;">{link}</a></p>'
        f'<p style="color:#A3A3A3;font-family:-apple-system,'
        f'BlinkMacSystemFont,\'Segoe UI\',Helvetica,Arial,sans-serif;'
        f'font-size:14px;line-height:1.6;margin:16px 0 0 0;">'
        f'{ignore_note}</p>'
        '</td></tr>'
        # Footer: brand only, no new links.
        '<tr><td align="center" style="padding:32px 24px 24px 24px;">'
        '<div style="border-top:1px solid #262626;padding-top:16px;'
        'color:#737373;font-family:-apple-system,BlinkMacSystemFont,'
        '\'Segoe UI\',Helvetica,Arial,sans-serif;font-size:12px;'
        'letter-spacing:4px;">TSUKIYO &#26376;</div>'
        '</td></tr>'
        '</table></td></tr></table></body></html>'
    )


def render_verification_email_html(link):
    """HTML version of the verification email (same link, same
    24-hour expiry, same ignore line as the plain-text body)."""
    return _token_email_html(
        link,
        "Verify your email",
        "Thanks for joining Tsukiyo. Confirm this is your email by "
        "opening the link below.",
        "Verify your email",
        "This link works once and expires in 24 hours.",
        "If you did not create this account, ignore this email.")


def render_password_reset_email_html(link):
    """HTML version of the password-reset email (same link, same
    1-hour expiry, same ignore line as the plain-text body)."""
    return _token_email_html(
        link,
        "Reset your password",
        "Someone asked to reset the password for this Tsukiyo "
        "account. If that was you, set a new password with the "
        "button below.",
        "Reset your password",
        "This link works once and expires in 1 hour.",
        "If that was not you, ignore this email - your password "
        "stays as it is.")


def _send_token_email(user_id, purpose, ttl_seconds, subject, body_template,
                      link_path, base_url, api_key=None, http_client=None,
                      html_render=None):
    """Issue a single-use token for (user_id, purpose) and email its
    link. body_template has one {link} slot. html_render, when
    given, is called with the link and its output is sent as the
    "html" field alongside the plain-text body. Returns the link.
    Raises EmailError when the user is unknown or no API key is
    configured."""
    user = get_user_by_id(user_id)
    if user is None:
        raise EmailError("User not found.")
    key = api_key or os.environ.get("RESEND_API_KEY")
    if not key:
        raise EmailError(
            "Email is not configured (RESEND_API_KEY is missing).")
    token = db.issue_email_token(user_id, purpose, ttl_seconds)
    link = f"{str(base_url).rstrip('/')}/{link_path}/{token}"
    html_body = html_render(link) if html_render is not None else None
    send_email(key, user["email"], subject,
               body_template.format(link=link), http_client=http_client,
               html_body=html_body)
    return link


def send_password_reset_email(user_id, base_url, api_key=None,
                              http_client=None):
    """Email a password-reset link (single-use, 1 hour). Returns the
    link. Raises EmailError when the user is unknown or no API key
    is configured."""
    return _send_token_email(
        user_id, "reset", RESET_TOKEN_TTL_SECONDS,
        "Reset your Tsukiyo password",
        "Hi,\n\nSomeone asked to reset the password for this Tsukiyo "
        "account. If that was you, set a new password here (the link "
        "works once and expires in 1 hour):\n\n{link}\n\nIf that was "
        "not you, ignore this email - your password stays as it is.\n",
        "reset-password", base_url, api_key, http_client,
        html_render=render_password_reset_email_html)


def send_verification_email(user_id, base_url, api_key=None,
                            http_client=None):
    """Email an email-verification link (single-use, 24 hours).
    Returns the link. Raises EmailError when the user is unknown or
    no API key is configured."""
    return _send_token_email(
        user_id, "verify", VERIFY_TOKEN_TTL_SECONDS,
        "Verify your Tsukiyo email",
        "Hi,\n\nThanks for joining Tsukiyo. Confirm this is your "
        "email by opening this link (it works once and expires in "
        "24 hours):\n\n{link}\n\nIf you did not create this account, "
        "ignore this email.\n",
        "verify", base_url, api_key, http_client,
        html_render=render_verification_email_html)