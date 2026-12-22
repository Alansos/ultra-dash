"""Convert Tsukiyo workout steps into COROS MCP course objects.

The wire shape and every validation rule here come from the live
COROS tools/list schema captured from Alan's account on Dec 11, 2026
(createSingleWorkout / createScheduledWorkout). COROS does not publish
that schema in its public docs, so this module deliberately rejects
anything the captured schema does not define instead of guessing.

Tsukiyo step shape (Slice A's shape, extended for the builder):

    {"type": "warmup|training|run|interval|recovery|rest|cooldown",
     "duration_s": int, "duration_min": number,
     "distance_m": int, "distance_km": number, "climb_m": int,
     "free": bool, "repeats": int,
     "intensity": {"metric": "heart_rate|pace|effort_percent|power",
                   "zone": int,
                   "percent_start": int, "percent_end": int,
                   "value_start": int, "value_end": int},
     "target": "legacy text target, e.g. 'Zone 2' or '150-160 bpm'"}

Only one preset target is sent per section. When an AI-plan step has
both duration and distance, duration wins for running/cycling (the
watch countdown is the structure; the distance is an estimate) and
distance wins for trail running, where COROS does not allow time
targets. The builder always stores exactly one target, plus
target_mode when the choice matters.
"""

import math
import re
from datetime import date, timedelta


class WorkoutCourseError(ValueError):
    """A workout cannot be represented as a valid COROS course."""


SPORT_TYPES = {
    "run": 1,
    "running": 1,
    "cycle": 2,
    "cycling": 2,
    "bike": 2,
    "trail": 5,
    "trail_run": 5,
    "trail_running": 5,
}
SPORT_NAMES = {1: "running", 2: "cycling", 5: "trail running"}

SECTION_TYPES = {
    "warmup": 1,
    "training": 2,
    "run": 2,
    "interval": 2,
    "recovery": 3,
    "rest": 3,
    "cooldown": 4,
}
SECTION_NAMES = {1: "warmup", 2: "training", 3: "recovery",
                 4: "cooldown"}

# targetType: 1 distance m, 2 time s, 3 climb m, 4 free mode.
ALLOWED_TARGETS = {
    1: (1, 2, 4),
    2: (1, 2, 4),
    5: (1, 3, 4),
}
TARGET_NAMES = {1: "distance", 2: "time", 3: "climb", 4: "free"}

# intensityType: 1 heart rate, 2 pace, 3 % effort threshold pace,
# 4 power.
INTENSITY_TYPES = {
    "heart_rate": 1,
    "hr": 1,
    "pace": 2,
    "effort_percent": 3,
    "effort": 3,
    "power": 4,
}
ALLOWED_INTENSITY = {
    1: (1, 2, 4),
    2: (1, 4),
    5: (1, 2, 3, 4),
}
INTENSITY_NAMES = {
    1: "heart rate",
    2: "pace",
    3: "% effort threshold pace",
    4: "power",
}

COURSE_KEYS = {"courseName", "courseDescription", "sections",
               "sportType"}
SECTION_KEYS = {
    "sectionType", "targetType", "targetValue", "intensityType",
    "sectionIntensity", "intensityPercentStart", "intensityPercentEnd",
    "intensityValueStart", "intensityValueEnd", "intervalGroup",
    "repeats", "sets",
}
INTENSITY_FORMAT_KEYS = {
    "sectionIntensity", "intensityPercentStart", "intensityPercentEnd",
    "intensityValueStart", "intensityValueEnd",
}

MAX_NAME_CHARS = 100
MAX_DESCRIPTION_CHARS = 1000
MAX_REPEATS = 20
MAX_SCHEDULE_DAYS = 90


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _is_num(value):
    return (isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(float(value)))


def _positive_int(value, label):
    if not _is_int(value) or value <= 0:
        raise WorkoutCourseError(f"{label} must be a positive whole number.")
    return value


def sport_type_for(sport):
    """COROS sportType for a Tsukiyo sport name/code."""
    if _is_int(sport) and sport in SPORT_NAMES:
        return sport
    if isinstance(sport, str):
        key = sport.strip().lower().replace("-", "_").replace(" ", "_")
        if key in SPORT_TYPES:
            return SPORT_TYPES[key]
    raise WorkoutCourseError(
        "Sport must be running, cycling, or trail running.")


