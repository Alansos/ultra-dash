"""Tests for slice 4 (HRV trend).

HRV data source, verified Dec 2026: COROS's official MCP tool
`querySleepHrv` (Tool Guide, github.com/coroslab/COROS-MCP,
docs/en/tools.md) returns daily average HRV in ms, the normal range,
and COROS's evaluation. It is the only source: the FIT files COROS
serves contain no hrv messages (verified on every FIT file in
data/uploads), and no HRV field exists in any other COROS payload
this app reads. The Tool Guide publishes no result shape for
querySleepHrv, so the parser is defensive like parse_sleep_data -
structuredContent, JSON text, then a line-based text summary - and
a miss shows up as an empty list, never a fabricated number. No
real COROS credentials anywhere: the sync runs against a fake MCP
client.
"""

from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.coros_mcp import CorosMcpError, parse_hrv_data
from app.coros_sync import sync_recent_activities, sync_summary_text
from app.main import app
from app.metrics import hrv_trend
from test_coros_sync import FakeMcpClient, _register, _save_connection, _user_id


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _structured_result(rows):
    return {"content": [], "structuredContent": {"records": rows}}


def _text_result(text):
    return {"content": [{"type": "text", "text": text}]}


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

def test_parse_hrv_structured_list():
    rows = parse_hrv_data(_structured_result([
        {"date": "2026-11-26", "avgHrv": 62, "baseline": 58,
         "normalRange": {"low": 45, "high": 78},
         "evaluation": "Within normal range"},
        {"date": "2026-11-25", "avgHrv": 55, "baselineHrv": 58,
         "rangeLow": 44, "rangeHigh": 76, "assessment": "Normal"},
    ]))
    assert len(rows) == 2
    assert rows[0]["date"] == "2026-11-25"  # oldest first
    assert rows[1]["hrv_ms"] == 62
    assert rows[1]["baseline_ms"] == 58
    assert rows[1]["range_low_ms"] == 45
    assert rows[1]["range_high_ms"] == 78
    assert rows[1]["evaluation"] == "Within normal range"
    assert rows[0]["range_low_ms"] == 44
    assert rows[0]["evaluation"] == "Normal"


def test_parse_hrv_single_dict():
    rows = parse_hrv_data({"content": [],
                           "structuredContent": {"date": "2026-11-26",
                                                 "hrv": 60}})
    assert len(rows) == 1
    assert rows[0] == {"date": "2026-11-26", "hrv_ms": 60,
                       "baseline_ms": None, "range_low_ms": None,
                       "range_high_ms": None, "evaluation": None}


def test_parse_hrv_range_string():
    rows = parse_hrv_data(_structured_result([
        {"date": "2026-11-26", "hrvMs": 61, "normalRange": "45-78 ms"},
    ]))
    assert rows[0]["range_low_ms"] == 45
    assert rows[0]["range_high_ms"] == 78


def test_parse_hrv_json_text():
    rows = parse_hrv_data(_text_result(
        '{"records": [{"date": "2026-11-26", "avgHrv": 63}]}'))
    assert len(rows) == 1
    assert rows[0]["hrv_ms"] == 63


def test_parse_hrv_text_summary():
    rows = parse_hrv_data(_text_result(
        "Sleep HRV\n"
        "\n"
        "2026-11-26\n"
        "Average HRV: 62 ms\n"
        "Normal Range: 45-78 ms\n"
        "Evaluation: Within normal range\n"
        "\n"
        "2026-11-25\n"
        "Average HRV: 55 ms\n"
        "Baseline: 58 ms\n"))
    assert len(rows) == 2
    assert rows[0]["date"] == "2026-11-25"
    assert rows[0]["hrv_ms"] == 55
    assert rows[0]["baseline_ms"] == 58
    assert rows[1]["hrv_ms"] == 62
    assert rows[1]["range_low_ms"] == 45
    assert rows[1]["range_high_ms"] == 78
    assert rows[1]["evaluation"] == "Within normal range"


def test_parse_hrv_empty_and_unusable():
    assert parse_hrv_data({"content": []}) == []
    assert parse_hrv_data(_text_result("no HRV here")) == []
    # A date with no reading is not a row: no fabricated numbers.
    assert parse_hrv_data(_text_result("2026-11-26\nEvaluation: Normal")) == []


def test_parse_hrv_dedupes_by_date_first_wins():
    rows = parse_hrv_data(_structured_result([
        {"date": "2026-11-26", "avgHrv": 62},
        {"date": "2026-11-26", "avgHrv": 70},
    ]))
    assert len(rows) == 1
    assert rows[0]["hrv_ms"] == 62


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------

