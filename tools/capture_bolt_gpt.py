#!/usr/bin/env python3
"""Capture and validate only GPT metadata through bounded BOLT reads."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import zlib

from tools.bolt_acquire import REGIONS, dedicated_uart
from tools.check_gpt import HEADER, SECTOR, validate


def geometry(raw, lba, sectors):
    sig, rev, size, crc, reserved, current, alternate, first, last, _, entries, count, width, _ = HEADER.unpack_from(raw)
    if sig != b"EFI PART" or rev != 0x10000 or reserved or not HEADER.size <= size <= SECTOR:
        raise ValueError("Unexpected GPT header")
    check = bytearray(raw[:size])
    check[16:20] = bytes(4)
    if zlib.crc32(check) != crc:
        raise ValueError("GPT header CRC mismatch")
    if (current != lba or alternate != (sectors - 1 if lba == 1 else 1)
            or not 0 < count * width <= 65536 or width < 128 or width % 128):
        raise ValueError("Unexpected GPT geometry")
    count_bytes = (count * width + SECTOR - 1) // SECTOR * SECTOR
    end = entries + count_bytes // SECTOR
    if not 1 < first <= last < sectors - 1:
        raise ValueError("Invalid GPT usable range")
    if not (2 <= entries < end <= first if lba == 1 else last < entries < end <= sectors - 1):
        raise ValueError("Partition entries outside GPT metadata range")
    return entries * SECTOR, count_bytes


def capture(bolt, image):
    size = REGIONS["flash0"]
    sectors = size // SECTOR
    image.truncate(size)
    for lba in (1, sectors - 1):
        offset = lba * SECTOR
        header = bolt.read_verified("flash0", offset, SECTOR)
        table, count = geometry(header, lba, sectors)
        image.seek(offset)
        image.write(header)
        for block in range(0, count, 4096):
            data = bolt.read_verified("flash0", table + block, min(4096, count - block))
            image.seek(table + block)
            image.write(data)
    image.flush()
    os.fsync(image.fileno())
    return validate(image, size)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    try:
        args.directory.mkdir(mode=0o700)
        with dedicated_uart("/dev/serial0", args.directory / "uart.log") as bolt:
            bolt.diagnostic("info")
            # Only GPT sectors are written; the other extents are sparse.
            with (args.directory / "gpt-metadata.sparse").open("x+b") as image:
                result = capture(bolt, image)
        report = args.directory / "gpt-report.json"
        report.write_text(json.dumps(result, indent=2) + "\n")
        print(f"Validated both GPT copies and {len(result['partitions'])} partitions.")
        print("Local report SHA-256:", hashlib.sha256(report.read_bytes()).hexdigest())
    except (ImportError, OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"GPT capture stopped: {exc}\n")


if __name__ == "__main__":
    main()
