#!/usr/bin/env python3
"""Rasterise the desktop fonts into one anti-aliased glyph atlas (JBF1) for fetch-surface.

No third-party packages: a small TrueType reader (glyf outlines, simple and composite,
cmap formats 4 and 12, hmtx) and a scanline rasteriser with 16 sub-scanlines and exact
horizontal span coverage.

Atlas layout (little endian), read by surface.c and desktop_font.py:
  "JBF1" u16 font_count
  per font: u16 size, i16 ascent, i16 descent, i16 line_height, u16 glyph_count,
            then glyph_count * (u32 codepoint, u16 advance_64ths, i16 left, i16 top,
                                u16 width, u16 height, u32 bitmap_offset)
  then the 8-bit coverage bitmaps (row major, `width` bytes per row).
`top` is the bitmap's first row above the baseline (positive up).
"""
import argparse
import hashlib
import math
from pathlib import Path
import struct

ROOT = Path(__file__).resolve().parents[1]
FONTS = ROOT / "vendor-userspace/desktop/fonts"
# Inter 4.1 (https://github.com/rsms/inter/releases/tag/v4.1, Inter-4.1.zip sha256
# 9883fdd4a49d4fb66bd8177ba6625ef9a64aa45899767dde3d36aa425756b11e), SIL OFL 1.1.
PINNED = {
    "Inter-Regular.ttf": "40d692fce188e4471e2b3cba937be967878f631ad3ebbbdcd587687c7ebe0c82",
    "Inter-SemiBold.ttf": "78a843fade9d4612a5567302fb595b56976eb5fcebf4fea5a5912d638bafcde3",
    "Inter-Bold.ttf": "288316099b1e0a47a4716d159098005eef7c0066921f34e3200393dbdb01947f",
}
TEXT = ([chr(c) for c in range(32, 127)] + [chr(c) for c in range(160, 256)]
        + list("‘’‚“”„‹›–—…•·×÷−←↑→↓▲▶▼◀●○■□✓★€™"))
DIGITS = list("0123456789:-–. ")
# (file, pixel size, characters). Font ids are the list positions (desktop_font.py).
FACES = (
    ("Inter-Regular.ttf", 15, TEXT),    # 0 caption
    ("Inter-Regular.ttf", 18, TEXT),    # 1 small
    ("Inter-SemiBold.ttf", 18, TEXT),   # 2 small strong
    ("Inter-Regular.ttf", 21, TEXT),    # 3 body
    ("Inter-SemiBold.ttf", 21, TEXT),   # 4 body strong
    ("Inter-SemiBold.ttf", 26, TEXT),   # 5 title
    ("Inter-Bold.ttf", 34, TEXT),       # 6 heading
    ("Inter-Bold.ttf", 46, TEXT),       # 7 display
    ("Inter-Bold.ttf", 80, DIGITS),     # 8 big digits
)