def test_upsert_hrv_dedupes_by_date(client):
    _register(client)
    user_id = _user_id(client)
    db.upsert_hrv(user_id, [
        {"date": "2026-11-26", "hrv_ms": 62, "baseline_ms": 58,
         "range_low_ms": 45, "range_high_ms": 78,
         "evaluation": "Within normal range"},
    ])
    db.upsert_hrv(user_id, [
        {"date": "2026-11-26", "hrv_ms": 64, "baseline_ms": 58,
         "range_low_ms": 45, "range_high_ms": 78,
         "evaluation": "Within normal range"},
    ])
    rows = db.get_hrv_for_user(user_id)
    assert len(rows) == 1
    assert rows[0]["hrv_ms"] == 64  # replaced, not duplicated


def test_get_hrv_for_user_oldest_first(client):
    _register(client)
    user_id = _user_id(client)
    db.upsert_hrv(user_id, [
        {"date": "2026-11-26", "hrv_ms": 62},
        {"date": "2026-11-24", "hrv_ms": 55},
        {"date": "2026-11-25", "hrv_ms": 58},
    ])
    rows = db.get_hrv_for_user(user_id)
    assert [r["date"] for r in rows] == ["2026-11-24", "2026-11-25",
                                         "2026-11-26"]
    assert db.get_hrv_for_user(user_id, days=2)[0]["date"] == "2026-11-25"


# ---------------------------------------------------------------------------
# Trend computation
# ---------------------------------------------------------------------------

def _rows(values, start="2026-11-01", baseline=58):
    out = []
    day = date.fromisoformat(start)
    for i, value in enumerate(values):
        out.append({"date": (day + timedelta(days=i)).isoformat(),
                    "hrv_ms": value, "baseline_ms": baseline,
                    "range_low_ms": 45, "range_high_ms": 78,
                    "evaluation": "Within normal range"})
    return out


def test_hrv_trend_no_data():
    trend = hrv_trend([])
    assert trend["has_data"] is False
    assert trend["last_ms"] is None
    assert trend["avg_7d"] is None
    assert trend["avg_30d"] is None
    assert trend["direction"] is None
    assert trend["series_7d"] == []
    assert trend["series_30d"] == []


def test_hrv_trend_averages_and_baseline():
    trend = hrv_trend(_rows([55, 57, 59, 61, 63, 65, 67]))
    assert trend["has_data"] is True
    assert trend["last_ms"] == 67
    assert trend["last_date"] == "2026-11-07"
    assert trend["avg_7d"] == 61
    assert trend["avg_30d"] == 61
    assert trend["nights_7d"] == 7
    assert trend["nights_30d"] == 7
    assert trend["baseline_ms"] == 58
    assert trend["vs_baseline_pct"] == 16  # (67-58)/58
    assert trend["evaluation"] == "Within normal range"
    assert len(trend["series_7d"]) == 7
    assert trend["series_7d"][0] == {"date": "2026-11-01", "hrv_ms": 55}


def test_hrv_trend_averages_skip_missing_nights():
    # A missing night is a gap, not a zero: 3 reported nights average 60.
    trend = hrv_trend(_rows([58, 60, 62]))
    assert trend["avg_7d"] == 60
    assert trend["nights_7d"] == 3


def test_hrv_trend_direction_up_down_flat():
    up = hrv_trend(_rows([50] * 23 + [60] * 7))
    assert up["direction"] == "up"  # 7d avg 60 vs 30d avg ~52
    down = hrv_trend(_rows([60] * 23 + [50] * 7))
    assert down["direction"] == "down"
    flat = hrv_trend(_rows([58] * 10))
    assert flat["direction"] == "flat"


def test_hrv_trend_single_night_has_no_direction():
    trend = hrv_trend(_rows([62]))
    assert trend["has_data"] is True
    assert trend["direction"] is None
    assert trend["avg_7d"] == 62
    assert trend["avg_30d"] == 62


def test_hrv_trend_ignores_rows_without_a_reading():
    rows = _rows([60, 62])
    rows.append({"date": "2026-11-03", "hrv_ms": None,
                 "baseline_ms": None, "range_low_ms": None,
                 "range_high_ms": None, "evaluation": None})
    trend = hrv_trend(rows)
    assert trend["nights_7d"] == 2
    assert trend["avg_7d"] == 61


# ---------------------------------------------------------------------------
# Sync
# ---------------------------------------------------------------------------

