"""Compare offline copies with PhoenixDVR's public runtime hash inventory."""
import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import re


def read_hashes(manifest, catalog):
    expected = defaultdict(set)
    for line in manifest.splitlines():
        fields = line.split()
        if len(fields) >= 2 and re.fullmatch(r"[0-9a-f]{64}", fields[0]):
            expected[Path(fields[1]).name].add(fields[0])
    module_digest = catalog["target_firmware"]["module_sha256"]
    if not re.fullmatch(r"[0-9a-f]{64}", module_digest):
        raise ValueError("Invalid Phoenix target module digest")
    expected["nexus.ko"].add(module_digest)
    return expected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("catalog", type=Path)
    parser.add_argument("copies", nargs="+", type=Path)
    args = parser.parse_args()
    expected = read_hashes(args.manifest.read_text(), json.loads(args.catalog.read_text()))
    for path in args.copies:
        hashes = expected.get(path.name)
        if hashes:
            with path.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            result = "match" if digest in hashes else "different"
        else:
            result = "no pinned comparison"
        print(path.parent.name, path.name, result)


if __name__ == "__main__":
    main()
