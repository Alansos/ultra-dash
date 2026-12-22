"""Coach-plan import: paste or upload a plan, get a validated plan.

A coach sends a PDF, a spreadsheet, or plain text. This module turns
that file into text with hard bounds (the parser-amplification lesson
from the Dec 11 security audit: every parser here has a size, page,
row, and output cap, and oversized input is rejected with a plain
message instead of being read into memory whole), then sends ONLY
that plan text to OpenAI to translate into the Slice A plan format.
The reply goes through ai_plan.validate_plan with the import floor
(1-16 weeks: many coaches send one week at a time) and the ramp
guard as a warning, not a rejection: a coach's deliberate big week
is theirs to prescribe, and the review page flags the jump for the
athlete to confirm with eyes open. Known step-type aliases a
translator emits for real coach workouts (walk, incline walk,
strength) map deterministically to schema step types with a review
note; unknown types still reject. AI-generated plans keep their
4-week floor and the hard ramp guard; every other validation rule
is shared.

Privacy: the imported plan text itself goes to OpenAI - that is the
user's own plan content and translation is impossible without it. No
GPS, activity, account, or profile data goes with it.

Anything the translator cannot map cleanly (weeks beyond the 16-week
cap, unclear workouts, missing dates) must come back in the reply's
"import_notes" field and is shown to the user at review. Nothing is
silently dropped or guessed.
"""

import csv
import io
import os
import zipfile
from datetime import date
from xml.etree import ElementTree

import httpx

from app.ai_plan import (AIPlanError, AIPlanNotConfigured, MAX_WEEKS,
                         MIN_IMPORT_WEEKS, MODEL, OPENAI_API_URL,
                         STEP_TYPES, call_openai_for_plan,
                         validate_plan)
from app.workout_course import classify_target_text

# Bounds. A coach plan is a few pages or a few hundred spreadsheet
# rows; anything past these caps is not a training plan.
MAX_IMPORT_FILE_BYTES = 5 * 1024 * 1024
MAX_IMPORT_TEXT_CHARS = 60000
MAX_PDF_PAGES = 60
MAX_SPREADSHEET_ROWS = 2000
MAX_SPREADSHEET_SHEETS = 5
MAX_CELLS_PER_ROW = 40
MAX_ZIP_ENTRIES = 200
MAX_ZIP_UNCOMPRESSED_BYTES = 20 * 1024 * 1024
TIMEOUT_S = 90
# Same ceiling as AI generation: a 16-week translated plan plus
# reasoning tokens must not truncate mid-JSON.
MAX_COMPLETION_TOKENS = 16000

SUPPORTED_EXTENSIONS = (".txt", ".md", ".text", ".csv", ".tsv",
                        ".pdf", ".xlsx", ".docx")

