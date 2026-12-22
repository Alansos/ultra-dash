"""Slice C: coach-plan import (bounded extraction, AI translation)
and plan push to COROS. No live OpenAI or COROS calls: both wires
are MockTransports asserting exact URL, content type, and body."""

import io
import json
import time
import zipfile
from datetime import date, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

import app.db as db
import app.main as main
from app.ai_plan import AIPlanError, validate_plan
from app.auth import get_user_by_email, set_units
from app.coros_mcp import CorosMcpClient, CorosMcpError
from app.coros_sync import (CorosNotConnected, CorosSyncError,
                            normalize_plan_steps, plan_push_summary_text,
                            push_plan_to_coros)
from app.main import app
from app.plan_import import (PlanImportError, clean_pasted_text,
                             extract_plan_text, translate_plan_text)
from tests.test_plan_calendar import _good_plan, _next_monday


@pytest.fixture
def client(tmp_path):
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _register(client, email="alan@test.com"):
    client.post("/register",
                data={"email": email, "password": "password123"})
    return get_user_by_email(email)


# ---------------------------------------------------------------------------
# Extraction: each file type, bounded
# ---------------------------------------------------------------------------

def test_extract_text_and_csv():
    text = extract_plan_text(
        "plan.txt", b"Week 1\nTue: 45 min easy\nSat: long run 2h")
    assert "45 min easy" in text
    csv_text = extract_plan_text(
        "plan.csv",
        b"Day,Workout\nTue,45 min easy\nSat,Long run 20 km\n")
    assert "Tue | 45 min easy" in csv_text
    assert "Sat | Long run 20 km" in csv_text


def _zip_bytes(members):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return buf.getvalue()


def test_extract_xlsx_shared_strings():
    data = _zip_bytes({
        "xl/sharedStrings.xml": (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<sst xmlns="http://schemas.openxmlformats.org/'
            'spreadsheetml/2006/main" count="4" uniqueCount="4">'
            "<si><t>Day</t></si><si><t>Workout</t></si>"
            "<si><t>Tue</t></si><si><t>45 min easy</t></si></sst>"),
        "xl/worksheets/sheet1.xml": (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/'
            'spreadsheetml/2006/main"><sheetData>'
            '<row r="1"><c r="A1" t="s"><v>0</v></c>'
            '<c r="B1" t="s"><v>1</v></c></row>'
            '<row r="2"><c r="A2" t="s"><v>2</v></c>'
            '<c r="B2" t="s"><v>3</v></c></row>'
            "</sheetData></worksheet>"),
    })
    text = extract_plan_text("coach.xlsx", data)
    assert "Day | Workout" in text
    assert "Tue | 45 min easy" in text


def test_extract_docx():
    data = _zip_bytes({
        "word/document.xml": (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/'
            'wordprocessingml/2006/main"><w:body>'
            "<w:p><w:r><w:t>Week 1</w:t></w:r></w:p>"
            "<w:p><w:r><w:t>Tue: 45 min easy run</w:t></w:r></w:p>"
            "</w:body></w:document>"),
    })
    text = extract_plan_text("coach.docx", data)
    assert "Week 1" in text
    assert "45 min easy" in text


def _minimal_pdf(lines):
    stream = "BT /F1 18 Tf 72 720 Td " + " ".join(
        f"({line}) Tj 0 -28 Td" for line in lines) + " ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n%s\nendstream"
        % (len(stream), stream.encode("ascii")),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n%s\nendobj\n" % (i, body))
    xref = out.tell()
    out.write(b"xref\n0 %d\n" % (len(objects) + 1))
    out.write(b"0000000000 65535 f \n")
    for offset in offsets:
        out.write(b"%010d 00000 n \n" % offset)
    out.write(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n"
              b"%%%%EOF" % (len(objects) + 1, xref))
    return out.getvalue()


def test_extract_pdf():
    data = _minimal_pdf(["Week 1 training plan",
                         "Tue: 45 min easy run",
                         "Sat: long run 20 km"])
    text = extract_plan_text("coach.pdf", data)
    assert "45 min easy" in text
    assert "long run" in text


def test_extract_rejects_unsupported_oversized_and_empty():
    with pytest.raises(PlanImportError, match="not supported"):
        extract_plan_text("plan.exe", b"MZ" + b"x" * 100)
    with pytest.raises(PlanImportError, match="too big"):
        extract_plan_text("plan.txt", b"x" * (5 * 1024 * 1024 + 1))
    with pytest.raises(PlanImportError, match="empty"):
        extract_plan_text("plan.txt", b"")
    with pytest.raises(PlanImportError, match="Could not find"):
        extract_plan_text("plan.txt", b"hi")
    with pytest.raises(PlanImportError, match="Paste the training plan"):
        clean_pasted_text("  ")
    with pytest.raises(PlanImportError, match="too long"):
        clean_pasted_text("x" * 60001)


def test_extract_rejects_xml_entity_expansion():
    data = _zip_bytes({
        "xl/worksheets/sheet1.xml": (
            '<?xml version="1.0"?>'
            '<!DOCTYPE x [<!ENTITY a "xxxxxxxxxx">]>'
            "<worksheet><sheetData/></worksheet>"),
    })
    with pytest.raises(PlanImportError, match="Could not read"):
        extract_plan_text("coach.xlsx", data)


# ---------------------------------------------------------------------------
# AI translation wire shape
# ---------------------------------------------------------------------------

