#!/usr/bin/env python3
"""Receive an approved read-only eMMC capture over key-authenticated rescue SSH."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from tools.verify_backups import EXPECTED_BYTES

REGIONS = {"user": "emmc-user.img", "boot1": "emmc-boot1.img", "boot2": "emmc-boot2.img"}


def acquire(device, destination, known_hosts):
    if not re.fullmatch(r"mmcblk[0-9]", device):
        raise ValueError("Expected the serial-verified mmcblk device basename")
    destination.mkdir(mode=0o700)
    ssh = ["ssh", "-T", "-oBatchMode=yes", "-oStrictHostKeyChecking=yes",
           "-oConnectTimeout=5", "-oServerAliveInterval=10", "-oServerAliveCountMax=3",
           "-oGlobalKnownHostsFile=/dev/null", f"-oUserKnownHostsFile={known_hosts}",
           "root@192.168.77.2"]
    report = {}
    for region, filename in REGIONS.items():
        expected = EXPECTED_BYTES[filename]
        with tempfile.NamedTemporaryFile(mode="w+b", dir=destination, prefix=f".{filename}.", delete=False) as file:
            partial = Path(file.name)
            try:
                subprocess.run([*ssh, "/bin/rescue-storage", "read-emmc", device, region],
                               stdin=subprocess.DEVNULL, stdout=file, check=True, timeout=3600)
                file.flush()
                os.fsync(file.fileno())
                if partial.stat().st_size != expected:
                    raise ValueError(f"{filename} expected {expected} bytes")
                file.seek(0)
                digest = hashlib.file_digest(file, "sha256").hexdigest()
                partial.rename(destination / filename)
            finally:
                partial.unlink(missing_ok=True)
        report[filename] = {"bytes": expected, "sha256": digest}
    (destination / "receipt.json").write_text(json.dumps(report, indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("device")
    parser.add_argument("destination", type=Path)
    parser.add_argument("--known-hosts", required=True, type=Path)
    args = parser.parse_args()
    try:
        acquire(args.device, args.destination, args.known_hosts.resolve(strict=True))
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Acquisition stopped: {exc}\n")


if __name__ == "__main__":
    main()