IMPORT_SYSTEM_PROMPT = (
    "You translate a coach's training plan into one JSON object. "
    "Preserve the coach's workouts, order, and intent exactly; do not "
    "invent workouts, do not drop workouts, and do not change the "
    "training. Reply with ONLY one JSON object, no other text, no "
    "markdown, in exactly this shape: "
    "{\"name\": \"plan name\", \"weeks\": <1-16>, "
    "\"start_date\": \"YYYY-MM-DD\", \"import_notes\": \"anything that "
    "did not map cleanly, or an empty string\", "
    "\"days\": [{\"date\": \"YYYY-MM-DD\", "
    "\"name\": \"workout name\", \"kind\": \"easy|long|intervals|tempo|"
    "recovery|strength|rest\", \"sport\": \"run|cycle|trail\", "
    "\"duration_min\": <minutes or null>, \"distance_km\": <km or null>, "
    "\"steps\": [{\"type\": \"warmup|run|recovery|cooldown|interval|rest\", "
    "\"duration_min\": <minutes or null>, \"distance_km\": <km or null>, "
    "\"target\": \"structured intensity target or null\", "
    "\"repeats\": <count or null>}]}]}. "
    "Step target must be null or a structured intensity COROS can "
    "enforce, such as 'Zone 2', '120-135 bpm', '8:00/mi', or "
    "'85-90% LTHR'. Preserve descriptive effort language such as "
    "easy jog, conversational, tempo, threshold, strides, walk, "
    "hike, or RPE in the day name, never in target; do not invent "
    "a zone or pace for it. "
    "Rules: start_date is the date given in the user message, and the "
    "first training week of the source plan starts on that date; map "
    "each source week onto consecutive calendar weeks from there. "
    "One day per date, dates in order. Rest days have kind \"rest\" "
    "and empty steps. Strength or gym days have kind \"strength\". "
    "Step type must be exactly one of warmup, run, recovery, "
    "cooldown, interval, rest - never walk, hike, incline, "
    "cross-training, strength, or core. Walks, hikes, and incline "
    "walks are recovery steps; keep the coach's wording (for "
    "example Incline walk) in the day name. Strength or core is a "
    "day kind, never a step type: a strength-only day has kind "
    "\"strength\" with one rest step for its duration, and a "
    "combined run-plus-strength day keeps its run steps with the "
    "strength work named in the day name and described in "
    "import_notes. "
    "Every other day has at least one step, and every step has a "
    "duration or a distance. All distances in the output are "
    "kilometres: convert miles to kilometres (1 mile = 1.609 km). "
    "Trail-running steps must use distance, not duration, when the "
    "source gives a distance; when the source gives only a duration "
    "for a trail step, keep the duration. Weeks must equal the "
    "number of 7-day blocks from start_date through the last day "
    "you emit, inclusive: floor((last_date - start_date) / 7) + 1. "
    "A partial final week still counts as a week; do not use a "
    "different count of calendar weeks touched in the source. "
    "If you import only a portion of a longer source plan, for "
    "example the weeks from the given start date onward, weeks "
    "counts only the emitted portion from the import start date, "
    "never the source plan's week numbers: a portion covering 3 "
    "emitted weeks is weeks 3 even if the source calls them "
    "weeks 5-7. Say in import_notes which portion you included. "
    "Weeks must be 1-16. A short plan is valid exactly as sent: "
    "many coaches send one week at a time, so a 1-, 2-, or 3-week "
    "source stays 1, 2, or 3 weeks. Never pad a short plan to 4 "
    "weeks and never invent extra weeks or workouts to lengthen "
    "it. If the source plan is longer than 16 weeks, include the "
    "first 16 weeks and say so in import_notes; the rest can be "
    "imported later as a new plan. Anything "
    "unclear, ambiguous, or left out MUST be described in "
    "import_notes so the athlete can check it. Do not give medical "
    "advice."
)


class PlanImportError(ValueError):
    """The uploaded/pasted plan could not be read. User-facing."""


def _check_text_size(text):
    if len(text) > MAX_IMPORT_TEXT_CHARS:
        raise PlanImportError(
            "That plan text is too long to import at once "
            f"({len(text)} characters, limit {MAX_IMPORT_TEXT_CHARS}). "
            "Paste or upload just the training weeks you want, "
            "up to 16 weeks.")
    return text


def _decode_text(data):
    if b"\x00" in data:
        raise PlanImportError(
            "That file does not look like plain text. Upload a PDF, "
            "spreadsheet, CSV, or text file, or paste the plan.")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("latin-1")


def _csv_to_text(data, delimiter):
    text = _decode_text(data)
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    lines = []
    for row in reader:
        if len(lines) >= MAX_SPREADSHEET_ROWS:
            raise PlanImportError(
                "That spreadsheet has too many rows to import "
                f"(limit {MAX_SPREADSHEET_ROWS}). Upload just the "
                "training-plan sheet.")
        cells = [c.strip() for c in row[:MAX_CELLS_PER_ROW]]
        if any(cells):
            lines.append(" | ".join(cells))
    return "\n".join(lines)


