#!/usr/bin/env python3
"""Catalogue and verify exports from an offline, read-only recording copy."""

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import stat


DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
REGULAR = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
BUFFER = 1024 * 1024
MEDIA = {".ts", ".m2ts", ".mts", ".mpg", ".mpeg", ".mp4", ".mkv"}
METADATA = {".db", ".sqlite", ".sqlite3", ".json", ".xml", ".idx", ".nav", ".mda", ".meta"}


def path_parts(relative):
    path = PurePosixPath(relative)
    if path.is_absolute() or not path.parts or ".." in path.parts or str(path) != relative:
        raise ValueError("Expected a normalised relative path")
    return path.parts


@contextmanager
def source_file(root_fd, relative):
    parts = path_parts(relative)
    directory = os.dup(root_fd)
    try:
        for component in parts[:-1]:
            child = os.open(component, DIRECTORY, dir_fd=directory)
            os.close(directory)
            directory = child
        file_fd = os.open(parts[-1], REGULAR, dir_fd=directory)
        with os.fdopen(file_fd, "rb") as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                raise ValueError("Only regular files can be exported")
            yield source
    finally:
        os.close(directory)


def classify(path, prefix):
    if prefix.startswith(b"SQLite format 3\x00"):
        return "sqlite", {}
    for size, offset in ((188, 0), (192, 4), (204, 0)):
        positions = range(offset, len(prefix) - 3, size)
        if len(positions) >= 5 and all(prefix[pos] == 0x47 for pos in positions):
            return "transport_stream", {
                "packet_bytes": size,
                "sample_packets": len(positions),
                "sample_scrambled_packets": sum(bool(prefix[pos + 3] & 0xC0) for pos in positions),
            }
    extension = PurePosixPath(path).suffix.lower()
    if extension in MEDIA:
        return "media_candidate", {}
    if extension in METADATA:
        return "metadata_candidate", {}
    return "unknown", {}


def catalogue(root):
    entries = []
    root_fd = os.open(root, DIRECTORY)
    try:
        for folder, directories, files, descriptor in os.fwalk(".", dir_fd=root_fd):
            directories.sort()
            for name in files:
                relative = str(PurePosixPath(folder) / name)
                if not stat.S_ISREG(os.stat(name, dir_fd=descriptor, follow_symlinks=False).st_mode):
                    continue
                with source_file(root_fd, relative) as source:
                    metadata = os.fstat(source.fileno())
                    kind, details = classify(relative, source.read(4096))
                entries.append({
                    "path": relative, "bytes": metadata.st_size,
                    "modified_ns": metadata.st_mtime_ns, "kind": kind, **details,
                })
    finally:
        os.close(root_fd)
    return sorted(entries, key=lambda entry: entry["path"])


def sidecar_candidates(entries):
    """Suggest same-stem siblings without assigning programme titles or indexes."""
    paths = {entry["path"] for entry in entries}
    groups = []
    for entry in entries:
        media = PurePosixPath(entry["path"])
        if media.suffix.lower() != ".mpg":
            continue
        siblings = [str(media.with_suffix(ext)) for ext in (".mda", ".nav")]
        groups.append({"media": str(media), "sidecars": [name for name in siblings if name in paths]})
    return groups


def hash_stream(stream):
    digest = hashlib.sha256()
    size = 0
    while chunk := stream.read(BUFFER):
        size += len(chunk)
        digest.update(chunk)
    return size, digest.hexdigest()


def identity(metadata):
    return (metadata.st_dev, metadata.st_ino, metadata.st_size,
            metadata.st_mtime_ns, metadata.st_ctime_ns)


def inspect_selection(root_fd, selected):
    snapshots = {}
    for relative in selected:
        if relative in snapshots:
            raise ValueError("Duplicate export path")
        with source_file(root_fd, relative) as source:
            snapshots[relative] = os.fstat(source.fileno())
            kind, details = classify(relative, source.read(4096))
            if kind == "transport_stream" and details["sample_scrambled_packets"]:
                raise ValueError("Scrambling flags found in sample. Preserve the image for supported recovery.")
    if not snapshots:
        raise ValueError("Select at least one file")
    if "_manifest.json" in {path_parts(name)[0] for name in snapshots}:
        raise ValueError("The export manifest name is reserved")
    return snapshots


