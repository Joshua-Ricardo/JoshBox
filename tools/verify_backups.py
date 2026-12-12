#!/usr/bin/env python3
"""Compare two private, already acquired sets of Fetch eMMC image files."""

import argparse
import hashlib
import json
import stat
import sys
from pathlib import Path

EXPECTED_BYTES = {
    "emmc-user.img": 0xEC000000,
    "emmc-boot1.img": 0x200000,
    "emmc-boot2.img": 0x200000,
}


def image_digest(path, expected):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size != expected:
        raise ValueError(f"{path.name} must be a regular file of {expected} bytes")
    with path.open("rb") as image:
        return hashlib.file_digest(image, "sha256").hexdigest()


def verify(first, second):
    report = {}
    for name, size in EXPECTED_BYTES.items():
        primary = first / name
        copy = second / name
        digest = image_digest(primary, size)
        if primary.samefile(copy):
            raise ValueError(f"{name} points to the same file in both sets")
        if digest != image_digest(copy, size):
            raise ValueError(f"{name} differs between copies")
        report[name] = {"bytes": size, "sha256": digest}
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("first", type=Path)
    parser.add_argument("second", type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(verify(args.first, args.second), indent=2))
    except (OSError, ValueError) as exc:
        print(f"Backup verification failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