def _pdf_to_text(data):
    try:
        from pypdf import PdfReader
        from pypdf.errors import PyPdfError
    except ImportError as exc:  # pragma: no cover - dep is pinned
        raise PlanImportError(
            "PDF import is not available on this server yet. "
            "Paste the plan text instead.") from exc
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise PlanImportError(
                "That PDF is password-protected. Upload an unlocked "
                "copy, or paste the plan text.")
        if len(reader.pages) > MAX_PDF_PAGES:
            raise PlanImportError(
                "That PDF has too many pages to import "
                f"({len(reader.pages)}, limit {MAX_PDF_PAGES}). "
                "Upload just the training-plan pages.")
        parts = []
        total = 0
        for page in reader.pages:
            page_text = page.extract_text() or ""
            total += len(page_text)
            if total > MAX_IMPORT_TEXT_CHARS:
                raise PlanImportError(
                    "That PDF has too much text to import at once. "
                    "Upload just the training-plan pages, up to "
                    "16 weeks.")
            parts.append(page_text)
    except PlanImportError:
        raise
    except Exception as exc:
        raise PlanImportError(
            "Could not read that PDF. It may be a scanned image "
            "with no text layer - paste the plan text instead."
        ) from exc
    return "\n".join(parts)


def _open_zip(data):
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise PlanImportError(
            "Could not read that file. Upload a PDF, spreadsheet "
            "(.xlsx), CSV, or text file, or paste the plan.") from exc
    infos = archive.infolist()
    if len(infos) > MAX_ZIP_ENTRIES:
        raise PlanImportError("That file has too many parts to import.")
    total = sum(info.file_size for info in infos)
    if total > MAX_ZIP_UNCOMPRESSED_BYTES:
        raise PlanImportError(
            "That file expands to too much data to import safely.")
    return archive


def _zip_member(archive, name):
    try:
        return archive.read(name)
    except KeyError:
        return None


def _parse_xml(data, label):
    # Reject DTDs outright: entity expansion is the classic XML
    # amplification trick, and real spreadsheets never need one.
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise PlanImportError(f"Could not read that {label}.")
    try:
        return ElementTree.fromstring(data)
    except ElementTree.ParseError as exc:
        raise PlanImportError(f"Could not read that {label}.") from exc


def _local_name(tag):
    return tag.rsplit("}", 1)[-1]


def _xlsx_to_text(data):
    archive = _open_zip(data)
    shared = []
    shared_data = _zip_member(archive, "xl/sharedStrings.xml")
    if shared_data is not None:
        root = _parse_xml(shared_data, "spreadsheet")
        for item in root:
            if _local_name(item.tag) != "si":
                continue
            shared.append("".join(
                node.text or "" for node in item.iter()
                if _local_name(node.tag) == "t"))
            if len(shared) > MAX_SPREADSHEET_ROWS * MAX_CELLS_PER_ROW:
                raise PlanImportError(
                    "That spreadsheet is too large to import.")
    sheet_names = sorted(
        name for name in archive.namelist()
        if name.startswith("xl/worksheets/sheet")
        and name.endswith(".xml"))
    if not sheet_names:
        raise PlanImportError(
            "Could not find any sheets in that spreadsheet.")
    if len(sheet_names) > MAX_SPREADSHEET_SHEETS:
        raise PlanImportError(
            "That spreadsheet has too many sheets to import "
            f"(limit {MAX_SPREADSHEET_SHEETS}). Upload just the "
            "training-plan sheet.")
    lines = []
    for sheet_name in sheet_names:
        root = _parse_xml(archive.read(sheet_name), "spreadsheet")
        for row in root.iter():
            if _local_name(row.tag) != "row":
                continue
            if len(lines) >= MAX_SPREADSHEET_ROWS:
                raise PlanImportError(
                    "That spreadsheet has too many rows to import "
                    f"(limit {MAX_SPREADSHEET_ROWS}). Upload just "
                    "the training-plan sheet.")
            cells = []
            for cell in row:
                if _local_name(cell.tag) != "c":
                    continue
                if len(cells) >= MAX_CELLS_PER_ROW:
                    break
                cell_type = cell.get("t")
                value = ""
                for child in cell:
                    child_name = _local_name(child.tag)
                    if child_name == "v":
                        value = child.text or ""
                    elif child_name == "is":
                        value = "".join(
                            node.text or "" for node in child.iter()
                            if _local_name(node.tag) == "t")
                if cell_type == "s" and value:
                    try:
                        value = shared[int(value)]
                    except (ValueError, IndexError):
                        value = ""
                cells.append(value.strip())
            if any(cells):
                lines.append(" | ".join(cells))
    return "\n".join(lines)


