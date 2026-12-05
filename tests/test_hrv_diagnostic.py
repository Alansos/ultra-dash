"""Tests for the TEMPORARY HRV diagnostic (remove with the diagnostic).

Background: COROS sync shows no HRV even though the COROS app shows
HRV data, and the HRV parser was built on guessed field names because
COROS publishes no result shape for querySleepHrv. This slice only
CAPTURES the raw shape - it does not change the parser: when a
querySleepHrv result is non-empty but parse_hrv_data finds zero
rows, query_hrv_data logs the raw result (truncated to 1500 chars)
and stashes a one-line shape note on the client, which _sync_hrv
puts in the sync summary so Alan reads it after tapping SYNC NOW.
"""

import logging
from datetime import date

import httpx
import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.coros_mcp import CorosMcpClient
from app.coros_sync import sync_recent_activities, sync_summary_text
from app.main import app
from test_coros_sync import _register, _save_connection, _user_id
from test_hrv_trend import HrvFakeClient


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _client_with_result(result):
    """A real CorosMcpClient whose call_tool returns one canned result."""
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, json={}))
    mcp = CorosMcpClient("fake-token",
                         http_client=httpx.Client(transport=transport))
    mcp.call_tool = lambda name, args: result
    return mcp


def _diagnostic_records(caplog):
    return [r for r in caplog.records
            if "TEMPORARY HRV diagnostic" in r.message]


# ---------------------------------------------------------------------------
# query_hrv_data: logging
# ---------------------------------------------------------------------------

def test_logs_raw_when_result_nonempty_but_parse_finds_nothing(caplog):
    # A realistic miss: a record whose HRV value sits under a key the
    # parser does not guess (avgHrvMs), so parse_hrv_data returns [].
    result = {"content": [],
              "structuredContent": {"records": [
                  {"date": "2026-12-05", "avgHrvMs": 66,
                   "baselineHrvMs": 58}]}}
    mcp = _client_with_result(result)
    with caplog.at_level(logging.WARNING, logger="app.coros_mcp"):
        rows = mcp.query_hrv_data(start_date="20261201",
                                  end_date="20261205")
    assert rows == []
    assert mcp.hrv_debug_note is not None
    assert "structuredContent dict" in mcp.hrv_debug_note
    assert "avgHrvMs" in mcp.hrv_debug_note  # first record keys
    records = _diagnostic_records(caplog)
    assert len(records) == 1
    assert "avgHrvMs" in records[0].message  # raw result in the log
    assert "66" in records[0].message


def test_logs_text_shape_when_text_result_parses_to_nothing(caplog):
    # Text with no date block: the line-based parser finds no rows.
    result = {"content": [{"type": "text",
                           "text": "HRV summary\nAverage: 66 ms"}]}
    mcp = _client_with_result(result)
    with caplog.at_level(logging.WARNING, logger="app.coros_mcp"):
        rows = mcp.query_hrv_data(start_date="20261201",
                                  end_date="20261205")
    assert rows == []
    assert mcp.hrv_debug_note.startswith("text, first 200 chars:")
    assert "HRV summary" in mcp.hrv_debug_note
    assert len(_diagnostic_records(caplog)) == 1


def test_logged_raw_result_is_truncated(caplog):
    marker = "TAILMARKER-UNIQUE-12345"
    long_text = "x" * 3000 + marker
    result = {"content": [{"type": "text", "text": long_text}]}
    mcp = _client_with_result(result)
    with caplog.at_level(logging.WARNING, logger="app.coros_mcp"):
        assert mcp.query_hrv_data(start_date="20261201",
                                  end_date="20261205") == []
    records = _diagnostic_records(caplog)
    assert len(records) == 1
    assert marker not in records[0].message  # past the 1500-char cut
    assert "x" * 100 in records[0].message  # the head is there


def test_no_log_when_parse_succeeds(caplog):
    result = {"content": [],
              "structuredContent": {"records": [
                  {"date": "2026-12-05", "avgHrv": 66}]}}
    mcp = _client_with_result(result)
    with caplog.at_level(logging.WARNING, logger="app.coros_mcp"):
        rows = mcp.query_hrv_data(start_date="20261201",
                                  end_date="20261205")
    assert len(rows) == 1
    assert rows[0]["hrv_ms"] == 66
    assert mcp.hrv_debug_note is None
    assert _diagnostic_records(caplog) == []


