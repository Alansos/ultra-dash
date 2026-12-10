"""Tests for the real querySleepHrv text layout.

The sample below is verbatim from Alan's live Fly log, 2026-12-10
(the MCP {"content": [{"type": "text", "text": ...}]} wrapper is
stripped by _text_blocks; the raw text is what parse_hrv_data sees).
The old parser expected bare date lines and found 0 rows on this
layout: real date lines end with a colon, the status rides on the
"HRV Avg" line after an em dash, and a "Sleep HRV Time Series"
section follows with per-reading lines for the same dates.

The time-series tail is abbreviated from the live log (the log line
was truncated at 1500 chars mid-reading): the 2026-12-04 readings
are verbatim, and the 2026-12-10 block is a stand-in for a date that
only appears in the time series - it must never become a row.

Em dashes are \u2014 escapes so this file stays pure ASCII.
"""

import logging
from datetime import date

import httpx
import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.coros_mcp import CorosMcpClient, parse_hrv_data
from app.coros_sync import sync_recent_activities, sync_summary_text
from app.main import app
from test_coros_sync import FakeMcpClient, _register, _save_connection, _user_id


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


REAL_HRV_TEXT = (
    "Sleep HRV \u2014 2026-12-04 to 2026-12-10\n"
    "========================\n"
    "Note: dates are wake-up days (each value comes from the night "
    "that ended that morning).\n"
    "\n"
    "HRV Assessment \u2014 Last 7 days\n"
    "========================\n"
    "\n"
    "2026-12-09:\n"
    "  HRV Avg: 64 ms \u2014 Normal\n"
    "  Normal Range: 50 - 70 ms\n"
    "  Baseline: 60 ms\n"
    "2026-12-08:\n"
    "  HRV Avg: 51 ms \u2014 Normal\n"
    "  Normal Range: 51 - 69 ms\n"
    "  Baseline: 60 ms\n"
    "2026-12-07:\n"
    "  HRV Avg: 78 ms \u2014 Above normal\n"
    "  Normal Range: 51 - 69 ms\n"
    "  Baseline: 60 ms\n"
    "2026-12-06:\n"
    "  HRV Avg: 48 ms \u2014 Below normal\n"
    "  Normal Range: 51 - 69 ms\n"
    "  Baseline: 60 ms\n"
    "2026-12-05:\n"
    "  HRV Avg: 66 ms \u2014 Normal\n"
    "  Normal Range: 51 - 69 ms\n"
    "  Baseline: 60 ms\n"
    "2026-12-04:\n"
    "  HRV Avg: 44 ms \u2014 Below normal\n"
    "  Normal Range: 51 - 69 ms\n"
    "  Baseline: 60 ms\n"
    "\n"
    "Sleep HRV Time Series \u2014 Last 7 days\n"
    "========================\n"
    "\n"
    "2026-12-04:\n"
    "  timestamp=1796369090, timezone=-24, hrv=21 ms, status=4, "
    "confidence=100000\n"
    "  timestamp=1796370890, timezone=-24, hrv=25 ms, status=4, "
    "confidence=100000\n"
    "2026-12-10:\n"
    "  timestamp=1796455490, timezone=-24, hrv=30 ms, status=4, "
    "confidence=100000\n"
)


def _real_result():
    """The real COROS text in its MCP content wrapper."""
    return {"content": [{"type": "text", "text": REAL_HRV_TEXT}]}


EXPECTED_ROWS = [
    {"date": "2026-12-04", "hrv_ms": 44, "baseline_ms": 60,
     "range_low_ms": 51, "range_high_ms": 69,
     "evaluation": "Below normal"},
    {"date": "2026-12-05", "hrv_ms": 66, "baseline_ms": 60,
     "range_low_ms": 51, "range_high_ms": 69,
     "evaluation": "Normal"},
    {"date": "2026-12-06", "hrv_ms": 48, "baseline_ms": 60,
     "range_low_ms": 51, "range_high_ms": 69,
     "evaluation": "Below normal"},
    {"date": "2026-12-07", "hrv_ms": 78, "baseline_ms": 60,
     "range_low_ms": 51, "range_high_ms": 69,
     "evaluation": "Above normal"},
    {"date": "2026-12-08", "hrv_ms": 51, "baseline_ms": 60,
     "range_low_ms": 51, "range_high_ms": 69,
     "evaluation": "Normal"},
    {"date": "2026-12-09", "hrv_ms": 64, "baseline_ms": 60,
     "range_low_ms": 50, "range_high_ms": 70,
     "evaluation": "Normal"},
]


