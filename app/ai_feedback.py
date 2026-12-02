"""On-demand AI coach feedback for a run.

Sends a SUMMARY of the run's metrics to OpenAI and returns short
coach-like feedback. Only summarized numbers leave the server: distance,
duration, average pace, NGP, rTSS, fade %, vert, and the runner's
threshold pace. Raw GPX/FIT points, lat/lon, filenames, and the full
activity never leave. Heart rate is not stored on activities, so it is
not part of the summary.

Model: gpt-5.4-mini (the current small OpenAI model as of Dec 2026;
gpt-5-mini is deprecated and shuts off Dec 11, 2026). Key comes from
the OPENAI_API_KEY env var. A short feedback call is roughly 300 input
+ 150 output tokens, about $0.001 at gpt-5.4-mini rates.
"""

import os

import httpx

from app.metrics import format_pace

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


def build_run_summary(activity, threshold_pace_s_per_km=None):
    """A run's stored metrics as a summary dict, plus the chat messages
    to send. Only numbers: no GPS points, no lat/lon, no filename."""
    distance_km = activity.get("distance_km")
    duration_s = activity.get("duration_s")
    ngp = activity.get("ngp_s_per_km")
    rtss = activity.get("rtss")
    fade = _fade_pct(activity)
    vert_m = activity.get("elev_gain_m")
    summary = {
        "distance_km": round(distance_km, 1) if distance_km else None,
        "duration_h": round(duration_s / 3600, 1) if duration_s else None,
        "avg_pace": format_pace(duration_s, distance_km),
        "ngp": format_pace(ngp, 1) if ngp else None,
        "rtss": round(rtss) if rtss is not None else None,
        "fade_pct": fade,
        "vert_m": round(vert_m) if vert_m is not None else None,
        "threshold_pace": (
            format_pace(threshold_pace_s_per_km, 1)
            if threshold_pace_s_per_km else None
        ),
    }
    lines = ["Run summary:"]
    if summary["distance_km"] is not None:
        lines.append(f"- Distance: {summary['distance_km']} km")
    if summary["duration_h"] is not None:
        lines.append(f"- Duration: {summary['duration_h']} h")
    lines.append(f"- Average pace: {summary['avg_pace']} /km")
    if summary["ngp"]:
        lines.append(f"- NGP (grade-adjusted pace): {summary['ngp']} /km")
    if summary["threshold_pace"]:
        lines.append(
            f"- Threshold pace: {summary['threshold_pace']} /km")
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
        {"role": "system", "content": SYSTEM_PROMPT},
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
