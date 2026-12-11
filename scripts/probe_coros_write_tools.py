"""Live probe: pull the COROS MCP write-tool schemas from the real server.

Why this exists: COROS's public docs name the write tools
(createSingleWorkout, createScheduledWorkout, scheduleWorkout,
createTrainingPlan, ...) and their limits, but they do NOT publish the
`course` object schema (sections, step types, targets) or the
planInfo/phaseInfo shapes. COROS's own skill doc says the same thing:
inspect the live tool description before each unfamiliar write tool,
and never guess fields. The schema lives only in the server's
tools/list inputSchema, which requires a bearer token (verified Dec
10, 2026: unauthenticated initialize returns 401).

Run on your own machine, from the repo root, with your own local
COROS connection (start the local server and connect COROS in
Settings first, if you have not connected locally yet):

    venv\\Scripts\\python.exe scripts\\probe_coros_write_tools.py

What it does (read-only against your account, except a token refresh,
which the sync already does routinely):
  1. Finds your stored COROS connection and refreshes the access
     token if it is expired (same code path as a sync).
  2. Calls tools/list and saves the full inputSchema + description
     for every write tool to coros_write_tools_schema.json.
  3. Calls queryWorkoutLibrary (running) and queryWorkoutDetails on
     your first library workout, and saves the returned course JSON
     to coros_example_course.json - the official docs' recommended
     way to learn the course shape ("start from the returned
     course JSON").

Nothing is created, scheduled, or changed in your COROS account.
Your access token is never printed or written to any file. Paste the
JSON files back (or their contents) and the write methods can be
built against the real wire format.
"""

import argparse
import json
import sys
from pathlib import Path

# Running by path (python scripts/probe_coros_write_tools.py) puts
# scripts/ on sys.path, not the repo root, so "from app import ..."
# fails. Put the repo root first so both invocation styles work.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import coros_sync, db
from app.coros_mcp import CorosMcpClient, CorosMcpError

WRITE_TOOLS = [
    "createSingleWorkout",
    "createScheduledWorkout",
    "scheduleWorkout",
    "createTrainingPlan",
    "updateTrainingPlan",
    "updateWorkoutDetails",
    "updateScheduledWorkout",
    "queryWorkoutLibrary",
    "queryWorkoutDetails",
    "queryTrainingSchedule",
]

SCHEMA_FILE = "coros_write_tools_schema.json"
LIBRARY_FILE = "coros_workout_library.json"
DETAILS_FILE = "coros_workout_details.json"
COURSE_FILE = "coros_example_course.json"


def _dicts(obj):
    """Yield every dict in a nested JSON value, depth-first."""
    if isinstance(obj, dict):
        yield obj
        for value in obj.values():
            yield from _dicts(value)
    elif isinstance(obj, list):
        for item in obj:
            yield from _dicts(item)


def _first_with_key(obj, key):
    """First value found under `key` anywhere in obj, or None."""
    for d in _dicts(obj):
        if key in d:
            return d[key]
    return None


def _search_result(result, key):
    """First value found under `key` in a tools/call result:
    structuredContent first, then JSON-parsed text blocks."""
    structured = result.get("structuredContent")
    if isinstance(structured, dict):
        value = _first_with_key(structured, key)
        if value is not None:
            return value
    for block in result.get("content", []) or []:
        if isinstance(block, dict) and block.get("type") == "text":
            try:
                parsed = json.loads(block.get("text", ""))
            except (ValueError, TypeError):
                continue
            value = _first_with_key(parsed, key)
            if value is not None:
                return value
    return None


def extract_tool_schemas(tools, names):
    """{name: {"description", "inputSchema"} or None} for each wanted tool.

    `tools` is the list from a tools/list result. A tool the server
    does not expose maps to None - that itself is a finding, not an
    error.
    """
    by_name = {}
    for tool in tools or []:
        if isinstance(tool, dict) and isinstance(tool.get("name"), str):
            by_name[tool["name"]] = {
                "description": tool.get("description"),
                "inputSchema": tool.get("inputSchema"),
            }
    return {name: by_name.get(name) for name in names}


def find_course(details_result):
    """The `course` object out of a queryWorkoutDetails result, or None.

    Best effort: the result shape is unpublished, so this looks for a
    "course" dict in structuredContent first, then in JSON-parsed
    text content. When nothing is found the probe still saves the raw
    result, so the shape can be read by hand.
    """
    course = _search_result(details_result, "course")
    return course if isinstance(course, dict) else None


