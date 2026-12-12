"""Stage selected, verified clear TS exports for the JoshBox library."""

import argparse
import json
import os
from pathlib import Path
import shutil

from tools.recover_recordings import DIRECTORY, classify, copy_file, source_file, write_json


def stage(source, destination, selected, labels):
    if destination.resolve().is_relative_to(source.resolve()):
        raise ValueError("Stage playback media outside the verified export")
    root_fd = os.open(source, DIRECTORY)
    try:
        with source_file(root_fd, "_manifest.json") as handle:
            manifest = json.load(handle)
        rows = {row["path"]: row for row in manifest["files"]}
        if manifest.get("version") != 1 or len(rows) != len(manifest["files"]):
            raise ValueError("Invalid export manifest")
        if not selected or len(set(selected)) != len(selected):
            raise ValueError("Select distinct recording paths")
        media = []
        for path in selected:
            row = rows[path]
            with source_file(root_fd, path) as handle:
                info = os.fstat(handle.fileno())
                format_name, detail = classify(path, handle.read(4096))
            if (format_name != "transport_stream" or detail["sample_scrambled_packets"] or
                    info.st_size != row["bytes"]):
                raise ValueError("Selected export is not a verified-size clear TS candidate")
            metadata = labels.get(path, {})
            if not isinstance(metadata, dict):
                raise ValueError("Expected an object of confirmed metadata fields")
            media.append((path, row, info, metadata))
        required = sum(row["bytes"] for _, row, _, _ in media)
        if required > shutil.disk_usage(destination.parent).free:
            raise ValueError(f"Staging needs at least {required} free bytes")
        destination.mkdir(mode=0o700)
        try:
            scratch = destination / ".incoming"
            scratch.mkdir(mode=0o700)
            staged = []
            for index, (path, row, info, metadata) in enumerate(media, 1):
                receipt = copy_file(root_fd, scratch, path, info)
                if receipt["sha256"] != row["sha256"]:
                    raise ValueError("Selected export SHA-256 differs from the receipt")
                name = f"recovered-{index:04d}.ts"
                (scratch / path).rename(destination / name)
                sidecar = {
                    key: metadata[key] for key in ("title", "channel", "description", "recorded_at", "duration_ms")
                    if isinstance(metadata.get(key), (str, int))
                }
                sidecar.setdefault("title", f"Recovered recording {index}")
                write_json(destination / f"{name}.json", sidecar)
                staged.append({"source": path, "file": name, "sha256": receipt["sha256"],
                               "bytes": receipt["bytes"]})
            shutil.rmtree(scratch)
            write_json(destination / "_staged.json", {"version": 1, "files": staged})
            return staged
        except BaseException:
            shutil.rmtree(destination)
            raise
    finally:
        os.close(root_fd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("export", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("selection", nargs="+")
    parser.add_argument("--labels", type=Path, help="Private JSON of confirmed programme metadata")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        labels = json.loads(args.labels.read_text()) if args.labels else {}
        print(f"Staged {len(stage(args.export, args.destination, args.selection, labels))} files")
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"Staging stopped: {error}\n")


if __name__ == "__main__":
    main()
