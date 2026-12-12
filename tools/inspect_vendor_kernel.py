#!/usr/bin/env python3
"""Find ARM zImage payloads and Linux build markers in a private slot copy."""
import argparse
import bz2
from collections import Counter
import json
import lzma
from math import log2
from pathlib import Path
import re
import struct
import zlib

LIMIT = 64 * 1024 * 1024
MAGIC = b"\x18\x28\x6f\x01"
FORMATS = (
    ("gzip", b"\x1f\x8b\x08", lambda: zlib.decompressobj(31)),
    ("xz", b"\xfd7zXZ\0", lzma.LZMADecompressor),
    ("bzip2", b"BZh", bz2.BZ2Decompressor),
)
CONFIG_KEYS = (
    "ARM", "AEABI", "VFP", "ARCH_BRCMSTB", "BCMGENET", "MMC_SDHCI_BRCMSTB",
    "AHCI_BRCM", "USB", "MEDIA_SUPPORT", "DVB_CORE", "EXT4_FS", "XFS_FS",
    "MODULES", "MODVERSIONS", "CMDLINE_FORCE",
)


def inspect(data):
    headers = []
    for match in re.finditer(re.escape(MAGIC), data):
        offset = match.start() - 36
        if offset < 0 or match.start() + 12 > len(data):
            continue
        start, end = struct.unpack_from("<II", data, match.start() + 4)
        if not 0 < end - start <= len(data) - offset:
            continue
        headers.append({"offset": offset, "bytes": end - start})
        if len(headers) == 8:
            break
    for header in headers:
        start = header["offset"]
        image = data[start:start + header["bytes"]]
        for codec, magic, start_decoder in FORMATS:
            for idx, match in enumerate(re.finditer(re.escape(magic), image)):
                if idx == 64:
                    break
                try:
                    plain = start_decoder().decompress(image[match.start():], LIMIT)
                except (ValueError, OSError, EOFError, zlib.error, lzma.LZMAError):
                    continue
                version = re.search(rb"Linux version ([0-9][^\s\x00]{1,67})", plain)
                if not version:
                    continue
                report = dict(header, architecture="ARM zImage", compression=codec,
                              release=version[1].decode("ascii", errors="replace"))
                begin = plain.find(b"IKCFG_ST")
                end = plain.find(b"IKCFG_ED", begin + 8)
                if begin >= 0 and end > begin:
                    config = zlib.decompressobj(31).decompress(plain[begin + 8:end], 1024 * 1024)
                    values = dict(re.findall(rb"(?m)^CONFIG_(\w+)=(.*)$", config))
                    report["embedded_config"] = {key: values[key.encode()].decode(errors="replace")
                                                  for key in CONFIG_KEYS if key.encode() in values}
                return report
    return {"zimage_candidates": headers, "release": None}


def compare_slots(left, right):
    """Compare equal-sized offline slots without exposing their header bytes."""
    if not left or len(left) != len(right):
        raise ValueError("Expected two nonempty slots with equal lengths")
    prefix = next((i for i, (a, b) in enumerate(zip(left, right)) if a != b), len(left))
    page = 4096
    reports = []
    for data in (left, right):
        payload_end = len(data.rstrip(b"\0"))
        sample = data[page:min(payload_end, 17 * page)]
        counts = Counter(sample)
        entropy = -sum((count / len(sample)) * log2(count / len(sample))
                       for count in counts.values())
        reports.append({"last_nonzero_exclusive": payload_end,
                        "zero_tail_bytes": len(data) - payload_end,
                        "sample_bytes": len(sample),
                        "sample_entropy_bits_per_byte": round(entropy, 4) if sample else None})
    used = max(report["last_nonzero_exclusive"] for report in reports)
    equal_pages = Counter()
    for i in range(0, used - page + 1, page):
        block = left[i:i + page]
        if block == right[i:i + page]:
            equal_pages["zero" if not block.strip(b"\0") else "nonzero"] += 1
    return {"common_prefix_bytes": prefix,
            "equal_full_4k_blocks_before_padding": sum(equal_pages.values()),
            "equal_nonzero_4k_blocks_before_padding": equal_pages["nonzero"],
            "slots": reports}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument("--compare", type=Path, help="compare with a second offline slot")
    args = parser.parse_args()
    if not args.path.is_file() or args.path.stat().st_size > LIMIT:
        parser.error("Expected an offline kernel slot copy of at most 64 MiB")
    data = args.path.read_bytes()
    if args.compare is not None:
        if not args.compare.is_file() or args.compare.stat().st_size != len(data) or not data:
            parser.error("Expected a second offline copy of the same nonzero length")
        print(json.dumps(compare_slots(data, args.compare.read_bytes()), indent=2))
    else:
        print(json.dumps(inspect(data), indent=2))


if __name__ == "__main__":
    main()