def find_workout_id(library_result):
    """The first library workout id, or None.

    Looks for a "workoutId" value (the identifier queryWorkoutDetails
    takes, per the Tool Guide). A plain "id" is deliberately NOT used:
    it could be a plan id or anything else.
    """
    value = _search_result(library_result, "workoutId")
    if value is None:
        return None
    return str(value)


def _write(out_dir, filename, payload):
    path = Path(out_dir) / filename
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, ensure_ascii=True)
        handle.write("\n")
    return path


def run_probe(client, out_dir):
    """Run the probe against an initialized client. Writes the JSON
    files into out_dir and returns a summary dict. A single failed
    call never raises - it is recorded in the summary and the probe
    moves on, so one missing tool cannot hide the rest."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    summary = {"tools": {}, "library": {}, "course": {}}
    try:
        tools = client.list_tools()
    except CorosMcpError as exc:
        summary["tools"] = {"error": str(exc)}
        tools = None
    if tools is not None:
        schemas = extract_tool_schemas(tools, WRITE_TOOLS)
        _write(out_dir, SCHEMA_FILE, schemas)
        summary["tools"] = {
            name: ("present" if entry is not None else "ABSENT")
            for name, entry in schemas.items()
        }
    try:
        library = client.call_tool("queryWorkoutLibrary", {"sportType": 1})
    except CorosMcpError as exc:
        summary["library"] = {"error": str(exc)}
        library = None
    if library is not None:
        _write(out_dir, LIBRARY_FILE, library)
        workout_id = find_workout_id(library)
        summary["library"] = {"workout_id": workout_id}
        if workout_id is not None:
            try:
                details = client.call_tool(
                    "queryWorkoutDetails", {"workoutId": workout_id})
            except CorosMcpError as exc:
                summary["course"] = {"error": str(exc)}
                details = None
            if details is not None:
                _write(out_dir, DETAILS_FILE, details)
                course = find_course(details)
                if course is not None:
                    _write(out_dir, COURSE_FILE, {"course": course})
                else:
                    _write(out_dir, COURSE_FILE, {
                        "course": None,
                        "note": ("No course object found in the details "
                                 "result; read " + DETAILS_FILE + " by hand."),
                    })
                summary["course"] = {"found": course is not None}
    return summary


def find_connected_user_id():
    """First user id with a stored COROS connection, or None."""
    conn = db.get_connection()
    row = conn.execute(
        "SELECT user_id FROM coros_connections ORDER BY user_id LIMIT 1"
    ).fetchone()
    conn.close()
    return row[0] if row else None


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Probe the COROS MCP write-tool schemas (read-only).")
    parser.add_argument("--user-id", type=int, default=None,
                        help="Local user id with the COROS connection "
                             "(default: first connected user).")
    parser.add_argument("--out-dir", default=".",
                        help="Where to write the JSON files (default: .).")
    args = parser.parse_args(argv)
    user_id = args.user_id or find_connected_user_id()
    if user_id is None:
        print("No COROS connection stored locally. Start the local server "
              "(venv\\Scripts\\python.exe -m uvicorn app.main:app --reload), "
              "connect COROS in Settings, then run this again.")
        return 1
    connection = db.get_coros_connection(user_id)
    if connection is None:
        print(f"No readable COROS tokens for user {user_id}. If you "
              "connected COROS, TOKEN_ENCRYPTION_KEY may be missing from "
              "your local environment - the sync needs it too. Set the key "
              "and reconnect in Settings, then run this again.")
        return 1
    try:
        token = coros_sync._ensure_access_token(connection)
    except coros_sync.CorosSyncError as exc:
        print(f"Could not get a valid COROS access token: {exc}")
        return 1
    client = CorosMcpClient(token)
    try:
        client.initialize()
        summary = run_probe(client, args.out_dir)
    except CorosMcpError as exc:
        print(f"COROS call failed: {exc}")
        return 1
    finally:
        client.close()
    out_dir = Path(args.out_dir).resolve()
    print(f"Probe done. Files written to {out_dir}:")
    print("  " + SCHEMA_FILE)
    if (out_dir / LIBRARY_FILE).exists():
        print("  " + LIBRARY_FILE)
    if (out_dir / DETAILS_FILE).exists():
        print("  " + DETAILS_FILE)
    if (out_dir / COURSE_FILE).exists():
        print("  " + COURSE_FILE)
    print(json.dumps(summary, indent=2))
    print("Paste the JSON files back to continue the build.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