class TrueType:
    def __init__(self, data):
        self.data = data
        count = struct.unpack_from(">H", data, 4)[0]
        self.tables = {}
        for i in range(count):
            tag, _, offset, length = struct.unpack_from(">4sIII", data, 12 + 16 * i)
            self.tables[tag.decode("latin-1")] = (offset, length)
        head = self.tables["head"][0]
        self.upem = struct.unpack_from(">H", data, head + 18)[0]
        self.long_loca = struct.unpack_from(">h", data, head + 50)[0] == 1
        hhea = self.tables["hhea"][0]
        self.ascender, self.descender, self.line_gap = struct.unpack_from(">hhh", data, hhea + 4)
        self.metrics = struct.unpack_from(">H", data, hhea + 34)[0]
        self.glyphs = struct.unpack_from(">H", data, self.tables["maxp"][0] + 4)[0]
        self.cmap = self._cmap()

    def _cmap(self):
        base = self.tables["cmap"][0]
        count = struct.unpack_from(">H", self.data, base + 2)[0]
        best = None
        for i in range(count):
            platform, encoding, offset = struct.unpack_from(">HHI", self.data, base + 4 + 8 * i)
            fmt = struct.unpack_from(">H", self.data, base + offset)[0]
            if platform == 3 and fmt == 12:
                best = (base + offset, 12)
            elif platform == 3 and encoding == 1 and fmt == 4 and best is None:
                best = (base + offset, 4)
        table, fmt = best
        mapping = {}
        if fmt == 12:
            groups = struct.unpack_from(">I", self.data, table + 12)[0]
            for g in range(groups):
                start, end, glyph = struct.unpack_from(">III", self.data, table + 16 + 12 * g)
                for code in range(start, min(end, 0x2FFFF) + 1):
                    mapping[code] = glyph + code - start
            return mapping
        segments = struct.unpack_from(">H", self.data, table + 6)[0] // 2
        ends = table + 14
        starts = ends + 2 * segments + 2
        deltas = starts + 2 * segments
        ranges = deltas + 2 * segments
        for s in range(segments):
            end = struct.unpack_from(">H", self.data, ends + 2 * s)[0]
            start = struct.unpack_from(">H", self.data, starts + 2 * s)[0]
            delta = struct.unpack_from(">h", self.data, deltas + 2 * s)[0]
            offset = struct.unpack_from(">H", self.data, ranges + 2 * s)[0]
            for code in range(start, end + 1):
                if code == 0xFFFF:
                    continue
                if offset == 0:
                    glyph = (code + delta) & 0xFFFF
                else:
                    at = ranges + 2 * s + offset + 2 * (code - start)
                    glyph = struct.unpack_from(">H", self.data, at)[0]
                    glyph = (glyph + delta) & 0xFFFF if glyph else 0
                mapping[code] = glyph
        return mapping

    def advance(self, glyph):
        hmtx = self.tables["hmtx"][0]
        return struct.unpack_from(">H", self.data, hmtx + 4 * min(glyph, self.metrics - 1))[0]

    def _location(self, glyph):
        loca = self.tables["loca"][0]
        if self.long_loca:
            a, b = struct.unpack_from(">II", self.data, loca + 4 * glyph)
        else:
            a, b = (2 * v for v in struct.unpack_from(">HH", self.data, loca + 2 * glyph))
        return self.tables["glyf"][0] + a, b - a

    def contours(self, glyph, depth=0):
        """Closed contours as lists of (x, y, on_curve) in font units."""
        offset, length = self._location(glyph)
        if length == 0 or depth > 8:
            return []
        count = struct.unpack_from(">h", self.data, offset)[0]
        if count < 0:
            return self._composite(offset + 10, depth)
        ends = struct.unpack_from(f">{count}H", self.data, offset + 10)
        points = ends[-1] + 1 if count else 0
        at = offset + 10 + 2 * count
        at += 2 + struct.unpack_from(">H", self.data, at)[0]  # instructions
        flags = []
        while len(flags) < points:
            flag = self.data[at]
            at += 1
            repeat = 0
            if flag & 8:
                repeat = self.data[at]
                at += 1
            flags.extend([flag] * (repeat + 1))
        coords = []
        for short, same in ((2, 16), (4, 32)):
            value, values = 0, []
            for flag in flags[:points]:
                if flag & short:
                    delta = self.data[at]
                    at += 1
                    value += delta if flag & same else -delta
                elif not flag & same:
                    value += struct.unpack_from(">h", self.data, at)[0]
                    at += 2
                values.append(value)
            coords.append(values)
        result, first = [], 0
        for end in ends:
            result.append([(coords[0][i], coords[1][i], bool(flags[i] & 1))
                           for i in range(first, end + 1)])
            first = end + 1
        return result

    def _composite(self, at, depth):
        result = []
        while True:
            flags, glyph = struct.unpack_from(">HH", self.data, at)
            at += 4
            if flags & 1:
                dx, dy = struct.unpack_from(">hh", self.data, at)
                at += 4
            else:
                dx, dy = struct.unpack_from(">bb", self.data, at)
                at += 2
            a, b, c, d = 1.0, 0.0, 0.0, 1.0
            if flags & 8:
                a = d = struct.unpack_from(">h", self.data, at)[0] / 16384
                at += 2
            elif flags & 0x40:
                a, d = (v / 16384 for v in struct.unpack_from(">hh", self.data, at))
                at += 4
            elif flags & 0x80:
                a, b, c, d = (v / 16384 for v in struct.unpack_from(">hhhh", self.data, at))
                at += 8
            if not flags & 2:
                dx = dy = 0  # point matching: not used by Inter's Latin glyphs
            for contour in self.contours(glyph, depth + 1):
                result.append([(a * x + c * y + dx, b * x + d * y + dy, on) for x, y, on in contour])
            if not flags & 0x20:
                return result