def test_no_log_when_result_is_empty(caplog):
    mcp = _client_with_result({"content": []})
    with caplog.at_level(logging.WARNING, logger="app.coros_mcp"):
        assert mcp.query_hrv_data(start_date="20261201",
                                  end_date="20261205") == []
    assert mcp.hrv_debug_note is None
    assert _diagnostic_records(caplog) == []

    mcp = _client_with_result({})
    with caplog.at_level(logging.WARNING, logger="app.coros_mcp"):
        assert mcp.query_hrv_data(start_date="20261201",
                                  end_date="20261205") == []
    assert mcp.hrv_debug_note is None
    assert _diagnostic_records(caplog) == []


def test_note_clears_when_a_later_call_parses(caplog):
    mcp = _client_with_result(
        {"content": [],
         "structuredContent": {"records": [
             {"date": "2026-12-05", "avgHrvMs": 66}]}})
    with caplog.at_level(logging.WARNING, logger="app.coros_mcp"):
        assert mcp.query_hrv_data(start_date="20261201",
                                  end_date="20261205") == []
    assert mcp.hrv_debug_note is not None
    mcp.call_tool = lambda name, args: {
        "content": [],
        "structuredContent": {"records": [
            {"date": "2026-12-05", "avgHrv": 66}]}}
    with caplog.at_level(logging.WARNING, logger="app.coros_mcp"):
        rows = mcp.query_hrv_data(start_date="20261201",
                                  end_date="20261205")
    assert len(rows) == 1
    assert mcp.hrv_debug_note is None  # no stale note left behind


# ---------------------------------------------------------------------------
# Sync summary: the shape note
# ---------------------------------------------------------------------------

class DebugHrvFakeClient(HrvFakeClient):
    """HrvFakeClient plus a canned hrv_debug_note, as query_hrv_data
    sets it when the fetch returns data the parser cannot read."""

    def __init__(self, activities, hrv_rows=None, debug_note=None, **kw):
        super().__init__(activities, hrv_rows=hrv_rows, **kw)
        self.hrv_debug_note = debug_note


def test_sync_summary_carries_debug_note_only_when_no_rows(client):
    _register(client)
    user_id = _user_id(client)
    _save_connection(user_id)
    today = date.today()
    note = ("structuredContent dict, keys: records; "
            "first record keys: avgHrvMs, date")
    fake = DebugHrvFakeClient([], hrv_rows=[], debug_note=note)
    summary = sync_recent_activities(
        user_id, client_factory=lambda token: fake, today=today)
    assert summary["hrv_nights"] == 0
    assert summary["hrv_debug"] == note
    assert "HRV debug: " + note in sync_summary_text(summary)


def test_sync_summary_debug_note_shows_when_nothing_new(client):
    # The exact case Alan hits: no new runs, no HRV rows. The note
    # must survive the "nothing new" early return in sync_summary_text.
    _register(client)
    user_id = _user_id(client)
    _save_connection(user_id)
    fake = DebugHrvFakeClient(
        [], hrv_rows=[],
        debug_note="text, first 200 chars: HRV summary")
    summary = sync_recent_activities(
        user_id, client_factory=lambda token: fake, today=date.today())
    assert summary["imported"] == 0
    assert "HRV debug: text, first 200 chars: HRV summary" in \
        sync_summary_text(summary)


def test_sync_summary_has_no_debug_note_when_rows_exist(client):
    # Rows take precedence over a stale note: the note only ever
    # describes the no-rows case.
    _register(client)
    user_id = _user_id(client)
    _save_connection(user_id)
    today = date.today()
    fake = DebugHrvFakeClient(
        [], hrv_rows=[{"date": today.isoformat(), "hrv_ms": 62}],
        debug_note="structuredContent dict, keys: records")
    summary = sync_recent_activities(
        user_id, client_factory=lambda token: fake, today=today)
    assert summary["hrv_nights"] == 1
    assert "hrv_debug" not in summary
    assert "HRV debug" not in sync_summary_text(summary)
    assert "HRV for 1 night" in sync_summary_text(summary)


def test_sync_summary_unchanged_without_debug_note(client):
    _register(client)
    user_id = _user_id(client)
    _save_connection(user_id)
    fake = HrvFakeClient([])  # no hrv_debug_note attribute at all
    summary = sync_recent_activities(
        user_id, client_factory=lambda token: fake, today=date.today())
    assert "hrv_debug" not in summary
    assert "HRV debug" not in sync_summary_text(summary)