def _openai_client(calls, reply_plan):
    def handler(request):
        assert str(request.url) == \
            "https://api.openai.com/v1/chat/completions"
        assert request.headers["content-type"] == "application/json"
        assert request.headers["authorization"] == "Bearer test-key"
        payload = json.loads(request.content)
        calls.append(payload)
        return httpx.Response(200, json={
            "choices": [{"message": {
                "content": json.dumps(reply_plan)}}]})

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_translate_wire_shape_and_notes():
    plan = _good_plan()
    reply = dict(plan, import_notes="Week 17+ left out: 16-week cap.")
    calls = []
    out, notes = translate_plan_text(
        "Week 1: Tue 45 min easy, Sat long run",
        _next_monday(), api_key="test-key",
        http_client=_openai_client(calls, reply))
    assert out["name"] == plan["name"]
    assert "import_notes" not in out
    assert notes == "Week 17+ left out: 16-week cap."
    body = calls[0]
    assert body["model"] == "gpt-5.4-mini"
    assert body["max_completion_tokens"] == 16000
    fmt = body["response_format"]
    assert fmt["type"] == "json_schema"
    assert fmt["json_schema"]["strict"] is True
    assert "import_notes" in fmt["json_schema"]["schema"]["required"]
    user_message = body["messages"][1]["content"]
    assert "Week 1: Tue 45 min easy" in user_message
    assert _next_monday().isoformat() in user_message
    # Only the plan text goes out: no account or activity data.
    assert "alan@test.com" not in json.dumps(body)


def test_translate_invalid_plan_raises():
    reply = dict(_good_plan(), weeks=99, import_notes="")
    with pytest.raises(AIPlanError, match="failed validation"):
        translate_plan_text(
            "some coach plan text here", _next_monday(),
            api_key="test-key",
            http_client=_openai_client([], reply))


def _span_plan(weeks, last_offset):
    start = _next_monday()
    days = []
    for offset in range(0, last_offset + 1, 7):
        for delta in (0, 2, 5):
            if offset + delta > last_offset:
                continue
            days.append({
                "date": (start + timedelta(
                    days=offset + delta)).isoformat(),
                "name": "Easy run", "kind": "easy", "sport": "run",
                "duration_min": 45, "distance_km": 8.0,
                "steps": [{"type": "run", "duration_min": 45,
                           "distance_km": 8.0, "target": None,
                           "repeats": None}]})
    return {"name": "Coach build", "weeks": weeks,
            "start_date": start.isoformat(), "days": days}


def test_translate_partial_final_week_imports():
    # A 9-week coach plan ending mid-week is valid as labeled.
    reply = dict(_span_plan(9, 57), import_notes="")
    out, notes = translate_plan_text(
        "nine week coach plan", _next_monday(), api_key="test-key",
        http_client=_openai_client([], reply))
    assert out["weeks"] == 9
    assert notes == ""


def test_translate_one_week_label_mismatch_normalized_with_note():
    # The live Dec 12 failure: labeled 9 weeks, workouts cover 8.
    reply = dict(_span_plan(9, 55),
                 import_notes="Source plan is 9 weeks.")
    # Strict validation alone still rejects it: normalization is an
    # import-only reconciliation, AI plans keep the strict rule.
    with pytest.raises(AIPlanError, match="labeled 9 weeks"):
        validate_plan(reply)
    out, notes = translate_plan_text(
        "nine week coach plan", _next_monday(), api_key="test-key",
        http_client=_openai_client([], reply))
    assert out["weeks"] == 8
    assert "set to 8 weeks" in notes
    assert "labeled it 9 weeks" in notes
    assert "Source plan is 9 weeks." in notes
    assert validate_plan(out) is out


def test_translate_label_shorter_than_span_normalized():
    reply = dict(_span_plan(8, 57), import_notes="")
    out, notes = translate_plan_text(
        "coach plan", _next_monday(), api_key="test-key",
        http_client=_openai_client([], reply))
    assert out["weeks"] == 9
    assert "set to 9 weeks" in notes
    assert validate_plan(out) is out


def test_translate_large_label_mismatch_normalized_strong_note():
    # The third Dec 12 live failure: the translator sliced a
    # Nov 2-Dec 31 source plan to the Dec 14-31 portion, emitting
    # 3 plan-weeks of workouts but labeling weeks=7 from the
    # source week numbers. On the import door the emitted days
    # are the truth: reconcile any mismatch size, flag it loudly.
    reply = dict(_span_plan(7, 17), import_notes="")
    # Strict validation alone still rejects it: normalization is
    # import-only, the AI door keeps the strict final-week rule.
    with pytest.raises(AIPlanError, match="labeled 7 weeks"):
        validate_plan(reply)
    calls = []
    out, notes = translate_plan_text(
        "coach plan Nov 2 to Dec 31", _next_monday(),
        api_key="test-key",
        http_client=_openai_client(calls, reply))
    assert out["weeks"] == 3
    assert "set to 3 weeks" in notes
    assert "labeled it 7 weeks" in notes
    assert "Check the first and last weeks carefully" in notes
    assert "if workouts are missing" in notes
    # The prompt now tells the translator how to label a slice.
    system_prompt = calls[0]["messages"][0]["content"]
    assert "never the source plan's week numbers" in system_prompt
    assert "counts only the emitted portion" in system_prompt


def test_import_large_label_mismatch_review_confirm_present(
        client, monkeypatch):
    _register(client)
    reply = dict(_span_plan(7, 17),
                 import_notes="Only Dec 14-31 is imported here.")
    monkeypatch.setattr(
        main, "translate_plan_text",
        lambda text, start, validate=False: translate_plan_text(
            text, start, api_key="test-key",
            http_client=_openai_client([], reply),
            validate=validate))
    resp = client.post("/plan/import", data={
        "plan_text": "Week 5-7 of the coach plan",
        "start_date": _next_monday().isoformat()})
    assert resp.status_code == 200
    assert "Check these before confirming" in resp.text
    assert "set to 3 weeks" in resp.text
    assert "labeled it 7 weeks" in resp.text
    assert "Only Dec 14-31 is imported here." in resp.text
    assert "did not pass validation" not in resp.text
    assert "Confirm plan" in resp.text


