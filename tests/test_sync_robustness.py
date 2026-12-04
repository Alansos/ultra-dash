"""Tests for the COROS sync robustness slice (Parts 1-2).

The window bug: _sync_window() takes only the date of last_synced_at
and adds one day, so any activity on the same calendar date as the
last clean sync - but after that sync's timestamp - is never in any
later window and is lost forever. Sleep nights are dated by wake-up
day (inside the window), so sleep kept working while the run vanished:
a sync reporting imported=0, skipped=0, failed=0, sleep_nights=1.

The fix: every sync also re-lists the last 7 days of activities (an
already-imported activity is skipped by filename with no FIT
download), and sleep/HRV always cover the last 7 days too, since a
night can be missing from the window when a sync ran before the data
was ready. No real COROS credentials anywhere: the sync runs against
a fake MCP client.
"""

from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.coros_mcp import CorosMcpError
from app.coros_sync import sync_recent_activities
from app.main import app
from test_coros_sync import (FakeMcpClient, _register, _save_connection,
                             _user_id)


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


class RobustFakeClient(FakeMcpClient):
    """FakeMcpClient plus sleep nights and HRV rows, filtered by the
    requested chunk exactly like the real server filters by date."""

    def __init__(self, activities, nights=None, hrv_rows=None, **kw):
        super().__init__(activities, **kw)
        self.nights = list(nights or [])
        self.hrv_rows = list(hrv_rows or [])
        self.sleep_calls = []
        self.hrv_calls = []

    def query_sleep_data(self, start_date=None, end_date=None):
        self.sleep_calls.append((start_date, end_date))
        return [dict(n) for n in self.nights
                if _in_range(n.get("date"), start_date, end_date)]

    def query_hrv_data(self, start_date=None, end_date=None):
        self.hrv_calls.append((start_date, end_date))
        return [dict(r) for r in self.hrv_rows
                if _in_range(r.get("date"), start_date, end_date)]


def _in_range(day, start_date, end_date):
    day = (day or "").replace("-", "")
    if day:
        if start_date and day < start_date:
            return False
        if end_date and day > end_date:
            return False
    return True


def _last_synced_dec_3_morning(user_id):
    """Pretend the last clean sync ran on Dec 3 in the morning, so the
    next sync's window starts Dec 4."""
    db.set_coros_last_synced(user_id, "2026-12-03T10:00:00+00:00")


# ---------------------------------------------------------------------------
# (a) Alan's report: window misses a run, next sync recovers it
# ---------------------------------------------------------------------------

def test_missed_run_recovered_by_seven_day_relist(client):
    _register(client)
    user_id = _user_id(client)
    _save_connection(user_id)
    run = {"label_id": "777", "sport_type": 100, "date": "2026-12-03"}
    # Sync 1 (Dec 3): the run has not reached COROS's cloud yet, so
    # the list is empty - a clean sync with nothing imported.
    first_fake = FakeMcpClient([])
    first = sync_recent_activities(
        user_id, client_factory=lambda t: first_fake, today=date(2026, 12, 3))
    assert first["imported"] == 0
    assert first["skipped"] == 0
    assert first["failed"] == 0
    assert first["errors"] == []
    # The run lands in COROS's cloud later on Dec 3, after the sync.
    _last_synced_dec_3_morning(user_id)
    # Sync 2 (Dec 4): the window is Dec 4 only, so it cannot see the
    # Dec 3 run - but the 7-day re-list (Nov 28 - Dec 4) can.
    second_fake = FakeMcpClient([run])
    second = sync_recent_activities(
        user_id, client_factory=lambda t: second_fake, today=date(2026, 12, 4))
    assert second["imported"] == 1
    assert second["failed"] == 0
    assert second["errors"] == []
    assert ("20261204", "20261204", 20) in second_fake.list_calls
    assert ("20261128", "20261204", 20) in second_fake.list_calls
    acts = db.get_all_activities()
    assert [a["filename"] for a in acts] == ["coros_777.fit"]


# ---------------------------------------------------------------------------
# (b) Sleep re-fetch picks up a night the window missed
# ---------------------------------------------------------------------------