def _clean_text(value, label, max_chars):
    if not isinstance(value, str) or not value.strip():
        raise WorkoutCourseError(f"{label} is required.")
    text = " ".join(value.strip().split())
    if len(text) > max_chars:
        raise WorkoutCourseError(
            f"{label} must be at most {max_chars} characters.")
    return text


def _target_from_step(step, sport_type, label):
    """(targetType, targetValue or None) for one plain step."""
    mode = step.get("target_mode") or step.get("targetMode")
    if isinstance(mode, str):
        mode = mode.strip().lower()
    free = bool(step.get("free")) or mode == "free"
    duration_s = None
    if step.get("duration_s") is not None:
        duration_s = _positive_int(step["duration_s"],
                                   f"{label} duration")
    elif step.get("duration_min") is not None:
        minutes = step["duration_min"]
        if not _is_num(minutes) or minutes <= 0:
            raise WorkoutCourseError(
                f"{label} duration must be over 0 minutes.")
        duration_s = int(round(float(minutes) * 60))
        if duration_s <= 0:
            raise WorkoutCourseError(
                f"{label} duration is too short.")
    distance_m = None
    if step.get("distance_m") is not None:
        distance_m = _positive_int(step["distance_m"],
                                   f"{label} distance")
    elif step.get("distance_km") is not None:
        km = step["distance_km"]
        if not _is_num(km) or km <= 0:
            raise WorkoutCourseError(
                f"{label} distance must be over 0 km.")
        distance_m = int(round(float(km) * 1000))
        if distance_m <= 0:
            raise WorkoutCourseError(f"{label} distance is too short.")
    climb_m = None
    if step.get("climb_m") is not None:
        climb_m = _positive_int(step["climb_m"], f"{label} climb")

    choices = {}
    if distance_m is not None:
        choices["distance"] = (1, distance_m)
    if duration_s is not None:
        choices["time"] = (2, duration_s)
        choices["duration"] = (2, duration_s)
    if climb_m is not None:
        choices["climb"] = (3, climb_m)

    if free:
        if choices:
            raise WorkoutCourseError(
                f"{label} is open-ended, so it cannot also have a "
                "duration, distance, or climb target.")
        target_type, target_value = 4, None
    elif mode:
        if sport_type == 5 and mode in ("time", "duration"):
            raise WorkoutCourseError(
                f"{label}: COROS trail-running workouts cannot use a "
                "time target. Use distance, climb, or an open-ended "
                "step instead.")
        if sport_type != 5 and mode == "climb":
            raise WorkoutCourseError(
                f"{label}: climb targets are only for trail running.")
        if mode not in choices:
            raise WorkoutCourseError(
                f"{label} needs a {mode} value for its target.")
        target_type, target_value = choices[mode]
    elif sport_type == 5:
        # Trail running has no time target. Climb is the distinctive
        # trail target, then distance. A duration-only trail step is
        # rejected below with a plain explanation.
        if climb_m is not None:
            target_type, target_value = 3, climb_m
        elif distance_m is not None:
            target_type, target_value = 1, distance_m
        elif duration_s is not None:
            raise WorkoutCourseError(
                f"{label}: COROS trail-running workouts cannot use a "
                "time target. Use distance, climb, or an open-ended "
                "step instead.")
        else:
            raise WorkoutCourseError(
                f"{label} needs a distance, climb, or open-ended target.")
    elif duration_s is not None:
        target_type, target_value = 2, duration_s
    elif distance_m is not None:
        target_type, target_value = 1, distance_m
    elif climb_m is not None:
        raise WorkoutCourseError(
            f"{label}: climb targets are only for trail running.")
    else:
        raise WorkoutCourseError(
            f"{label} needs a duration, distance, or open-ended target.")

    if target_type not in ALLOWED_TARGETS[sport_type]:
        raise WorkoutCourseError(
            f"{label}: {TARGET_NAMES[target_type]} targets are not "
            f"allowed for {SPORT_NAMES[sport_type]} workouts.")
    return target_type, target_value


