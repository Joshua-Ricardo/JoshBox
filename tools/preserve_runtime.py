#!/usr/bin/env python3
"""Preserve explicitly selected libraries and modules from an offline firmware copy."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil


def preserve(source, destination, names):
    source = source.resolve(strict=True)
    destination = destination.resolve()
    if destination.is_relative_to(source):
        raise ValueError("Destination must be outside the offline source tree")
    files = {}
    for name in names:
        relative = Path(name)
        if relative.is_absolute() or ".." in relative.parts or not re.search(
                r"(\.so(?:\.[^/]+)*|\.ko(?:\.(?:gz|xz|zst))?)$", relative.name):
            raise ValueError(f"Expected a relative library or module path: {name}")
        candidate = source / relative
        if candidate.resolve(strict=True) != candidate or not candidate.is_file():
            raise ValueError(f"Expected a regular file without symlinks: {name}")
        files[relative] = candidate
    destination.mkdir(mode=0o700)
    report = {}
    for relative, candidate in files.items():
        output = destination / relative
        output.parent.mkdir(parents=True, exist_ok=True)
        with candidate.open("rb") as original, output.open("xb") as copy:
            shutil.copyfileobj(original, copy)
        with output.open("rb") as copy:
            report[str(relative)] = {
                "bytes": output.stat().st_size,
                "sha256": hashlib.file_digest(copy, "sha256").hexdigest(),
            }
    (destination / "runtime-receipt.json").write_text(json.dumps(report, indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("paths", nargs="+")
    args = parser.parse_args()
    try:
        preserve(args.source, args.destination, args.paths)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Runtime preservation stopped: {exc}\n")


if __name__ == "__main__":
    main()