def test_sleep_refetch_picks_up_night_before_window(client):
    _register(client)
    user_id = _user_id(client)
    _save_connection(user_id)
    _last_synced_dec_3_morning(user_id)
    nights = [
        {"date": "2026-12-01", "total_minutes": 443, "deep_minutes": 70,
         "light_minutes": 240, "rem_minutes": 90, "awake_minutes": 15,
         "avg_hr": 48, "score": 82},
        {"date": "2026-12-04", "total_minutes": 400, "deep_minutes": 60,
         "light_minutes": 220, "rem_minutes": 80, "awake_minutes": 10,
         "avg_hr": 49, "score": 78},
    ]
    fake = RobustFakeClient([], nights=nights)
    summary = sync_recent_activities(
        user_id, client_factory=lambda t: fake, today=date(2026, 12, 4))
    assert summary["sleep_nights"] == 2
    assert summary["sleep_errors"] == []
    # Sleep always covers the last 7 days, not the Dec-4-only window.
    assert fake.sleep_calls == [("20261128", "20261204")]
    stored = db.get_sleep_for_user(user_id)
    assert [n["date"] for n in stored] == ["2026-12-01", "2026-12-04"]


# ---------------------------------------------------------------------------
# (c) HRV re-fetch picks up a night the window missed
# ---------------------------------------------------------------------------

def test_hrv_refetch_picks_up_night_before_window(client):
    _register(client)
    user_id = _user_id(client)
    _save_connection(user_id)
    _last_synced_dec_3_morning(user_id)
    rows = [
        {"date": "2026-12-01", "hrv_ms": 55, "baseline_ms": 58,
         "range_low_ms": 45, "range_high_ms": 78,
         "evaluation": "Within normal range"},
        {"date": "2026-12-04", "hrv_ms": 62, "baseline_ms": 58,
         "range_low_ms": 45, "range_high_ms": 78,
         "evaluation": "Within normal range"},
    ]
    fake = RobustFakeClient([], hrv_rows=rows)
    summary = sync_recent_activities(
        user_id, client_factory=lambda t: fake, today=date(2026, 12, 4))
    assert summary["hrv_nights"] == 2
    assert summary["hrv_errors"] == []
    # HRV always covers the last 7 days, not the Dec-4-only window.
    assert fake.hrv_calls == [("20261128", "20261204")]
    stored = db.get_hrv_for_user(user_id)
    assert [r["date"] for r in stored] == ["2026-12-01", "2026-12-04"]


# ---------------------------------------------------------------------------
# (d) Re-listed already-imported activities cost no download
# ---------------------------------------------------------------------------

def test_relist_skips_imported_activity_without_download(client):
    _register(client)
    user_id = _user_id(client)
    _save_connection(user_id)
    run = {"label_id": "123", "sport_type": 100, "date": "2026-12-03"}
    first_fake = FakeMcpClient([run])
    first = sync_recent_activities(
        user_id, client_factory=lambda t: first_fake, today=date(2026, 12, 3))
    assert first["imported"] == 1
    assert first_fake.download_calls == [("123", 100)]
    _last_synced_dec_3_morning(user_id)
    # Next sync: the window is Dec 4 only, the 7-day re-list sees the
    # run again - but it is skipped by filename, no FIT download, so
    # the daily quota is not consumed.
    second_fake = FakeMcpClient([run])
    second = sync_recent_activities(
        user_id, client_factory=lambda t: second_fake, today=date(2026, 12, 4))
    assert second["imported"] == 0
    assert second["skipped"] == 1
    assert second["failed"] == 0
    assert second_fake.download_calls == []
    assert len(db.get_all_activities()) == 1


def test_sleep_hrv_failure_still_does_not_fail_activity_sync(client):
    # The 7-day sleep/HRV fetch fails the same way a window fetch did:
    # recorded, never fatal to the activity sync.
    _register(client)
    user_id = _user_id(client)
    _save_connection(user_id)
    fake = RobustFakeClient(
        [{"label_id": "123", "sport_type": 100, "date": "2026-12-04"}])
    fake.query_sleep_data = _failing_query("sleep tool unavailable")
    fake.query_hrv_data = _failing_query("HRV tool unavailable")
    summary = sync_recent_activities(
        user_id, client_factory=lambda t: fake, today=date(2026, 12, 4))
    assert summary["imported"] == 1
    assert summary["sleep_errors"] == ["sleep tool unavailable"]
    assert summary["hrv_errors"] == ["HRV tool unavailable"]
    assert summary["errors"] == []


def _failing_query(message):
    def _query(start_date=None, end_date=None):
        raise CorosMcpError(message)
    return _query
