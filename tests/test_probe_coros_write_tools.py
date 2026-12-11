"""Tests for the COROS write-tool probe (scripts/probe_coros_write_tools.py)
and the CorosMcpClient.list_tools() method it uses.

The probe exists because COROS's public docs do not publish the `course`
object schema for the write tools - the schema only comes from the live
server's tools/list inputSchema. These tests assert the extraction
logic against canned fixtures, never the real COROS schema: the
fixtures below are invented for the tests and must not be mistaken
for the live wire format.
"""

import importlib.util
import json
from pathlib import Path

import httpx
import pytest

from app.coros_mcp import CorosMcpClient, CorosMcpError

PROBE_PATH = (Path(__file__).resolve().parent.parent
              / "scripts" / "probe_coros_write_tools.py")


def _load_probe():
    spec = importlib.util.spec_from_file_location(
        "probe_coros_write_tools", PROBE_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# extract_tool_schemas
# ---------------------------------------------------------------------------

_FAKE_TOOLS = [
    {"name": "createSingleWorkout",
     "description": "Save a workout to the library.",
     "inputSchema": {"type": "object",
                     "properties": {"course": {"type": "object"}}}},
    {"name": "querySportRecords",
     "description": "List activities.",
     "inputSchema": {"type": "object", "properties": {}}},
]


def test_extract_tool_schemas_present_and_absent():
    probe = _load_probe()
    out = probe.extract_tool_schemas(
        _FAKE_TOOLS, ["createSingleWorkout", "createTrainingPlan"])
    assert out["createSingleWorkout"] == {
        "description": "Save a workout to the library.",
        "inputSchema": {"type": "object",
                        "properties": {"course": {"type": "object"}}}}
    # A tool the server does not expose maps to None - a finding, not a crash.
    assert out["createTrainingPlan"] is None


def test_extract_tool_schemas_empty():
    probe = _load_probe()
    assert probe.extract_tool_schemas([], ["createSingleWorkout"]) == {
        "createSingleWorkout": None}
    assert probe.extract_tool_schemas(None, ["createSingleWorkout"]) == {
        "createSingleWorkout": None}


# ---------------------------------------------------------------------------
# find_course / find_workout_id
# ---------------------------------------------------------------------------

def test_find_course_structured():
    probe = _load_probe()
    course = {"name": "Test run", "sportType": 1, "sections": []}
    assert probe.find_course({"structuredContent": {"course": course}}) == course


def test_find_course_json_text():
    probe = _load_probe()
    course = {"name": "Test run", "sportType": 1, "sections": []}
    result = {"content": [{"type": "text",
                           "text": json.dumps({"course": course})}]}
    assert probe.find_course(result) == course


def test_find_course_none():
    probe = _load_probe()
    assert probe.find_course({"content": [{"type": "text", "text": "nope"}]}) is None
    assert probe.find_course({"structuredContent": {"other": 1}}) is None
    # A non-dict "course" value does not count.
    assert probe.find_course({"structuredContent": {"course": "x"}}) is None


def test_find_workout_id():
    probe = _load_probe()
    library = {"structuredContent": {"workouts": [
        {"workoutId": 987, "name": "Intervals"},
        {"workoutId": "555", "name": "Easy"}]}}
    assert probe.find_workout_id(library) == "987"
    assert probe.find_workout_id({"content": []}) is None
    # A plain "id" is not a workout id - it could be anything else.
    assert probe.find_workout_id({"structuredContent": {"id": "123"}}) is None


# ---------------------------------------------------------------------------
# run_probe against a fake client
# ---------------------------------------------------------------------------

class _FakeProbeClient:
    """Stands in for an initialized CorosMcpClient."""

    def __init__(self, tools=None, library=None, details=None, fail=None):
        self._tools = tools
        self._library = library
        self._details = details
        self._fail = fail or {}
        self.calls = []

    def list_tools(self):
        if "list_tools" in self._fail:
            raise CorosMcpError(self._fail["list_tools"])
        return self._tools

    def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        if name in self._fail:
            raise CorosMcpError(self._fail[name])
        if name == "queryWorkoutLibrary":
            return self._library
        if name == "queryWorkoutDetails":
            return self._details
        raise AssertionError(f"unexpected tool call: {name}")


def test_run_probe_writes_files(tmp_path):
    probe = _load_probe()
    course = {"name": "Intervals", "sportType": 1, "sections": []}
    client = _FakeProbeClient(
        tools=_FAKE_TOOLS,
        library={"structuredContent": {"workouts": [
            {"workoutId": "987", "name": "Intervals"}]}},
        details={"structuredContent": {"course": course}})
    summary = probe.run_probe(client, tmp_path)
    assert summary["tools"]["createSingleWorkout"] == "present"
    assert summary["tools"]["createTrainingPlan"] == "ABSENT"
    assert summary["library"] == {"workout_id": "987"}
    assert summary["course"] == {"found": True}
    schemas = json.loads((tmp_path / "coros_write_tools_schema.json").read_text())
    assert schemas["createSingleWorkout"]["inputSchema"]["properties"] == {
        "course": {"type": "object"}}
    library = json.loads((tmp_path / "coros_workout_library.json").read_text())
    assert library["structuredContent"]["workouts"][0]["workoutId"] == "987"
    saved_course = json.loads((tmp_path / "coros_example_course.json").read_text())
    assert saved_course == {"course": course}
    assert client.calls == [
        ("queryWorkoutLibrary", {"sportType": 1}),
        ("queryWorkoutDetails", {"workoutId": "987"})]


def test_run_probe_no_workouts_writes_no_course(tmp_path):
    probe = _load_probe()
    client = _FakeProbeClient(
        tools=_FAKE_TOOLS,
        library={"structuredContent": {"workouts": []}})
    summary = probe.run_probe(client, tmp_path)
    assert summary["library"] == {"workout_id": None}
    assert summary["course"] == {}
    assert not (tmp_path / "coros_example_course.json").exists()
    assert (tmp_path / "coros_workout_library.json").exists()


def test_run_probe_failed_call_is_recorded_not_raised(tmp_path):
    probe = _load_probe()
    client = _FakeProbeClient(fail={"list_tools": "boom",
                                    "queryWorkoutLibrary": "also boom"})
    summary = probe.run_probe(client, tmp_path)
    assert summary["tools"] == {"error": "boom"}
    assert summary["library"] == {"error": "also boom"}
    assert not (tmp_path / "coros_write_tools_schema.json").exists()


# ---------------------------------------------------------------------------
# CorosMcpClient.list_tools()
# ---------------------------------------------------------------------------

def test_list_tools_posts_to_mcp_endpoint():
    def handler(request):
        # The mock asserts the request URL the way the registration
        # lesson demands: a wrong path must fail the test, not the
        # live server.
        assert request.url.path == "/mcp", f"wrong MCP path: {request.url.path}"
        assert request.headers["content-type"] == "application/json"
        payload = json.loads(request.content)
        if payload.get("method") == "initialize":
            return httpx.Response(200, json={
                "jsonrpc": "2.0", "id": payload.get("id"),
                "result": {"protocolVersion": "2025-03-26", "capabilities": {},
                           "serverInfo": {"name": "coros", "version": "1"}}})
        if payload.get("method") == "notifications/initialized":
            return httpx.Response(202)
        assert payload.get("method") == "tools/list"
        assert "params" not in payload
        return httpx.Response(200, json={
            "jsonrpc": "2.0", "id": payload.get("id"),
            "result": {"tools": _FAKE_TOOLS}})

    http = httpx.Client(transport=httpx.MockTransport(handler))
    client = CorosMcpClient("tok", http_client=http)
    assert client.list_tools() == _FAKE_TOOLS