def test_translate_label_far_shorter_than_span_normalized():
    reply = dict(_span_plan(3, 45), import_notes="")
    out, notes = translate_plan_text(
        "coach plan", _next_monday(), api_key="test-key",
        http_client=_openai_client([], reply))
    assert out["weeks"] == 7
    assert "set to 7 weeks" in notes
    assert "labeled it 3 weeks" in notes
    assert "Check the first and last weeks carefully" in notes
    assert validate_plan(out) is out


def test_translate_span_over_16_weeks_still_rejected():
    # Normalization never goes past the cap: 17 emitted weeks
    # keeps the first-16 guidance path even when labeled 16.
    reply = dict(_span_plan(16, 117), import_notes="")
    with pytest.raises(AIPlanError, match="failed validation"):
        translate_plan_text(
            "seventeen weeks of workouts", _next_monday(),
            api_key="test-key",
            http_client=_openai_client([], reply))


# ---------------------------------------------------------------------------
# Import route
# ---------------------------------------------------------------------------

def test_import_paste_shows_review_with_notes(client, monkeypatch):
    user = _register(client)
    monkeypatch.setattr(
        main, "translate_plan_text",
        lambda text, start, validate=False: (
            _good_plan(), "Saturday vert was unclear; check it."))
    resp = client.post("/plan/import", data={
        "plan_text": "Week 1\nTue: 45 min easy\nSat: long run",
        "start_date": _next_monday().isoformat()})
    assert resp.status_code == 200
    assert "Review your plan" in resp.text
    assert "Translated from your coach" in resp.text
    assert "Saturday vert was unclear" in resp.text
    assert db.get_training_plan(user["id"]) is None


def test_import_file_upload_shows_review(client, monkeypatch):
    _register(client)
    seen = {}

    def fake_translate(text, start, validate=False):
        seen["text"] = text
        return _good_plan(), ""

    monkeypatch.setattr(main, "translate_plan_text", fake_translate)
    resp = client.post(
        "/plan/import",
        data={"plan_text": "",
              "start_date": _next_monday().isoformat()},
        files={"plan_file": ("coach.csv",
                             b"Day,Workout\nTue,45 min easy\n",
                             "text/csv")})
    assert resp.status_code == 200
    assert "Review your plan" in resp.text
    assert "Tue | 45 min easy" in seen["text"]


def test_import_invalid_plan_flagged_nothing_stored(client, monkeypatch):
    user = _register(client)
    bad = dict(_good_plan(), weeks=99)
    monkeypatch.setattr(
        main, "translate_plan_text",
        lambda text, start, validate=False: (bad, ""))
    resp = client.post("/plan/import", data={
        "plan_text": "Week 1\nTue: 45 min easy\nSat: long run",
        "start_date": _next_monday().isoformat()})
    assert resp.status_code == 200
    assert "did not pass validation" in resp.text
    assert "Confirm plan" not in resp.text
    assert db.get_training_plan(user["id"]) is None


def test_import_rejects_bad_file_and_far_start(client):
    _register(client)
    resp = client.post(
        "/plan/import",
        data={"plan_text": "",
              "start_date": _next_monday().isoformat()},
        files={"plan_file": ("plan.exe", b"MZ" + b"x" * 100,
                             "application/octet-stream")})
    assert "not supported" in resp.text
    far = (date.today() + timedelta(days=30)).isoformat()
    resp = client.post("/plan/import", data={
        "plan_text": "Week 1\nTue: 45 min easy\nSat: long run",
        "start_date": far})
    assert "14 days out" in resp.text


# ---------------------------------------------------------------------------
# Plan push to COROS
# ---------------------------------------------------------------------------

def _save_connection(user_id):
    db.save_coros_connection(user_id, {
        "access_token": "tok-access",
        "refresh_token": "tok-refresh",
        "expires_at": int(time.time()) + 30 * 24 * 3600,
    }, "cid-1", "http://testserver/coros/callback")


def _day(offset, name, kind="easy", sport="run", steps=None):
    day_date = date.today() + timedelta(days=offset)
    return {"date": day_date.isoformat(), "name": name, "kind": kind,
            "sport": sport, "duration_min": 45, "distance_km": 8.0,
            "steps": steps if steps is not None else [
                {"type": "run", "duration_min": 45,
                 "distance_km": 8.0, "target": None,
                 "repeats": None}]}


def _save_plan(user_id, days):
    plan = {"name": "Coach build", "weeks": 16,
            "start_date": date.today().isoformat(), "days": days}
    saved = db.save_training_plan(user_id, plan)
    db.set_training_plan_status(saved["id"], "active")
    db.save_planned_workouts(saved["id"], user_id, days)
    return saved


class _FakeCoros:
    def __init__(self):
        self.created = []
        self.scheduled = []
        self.fail_names = {"Boom intervals"}
        self._next_id = 1000000000000000000

    def initialize(self):
        pass

    def create_single_workout(self, course):
        if course["courseName"] in self.fail_names:
            raise CorosMcpError("COROS said no")
        self._next_id += 1
        self.created.append(course)
        return {"workout_id": str(self._next_id)}

    def schedule_workout(self, workout_id, chosen_date, today=None):
        self.scheduled.append((workout_id, str(chosen_date)))
        return {"id_in_plan": "555000111"}

    def close(self):
        pass


def _push_days():
    return [
        _day(-1, "Past easy"),
        _day(0, "Easy today"),
        _day(1, "Rest", kind="rest", steps=[]),
        _day(2, "Strength", kind="strength"),
        _day(3, "Trail long", kind="long", sport="trail", steps=[
            {"type": "warmup", "duration_min": 10,
             "distance_km": None, "target": None, "repeats": None},
            {"type": "run", "duration_min": 120,
             "distance_km": None, "target": None, "repeats": None}]),
        _day(4, "Boom intervals", kind="intervals"),
        _day(100, "Far easy"),
    ]


