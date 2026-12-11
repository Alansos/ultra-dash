"""Shareable race-recap image: one run as a 1080x1350 PNG card.

Six templates, each in a dark style (default) or a transparent
style (style=transparent) with no background, for overlaying on
photos or video:

- route: the run's own GPS trace as a moonlight-silver line, the hero,
  with the distance as the big anchor number and the Tsukiyo-only
  stats (rTSS, night fade) underneath.
- stats: the distance as the big anchor number with the stats as
  a grid underneath - no route, so it works for runs with no GPS.
- minimal: the route as the hero with the stats as a dotted list
  underneath, Strava-card style.
- fade: Tsukiyo's signature card - the fade % as the big anchor
  number, the four quarter paces as bars, first vs second half,
  and rTSS with rTSS per hour, so a hard negative split reads
  differently from an easy jog. A run with no fade data says so
  plainly instead of showing a number.
- fuel: carbs per hour against the coach-set target as the big
  anchor number, a gut score (the share of hours that hit the
  carb target), and one bar per hour against the target line. A
  run with no fuel logged says so plainly instead of showing
  numbers.
- story: a 9:16 portrait card (1080x1920) built for Instagram
  Stories - big distance and fade, the moon mark, and the route
  when the run has GPS, readable at phone-story size.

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
from app.parse_limits import MAX_TRACK_POINTS
from app.units import pace_label

W, H = 1080, 1350
# Supersample factor: draw at W*SS x H*SS, downscale with LANCZOS.
SS = 2
MARGIN = 72
BG = (6, 10, 19)         # #060A13
MOONLIGHT = (220, 231, 245)  # #DCE7F5
RED = (242, 160, 160)    # #F2A0A0, the existing flag red
WHITE = (233, 238, 246)  # #E9EEF6
MUTED = (138, 151, 172)  # #8A97AC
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
# The story card is 9:16 portrait, built for Instagram Stories.
STORY_W, STORY_H = 1080, 1920
# Bands the big anchor value lives in on the fade and fuel cards
# (tests use them to tell a real number from an empty state).
FADE_VALUE_BAND = (0, 230, W, 470)
FUEL_VALUE_BAND = (0, 230, W, 470)
# Band the honest empty-state text lives in on the fade/fuel cards.
EMPTY_STATE_BAND = (0, 550, W, 800)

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
    treadmill run, or a file whose points have no position).
    Collection stops at MAX_TRACK_POINTS: stored files passed the
    parser cap at ingest, but a file stored before the cap existed
    must not blow up a render either (the drawn route is downsampled
    to 2,000 points later anyway)."""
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
                            if len(points) >= MAX_TRACK_POINTS:
                                return points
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
                    if len(points) >= MAX_TRACK_POINTS:
                        return points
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
    _draw_moon_mark(draw, m, 64 * S, 64 * S, _c(MOONLIGHT))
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

    # The thin moonlight rule is the only divider on the card - dark only.
    # The transparent card is simpler: no rule, the panels do the work.
    if not transparent:
        draw.rectangle([m, 396 * S, W2 - m, 399 * S], fill=_c(MOONLIGHT))

    # The route is the hero: the run's own GPS trace, big and bold.
    rbox = tuple(v * S for v in ROUTE_BOX)
    box = (rbox[0] + ROUTE_PAD * S, rbox[1] + ROUTE_PAD * S,
           rbox[2] - ROUTE_PAD * S, rbox[3] - ROUTE_PAD * S)
    projected = _project_route(route_points, box)
    projected = _clean_route(projected, S)
    if projected:
        draw.line(projected, fill=_c(MOONLIGHT), width=12 * S, joint="curve")
        r = 13 * S
        sx, sy = projected[0]
        draw.ellipse([sx - r, sy - r, sx + r, sy + r], fill=_c(MOONLIGHT))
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

    # Fade is the Tsukiyo-only stat: it gets its own line, in moonlight,
    # and only appears when the run qualifies as long. It reads
    # "NIGHT FADE" only when the late quarters fell at night.
    fade_pct = activity.get("fade_pct")
    if fade_pct is not None:
        _draw_tracked(draw, m, 1152 * S, _fade_label(activity), _font(24 * S, "Regular"),
                      label_fill, tracking=4 * S, anchor="la")
        _draw_tracked(draw, m, 1184 * S, f"{fade_pct:.1f}%", _font(78 * S, "Bold"),
                      _c(MOONLIGHT), anchor="la")

    # Dark only: the site URL at the foot. The transparent card is
    # branded by its header wordmark already; the URL is clutter.
    if not transparent:
        _draw_tracked(draw, m, 1300 * S, "tsukiyo.app",
                      _font(24 * S, "Regular"), label_fill, anchor="la")

    return _finish_png(img)


