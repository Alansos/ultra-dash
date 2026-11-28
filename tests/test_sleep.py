"""Tests for slice 19: sleep score from COROS.

COROS publishes no result shape for querySleepData, so the parser is
defensive (structured first, JSON text next, line-based text last) and
every test here uses a plausible shape - the first live sync confirms
the real one. No real COROS credentials anywhere: the sync runs against
a fake MCP client.
"""

import time
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.coros_mcp import CorosMcpError, parse_sleep_data
from app.coros_sync import sync_recent_activities, sync_summary_text
from app.main import app
from app.metrics import format_sleep, score_band, sleep_summary
from test_coros_sync import FakeMcpClient, _register, _save_connection, _user_id


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _structured_result(nights):
    return {"content": [], "structuredContent": {"records": nights}}


def _text_result(text):
    return {"content": [{"type": "text", "text": text}]}


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

def test_parse_sleep_structured_list():
    nights = parse_sleep_data(_structured_result([
        {"date": "2026-11-26", "totalMinutes": 443, "deepMinutes": 70,
         "lightMinutes": 240, "remMinutes": 90, "awakeMinutes": 15,
         "avgHr": 48, "sleepScore": 82},
        {"date": "2026-11-25", "totalMinutes": 400, "deepMinutes": 60,
         "lightMinutes": 220, "remMinutes": 80, "awakeMinutes": 10,
         "score": 78},
    ]))
    assert len(nights) == 2
    assert nights[0]["date"] == "2026-11-25"  # oldest first
    assert nights[1]["total_minutes"] == 443
    assert nights[1]["deep_minutes"] == 70
    assert nights[1]["rem_minutes"] == 90
    assert nights[1]["avg_hr"] == 48
    assert nights[1]["score"] == 82
    assert nights[0]["score"] == 78


def test_parse_sleep_single_dict():
    nights = parse_sleep_data(
        {"content": [],
         "structuredContent": {"date": "2026-11-26", "totalMinutes": 443}})
    assert len(nights) == 1
    assert nights[0]["date"] == "2026-11-26"
    assert nights[0]["total_minutes"] == 443


def test_parse_sleep_seconds_unit():
    nights = parse_sleep_data(_structured_result([
        {"date": "2026-11-26", "totalMinutes": 27000, "deepMinutes": 5400,
         "lightMinutes": 14400, "remMinutes": 6300, "awakeMinutes": 900},
    ]))
    assert nights[0]["total_minutes"] == 450
    assert nights[0]["deep_minutes"] == 90
    assert nights[0]["light_minutes"] == 240
    assert nights[0]["rem_minutes"] == 105
    assert nights[0]["awake_minutes"] == 15


def test_parse_sleep_hours_unit():
    nights = parse_sleep_data(_structured_result([
        {"date": "2026-11-26", "totalMinutes": 7.4, "deepMinutes": 1.2,
         "remMinutes": 1.5},
    ]))
    assert nights[0]["total_minutes"] == 444
    assert nights[0]["deep_minutes"] == 72
    assert nights[0]["rem_minutes"] == 90


def test_parse_sleep_score_float_scales_to_100():
    nights = parse_sleep_data(_structured_result([
        {"date": "2026-11-26", "totalMinutes": 443, "qualityScore": 0.82},
    ]))
    assert nights[0]["score"] == 82


def test_parse_sleep_json_text():
    import json
    text = json.dumps({"records": [
        {"date": "2026-11-26", "totalMinutes": 443, "deepMinutes": 70}]})
    nights = parse_sleep_data(_text_result(text))
    assert len(nights) == 1
    assert nights[0]["total_minutes"] == 443
    assert nights[0]["deep_minutes"] == 70


def test_parse_sleep_text_summary():
    nights = parse_sleep_data(_text_result(
        "Sleep - 2026-11-26\n"
        "Total sleep: 7h 23m\n"
        "Deep: 1h 10m\n"
        "REM: 1h 30m\n"))
    assert len(nights) == 1
    assert nights[0]["date"] == "2026-11-26"
    assert nights[0]["total_minutes"] == 443
    assert nights[0]["deep_minutes"] == 70
    assert nights[0]["rem_minutes"] == 90


def test_parse_sleep_empty_and_unusable():
    assert parse_sleep_data({"content": []}) == []
    assert parse_sleep_data(_structured_result([
        {"totalMinutes": 443},  # no date
        {"date": "2026-11-26"},  # no durations at all
    ])) == []