_PACE_RE = re.compile(
    r"(\d{1,2}):(\d{2})(?:\s*-\s*(\d{1,2}):(\d{2}))?\s*/\s*(km|mi)\b",
    re.I)
_HR_RANGE_RE = re.compile(r"(\d{2,3})\s*-\s*(\d{2,3})\s*(?:bpm|hr)\b", re.I)
_HR_ONE_RE = re.compile(r"(?:hr|heart rate)\s*(\d{2,3})\b|(\d{2,3})\s*bpm\b",
                        re.I)
_POWER_RANGE_RE = re.compile(r"(\d{2,4})\s*-\s*(\d{2,4})\s*w(?:atts?)?\b",
                             re.I)
_POWER_ONE_RE = re.compile(r"(\d{2,4})\s*w(?:atts?)?\b", re.I)
_PERCENT_RANGE_RE = re.compile(
    r"(\d{2,3})\s*-\s*(\d{2,3})\s*%\s*"
    r"(lthr|threshold pace|effort threshold pace|effort|threshold)?",
    re.I)
_ZONE_RE = re.compile(
    r"(heart rate|hr|pace|effort threshold pace|effort|power|ftp)?"
    r"\s*zone\s*([1-7])\b", re.I)


_DESCRIPTIVE_TARGET_PHRASES = {
    "aerobic", "aerobic effort", "aerobic pace", "aerobic run",
    "base building", "base effort", "base pace", "by feel",
    "comfortable", "comfortable effort", "comfortable pace",
    "comfortably hard", "controlled hard", "conversational",
    "conversational effort", "conversational pace",
    "conversational run", "cruise effort", "cruise intervals",
    "easy", "easy aerobic", "easy effort", "easy jog",
    "easy jogging", "easy pace", "easy run", "easy running",
    "effort based", "endurance effort", "endurance pace",
    "endurance run", "fartlek", "fast finish", "float",
    "goal effort", "goal pace", "gym", "gym session", "strength",
    "strength session", "core", "lifting", "weights",
    "cross training", "half marathon effort",
    "half marathon pace", "hard but controlled", "hike", "hiking",
    "hike the climbs", "incline walk", "incline walking", "jog",
    "jogging", "long run effort", "long run pace",
    "marathon effort", "marathon pace", "moderate",
    "moderate effort", "moderate pace", "moderately hard",
    "negative split", "no watch", "perceived effort",
    "power hike", "power hiking", "progression",
    "progression run", "race effort", "race pace", "recovery",
    "recovery effort", "recovery jog", "recovery pace",
    "recovery run", "recovery shuffle", "relaxed",
    "relaxed effort", "relaxed pace", "relaxed run",
    "relaxed strides", "run walk", "shakeout", "shakeout jog",
    "shakeout run", "shuffle", "steady", "steady effort",
    "steady pace", "steady run", "stride", "strides",
    "strong", "strong finish", "tempo", "tempo effort",
    "tempo pace", "tempo run", "threshold", "threshold effort",
    "threshold pace", "threshold run", "very easy",
    "very easy jog", "very easy pace", "very easy run",
    "walk", "walking", "walk breaks", "walk the hills",
    "walk the climbs", "5k effort", "5k pace", "10k effort",
    "10k pace",
}
_RPE_TARGET_RE = re.compile(
    r"^(?:rpe|effort|perceived effort)\s*"
    r"\d{1,2}(?:\s+\d{1,2})?$")
_RPE_TARGET_REVERSE_RE = re.compile(
    r"^\d{1,2}(?:\s+\d{1,2})?\s*(?:rpe|effort)$")


def _normalized_target_phrase(text):
    phrase = text.strip().lower().replace("-", " ").replace("/", " ")
    phrase = re.sub(r"[^a-z0-9 ]+", " ", phrase)
    return " ".join(phrase.split())


