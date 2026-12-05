"""Tests for personal records (PRs): fastest time per standard race
distance, computed from the user's own activities only."""

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.db import insert_activity
from app.auth import get_user_by_email
from app.main import app
from app.metrics import personal_records, pr_distance_for


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _run(day, km, seconds, id=None):
    run = {"start_time": f"{day}T08:00:00", "distance_km": km,
           "duration_s": seconds, "elev_gain_m": 100.0}
    if id is not None:
        run["id"] = id
    return run


def _register(client, email):
    client.post("/register", data={"email": email, "password": "password123"})
    return get_user_by_email(email)


def _login(client, email):
    client.get("/logout")
    client.post("/login", data={"email": email, "password": "password123"})


# --- distance matching -------------------------------------------------

def test_pr_distance_matches_exact_and_nearby():
    assert pr_distance_for(50.0) == 50.0
    assert pr_distance_for(50.4) == 50.0
    assert pr_distance_for(10.3) == 10.0
    assert pr_distance_for(160.0) == 160.9


def test_pr_distance_rejects_far_and_in_between_distances():
    # 52 km is past the 1 km tolerance for a 50K; 33 km matches no
    # standard distance at all; 10.6 km is past the 0.5 km floor.
    assert pr_distance_for(52.0) is None
    assert pr_distance_for(33.0) is None
    assert pr_distance_for(10.6) is None
    assert pr_distance_for(165.0) is None
    assert pr_distance_for(None) is None


def test_pr_distance_nearest_wins_between_close_standards():
    # 49.2 km sits between the 30 mi (48.3) and 50K (50.0) standards
    # and is nearer the 50K.
    assert pr_distance_for(49.2) == 50.0


# --- PR computation ----------------------------------------------------

def test_first_run_at_a_distance_is_the_pr():
    prs = personal_records([_run("2026-11-01", 50.0, 21600, id=1)])
    assert len(prs) == 1
    assert prs[0]["label"] == "50K"
    assert prs[0]["duration_s"] == 21600
    assert prs[0]["duration_display"] == "6:00:00"
    assert prs[0]["activity_id"] == 1
    assert prs[0]["date"] == "2026-11-01"


def test_faster_run_takes_the_pr():
    prs = personal_records([
        _run("2026-11-01", 50.0, 21600, id=1),
        _run("2026-11-08", 50.4, 19800, id=2),
    ])
    assert len(prs) == 1
    assert prs[0]["activity_id"] == 2
    assert prs[0]["duration_s"] == 19800


def test_tie_keeps_the_earlier_run():
    """A later run must beat the record, not match it, to take it."""
    prs = personal_records([
        _run("2026-11-01", 50.0, 21600, id=1),
        _run("2026-11-08", 50.0, 21600, id=2),
    ])
    assert len(prs) == 1
    assert prs[0]["activity_id"] == 1


def test_tie_keeps_earlier_run_even_when_listed_out_of_order():
    prs = personal_records([
        _run("2026-11-08", 50.0, 21600, id=2),
        _run("2026-11-01", 50.0, 21600, id=1),
    ])
    assert prs[0]["activity_id"] == 1


def test_prs_cover_each_distance_run_and_sort_shortest_first():
    prs = personal_records([
        _run("2026-11-01", 160.9, 100000, id=3),
        _run("2026-11-02", 50.0, 21600, id=1),
        _run("2026-11-03", 10.0, 3000, id=2),
    ])
    assert [p["label"] for p in prs] == ["10K", "50K", "100 mi"]


def test_runs_without_duration_distance_or_standard_match_are_skipped():
    prs = personal_records([
        _run("2026-11-01", 50.0, None, id=1),
        _run("2026-11-02", None, 21600, id=2),
        _run("2026-11-03", 33.0, 12000, id=3),
        _run("2026-11-04", 50.0, 21600, id=4),
    ])
    assert len(prs) == 1
    assert prs[0]["activity_id"] == 4


def test_no_activities_means_no_prs():
    assert personal_records([]) == []


# --- dashboard and marking ---------------------------------------------

def test_dashboard_shows_own_prs(client):
    user_a = _register(client, "a@test.com")
    user_b = _register(client, "b@test.com")
    insert_activity("a-50k.gpx", _run("2026-11-01", 50.0, 18000), user_a["id"])
    insert_activity("b-100k.gpx", _run("2026-11-02", 100.0, 40000), user_b["id"])
    _login(client, "a@test.com")
    r = client.get("/")
    assert r.status_code == 200
    assert "Personal records" in r.text
    assert "50K" in r.text
    assert "5:00:00" in r.text
    assert "100K" not in r.text


def test_dashboard_without_prs_says_so(client):
    _register(client, "a@test.com")
    r = client.get("/")
    assert r.status_code == 200
    assert "No personal records yet" in r.text


def test_pr_badge_only_on_the_record_holder(client):
    user_a = _register(client, "a@test.com")
    insert_activity("slow-50k.gpx", _run("2026-11-01", 50.0, 21600), user_a["id"])
    insert_activity("fast-50k.gpx", _run("2026-11-08", 50.0, 19800), user_a["id"])
    r = client.get("/activities")
    assert r.status_code == 200
    assert r.text.count('<span class="good">PR</span>') == 1
    # The badge sits on the faster run's row (Nov 8, listed first),
    # not on the slower run's row (Nov 1). Anchor on the full-date
    # span in the table cell, since the dates also appear in the
    # page's embedded chart data.
    fast_row = r.text.index('<span class="date-full">2026-11-08</span>')
    slow_row = r.text.index('<span class="date-full">2026-11-01</span>')
    badge = r.text.index('<span class="good">PR</span>')
    assert fast_row < badge < slow_row


def test_activity_detail_marks_the_record_holder_only(client):
    user_a = _register(client, "a@test.com")
    insert_activity("slow-50k.gpx", _run("2026-11-01", 50.0, 21600), user_a["id"])
    insert_activity("fast-50k.gpx", _run("2026-11-08", 50.0, 19800), user_a["id"])
    acts = db.get_activities_for_user(user_a["id"])
    by_date = {a["start_time"][:10]: a["id"] for a in acts}
    fast = client.get(f"/activities/{by_date['2026-11-08']}")
    assert fast.status_code == 200
    assert "Personal record" in fast.text
    assert "your fastest 50K" in fast.text
    slow = client.get(f"/activities/{by_date['2026-11-01']}")
    assert slow.status_code == 200
    assert "Personal record" not in slow.text


def test_one_users_prs_never_leak_into_another_users_view(client):
    user_a = _register(client, "a@test.com")
    user_b = _register(client, "b@test.com")
    insert_activity("a-50k.gpx", _run("2026-11-01", 50.0, 18000), user_a["id"])
    insert_activity("b-10k.gpx", _run("2026-11-02", 10.0, 3000), user_b["id"])
    # Logged in as b: only the 10K shows, and only one PR badge.
    r = client.get("/")
    assert "10K" in r.text
    assert "50K" not in r.text
    acts = client.get("/activities")
    assert acts.text.count('<span class="good">PR</span>') == 1
    # And b cannot open a's record-setting run at all.
    a_acts = db.get_activities_for_user(user_a["id"])
    assert client.get(f"/activities/{a_acts[0]['id']}").status_code == 404
