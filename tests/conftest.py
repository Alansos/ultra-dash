"""Shared test setup: reset the in-memory rate-limit buckets before
every test. The test client always comes from one IP, so without a
reset one test's login attempts would lock out the next test.

Also sets a throwaway TOKEN_ENCRYPTION_KEY for the whole test run:
token saves encrypt, so tests need a key. It is generated fresh per
process and never leaves the test run. Tests that need the missing-key
behaviour remove it with monkeypatch.delenv."""
import os

from cryptography.fernet import Fernet

os.environ.setdefault(
    "TOKEN_ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))

import pytest

from app.main import app


@pytest.fixture(autouse=True)
def _reset_rate_limits():
    limiter = getattr(app.state, "limiter", None)
    if limiter is not None:
        limiter.reset()
    yield
