"""Generate the UltraDash PWA icons from the fade-mark logo.

Run: python scripts/generate_pwa_icons.py
Writes app/static/icons/icon-192.png, icon-512.png, icon-180.png.

Stdlib only (a small zlib PNG writer) so the icons can be regenerated
on any machine without new dependencies. The mark is the same 4
volt-lime bars as the fade-mark in base.html: on a 20x20 grid the
bars are (x, y, w, h) = (1, 2, 3, 16), (6, 6, 3, 12), (11, 9, 3, 9),
(16, 13, 3, 5). The 192 and 180 icons draw the mark full-bleed, the
same as the logo; the 512 icon is maskable, so its mark is inset to
the central 80% safe zone (the OS mask crops the outer 10%).
"""

import binascii
import struct
import sys
import zlib
from pathlib import Path

BG = (14, 14, 14)      # #0E0E0E
BAR = (190, 242, 100)  # #BEF264

BARS = [(1, 2, 3, 16), (6, 6, 3, 12), (11, 9, 3, 9), (16, 13, 3, 5)]

ICONS = [
    ("icon-192.png", 192, 0.0),
    ("icon-512.png", 512, 0.1),
    ("icon-180.png", 180, 0.0),
]


def _bar_rects(size, inset):
    """Pixel rects (x0, y0, x1, y1, half-open) for the mark on a canvas
    of `size`, with `inset` fraction kept clear on each side."""
    mark = size * (1 - 2 * inset)
    off = size * inset
    scale = mark / 20.0
    rects = []
    for (x, y, w, h) in BARS:
        rects.append((
            round(off + x * scale),
            round(off + y * scale),
            round(off + (x + w) * scale),
            round(off + (y + h) * scale),
        ))
    return rects


def _chunk(kind, data):
    out = struct.pack(">I", len(data)) + kind + data
    return out + struct.pack(">I", binascii.crc32(kind + data) & 0xFFFFFFFF)


def _png_bytes(size, rects):
    """Minimal truecolor RGB PNG: one filter byte (none) per scanline."""
    raw = bytearray()
    for y in range(size):
        raw.append(0)
        row = bytearray(BG * size)
        for (x0, y0, x1, y1) in rects:
            if y0 <= y < y1:
                row[x0 * 3:x1 * 3] = BAR * (x1 - x0)
        raw += row
    ihdr = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n"
            + _chunk(b"IHDR", ihdr)
            + _chunk(b"IDAT", zlib.compress(bytes(raw), 9))
            + _chunk(b"IEND", b""))


def _check_png(path, size):
    """Re-read a PNG and assert it is really that size (8-bit RGB)."""
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n", f"{path} is not a PNG"
    length, kind = struct.unpack(">I4s", data[8:16])
    assert kind == b"IHDR", f"{path} has no IHDR chunk"
    width, height, depth, color = struct.unpack(">IIBB", data[16:26])
    assert (width, height) == (size, size), (
        f"{path} is {width}x{height}, expected {size}x{size}")
    assert depth == 8 and color == 2, (
        f"{path} is not 8-bit RGB (depth {depth}, color {color})")
    return width, height


def main():
    out_dir = Path(__file__).resolve().parent.parent / "app" / "static" / "icons"
    out_dir.mkdir(parents=True, exist_ok=True)
    for (name, size, inset) in ICONS:
        path = out_dir / name
        path.write_bytes(_png_bytes(size, _bar_rects(size, inset)))
        width, height = _check_png(path, size)
        print(f"wrote {path} ({width}x{height}, {path.stat().st_size} bytes)")
    print("All icons are valid PNGs.")


if __name__ == "__main__":
    sys.exit(main())