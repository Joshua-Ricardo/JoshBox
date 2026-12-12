#!/usr/bin/env python3
"""Validate GPT headers and partition-array CRCs in an offline disk image."""

import argparse
import json
from pathlib import Path
import stat
import struct
import zlib

SECTOR = 512
HEADER = struct.Struct("<8sIIIIQQQQ16sQIII")


def parse_header(stream, lba, disk_sectors):
    stream.seek(lba * SECTOR)
    raw = stream.read(SECTOR)
    if len(raw) != SECTOR:
        raise ValueError("Truncated GPT header sector")
    sig, rev, size, crc, reserved, current, other, first, last, guid, entries, count, width, array_crc = HEADER.unpack_from(raw)
    if sig != b"EFI PART" or rev != 0x10000 or reserved or not HEADER.size <= size <= SECTOR:
        raise ValueError(f"Invalid GPT header at LBA {lba}")
    check = bytearray(raw[:size])
    check[16:20] = bytes(4)
    if zlib.crc32(check) != crc:
        raise ValueError(f"GPT header CRC mismatch at LBA {lba}")
    if not (current == lba and other in (1, disk_sectors - 1) and other != current
            and 1 < first <= last < disk_sectors - 1 and 1 <= count
            and width >= 128 and width % 128 == 0 and 0 < count * width <= 4 * 1024 * 1024
            and entries > 1 and entries * SECTOR + count * width <= disk_sectors * SECTOR):
        raise ValueError(f"GPT geometry is outside the disk at LBA {lba}")
    table_end = entries + (count * width + SECTOR - 1) // SECTOR
    inside_expected_copy = (table_end <= first if lba == 1
                            else last < entries < table_end <= disk_sectors - 1)
    if not inside_expected_copy:
        raise ValueError(f"GPT partition array overlaps the usable range or backup header at LBA {lba}")
    stream.seek(entries * SECTOR)
    table = stream.read(count * width)
    if len(table) != count * width or zlib.crc32(table) != array_crc:
        raise ValueError(f"GPT partition-array CRC mismatch at LBA {lba}")
    partitions = []
    for row in range(count):
        record = table[row * width:(row + 1) * width]
        if record[:16] == bytes(16):
            continue
        start, stop = struct.unpack_from("<QQ", record, 32)
        if not first <= start <= stop <= last:
            raise ValueError(f"GPT partition {row + 1} exceeds the usable range")
        partitions.append({"index": row + 1, "start_lba": start, "end_lba": stop})
    ordered = sorted(partitions, key=lambda part: part["start_lba"])
    if any(a["end_lba"] >= b["start_lba"] for a, b in zip(ordered, ordered[1:])):
        raise ValueError("GPT partitions overlap")
    return (guid, first, last, count, width, table), partitions


def validate(stream, size):
    if size % SECTOR or size < 8 * SECTOR:
        raise ValueError("Expected a complete 512-byte-sector disk image")
    sectors = size // SECTOR
    primary, partitions = parse_header(stream, 1, sectors)
    backup, _ = parse_header(stream, sectors - 1, sectors)
    if primary != backup:
        raise ValueError("Primary and backup GPT disagree")
    return {"bytes": size, "sector_bytes": SECTOR, "partitions": partitions}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    args = parser.parse_args()
    try:
        info = args.image.lstat()
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("Pass an offline regular disk image")
        with args.image.open("rb") as stream:
            print(json.dumps(validate(stream, info.st_size), indent=2))
    except (OSError, ValueError) as exc:
        parser.exit(1, f"GPT validation stopped: {exc}\n")


if __name__ == "__main__":
    main()
