#!/usr/bin/env python3
"""Reconstruct a contiguous BOLT byte dump and verify its on-device SHA-256."""

import argparse
import hashlib
import os
from pathlib import Path
import re

ROW = re.compile(rb"^([0-9a-fA-F]{8})\s+(.*)$")
BYTE = re.compile(rb"[0-9a-fA-F]{2}")


def recover(capture, start, size, digest):
    if start < 0 or not 0 < size <= 1024 * 1024 or start + size > 2**32:
        raise ValueError("Expected a bounded range in 32-bit address space")
    if not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
        raise ValueError("Expected a full SHA-256 digest")
    data = bytearray()
    for line in capture.splitlines():
        match = ROW.fullmatch(line)
        if not match:
            data.clear()
            continue
        address = int(match[1], 16)
        if address == start:
            data.clear()
        if address != start + len(data):
            data.clear()
            continue
        count = min(16, size - len(data))
        tokens = match[2].split()[:count]
        if len(tokens) != count or any(BYTE.fullmatch(token) is None for token in tokens):
            data.clear()
            continue
        data.extend(bytes(int(token, 16) for token in tokens))
        if len(data) == size:
            if hashlib.sha256(data).hexdigest() == digest.lower():
                return bytes(data)
            data.clear()
    raise ValueError("No contiguous dump matches the requested range and SHA-256")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path)
    parser.add_argument("address", type=lambda value: int(value, 16))
    parser.add_argument("size", type=lambda value: int(value, 0))
    parser.add_argument("sha256")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        data = recover(args.capture.read_bytes(), args.address, args.size, args.sha256)
        with open(args.output, "xb", opener=lambda path, flags: os.open(path, flags, 0o600)) as out:
            out.write(data)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Dump verification stopped: {exc}\n")
    print(f"Verified {len(data)} bytes and saved the private copy to {args.output}")


if __name__ == "__main__":
    main()