def classify_target_text(text):
    """Classify a legacy text target for plan validation and push.

    Returns "none", "structured", "descriptive", or "unknown".
    Descriptive targets are common coach language ("easy jog",
    "conversational pace", "RPE 6") that COROS cannot enforce as an
    intensity. They may be preserved as wording, but Tsukiyo must
    not invent a zone or pace for them. Unknown text stays unknown:
    especially maximal or ambiguous instructions are not silently
    downgraded to no target."""
    if text is None:
        return "none"
    if not isinstance(text, str) or not text.strip():
        return "unknown"
    raw = text.strip()
    low = raw.lower()
    if low in ("none", "no target", "no intensity target", "open"):
        return "none"
    percent = _PERCENT_RANGE_RE.search(raw)
    if percent and percent.group(3):
        return "structured"
    if (_PACE_RE.search(raw) or _HR_RANGE_RE.search(raw)
            or _POWER_RANGE_RE.search(raw) or _ZONE_RE.search(raw)
            or _HR_ONE_RE.search(raw) or _POWER_ONE_RE.search(raw)):
        return "structured"
    phrase = _normalized_target_phrase(raw)
    if phrase in _DESCRIPTIVE_TARGET_PHRASES:
        return "descriptive"
    if (_RPE_TARGET_RE.match(phrase)
            or _RPE_TARGET_REVERSE_RE.match(phrase)):
        return "descriptive"
    return "unknown"


def _intensity_from_target_text(text, label):
    """Parse the small set of legacy text targets we can map safely.

    Known descriptive effort language maps to no COROS intensity;
    plan push preserves that wording in the description. Unknown
    text is an error rather than a silently dropped target: the
    athlete would otherwise get a different workout than the one
    shown in Tsukiyo."""
    if text is None:
        return None
    if not isinstance(text, str) or not text.strip():
        raise WorkoutCourseError(f"{label} target must be short text.")
    raw = text.strip()
    low = raw.lower()
    if low in ("none", "no target", "no intensity target", "open"):
        return None
    if classify_target_text(raw) == "descriptive":
        return None
    match = _PACE_RE.search(raw)
    if match:
        start = int(match.group(1)) * 60 + int(match.group(2))
        end = start
        if match.group(3):
            end = int(match.group(3)) * 60 + int(match.group(4))
        if match.group(5).lower() == "mi":
            start = int(round(start / 1.609344))
            end = int(round(end / 1.609344))
        return {"metric": "pace", "value_start": start, "value_end": end}
    match = _HR_RANGE_RE.search(raw)
    if match:
        return {"metric": "heart_rate",
                "value_start": int(match.group(1)),
                "value_end": int(match.group(2))}
    match = _POWER_RANGE_RE.search(raw)
    if match:
        return {"metric": "power",
                "value_start": int(match.group(1)),
                "value_end": int(match.group(2))}
    match = _PERCENT_RANGE_RE.search(raw)
    if match:
        basis = (match.group(3) or "").lower()
        if basis == "lthr":
            metric = "heart_rate"
        elif "effort" in basis:
            metric = "effort_percent"
        elif basis:
            metric = "pace"
        else:
            raise WorkoutCourseError(
                f"{label} percent target needs its basis: %LTHR, "
                "%threshold pace, or %effort threshold pace.")
        return {"metric": metric,
                "percent_start": int(match.group(1)),
                "percent_end": int(match.group(2))}
    match = _ZONE_RE.search(raw)
    if match:
        basis = (match.group(1) or "").lower()
        if basis in ("heart rate", "hr"):
            metric = "heart_rate"
        elif basis == "pace":
            metric = "pace"
        elif "effort" in basis:
            metric = "effort_percent"
        elif basis in ("power", "ftp"):
            metric = "power"
        else:
            # A bare "Zone 2" in a running plan is conventionally a
            # heart-rate zone in Tsukiyo's existing plan language.
            metric = "heart_rate"
        return {"metric": metric, "zone": int(match.group(2))}
    match = _HR_ONE_RE.search(raw)
    if match:
        value = int(match.group(1) or match.group(2))
        return {"metric": "heart_rate", "value_start": value,
                "value_end": value}
    match = _POWER_ONE_RE.search(raw)
    if match:
        value = int(match.group(1))
        return {"metric": "power", "value_start": value,
                "value_end": value}
    raise WorkoutCourseError(
        f"{label} target {raw!r} cannot be sent to COROS as written. "
        "Use a zone, an HR/pace/power range, a common descriptive "
        "effort such as 'easy jog', or no intensity target.")


