#!/usr/bin/env python3
"""Run atftpd on an IPv4 socket bound to the direct Fetch link."""
import argparse
import os
from pathlib import Path
import socket
import subprocess

from devnet import PI, verify


def serve(port, directory, daemon, interface, local_test):
    if os.geteuid() == 0:
        raise ValueError("Start the TFTP server as an unprivileged user")
    if directory.stat().st_mode & 0o222:
        raise ValueError("The TFTP staging directory must be read-only")
    for entry in directory.iterdir():
        if (entry.name not in ("probe.txt", "rescue.zim", "m616t.dtb", "SHA256SUMS")
                or entry.is_symlink() or not entry.is_file() or entry.stat().st_mode & 0o222):
            raise ValueError("TFTP staging must contain only read-only boot files")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as listener:
        if local_test:
            listener.bind(("127.0.0.1", port))
        else:
            verify(interface, "wlan0")
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, interface.encode() + b"\0")
            listener.bind((PI, port))
        print(f"TFTP socket {listener.getsockname()}", flush=True)
        os.dup2(listener.fileno(), 0)
        os.execv(daemon, [str(daemon), "--tftpd-timeout", "120", "--maxthread", "2",
                          "--no-multicast", "--logfile", "-", str(directory)])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--daemon", type=Path, default=Path("build/host/usr/sbin/atftpd"))
    parser.add_argument("--interface", default="eth0")
    parser.add_argument("--port", type=int, default=69)
    parser.add_argument("--local-test", action="store_true")
    args = parser.parse_args()
    try:
        serve(args.port, args.directory.resolve(strict=True),
              args.daemon.resolve(strict=True), args.interface, args.local_test)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"TFTP: {exc}\n")


if __name__ == "__main__":
    main()
