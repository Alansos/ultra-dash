"""On-demand AI coach feedback for a run.

Sends a SUMMARY of the run's metrics to OpenAI and returns short
coach-like feedback. Only summarized numbers leave the server: distance,
duration, average pace, NGP, rTSS, fade %, vert, and the runner's
threshold pace. Raw GPX/FIT points, lat/lon, filenames, and the full
activity never leave. Heart rate is not stored on activities, so it is
not part of the summary.

Units: the summary is built in the requesting user's own display units
(users.units, 'km' or 'mi', read through app.units.units_for). Miles
users get miles + min/mi and the model is told to answer in those
units; kilometre users get km + min/km. Runs are always stored in km;
only this summary converts. Vert stays in metres for both: the setting
covers distances and paces (Settings calls it "Distances and paces").

Model: gpt-5.4-mini (the current small OpenAI model as of Dec 2026;
gpt-5-mini is deprecated and shuts off Dec 11, 2026). Key comes from
the OPENAI_API_KEY env var. A short feedback call is roughly 300 input
+ 150 output tokens, about $0.001 at gpt-5.4-mini rates.
"""

import os

import httpx

from app.metrics import format_pace
from app.units import (UNITS_KM, UNITS_MI, convert_distance,
                       distance_label, pace_label, pace_s_per_unit)

OPENAI_API_URL = "https://api.openai.com/v1/chat/completions"
MODEL = "gpt-5.4-mini"
TIMEOUT_S = 15
MAX_COMPLETION_TOKENS = 300

SYSTEM_PROMPT = (
    "You are a running coach for an ultrarunner training for 100-mile "
    "races. Give short, specific feedback based only on the run summary "
    "below. Reply in 2-3 sentences. Reference the actual numbers (pace "
    "vs threshold, fade, training stress). Do not give medical advice."
)

# The units sentence appended to the system prompt, so the model
# answers in the same units the summary uses (a miles user must not
# get feedback quoted in km). Wording matches the Settings labels:
# "Kilometres (km, min/km)" / "Miles (mi, min/mi)".
_UNITS_SENTENCE = {
    UNITS_KM: ("Give all distances in kilometres and all paces in "
               "minutes per kilometre."),
    UNITS_MI: ("Give all distances in miles and all paces in "
               "minutes per mile."),
}


def _system_prompt(units):
    """The coach prompt plus the sentence naming the units to answer
    in."""
    return SYSTEM_PROMPT + " " + _UNITS_SENTENCE[units]


class AIFeedbackError(Exception):
    """The OpenAI call failed (network, HTTP error, bad payload)."""


class AIFeedbackNotConfigured(Exception):
    """No OPENAI_API_KEY is set, so AI feedback cannot run."""


def _fade_pct(activity):
    """Fade % (second-half NGP vs first-half NGP), or None."""
    h1 = activity.get("ngp_first_half_s_per_km")
    h2 = activity.get("ngp_second_half_s_per_km")
    if h1 and h2:
        return round((h2 - h1) / h1 * 100, 1)
    return None


def build_run_summary(activity, threshold_pace_s_per_km=None,
                      units=UNITS_KM):
    """A run's stored metrics as a summary dict, plus the chat messages
    to send. Only numbers: no GPS points, no lat/lon, no filename.
    Distance and pace values are in the requested display units
    (miles + min/mi when units is 'mi', km + min/km otherwise); the
    same set of metrics is sent either way, only the units change.
    Default is 'km': the same fallback the rest of the site uses
    (users.units defaults to 'km', and units_for() returns 'km' when
    the setting is unset or unrecognised). An unrecognised units
    value falls back to 'km' the same way."""
    if units not in (UNITS_KM, UNITS_MI):
        units = UNITS_KM
    distance_km = activity.get("distance_km")
    duration_s = activity.get("duration_s")
    ngp = activity.get("ngp_s_per_km")
    rtss = activity.get("rtss")
    fade = _fade_pct(activity)
    vert_m = activity.get("elev_gain_m")
    distance = convert_distance(distance_km, units)
    summary = {
        "distance": round(distance, 1) if distance is not None else None,
        "duration_h": round(duration_s / 3600, 1) if duration_s else None,
        "avg_pace": format_pace(duration_s, distance),
        "ngp": (format_pace(pace_s_per_unit(ngp, units), 1)
                if ngp else None),
        "rtss": round(rtss) if rtss is not None else None,
        "fade_pct": fade,
        "vert_m": round(vert_m) if vert_m is not None else None,
        "threshold_pace": (
            format_pace(pace_s_per_unit(threshold_pace_s_per_km, units), 1)
            if threshold_pace_s_per_km else None
        ),
    }
    unit_label = distance_label(units)
    pace = pace_label(units)
    lines = ["Run summary:"]
    if summary["distance"] is not None:
        lines.append(f"- Distance: {summary['distance']} {unit_label}")
    if summary["duration_h"] is not None:
        lines.append(f"- Duration: {summary['duration_h']} h")
    lines.append(f"- Average pace: {summary['avg_pace']} {pace}")
    if summary["ngp"]:
        lines.append(f"- NGP (grade-adjusted pace): {summary['ngp']} {pace}")
    if summary["threshold_pace"]:
        lines.append(
            f"- Threshold pace: {summary['threshold_pace']} {pace}")
    if summary["rtss"] is not None:
        lines.append(f"- rTSS: {summary['rtss']}")
    if summary["fade_pct"] is not None:
        lines.append(
            f"- Fade (second-half NGP vs first-half NGP): "
            f"{summary['fade_pct']:+}%")
    if summary["vert_m"] is not None:
        lines.append(f"- Elevation gain: {summary['vert_m']} m")
    summary["text"] = "\n".join(lines)
    summary["messages"] = [
        {"role": "system", "content": _system_prompt(units)},
        {"role": "user", "content": summary["text"]},
    ]
    return summary


def request_ai_feedback(summary, api_key=None, http_client=None):
    """Send a run summary to OpenAI and return the feedback text.

    Raises AIFeedbackNotConfigured when no key is set, and
    AIFeedbackError on any API failure. Pass http_client (an httpx
    client, e.g. with a MockTransport) in tests.
    """
    key = api_key or os.environ.get("OPENAI_API_KEY")
    if not key:
        raise AIFeedbackNotConfigured(
            "OPENAI_API_KEY is not set.")
    body = {
        "model": MODEL,
        "messages": summary["messages"],
        "max_completion_tokens": MAX_COMPLETION_TOKENS,
    }
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }
    post = http_client.post if http_client is not None else httpx.post
    try:
        resp = post(OPENAI_API_URL, json=body, headers=headers,
                    timeout=TIMEOUT_S)
        resp.raise_for_status()
        payload = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise AIFeedbackError(f"OpenAI request failed: {exc}") from exc
    try:
        text = payload["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise AIFeedbackError(
            "OpenAI returned an unexpected response.") from exc
    text = (text or "").strip()
    if not text:
        raise AIFeedbackError("OpenAI returned empty feedback.")
    return text
