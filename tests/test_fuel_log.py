"""Tests for the fuel log (slice 13): per-hour scoring against editable
targets, missed-hour flags, CRUD, and the activity-page form."""

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.auth import get_user_by_email
from app.db import (
    delete_fuel_log,
    get_fuel_logs,
    get_fuel_targets,
    insert_activity,
    set_fuel_targets,
    upsert_fuel_log,
)
from app.main import app
from app.metrics import (
    DEFAULT_FUEL_TARGETS,
    fuel_hours,
    missed_fuel_hours,
    score_fuel_hour,
)


def _gpx_10h():
    """A 10-hour, 60 km GPX file: one point per hour, flat elevation."""
    start = datetime(2026, 11, 1, 6, 0, 0)
    lat = 41.7
    t = start
    out = []
    for _ in range(11):
        out.append(
            f'<trkpt lat="{lat:.6f}" lon="-88.3"><ele>200</ele>'
            f"<time>{t.strftime('%Y-%m-%dT%H:%M:%SZ')}</time></trkpt>"
        )
        lat += 6.0 / 111.32
        t += timedelta(hours=1)
    return (
        '<?xml version="1.0"?>\n<gpx version="1.1"><trk><trkseg>'
        + "".join(out)
        + "</trkseg></trk></gpx>"
    ).encode()


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _register(client):
    client.post("/register", data={"email": "alan@test.com", "password": "password123"})
    return get_user_by_email("alan@test.com")


def _seed_long_run(user_id, hours=10, filename="race.gpx"):
    insert_activity(
        filename,
        {"start_time": "2026-09-27T06:00:00", "distance_km": 100.0,
         "duration_s": float(hours * 3600), "elev_gain_m": 3000.0},
        user_id,
    )
    return db.get_all_activities()[0]["id"]


def _log_hours(activity_id, hours, carbs=75, sodium=450, fluid=650):
    for h in hours:
        upsert_fuel_log(activity_id, h, carbs, sodium, fluid, "")


# --- Pure scoring ---

def test_fuel_hours_rounds_up():
    assert fuel_hours(3600) == 1
    assert fuel_hours(3601) == 2
    assert fuel_hours(5400) == 2
    assert fuel_hours(0) == 0
    assert fuel_hours(None) == 0


def test_score_fuel_hour_exact_target():
    row = {"carbs_g": 75, "sodium_mg": 450, "fluid_ml": 650}
    score = score_fuel_hour(row, DEFAULT_FUEL_TARGETS)
    assert score == {"carbs_pct": 100.0, "carbs_hit": True,
                     "sodium_pct": 100.0, "sodium_hit": True,
                     "fluid_pct": 100.0, "fluid_hit": True}


def test_score_fuel_hour_partial_and_missing():
    score = score_fuel_hour({"carbs_g": 25, "sodium_mg": 0, "fluid_ml": None},
                            DEFAULT_FUEL_TARGETS)
    assert score["carbs_pct"] == pytest.approx(33.3, abs=0.1)
    assert score["carbs_hit"] is False
    assert score["sodium_pct"] == 0.0
    assert score["fluid_pct"] == 0.0
    missing = score_fuel_hour(None, DEFAULT_FUEL_TARGETS)
    assert missing["carbs_pct"] == 0.0
    assert missing["carbs_hit"] is False


def test_missed_fuel_hours_groups_ranges():
    logs = [{"hour": h, "carbs_g": 75} for h in (1, 2, 3, 4, 5, 6)]
    assert missed_fuel_hours(logs, 10 * 3600) == [{"start": 7, "end": 10}]
    logs = [{"hour": h, "carbs_g": 75} for h in (1, 2, 4)]
    assert missed_fuel_hours(logs, 5 * 3600) == [{"start": 3, "end": 3},
                                                 {"start": 5, "end": 5}]
    assert missed_fuel_hours([], 10 * 3600) == [{"start": 1, "end": 10}]
    assert missed_fuel_hours([], 0) == []