def test_plan_push_window_skips_and_partial_failure(client):
    user = _register(client)
    _save_connection(user["id"])
    saved = _save_plan(user["id"], _push_days())
    fake = _FakeCoros()
    summary = push_plan_to_coros(
        user["id"], client_factory=lambda token: fake)
    assert [d["name"] for d in summary["pushed"]] == [
        "Easy today", "Trail long"]
    assert len(summary["rest"]) == 1
    assert len(summary["strength"]) == 1
    assert [d["name"] for d in summary["past"]] == ["Past easy"]
    assert [d["name"] for d in summary["outside_window"]] == [
        "Far easy"]
    assert [d["name"] for d in summary["failed"]] == ["Boom intervals"]
    assert len(summary["normalized"]) == 1
    # Trail duration steps became open-ended on the watch.
    trail_course = [c for c in fake.created
                    if c["courseName"] == "Trail long"][0]
    assert all(s["targetType"] == 4 for s in trail_course["sections"])
    assert "open-ended" in trail_course["courseDescription"]
    # Ledger recorded for pushed days only.
    rows = {r["name"]: r
            for r in db.list_plan_days(user["id"], saved["id"])}
    assert rows["Easy today"]["coros_scheduled"] == 1
    assert rows["Easy today"]["coros_library_workout_id"]
    assert rows["Boom intervals"]["coros_scheduled"] == 0
    text = plan_push_summary_text(summary)
    assert "Pushed 2 workout(s)" in text
    assert "90-day window" in text
    assert "strength day(s) stay" in text


def test_plan_push_retry_only_missing_no_duplicates(client):
    user = _register(client)
    _save_connection(user["id"])
    _save_plan(user["id"], _push_days())
    fake = _FakeCoros()
    push_plan_to_coros(user["id"], client_factory=lambda token: fake)
    created_after_first = len(fake.created)
    fake.fail_names = set()
    summary = push_plan_to_coros(
        user["id"], client_factory=lambda token: fake)
    assert [d["name"] for d in summary["pushed"]] == ["Boom intervals"]
    assert len(summary["already"]) == 2
    # Only the previously failed day created a new library copy.
    assert len(fake.created) == created_after_first + 1
    summary = push_plan_to_coros(
        user["id"], client_factory=lambda token: fake)
    assert summary["pushed"] == []
    assert len(summary["already"]) == 3


def test_plan_push_not_connected_and_no_plan(client):
    user = _register(client)
    with pytest.raises(CorosSyncError, match="No training plan"):
        push_plan_to_coros(user["id"])
    _save_plan(user["id"], [_day(1, "Easy tomorrow")])
    with pytest.raises(CorosNotConnected, match="Connect your COROS"):
        push_plan_to_coros(user["id"])


def test_plan_push_wire_shape(client):
    user = _register(client)
    _save_connection(user["id"])
    _save_plan(user["id"], [_day(1, "Easy tomorrow")])
    calls = []

    def handler(request):
        assert str(request.url) == "https://mcpus.coros.com/mcp"
        assert request.headers["content-type"] == "application/json"
        payload = json.loads(request.content)
        calls.append(payload)
        method = payload.get("method")
        if method == "initialize":
            return httpx.Response(200, json={
                "jsonrpc": "2.0", "id": payload["id"],
                "result": {"protocolVersion": "2025-03-26"}})
        if method == "notifications/initialized":
            return httpx.Response(202)
        name = payload["params"]["name"]
        result = {
            "createSingleWorkout": {
                "structuredContent": {
                    "workoutId": "1234567890123456789"}},
            "scheduleWorkout": {
                "structuredContent": {"idInPlan": 555}},
        }[name]
        return httpx.Response(200, json={
            "jsonrpc": "2.0", "id": payload["id"], "result": result})

    http = httpx.Client(transport=httpx.MockTransport(handler))
    summary = push_plan_to_coros(
        user["id"],
        client_factory=lambda token: CorosMcpClient(
            token, http_client=http))
    assert len(summary["pushed"]) == 1
    tool_calls = [c["params"] for c in calls
                  if c.get("method") == "tools/call"]
    assert [c["name"] for c in tool_calls] == [
        "createSingleWorkout", "scheduleWorkout"]
    course = tool_calls[0]["arguments"]["course"]
    assert course["courseName"] == "Easy tomorrow"
    tomorrow = date.today() + timedelta(days=1)
    assert tool_calls[1]["arguments"] == {
        "workoutId": "1234567890123456789",
        "date": tomorrow.strftime("%Y%m%d")}


def test_normalize_plan_steps_only_trail_duration():
    day = {"sport": "trail", "steps": [
        {"type": "run", "duration_min": 60, "distance_km": 10.0},
        {"type": "run", "duration_min": 30, "distance_km": None}]}
    steps, notes = normalize_plan_steps(day)
    assert steps[0]["duration_min"] == 60  # distance wins, untouched
    assert steps[1].get("free") is True
    assert "duration_min" not in steps[1]
    assert len(notes) == 1
    run_day = {"sport": "run", "steps": [
        {"type": "run", "duration_min": 30, "distance_km": None}]}
    steps, notes = normalize_plan_steps(run_day)
    assert steps[0]["duration_min"] == 30
    assert notes == []


# ---------------------------------------------------------------------------
# Short coach plans: coaches who send one week at a time (Dec 12)
# ---------------------------------------------------------------------------

