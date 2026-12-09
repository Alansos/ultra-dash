"""Tests for the sleep score bar on the public profile page.

The dashboard already rendered the score as a coloured bar (score
bands: poor <60 red, fair 60-79 orange, good 80+ green). The profile
page showed only the number and the band word. This slice puts the
same bar on the profile, reusing the .score-bar / .score-fill classes.
"""

from fastapi.testclient import TestClient

import app.db as db
from app.auth import set_username
from app.main import app
from test_coros_sync import _register, _user_id


def _client(tmp_path):
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _profile_with_score(client, score):
    _register(client)
    user_id = _user_id(client)
    set_username(user_id, "alan")
    db.upsert_sleep(user_id, [
        {"date": "2026-11-26", "total_minutes": 443, "deep_minutes": 70,
         "light_minutes": 240, "rem_minutes": 90, "awake_minutes": 15,
         "avg_hr": 48, "score": score},
    ])
    return client.get("/u/alan")


def test_profile_sleep_bar_good_band(tmp_path):
    client = _client(tmp_path)
    r = _profile_with_score(client, 82)
    assert r.status_code == 200
    assert 'class="score-fill score-good"' in r.text
    assert 'style="width: 82%"' in r.text
    assert ">82<" in r.text
    assert "good" in r.text


def test_profile_sleep_bar_fair_band(tmp_path):
    client = _client(tmp_path)
    r = _profile_with_score(client, 64)
    assert r.status_code == 200
    assert 'class="score-fill score-fair"' in r.text
    assert 'style="width: 64%"' in r.text
    assert "fair" in r.text


def test_profile_sleep_bar_poor_band(tmp_path):
    client = _client(tmp_path)
    r = _profile_with_score(client, 55)
    assert r.status_code == 200
    assert 'class="score-fill score-poor"' in r.text
    assert 'style="width: 55%"' in r.text


def test_profile_sleep_bar_absent_without_sleep(tmp_path):
    client = _client(tmp_path)
    _register(client)
    set_username(_user_id(client), "alan")
    r = client.get("/u/alan")
    assert r.status_code == 200
    # base.html carries the .score-fill CSS, so assert on the rendered
    # element markup, not the bare class name.
    assert 'class="score-fill' not in r.text
    assert 'class="score-bar"' not in r.text
