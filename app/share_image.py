"""Shareable race-recap image: one run as a 1080x1350 PNG card.

Three templates, each in a dark style (default) or a transparent
style (style=transparent) with no background, for overlaying on
photos or video:

- route: the run's own GPS trace as a volt-lime line, the hero,
  with the distance as the big anchor number and the Tsukiyo-only
  stats (rTSS, night fade) underneath.
- stats: the distance as the big anchor number with the stats as
  a grid underneath - no route, so it works for runs with no GPS.
- minimal: the route as the hero with the stats as a dotted list
  underneath, Strava-card style.

The transparent card is the product's calling card - it has to
read as Coros/Strava standard on any photo - so it is kept simpler
than the dark card: fewer elements (no divider rule, no footer
URL), the route as the hero, and no outline on the letters at all.
Contrast over a light photo comes from a solid translucent dark
panel behind each text block instead: white text on the panel,
route untouched between them. No gradients, no strokes.

The route line is cleaned before it is drawn: single-point GPS
glitches are dropped, the polyline is simplified to the points
that shape it, and the corners are smoothed once. The line stays
the run's real route - same shape, same distance - without the
watch's jitter. An out-and-back still doubles back on itself,
because that is where the runner actually ran.

No map tiles, no stock photos, no copied assets: the route line is
drawn from the user's own GPS points, and the moon mark is Tsukiyo's
own logo. The bundled font is Inter (SIL Open Font License, see
app/static/fonts/OFL.txt), loaded from app/static/fonts/ so the card
renders identically on Windows and on Fly; when the font file is
missing the card still renders with Pillow's built-in font instead
of crashing.

The card is drawn at 2x (2160x2700) and downscaled to 1080x1350 with
LANCZOS: at 1x the text and route edges were rough. The supersample
smooths every edge.
"""

import io
import math
from datetime import datetime
from functools import lru_cache
from pathlib import Path

import gpxpy
from fitparse import FitFile
from PIL import Image, ImageDraw, ImageFont

from app.fit_parser import _semicircles_to_degrees
from app.metrics import format_duration, is_night_fade
from app.units import pace_label

W, H = 1080, 1350
# Supersample factor: draw at W*SS x H*SS, downscale with LANCZOS.
SS = 2
MARGIN = 72
BG = (14, 14, 14)        # #0E0E0E
VOLT = (190, 242, 100)   # #BEF264
RED = (255, 135, 135)    # #FF8787, the existing flag red
WHITE = (242, 242, 242)  # #F2F2F2
MUTED = (154, 154, 154)  # #9A9A9A
# Translucent dark panel behind the transparent card's text blocks:
# solid black at ~59% opacity, never a gradient, never a stroke.
# White text on this panel reads on any photo; the route between
# the panels stays fully visible.
PANEL_FILL = (10, 10, 10, 150)
PANEL_PAD = 24
PANEL_RADIUS = 16
# The two text-block panels on the transparent card (1x coords):
# header + big distance on top, stats (+ night fade, when the run
# has one) at the bottom. The route box (440-980) sits between
# them, panel-free. The bottom panel ends right below its content:
# a short run's stats end near y=1110, so a panel sized for the
# fade line would leave a big empty slab under them.
TOP_PANEL = (MARGIN - PANEL_PAD, 40, W - MARGIN + PANEL_PAD, 372)
BOTTOM_PANEL = (MARGIN - PANEL_PAD, 992, W - MARGIN + PANEL_PAD, 1140)
BOTTOM_PANEL_FADE = (MARGIN - PANEL_PAD, 992, W - MARGIN + PANEL_PAD, 1296)

FONT_PATH = Path(__file__).resolve().parent / "static" / "fonts" / "Inter.ttf"