def _finish_png(img, size=(W, H)):
    """Downscale to the shipped size and return PNG bytes: the
    downscale is what smooths every edge."""
    img = img.resize(size, Image.LANCZOS)
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()


def _draw_header(draw, m, S, activity, text_fill, label_fill, _c,
                 width=W):
    """Moon mark + wordmark at the left, date at the right. Shared
    by every template so the brand reads the same on all of them.
    width is the card width (the story card is narrower than the
    landscape cards are tall - it is 1080 wide and 1920 tall)."""
    _draw_moon_mark(draw, m, 64 * S, 64 * S, _c(MOONLIGHT))
    _draw_tracked(draw, m + 84 * S, 96 * S, "TSUKIYO", _font(40 * S, "Bold"),
                  text_fill, tracking=10 * S, anchor="lm")
    date_text = _date_text(activity.get("start_time"))
    if date_text:
        _draw_tracked(draw, (width - MARGIN) * S, 96 * S, date_text,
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
        draw.rectangle([m, 520 * S, W2 - m, 523 * S], fill=_c(MOONLIGHT))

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
                      _font(78 * S, "Bold"), _c(MOONLIGHT), anchor="la")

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
        rows.append((_fade_label(activity), f"{fade_pct:.1f}%", _c(MOONLIGHT)))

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
        draw.line(projected, fill=_c(MOONLIGHT), width=12 * S, joint="curve")
        r = 13 * S
        sx, sy = projected[0]
        draw.ellipse([sx - r, sy - r, sx + r, sy + r], fill=_c(MOONLIGHT))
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


def _rtss_number(activity):
    """rTSS as a number, from the stored value or the display
    string. None when the run has no rTSS."""
    rtss = activity.get("rtss")
    if isinstance(rtss, (int, float)):
        return float(rtss)
    display = activity.get("rtss_display") or ""
    if display and display != MISSING:
        try:
            return float(display)
        except ValueError:
            return None
    return None


def _fade_direction(fade_pct):
    """Plain words for the sign of a fade: a negative fade is a
    faster second half, not a mistake."""
    if fade_pct is None:
        return ""
    if fade_pct > 0:
        return "SLOWER IN THE SECOND HALF"
    if fade_pct < 0:
        return "FASTER IN THE SECOND HALF"
    return "EVEN SPLIT"


