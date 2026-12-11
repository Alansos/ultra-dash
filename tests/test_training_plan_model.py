"""Tests for slice A (plan feature): training_plans +
planned_workouts storage. One active plan per user, latest wins;
the workout rows are the per-day calendar index and the COROS push
ledger."""

import pytest

import app.db as db
from app.db import (
    delete_training_plan,
    get_planned_workout,
    get_training_plan,
    list_planned_workouts,
    save_planned_workouts,
    save_training_plan,
    set_planned_workout_coros,
    set_planned_workout_status,
    set_training_plan_coros,
    set_training_plan_status,
)


@pytest.fixture
def _db(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return db


def _day(date, name="Easy 5K", kind="easy", km=5.0, minutes=30):
    return {"date": date, "name": name, "kind": kind, "sport": "run",
            "duration_min": minutes, "distance_km": km,
            "steps": [{"type": "run", "duration_min": minutes,
                       "distance_km": km, "target": None,
                       "repeats": None}]}


def _rest(date):
    return {"date": date, "name": "Rest", "kind": "rest", "sport": "run",
            "duration_min": None, "distance_km": None, "steps": []}


def _plan(days=None, name="Frozen Gnome build"):
    if days is None:
        days = [_day("2026-12-14"), _rest("2026-12-15")]
    return {"name": name, "weeks": 4, "start_date": "2026-12-14",
            "days": days}


def test_save_and_get_round_trip(_db):
    row = save_training_plan(1, _plan(), goal_race_name="Frozen Gnome 50K",
                             goal_race_date="2027-01-09",
                             goal_distance_km=50.0, ai_model="gpt-5.4-mini")
    assert row["user_id"] == 1
    assert row["status"] == "draft"
    assert row["coros_plan_id"] is None
    assert row["weeks"] == 4
    assert row["start_date"] == "2026-12-14"
    assert row["goal_race_name"] == "Frozen Gnome 50K"
    assert row["ai_model"] == "gpt-5.4-mini"
    assert row["plan"]["name"] == "Frozen Gnome build"
    assert row["plan"]["days"][0]["date"] == "2026-12-14"
    again = get_training_plan(1)
    assert again["id"] == row["id"]
    assert again["plan"]["weeks"] == 4


def test_get_returns_none_when_empty(_db):
    assert get_training_plan(1) is None


def test_save_twice_latest_wins_and_resets_push(_db):
    first = save_training_plan(1, _plan())
    set_training_plan_coros(first["id"], "coros-plan-9")
    set_training_plan_status(first["id"], "active")
    second = save_training_plan(1, _plan(name="Second build"))
    assert second["id"] == first["id"]
    assert second["name"] == "Second build"
    # A new plan is a draft again: the old COROS push no longer matches.
    assert second["status"] == "draft"
    assert second["coros_plan_id"] is None


def test_set_training_plan_coros_and_status(_db):
    row = save_training_plan(1, _plan())
    set_training_plan_coros(row["id"], "coros-plan-9")
    assert get_training_plan(1)["coros_plan_id"] == "coros-plan-9"
    set_training_plan_status(row["id"], "active")
    assert get_training_plan(1)["status"] == "active"
    with pytest.raises(ValueError):
        set_training_plan_status(row["id"], "flying")


def test_delete_removes_plan_and_workouts(_db):
    row = save_training_plan(1, _plan())
    save_planned_workouts(row["id"], 1, _plan()["days"])
    assert len(list_planned_workouts(1)) == 2
    assert delete_training_plan(1) is True
    assert get_training_plan(1) is None
    assert list_planned_workouts(1) == []
    assert delete_training_plan(1) is False


def test_save_planned_workouts_replaces(_db):
    row = save_training_plan(1, _plan())
    first = save_planned_workouts(row["id"], 1, _plan()["days"])
    assert len(first) == 2
    second = save_planned_workouts(
        row["id"], 1, [_day("2026-12-21", "Long run", "long", 12.0, 90)])
    assert len(second) == 1
    assert second[0]["date"] == "2026-12-21"
    assert second[0]["kind"] == "long"
    assert second[0]["steps"][0]["type"] == "run"


def test_list_planned_workouts_range_and_order(_db):
    row = save_training_plan(1, _plan())
    days = [_day("2026-12-14"), _day("2026-12-16", "Tempo", "tempo", 8.0, 45),
            _day("2026-12-19", "Long run", "long", 16.0, 120)]
    save_planned_workouts(row["id"], 1, days)
    all_rows = list_planned_workouts(1)
    assert [r["date"] for r in all_rows] == [
        "2026-12-14", "2026-12-16", "2026-12-19"]
    ranged = list_planned_workouts(1, "2026-12-15", "2026-12-18")
    assert [r["date"] for r in ranged] == ["2026-12-16"]
    assert list_planned_workouts(2) == []


def test_rest_day_rows_are_stored(_db):
    row = save_training_plan(1, _plan())
    save_planned_workouts(row["id"], 1, _plan()["days"])
    rest = [r for r in list_planned_workouts(1) if r["kind"] == "rest"]
    assert len(rest) == 1
    assert rest[0]["steps"] == []
    assert rest[0]["coros_scheduled"] == 0


def test_get_planned_workout(_db):
    row = save_training_plan(1, _plan())
    saved = save_planned_workouts(row["id"], 1, _plan()["days"])
    found = get_planned_workout(saved[0]["id"])
    assert found["date"] == "2026-12-14"
    assert found["steps"][0]["distance_km"] == 5.0
    assert get_planned_workout(99999) is None


def test_set_planned_workout_coros_owner_scoped(_db):
    row = save_training_plan(1, _plan())
    saved = save_planned_workouts(row["id"], 1, _plan()["days"])
    wid = saved[0]["id"]
    assert set_planned_workout_coros(1, wid, "coros-w-1") is True
    found = get_planned_workout(wid)
    assert found["coros_workout_id"] == "coros-w-1"
    assert found["coros_scheduled"] == 1
    # Another user cannot mark this workout pushed.
    assert set_planned_workout_coros(2, wid, "coros-w-2") is False
    assert get_planned_workout(wid)["coros_workout_id"] == "coros-w-1"


def test_set_planned_workout_status_owner_scoped(_db):
    row = save_training_plan(1, _plan())
    saved = save_planned_workouts(row["id"], 1, _plan()["days"])
    wid = saved[0]["id"]
    assert set_planned_workout_status(1, wid, "done") is True
    assert get_planned_workout(wid)["status"] == "done"
    assert set_planned_workout_status(2, wid, "skipped") is False
    assert get_planned_workout(wid)["status"] == "done"
    with pytest.raises(ValueError):
        set_planned_workout_status(1, wid, "flying")