# The moon mark: Noto Sans JP Bold, subset to just the moon glyph
# (U+6708), the same mark as base.html and the PWA icons. Inter has
# no CJK glyphs, so the moon needs its own font file.
MOON_FONT_PATH = (
    Path(__file__).resolve().parent / "static" / "fonts"
    / "NotoSansJP-Bold-Moon.ttf"
)
MOON_CHAR = chr(0x6708)

ROUTE_BOX = (MARGIN, 440, W - MARGIN, 980)
ROUTE_PAD = 36
# Band the fade row lives in (tests use it to tell fade from no-fade).
FADE_BAND = (0, 1140, W, 1280)

# The missing-value dash, spelled out so this file stays pure ASCII.
MISSING = chr(8212)


@lru_cache(maxsize=64)
def _font(size, weight="Regular"):
    """Inter at size/weight, or Pillow's built-in font when the
    bundled file is missing (fresh checkout before the download)."""
    try:
        font = ImageFont.truetype(str(FONT_PATH), size)
        if weight != "Regular":
            font.set_variation_by_name(weight)
        return font
    except Exception:
        try:
            return ImageFont.load_default(size)
        except Exception:
            return ImageFont.load_default()


@lru_cache(maxsize=64)
def _moon_font(size):
    """Noto Sans JP Bold (subset to the moon glyph) at size, or None
    when the bundled file is missing - the header then draws no
    mark rather than a missing-glyph box."""
    try:
        return ImageFont.truetype(str(MOON_FONT_PATH), size)
    except Exception:
        return None


def _tracked_width(font, text, tracking=0):
    if not text:
        return 0
    return font.getlength(text) + tracking * (len(text) - 1)


def _draw_tracked(draw, x, y, text, font, fill, tracking=0, anchor="la"):
    """Draw text with letter spacing. Anchors: la (top-left),
    lm (middle-left), rm (middle-right), mm (middle-middle),
    ls (baseline-left). No outline ever: on the transparent card
    contrast comes from the panel behind the text, not a stroke."""
    if not text:
        return
    ascent, descent = font.getmetrics()
    line_h = ascent + descent
    width = _tracked_width(font, text, tracking)
    v = anchor[1]
    if v == "m":
        top = y - line_h // 2
    elif v == "s":
        top = y - ascent
    else:
        top = y
    h = anchor[0]
    if h == "r":
        start_x = x - width
    elif h == "m":
        start_x = x - width // 2
    else:
        start_x = x
    cursor = start_x
    for ch in text:
        draw.text((cursor, top), ch, font=font, fill=fill, anchor="la")
        cursor += font.getlength(ch) + tracking


def _fit_font(text, max_width, start_size, weight="Bold", step=2,
              min_size=12):
    """Largest size at or under start_size that fits max_width."""
    size = start_size
    while size > min_size:
        font = _font(size, weight)
        if _tracked_width(font, text) <= max_width:
            return font
        size -= step
    return _font(min_size, weight)


