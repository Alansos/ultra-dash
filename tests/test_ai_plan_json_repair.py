"""Dec 13 live failure: AI plan generation died with "OpenAI returned
text that is not JSON." No structured-output format was set and the
4,000-token cap truncated multi-week plans. These tests pin the fix:
structured outputs on the wire, tolerant parsing, one automatic
retry, plain-language errors, and form preservation."""

import json
from datetime import date

import httpx
import pytest
from fastapi.testclient import TestClient

import app.db as db
import app.main as main
from app.ai_plan import AIPlanError, request_ai_plan
from app.main import app
from tests.test_ai_plan import TODAY, _good_plan, _inputs


def _sequence_client(contents, calls):
    def handler(request):
        body = json.loads(request.content)
        calls.append(body)
        content = contents[min(len(calls) - 1, len(contents) - 1)]
        return httpx.Response(200, json={
            "choices": [{"message": {"content": content},
                         "finish_reason": "stop"}]})
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_prose_wrapped_json_accepted():
    content = ("Here is your plan:\n" + json.dumps(_good_plan())
               + "\nGood luck at Frozen Gnome!")
    calls = []
    plan = request_ai_plan(_inputs(), api_key="<redacted>",
                           http_client=_sequence_client([content], calls),
                           today=TODAY)
    assert plan["weeks"] == 4
    assert len(calls) == 1


def test_truncated_then_valid_retries_once_with_correction():
    truncated = json.dumps(_good_plan())[:400]
    calls = []
    plan = request_ai_plan(
        _inputs(), api_key="<redacted>",
        http_client=_sequence_client(
            [truncated, json.dumps(_good_plan())], calls),
        today=TODAY)
    assert plan["weeks"] == 4
    assert len(calls) == 2
    retry_messages = calls[1]["messages"]
    assert "ONLY one valid JSON object" in retry_messages[-1]["content"]
    assert calls[1]["response_format"]["type"] == "json_schema"


def test_garbage_twice_friendly_error_two_calls():
    calls = []
    with pytest.raises(AIPlanError) as excinfo:
        request_ai_plan(_inputs(), api_key="<redacted>",
                        http_client=_sequence_client(["nope"], calls),
                        today=TODAY)
    assert str(excinfo.value) == (
        "The AI returned a plan we could not read. Try again.")
    assert len(calls) == 2


@pytest.fixture
def client(tmp_path):
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def test_failed_generation_preserves_form_inputs(client, monkeypatch):
    client.post("/register", data={"email": "alan@test.com",
                                   "password": "password123"})

    def boom(inputs):
        raise AIPlanError(
            "The AI returned a plan we could not read. Try again.")

    monkeypatch.setattr(main, "request_ai_plan", boom)
    resp = client.post("/plan/generate", data={
        "goal_race_name": "Frozen Gnome 50K",
        "goal_race_date": "2027-01-09",
        "goal_distance": "50",
        "start_date": date.today().isoformat(),
        "weeks": "6",
        "days_per_week": "5",
        "weekday_minutes": "75",
            "weekend_long_hours": "4",
            "weekend_long_extra_minutes": "0",
        "experience": "finished_50k",
    }, follow_redirects=True)
    assert resp.status_code == 200
    assert "could not read. Try again." in resp.text
    assert "not JSON" not in resp.text
    assert 'value="Frozen Gnome 50K"' in resp.text
    assert 'value="2027-01-09"' in resp.text
    assert 'value="50"' in resp.text
    assert 'value="6"' in resp.text
    assert 'value="75"' in resp.text
    assert 'value="finished_50k" selected' in resp.text
