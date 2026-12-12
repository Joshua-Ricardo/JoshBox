#!/usr/bin/env python3
"""Commit and independently recheck firmware chunks on the dedicated backup PC."""

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile

from tools.bolt_acquire import read_command

SSH = [
    "ssh", "-T", "-oBatchMode=yes", "-oStrictHostKeyChecking=yes",
    "-oIdentitiesOnly=yes", "-oConnectTimeout=5", "-oServerAliveInterval=5",
    "-oServerAliveCountMax=2", "-i", str(Path("~/.ssh/joshbox_backup").expanduser()),
    "fetchbackup@192.168.1.133",
]

REMOTE = r"""
import hashlib, os, pathlib, re, stat, sys, tempfile
action, snapshot, name, raw_size, digest = sys.argv[1:]
if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,47}", snapshot):
    sys.exit("Invalid backup namespace")
if not re.fullmatch(r"flash[012](?:\.devtree)?-[0-9a-f]{8}\.bin", name):
    sys.exit("Invalid chunk name")
size = int(raw_size)
if not 0 < size <= 0x400000 or not re.fullmatch(r"[0-9a-f]{64}", digest):
    sys.exit("Invalid size or checksum")
root = pathlib.Path("/home/fetchbackup/backups")
if root.resolve(strict=True) != root or not root.is_dir():
    sys.exit("Backup root is missing, not a directory, or a symlink")
folder = root / snapshot
if action == "put":
    folder.mkdir(mode=0o700, exist_ok=True)
if not stat.S_ISDIR(folder.lstat().st_mode):
    sys.exit("Backup namespace must be a directory")
dest = folder / name
def check():
    with os.fdopen(os.open(dest, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as fp:
        found = os.fstat(fp.fileno())
        if not stat.S_ISREG(found.st_mode) or found.st_size != size:
            sys.exit("Existing remote chunk has wrong type or size")
        if hashlib.file_digest(fp, "sha256").hexdigest() != digest:
            sys.exit("Remote SHA-256 mismatch")
    print(f"{size} {digest}")
if action == "put":
    with tempfile.NamedTemporaryFile(dir=folder, prefix=".incoming-", delete=False) as fp:
        temp = pathlib.Path(fp.name)
        try:
            payload = sys.stdin.buffer.read(size + 1)
            if len(payload) != size or hashlib.sha256(payload).hexdigest() != digest:
                sys.exit("Upload size or SHA-256 mismatch")
            fp.write(payload)
            fp.flush()
            os.fsync(fp.fileno())
            try:
                os.link(temp, dest)
            except FileExistsError:
                pass
        finally:
            temp.unlink(missing_ok=True)
    dfd = os.open(folder, os.O_DIRECTORY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)
elif action != "check":
    sys.exit("Unknown action")
check()
"""


def receive(snapshot, region, offset, path, digest, manifest):
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,47}", snapshot):
        raise ValueError("Invalid backup namespace")
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("Expected lowercase SHA-256")
    if not path.is_file() or path.is_symlink():
        raise ValueError("Pass a regular local chunk file")
    size = path.stat().st_size
    read_command(region, offset, size)
    name = f"{region}-{offset:08x}.bin"
    expected = f"{size} {digest}"
    receipt = {"region": region, "offset": offset, "bytes": size, "sha256": digest, "file": name}
    with manifest.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        record = (json.loads(manifest.read_text()) if manifest.exists()
                  else {"snapshot": snapshot, "chunks": {}})
        if record["snapshot"] != snapshot:
            raise ValueError("Manifest is for a different backup snapshot")
        previous = record["chunks"].get(name)
        if previous is not None and previous != receipt:
            raise ValueError("Manifest already has a different receipt for this chunk")
        with path.open("rb") as data:
            if hashlib.file_digest(data, "sha256").hexdigest() != digest:
                raise ValueError("Local bytes differ from the expected SHA-256")
            args = [snapshot, name, str(size), digest]
            if previous is None:
                data.seek(0)
                result = ssh("put", args, stdin=data)
                if result != expected:
                    raise ValueError("Remote upload acknowledgement was unexpected")
            if ssh("check", args) != expected:
                raise ValueError("Remote independent check was unexpected")
        record["chunks"][name] = receipt
        with tempfile.NamedTemporaryFile(mode="w", dir=manifest.parent, delete=False) as out:
            temp = Path(out.name)
            try:
                json.dump(record, out, indent=2, sort_keys=True)
                out.write("\n")
                out.flush()
                os.fsync(out.fileno())
                temp.replace(manifest)
            finally:
                temp.unlink(missing_ok=True)
    return receipt


def ssh(action, args, stdin=subprocess.DEVNULL):
    remote_command = shlex.join(["python3", "-c", REMOTE, action, *args])
    return subprocess.check_output([*SSH, remote_command], stdin=stdin, timeout=40, text=True).strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot")
    parser.add_argument("region")
    parser.add_argument("offset", type=lambda value: int(value, 0))
    parser.add_argument("chunk", type=Path)
    parser.add_argument("sha256")
    parser.add_argument("--manifest", required=True, type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(receive(args.snapshot, args.region, args.offset, args.chunk,
                                 args.sha256, args.manifest)))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Chunk transfer stopped: {exc}\n")


if __name__ == "__main__":
    main()
