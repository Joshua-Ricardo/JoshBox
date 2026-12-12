#!/usr/bin/env python3
"""Convert a fetch-surface host frame (1280x720 ARGB, little endian) to PNG over a grey
checkerboard-free dark backdrop, standing in for video where alpha is below opaque."""
import struct
import sys
import zlib

WIDTH, HEIGHT = 1280, 720


def convert(source, target, backdrop=(40, 40, 40)):
    data = open(source, "rb").read()
    rows = bytearray()
    for y in range(HEIGHT):
        rows.append(0)
        line = data[y * WIDTH * 4:(y + 1) * WIDTH * 4]
        for x in range(0, len(line), 4):
            b, g, r, a = line[x], line[x + 1], line[x + 2], line[x + 3]
            rows += bytes(((r * a + c * (255 - a)) // 255) for c_i, (r, c) in
                          enumerate(((r, backdrop[0]), (g, backdrop[1]), (b, backdrop[2])))) if a < 255 else bytes((r, g, b))
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", WIDTH, HEIGHT, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(bytes(rows), 6)) + chunk(b"IEND", b""))
    open(target, "wb").write(png)


if __name__ == "__main__":
    convert(sys.argv[1], sys.argv[2])