def _draw_moon_mark(draw, x, y, size, color):
    """The moon glyph, centred in the size box. Drawn at the box
    size so it fills the same space the old bars did."""
    font = _moon_font(size)
    if font is None:
        return
    draw.text((x + size // 2, y + size // 2), MOON_CHAR, font=font,
              fill=color, anchor="mm")


def extract_route_points(path):
    """[(lat, lon), ...] from a stored .gpx or .fit file. [] when the
    file is missing, unreadable, or carries no coordinates (a
    treadmill run, or a file whose points have no position)."""
    try:
        suffix = Path(path).suffix.lower()
        if suffix == ".gpx":
            with open(path, "r", encoding="utf-8") as f:
                gpx = gpxpy.parse(f)
            points = []
            for track in gpx.tracks:
                for segment in track.segments:
                    for p in segment.points:
                        if p.latitude is not None and p.longitude is not None:
                            points.append((p.latitude, p.longitude))
            return points
        if suffix == ".fit":
            # Bytes first, same as parse_fit: fitparse keeps a handle
            # open on a bad header, which blocks deleting the file
            # on Windows.
            with open(path, "rb") as f:
                data = f.read()
            fit = FitFile(io.BytesIO(data))
            points = []
            for msg in fit.get_messages("record"):
                # position_lat/long arrive as raw semicircles from
                # fitparse - convert to degrees before appending, or
                # the projection's cos(mean_lat) aspect factor is garbage
                # and the drawn route stretches/flips.
                lat = _semicircles_to_degrees(msg.get_value("position_lat"))
                lon = _semicircles_to_degrees(msg.get_value("position_long"))
                if lat is not None and lon is not None:
                    points.append((lat, lon))
            return points
    except Exception:
        return []
    return []


def _project_route(points, box):
    """Map [(lat, lon)] into pixel coords inside box, preserving the
    true aspect (lon scaled by cos(mean latitude), north up). None
    when the track has fewer than 2 distinct points."""
    deduped = []
    for lat, lon in points or []:
        if lat is None or lon is None:
            continue
        if not deduped or (lat, lon) != deduped[-1]:
            deduped.append((lat, lon))
    if len(deduped) < 2:
        return None
    # Cap the drawn points: a 100-miler can hold 100k records, and
    # 2000 evenly spaced points draw the same shape.
    if len(deduped) > 2000:
        step = len(deduped) / 2000.0
        deduped = [deduped[int(i * step)] for i in range(2000)]
    lats = [p[0] for p in deduped]
    lons = [p[1] for p in deduped]
    mean_lat = sum(lats) / len(lats)
    kx = math.cos(math.radians(mean_lat))
    if abs(kx) < 0.01:
        kx = 0.01
    xs = [(lon - min(lons)) * kx for lon in lons]
    ys = [lat - min(lats) for lat in lats]
    x_range = max(xs) - min(xs)
    y_range = max(ys) - min(ys)
    if x_range == 0 and y_range == 0:
        return None
    x0, y0, x1, y1 = box
    bw, bh = x1 - x0, y1 - y0
    if x_range and y_range:
        scale = min(bw / x_range, bh / y_range)
    elif x_range:
        scale = bw / x_range
    else:
        scale = bh / y_range
    ox = x0 + (bw - x_range * scale) / 2
    oy = y0 + (bh - y_range * scale) / 2
    return [
        (ox + x * scale, oy + (y_range - y) * scale)
        for x, y in zip(xs, ys)
    ]


def _despike_route(points, min_leg):
    """Drop single-point GPS glitches: a point both of whose legs
    are long while its neighbours are close together jumped off
    the trail and came straight back. A real turn has short legs
    (points are seconds apart) or far-apart neighbours, so it
    survives. Endpoints are never dropped."""
    if len(points) < 3:
        return list(points)
    kept = [points[0]]
    for i in range(1, len(points) - 1):
        px, py = points[i - 1]
        x, y = points[i]
        nx, ny = points[i + 1]
        leg_in = math.hypot(x - px, y - py)
        leg_out = math.hypot(nx - x, ny - y)
        neighbours = math.hypot(nx - px, ny - py)
        if leg_in > min_leg and leg_out > min_leg \
                and neighbours < min_leg / 2:
            continue
        kept.append(points[i])
    kept.append(points[-1])
    return kept


def _simplify_route(points, tol):
    """Douglas-Peucker: keep only the points that shape the line.
    A straight stretch collapses to its endpoints; a curve keeps
    enough points to stay within tol of the true path. Iterative,
    so a 2000-point track never hits the recursion limit."""
    if len(points) < 3:
        return list(points)
    keep = [False] * len(points)
    keep[0] = keep[-1] = True
    stack = [(0, len(points) - 1)]
    while stack:
        a, b = stack.pop()
        ax, ay = points[a]
        bx, by = points[b]
        dx, dy = bx - ax, by - ay
        seg_len = math.hypot(dx, dy)
        worst_i, worst_d = -1, 0.0
        for i in range(a + 1, b):
            px, py = points[i]
            if seg_len == 0:
                d = math.hypot(px - ax, py - ay)
            else:
                d = abs(dy * px - dx * py + bx * ay - by * ax) / seg_len
            if d > worst_d:
                worst_d, worst_i = d, i
        if worst_d > tol:
            keep[worst_i] = True
            stack.append((a, worst_i))
            stack.append((worst_i, b))
    return [p for p, k in zip(points, keep) if k]


def _smooth_route(points):
    """One Chaikin pass: each corner is cut twice, so the polyline
    flows instead of zig-zagging. Endpoints are kept exactly, and
    one pass only - a second would shrink the shape visibly."""
    if len(points) < 3:
        return list(points)
    out = [points[0]]
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        out.append((x0 * 0.75 + x1 * 0.25, y0 * 0.75 + y1 * 0.25))
        out.append((x0 * 0.25 + x1 * 0.75, y0 * 0.25 + y1 * 0.75))
    out.append(points[-1])
    return out


def _clean_route(projected, S):
    """Despike, simplify, smooth - the trail line without the
    watch's jitter. Runs in pixel space, so the tolerances scale
    with the supersample: a deviation under 2px at final size is
    invisible, and only a glitch jumping 24px out and back is
    dropped as a spike."""
    if not projected or len(projected) < 3:
        return projected
    cleaned = _despike_route(projected, min_leg=24 * S)
    cleaned = _simplify_route(cleaned, tol=2 * S)
    return _smooth_route(cleaned)


def _date_text(start_time):
    """'SEP 27, 2026' from an ISO start time; '' when unusable."""
    if not start_time:
        return ""
    try:
        return datetime.fromisoformat(start_time).strftime("%b %d, %Y").upper()
    except (ValueError, TypeError):
        return ""


def _elev_text(elev_m):
    if elev_m is None:
        return MISSING
    return f"{elev_m:,.0f} m"


def _fade_label(activity):
    """The fade label for a share card: "NIGHT FADE" only when the
    late quarters fell at night, "FADE" otherwise. Fade is the label
    always; night is earned, never assumed."""
    return ("NIGHT FADE" if is_night_fade(activity.get("start_time"),
                                          activity.get("duration_s"))
            else "FADE")


def _stats_items(activity, units):
    """[(label, value), ...] for the stats row, with missing stats
    dropped entirely: a share card never shows a dash for a stat the
    run does not have. Missing arrives in different shapes - the
    em-dash display string for NGP/rTSS, None for duration, a None
    elev_gain_m - so each stat is checked in its own terms."""
    items = []
    duration = format_duration(activity.get("duration_s") or None)
    if duration:
        items.append(("TIME", duration))
    ngp = activity.get("ngp_display")
    if ngp and ngp != MISSING:
        items.append(("NGP " + pace_label(units).upper(), ngp))
    elev = activity.get("elev_gain_m")
    if elev is not None:
        items.append(("ELEV GAIN", _elev_text(elev)))
    rtss = activity.get("rtss_display")
    if rtss and rtss != MISSING:
        items.append(("rTSS", rtss))
    return items

def _render_route_card(activity, units, route_points=None, style="dark"):
    """The route template: the GPS trace as the hero, distance as
    the big anchor number, quiet stats row, night fade when the run
    qualifies. style 'transparent' gives the same card as RGBA with
    no background; any other value is the dark card.

    Every layout value below is written at 1x and scaled by SS at
    draw time, so the design is byte-identical in layout to the 1x
    version - only the edges are smoother."""
    transparent = style == "transparent"
    S = SS
    W2, H2 = W * S, H * S
    m = MARGIN * S
    if transparent:
        img = Image.new("RGBA", (W2, H2), (0, 0, 0, 0))
    else:
        img = Image.new("RGB", (W2, H2), BG)
    draw = ImageDraw.Draw(img)

    def _c(rgb):
        return rgb + (255,) if transparent else rgb

    if transparent:
        # No outline on any letter: the panels below carry the
        # contrast. Labels stay white (muted grey would vanish on a
        # light background) and are told apart by size.
        text_fill = WHITE + (255,)
        label_fill = WHITE + (255,)
        # One translucent panel behind each text block, drawn first
        # so every glyph sits on it. The route between the panels
        # stays fully visible: that is the hero. The bottom panel
        # only stretches for the fade line when the run has one.
        fade_pct = activity.get("fade_pct")
        bottom_panel = (BOTTOM_PANEL_FADE if fade_pct is not None
                        else BOTTOM_PANEL)
        for box in (TOP_PANEL, bottom_panel):
            x0, y0, x1, y1 = (v * S for v in box)
            draw.rounded_rectangle([x0, y0, x1, y1],
                                   radius=PANEL_RADIUS * S, fill=PANEL_FILL)
    else:
        text_fill = WHITE
        label_fill = MUTED

    # Header: moon mark + wordmark, date at the right.
    _draw_moon_mark(draw, m, 64 * S, 64 * S, _c(VOLT))
    _draw_tracked(draw, m + 84 * S, 96 * S, "TSUKIYO", _font(40 * S, "Bold"),
                  text_fill, tracking=10 * S, anchor="lm")
    date_text = _date_text(activity.get("start_time"))
    if date_text:
        _draw_tracked(draw, W2 - m, 96 * S, date_text, _font(28 * S, "Medium"),
                      label_fill, tracking=4 * S, anchor="rm")

    # The big anchor number: distance, with its unit alongside.
    dist = (activity.get("distance_display") or "").split()
    number = dist[0] if dist else MISSING
    unit = dist[1] if len(dist) > 1 else ""
    num_font = _fit_font(number, 700 * S, 190 * S, "Bold",
                         step=2 * S, min_size=12 * S)
    num_w = _tracked_width(num_font, number)
    _draw_tracked(draw, m, 340 * S, number, num_font, text_fill,
                  anchor="ls")
    if unit:
        _draw_tracked(draw, m + num_w + 24 * S, 340 * S, unit,
                      _font(64 * S, "Bold"), text_fill, anchor="ls")

    # The thin volt rule is the only divider on the card - dark only.
    # The transparent card is simpler: no rule, the panels do the work.
    if not transparent:
        draw.rectangle([m, 396 * S, W2 - m, 399 * S], fill=_c(VOLT))

    # The route is the hero: the run's own GPS trace, big and bold.
    rbox = tuple(v * S for v in ROUTE_BOX)
    box = (rbox[0] + ROUTE_PAD * S, rbox[1] + ROUTE_PAD * S,
           rbox[2] - ROUTE_PAD * S, rbox[3] - ROUTE_PAD * S)
    projected = _project_route(route_points, box)
    projected = _clean_route(projected, S)
    if projected:
        draw.line(projected, fill=_c(VOLT), width=12 * S, joint="curve")
        r = 13 * S
        sx, sy = projected[0]
        draw.ellipse([sx - r, sy - r, sx + r, sy + r], fill=_c(VOLT))
        ex, ey = projected[-1]
        draw.ellipse([ex - r, ey - r, ex + r, ey + r], fill=_c(RED))
    else:
        # No GPS file: the same message, on a small panel of its own
        # when transparent (white text straight on a photo is the
        # one place a panel is needed mid-card).
        no_gps_font = _font(28 * S, "Regular")
        no_gps_w = _tracked_width(no_gps_font, "NO GPS TRACK", 6 * S)
        mid_y = (rbox[1] + rbox[3]) // 2
        if transparent:
            draw.rounded_rectangle(
                [W2 // 2 - no_gps_w // 2 - 24 * S, mid_y - 40 * S,
                 W2 // 2 + no_gps_w // 2 + 24 * S, mid_y + 40 * S],
                radius=PANEL_RADIUS * S, fill=PANEL_FILL)
        _draw_tracked(draw, W2 // 2, mid_y,
                      "NO GPS TRACK", no_gps_font, label_fill,
                      tracking=6 * S, anchor="mm")

    # Quiet stats row: time, NGP, elevation, rTSS - only the stats
    # this run actually has. The remaining columns spread across
    # the row, so a missing rTSS leaves no gap and no dash.
    items = _stats_items(activity, units)
    if items:
        col_w = (W2 - 2 * m) // len(items)
        for i, (label, value) in enumerate(items):
            x = m + i * col_w
            _draw_tracked(draw, x, 1016 * S, label, _font(24 * S, "Regular"),
                          label_fill, tracking=4 * S, anchor="la")
            value_font = _fit_font(value, col_w - 12 * S, 56 * S, "Bold",
                                   step=2 * S, min_size=12 * S)
            _draw_tracked(draw, x, 1048 * S, value, value_font, text_fill,
                          anchor="la")

    # Fade is the Tsukiyo-only stat: it gets its own line, in volt,
    # and only appears when the run qualifies as long. It reads
    # "NIGHT FADE" only when the late quarters fell at night.
    fade_pct = activity.get("fade_pct")
    if fade_pct is not None:
        _draw_tracked(draw, m, 1152 * S, _fade_label(activity), _font(24 * S, "Regular"),
                      label_fill, tracking=4 * S, anchor="la")
        _draw_tracked(draw, m, 1184 * S, f"{fade_pct:.1f}%", _font(78 * S, "Bold"),
                      _c(VOLT), anchor="la")

    # Dark only: the site URL at the foot. The transparent card is
    # branded by its header wordmark already; the URL is clutter.
    if not transparent:
        _draw_tracked(draw, m, 1300 * S, "tsukiyo.app",
                      _font(24 * S, "Regular"), label_fill, anchor="la")

    return _finish_png(img)


def _finish_png(img):
    """Downscale to the shipped size and return PNG bytes: the
    downscale is what smooths every edge."""
    img = img.resize((W, H), Image.LANCZOS)
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()


def _draw_header(draw, m, S, activity, text_fill, label_fill, _c):
    """Moon mark + wordmark at the left, date at the right. Shared
    by every template so the brand reads the same on all three."""
    _draw_moon_mark(draw, m, 64 * S, 64 * S, _c(VOLT))
    _draw_tracked(draw, m + 84 * S, 96 * S, "TSUKIYO", _font(40 * S, "Bold"),
                  text_fill, tracking=10 * S, anchor="lm")
    date_text = _date_text(activity.get("start_time"))
    if date_text:
        _draw_tracked(draw, (W - MARGIN) * S, 96 * S, date_text,
                      _font(28 * S, "Medium"), label_fill, tracking=4 * S,
                      anchor="rm")


def _draw_panels(draw, boxes, S):
    """One translucent panel per box (1x coords): the transparent
    card's contrast, behind the text, never a stroke."""
    for box in boxes:
        x0, y0, x1, y1 = (v * S for v in box)
        draw.rounded_rectangle([x0, y0, x1, y1],
                               radius=PANEL_RADIUS * S, fill=PANEL_FILL)


def _draw_dotted_row(draw, x0, x1, y, label, value, label_fill,
                     value_fill, S):
    """One stats row for the minimal template: label left, value
    right, a dotted leader filling the gap between them."""
    label_font = _font(26 * S, "Regular")
    value_font = _font(34 * S, "Bold")
    _draw_tracked(draw, x0, y, label, label_font, label_fill,
                  tracking=2 * S, anchor="la")
    value_w = _tracked_width(value_font, value)
    _draw_tracked(draw, x1, y, value, value_font, value_fill,
                  anchor="ra")
    dot_x = x0 + _tracked_width(label_font, label, 2 * S) + 16 * S
    dot_end = x1 - value_w - 16 * S
    while dot_x < dot_end:
        draw.text((dot_x, y), ".", font=label_font, fill=label_fill,
                  anchor="la")
        dot_x += 16 * S


def _render_stats_card(activity, units, style="dark"):
    """The stats template: the distance as the big anchor number
    with the stats as a two-column grid underneath. No route, so
    it works for runs with no GPS at all."""
    transparent = style == "transparent"
    S = SS
    W2, H2 = W * S, H * S
    m = MARGIN * S
    if transparent:
        img = Image.new("RGBA", (W2, H2), (0, 0, 0, 0))
    else:
        img = Image.new("RGB", (W2, H2), BG)
    draw = ImageDraw.Draw(img)

    def _c(rgb):
        return rgb + (255,) if transparent else rgb

    text_fill = (WHITE + (255,)) if transparent else WHITE
    label_fill = (WHITE + (255,)) if transparent else MUTED

    # The big anchor number, larger here than on the route card:
    # the number is the whole point of this template.
    dist = (activity.get("distance_display") or "").split()
    number = dist[0] if dist else MISSING
    unit = dist[1] if len(dist) > 1 else ""
    num_font = _fit_font(number, 900 * S, 260 * S, "Bold",
                         step=2 * S, min_size=12 * S)
    num_w = _tracked_width(num_font, number)
    items = _stats_items(activity, units)
    fade_pct = activity.get("fade_pct")

    if transparent:
        # Top panel behind header + number; bottom panel behind
        # the grid (+ fade), sized to the content so it never
        # leaves an empty slab under a short run.
        rows = (len(items) + 1) // 2
        if fade_pct is not None:
            fade_y = 600 + rows * 180 + 20
            bottom_end = fade_y + 32 + 78 + 24
        elif rows:
            bottom_end = 600 + (rows - 1) * 180 + 32 + 64 + 24
        else:
            bottom_end = None
        boxes = [(MARGIN - PANEL_PAD, 40, W - MARGIN + PANEL_PAD, 540)]
        if bottom_end is not None:
            boxes.append((MARGIN - PANEL_PAD, 560,
                          W - MARGIN + PANEL_PAD, bottom_end))
        _draw_panels(draw, boxes, S)

    _draw_header(draw, m, S, activity, text_fill, label_fill, _c)

    _draw_tracked(draw, m, 470 * S, number, num_font, text_fill,
                  anchor="ls")
    if unit:
        _draw_tracked(draw, m + num_w + 24 * S, 470 * S, unit,
                      _font(72 * S, "Bold"), text_fill, anchor="ls")

    if not transparent:
        draw.rectangle([m, 520 * S, W2 - m, 523 * S], fill=_c(VOLT))

    # Two-column grid: label above value, rows 180 apart.
    col_w = (W2 - 2 * m) // 2
    for i, (label, value) in enumerate(items):
        x = m + (i % 2) * col_w
        y = 600 + (i // 2) * 180
        _draw_tracked(draw, x, y * S, label, _font(24 * S, "Regular"),
                      label_fill, tracking=4 * S, anchor="la")
        value_font = _fit_font(value, col_w - 12 * S, 64 * S, "Bold",
                               step=2 * S, min_size=12 * S)
        _draw_tracked(draw, x, (y + 32) * S, value, value_font,
                      text_fill, anchor="la")

    if fade_pct is not None:
        rows = (len(items) + 1) // 2
        fade_y = 600 + rows * 180 + 20
        _draw_tracked(draw, m, fade_y * S, _fade_label(activity),
                      _font(24 * S, "Regular"), label_fill, tracking=4 * S,
                      anchor="la")
        _draw_tracked(draw, m, (fade_y + 32) * S, f"{fade_pct:.1f}%",
                      _font(78 * S, "Bold"), _c(VOLT), anchor="la")

    if not transparent:
        _draw_tracked(draw, m, 1300 * S, "tsukiyo.app",
                      _font(24 * S, "Regular"), label_fill, anchor="la")

    return _finish_png(img)


def _render_minimal_card(activity, units, route_points=None, style="dark"):
    """The minimal template: the route as the hero with the stats
    as a dotted list underneath. The route box is taller than on
    the route card, and there is no big number - the shape is the
    point."""
    transparent = style == "transparent"
    S = SS
    W2, H2 = W * S, H * S
    m = MARGIN * S
    if transparent:
        img = Image.new("RGBA", (W2, H2), (0, 0, 0, 0))
    else:
        img = Image.new("RGB", (W2, H2), BG)
    draw = ImageDraw.Draw(img)

    def _c(rgb):
        return rgb + (255,) if transparent else rgb

    text_fill = (WHITE + (255,)) if transparent else WHITE
    label_fill = (WHITE + (255,)) if transparent else MUTED

    rows = [(label, value, text_fill)
            for label, value in _stats_items(activity, units)]
    fade_pct = activity.get("fade_pct")
    if fade_pct is not None:
        rows.append((_fade_label(activity), f"{fade_pct:.1f}%", _c(VOLT)))

    if transparent:
        boxes = [(MARGIN - PANEL_PAD, 40, W - MARGIN + PANEL_PAD, 160)]
        if rows:
            rows_end = 1060 + len(rows) * 46 + 24
            boxes.append((MARGIN - PANEL_PAD, 1030,
                          W - MARGIN + PANEL_PAD, rows_end))
        _draw_panels(draw, boxes, S)

    _draw_header(draw, m, S, activity, text_fill, label_fill, _c)

    rbox = (m, 170 * S, W2 - m, 1000 * S)
    box = (rbox[0] + ROUTE_PAD * S, rbox[1] + ROUTE_PAD * S,
           rbox[2] - ROUTE_PAD * S, rbox[3] - ROUTE_PAD * S)
    projected = _project_route(route_points, box)
    projected = _clean_route(projected, S)
    if projected:
        draw.line(projected, fill=_c(VOLT), width=12 * S, joint="curve")
        r = 13 * S
        sx, sy = projected[0]
        draw.ellipse([sx - r, sy - r, sx + r, sy + r], fill=_c(VOLT))
        ex, ey = projected[-1]
        draw.ellipse([ex - r, ey - r, ex + r, ey + r], fill=_c(RED))
    else:
        no_gps_font = _font(28 * S, "Regular")
        no_gps_w = _tracked_width(no_gps_font, "NO GPS TRACK", 6 * S)
        mid_y = (rbox[1] + rbox[3]) // 2
        if transparent:
            draw.rounded_rectangle(
                [W2 // 2 - no_gps_w // 2 - 24 * S, mid_y - 40 * S,
                 W2 // 2 + no_gps_w // 2 + 24 * S, mid_y + 40 * S],
                radius=PANEL_RADIUS * S, fill=PANEL_FILL)
        _draw_tracked(draw, W2 // 2, mid_y,
                      "NO GPS TRACK", no_gps_font, label_fill,
                      tracking=6 * S, anchor="mm")

    for i, (label, value, value_fill) in enumerate(rows):
        _draw_dotted_row(draw, m, W2 - m, (1060 + i * 46) * S,
                         label, value, label_fill, value_fill, S)

    return _finish_png(img)


TEMPLATES = ("route", "stats", "minimal")


def render_share_image(activity, units, route_points=None, style="dark",
                       template="route"):
    """PNG bytes for one activity's share card. activity is a row
    already through main._activity_display (distance_display,
    ngp_display, rtss_display, fade_pct). template picks the
    layout - route, stats, or minimal - and any unknown value
    falls back to route. style 'transparent' gives the same card
    as RGBA with no background; any other value is the dark card."""
    if template == "stats":
        return _render_stats_card(activity, units, style)
    if template == "minimal":
        return _render_minimal_card(activity, units, route_points, style)
    return _render_route_card(activity, units, route_points, style)