def _docx_to_text(data):
    archive = _open_zip(data)
    document = _zip_member(archive, "word/document.xml")
    if document is None:
        raise PlanImportError("Could not read that document.")
    root = _parse_xml(document, "document")
    lines = []
    for para in root.iter():
        if _local_name(para.tag) != "p":
            continue
        text = "".join(
            node.text or "" for node in para.iter()
            if _local_name(node.tag) == "t")
        if text.strip():
            lines.append(text.strip())
        if len(lines) > MAX_SPREADSHEET_ROWS:
            raise PlanImportError(
                "That document is too long to import at once.")
    return "\n".join(lines)


def extract_plan_text(filename, data):
    """Uploaded file bytes -> plan text, with hard bounds.

    Dispatches on extension: text, CSV/TSV, PDF, XLSX, DOCX.
    Raises PlanImportError with a plain message for anything
    oversized, unsupported, or unreadable. Never returns more than
    MAX_IMPORT_TEXT_CHARS characters."""
    if data is None or not data:
        raise PlanImportError("That file was empty.")
    if len(data) > MAX_IMPORT_FILE_BYTES:
        raise PlanImportError(
            "That file is too big to import "
            f"(limit {MAX_IMPORT_FILE_BYTES // (1024 * 1024)} MB). "
            "Upload just the training-plan pages or sheet.")
    name = (filename or "").lower()
    if name.endswith((".txt", ".md", ".text")):
        text = _decode_text(data)
    elif name.endswith(".csv"):
        text = _csv_to_text(data, ",")
    elif name.endswith(".tsv"):
        text = _csv_to_text(data, "\t")
    elif name.endswith(".pdf"):
        text = _pdf_to_text(data)
    elif name.endswith(".xlsx"):
        text = _xlsx_to_text(data)
    elif name.endswith(".docx"):
        text = _docx_to_text(data)
    else:
        raise PlanImportError(
            "That file type is not supported for plan import. "
            "Upload a PDF, spreadsheet (.xlsx), CSV, Word document, "
            "or text file - or paste the plan text.")
    text = (text or "").strip()
    if len(text) < 20:
        raise PlanImportError(
            "Could not find plan text in that file. If it is a "
            "scanned image, paste the plan text instead.")
    return _check_text_size(text)


def clean_pasted_text(text):
    """Pasted plan text, checked against the same bounds."""
    text = (text or "").strip()
    if len(text) < 20:
        raise PlanImportError(
            "Paste the training plan first - the workouts your "
            "coach sent, in whatever format, even just one week.")
    return _check_text_size(text)


# Step-type aliases a translator emits for real coach workouts that
# the schema has no step type for. Mapping these is deterministic,
# not guessing: a walk, hike, or incline walk is a low-intensity
# recovery step in this schema (the coach's wording stays in the
# day name), and generic cross-training the coach labeled as such
# is the same bucket. Strength/core/lifting is a day KIND
# (kind="strength", calendar-only, skipped on COROS push), never a
# step type; such a step maps to "rest", the schema's non-running
# placeholder, which keeps its duration visible on the calendar
# without inventing a run. Dropping the step instead would break
# the non-rest-day-needs-a-step rule and lose the duration.
# Anything not listed here (yoga, swim, bike, ...) stays rejected
# with the offending value echoed: a specific modality mapped to
# recovery would misrepresent the coach's plan, and the prompt
# tells the translator to describe such work in import_notes.
_STEP_TYPE_ALIASES = {
    "walk": "recovery",
    "walking": "recovery",
    "hike": "recovery",
    "hiking": "recovery",
    "incline": "recovery",
    "incline_walk": "recovery",
    "incline_walking": "recovery",
    "cross_training": "recovery",
    "strength": "rest",
    "strength_training": "rest",
    "core": "rest",
    "lifting": "rest",
    "weights": "rest",
    "gym": "rest",
}