def _render_fade_card(activity, units, style="dark"):
    """The fade template: Tsukiyo's signature card. The fade % is
    the big anchor number, the four quarter paces are bars (taller
    is slower), first vs second half sit underneath, and rTSS with
    rTSS per hour sits beside them - so a hard negative split
    reads differently from an easy jog. A run with no fade data
    (below the 50K/6h gate, or no quarters) says so plainly:
    the card never shows a fade number the run does not have."""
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
    fade_pct = activity.get("fade_pct")

    if transparent:
        boxes = [(MARGIN - PANEL_PAD, 40, W - MARGIN + PANEL_PAD, 540),
                 (MARGIN - PANEL_PAD, 560, W - MARGIN + PANEL_PAD, 1290)]
        _draw_panels(draw, boxes, S)

    _draw_header(draw, m, S, activity, text_fill, label_fill, _c)

    if fade_pct is None:
        # Honest empty state: no number is drawn anywhere on the
        # card, so a short run can never be mistaken for a fade.
        msg_font = _font(64 * S, "Bold")
        _draw_tracked(draw, W2 // 2, 620 * S, "NO FADE DATA", msg_font,
                      text_fill, anchor="mm")
        sub_font = _font(28 * S, "Regular")
        _draw_tracked(draw, W2 // 2, 700 * S,
                      "FADE NEEDS A 50K+ OR 6H+ RUN", sub_font,
                      label_fill, tracking=2 * S, anchor="mm")
        _draw_tracked(draw, W2 // 2, 750 * S,
                      "Quarters show on runs over 50 km or 6 hours.",
                      _font(24 * S, "Regular"), label_fill, anchor="mm")
        return _finish_png(img)

    if not transparent:
        draw.rectangle([m, 170 * S, W2 - m, 173 * S], fill=_c(MOONLIGHT))
    _draw_tracked(draw, m, 210 * S, _fade_label(activity),
                  _font(28 * S, "Regular"), label_fill, tracking=4 * S,
                  anchor="la")
    value_font = _fit_font(f"{fade_pct:.1f}%", 900 * S, 190 * S, "Bold",
                           step=2 * S, min_size=12 * S)
    _draw_tracked(draw, m, 470 * S, f"{fade_pct:.1f}%", value_font,
                  _c(MOONLIGHT), anchor="ls")
    direction = _fade_direction(fade_pct)
    if direction:
        _draw_tracked(draw, m, 500 * S, direction, _font(26 * S, "Regular"),
                      label_fill, tracking=2 * S, anchor="la")

    # Quarter bars: taller is slower, so fade reads as rising bars.
    quarters = activity.get("quarters") or []
    ngps = [activity.get(f"ngp_q{i}_s_per_km") for i in range(1, 5)]
    present = [n for n in ngps if n]
    if present:
        slowest = max(present)
        base_y = 880
        max_h = 280
        col_w = (W2 - 2 * m) // 4
        for i, n in enumerate(ngps):
            x = m + i * col_w
            if n:
                bar_h = int(n / slowest * max_h) * S
                draw.rectangle(
                    [x + 20 * S, (base_y * S) - bar_h,
                     x + col_w - 20 * S, base_y * S],
                    fill=_c(MOONLIGHT))
            q = quarters[i] if i < len(quarters) else {}
            _draw_tracked(draw, x + col_w // 2, 905 * S, f"Q{i + 1}",
                          _font(24 * S, "Regular"), label_fill,
                          tracking=2 * S, anchor="ma")
            pace = (q or {}).get("ngp_display") or MISSING
            _draw_tracked(draw, x + col_w // 2, 940 * S, pace,
                          _font(30 * S, "Bold"), text_fill, anchor="ma")

    # First half vs second half, as dotted rows.
    first = activity.get("first_half_display") or MISSING
    second = activity.get("second_half_display") or MISSING
    _draw_dotted_row(draw, m, W2 - m, 1010 * S, "FIRST HALF",
                     f"{first} {pace_label(units).upper()}", label_fill,
                     text_fill, S)
    _draw_dotted_row(draw, m, W2 - m, 1060 * S, "SECOND HALF",
                     f"{second} {pace_label(units).upper()}", label_fill,
                     text_fill, S)

    # rTSS and rTSS per hour: the intensity that disambiguates
    # the fade. rTSS per hour is exact arithmetic (rTSS / hours).
    rtss_num = _rtss_number(activity)
    duration_s = activity.get("duration_s") or 0
    rtss_per_hour = (f"{rtss_num / (duration_s / 3600):.0f}"
                     if rtss_num is not None and duration_s else MISSING)
    rtss_text = (f"{rtss_num:.0f}" if rtss_num is not None else MISSING)
    col_w = (W2 - 2 * m) // 2
    for i, (label, value) in enumerate(
            (("rTSS", rtss_text), ("rTSS / HOUR", rtss_per_hour))):
        x = m + i * col_w
        _draw_tracked(draw, x, 1140 * S, label, _font(24 * S, "Regular"),
                      label_fill, tracking=4 * S, anchor="la")
        _draw_tracked(draw, x, 1172 * S, value, _font(56 * S, "Bold"),
                      text_fill, anchor="la")

    if not transparent:
        _draw_tracked(draw, m, 1300 * S, "tsukiyo.app",
                      _font(24 * S, "Regular"), label_fill, anchor="la")

    return _finish_png(img)