def test_translate_short_plans_pass_1_to_3_weeks():
    for weeks, last_offset in ((1, 5), (2, 12), (3, 19)):
        reply = dict(_span_plan(weeks, last_offset), import_notes="")
        calls = []
        out, notes = translate_plan_text(
            "short coach plan, one week at a time", _next_monday(),
            api_key="test-key",
            http_client=_openai_client(calls, reply))
        assert out["weeks"] == weeks
        assert notes == ""
        system_prompt = calls[0]["messages"][0]["content"]
        assert "<1-16>" in system_prompt
        assert "one week at a time" in system_prompt
        assert "Never pad a short plan to 4" in system_prompt
        assert "set weeks to 4" not in system_prompt


def test_translate_17_week_plan_rejected_with_guidance():
    reply = dict(_span_plan(17, 117), import_notes="")
    with pytest.raises(AIPlanError, match="1-16"):
        translate_plan_text(
            "seventeen week coach plan", _next_monday(),
            api_key="test-key",
            http_client=_openai_client([], reply))
    try:
        translate_plan_text(
            "seventeen week coach plan", _next_monday(),
            api_key="test-key",
            http_client=_openai_client([], reply))
    except AIPlanError as exc:
        assert "import the first 16 weeks" in str(exc)


def test_ai_generated_floor_unchanged_short_plan_rejected():
    # The 4-week floor is for AI-generated blocks and must not move:
    # strict default validation still rejects a 2-week plan, while
    # the import floor accepts the same plan.
    plan = _span_plan(2, 12)
    with pytest.raises(AIPlanError, match="4-16"):
        validate_plan(plan)
    assert validate_plan(plan, min_weeks=1) is plan


def test_confirm_short_plan_import_door_only(client):
    user = _register(client)
    plan = _span_plan(2, 12)
    data = {
        "plan_json": json.dumps(plan),
        "plan_name": plan["name"],
        "include_day": [d["date"] for d in plan["days"]],
    }
    resp = client.post("/plan/confirm",
                       data=dict(data, source="ai"),
                       follow_redirects=False)
    assert resp.status_code == 200
    assert "did not pass validation" in resp.text
    assert db.get_training_plan(user["id"]) is None
    resp = client.post("/plan/confirm",
                       data=dict(data, source="import"),
                       follow_redirects=False)
    assert resp.status_code == 303
    assert db.get_training_plan(user["id"])["weeks"] == 2


def _ramp_plan(week_totals_km):
    """One run per week, each week's total distance as given."""
    start = _next_monday()
    days = []
    for i, km in enumerate(week_totals_km):
        days.append({
            "date": (start + timedelta(days=7 * i)).isoformat(),
            "name": "Long run", "kind": "long", "sport": "run",
            "duration_min": 120, "distance_km": km,
            "steps": [{"type": "run", "duration_min": 120,
                       "distance_km": km, "target": None,
                       "repeats": None}]})
    return {"name": "Coach build", "weeks": len(week_totals_km),
            "start_date": start.isoformat(), "days": days}


def test_translate_ramp_jump_warns_not_rejects():
    # The Dec 12 live rejection: Andrew's deliberate 15 mi week
    # into a 20 mi week (+33%). A coach import must not be vetoed
    # by the ramp guard; it warns at review instead. The same plan
    # through the AI door still hard-rejects.
    reply = dict(_ramp_plan([24.135, 32.18]), import_notes="")
    with pytest.raises(AIPlanError, match="over 30%"):
        validate_plan(_ramp_plan([24.135, 32.18, 32.18, 32.18]))
    out, notes = translate_plan_text(
        "coach plan, 15 mile week then 20", _next_monday(),
        api_key="test-key",
        http_client=_openai_client([], reply))
    assert out["weeks"] == 2
    from app.ai_plan import ramp_warnings
    assert ramp_warnings(out, "mi") == [
        "Week 2 jumps from 15.0 mi to 20.0 mi (+33%). "
        "That is a larger jump than we would normally "
        "recommend."]
    assert ramp_warnings(out, "km") == [
        "Week 2 jumps from 24.1 km to 32.2 km (+33%). "
        "That is a larger jump than we would normally "
        "recommend."]


def test_translate_ramp_warning_alongside_weeks_normalization():
    # A sliced plan can need both import-door reconciliations at
    # once: label 7 covering 3 weeks, with a 15 -> 20 mi jump.
    plan = _ramp_plan([24.135, 32.18, 32.18])
    reply = dict(plan, weeks=7, import_notes="")
    out, notes = translate_plan_text(
        "coach plan slice, 15 mile week then 20", _next_monday(),
        api_key="test-key",
        http_client=_openai_client([], reply))
    assert out["weeks"] == 3
    assert "set to 3 weeks" in notes
    assert "labeled it 7 weeks" in notes
    from app.ai_plan import ramp_warnings
    assert ramp_warnings(out, "mi") == [
        "Week 2 jumps from 15.0 mi to 20.0 mi (+33%). "
        "That is a larger jump than we would normally "
        "recommend."]


def test_import_ramp_jump_review_warns_and_confirm_saves(
        client, monkeypatch):
    user = _register(client)
    set_units(user["id"], "mi")
    plan = _ramp_plan([24.135, 32.18, 32.18, 32.18])
    monkeypatch.setattr(
        main, "translate_plan_text",
        lambda text, start, validate=False: (plan, ""))
    resp = client.post("/plan/import", data={
        "plan_text": "Week 1: 15 mi\nWeek 2: 20 mi",
        "start_date": _next_monday().isoformat()})
    assert resp.status_code == 200
    assert "Check these before confirming" in resp.text
    assert "Week 2 jumps from 15.0 mi to 20.0 mi (+33%)" in resp.text
    assert "If your coach wrote it that way, you can " \
        "confirm as-is" in resp.text
    assert "Build me an AI plan" in resp.text
    assert 'href="/plan"' in resp.text
    # No recent training on file: no comparison line invented.
    assert "Your recent weeks" not in resp.text
    assert "did not pass validation" not in resp.text
    assert "Confirm plan" in resp.text
    assert db.get_training_plan(user["id"]) is None
    resp = client.post("/plan/confirm", data={
        "plan_json": json.dumps(plan), "source": "import",
        "plan_name": plan["name"],
        "include_day": [d["date"] for d in plan["days"]]},
        follow_redirects=False)
    assert resp.status_code == 303
    assert db.get_training_plan(user["id"])["weeks"] == 4