def _intensity_fields(step, sport_type, label):
    """COROS intensity fields for one plain section (possibly {})."""
    raw = step.get("intensity")
    if raw is None and step.get("target") is not None:
        raw = _intensity_from_target_text(step.get("target"), label)
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise WorkoutCourseError(f"{label} intensity is not valid.")
    metric = raw.get("metric") or raw.get("type")
    if _is_int(metric):
        intensity_type = metric
    elif isinstance(metric, str):
        key = metric.strip().lower().replace("-", "_").replace(" ", "_")
        intensity_type = INTENSITY_TYPES.get(key)
    else:
        intensity_type = None
    if intensity_type not in INTENSITY_NAMES:
        raise WorkoutCourseError(
            f"{label} intensity must be heart rate, pace, "
            "% effort threshold pace, or power.")
    if intensity_type not in ALLOWED_INTENSITY[sport_type]:
        raise WorkoutCourseError(
            f"{label}: {INTENSITY_NAMES[intensity_type]} targets are "
            f"not allowed for {SPORT_NAMES[sport_type]} workouts.")

    zone = raw.get("zone", raw.get("sectionIntensity"))
    percent_start = raw.get("percent_start",
                            raw.get("intensityPercentStart"))
    percent_end = raw.get("percent_end", raw.get("intensityPercentEnd"))
    value_start = raw.get("value_start", raw.get("intensityValueStart"))
    value_end = raw.get("value_end", raw.get("intensityValueEnd"))
    formats = []
    if zone is not None:
        formats.append("zone")
    if percent_start is not None or percent_end is not None:
        formats.append("percent")
    if value_start is not None or value_end is not None:
        formats.append("value")
    if len(formats) != 1:
        raise WorkoutCourseError(
            f"{label} intensity needs exactly one format: a zone, a "
            "percent range, or an absolute range.")

    fields = {"intensityType": intensity_type}
    if formats[0] == "zone":
        if not _is_int(zone):
            raise WorkoutCourseError(f"{label} zone must be a whole number.")
        if intensity_type == 4 and sport_type != 2:
            raise WorkoutCourseError(
                f"{label}: running power uses watts, not zones.")
        max_zone = 7 if intensity_type == 4 else 6
        if not 1 <= zone <= max_zone:
            raise WorkoutCourseError(
                f"{label} zone must be 1-{max_zone}.")
        fields["sectionIntensity"] = zone
    elif formats[0] == "percent":
        if intensity_type == 4:
            raise WorkoutCourseError(
                f"{label}: power targets cannot use percent ranges.")
        if not _is_int(percent_start) or not _is_int(percent_end):
            raise WorkoutCourseError(
                f"{label} percent range needs whole-number start and end.")
        upper = 120 if intensity_type == 1 else 140
        if not 20 <= percent_start < percent_end <= upper:
            raise WorkoutCourseError(
                f"{label} percent range must be 20 to {upper}, with "
                "the start below the end.")
        fields["intensityPercentStart"] = percent_start
        fields["intensityPercentEnd"] = percent_end
    else:
        if intensity_type == 3:
            raise WorkoutCourseError(
                f"{label}: % effort threshold pace uses zones or "
                "percent ranges, not an absolute pace.")
        if not _is_int(value_start) or not _is_int(value_end):
            raise WorkoutCourseError(
                f"{label} intensity range needs whole-number start and end.")
        bounds = {1: (30, 240, "bpm"), 2: (120, 1499, "seconds/km"),
                  4: (10, 2000, "W")}[intensity_type]
        for value in (value_start, value_end):
            if not bounds[0] <= value <= bounds[1]:
                raise WorkoutCourseError(
                    f"{label} {INTENSITY_NAMES[intensity_type]} values "
                    f"must be {bounds[0]}-{bounds[1]} {bounds[2]}.")
        fields["intensityValueStart"] = value_start
        fields["intensityValueEnd"] = value_end
    return fields