def _fuel_summary(activity):
    """The fuel numbers for a card, from the activity's fuel rows
    (attached by the PNG route) and targets. None when no fuel was
    logged for the run: an empty log is a state, never a zero.
    Gut score is the share of hours that hit the carb target -
    exact arithmetic on the logged hours, nothing guessed."""
    rows = activity.get("fuel_rows") or []
    targets = activity.get("fuel_targets") or {}
    logged = [r for r in rows if r.get("has_log")]
    if not logged:
        return None
    target_carbs = targets.get("carbs_g")
    hours = len(rows) or len(logged)
    total_carbs = sum((r.get("carbs_g") or 0) for r in rows)
    total_sodium = sum((r.get("sodium_mg") or 0) for r in rows)
    total_fluid = sum((r.get("fluid_ml") or 0) for r in rows)
    hits = 0
    for r in rows:
        pct = r.get("carbs_pct")
        if pct is None and target_carbs:
            pct = (r.get("carbs_g") or 0) / target_carbs * 100
        if pct is not None and pct >= 100:
            hits += 1
    return {
        "avg_carbs": total_carbs / hours if hours else 0,
        "target_carbs": target_carbs,
        "avg_sodium": total_sodium / hours if hours else 0,
        "avg_fluid": total_fluid / hours if hours else 0,
        "hit_hours": hits,
        "total_hours": hours,
        "gut_pct": round(hits / hours * 100) if hours else 0,
        "per_hour_carbs": [(r.get("carbs_g") or 0) for r in rows],
    }