def test_import_ramp_warning_shows_recent_weekly_volume(
        client, monkeypatch):
    user = _register(client)
    set_units(user["id"], "mi")
    # 40 mi in the last 28 days: recent weeks around 10.0 mi.
    db.insert_activity("recent.gpx", {
        "start_time": f"{date.today()}T08:00:00",
        "distance_km": 64.374, "duration_s": 20000.0,
        "elev_gain_m": 100.0}, user["id"])
    plan = _ramp_plan([24.135, 32.18])
    monkeypatch.setattr(
        main, "translate_plan_text",
        lambda text, start, validate=False: (plan, ""))
    resp = client.post("/plan/import", data={
        "plan_text": "Week 1: 15 mi\nWeek 2: 20 mi",
        "start_date": _next_monday().isoformat()})
    assert resp.status_code == 200
    assert "Your recent weeks have been around 10.0 mi." in resp.text
    assert "Build me an AI plan" in resp.text


def test_ai_confirm_ramp_jump_still_rejected(client):
    user = _register(client)
    plan = _ramp_plan([24.135, 32.18, 32.18, 32.18])
    with pytest.raises(AIPlanError, match="over 30%"):
        validate_plan(plan)
    resp = client.post("/plan/confirm", data={
        "plan_json": json.dumps(plan), "source": "ai",
        "plan_name": plan["name"],
        "include_day": [d["date"] for d in plan["days"]]},
        follow_redirects=False)
    assert resp.status_code == 200
    assert "did not pass validation" in resp.text
    assert "over 30%" in resp.text
    assert db.get_training_plan(user["id"]) is None


def test_import_ramp_jump_plus_structural_error_still_rejected(
        client, monkeypatch):
    user = _register(client)
    plan = _ramp_plan([24.135, 32.18])
    plan["days"][1]["kind"] = "sprint"  # not a plan kind
    monkeypatch.setattr(
        main, "translate_plan_text",
        lambda text, start, validate=False: (plan, ""))
    resp = client.post("/plan/import", data={
        "plan_text": "Week 1: 15 mi\nWeek 2: 20 mi",
        "start_date": _next_monday().isoformat()})
    assert resp.status_code == 200
    assert "did not pass validation" in resp.text
    # The offending kind value is echoed, diagnosable from a
    # screenshot (quotes are HTML-escaped in the page).
    assert "kind" in resp.text and "sprint" in resp.text
    assert "must be one of" in resp.text
    assert "Confirm plan" not in resp.text
    assert db.get_training_plan(user["id"]) is None
    resp = client.post("/plan/confirm", data={
        "plan_json": json.dumps(plan), "source": "import",
        "plan_name": plan["name"],
        "include_day": [d["date"] for d in plan["days"]]},
        follow_redirects=False)
    assert resp.status_code == 200
    assert "did not pass validation" in resp.text
    assert db.get_training_plan(user["id"]) is None


def test_import_multiple_ramp_jumps_each_warned(client, monkeypatch):
    user = _register(client)
    set_units(user["id"], "mi")
    # 10 mi -> 15 mi (+50%) -> 22 mi (+47%): two jumps.
    plan = _ramp_plan([16.09, 24.135, 35.41])
    monkeypatch.setattr(
        main, "translate_plan_text",
        lambda text, start, validate=False: (plan, ""))
    resp = client.post("/plan/import", data={
        "plan_text": "10, 15, 22 mile weeks",
        "start_date": _next_monday().isoformat()})
    assert resp.status_code == 200
    assert "Week 2 jumps from 10.0 mi to 15.0 mi (+50%)" in resp.text
    assert "Week 3 jumps from 15.0 mi to 22.0 mi (+47%)" in resp.text
    assert "Confirm plan" in resp.text


def test_import_gradual_build_no_ramp_warning(client, monkeypatch):
    _register(client)
    plan = _ramp_plan([24.135, 27.0, 30.0])  # +12%, +11%
    monkeypatch.setattr(
        main, "translate_plan_text",
        lambda text, start, validate=False: (plan, ""))
    resp = client.post("/plan/import", data={
        "plan_text": "gradual coach build, three weeks",
        "start_date": _next_monday().isoformat()})
    assert resp.status_code == 200
    assert "jumps from" not in resp.text
    assert "Build me an AI plan" not in resp.text
    assert "did not pass validation" not in resp.text
    assert "Confirm plan" in resp.text


def test_translate_short_label_mismatch_normalized_with_note():
    # Labeled 2 weeks, workouts cover 1: reconciled down with a note.
    reply = dict(_span_plan(2, 5), import_notes="")
    out, notes = translate_plan_text(
        "one week coach plan", _next_monday(), api_key="test-key",
        http_client=_openai_client([], reply))
    assert out["weeks"] == 1
    assert "set to 1 week" in notes
    assert "labeled it 2 weeks" in notes
    # Labeled 1 week, workouts cover 2: reconciled up with a note.
    reply = dict(_span_plan(1, 12), import_notes="")
    out, notes = translate_plan_text(
        "two week coach plan", _next_monday(), api_key="test-key",
        http_client=_openai_client([], reply))
    assert out["weeks"] == 2
    assert "set to 2 weeks" in notes
    assert "labeled it 1 week" in notes