def copy_file(root_fd, destination, relative, metadata):
    target = destination.joinpath(*path_parts(relative))
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    digest = hashlib.sha256()
    size = 0
    with source_file(root_fd, relative) as source:
        if identity(os.fstat(source.fileno())) != identity(metadata):
            raise ValueError("Source changed since export planning")
        with target.open("xb") as output:
            while chunk := source.read(BUFFER):
                digest.update(chunk)
                size += output.write(chunk)
            output.flush()
            os.fsync(output.fileno())
        if size != metadata.st_size or identity(os.fstat(source.fileno())) != identity(metadata):
            raise ValueError("Source changed during export")
    sha256 = digest.hexdigest()
    with target.open("rb") as output:
        if hash_stream(output) != (size, sha256):
            raise ValueError("Export read-back verification failed")
    return {"path": relative, "bytes": size, "modified_ns": metadata.st_mtime_ns, "sha256": sha256}


def write_json(path, value):
    with path.open("x", encoding="utf-8") as output:
        json.dump(value, output, indent=2)
        output.write("\n")
        output.flush()
        os.fsync(output.fileno())


def export(root, destination, selected):
    if destination.resolve().is_relative_to(root.resolve()):
        raise ValueError("Use a separate destination outside the recovery copy")
    root_fd = os.open(root, DIRECTORY)
    try:
        snapshots = inspect_selection(root_fd, selected)
        required = sum(item.st_size for item in snapshots.values())
        if required > shutil.disk_usage(destination.parent).free:
            raise ValueError(f"Destination needs at least {required} free bytes plus filesystem overhead")
        destination.mkdir(mode=0o700)
        files = [copy_file(root_fd, destination, name, info) for name, info in snapshots.items()]
        manifest = {"version": 1, "files": files}
        write_json(destination / "_manifest.json", manifest)
        return manifest
    finally:
        os.close(root_fd)


def verify(directory):
    root_fd = os.open(directory, DIRECTORY)
    try:
        with source_file(root_fd, "_manifest.json") as index:
            manifest = json.load(index)
        files = manifest["files"]
        if manifest.get("version") != 1 or not files:
            raise ValueError("Missing or unsupported export manifest")
        seen = set()
        for item in files:
            name = item["path"]
            if name in seen or name == "_manifest.json":
                raise ValueError("Invalid export manifest path")
            seen.add(name)
            with source_file(root_fd, name) as source:
                if hash_stream(source) != (item["bytes"], item["sha256"]):
                    raise ValueError(f"Export verification failed for {name}")
        return len(files)
    finally:
        os.close(root_fd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="operation", required=True)
    inventory = sub.add_parser("catalogue")
    inventory.add_argument("source", type=Path)
    inventory.add_argument("catalogue", type=Path)
    transfer = sub.add_parser("export")
    transfer.add_argument("source", type=Path)
    transfer.add_argument("destination", type=Path)
    transfer.add_argument("files", nargs="+")
    validation = sub.add_parser("verify")
    validation.add_argument("destination", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        if args.operation == "catalogue":
            if args.catalogue.resolve().is_relative_to(args.source.resolve()):
                raise ValueError("Keep the catalogue outside the recovery copy")
            entries = catalogue(args.source)
            write_json(args.catalogue, {"version": 1, "files": entries,
                                        "same_stem_candidates": sidecar_candidates(entries)})
            print(f"Catalogued {len(entries)} files")
        elif args.operation == "export":
            print(f"Verified {len(export(args.source, args.destination, args.files)['files'])} exports")
        else:
            print(f"Verified {verify(args.destination)} exports")
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"Recovery stopped: {error}\n")


if __name__ == "__main__":
    main()