def test_missed_fuel_hours_zero_carb_row_counts():
    logs = [{"hour": 1, "carbs_g": 75}, {"hour": 2, "carbs_g": 0},
            {"hour": 3, "carbs_g": 25}]
    assert missed_fuel_hours(logs, 3 * 3600) == [{"start": 2, "end": 2}]


# --- Targets + CRUD ---

def test_fuel_targets_defaults_for_new_user(client):
    user = _register(client)
    assert get_fuel_targets(user["id"]) == {"carbs_g": 75.0,
                                            "sodium_mg": 450.0,
                                            "fluid_ml": 650.0}


def test_set_fuel_targets_round_trip_and_clear(client):
    user = _register(client)
    set_fuel_targets(user["id"], 90.0, 500.0, 750.0)
    assert get_fuel_targets(user["id"]) == {"carbs_g": 90.0,
                                            "sodium_mg": 500.0,
                                            "fluid_ml": 750.0}
    set_fuel_targets(user["id"], None, None, None)
    assert get_fuel_targets(user["id"]) == {"carbs_g": 75.0,
                                            "sodium_mg": 450.0,
                                            "fluid_ml": 650.0}


def test_fuel_log_upsert_replaces_same_hour(client):
    user = _register(client)
    act_id = _seed_long_run(user["id"])
    upsert_fuel_log(act_id, 2, 50, 300, 500, "gel")
    upsert_fuel_log(act_id, 1, 75, 450, 650, "")
    upsert_fuel_log(act_id, 2, 75, 450, 650, "tailwind x3")
    logs = get_fuel_logs(act_id)
    assert [r["hour"] for r in logs] == [1, 2]
    assert logs[1]["carbs_g"] == 75
    assert logs[1]["notes"] == "tailwind x3"


def test_fuel_log_delete(client):
    user = _register(client)
    act_id = _seed_long_run(user["id"])
    upsert_fuel_log(act_id, 1, 75, 450, 650, "")
    delete_fuel_log(act_id, 1)
    assert get_fuel_logs(act_id) == []


# --- Pages + routes ---

def test_dashboard_shows_fuel_targets_card(client):
    _register(client)
    r = client.get("/settings")
    assert r.status_code == 200
    assert "Fuel targets" in r.text
    assert 'name="carbs_g"' in r.text
    assert 'value="75' in r.text


def test_post_fuel_targets_saves_and_converts_oz(client):
    user = _register(client)
    r = client.post("/fuel-targets", data={"carbs_g": "90", "sodium_mg": "500",
                                           "fluid_oz": "25"}, follow_redirects=False)
    assert r.status_code == 303
    targets = get_fuel_targets(user["id"])
    assert targets["carbs_g"] == 90.0
    assert targets["sodium_mg"] == 500.0
    assert targets["fluid_ml"] == pytest.approx(739.3, abs=0.1)
    r = client.get("/settings")
    assert 'value="90' in r.text


def test_post_fuel_targets_bad_input_resets_that_field(client):
    user = _register(client)
    client.post("/fuel-targets", data={"carbs_g": "abc", "sodium_mg": "500",
                                       "fluid_oz": "25"}, follow_redirects=False)
    targets = get_fuel_targets(user["id"])
    assert targets["carbs_g"] == 75.0  # unparseable -> default
    assert targets["sodium_mg"] == 500.0


def test_activity_page_shows_fuel_form(client):
    user = _register(client)
    act_id = _seed_long_run(user["id"])
    r = client.get(f"/activities/{act_id}")
    assert r.status_code == 200
    assert "Fuel log" in r.text
    assert "75g carbs" in r.text
    assert 'name="carbs_1"' in r.text
    assert 'name="carbs_10"' in r.text
    assert "+Tailwind" in r.text
    assert "+Gel" in r.text
    assert "+Coke" in r.text
    assert "+Water" in r.text