def _plain_section(step, sport_type, label, in_group=False):
    if not isinstance(step, dict):
        raise WorkoutCourseError(f"{label} is not a workout step.")
    raw_type = step.get("type") or step.get("section_type")
    if _is_int(raw_type):
        section_type = raw_type
    elif isinstance(raw_type, str):
        section_type = SECTION_TYPES.get(
            raw_type.strip().lower().replace("-", "_").replace(" ", "_"))
    else:
        section_type = None
    if section_type not in SECTION_NAMES:
        raise WorkoutCourseError(
            f"{label} type must be warmup, training, recovery, or cooldown.")
    if in_group and section_type not in (2, 3):
        raise WorkoutCourseError(
            f"{label}: interval groups can only contain training and "
            "recovery steps.")
    target_type, target_value = _target_from_step(step, sport_type, label)
    section = {"sectionType": section_type, "targetType": target_type}
    if target_value is not None:
        section["targetValue"] = target_value
    section.update(_intensity_fields(step, sport_type, label))
    return section


def _repeats_for(step, label):
    repeats = step.get("repeats")
    if repeats is None:
        return 1
    if not _is_int(repeats) or not 1 <= repeats <= MAX_REPEATS:
        raise WorkoutCourseError(
            f"{label} repeats must be a whole number 1-{MAX_REPEATS}.")
    return repeats


def _sections_from_steps(steps, sport_type):
    if not isinstance(steps, list) or not steps:
        raise WorkoutCourseError("Add at least one workout step.")
    sections = []
    i = 0
    while i < len(steps):
        step = steps[i]
        label = f"Step {i + 1}"
        if not isinstance(step, dict):
            raise WorkoutCourseError(f"{label} is not a workout step.")
        raw_type = str(step.get("type") or "").strip().lower()
        if raw_type in ("interval_group", "group"):
            repeats = _repeats_for(step, label)
            members = step.get("sets") or step.get("steps")
            if not isinstance(members, list) or not members:
                raise WorkoutCourseError(
                    f"{label} interval group needs at least one step.")
            sections.append({
                "intervalGroup": True,
                "repeats": repeats,
                "sets": [
                    _plain_section(member, sport_type,
                                   f"{label} set step {j + 1}",
                                   in_group=True)
                    for j, member in enumerate(members)
                ],
            })
            i += 1
            continue

        repeats = _repeats_for(step, label)
        section = _plain_section(step, sport_type, label)
        if repeats == 1:
            sections.append(section)
            i += 1
            continue
        if section["sectionType"] in (1, 4):
            # COROS interval groups cannot hold warmup/cooldown, so a
            # repeated warmup/cooldown is written out in full.
            sections.extend(dict(section) for _ in range(repeats))
            i += 1
            continue
        members = [section]
        # The common builder shape is one repeated training step
        # followed by its recovery step: 4 x (30s stride + 60s jog).
        # A recovery row with its own repeats stays separate.
        if section["sectionType"] == 2 and i + 1 < len(steps):
            nxt = steps[i + 1]
            if isinstance(nxt, dict) and _repeats_for(
                    nxt, f"Step {i + 2}") == 1:
                nxt_type = str(nxt.get("type") or "").strip().lower()
                if nxt_type in ("recovery", "rest"):
                    members.append(_plain_section(
                        nxt, sport_type, f"Step {i + 2}", in_group=True))
                    i += 1
        sections.append({
            "intervalGroup": True,
            "repeats": repeats,
            "sets": members,
        })
        i += 1
    return sections


def _intensity_sentence(sections):
    """Plain-language intensity note COROS asks to see in the
    description, or '' when every step has no intensity target."""
    found = []

    def visit(section):
        if section.get("intervalGroup"):
            for member in section.get("sets") or []:
                visit(member)
            return
        intensity_type = section.get("intensityType")
        if intensity_type is None:
            return
        if "sectionIntensity" in section:
            fmt = "zones"
        elif "intensityPercentStart" in section:
            fmt = "percent ranges"
        else:
            fmt = "ranges"
        item = f"{INTENSITY_NAMES[intensity_type]} {fmt}"
        if item not in found:
            found.append(item)

    for section in sections:
        visit(section)
    if not found:
        return ""
    return "Intensity targets use " + ", ".join(found) + "."


def _default_description(name, sections):
    count = len(sections)
    noun = "step" if count == 1 else "steps"
    text = f"{name}: follow the {count} guided {noun} on your watch."
    sentence = _intensity_sentence(sections)
    if sentence:
        text += " " + sentence
    return text


