"""Tests for the Tsukiyo moon mark on share cards.

The share-image header used to draw 4 bars (the old Ultra Dash
fade-mark). It now draws the moon glyph (U+6708) in Noto Sans JP
Bold, subset to just that glyph, matching base.html and the PWA
icons. Inter has no CJK glyphs, so the moon needs its own font.
"""

import io

from PIL import Image, ImageDraw, ImageFont

from app.share_image import (
    MOON_CHAR,
    MOON_FONT_PATH,
    _draw_moon_mark,
    render_share_image,
)

VOLT = (190, 242, 100)
BG = (14, 14, 14)


def _count_volt_pixels(img, box):
    """Pixels close to volt lime inside box."""
    region = img.convert("RGB").crop(box)
    count = 0
    for r, g, b in region.get_flattened_data():
        if 170 <= r <= 210 and g >= 220 and 80 <= b <= 120:
            count += 1
    return count


def test_moon_font_file_exists_and_is_small():
    """The subset font ships with the app and stays tiny: a single
    glyph, not the whole Noto Sans JP font."""
    assert MOON_FONT_PATH.is_file()
    assert MOON_FONT_PATH.stat().st_size < 20_000


def test_moon_font_loads_and_renders_moon():
    """The bundled font loads in Pillow and renders the moon glyph:
    a roughly square CJK glyph, not Inter's tall narrow NO GLYPH
    box (which is what a font without the glyph draws)."""
    assert ord(MOON_CHAR) == 0x6708
    font = ImageFont.truetype(str(MOON_FONT_PATH), 64)
    img = Image.new("RGB", (80, 80), BG)
    draw = ImageDraw.Draw(img)
    draw.text((40, 40), MOON_CHAR, font=font, fill=VOLT, anchor="mm")
    px = img.load()
    xs = [x for y in range(80) for x in range(80) if px[x, y] != BG]
    ys = [y for y in range(80) for x in range(80) if px[x, y] != BG]
    assert xs and ys
    assert max(xs) - min(xs) + 1 >= 40
    assert max(ys) - min(ys) + 1 >= 40


def test_draw_moon_mark_draws_volt_pixels():
    """_draw_moon_mark fills the size box with volt pixels."""
    img = Image.new("RGB", (64, 64), BG)
    draw = ImageDraw.Draw(img)
    _draw_moon_mark(draw, 0, 0, 64, VOLT)
    assert _count_volt_pixels(img, (0, 0, 64, 64)) > 50


def _card_activity(**overrides):
    """An activity dict as _activity_display produces it, for direct
    render calls (no HTTP round trip)."""
    activity = {
        "start_time": "2026-09-27T06:00:00",
        "distance_display": "10.0 km",
        "duration_s": 3600,
        "ngp_display": "5:00",
        "elev_gain_m": 5,
        "rtss_display": "412",
        "fade_pct": None,
    }
    activity.update(overrides)
    return activity


def test_rendered_card_header_has_moon_mark():
    """The rendered card's header shows the moon mark: volt pixels
    in the mark box (MARGIN, 64) to (MARGIN + 64, 128) at final
    1080x1350 size."""
    points = [(41.75 + i * 0.001, -88.25 + i * 0.001) for i in range(10)]
    png = render_share_image(
        _card_activity(), "km", route_points=points, style="dark")
    img = Image.open(io.BytesIO(png))
    img.load()
    assert img.size == (1080, 1350)
    assert _count_volt_pixels(img, (72, 64, 136, 128)) > 20
