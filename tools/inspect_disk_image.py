#!/usr/bin/env python3
"""Inspect partition and filesystem metadata in an existing regular image."""

import argparse
import json
from pathlib import Path
import stat
import subprocess


def inspect(image):
    if not stat.S_ISREG(image.lstat().st_mode):
        raise ValueError("Pass a regular image file, without symlinks")
    table = json.loads(subprocess.check_output(
        ["sfdisk", "--json", "--", str(image.resolve())], text=True, timeout=15,
    ))["partitiontable"]
    sector_size = table["sectorsize"]
    image_size = image.stat().st_size
    partitions = []
    for partition in table.get("partitions", []):
        offset = partition["start"] * sector_size
        size = partition["size"] * sector_size
        if offset < 0 or size <= 0 or offset + size > image_size:
            raise ValueError("Partition extends outside the image")
        result = subprocess.run(
            ["blkid", "-p", "-O", str(offset), "-S", str(size), "-o", "export",
             "--", str(image.resolve())],
            capture_output=True, text=True, timeout=15,
        )
        if result.returncode not in (0, 2):
            raise ValueError(f"Filesystem probe failed at byte {offset}: {result.stderr.strip()}")
        metadata = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
        partitions.append({"offset": offset, "bytes": size, "partition_type": partition.get("type"),
                           "filesystem": metadata.get("TYPE")})
    return {"bytes": image_size, "label": table["label"], "partitions": partitions}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(inspect(args.image), indent=2))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Image inspection stopped: {exc}\n")


if __name__ == "__main__":
    main()