def test_parse_sleep_dedupes_by_date_first_wins():
    nights = parse_sleep_data(_structured_result([
        {"date": "2026-11-26", "totalMinutes": 400},
        {"date": "2026-11-26", "totalMinutes": 420},
    ]))
    assert len(nights) == 1
    assert nights[0]["total_minutes"] == 400


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------

def test_upsert_sleep_dedupes_by_date(client):
    _register(client)
    user_id = _user_id(client)
    db.upsert_sleep(user_id, [
        {"date": "2026-11-26", "total_minutes": 400, "deep_minutes": 60,
         "light_minutes": 220, "rem_minutes": 80, "awake_minutes": 10,
         "avg_hr": 48, "score": 78},
    ])
    db.upsert_sleep(user_id, [
        {"date": "2026-11-26", "total_minutes": 443, "deep_minutes": 70,
         "light_minutes": 240, "rem_minutes": 90, "awake_minutes": 15,
         "avg_hr": 47, "score": 82},
    ])
    rows = db.get_sleep_for_user(user_id)
    assert len(rows) == 1
    assert rows[0]["total_minutes"] == 443
    assert rows[0]["score"] == 82
    assert db.get_latest_sleep(user_id)["date"] == "2026-11-26"


def test_get_sleep_for_user_oldest_first(client):
    _register(client)
    user_id = _user_id(client)
    db.upsert_sleep(user_id, [
        {"date": "2026-11-26", "total_minutes": 443},
        {"date": "2026-11-24", "total_minutes": 390},
        {"date": "2026-11-25", "total_minutes": 410},
    ])
    rows = db.get_sleep_for_user(user_id)
    assert [r["date"] for r in rows] == ["2026-11-24", "2026-11-25", "2026-11-26"]
    assert db.get_latest_sleep(user_id)["total_minutes"] == 443


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------

def test_format_sleep():
    assert format_sleep(443) == "7h 23m"
    assert format_sleep(60) == "1h 00m"
    assert format_sleep(None) is None


def test_sleep_summary_week_and_score():
    rows = [
        {"date": "2026-11-20", "total_minutes": 400, "deep_minutes": 60,
         "rem_minutes": 80, "score": 70},
        {"date": "2026-11-26", "total_minutes": 443, "deep_minutes": 70,
         "rem_minutes": 90, "score": 82},
    ]
    summary = sleep_summary(rows)
    assert summary["last_date"] == "2026-11-26"
    assert summary["last_total_display"] == "7h 23m"
    assert summary["last_deep_display"] == "1h 10m"
    assert summary["last_rem_display"] == "1h 30m"
    assert summary["avg_7d_display"] == "7h 02m"  # (400 + 443) / 2 = 421.5
    assert summary["nights_7d"] == 2
    assert summary["avg_score_7d"] == 76
    assert sleep_summary([])["last"] is None


def test_score_band_boundaries():
    assert score_band(None) is None
    assert score_band(0) == "poor"
    assert score_band(59) == "poor"
    assert score_band(60) == "fair"
    assert score_band(79) == "fair"
    assert score_band(80) == "good"
    assert score_band(100) == "good"


def test_sleep_summary_last_score_and_bands():
    rows = [
        {"date": "2026-11-20", "total_minutes": 400, "deep_minutes": 60,
         "rem_minutes": 80, "score": 70},
        {"date": "2026-11-26", "total_minutes": 443, "deep_minutes": 70,
         "rem_minutes": 90, "score": 82},
    ]
    summary = sleep_summary(rows)
    assert summary["last_score"] == 82
    assert summary["last_score_band"] == "good"
    assert summary["avg_score_7d"] == 76
    assert summary["avg_score_band"] == "fair"


def test_sleep_summary_no_score_is_none():
    rows = [{"date": "2026-11-26", "total_minutes": 443,
             "deep_minutes": 70, "rem_minutes": 90, "score": None}]
    summary = sleep_summary(rows)
    assert summary["last_score"] is None
    assert summary["last_score_band"] is None
    assert summary["avg_score_7d"] is None
    assert summary["avg_score_band"] is None
    empty = sleep_summary([])
    assert empty["last_score"] is None
    assert empty["avg_score_band"] is None


# ---------------------------------------------------------------------------
# Sync
# ---------------------------------------------------------------------------