def _one_week_plan(name, start):
    def day(offset, day_name, kind, km, minutes):
        steps = [] if kind == "rest" else [{
            "type": "run", "duration_min": minutes,
            "distance_km": km, "target": None, "repeats": None}]
        return {"date": (start + timedelta(days=offset)).isoformat(),
                "name": day_name, "kind": kind, "sport": "run",
                "duration_min": minutes, "distance_km": km,
                "steps": steps}

    return {"name": name, "weeks": 1,
            "start_date": start.isoformat(),
            "days": [day(0, "Easy run", "easy", 8.0, 45),
                     day(1, "Rest", "rest", None, None),
                     day(2, "Strength", "strength", None, 40),
                     day(4, "Long run", "long", 16.0, 90)]}


def test_one_week_import_review_confirm_calendar_push(client,
                                                      monkeypatch):
    user = _register(client)
    plan = _one_week_plan("This week from coach", date.today())
    monkeypatch.setattr(
        main, "translate_plan_text",
        lambda text, start, validate=False: (plan, ""))
    resp = client.post("/plan/import", data={
        "plan_text": "Mon easy, Tue rest, Wed strength, Fri long",
        "start_date": date.today().isoformat()})
    assert resp.status_code == 200
    assert "Review your plan" in resp.text
    assert "did not pass validation" not in resp.text
    assert "Confirm plan" in resp.text
    assert "1 week," in resp.text
    assert "peak week 24.0" in resp.text
    assert "longest run 16.0" in resp.text
    assert db.get_training_plan(user["id"]) is None

    resp = client.post("/plan/confirm", data={
        "plan_json": json.dumps(plan), "source": "import",
        "plan_name": plan["name"],
        "include_day": [d["date"] for d in plan["days"]]},
        follow_redirects=False)
    assert resp.status_code == 303
    saved = db.get_training_plan(user["id"])
    assert saved["weeks"] == 1
    assert len(db.list_plan_days(user["id"], saved["id"])) == 4

    resp = client.get("/calendar")
    assert "This week from coach" in resp.text
    assert "1 week from" in resp.text
    assert "Week 1" in resp.text
    assert "Week 2" not in resp.text
    assert "Rest day" in resp.text
    assert "Strength - Tsukiyo calendar only" in resp.text

    _save_connection(user["id"])
    fake = _FakeCoros()
    summary = push_plan_to_coros(
        user["id"], client_factory=lambda token: fake)
    assert [d["name"] for d in summary["pushed"]] == [
        "Easy run", "Long run"]
    assert len(summary["rest"]) == 1
    assert len(summary["strength"]) == 1
    assert summary["failed"] == []

    # Week-by-week flow: next week's import replaces this one, and
    # the import page warns pushed workouts stay on COROS.
    resp = client.get("/plan/import")
    assert "One week at a time is fine" in resp.text
    assert "already pushed stay on your COROS calendar" in resp.text
    next_week = _one_week_plan(
        "Next week from coach", date.today() + timedelta(days=7))
    resp = client.post("/plan/confirm", data={
        "plan_json": json.dumps(next_week), "source": "import",
        "plan_name": next_week["name"],
        "include_day": [d["date"] for d in next_week["days"]]},
        follow_redirects=False)
    assert resp.status_code == 303
    saved = db.get_training_plan(user["id"])
    assert saved["name"] == "Next week from coach"
    assert saved["weeks"] == 1
    assert len(db.list_plan_days(user["id"], saved["id"])) == 4


def test_one_week_plan_starting_midweek_no_false_ramp():
    # Regression: ramp/peak grouping used ISO calendar weeks, so a
    # one-week plan starting Saturday split across two calendar
    # weeks and falsely tripped the 30% ramp guard (8 km then
    # 16 km). Plan weeks count from start_date; one week has no
    # prior week and cannot ramp.
    today = date.today()
    saturday = today + timedelta(days=(5 - today.weekday()) % 7)
    plan = _one_week_plan("Saturday start week", saturday)
    reply = dict(plan, import_notes="")
    out, notes = translate_plan_text(
        "one week coach plan", saturday, api_key="test-key",
        http_client=_openai_client([], reply))
    assert out["weeks"] == 1
    assert notes == ""


# ---------------------------------------------------------------------------
# Step-type aliases: incline walks and friends (Dec 12, fourth rejection)
# ---------------------------------------------------------------------------

def _hybrid_plan(step_types_by_offset):
    """Three weeks shaped like Andrew's hybrid calendar: Monday
    walk, Wednesday incline walk, Saturday long run. Step types
    for the walk days come from the caller, as a translator might
    emit them."""
    start = _next_monday()
    days = []
    for week in range(3):
        for offset, name, kind, km, minutes in (
                (0, "Walk 20-30 min", "recovery", None, 25),
                (2, "Incline walk", "recovery", None, 25),
                (5, "Long run", "long", 16.0, 90)):
            day_offset = week * 7 + offset
            step_type = step_types_by_offset.get(
                offset, "run" if kind == "long" else "recovery")
            days.append({
                "date": (start + timedelta(
                    days=day_offset)).isoformat(),
                "name": name, "kind": kind, "sport": "run",
                "duration_min": minutes, "distance_km": km,
                "steps": [{"type": step_type,
                           "duration_min": minutes,
                           "distance_km": km, "target": None,
                           "repeats": None}]})
    return {"name": "Hybrid off-season", "weeks": 3,
            "start_date": start.isoformat(), "days": days}


