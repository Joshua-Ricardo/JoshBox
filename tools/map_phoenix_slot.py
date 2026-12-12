"""Map public Phoenix runtime pins against a read-only ext4 image copy."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

from tools.compare_runtime_manifest import read_hashes

ROOTS = ("/local", "/hybroad", "/share")
MAX_FILE = 128 * 1024 * 1024
SAFE_NAME = re.compile(r"[A-Za-z0-9_.+@-]+")


def debugfs(image, request):
    return subprocess.run(
        ["debugfs", "-R", request, str(image)], capture_output=True,
        text=True, check=True, timeout=20,
    )


def candidates(image, names):
    pending = list(ROOTS)
    visited = set()
    while pending:
        directory = pending.pop()
        if len(visited) > 2500:
            raise ValueError("Directory budget exceeded")
        visited.add(directory)
        for line in debugfs(image, f"ls -p {directory}").stdout.splitlines():
            fields = line.split("/")
            if len(fields) < 7 or not fields[1].isdigit():
                continue
            _, inode, mode, _, _, name, size, *_ = fields
            if name in (".", "..") or not SAFE_NAME.fullmatch(name):
                continue
            path = f"{directory}/{name}"
            if mode.startswith("04"):
                if path not in visited:
                    pending.append(path)
            elif name in names:
                yield name, path, inode, mode, size


def compare(image, pins):
    found = {}
    with TemporaryDirectory(prefix="fetch-slot-map-") as directory:
        sample = Path(directory) / "candidate"
        for name, path, inode, mode, size in candidates(image, pins):
            state = "unverified file type or size"
            if mode.startswith("10") and size.isdigit() and 0 < int(size) <= MAX_FILE:
                debugfs(image, f"dump <{inode}> {sample}")
                if sample.is_file():
                    with sample.open("rb") as stream:
                        digest = hashlib.file_digest(stream, "sha256").hexdigest()
                    state = "exact match" if digest in pins[name] else "different binary"
                    sample.unlink()
            found.setdefault(name, []).append({"path": path, "state": state})
    return {name: found.get(name, []) for name in sorted(pins)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("vendor_manifest", type=Path)
    parser.add_argument("browser_manifest", type=Path)
    parser.add_argument("catalog", type=Path)
    parser.add_argument("image", type=Path)
    args = parser.parse_args()
    pins = read_hashes(args.vendor_manifest.read_text() + "\n" + args.browser_manifest.read_text(),
                      json.loads(args.catalog.read_text()))
    result = compare(args.image, pins)
    counts = Counter()
    for rows in result.values():
        states = {row["state"] for row in rows}
        status = next((s for s in ("exact match", "different binary", "unverified file type or size")
                       if s in states), "not located")
        counts[status] += 1
    print(json.dumps({"by_basename": counts, "files": result}, indent=2))


if __name__ == "__main__":
    main()
