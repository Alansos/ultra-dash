"""Generate the Tsukiyo PWA icons from the 月 mark.

Run: python scripts/generate_pwa_icons.py
Writes app/static/icons/icon-192.png, icon-512.png, icon-180.png,
and app/static/favicon.png (32x32, same volt mark).

Stdlib only (a small zlib PNG writer) so the icons can be regenerated
on any machine without new dependencies. The mark is the real 月
glyph from Noto Sans JP Bold, rasterized once to a 64x64 coverage
mask and embedded below as hex - no font file is needed on the
machine that runs this script. The 192 and 180 icons draw the mark
full-bleed, the same as the logo; the 512 icon is maskable, so its
mark is inset to the central 80% safe zone (the OS mask crops the
outer 10%). Volt moon mark on a midnight background.
"""

import binascii
import struct
import sys
import zlib
from pathlib import Path

BG = (11, 14, 18)      # #0B0E12
MARK = (190, 242, 100)  # #BEF264 volt

MASK_N = 64
MOON_MASK_HEX = "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000002008dd8d4d7d6d9f1f4ebd6d7d7d7d7d7d7d7d7d7d7d7d7d7d7d7d7d7d7d7d7d7d7d7d7d7d7eff3f3efd7d7d5d8b100000000000000000000000000000000000300abffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffd800000000000000000000000000000000000300a6fefbfefefefefffefdfefefefefefefefefefefefefefefefefefefefefefefefefefefefffffefefefcfed100000000000000000000000000000000000300a7fffcfffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffdffd200000000000000000000000000000000000300a7fffcfffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffdffd200000000000000000000000000000000000300a7fffcfffffffffffefbfbfbfbfbfbfbfbfbfbfbfbfbfbfbfbfbfbfbfbfbfbfbfbfbfbfbfefffffffffffdffd200000000000000000000000000000000000300a7fffcfffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffdffd200000000000000000000000000000000000300a7fffcfffffffdffdc777877777777777777777777777777777777777777777777777779ebfffefffffffdffd200000000000000000000000000000000000300a7fffcfffffffcffb8000000000000000000000000000000000000000000000000000000d7fffdfffffffdffd200000000000000000000000000000000000300a7fffcfffffffcffbe040604040404040404040404040404040404040404040404050408dbfffdfffffffdffd200000000000000000000000000000000000300a7fffcfffffffcffbd000200000000000000000000000000000000000000000000010004dafffdfffffffdffd200000000000000000000000000000000000300a7fffcfffffffcffbd000200000000000000000000000000000000000000000000010004dafffdfffffffdffd200000000000000000000000000000000000300a7fffcfffffffcffbd010301010101010101010101010101010101010101010101020105dafffdfffffffdffd200000000000000000000000000000000000300a7fffcfffffffcffbb000000000000000000000000000000000000000000000000000000d9fffdfffffffdffd200000000000000000000000000000000000300a7fffcfffffffcffc4141513131313131313131313131313131313131313131313141318defffdfffffffdffd200000000000000000000000000000000000300a7fffcfffffffffffdeeedededededededededededededededededededededededededeffefffffffffffdffd200000000000000000000000000000000000300a7fffcfffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffdffd200000000000000000000000000000000000300a7fffcfffffffffffffefefefefefefefefefefefefefefefefefefefefefefefefefefefffffffffffffdffd200000000000000000000000000000000000300a7fffcfffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffdffd200000000000000000000000000000000000300a7fffcfffffffffffffefefefefefefefefefefefefefefefefefefefefefefefefefefefffffffffffffdffd200000000000000000000000000000000000300a7fffcfffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffdffd200000000000000000000000000000000000300abfffcfffffffffffefcfbfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfefffffffffffdffd200000000000000000000000000000000000200b1fffcfffffffcffc01f211f1f1f1f1f1f1f1f1f1f1f1f1f1f1f1f1f1f1f1f1f1f201f23dffffdfffffffdffd200000000000000000000000000000000000200b5fffcfffffffbffae000000000000000000000000000000000000000000000000000000d9fffdfffffffdffd200000000000000000000000000000000000200bcfffcfffffffbffa6020602020202020202020202020202020202020202020202030206dafffdfffffffdffd200000000000000000000000000000000000200cafffcfffffffbff97000400000000000000000000000000000000000000000000010004dafffdfffffffdffd200000000000000000000000000000000010001d4fffdfffffffbff84000400000000000000000000000000000000000000000000010004dafffdfffffffdffd200000000000000000000000000000000010009ddfffdfffffffbff73030703030303030303030303030303030303030303030303040307dafffdfffffffdffd200000000000000000000000000000000010014e9fffefffffffbff4d000000000000000000000000000000000000000000000000000000d8fffdfffffffdffd200000000000000000000000000000000020022fbfffffffffffdff7c43484646464646464646464646464646464646464646464647454ae5fffefffffffdffd20000000000000000000000000000000002003bfffefffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffdffd200000000000000000000000000000000040060fffcfffffffffffffefdfdfdfdfdfdfdfdfdfdfdfdfdfdfdfdfdfdfdfdfdfdfdfdfdfdfdfffffffffffffdffd200000000000000000000000000000000040089fffbfffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffdffd2000000000000000000000000000000000200bcfffcfffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffdffd200000000000000000000000000000001000fe8fffdfffffffffffefefefefefefefefefefefefefefefefefefefefefefefefefefefefefffffffffffffdffd200000000000000000000000000000003003efffdfffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffdffd2000000000000000000000000000000040083fffbfffffffffffff3f2f3f2f2f2f2f2f2f2f2f2f2f2f2f2f2f2f2f2f2f2f2f2f2f2f2f2f3fdfffffffffffdffd20000000000000000000000000000000102d0fffdfffffffcffc41415141414141414141414141414141414141414141414141414141417ddfffdfffffffdffd20000000000000000000000000000030137fdfefffffffffbff810000000000000000000000000000000000000000000000000000000000d9fffdfffffffdffd2000000000000000000000000000003009bfffbfffffffffeff3c0104010101010101010101010101010101010101010101010101020105dafffdfffffffdffd20000000000000000000000000002011cf1fefefffffffdffdc060001000000000000000000000000000000000000000000000000010004dafffdfffffffdffd20000000000000000000000000004008dfffcfffffffffbff8e000300000000000000000000000000000000000000000000000000010004dafffdfffffffdffd2000000000000000000000000020123f3fdfefffffffffefc2f000300000000000000000000000000000000000000000000000000010004dafffdfffffffdffd20000000000000000000000000400acfffcfffffffffcffbf00020000000000000000000000000000000000000000000000000000010004dafffdfffffffdffd20000000000000000000000040054fffcfffffffffffcff4c00040000000000000000000000000000000000000000000000000000010004dafffdfffffffdffd200000000000000000000030021ecfdfdfffffffffcffcb0202000000000000000000000000000000000203020202020202020202030206d9fffdfffffffdffd200000000000000000002000ccdfffcfffffffffffcff480003000000000000000000000000000000000000000000000000000000000000e1fffdfffffffdffd10000000000000000030007b8fffcfffffffffffcffb300030000000000000000000000000000000003413a312c272422201f1f2021267dfefefffffffffdffc90000000000000000000bb7fffbfffffffffffefcf5260102000000000000000000000000000000030199fffefffefdfcfcfcfcfcfbfefffffffffffffffcffb3000000000000000031c5fffbfffffffffffffaff6d000300000000000000000000000000000000020014ecfefefffffffffffffffffffdfffffffffffffcff85000000000000000084fffffcfffffffffffbffab0003010000000000000000000000000000000000040088fffbfffefefefefefefefefffffffffffffffcfe3a00000000000000000045e6fffbfffffffbffcd0c0201000000000000000000000000000000000000020120f5fefefffffffffffffffffffffffffffef9ffb5010000000000000000020021c8fffbfffbffda1c000200000000000000000000000000000000000000000300a9fffbfffffffffffffffffffefefcfbffffd91d0100000000000000000004000cb5fffaffd920000300000000000000000000000000000000000000000004014bfffafcfcfcfcfcfcfcfdfffffffffff79d16000100000000000000000000030005abffc11900030000000000000000000000000000000000000000000001000bebfffffffffffffffffffff9e1b7732600000200000000000000000000000002000d830b000300000000000000000000000000000000000000000000000001006d9d9695908a81776b5c472b0f000000030100000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
MASK = bytes.fromhex(MOON_MASK_HEX)
assert len(MASK) == MASK_N * MASK_N, (
    "moon mask is truncated - re-copy the MOON_MASK_HEX line in full")

