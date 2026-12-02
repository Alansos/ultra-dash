"""Tests for the flat 50K race predictor from COROS.

The fitness assessment comes from queryFitnessAssessmentOverview
(live probe, Nov 2026): plain text, no args, VO2max / running level /
threshold pace / race predictions. The 50K is Riegel's formula off the
longest COROS prediction, and is a flat-course equivalent only. The
predictor is context only: it never feeds load, fitness, or fatigue
math. No real COROS credentials anywhere: the sync runs against a fake
MCP client.
"""

from datetime import date

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.coros_mcp import CorosMcpError, parse_fitness_assessment
from app.coros_sync import sync_recent_activities, sync_summary_text
from app.main import app
from app.metrics import format_duration, predict_50k
from test_coros_sync import FakeMcpClient, _register, _save_connection, _user_id


@pytest.fixture
def client(tmp_path):
    """Point the app at a throwaway SQLite file and start fresh."""
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


# Real queryFitnessAssessmentOverview output, Nov 27, 2026 (live probe).
_PROBE_TEXT = (
    "Fitness Assessment Overview\n"
    "========================\n"
    "\n"
    "VO2max: 56\n"
    "Running Level: 82\n"
    "Threshold Pace: 4:42 /km\n"
    "5 km Prediction: 22:36\n"
    "10 km Prediction: 47:03\n"
    "Half Marathon Prediction: 1:44:56\n"
    "Marathon Prediction: 3:40:15"
)

_PROBE_FITNESS = {
    "vo2max": 56,
    "running_level": 82,
    "threshold_pace_s_per_km": 282,
    "predictions": {"5k": 1356, "10k": 2823, "half": 6296,
                    "marathon": 13215},
}


def _text_result(text):
    return {"content": [{"type": "text", "text": text}]}


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

def test_parse_fitness_assessment_real_probe_text():
    fitness = parse_fitness_assessment(_text_result(_PROBE_TEXT))
    assert fitness["vo2max"] == 56
    assert fitness["running_level"] == 82
    assert fitness["threshold_pace_s_per_km"] == 282  # 4:42 /km
    assert fitness["predictions"] == {"5k": 1356, "10k": 2823,
                                      "half": 6296, "marathon": 13215}


def test_parse_fitness_assessment_empty_and_unusable():
    empty = parse_fitness_assessment({"content": []})
    assert empty["vo2max"] is None
    assert empty["running_level"] is None
    assert empty["threshold_pace_s_per_km"] is None
    assert empty["predictions"] == {"5k": None, "10k": None,
                                    "half": None, "marathon": None}
    garbage = parse_fitness_assessment(_text_result("nothing here\n"))
    assert garbage["predictions"] == {"5k": None, "10k": None,
                                      "half": None, "marathon": None}


def test_parse_fitness_assessment_structured_dict():
    fitness = parse_fitness_assessment(
        {"content": [], "structuredContent": {
            "vo2max": 56, "runningLevel": 82,
            "thresholdPace": "4:42",
            "predictions": {"marathon": "3:40:15"}}})
    assert fitness["vo2max"] == 56
    assert fitness["running_level"] == 82
    assert fitness["threshold_pace_s_per_km"] == 282
    assert fitness["predictions"]["marathon"] == 13215


# ---------------------------------------------------------------------------
# 50K prediction (Riegel, exponent 1.06)
# ---------------------------------------------------------------------------

def test_predict_50k_from_marathon():
    pred = predict_50k(_PROBE_FITNESS)
    assert pred["based_on"] == "marathon"
    assert pred["seconds"] == 15820  # 13215 * (50 / 42.195) ** 1.06
    assert pred["pace_s_per_km"] == 316  # 15820 / 50
    assert format_duration(pred["seconds"]) == "4:23:40"


def test_predict_50k_falls_back_to_shorter_predictions():
    half_only = {"predictions": {"5k": None, "10k": None, "half": 6296,
                                 "marathon": None}}
    pred = predict_50k(half_only)
    assert pred == {"seconds": 15714, "pace_s_per_km": 314,
                    "based_on": "half"}
    tenk_only = {"predictions": {"5k": None, "10k": 2823, "half": None,
                                 "marathon": None}}
    pred = predict_50k(tenk_only)
    assert pred == {"seconds": 15546, "pace_s_per_km": 311,
                    "based_on": "10k"}
    fivek_only = {"predictions": {"5k": 1356, "10k": None, "half": None,
                                  "marathon": None}}
    pred = predict_50k(fivek_only)
    assert pred == {"seconds": 15569, "pace_s_per_km": 311,
                    "based_on": "5k"}