class SleepFakeClient(FakeMcpClient):
    """FakeMcpClient plus sleep nights (or a sleep failure)."""

    def __init__(self, activities, nights=None, sleep_error=None, **kw):
        super().__init__(activities, **kw)
        self.nights = list(nights or [])
        self.sleep_error = sleep_error
        self.sleep_calls = []

    def query_sleep_data(self, start_date=None, end_date=None):
        self.sleep_calls.append((start_date, end_date))
        if self.sleep_error:
            raise CorosMcpError(self.sleep_error)
        found = []
        for night in self.nights:
            day = (night.get("date") or "").replace("-", "")
            if day:
                if start_date and day < start_date:
                    continue
                if end_date and day > end_date:
                    continue
            found.append(dict(night))
        return found


def test_sync_pulls_sleep_nights(client):
    _register(client)
    user_id = _user_id(client)
    _save_connection(user_id)
    today = date.today()
    nights = [
        {"date": today.isoformat(), "total_minutes": 443, "deep_minutes": 70,
         "light_minutes": 240, "rem_minutes": 90, "awake_minutes": 15,
         "avg_hr": 48, "score": 82},
        {"date": (today - timedelta(days=1)).isoformat(),
         "total_minutes": 400, "deep_minutes": 60, "light_minutes": 220,
         "rem_minutes": 80, "awake_minutes": 10, "avg_hr": 49, "score": 78},
    ]
    fake = SleepFakeClient([], nights=nights)
    summary = sync_recent_activities(
        user_id, client_factory=lambda token: fake, today=today)
    assert summary["sleep_nights"] == 2
    assert summary["sleep_errors"] == []
    assert len(db.get_sleep_for_user(user_id)) == 2
    assert "2 nights of sleep" in sync_summary_text(summary)


def test_sync_sleep_failure_does_not_fail_activity_sync(client):
    _register(client)
    user_id = _user_id(client)
    _save_connection(user_id)
    today = date.today()
    fake = SleepFakeClient(
        [{"label_id": "123", "sport_type": 9807, "date": today.isoformat()}],
        sleep_error="sleep tool unavailable")
    summary = sync_recent_activities(
        user_id, client_factory=lambda token: fake, today=today)
    assert summary["imported"] == 1
    assert summary["sleep_nights"] == 0
    assert summary["sleep_errors"] == ["sleep tool unavailable"]
    assert "Sleep sync failed: sleep tool unavailable" in sync_summary_text(summary)
    # The activity sync still completed, so last-synced still advances.
    assert db.get_coros_connection(user_id)["last_synced_at"] is not None


def test_sync_without_sleep_method_still_works(client):
    _register(client)
    user_id = _user_id(client)
    _save_connection(user_id)
    fake = FakeMcpClient([])  # no query_sleep_data at all
    summary = sync_recent_activities(
        user_id, client_factory=lambda token: fake, today=date.today())
    assert summary["sleep_nights"] == 0
    assert summary["sleep_errors"] == []
    assert summary["errors"] == []


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------

def test_dashboard_sleep_card_shows_last_night(client):
    _register(client)
    user_id = _user_id(client)
    db.upsert_sleep(user_id, [
        {"date": "2026-11-25", "total_minutes": 400, "deep_minutes": 60,
         "light_minutes": 220, "rem_minutes": 80, "awake_minutes": 10,
         "avg_hr": 49, "score": 78},
        {"date": "2026-11-26", "total_minutes": 443, "deep_minutes": 70,
         "light_minutes": 240, "rem_minutes": 90, "awake_minutes": 15,
         "avg_hr": 48, "score": 82},
    ])
    r = client.get("/")
    assert r.status_code == 200
    assert "Sleep" in r.text
    assert "7h 23m" in r.text
    assert "Deep 1h 10m" in r.text
    assert "REM 1h 30m" in r.text
    assert "7h 02m" in r.text  # 7-day average over the 2 nights
    assert "2 nights" in r.text


def test_dashboard_sleep_empty_state(client):
    _register(client)
    r = client.get("/")
    assert r.status_code == 200
    assert "No sleep data yet" in r.text


def test_dashboard_sleep_does_not_change_load_numbers(client):
    _register(client)
    user_id = _user_id(client)
    db.insert_activity(
        "run-1.gpx",
        {"start_time": f"{date.today()}T08:00:00", "distance_km": 20.0,
         "duration_s": 7200.0, "elev_gain_m": 100.0},
        user_id,
    )
    before = client.get("/")
    assert "20.0 km" in before.text
    db.upsert_sleep(user_id, [
        {"date": date.today().isoformat(), "total_minutes": 443,
         "deep_minutes": 70, "light_minutes": 240, "rem_minutes": 90,
         "awake_minutes": 15, "avg_hr": 48, "score": 82},
    ])
    after = client.get("/")
    assert "20.0 km" in after.text  # load numbers identical
    assert "7h 23m" in after.text  # and the sleep card appears