class HrvFakeClient(FakeMcpClient):
    """FakeMcpClient plus HRV nights (or an HRV failure)."""

    def __init__(self, activities, hrv_rows=None, hrv_error=None, **kw):
        super().__init__(activities, **kw)
        self.hrv_rows = list(hrv_rows or [])
        self.hrv_error = hrv_error
        self.hrv_calls = []

    def query_hrv_data(self, start_date=None, end_date=None):
        self.hrv_calls.append((start_date, end_date))
        if self.hrv_error:
            raise CorosMcpError(self.hrv_error)
        found = []
        for row in self.hrv_rows:
            day = (row.get("date") or "").replace("-", "")
            if day:
                if start_date and day < start_date:
                    continue
                if end_date and day > end_date:
                    continue
            found.append(dict(row))
        return found


def test_sync_pulls_hrv_nights(client):
    _register(client)
    user_id = _user_id(client)
    _save_connection(user_id)
    today = date.today()
    rows = [
        {"date": today.isoformat(), "hrv_ms": 62, "baseline_ms": 58,
         "range_low_ms": 45, "range_high_ms": 78,
         "evaluation": "Within normal range"},
        {"date": (today - timedelta(days=1)).isoformat(), "hrv_ms": 55,
         "baseline_ms": 58, "range_low_ms": 45, "range_high_ms": 78,
         "evaluation": "Within normal range"},
    ]
    fake = HrvFakeClient([], hrv_rows=rows)
    summary = sync_recent_activities(
        user_id, client_factory=lambda token: fake, today=today)
    assert summary["hrv_nights"] == 2
    assert summary["hrv_errors"] == []
    assert len(db.get_hrv_for_user(user_id)) == 2
    assert "HRV for 2 nights" in sync_summary_text(summary)
    # querySleepHrv caps at 7 days per call: the sync chunks like sleep.
    assert fake.hrv_calls[0][1] >= fake.hrv_calls[0][0]
    assert all(len(c[0]) == 8 and len(c[1]) == 8 for c in fake.hrv_calls)


def test_sync_hrv_failure_does_not_fail_activity_sync(client):
    _register(client)
    user_id = _user_id(client)
    _save_connection(user_id)
    today = date.today()
    fake = HrvFakeClient(
        [{"label_id": "123", "sport_type": 9807, "date": today.isoformat()}],
        hrv_error="HRV tool unavailable")
    summary = sync_recent_activities(
        user_id, client_factory=lambda token: fake, today=today)
    assert summary["imported"] == 1
    assert summary["hrv_nights"] == 0
    assert summary["hrv_errors"] == ["HRV tool unavailable"]
    assert "HRV sync failed: HRV tool unavailable" in sync_summary_text(summary)
    # The activity sync still completed, so last-synced still advances.
    assert db.get_coros_connection(user_id)["last_synced_at"] is not None


def test_sync_without_hrv_method_still_works(client):
    _register(client)
    user_id = _user_id(client)
    _save_connection(user_id)
    fake = FakeMcpClient([])  # no query_hrv_data at all
    summary = sync_recent_activities(
        user_id, client_factory=lambda token: fake, today=date.today())
    assert summary["hrv_nights"] == 0
    assert summary["hrv_errors"] == []
    assert summary["errors"] == []


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------

def test_dashboard_hrv_card_shows_last_night(client):
    _register(client)
    user_id = _user_id(client)
    db.upsert_hrv(user_id, [
        {"date": "2026-11-25", "hrv_ms": 55, "baseline_ms": 58,
         "range_low_ms": 45, "range_high_ms": 78,
         "evaluation": "Within normal range"},
        {"date": "2026-11-26", "hrv_ms": 62, "baseline_ms": 58,
         "range_low_ms": 45, "range_high_ms": 78,
         "evaluation": "Within normal range"},
    ])
    r = client.get("/")
    assert r.status_code == 200
    assert "HRV trend" in r.text
    assert "62" in r.text
    assert "Within normal range" in r.text
    assert "7-day average: 58 ms" in r.text  # (55+62)/2 = 58.5 -> 58
    assert "30-day average: 58 ms" in r.text
    assert "2 nights" in r.text
    assert "7 days" in r.text
    assert "30 days" in r.text


def test_dashboard_hrv_empty_state(client):
    _register(client)
    r = client.get("/")
    assert r.status_code == 200
    assert "No HRV data yet" in r.text


def test_dashboard_hrv_does_not_change_load_numbers(client):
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
    db.upsert_hrv(user_id, [
        {"date": date.today().isoformat(), "hrv_ms": 62, "baseline_ms": 58,
         "range_low_ms": 45, "range_high_ms": 78,
         "evaluation": "Within normal range"},
    ])
    after = client.get("/")
    assert "20.0 km" in after.text  # load numbers identical
    assert "62" in after.text  # and the HRV card appears