def _step_type_key(value):
    """A step type normalized for alias matching: case, surrounding
    whitespace, hyphens, and spaces do not matter ("Walk",
    " incline-walk ", "cross training" all match)."""
    key = value.strip().lower().replace("-", "_").replace(" ", "_")
    while "__" in key:
        key = key.replace("__", "_")
    return key.strip("_")


def _normalize_import_descriptive_targets(plan, notes):
    """Move descriptive effort targets out of step.target.

    Coach wording such as "easy jog" is intent, not a COROS
    intensity. Preserve it in the day name when it is not already
    there, set target to null, and report the change for review.
    Structured targets stay; unknown targets stay for validation
    to reject rather than being silently weakened."""
    if not isinstance(plan, dict):
        return notes
    days = plan.get("days")
    if not isinstance(days, list):
        return notes
    examples = []
    count = 0
    for day in days:
        if not isinstance(day, dict):
            continue
        if day.get("kind") in ("strength", "rest"):
            continue
        steps = day.get("steps")
        if not isinstance(steps, list):
            continue
        for step in steps:
            if not isinstance(step, dict):
                continue
            target = step.get("target")
            if classify_target_text(target) != "descriptive":
                continue
            wording = target.strip()
            step["target"] = None
            count += 1
            if wording not in examples and len(examples) < 3:
                examples.append(wording)
            name = day.get("name")
            if isinstance(name, str) and name.strip():
                if wording.lower() not in name.lower():
                    candidate = f"{name.strip()} - {wording}"
                    if len(candidate) <= 100:
                        day["name"] = candidate
    if not count:
        return notes
    step_word = "step" if count == 1 else "steps"
    shown = ", ".join(f'"{example}"' for example in examples)
    note = (
        f"Descriptive effort targets ({shown}; {count} {step_word}) "
        "were kept as day-name guidance with no COROS intensity "
        "target invented. Check those days before confirming.")
    return f"{note} {notes}".strip()[:2000]


def _normalize_import_step_types(plan, notes):
    """Map known step-type aliases to schema step types, with a
    visible review note. Import door only: AI-generated plans never
    pass through here and keep strict validation.

    The Dec 12 live failure: Andrew's hybrid calendar has incline
    walks every Wednesday; the translator emitted an invalid step
    type for them (days 3/10/17) and the whole import rejected.
    The prompt now forbids alias types, but prompt alone is not a
    guarantee, so known aliases reconcile deterministically here
    and the note tells the athlete exactly what changed. Unknown
    types are left untouched for validate_plan to reject with the
    offending value echoed."""
    if not isinstance(plan, dict):
        return notes
    days = plan.get("days")
    if not isinstance(days, list):
        return notes
    mapped = {}
    order = []
    for day in days:
        if not isinstance(day, dict):
            continue
        steps = day.get("steps")
        if not isinstance(steps, list):
            continue
        for step in steps:
            if not isinstance(step, dict):
                continue
            raw = step.get("type")
            if not isinstance(raw, str) or raw in STEP_TYPES:
                continue
            key = _step_type_key(raw)
            if key in STEP_TYPES:
                target = key
            else:
                target = _STEP_TYPE_ALIASES.get(key)
            if target is None:
                continue
            step["type"] = target
            label = (key, target)
            if label not in mapped:
                mapped[label] = [raw.strip()[:40], 0]
                order.append(label)
            mapped[label][1] += 1
    if not order:
        return notes
    parts = []
    for label in order:
        shown, count = mapped[label]
        step_word = "step" if count == 1 else "steps"
        parts.append(
            f'"{shown}" ({count} {step_word}) became "{label[1]}"')
    note = (
        "Step types were mapped to Tsukiyo step types: "
        + "; ".join(parts)
        + ". The coach's wording stays in the day names - check "
          "those days before confirming.")
    return f"{note} {notes}".strip()[:2000]