def _render_fuel_card(activity, units, style="dark"):
    """The fuel card: carbs per hour against the coach-set target
    as the big anchor number, the gut score beside it, one bar
    per hour against the target line, and sodium/fluid per hour
    underneath. A run with no fuel logged says so plainly."""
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
    summary = _fuel_summary(activity)

    if transparent:
        boxes = [(MARGIN - PANEL_PAD, 40, W - MARGIN + PANEL_PAD, 580),
                 (MARGIN - PANEL_PAD, 600, W - MARGIN + PANEL_PAD, 1290)]
        _draw_panels(draw, boxes, S)

    _draw_header(draw, m, S, activity, text_fill, label_fill, _c)

    if summary is None:
        msg_font = _font(64 * S, "Bold")
        _draw_tracked(draw, W2 // 2, 620 * S, "NO FUEL LOGGED", msg_font,
                      text_fill, anchor="mm")
        _draw_tracked(draw, W2 // 2, 700 * S, "NO FUEL LOGGED FOR THIS RUN",
                      _font(28 * S, "Regular"), label_fill,
                      tracking=2 * S, anchor="mm")
        _draw_tracked(draw, W2 // 2, 750 * S,
                      "Log fuel on the activity page to see it here.",
                      _font(24 * S, "Regular"), label_fill, anchor="mm")
        return _finish_png(img)

    if not transparent:
        draw.rectangle([m, 170 * S, W2 - m, 173 * S], fill=_c(MOONLIGHT))

    # Two big numbers: carbs per hour vs target, and the gut score.
    col_w = (W2 - 2 * m) // 2
    _draw_tracked(draw, m, 210 * S, "CARBS / HOUR", _font(28 * S, "Regular"),
                  label_fill, tracking=4 * S, anchor="la")
    carbs_font = _fit_font(f"{summary['avg_carbs']:.0f} g",
                           col_w - 12 * S, 150 * S, "Bold",
                           step=2 * S, min_size=12 * S)
    _draw_tracked(draw, m, 420 * S, f"{summary['avg_carbs']:.0f} g",
                  carbs_font, _c(MOONLIGHT), anchor="ls")
    target = summary["target_carbs"]
    target_text = (f"TARGET {target:g} g / HOUR" if target
                   else "NO TARGET SET")
    _draw_tracked(draw, m, 450 * S, target_text, _font(26 * S, "Regular"),
                  label_fill, tracking=2 * S, anchor="la")
    gx = m + col_w
    _draw_tracked(draw, gx, 210 * S, "GUT SCORE", _font(28 * S, "Regular"),
                  label_fill, tracking=4 * S, anchor="la")
    gut_font = _fit_font(f"{summary['gut_pct']}%", col_w - 12 * S,
                         150 * S, "Bold", step=2 * S, min_size=12 * S)
    _draw_tracked(draw, gx, 420 * S, f"{summary['gut_pct']}%", gut_font,
                  _c(MOONLIGHT), anchor="ls")
    _draw_tracked(draw, gx, 450 * S, "HOURS HITTING THE CARB TARGET",
                  _font(26 * S, "Regular"), label_fill, tracking=2 * S,
                  anchor="la")

    # One bar per hour, against the target line. The scale tops
    # out at the target or the biggest hour, whichever is larger.
    per_hour = summary["per_hour_carbs"]
    n = len(per_hour)
    base_y = 900
    max_h = 260
    top = max([target or 0] + per_hour) or 1
    chart_x0, chart_x1 = m, W2 - m
    slot_w = (chart_x1 - chart_x0) // max(n, 1)
    bar_w = max(8 * S, slot_w - 12 * S)
    for i, carbs in enumerate(per_hour):
        bar_h = int(carbs / top * max_h) * S
        x0 = chart_x0 + i * slot_w + (slot_w - bar_w) // 2
        fill = _c(MOONLIGHT) if target and carbs >= target else MUTED
        draw.rectangle([x0, base_y * S - bar_h, x0 + bar_w, base_y * S],
                       fill=fill)
        if n <= 12:
            _draw_tracked(draw, chart_x0 + i * slot_w + slot_w // 2,
                          920 * S, f"H{i + 1}", _font(20 * S, "Regular"),
                          label_fill, anchor="ma")
    if target:
        target_y = base_y * S - int(target / top * max_h) * S
        draw.line([(chart_x0, target_y), (chart_x1, target_y)],
                  fill=_c(MOONLIGHT), width=3 * S)
        _draw_tracked(draw, chart_x1, (base_y - int(target / top * max_h) - 8) * S,
                      "TARGET", _font(20 * S, "Regular"), _c(MOONLIGHT),
                      anchor="ra")

    _draw_dotted_row(draw, m, W2 - m, 1000 * S, "SODIUM / HOUR",
                     f"{summary['avg_sodium']:.0f} mg", label_fill,
                     text_fill, S)
    _draw_dotted_row(draw, m, W2 - m, 1050 * S, "FLUID / HOUR",
                     f"{summary['avg_fluid']:.0f} ml", label_fill,
                     text_fill, S)
    _draw_tracked(draw, m, 1140 * S,
                  f"{summary['hit_hours']} OF {summary['total_hours']} "
                  "HOURS HIT THE CARB TARGET",
                  _font(26 * S, "Regular"), label_fill, tracking=2 * S,
                  anchor="la")

    if not transparent:
        _draw_tracked(draw, m, 1300 * S, "tsukiyo.app",
                      _font(24 * S, "Regular"), label_fill, anchor="la")

    return _finish_png(img)


