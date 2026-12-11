"""Tests for slice 36: share-image fixes.

Uploads live on the Fly volume (repo data/uploads, beside the DB)
instead of the ephemeral repo-root uploads/ dir, and a one-time
backfill re-downloads FIT files for DB activities whose file is
missing, without ever touching the DB rows.
"""

from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.db as db
import app.main as main_module
import app.coros_sync as coros_sync_module
from app.coros_mcp import CorosMcpError
from app.coros_sync import CorosSyncError, backfill_missing_uploads
from app.main import app
from test_coros_sync import FakeMcpClient, FIT_BYTES, _save_connection
from test_share_image import _register, _seed_run


@pytest.fixture
def client(tmp_path, monkeypatch):
    """Point the app at a throwaway SQLite file and start fresh, with
    uploads going to a throwaway dir too (both UPLOAD_DIRs: main's
    and coros_sync's are separate module attributes)."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    monkeypatch.setattr(main_module, "UPLOAD_DIR", uploads)
    monkeypatch.setattr(coros_sync_module, "UPLOAD_DIR", uploads)
    return TestClient(app)


def test_upload_dir_lives_on_the_volume():
    """Both UPLOAD_DIR definitions sit under the repo's data/ dir,
    beside the DB file - the dir the Fly volume mounts. (Checked
    against the module file paths, not the mutable db.DB_PATH.)"""
    repo_root = Path(main_module.__file__).resolve().parent.parent
    assert main_module.UPLOAD_DIR == repo_root / "data" / "uploads"
    assert coros_sync_module.UPLOAD_DIR == repo_root / "data" / "uploads"


def test_missing_coros_file_restored_without_duplicate_row(client):
    user = _register(client)
    _save_connection(user["id"])
    _seed_run(client, user["id"], "coros_123.fit", long_run=False)
    dest = db.upload_path(coros_sync_module.UPLOAD_DIR, user["id"], "coros_123.fit")
    dest.unlink()
    assert not dest.exists()
    fake = FakeMcpClient([{"label_id": "123", "sport_type": 100,
                           "date": "2026-09-27"}])
    summary = backfill_missing_uploads(
        user["id"], client_factory=lambda token: fake)
    assert summary["restored"] == 1
    assert summary["failed"] == 0
    # The download carried the sport type from the list call: COROS
    # requires sportType alongside labelId.
    assert fake.download_calls == [("123", 100)]
    assert dest.exists()
    rows = [a for a in db.get_activities_for_user(user["id"])
            if a["filename"] == "coros_123.fit"]
    assert len(rows) == 1


def test_present_file_skipped(client):
    user = _register(client)
    _save_connection(user["id"])
    _seed_run(client, user["id"], "coros_123.fit", long_run=False)
    fake = FakeMcpClient([])
    summary = backfill_missing_uploads(
        user["id"], client_factory=lambda token: fake)
    assert summary["restored"] == 0
    assert summary["skipped"] == 1
    # Nothing missing, so no COROS call at all - not even a list.
    assert fake.list_calls == []
    assert fake.download_calls == []


def test_limit_error_stops_run_and_reports_limit_reached(client):
    user = _register(client)
    _save_connection(user["id"])
    _seed_run(client, user["id"], "coros_111.fit", long_run=False)
    _seed_run(client, user["id"], "coros_222.fit", long_run=False)
    db.upload_path(coros_sync_module.UPLOAD_DIR, user["id"], "coros_111.fit").unlink()
    fake = FakeMcpClient(
        [{"label_id": "111", "sport_type": 100, "date": "2026-09-27"}],
        limit_labels={"111"})
    summary = backfill_missing_uploads(
        user["id"], client_factory=lambda token: fake)
    assert summary["limit_reached"] is True
    assert summary["restored"] == 0
    assert summary["failed"] == 1
    # The cap error stops the run: only the capped label was tried.
    # (The present file may or may not be visited first - both rows
    # share a start_time - so the test asserts nothing about it.)
    assert fake.download_calls == [("111", 100)]


def test_gpx_filename_skipped(client):
    user = _register(client)
    _save_connection(user["id"])
    _seed_run(client, user["id"], "short.gpx", long_run=False)
    db.upload_path(coros_sync_module.UPLOAD_DIR, user["id"], "short.gpx").unlink()
    fake = FakeMcpClient([])
    summary = backfill_missing_uploads(
        user["id"], client_factory=lambda token: fake)
    assert summary["skipped"] == 1
    assert summary["restored"] == 0
    # A manual upload is skipped before any COROS call is made.
    assert fake.list_calls == []
    assert fake.download_calls == []


def test_url_download_path(client):
    user = _register(client)
    _save_connection(user["id"])
    _seed_run(client, user["id"], "coros_123.fit", long_run=False)
    db.upload_path(coros_sync_module.UPLOAD_DIR, user["id"], "coros_123.fit").unlink()
    fake = FakeMcpClient(
        [{"label_id": "123", "sport_type": 100, "date": "2026-09-27"}],
        downloads={"123": {"data": None,
                           "url": "https://example.invalid/f.fit"}},
        urls={"https://example.invalid/f.fit": FIT_BYTES})
    summary = backfill_missing_uploads(
        user["id"], client_factory=lambda token: fake)
    assert summary["restored"] == 1
    assert db.upload_path(coros_sync_module.UPLOAD_DIR, user["id"], "coros_123.fit").exists()


def test_unlisted_activity_fails_without_download(client):
    """COROS no longer lists the missing activity: it counts as
    failed, names the label, and no download is attempted - the
    backfill never guesses a sport type."""
    user = _register(client)
    _save_connection(user["id"])
    _seed_run(client, user["id"], "coros_999.fit", long_run=False)
    db.upload_path(coros_sync_module.UPLOAD_DIR, user["id"], "coros_999.fit").unlink()
    fake = FakeMcpClient([{"label_id": "123", "sport_type": 100,
                           "date": "2026-09-27"}])
    summary = backfill_missing_uploads(
        user["id"], client_factory=lambda token: fake)
    assert summary["restored"] == 0
    assert summary["failed"] == 1
    assert "999" in summary["errors"][0]
    assert "sport type" in summary["errors"][0]
    assert fake.download_calls == []


class _FailingListClient(FakeMcpClient):
    """A fake whose list call fails, like COROS being unreachable."""

    def list_activities(self, start_date=None, end_date=None, limit=20):
        raise CorosMcpError("COROS list failed")


def test_list_failure_aborts_run(client):
    """A failed list call aborts the whole backfill: with no list
    there is no way to learn a sport type, so nothing is downloaded."""
    user = _register(client)
    _save_connection(user["id"])
    _seed_run(client, user["id"], "coros_123.fit", long_run=False)
    db.upload_path(coros_sync_module.UPLOAD_DIR, user["id"], "coros_123.fit").unlink()
    fake = _FailingListClient([])
    with pytest.raises(CorosSyncError):
        backfill_missing_uploads(
            user["id"], client_factory=lambda token: fake)
    assert fake.download_calls == []
    assert not db.upload_path(coros_sync_module.UPLOAD_DIR, user["id"], "coros_123.fit").exists()


def test_list_window_starts_at_oldest_missing_activity(client):
    """The list window opens at the oldest missing activity's start
    date (the seeded runs start 2026-09-27) and runs to today."""
    user = _register(client)
    _save_connection(user["id"])
    _seed_run(client, user["id"], "coros_123.fit", long_run=False)
    db.upload_path(coros_sync_module.UPLOAD_DIR, user["id"], "coros_123.fit").unlink()
    fake = FakeMcpClient([{"label_id": "123", "sport_type": 100,
                           "date": "2026-09-27"}])
    summary = backfill_missing_uploads(
        user["id"], client_factory=lambda token: fake)
    assert summary["restored"] == 1
    assert fake.list_calls[0][0] == "20260927"
    assert fake.list_calls[-1][1] == date.today().strftime("%Y%m%d")


def test_backfill_endpoint_rejects_bad_secret(client, monkeypatch):
    monkeypatch.setenv("AUTO_SYNC_SECRET", "test-secret")
    r = client.post("/internal/backfill-uploads",
                    headers={"Authorization": "Bearer wrong"})
    assert r.status_code == 401


def test_backfill_endpoint_503_when_secret_unset(client, monkeypatch):
    monkeypatch.delenv("AUTO_SYNC_SECRET", raising=False)
    r = client.post("/internal/backfill-uploads")
    assert r.status_code == 503


def test_backfill_endpoint_returns_summary(client, monkeypatch):
    monkeypatch.setenv("AUTO_SYNC_SECRET", "test-secret")
    monkeypatch.setattr(main_module, "backfill_all_users", lambda: {
        "restored": 2, "skipped": 1, "failed": 0, "limit_reached": False,
        "errors": [], "users": {}})
    r = client.post("/internal/backfill-uploads",
                    headers={"Authorization": "Bearer test-secret"})
    assert r.status_code == 200
    assert r.json()["restored"] == 2
    assert r.json()["skipped"] == 1


def test_backfill_endpoint_202_when_sync_running(client, monkeypatch):
    from app.auto_sync import finish_auto_sync, try_begin_auto_sync
    monkeypatch.setenv("AUTO_SYNC_SECRET", "test-secret")
    assert try_begin_auto_sync()
    try:
        r = client.post("/internal/backfill-uploads",
                        headers={"Authorization": "Bearer test-secret"})
        assert r.status_code == 202
        assert r.json()["status"] == "already-running"
    finally:
        finish_auto_sync()