def _normalize_import_weeks(plan, notes):
    """Reconcile the translator's weeks label with the emitted days.

    On the import door the emitted days are the truth and the weeks
    label is metadata. Translators get the label wrong in both
    directions: counting the source document's calendar weeks for a
    plan ending mid-week, or keeping source week numbers when only
    a portion of a longer plan is emitted (the Dec 12 live failure:
    labeled 7 weeks, Dec 14-31 workouts covering 3). A hard
    rejection just sends the athlete back to re-roll the translator,
    so set weeks to the span the emitted days actually cover, for
    any mismatch size, and flag it for review: the day-by-day
    review plus this note is the check against silent truncation.
    Both the label and the span must be within 1-16: a span past
    the cap keeps the first-16 guidance path, and AI-generated
    plans never pass through here."""
    if not isinstance(plan, dict):
        return notes
    weeks = plan.get("weeks")
    days = plan.get("days")
    if type(weeks) is not int or not isinstance(days, list) \
            or not days:
        return notes
    try:
        start = date.fromisoformat(plan.get("start_date") or "")
        dates = [date.fromisoformat(day.get("date") or "")
                 for day in days if isinstance(day, dict)]
    except ValueError:
        return notes
    if len(dates) != len(days) or min(dates) < start:
        return notes
    actual_weeks = (max(dates) - start).days // 7 + 1
    if actual_weeks == weeks \
            or not MIN_IMPORT_WEEKS <= actual_weeks <= MAX_WEEKS \
            or not MIN_IMPORT_WEEKS <= weeks <= MAX_WEEKS:
        return notes
    plan["weeks"] = actual_weeks
    actual_word = "week" if actual_weeks == 1 else "weeks"
    labeled_word = "week" if weeks == 1 else "weeks"
    if abs(actual_weeks - weeks) == 1:
        note = (
            f"Plan length was set to {actual_weeks} {actual_word} "
            f"to match the {actual_weeks} {actual_word} of "
            f"workouts in the translated plan (the translator "
            f"labeled it {weeks} {labeled_word}). Check the final "
            f"week before confirming.")
    else:
        note = (
            f"Plan length was set to {actual_weeks} {actual_word} "
            f"to match the workouts in the translated plan (the "
            f"translator labeled it {weeks} {labeled_word}). "
            f"Check the first and last weeks carefully before "
            f"confirming - if workouts are missing, fix the "
            f"source plan and try again.")
    return f"{note} {notes}".strip()[:2000]


def translate_plan_text(plan_text, start_date, api_key=None,
                        http_client=None, today=None, validate=True):
    """Send ONLY the plan text to OpenAI for translation into the
    Slice A plan format. Returns (plan, import_notes).

    Raises AIPlanNotConfigured without a key, AIPlanError on API
    failure or non-JSON reply. With validate=True (default) the plan
    must also pass strict validation or AIPlanError is raised. The
    import route passes validate=False so it can show the parsed
    plan alongside the validation problems at review; it validates
    itself before anything is stored. The notes describe anything
    that did not map cleanly and must be shown to the user."""
    if today is None:
        today = date.today()
    key = api_key or os.environ.get("OPENAI_API_KEY")
    if not key:
        raise AIPlanNotConfigured("OPENAI_API_KEY is not set.")
    if isinstance(start_date, date):
        start_text = start_date.isoformat()
    else:
        start_text = str(start_date)
    messages = [
        {"role": "system", "content": IMPORT_SYSTEM_PROMPT},
        {"role": "user", "content": (
            f"Plan start date: {start_text}\n\n"
            "Coach's plan to translate:\n\n" + plan_text)},
    ]
    plan = call_openai_for_plan(
        messages, key, http_client=http_client, timeout=TIMEOUT_S,
        max_completion_tokens=MAX_COMPLETION_TOKENS,
        include_import_notes=True,
        unreadable_message=(
            "The plan translation did not come back as structured "
            "data. Try again, or paste a cleaner copy of the plan."))
    notes = ""
    if isinstance(plan, dict):
        raw_notes = plan.pop("import_notes", "")
        if isinstance(raw_notes, str):
            notes = raw_notes.strip()[:2000]
    notes = _normalize_import_descriptive_targets(plan, notes)
    notes = _normalize_import_step_types(plan, notes)
    notes = _normalize_import_weeks(plan, notes)
    if validate:
        plan = validate_plan(plan, today=today,
                             min_weeks=MIN_IMPORT_WEEKS,
                             ramp_as_warning=True)
    return plan, notes
