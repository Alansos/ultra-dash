"""Tests for slice 36: share-image fixes.

Uploads live on the Fly volume (repo data/uploads, beside the DB)
instead of the ephemeral repo-root uploads/ dir, and a one-time
backfill re-downloads FIT files for DB activities whose file is
missing, without ever touching the DB rows.
"""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.db as db
import app.main as main_module
import app.coros_sync as coros_sync_module
from app.coros_sync import backfill_missing_uploads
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
    dest = coros_sync_module.UPLOAD_DIR / "coros_123.fit"
    dest.unlink()
    assert not dest.exists()
    summary = backfill_missing_uploads(
        user["id"], client_factory=lambda token: FakeMcpClient([]))
    assert summary["restored"] == 1
    assert summary["failed"] == 0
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
    assert fake.download_calls == []


def test_limit_error_stops_run_and_reports_limit_reached(client):
    user = _register(client)
    _save_connection(user["id"])
    _seed_run(client, user["id"], "coros_111.fit", long_run=False)
    _seed_run(client, user["id"], "coros_222.fit", long_run=False)
    (coros_sync_module.UPLOAD_DIR / "coros_111.fit").unlink()
    fake = FakeMcpClient([], limit_labels={"111"})
    summary = backfill_missing_uploads(
        user["id"], client_factory=lambda token: fake)
    assert summary["limit_reached"] is True
    assert summary["restored"] == 0
    assert summary["failed"] == 1
    # The cap error stops the run: only the capped label was tried.
    # (The present file may or may not be visited first - both rows
    # share a start_time - so the test asserts nothing about it.)
    assert [call[0] for call in fake.download_calls] == ["111"]


def test_gpx_filename_skipped(client):
    user = _register(client)
    _save_connection(user["id"])
    _seed_run(client, user["id"], "short.gpx", long_run=False)
    (coros_sync_module.UPLOAD_DIR / "short.gpx").unlink()
    fake = FakeMcpClient([])
    summary = backfill_missing_uploads(
        user["id"], client_factory=lambda token: fake)
    assert summary["skipped"] == 1
    assert summary["restored"] == 0
    assert fake.download_calls == []


def test_url_download_path(client):
    user = _register(client)
    _save_connection(user["id"])
    _seed_run(client, user["id"], "coros_123.fit", long_run=False)
    (coros_sync_module.UPLOAD_DIR / "coros_123.fit").unlink()
    fake = FakeMcpClient(
        [], downloads={"123": {"data": None,
                               "url": "https://example.invalid/f.fit"}},
        urls={"https://example.invalid/f.fit": FIT_BYTES})
    summary = backfill_missing_uploads(
        user["id"], client_factory=lambda token: fake)
    assert summary["restored"] == 1
    assert (coros_sync_module.UPLOAD_DIR / "coros_123.fit").exists()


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