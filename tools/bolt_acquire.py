#!/usr/bin/env python3
"""Bounded BOLT diagnostics and firmware reads for a dedicated UART session."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import os
from pathlib import Path
import re
import subprocess
import termios
import time

SCRATCH = 0x02800000
CHUNK = 0x400000
REGIONS = {"flash0": 0xEC000000, "flash1": 0x200000, "flash2": 0x200000,
           "flash0.devtree": CHUNK}
PROBE_REGIONS = {"flash0.Android": 0xEBFFBE00 - 0x6F404400, "flash0.kernel0": 0x4000000}
DIAGNOSTICS = frozenset(("info", "show devices", "ifconfig"))
PROMPT = re.compile(rb"(?:^|\n)BOLT>[ \t]*$")
STATUS = re.compile(rb"(?m)^\*\*\* command status = (-?\d+)[ \t]*$")


def read_command(region, offset, size):
    limit = REGIONS.get(region, PROBE_REGIONS.get(region))
    if limit is None:
        raise ValueError("Storage region is outside the read allowlist")
    if offset < 0 or size < 512 or offset % 512 or size % 512:
        raise ValueError("Reads must be positive and sector-aligned")
    cap = 4096 if region in PROBE_REGIONS else CHUNK
    if size > cap or offset + size > limit:
        raise ValueError("Read exceeds the region or reviewed scratch RAM")
    return f"load -raw -nz -rawfs -offset=0x{offset:x} -addr={SCRATCH:08x} -max=0x{size:x} {region}:"


class Bolt:
    def __init__(self, port, journal):
        self.port, self.journal = port, journal
        self.failed = False
        self.initialized = False
        self.loaded_size = None

    def _run(self, command, expected_status, timeout=12):
        if self.failed:
            raise RuntimeError("Session halted after the previous failure")
        self.failed = True
        wire = command.encode("ascii") + b"\r"
        stamp = datetime.now(timezone.utc).isoformat().encode("ascii")
        self.journal.write(b"\n" + stamp + b" TX " + wire + b"\nRX ")
        self.journal.flush()
        if self.port.write(wire) != len(wire):
            raise RuntimeError("Short UART write")
        deadline = time.monotonic() + timeout
        output = bytearray()
        while time.monotonic() < deadline:
            data = self.port.read(4096)
            if not data:
                continue
            self.journal.write(data)
            self.journal.flush()
            output.extend(data)
            if len(output) > 256 * 1024:
                raise RuntimeError("UART response exceeded limit")
            clean = bytes(output).replace(b"\r\n", b"\n").replace(b"\r", b"\n")
            statuses = STATUS.findall(clean)
            if PROMPT.search(clean) and statuses:
                allowed = expected_status if isinstance(expected_status, tuple) else (expected_status,)
                if len(statuses) != 1 or int(statuses[0]) not in allowed:
                    raise RuntimeError("Unexpected BOLT command status")
                self.failed = False
                return clean
        raise TimeoutError("BOLT did not return a checked prompt within its deadline")

    def diagnostic(self, name):
        if name not in DIAGNOSTICS:
            raise ValueError("Diagnostic is outside the allowlist")
        if not self.initialized and name != "info":
            raise RuntimeError("Establish the BOLT identity using info first")
        result = self._run(name, 0)
        if name == "info":
            if not all(item in result for item in (b"Total memory: 3072MB", b"Boot Device: EMMC",
                                                   b"0x06FFC000 - 0x09200000")):
                self.failed = True
                raise RuntimeError("Unexpected BOLT hardware identity or reservation")
            self.initialized = True
        return result

    def load(self, region, offset, size):
        if not self.initialized:
            raise RuntimeError("Establish the BOLT identity using info first")
        self.loaded_size = None
        result = self._run(read_command(region, offset, size), size, timeout=30)
        if (not re.search(rb"(?m)^\s*" + str(size).encode() + rb" bytes read\s*$", result)
                or not re.search(rb"(?im)^Entry address is 0x0*2800000\s*$", result)):
            self.failed = True
            raise RuntimeError("Loader did not confirm the reviewed scratch address and byte count")
        self.loaded_size = size

    def checksum(self):
        if self.loaded_size is None:
            raise RuntimeError("No verified scratch load")
        result = self._run(f"sha -addr=0x{SCRATCH:08x} -size=0x{self.loaded_size:x}", 0, timeout=30)
        hashes = re.findall(rb"(?m)^\s*([a-fA-F0-9]{64})[ \t]*$", result)
        if len(hashes) != 1 or b"Software SHA:" not in result:
            self.failed = True
            raise RuntimeError("BOLT did not report exactly one software SHA-256")
        return hashes[0].decode("ascii").lower()

    def read_verified(self, region, offset, size):
        from tools.verify_bolt_dump import recover

        if size > 4096:
            raise ValueError("Serial dump is limited to 4 KiB per verified read")
        self.load(region, offset, size)
        digest = self.checksum()
        result = self._run(f"d -b {SCRATCH:08x} {size:x}", 0, timeout=15)
        try:
            return recover(result, SCRATCH, size, digest)
        except ValueError:
            self.failed = True
            raise

    def export(self):
        if self.loaded_size is None:
            raise RuntimeError("No verified scratch load")
        # Fixed destination on the isolated Ethernet link and fixed transfer name.
        return self._run(f"save 192.168.77.1:fetch-chunk.bin {SCRATCH:08x} {self.loaded_size:x}",
                         (0, self.loaded_size), timeout=45)


def check_console_idle():
    status = subprocess.run(["tmux", "has-session", "-t", "=bolt"],
                            capture_output=True, text=True, timeout=3)
    if status.returncode == 0:
        panes = subprocess.check_output(
            ["tmux", "list-panes", "-t", "=bolt", "-F", "#{pane_current_command} #{pane_dead}"],
            text=True, timeout=3,
        ).splitlines()
        if len(panes) != 1 or panes[0] not in ("bash 0", "sh 0", "dash 0", "zsh 0"):
            raise RuntimeError("The existing bolt session is not a single idle shell")
        return
    if status.returncode != 1 or not any(
            description in status.stderr for description in
            ("can't find session: bolt", "no server running")):
        raise RuntimeError("Could not establish that the bolt session is absent")


@contextmanager
def dedicated_uart(port_path, journal_path):
    check_console_idle()
    import serial

    # pyserial exclusive locking also detects the legacy tool's exclusive flock.
    with open(journal_path, "xb", opener=lambda path, flags: os.open(path, flags, 0o600)) as journal:
        uart = serial.Serial(baudrate=115200, timeout=0.15,
                             write_timeout=1, exclusive=True)
        uart.dtr = False
        uart.rts = False
        uart.port = port_path
        with uart as port:
            fcntl.ioctl(port.fileno(), termios.TIOCEXCL)
            try:
                check_console_idle()
                yield Bolt(port, journal)
            finally:
                fcntl.ioctl(port.fileno(), termios.TIOCNXCL)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scratch-verified", required=True, action="store_true",
                        help="operator attests the documented firmware and RAM mapping are current")
    parser.add_argument("--journal", required=True, type=Path)
    parser.add_argument("operation", choices=("info", "gpt-control"))
    args = parser.parse_args()
    try:
        with dedicated_uart("/dev/serial0", args.journal) as bolt:
            print(bolt.diagnostic("info").decode("ascii", errors="replace"))
            if args.operation == "gpt-control":
                bolt.load("flash0", 0, 1024)
                print(f"GPT control SHA-256: {bolt.checksum()}")
    except (OSError, ValueError, RuntimeError, ImportError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"BOLT stopped: {exc}\n")


if __name__ == "__main__":
    main()