def test_post_fuel_log_saves_scores_and_flags_missed(client):
    user = _register(client)
    act_id = _seed_long_run(user["id"])
    data = {}
    for h in range(1, 7):
        data[f"carbs_{h}"] = "75"
        data[f"sodium_{h}"] = "450"
        data[f"fluid_{h}"] = "650"
        data[f"notes_{h}"] = ""
    r = client.post(f"/activities/{act_id}/fuel", data=data, follow_redirects=False)
    assert r.status_code == 303
    assert len(get_fuel_logs(act_id)) == 6
    r = client.get(f"/activities/{act_id}")
    assert "Missed fuel hours:" in r.text
    assert "hours 7-10" in r.text
    assert "100.0% carbs" in r.text
    assert "fuel-strip" in r.text


def test_post_fuel_log_blank_hour_deletes_row(client):
    user = _register(client)
    act_id = _seed_long_run(user["id"])
    _log_hours(act_id, [1, 2])
    r = client.post(f"/activities/{act_id}/fuel",
                    data={"carbs_2": "75", "sodium_2": "450", "fluid_2": "650",
                          "notes_2": ""},
                    follow_redirects=False)
    assert r.status_code == 303
    assert [row["hour"] for row in get_fuel_logs(act_id)] == [2]
    r = client.get(f"/activities/{act_id}")
    assert "hours 1" in r.text


def test_post_fuel_log_all_hours_hit_shows_green(client):
    user = _register(client)
    act_id = _seed_long_run(user["id"], hours=2)
    data = {}
    for h in (1, 2):
        data[f"carbs_{h}"] = "80"
        data[f"sodium_{h}"] = "500"
        data[f"fluid_{h}"] = "700"
    client.post(f"/activities/{act_id}/fuel", data=data, follow_redirects=False)
    r = client.get(f"/activities/{act_id}")
    assert "Every hour hit the carb target." in r.text


def test_fuel_log_uses_custom_targets(client):
    user = _register(client)
    act_id = _seed_long_run(user["id"], hours=1)
    set_fuel_targets(user["id"], 90.0, 500.0, 750.0)
    client.post(f"/activities/{act_id}/fuel",
                data={"carbs_1": "75", "sodium_1": "450", "fluid_1": "650"},
                follow_redirects=False)
    r = client.get(f"/activities/{act_id}")
    assert "83.3% carbs" in r.text  # 75 of a 90 g target, not 100%
    assert "90g carbs" in r.text


def test_fuel_routes_404_for_other_user(client):
    user = _register(client)
    act_id = _seed_long_run(user["id"])
    client.post("/register", data={"email": "other@test.com", "password": "password123"})
    r = client.post(f"/activities/{act_id}/fuel",
                    data={"carbs_1": "75"}, follow_redirects=False)
    assert r.status_code == 404
    assert get_fuel_logs(act_id) == []


def test_activity_without_duration_has_no_fuel_form(client):
    user = _register(client)
    insert_activity(
        "notime.gpx",
        {"start_time": "2026-09-27T06:00:00", "distance_km": 12.0,
         "duration_s": 0, "elev_gain_m": 100.0},
        user["id"],
    )
    act_id = db.get_all_activities()[0]["id"]
    r = client.get(f"/activities/{act_id}")
    assert r.status_code == 200
    assert "No fuel log for this run" in r.text
    assert 'name="carbs_1"' not in r.text


def test_uploaded_run_shows_fuel_form(client):
    _register(client)
    r = client.post(
        "/upload",
        files={"file": ("long.gpx", _gpx_10h(), "application/gpx+xml")},
        follow_redirects=False,
    )
    assert r.status_code == 303
    act_id = db.get_all_activities()[0]["id"]
    r = client.get(f"/activities/{act_id}")
    assert "Fuel log" in r.text
    assert 'name="carbs_10"' in r.text