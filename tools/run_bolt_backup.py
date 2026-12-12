#!/usr/bin/env python3
"""Orchestrate read-only chunks after an explicit UART and socket handoff."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
from uuid import uuid4

from tools.bolt_acquire import CHUNK, REGIONS, check_console_idle, dedicated_uart
from tools.devnet import FETCH, PI, verify
from tools.receive_bolt_chunk import accept
from tools.remote_chunks import receive, ssh

MIN_FREE = 2_000_000_000


def backup(bolt, listener, snapshot, region, work, manifest, max_chunks):
    bolt.diagnostic("info")
    network = bolt.diagnostic("ifconfig")
    if not all(value in network for value in
               (b"192.168.77.2", b"255.255.255.0", b"gateway not set", b"nameserver not set")):
        raise ValueError("Fetch does not report the isolated addresses and routing")
    state = json.loads(manifest.read_text()) if manifest.exists() else {"snapshot": snapshot, "chunks": {}}
    if state["snapshot"] != snapshot:
        raise ValueError("Manifest belongs to another snapshot")
    completed = 0
    with ThreadPoolExecutor(max_workers=1) as pool:
        for offset in range(0, REGIONS[region], CHUNK):
            size = min(CHUNK, REGIONS[region] - offset)
            name = f"{region}-{offset:08x}.bin"
            receipt = state["chunks"].get(name)
            if receipt:
                digest = receipt["sha256"]
                if (receipt != {"region": region, "offset": offset, "bytes": size,
                                "sha256": digest, "file": name}
                        or ssh("check", [snapshot, name, str(size), digest]) != f"{size} {digest}"):
                    raise ValueError("Existing remote receipt could not be revalidated")
                continue
            if shutil.disk_usage(work).free < MIN_FREE + 2 * size:
                raise OSError("The Pi needs to retain 2 GB free")
            # Retain a completed local file if upload or remote verification fails.
            output = work / name
            hashfile = work / (name + ".sha256")
            if output.exists():
                if not hashfile.is_file():
                    raise ValueError("Local chunk has no recorded BOLT checksum")
                digest = hashfile.read_text().strip()
            elif hashfile.exists():
                raise ValueError("An interrupted local transfer needs review before retry")
            else:
                bolt.load(region, offset, size)
                digest = bolt.checksum()
                with hashfile.open("x") as checksum:
                    checksum.write(digest + "\n")
                    checksum.flush()
                    os.fsync(checksum.fileno())
                pending = pool.submit(accept, listener, FETCH, output, size, digest,
                                      interface="eth0")
                bolt.export()
                pending.result(timeout=45)
            receive(snapshot, region, offset, output, digest, manifest)
            # receive() checks the remote again before durably recording a receipt.
            output.unlink()
            hashfile.unlink()
            completed += 1
            print(f"Verified remotely: {region} {offset:#x} + {size}", flush=True)
            if completed >= max_chunks:
                break


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot")
    parser.add_argument("region", choices=tuple(REGIONS))
    parser.add_argument("work", type=Path)
    parser.add_argument("--max-chunks", type=int, default=1)
    parser.add_argument("--scratch-verified", required=True, action="store_true")
    args = parser.parse_args()
    try:
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,47}", args.snapshot):
            raise ValueError("Invalid snapshot name")
        if not 1 <= args.max_chunks <= 1024:
            raise ValueError("Expected a finite chunk budget from 1 through 1024")
        check_console_idle()
        verify("eth0", "wlan0")
        args.work.mkdir(mode=0o700, parents=False, exist_ok=True)
        if args.work.is_symlink() or args.work.stat().st_mode & 0o077:
            raise ValueError("Expected a private, non-symlink spool directory")
        with socket.socket(fileno=os.dup(0)) as listener:
            if (listener.getsockname() != (PI, 69)
                    or listener.getsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, 16).rstrip(b"\0")
                    != b"eth0"):
                raise ValueError("Require the owner-provisioned eth0 TFTP receive socket on stdin")
            journal_path = args.work / f"uart-{uuid4().hex}.log"
            with dedicated_uart("/dev/serial0", journal_path) as bolt:
                backup(bolt, listener, args.snapshot, args.region, args.work,
                       args.work / "manifest.json", args.max_chunks)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Backup stopped: {exc}\n")


if __name__ == "__main__":
    main()