ICONS = [
    ("icon-192.png", 192, 0.0),
    ("icon-512.png", 512, 0.1),
    ("icon-180.png", 180, 0.0),
]

# Browser-tab favicon: same volt mark, full-bleed at 32x32.
FAVICON = ("favicon.png", 32, 0.0)


def _sample(u, v):
    """Bilinear sample of the mask at fractional coords (u, v),
    each in [0, MASK_N). Returns coverage 0..1."""
    x = min(max(u, 0.0), MASK_N - 1.001)
    y = min(max(v, 0.0), MASK_N - 1.001)
    x0, y0 = int(x), int(y)
    fx, fy = x - x0, y - y0

    def m(ix, iy):
        return MASK[iy * MASK_N + ix] / 255.0

    top = m(x0, y0) * (1 - fx) + m(x0 + 1, y0) * fx
    bot = m(x0, y0 + 1) * (1 - fx) + m(x0 + 1, y0 + 1) * fx
    return top * (1 - fy) + bot * fy


def _chunk(kind, data):
    out = struct.pack(">I", len(data)) + kind + data
    return out + struct.pack(">I", binascii.crc32(kind + data) & 0xFFFFFFFF)


def _png_bytes(size, inset):
    """Minimal truecolor RGB PNG: one filter byte (none) per scanline.
    Each output pixel blends the volt moon mark over the midnight
    background by the mask coverage at that point."""
    raw = bytearray()
    mark = size * (1 - 2 * inset)
    off = size * inset
    for y in range(size):
        raw.append(0)
        row = bytearray(BG * size)
        for x in range(size):
            u = (x + 0.5 - off) / mark * MASK_N - 0.5
            v = (y + 0.5 - off) / mark * MASK_N - 0.5
            if 0 <= u < MASK_N and 0 <= v < MASK_N:
                cov = _sample(u, v)
                if cov > 0:
                    i = x * 3
                    row[i] = round(BG[0] + (MARK[0] - BG[0]) * cov)
                    row[i + 1] = round(BG[1] + (MARK[1] - BG[1]) * cov)
                    row[i + 2] = round(BG[2] + (MARK[2] - BG[2]) * cov)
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
        path.write_bytes(_png_bytes(size, inset))
        width, height = _check_png(path, size)
        print(f"wrote {path} ({width}x{height}, {path.stat().st_size} bytes)")
    fav_name, fav_size, fav_inset = FAVICON
    fav_path = out_dir.parent / fav_name
    fav_path.write_bytes(_png_bytes(fav_size, fav_inset))
    width, height = _check_png(fav_path, fav_size)
    print(f"wrote {fav_path} ({width}x{height}, {fav_path.stat().st_size} bytes)")
    print("All icons are valid PNGs.")


if __name__ == "__main__":
    sys.exit(main())