def flatten(contour, scale):
    """Quadratic contour to a closed polyline in pixels (y down)."""
    pts = [(x * scale, -y * scale, on) for x, y, on in contour]
    if not pts:
        return []
    # Insert implied on-curve midpoints between consecutive off-curve points.
    full = []
    for i, p in enumerate(pts):
        q = pts[(i + 1) % len(pts)]
        full.append(p)
        if not p[2] and not q[2]:
            full.append(((p[0] + q[0]) / 2, (p[1] + q[1]) / 2, True))
    start = next(i for i, p in enumerate(full) if p[2])
    full = full[start:] + full[:start]
    line = [full[0][:2]]
    i = 1
    n = len(full)
    while i <= n:
        p = full[i % n]
        if p[2]:
            line.append(p[:2])
            i += 1
        else:
            q = full[(i + 1) % n]
            p0 = line[-1]
            steps = max(2, int(math.hypot(q[0] - p0[0], q[1] - p0[1]) / 2) + 2)
            for k in range(1, steps + 1):
                t = k / steps
                line.append(((1 - t) ** 2 * p0[0] + 2 * (1 - t) * t * p[0] + t * t * q[0],
                             (1 - t) ** 2 * p0[1] + 2 * (1 - t) * t * p[1] + t * t * q[1]))
            i += 2
    return line


SUB = 16


def rasterise(polylines):
    xs = [x for line in polylines for x, _ in line]
    ys = [y for line in polylines for _, y in line]
    if not xs:
        return 0, 0, 0, 0, b""
    left, top = math.floor(min(xs)), math.floor(min(ys))
    width, height = math.ceil(max(xs)) - left, math.ceil(max(ys)) - top
    edges = []
    for line in polylines:
        for (x0, y0), (x1, y1) in zip(line, line[1:] + line[:1]):
            if y0 != y1:
                edges.append((x0 - left, y0 - top, x1 - left, y1 - top))
    cover = [0.0] * (width * height)
    for row in range(height):
        base = row * width
        for s in range(SUB):
            y = row + (s + 0.5) / SUB
            crossings = []
            for x0, y0, x1, y1 in edges:
                if (y0 <= y < y1) or (y1 <= y < y0):
                    crossings.append((x0 + (y - y0) * (x1 - x0) / (y1 - y0), 1 if y1 > y0 else -1))
            crossings.sort()
            winding = 0
            for (xa, wa), (xb, _) in zip(crossings, crossings[1:]):
                winding += wa
                if winding == 0 or xb <= xa:
                    continue
                xa, xb = max(0.0, xa), min(float(width), xb)
                ia, ib = int(xa), int(xb)
                if ia == ib:
                    if ia < width:
                        cover[base + ia] += (xb - xa) / SUB
                    continue
                cover[base + ia] += (ia + 1 - xa) / SUB
                for col in range(ia + 1, ib):
                    cover[base + col] += 1 / SUB
                if ib < width:
                    cover[base + ib] += (xb - ib) / SUB
    pixels = bytes(min(255, int(round(min(1.0, c) ** 0.9 * 255))) for c in cover)
    return left, top, width, height, pixels


def build():
    fonts, blob = [], bytearray()
    cache = {}
    for name, size, chars in FACES:
        path = FONTS / name
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != PINNED[name]:
            raise SystemExit(f"{name} does not match the pinned Inter 4.1 file")
        font = cache.setdefault(name, TrueType(data))
        scale = size / font.upem
        ascent = round(font.ascender * scale)
        descent = round(-font.descender * scale)
        line = round((font.ascender - font.descender + font.line_gap) * scale)
        glyphs = []
        for char in sorted(set(chars), key=ord):
            glyph = font.cmap.get(ord(char))
            if not glyph:
                continue
            polylines = [flatten(c, scale) for c in font.contours(glyph)]
            left, top, width, height, pixels = rasterise([p for p in polylines if len(p) > 2])
            advance = round(font.advance(glyph) * scale * 64)
            glyphs.append((ord(char), advance, left, -top, width, height, len(blob)))
            blob += pixels
        fonts.append((size, ascent, descent, line, glyphs))
    out = bytearray(b"JBF1" + struct.pack("<H", len(fonts)))
    for size, ascent, descent, line, glyphs in fonts:
        out += struct.pack("<HhhhH", size, ascent, descent, line, len(glyphs))
        for glyph in glyphs:
            out += struct.pack("<IHhhHHI", *glyph)
    return bytes(out + blob)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    atlas = build()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(atlas)
    print(f"FONT_ATLAS bytes={len(atlas)} sha256={hashlib.sha256(atlas).hexdigest()}")


if __name__ == "__main__":
    main()