def test_translate_incline_walk_step_types_mapped_with_note():
    # The fourth Dec 12 live rejection: incline-walk Wednesdays
    # (days 3/10/17 from a Monday start) carried an invalid step
    # type and the whole import rejected.
    reply = dict(_hybrid_plan({0: "Walk", 2: "incline_walk"}),
                 import_notes="")
    # Strict validation alone still rejects it, now echoing the
    # offending value: normalization is import-only.
    with pytest.raises(AIPlanError) as excinfo:
        validate_plan(_hybrid_plan({0: "Walk", 2: "incline_walk"}),
                      min_weeks=1, ramp_as_warning=True)
    assert 'type "incline_walk" must be one of warmup' in \
        str(excinfo.value)
    calls = []
    out, notes = translate_plan_text(
        "hybrid calendar Nov 2 to Dec 31", _next_monday(),
        api_key="test-key",
        http_client=_openai_client(calls, reply))
    types = [day["steps"][0]["type"] for day in out["days"]]
    assert types == ["recovery", "recovery", "run"] * 3
    assert "Step types were mapped" in notes
    assert '"Walk" (3 steps) became "recovery"' in notes
    assert '"incline_walk" (3 steps) became "recovery"' in notes
    assert "check those days before confirming" in notes
    # The prompt now forbids alias types outright.
    system_prompt = calls[0]["messages"][0]["content"]
    assert "Step type must be exactly one of" in system_prompt
    assert "incline walks are recovery steps" in system_prompt
    assert "never a step type" in system_prompt


def test_translate_every_step_type_alias_maps():
    cases = [
        ("walk", "recovery"), ("walking", "recovery"),
        ("hike", "recovery"), ("hiking", "recovery"),
        ("incline", "recovery"), ("incline_walk", "recovery"),
        ("incline-walk", "recovery"), ("Incline Walk", "recovery"),
        ("cross_training", "recovery"),
        ("cross-training", "recovery"),
        ("cross training", "recovery"),
        ("strength", "rest"), ("strength_training", "rest"),
        ("core", "rest"), ("lifting", "rest"),
        ("weights", "rest"), ("gym", "rest"),
        (" Run ", "run"), ("WARMUP", "warmup"),
    ]
    start = _next_monday()
    for alias, expected in cases:
        kind = "strength" if expected == "rest" else "recovery"
        reply = {
            "name": "One week", "weeks": 1,
            "start_date": start.isoformat(),
            "import_notes": "",
            "days": [{
                "date": start.isoformat(), "name": "Session",
                "kind": kind, "sport": "run", "duration_min": 30,
                "distance_km": None,
                "steps": [{"type": alias, "duration_min": 30,
                           "distance_km": None, "target": None,
                           "repeats": None}]}]}
        out, notes = translate_plan_text(
            "one week coach plan", start, api_key="test-key",
            http_client=_openai_client([], reply))
        assert out["days"][0]["steps"][0]["type"] == expected, alias
        assert f'became "{expected}"' in notes, alias
        assert "(1 step)" in notes, alias


def test_translate_unknown_step_type_rejected_value_echoed():
    # Yoga is a specific modality, not a walk-family alias: mapping
    # it to recovery would misrepresent the coach's plan, so it
    # stays rejected - with the value echoed for diagnosis.
    reply = dict(_hybrid_plan({2: "yoga"}), import_notes="")
    with pytest.raises(AIPlanError) as excinfo:
        translate_plan_text(
            "hybrid calendar with yoga Wednesdays", _next_monday(),
            api_key="test-key",
            http_client=_openai_client([], reply))
    message = str(excinfo.value)
    assert 'type "yoga" must be one of warmup, run, recovery' in \
        message
    # Kind and sport errors echo their values the same way.
    plan = _hybrid_plan({})
    plan["days"][0]["kind"] = "sprint"
    plan["days"][0]["sport"] = "swim"
    with pytest.raises(AIPlanError) as excinfo:
        validate_plan(plan, min_weeks=1, ramp_as_warning=True)
    message = str(excinfo.value)
    assert 'kind "sprint" must be one of' in message
    assert 'sport "swim" must be one of' in message


def test_import_incline_walk_review_confirm_present(
        client, monkeypatch):
    _register(client)
    reply = dict(_hybrid_plan({0: "walk", 2: "incline_walk"}),
                 import_notes="Incline settings vary by week.")
    monkeypatch.setattr(
        main, "translate_plan_text",
        lambda text, start, validate=False: translate_plan_text(
            text, start, api_key="test-key",
            http_client=_openai_client([], reply),
            validate=validate))
    resp = client.post("/plan/import", data={
        "plan_text": "Mon walk, Wed incline walk, Sat long run",
        "start_date": _next_monday().isoformat()})
    assert resp.status_code == 200
    assert "Check these before confirming" in resp.text
    assert "Step types were mapped" in resp.text
    assert "became" in resp.text and "recovery" in resp.text
    assert "Incline settings vary by week." in resp.text
    assert "did not pass validation" not in resp.text
    assert "Confirm plan" in resp.text


def test_ai_door_alias_step_type_still_rejected(client):
    # AI-generated plans never pass through import normalization:
    # an alias step type hard-rejects at strict validation and at
    # the AI confirm door, value echoed.
    plan = _good_plan()
    plan["days"][0]["steps"][0]["type"] = "walk"
    with pytest.raises(AIPlanError) as excinfo:
        validate_plan(plan)
    assert 'type "walk" must be one of' in str(excinfo.value)
    user = _register(client)
    resp = client.post("/plan/confirm", data={
        "plan_json": json.dumps(plan), "source": "ai",
        "plan_name": plan["name"],
        "include_day": [d["date"] for d in plan["days"]]},
        follow_redirects=False)
    assert resp.status_code == 200
    assert "did not pass validation" in resp.text
    assert "walk" in resp.text
    assert db.get_training_plan(user["id"]) is None


def test_translate_no_alias_no_mapping_note():
    reply = dict(_span_plan(1, 5), import_notes="")
    out, notes = translate_plan_text(
        "one week coach plan", _next_monday(), api_key="test-key",
        http_client=_openai_client([], reply))
    assert notes == ""
    assert "Step types were mapped" not in notes