def _render_story_card(activity, units, route_points=None, style="dark"):
    """The story template: a 9:16 portrait card (1080x1920) for
    Instagram Stories. Big distance and fade, the moon mark, the
    route when the run has GPS, and time + rTSS at the foot -
    readable at phone-story size, with nothing small enough to
    need a pinch-zoom."""
    transparent = style == "transparent"
    S = SS
    W2, H2 = STORY_W * S, STORY_H * S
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

    if transparent:
        boxes = [(MARGIN - PANEL_PAD, 40, STORY_W - MARGIN + PANEL_PAD, 1010),
                 (MARGIN - PANEL_PAD, 1560, STORY_W - MARGIN + PANEL_PAD, 1730)]
        _draw_panels(draw, boxes, S)

    _draw_header(draw, m, S, activity, text_fill, label_fill, _c,
                 width=STORY_W)

    if not transparent:
        draw.rectangle([m, 170 * S, W2 - m, 173 * S], fill=_c(MOONLIGHT))

    # Big distance, then fade: the two numbers a story is for.
    _draw_tracked(draw, m, 260 * S, "DISTANCE", _font(28 * S, "Regular"),
                  label_fill, tracking=4 * S, anchor="la")
    dist = (activity.get("distance_display") or "").split()
    number = dist[0] if dist else MISSING
    unit = dist[1] if len(dist) > 1 else ""
    num_font = _fit_font(number, 900 * S, 260 * S, "Bold",
                         step=2 * S, min_size=12 * S)
    num_w = _tracked_width(num_font, number)
    _draw_tracked(draw, m, 560 * S, number, num_font, text_fill,
                  anchor="ls")
    if unit:
        _draw_tracked(draw, m + num_w + 24 * S, 560 * S, unit,
                      _font(72 * S, "Bold"), text_fill, anchor="ls")

    fade_pct = activity.get("fade_pct")
    _draw_tracked(draw, m, 640 * S, _fade_label(activity),
                  _font(28 * S, "Regular"), label_fill, tracking=4 * S,
                  anchor="la")
    fade_text = f"{fade_pct:.1f}%" if fade_pct is not None else MISSING
    _draw_tracked(draw, m, 820 * S, fade_text,
                  _fit_font(fade_text, 900 * S, 150 * S, "Bold",
                            step=2 * S, min_size=12 * S),
                  _c(MOONLIGHT), anchor="ls")

    # The route fills the middle of the story when the run has GPS.
    rbox = (m, 900 * S, W2 - m, 1500 * S)
    box = (rbox[0] + ROUTE_PAD * S, rbox[1] + ROUTE_PAD * S,
           rbox[2] - ROUTE_PAD * S, rbox[3] - ROUTE_PAD * S)
    projected = _project_route(route_points, box)
    projected = _clean_route(projected, S)
    if projected:
        draw.line(projected, fill=_c(MOONLIGHT), width=12 * S, joint="curve")
        r = 13 * S
        sx, sy = projected[0]
        draw.ellipse([sx - r, sy - r, sx + r, sy + r], fill=_c(MOONLIGHT))
        ex, ey = projected[-1]
        draw.ellipse([ex - r, ey - r, ex + r, ey + r], fill=_c(RED))
    else:
        _draw_tracked(draw, W2 // 2, 1200 * S, "NO GPS TRACK",
                      _font(28 * S, "Regular"), label_fill, tracking=6 * S,
                      anchor="mm")

    # Time and rTSS at the foot, then the moon mark and URL.
    items = _stats_items(activity, units)
    by_label = dict(items)
    foot = [("TIME", by_label.get("TIME", MISSING)),
            ("rTSS", by_label.get("rTSS", MISSING))]
    col_w = (W2 - 2 * m) // 2
    for i, (label, value) in enumerate(foot):
        x = m + i * col_w
        _draw_tracked(draw, x, 1600 * S, label, _font(24 * S, "Regular"),
                      label_fill, tracking=4 * S, anchor="la")
        _draw_tracked(draw, x, 1632 * S, value,
                      _fit_font(value, col_w - 12 * S, 64 * S, "Bold",
                                step=2 * S, min_size=12 * S),
                      text_fill, anchor="la")
    _draw_moon_mark(draw, m, 1780 * S, 56 * S, _c(MOONLIGHT))
    _draw_tracked(draw, m + 76 * S, 1808 * S, "tsukiyo.app",
                  _font(28 * S, "Regular"), label_fill, anchor="lm")

    return _finish_png(img, size=(STORY_W, STORY_H))


TEMPLATES = ("route", "stats", "minimal", "fade", "fuel", "story")


def render_share_image(activity, units, route_points=None, style="dark",
                       template="route"):
    """PNG bytes for one activity's share card. activity is a row
    already through main._activity_display (distance_display,
    ngp_display, rtss_display, fade_pct, quarters, and - for the
    fuel card - fuel_rows and fuel_targets, attached by the PNG
    route). template picks the layout - route, stats, minimal,
    fade, fuel, or story - and any unknown value falls back to
    route. style 'transparent' gives the same card as RGBA with
    no background; any other value is the dark card."""
    if template == "stats":
        return _render_stats_card(activity, units, style)
    if template == "minimal":
        return _render_minimal_card(activity, units, route_points, style)
    if template == "fade":
        return _render_fade_card(activity, units, style)
    if template == "fuel":
        return _render_fuel_card(activity, units, style)
    if template == "story":
        return _render_story_card(activity, units, route_points, style)
    return _render_route_card(activity, units, route_points, style)