def build_course(name, description, sport, steps):
    """A COROS course object from Tsukiyo workout fields.

    Raises WorkoutCourseError with a user-facing message for anything
    the live COROS schema forbids. The returned dict contains only
    schema fields: no dayNo, no strengthBodypart, no course-level
    intensity."""
    clean_name = _clean_text(name, "Workout name", MAX_NAME_CHARS)
    sport_type = sport_type_for(sport)
    sections = _sections_from_steps(steps, sport_type)
    if description is None or (isinstance(description, str)
                               and not description.strip()):
        clean_description = _default_description(clean_name, sections)
    else:
        clean_description = _clean_text(
            description, "Workout description", MAX_DESCRIPTION_CHARS)
        sentence = _intensity_sentence(sections)
        if sentence and sentence.lower() not in clean_description.lower():
            clean_description = clean_description.rstrip(".") + ". " + sentence
            if len(clean_description) > MAX_DESCRIPTION_CHARS:
                raise WorkoutCourseError(
                    "Workout description is too long once the intensity "
                    "note is added.")
    course = {
        "sportType": sport_type,
        "courseName": clean_name,
        "courseDescription": clean_description,
        "sections": sections,
    }
    validate_course(course)
    return course


def _validate_plain_section(section, sport_type, label, in_group=False):
    if not isinstance(section, dict):
        raise WorkoutCourseError(f"{label} is not a COROS section.")
    extra = set(section) - SECTION_KEYS
    if extra:
        raise WorkoutCourseError(
            f"{label} has unsupported fields: {', '.join(sorted(extra))}.")
    if section.get("intervalGroup"):
        raise WorkoutCourseError(f"{label} is not a plain section.")
    section_type = section.get("sectionType")
    if not _is_int(section_type) or section_type not in SECTION_NAMES:
        raise WorkoutCourseError(f"{label} has an invalid section type.")
    if in_group and section_type not in (2, 3):
        raise WorkoutCourseError(
            f"{label}: interval groups can only contain training and "
            "recovery steps.")
    target_type = section.get("targetType")
    if not _is_int(target_type) or target_type not in TARGET_NAMES:
        raise WorkoutCourseError(f"{label} must have a target type.")
    if target_type not in ALLOWED_TARGETS[sport_type]:
        raise WorkoutCourseError(
            f"{label}: {TARGET_NAMES[target_type]} targets are not "
            f"allowed for {SPORT_NAMES[sport_type]} workouts.")
    if target_type == 4:
        if section.get("targetValue") not in (None, 0):
            raise WorkoutCourseError(
                f"{label}: an open-ended step cannot have a target value.")
    else:
        _positive_int(section.get("targetValue"), f"{label} target value")
    # Reuse the converter's intensity validation by translating the
    # wire fields back into the step shape.
    if "intensityType" in section or set(section) & INTENSITY_FORMAT_KEYS:
        step = {"intensity": {
            "metric": section.get("intensityType"),
            "zone": section.get("sectionIntensity"),
            "percent_start": section.get("intensityPercentStart"),
            "percent_end": section.get("intensityPercentEnd"),
            "value_start": section.get("intensityValueStart"),
            "value_end": section.get("intensityValueEnd"),
        }}
        _intensity_fields(step, sport_type, label)


