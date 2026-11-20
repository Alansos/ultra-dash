"""Tests for the SECRET_KEY startup check (slice 2 of the polish pass).

On Fly (FLY_APP_NAME set) the app must refuse to start without a real
SECRET_KEY, because the dev default would let anyone forge session
cookies. Locally it still starts, with a warning.
"""

import os
import subprocess
import sys


def _import_main(env_extra):
    env = {k: v for k, v in os.environ.items() if k != "SECRET_KEY"}
    env.update(env_extra)
    return subprocess.run(
        [sys.executable, "-c", "import app.main"],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )


def test_refuses_to_start_on_fly_without_secret_key():
    r = _import_main({"FLY_APP_NAME": "ultra-dash"})
    assert r.returncode != 0
    assert "SECRET_KEY is not set" in r.stderr


def test_starts_on_fly_with_secret_key():
    r = _import_main({"FLY_APP_NAME": "ultra-dash", "SECRET_KEY": "test-only-key"})
    assert r.returncode == 0, r.stderr


def test_starts_locally_without_secret_key():
    r = _import_main({})
    assert r.returncode == 0, r.stderr