# ---------------------------------------------------------------------------
# Parser: the real layout
# ---------------------------------------------------------------------------

def test_parse_real_coros_text_all_six_nights():
    # The exact case that returned 0 rows before the fix.
    rows = parse_hrv_data(_real_result())
    assert rows == EXPECTED_ROWS  # oldest first, all fields exact


def test_parse_real_coros_text_ignores_time_series():
    rows = parse_hrv_data(_real_result())
    by_date = {r["date"]: r for r in rows}
    # The per-reading values must not overwrite the nightly averages.
    assert by_date["2026-12-04"]["hrv_ms"] == 44  # not 21 or 25
    assert by_date["2026-12-05"]["hrv_ms"] == 66
    # A date that only appears in the time series is not a night.
    assert "2026-12-10" not in by_date
    assert len(rows) == 6


def test_parse_old_bare_date_format_does_not_crash():
    # Regression: the pre-fix guessed format (bare dates, "Average
    # HRV: 62 ms", "Evaluation: ...") still parses, unchanged.
    rows = parse_hrv_data({"content": [{"type": "text", "text":
        "Sleep HRV\n"
        "\n"
        "2026-11-26\n"
        "Average HRV: 62 ms\n"
        "Normal Range: 45-78 ms\n"
        "Evaluation: Within normal range\n"
        "\n"
        "2026-11-25\n"
        "Average HRV: 55 ms\n"
        "Baseline: 58 ms\n"}]})
    assert len(rows) == 2
    assert rows[0]["date"] == "2026-11-25"
    assert rows[0]["hrv_ms"] == 55
    assert rows[0]["baseline_ms"] == 58
    assert rows[1]["hrv_ms"] == 62
    assert rows[1]["range_low_ms"] == 45
    assert rows[1]["range_high_ms"] == 78
    assert rows[1]["evaluation"] == "Within normal range"


# ---------------------------------------------------------------------------
# query_hrv_data: no diagnostic anymore
# ---------------------------------------------------------------------------

def _client_with_result(result):
    """A real CorosMcpClient whose call_tool returns one canned result."""
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, json={}))
    mcp = CorosMcpClient("fake-token",
                         http_client=httpx.Client(transport=transport))
    mcp.call_tool = lambda name, args: result
    return mcp


def test_query_hrv_data_returns_rows_and_no_diagnostic(caplog):
    mcp = _client_with_result(_real_result())
    with caplog.at_level(logging.WARNING, logger="app.coros_mcp"):
        rows = mcp.query_hrv_data(start_date="20261204",
                                  end_date="20261210")
    assert rows == EXPECTED_ROWS
    assert not hasattr(mcp, "hrv_debug_note")
    assert [r for r in caplog.records
            if "TEMPORARY HRV diagnostic" in r.message] == []


# ---------------------------------------------------------------------------
# Sync: the real text flows through to storage and the summary
# ---------------------------------------------------------------------------

class RealHrvFakeClient(FakeMcpClient):
    """FakeMcpClient whose HRV comes from parsing the real COROS
    text, the way the real CorosMcpClient does."""

    def query_hrv_data(self, start_date=None, end_date=None):
        rows = parse_hrv_data(_real_result())
        out = []
        for row in rows:
            day = row["date"].replace("-", "")
            if start_date and day < start_date:
                continue
            if end_date and day > end_date:
                continue
            out.append(dict(row))
        return out


def test_sync_stores_real_hrv_nights_no_debug_line(client):
    _register(client)
    user_id = _user_id(client)
    _save_connection(user_id)
    fake = RealHrvFakeClient([])
    summary = sync_recent_activities(
        user_id, client_factory=lambda token: fake,
        today=date(2026, 12, 10))
    assert summary["hrv_nights"] == 6
    assert "hrv_debug" not in summary
    assert "HRV for 6 nights" in sync_summary_text(summary)
    assert "HRV debug" not in sync_summary_text(summary)
    stored = db.get_hrv_for_user(user_id)
    assert [r["date"] for r in stored] == [
        "2026-12-04", "2026-12-05", "2026-12-06",
        "2026-12-07", "2026-12-08", "2026-12-09"]
    assert stored[0]["hrv_ms"] == 44
    assert stored[0]["evaluation"] == "Below normal"
    assert stored[-1]["hrv_ms"] == 64
    assert stored[-1]["range_low_ms"] == 50
