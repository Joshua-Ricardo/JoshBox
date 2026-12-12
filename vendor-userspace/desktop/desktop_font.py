"""Text metrics for the desktop, from the same glyph atlas fetch-surface draws with.

The atlas (tools/build_font_atlas.py) sits beside this module in the RAM bundle as
jbfont.bin. Without it (a bare checkout) widths are estimated, so layout still works.
"""
from pathlib import Path
import struct
import unicodedata

HERE = Path(__file__).resolve().parent
CANDIDATES = (HERE / "jbfont.bin", HERE.parents[1] / "build/desktop/jbfont.bin")

# Font ids (tools/build_font_atlas.py FACES).
CAPTION, SMALL, SMALL_BOLD, BODY, BODY_BOLD, TITLE, HEADING, DISPLAY, DIGITS = range(9)
SIZES = (15, 18, 18, 21, 21, 26, 34, 46, 80)
# Typographic replacements for characters the atlas lacks.
REPLACE = {"′": "'", "″": '"', " ": " ", " ": " ", " ": " ",
           "‐": "-", "‑": "-", "‒": "–", "―": "—", "‛": "‘",
           "‹": "‹", "›": "›", "\t": " ", "\r": " ", "\n": " "}


class Metrics:
    def __init__(self, path=None):
        self.fonts = []  # per font: (line height, ascent, {codepoint: advance in 64ths})
        for candidate in ([Path(path)] if path else CANDIDATES):
            try:
                self._load(candidate.read_bytes())
                self.path = candidate
                break
            except (OSError, ValueError, struct.error):
                self.fonts = []
        else:
            self.path = None

    def _load(self, data):
        if data[:4] != b"JBF1":
            raise ValueError("not a JBF1 atlas")
        count = struct.unpack_from("<H", data, 4)[0]
        at = 6
        for _ in range(count):
            size, ascent, descent, line, glyphs = struct.unpack_from("<HhhhH", data, at)
            at += 10
            advances = {}
            for _ in range(glyphs):
                code, advance = struct.unpack_from("<IH", data, at)
                advances[code] = advance
                at += 18
            self.fonts.append((line, ascent, advances))

    def has(self, font, char):
        if not self.fonts:
            return 32 <= ord(char) < 0x2000
        return ord(char) in self.fonts[font][2]

    def width(self, text, font):
        if not self.fonts:
            return int(len(text) * SIZES[font] * 0.56)
        advances = self.fonts[font][2]
        fallback = advances.get(ord("?"), 0)
        return (sum(advances.get(ord(c), fallback) for c in text) + 32) // 64

    def line(self, font):
        return self.fonts[font][0] if self.fonts else int(SIZES[font] * 1.2)


METRICS = Metrics()


def clean(text, font=BODY):
    """Printable text the atlas can draw: no control characters, no unknown glyphs.

    Known substitutes first, then the unaccented letter (NFKD), and only then nothing.
    """
    out = []
    for char in str(text):
        char = REPLACE.get(char, char)
        if char == " " or METRICS.has(font, char):
            out.append(char)
            continue
        if unicodedata.category(char)[0] == "C":
            continue
        base = "".join(c for c in unicodedata.normalize("NFKD", char)
                       if not unicodedata.combining(c) and METRICS.has(font, c))
        out.append(base)
    return "".join(out)


def width(text, font):
    return METRICS.width(text, font)


def ellipsize(text, font, limit):
    """`text` cut to `limit` pixels with an ellipsis."""
    text = clean(text, font)
    if limit <= 0:
        return ""
    if METRICS.width(text, font) <= limit:
        return text
    dots = "…"
    room = limit - METRICS.width(dots, font)
    low, high = 0, len(text)
    while low < high:  # longest prefix that fits
        mid = (low + high + 1) // 2
        if METRICS.width(text[:mid], font) <= room:
            low = mid
        else:
            high = mid - 1
    return text[:low].rstrip(" ,.;:-–") + dots if low else ""


def wrap(text, font, limit, lines=2):
    """Word-wrap into at most `lines` lines; the last one ends with an ellipsis if cut."""
    words = clean(text, font).split()
    result, current = [], ""
    for index, word in enumerate(words):
        trial = f"{current} {word}".strip()
        if METRICS.width(trial, font) <= limit or not current:
            current = trial
            continue
        result.append(current)
        current = word
        if len(result) == lines - 1:
            current = " ".join(words[index:])
            break
    if current:
        result.append(current)
    if len(result) > lines:
        result = result[:lines]
    if result:
        result[-1] = ellipsize(result[-1], font, limit)
    return result