def test_predict_50k_none_without_predictions():
    assert predict_50k({"predictions": {"5k": None, "10k": None,
                                        "half": None, "marathon": None}}) is None
    assert predict_50k({}) is None
    assert predict_50k(None) is None


def test_format_duration():
    assert format_duration(15820) == "4:23:40"
    assert format_duration(1356) == "22:36"
    assert format_duration(None) is None


# ---------------------------------------------------------------------------
# Sync
# ---------------------------------------------------------------------------

class FitnessFakeClient(FakeMcpClient):
    """FakeMcpClient plus a fitness assessment (or a fitness failure)."""

    def __init__(self, activities, fitness=None, fitness_error=None, **kw):
        super().__init__(activities, **kw)
        self.fitness = fitness
        self.fitness_error = fitness_error

    def query_fitness_assessment(self):
        if self.fitness_error:
            raise CorosMcpError(self.fitness_error)
        return dict(self.fitness) if self.fitness else {
            "vo2max": None, "running_level": None,
            "threshold_pace_s_per_km": None,
            "predictions": {"5k": None, "10k": None, "half": None,
                            "marathon": None}}


def test_sync_stores_fitness_assessment_and_50k(client):
    _register(client)
    user_id = _user_id(client)
    _save_connection(user_id)
    fake = FitnessFakeClient([], fitness=_PROBE_FITNESS)
    summary = sync_recent_activities(
        user_id, client_factory=lambda token: fake, today=date.today())
    assert summary["fitness_errors"] == []
    row = db.get_fitness_assessment(user_id)
    assert row is not None
    assert row["vo2max"] == 56
    assert row["running_level"] == 82
    assert row["threshold_pace_s_per_km"] == 282
    assert row["pred_marathon_s"] == 13215
    assert row["pred_50k_s"] == 15820
    assert row["pred_50k_based_on"] == "marathon"


def test_sync_fitness_failure_does_not_fail_activity_sync(client):
    _register(client)
    user_id = _user_id(client)
    _save_connection(user_id)
    today = date.today()
    fake = FitnessFakeClient(
        [{"label_id": "123", "sport_type": 9807, "date": today.isoformat()}],
        fitness_error="fitness tool unavailable")
    summary = sync_recent_activities(
        user_id, client_factory=lambda token: fake, today=today)
    assert summary["imported"] == 1
    assert summary["fitness_errors"] == ["fitness tool unavailable"]
    assert "Fitness sync failed: fitness tool unavailable" in sync_summary_text(summary)
    assert db.get_fitness_assessment(user_id) is None
    # The activity sync still completed, so last-synced still advances.
    assert db.get_coros_connection(user_id)["last_synced_at"] is not None


def test_sync_without_fitness_method_still_works(client):
    _register(client)
    user_id = _user_id(client)
    _save_connection(user_id)
    fake = FakeMcpClient([])  # no query_fitness_assessment at all
    summary = sync_recent_activities(
        user_id, client_factory=lambda token: fake, today=date.today())
    assert summary["fitness_errors"] == []
    assert summary["errors"] == []


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------

def test_dashboard_race_predictions_card(client):
    _register(client)
    user_id = _user_id(client)
    db.upsert_fitness_assessment(user_id, _PROBE_FITNESS,
                                 predict_50k(_PROBE_FITNESS))
    r = client.get("/race-plan")
    assert r.status_code == 200
    assert "Race predictions" in r.text
    assert "4:23:40" in r.text  # flat 50K
    assert "Flat 50K" in r.text
    assert "5:16 /km" in r.text
    assert "VO2max 56" in r.text
    assert "Threshold 4:42 /km" in r.text
    assert "Running level 82" in r.text
    assert "Marathon 3:40:15" in r.text
    assert "Based on your COROS Marathon prediction, 3:40:15" in r.text
    assert "Flat-course equivalent" in r.text
    assert "Hardrock" in r.text


def test_dashboard_race_predictions_empty_state(client):
    _register(client)
    r = client.get("/race-plan")
    assert r.status_code == 200
    assert "No race predictions yet" in r.text


def test_dashboard_fitness_does_not_change_load_numbers(client):
    _register(client)
    user_id = _user_id(client)
    db.insert_activity(
        "run-1.gpx",
        {"start_time": f"{date.today()}T08:00:00", "distance_km": 20.0,
         "duration_s": 7200.0, "elev_gain_m": 100.0},
        user_id,
    )
    before = client.get("/")
    assert "20.0 km" in before.text
    db.upsert_fitness_assessment(user_id, _PROBE_FITNESS,
                                 predict_50k(_PROBE_FITNESS))
    after = client.get("/")
    assert "20.0 km" in after.text
    after = client.get("/race-plan")
    assert "4:23:40" in after.text