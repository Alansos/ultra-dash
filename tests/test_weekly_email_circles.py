"""Tests for the circular stat badges in the HTML weekly email.

A row of three 80px circles (distance, runs, CTL) sits below the
greeting and above the detail lines. Three fit a phone-width email
(3 x 80 + gaps = 264px inside ~280px of content width on a 375px
phone); four would not fit cleanly at this size, so hours on feet
stays in the detail lines. The distance circle reuses the formatted
distance from _weekly_email_content, so it is in the recipient's
units by construction. CTL with no data shows a dash, never a
made-up number. The plain-text body is untouched.
"""

import re

from app.weekly_email import render_weekly_email, render_weekly_email_html


def _full_summary():
    return {"week_label": "11/23", "km": 42.3, "hours": 6.5, "runs": 6,
            "vert_m": 5840, "ctl": 61.0, "atl": 72.0, "tsb": -11.0,
            "ctl_prev": 58.0, "ctl_delta": 3.0, "fade_first": 18.0,
            "fade_last": 14.0, "fade_delta": -4.0, "fuel_hit": 5,
            "fuel_total": 6, "fuel_missed": [{"start": 7, "end": 8}],
            "sleep_avg": "7h 10m", "sleep_nights": 6}


def _circles(html):
    """[(number, label)] for each stat circle, in row order."""
    return re.findall(
        r'color:#BEF264;[^"]*">([^<]+)</div>'
        r'<div style="color:#A3A3A3;[^"]*">([^<]+)</div>',
        html)


def _km_user():
    return {"email": "alan@test.com", "display_name": "Alan", "units": "km"}


def _mi_user():
    return {"email": "alan@test.com", "display_name": "Alan", "units": "mi"}


# ---------------------------------------------------------------------------
# Kilometres user: distance, runs, CTL circles with the right values
# ---------------------------------------------------------------------------

def test_km_user_circles_show_distance_runs_ctl():
    html = render_weekly_email_html(_km_user(), _full_summary())
    assert _circles(html) == [("42.3", "KM"), ("6", "RUNS"), ("61", "CTL")]
    # Circles are real circles, not squares: fixed size + radius.
    assert html.count("border-radius:50%") == 3
    assert html.count("width:80px;height:80px") == 3
    # Inline CSS only, same dark card / volt style as the rest.
    assert "<style" not in html.lower()
    assert "#BEF264" in html


def test_single_run_circle_label_is_run():
    summary = _full_summary()
    summary["runs"] = 1
    summary["km"] = 10.0
    html = render_weekly_email_html(_km_user(), summary)
    assert _circles(html) == [("10.0", "KM"), ("1", "RUN"), ("61", "CTL")]


# ---------------------------------------------------------------------------
# Miles user: distance circle in miles, no KM label anywhere
# ---------------------------------------------------------------------------

def test_miles_user_distance_circle_shows_miles():
    html = render_weekly_email_html(_mi_user(), _full_summary())
    # 42.3 km -> 26.3 mi.
    assert _circles(html) == [("26.3", "MI"), ("6", "RUNS"), ("61", "CTL")]
    assert "KM" not in html
    assert "42.3" not in html


# ---------------------------------------------------------------------------
# CTL None: dash in the CTL circle, no fake number
# ---------------------------------------------------------------------------

def test_ctl_none_circle_shows_dash():
    summary = _full_summary()
    summary["ctl"] = None
    summary["atl"] = None
    summary["tsb"] = None
    summary["ctl_prev"] = None
    summary["ctl_delta"] = None
    html = render_weekly_email_html(_km_user(), summary)
    assert _circles(html) == [("42.3", "KM"), ("6", "RUNS"), ("-", "CTL")]
    assert "Fitness: not enough training logged yet" in html


# ---------------------------------------------------------------------------
# Placement: below the greeting, above the detail lines
# ---------------------------------------------------------------------------

def test_circles_sit_between_greeting_and_detail_lines():
    html = render_weekly_email_html(_km_user(), _full_summary())
    greeting = html.index("Hi Alan,</p>")
    circle = html.index("border-radius:50%")
    detail = html.index("42.3 km in 6 runs")
    assert greeting < circle < detail


# ---------------------------------------------------------------------------
# Plain-text body: unchanged, no circle markup anywhere
# ---------------------------------------------------------------------------

def test_plain_text_body_unchanged_by_circles():
    subject, body = render_weekly_email(_km_user(), _full_summary())
    assert subject == "Your week: 42.3 km, 6 runs, CTL 61 (+3)"
    assert body == (
        "Hi Alan,\n"
        "\n"
        "Week 11/23 in numbers:\n"
        "\n"
        "- 42.3 km in 6 runs, 6.5 hours on feet, 5840 m vert.\n"
        "- Fitness: CTL 61 (was 58), ATL 72, TSB -11.\n"
        "- Fade: 18.0% -> 14.0% (improving).\n"
        "- Fueling (longest run): 5 of 6 hours hit the carb target; "
        "hours 7-8 missed.\n"
        "- Sleep: 7-day average 7h 10m over 6 nights.\n"
        "\n"
        "Tsukiyo - numbers only, no advice.\n"
        "Turn the weekly email off in Settings any time.")
    assert "border-radius" not in body
    assert "50%" not in body