def validate_course(course):
    """Check a course dict against the captured COROS schema rules.
    Returns the course unchanged; raises WorkoutCourseError."""
    if not isinstance(course, dict):
        raise WorkoutCourseError("Workout course is not an object.")
    extra = set(course) - COURSE_KEYS
    if extra:
        raise WorkoutCourseError(
            "Workout course has unsupported fields: "
            + ", ".join(sorted(extra)) + ".")
    sport_type = course.get("sportType")
    if not _is_int(sport_type) or sport_type not in SPORT_NAMES:
        raise WorkoutCourseError(
            "Sport must be running, cycling, or trail running.")
    _clean_text(course.get("courseName"), "Workout name", MAX_NAME_CHARS)
    _clean_text(course.get("courseDescription"), "Workout description",
                MAX_DESCRIPTION_CHARS)
    sections = course.get("sections")
    if not isinstance(sections, list) or not sections:
        raise WorkoutCourseError("Add at least one workout step.")
    for i, section in enumerate(sections):
        label = f"Step {i + 1}"
        if not isinstance(section, dict):
            raise WorkoutCourseError(f"{label} is not a COROS section.")
        if section.get("intervalGroup") is True:
            extra = set(section) - {"intervalGroup", "repeats", "sets"}
            if extra:
                raise WorkoutCourseError(
                    f"{label} interval group has unsupported fields: "
                    + ", ".join(sorted(extra)) + ".")
            repeats = section.get("repeats")
            if not _is_int(repeats) or not 1 <= repeats <= MAX_REPEATS:
                raise WorkoutCourseError(
                    f"{label} repeats must be a whole number "
                    f"1-{MAX_REPEATS}.")
            members = section.get("sets")
            if not isinstance(members, list) or not members:
                raise WorkoutCourseError(
                    f"{label} interval group needs at least one step.")
            for j, member in enumerate(members):
                _validate_plain_section(
                    member, sport_type, f"{label} set step {j + 1}",
                    in_group=True)
        elif "intervalGroup" in section:
            raise WorkoutCourseError(
                f"{label}: intervalGroup must be true or absent.")
        else:
            _validate_plain_section(section, sport_type, label)
    return course


def workout_totals(steps):
    """(duration_min, distance_km) totals for the saved-workout row.

    Only preset targets count; open-ended steps are excluded, matching
    COROS's own estimate rule. Either value is None when no step uses
    that target."""
    duration_s = 0
    distance_m = 0
    try:
        sections = _sections_from_steps(steps, 1)
    except WorkoutCourseError:
        # Totals are display metadata; a trail workout's time steps
        # still have a duration worth storing even though COROS will
        # reject the course. Fall back to summing the raw steps.
        sections = None
    if sections is not None:
        def add(section, multiplier=1):
            nonlocal duration_s, distance_m
            if section.get("intervalGroup"):
                for member in section.get("sets") or []:
                    add(member, multiplier * section.get("repeats", 1))
                return
            if section.get("targetType") == 2:
                duration_s += section["targetValue"] * multiplier
            elif section.get("targetType") == 1:
                distance_m += section["targetValue"] * multiplier
        for section in sections:
            add(section)
    else:
        for step in steps or []:
            if not isinstance(step, dict):
                continue
            repeats = step.get("repeats") or 1
            if not _is_int(repeats):
                repeats = 1
            if _is_num(step.get("duration_min")):
                duration_s += int(round(step["duration_min"] * 60)) * repeats
            elif _is_int(step.get("duration_s")):
                duration_s += step["duration_s"] * repeats
            if _is_num(step.get("distance_km")):
                distance_m += int(round(step["distance_km"] * 1000)) * repeats
            elif _is_int(step.get("distance_m")):
                distance_m += step["distance_m"] * repeats
    return (
        int(round(duration_s / 60)) if duration_s else None,
        round(distance_m / 1000, 3) if distance_m else None,
    )


def parse_schedule_date(value, today=None):
    """A chosen push date as a date, validated to COROS's window:
    today through today + 90 days. Accepts YYYY-MM-DD or yyyyMMdd."""
    if today is None:
        today = date.today()
    if isinstance(value, date):
        chosen = value
    elif isinstance(value, str):
        text = value.strip()
        try:
            if re.fullmatch(r"\d{8}", text):
                chosen = date(int(text[0:4]), int(text[4:6]),
                              int(text[6:8]))
            else:
                chosen = date.fromisoformat(text)
        except ValueError:
            raise WorkoutCourseError(
                "Choose a real calendar date for the COROS push.")
    else:
        raise WorkoutCourseError("Choose a date for the COROS push.")
    if chosen < today:
        raise WorkoutCourseError(
            "COROS cannot schedule a workout in the past. Choose today "
            "or a future date.")
    if chosen > today + timedelta(days=MAX_SCHEDULE_DAYS):
        raise WorkoutCourseError(
            "COROS only schedules workouts up to 90 days ahead.")
    return chosen


def coros_date(value):
    """A date as COROS's yyyyMMdd string."""
    return value.strftime("%Y%m%d")
