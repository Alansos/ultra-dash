"""Display units: kilometres (default) or miles. Display only - every
stored distance stays in km and no load, fitness, or fatigue math
ever sees miles. A pace in miles is the same duration over the same
run, just divided by the distance in miles instead of kilometres."""

KM_TO_MI = 0.621371
MI_TO_KM = 1.609344

# The missing-value dash the app renders (format_pace uses it too).
# Spelled out as chr() so this file stays pure ASCII.
MISSING = chr(8212)

UNITS_KM = "km"
UNITS_MI = "mi"
UNITS_CHOICES = (UNITS_KM, UNITS_MI)


def validate_units(value):
    """'km' or 'mi'; blank/None means the default 'km'. Anything else
    raises ValueError."""
    value = (value or "").strip().lower()
    if not value:
        return UNITS_KM
    if value not in UNITS_CHOICES:
        raise ValueError("units must be 'km' or 'mi'")
    return value


def units_for(user):
    """The display units for a user row: the stored value, or 'km'
    when unset or unrecognised (e.g. a row written before this
    slice)."""
    stored = (user or {}).get("units") or ""
    return stored if stored in UNITS_CHOICES else UNITS_KM


def convert_distance(distance_km, units):
    """A km distance in the display units (km unchanged). None stays
    None, so missing distances still render as the missing-value dash."""
    if distance_km is None:
        return None
    return distance_km if units == UNITS_KM else distance_km * KM_TO_MI


def distance_label(units):
    """'km' or 'mi' for a distance value."""
    return UNITS_MI if units == UNITS_MI else UNITS_KM


def pace_label(units):
    """'/km' or '/mi' for a pace value."""
    return "/mi" if units == UNITS_MI else "/km"


def format_distance(distance_km, units):
    """'10.0 km' / '6.2 mi' - one decimal, display units."""
    value = convert_distance(distance_km, units)
    if value is None:
        return MISSING
    return f"{value:.1f} {distance_label(units)}"


def pace_s_per_unit(s_per_km, units):
    """A seconds-per-km pace expressed per display unit (seconds per
    mile when units is 'mi'). None stays None."""
    if s_per_km is None:
        return None
    return s_per_km if units == UNITS_KM else s_per_km * MI_TO_KM