"""Install JoshBox over Ethernet through the stock Fetch *factory mode* — the Phoenix approach.

This replicates the proven parts of PhoenixDVR's `EthernetTransport` factory-mode handoff
(GPL-3.0, pinned 9b40ee1), but simplified for JoshBox. Phoenix installs onto the box's internal
storage, so it has to boot a RAM installer and run a whole second stage. JoshBox boots *from the
USB stick*, so none of that is needed: once the stick is prepared (see docs/SETUP_WALKTHROUGH.md)
the only thing left is to point the bootloader at it. So this module does exactly one state
change — set BOLT's ``STARTUP`` to boot JoshBox from the stick, plus ``RUNLEVEL 1`` to leave
factory mode — written with the stock factory tool and verified in *both* NVRAM copies.

Factory mode is a password-less root Telnet on a pseudo-random ``10.a.b.c`` address (found by
``discover.py`` / ``factory_address.py``). Everything that touches the network is gated behind
``allow_hardware=True`` so that:

  * the pure logic (NVRAM parse + verify, command building, shell quoting) imports and tests
    anywhere, with no box and no root, and
  * a run against a real box is always a deliberate, reviewed choice — never a side effect of
    importing this file or of a dry run.

Safety rules kept identical to Phoenix and to AGENTS.md: verify board model, kernel/boot slots,
RUNLEVEL and the eMMC CID before writing; confirm the stock factory tool's own SHA-256 before
trusting it; set only ``STARTUP`` (+ ``RUNLEVEL``); never read, write or flash
``config.bin`` / ``secure_factory.bin``; never touch the internal HDD or eMMC data; and print the
exact rollback. Nothing in this module runs on import.
"""
from __future__ import annotations

import hashlib
import re
import socket
import struct
import time

# --- Stock factory-mode facts, taken from Phoenix's EthernetTransport.cs (pinned 9b40ee1) -----

TELNET_PORT = 23
SUPPORTED_MODEL = "BCM97252SSV"            # /proc/device-tree/model must contain this
MMC_CID_PATH = "/sys/class/block/mmcblk0/device/cid"
NVRAM_PARTITIONS = ("/dev/mmcblk0p1", "/dev/mmcblk0p2")  # the two environment copies
NVRAM_READ = "dd if={part} bs=512 count=5 2>/dev/null | od -v -b"

# The stock environment tool and the exact SHA-256 Phoenix pins for it. We refuse to write
# through a binary whose bytes differ from this.
UTILITY = "/home/hybroad/bin/yuxing-utility.elf"
UTILITY_SHA256 = "ea990fceb3b6d41412fda8e739bf0ec39bbab05ce9158e41668864a859b318b4"
# How Phoenix invokes it to set one variable: `<env prefix> -env NAME VALUE`.
_ENV_WRITER = ("LD_PRELOAD= LD_LIBRARY_PATH=/lib:/usr/lib:/home/hybroad/lib "
               f"{UTILITY} -env ")

_MASK32 = 0xFFFFFFFF


# --- Shell quoting (single-quote, POSIX-safe) --------------------------------------------------

def quote(text: str) -> str:
    """Wrap `text` in single quotes, safe for the factory shell (matches Phoenix's Quote)."""
    return "'" + text.replace("'", "'\"'\"'") + "'"


# --- NVRAM environment parsing (matches Phoenix's NvramMap) ------------------------------------

def _octal(text: str) -> bytes:
    """Decode the body of `od -v -b` (offset then 3-digit octal bytes) back to raw bytes."""
    out = bytearray()
    for line in text.split("\n"):
        parts = re.split(r"\s+", line.strip())
        if len(parts) <= 1:
            continue
        if not re.fullmatch(r"[0-7]+", parts[0]):
            raise ValueError("invalid octal offset in od output")
        for token in parts[1:]:
            if not re.fullmatch(r"[0-7]{3}", token):
                raise ValueError(f"invalid octal byte {token!r} in od output")
            out.append(int(token, 8))
    return bytes(out)


def parse_env(data: bytes) -> dict[str, tuple[int, str]]:
    """Parse a BOLT NVRAM environment block into ``{name: (flags, value)}``.

    Mirrors Phoenix's NvramMap.Parse byte for byte, including the header checksum and the record
    framing, and raises ValueError on anything malformed so a bad read can never be trusted."""
    if len(data) < 2208:
        raise ValueError("short device environment")
    checksum, inverse, size = struct.unpack_from("<III", data, 0)
    if size == 0 or size > 2048 or ((checksum + inverse) & _MASK32) != _MASK32:
        raise ValueError("invalid environment header")
    actual = sum(data[160:160 + size]) & _MASK32
    if actual != checksum:
        raise ValueError("invalid environment checksum")
    at, end = 160, 160 + size
    records: dict[str, tuple[int, str]] = {}
    while at < end and data[at] != 0:
        if data[at] != 1 or at + 3 > end:
            raise ValueError("unknown environment record")
        length = data[at + 1]
        if length < 2 or at + 2 + length > end:
            raise ValueError("invalid environment record length")
        flags = data[at + 2]
        text = data[at + 3:at + 2 + length].decode("latin-1")
        equals = text.find("=")
        if equals <= 0:
            raise ValueError("invalid environment record name")
        name = text[:equals]
        if name in records:
            raise ValueError("duplicate environment record")
        records[name] = (flags, text[equals + 1:])
        at += length + 2
    if at != end - 1 or data[at] != 0:
        raise ValueError("invalid environment terminator")
    return records


def build_env(records: dict[str, tuple[int, str]], total: int = 2560) -> bytes:
    """Serialise ``{name: (flags, value)}`` back into a valid environment block.

    The inverse of parse_env, used by the tests (and handy for reasoning about a write); the box
    itself is written through the stock tool, never with a block built here."""
    body = bytearray()
    for name, (flags, value) in records.items():
        text = f"{name}={value}".encode("latin-1")
        length = len(text) + 1
        if length > 255:
            raise ValueError(f"record {name!r} too long for one NVRAM entry")
        body += bytes((1, length, flags)) + text
    body += b"\x00"                       # terminator, inside the sized region
    size = len(body)
    if size > 2048:
        raise ValueError("environment too large")
    checksum = sum(body) & _MASK32
    inverse = (~checksum) & _MASK32
    if total < 160 + size or total < 2208:
        raise ValueError("total smaller than the environment needs")
    out = bytearray(total)
    struct.pack_into("<III", out, 0, checksum, inverse, size)
    out[160:160 + size] = body
    return bytes(out)


# --- The factory-mode Telnet terminal (gated) --------------------------------------------------

class FactoryTerminal:
    """A minimal Telnet client for the stock factory shell. Dependency-free (Python 3.13 dropped
    telnetlib). Refuses all Telnet options, logs in as root, and runs one-line commands wrapped in
    unique BEGIN/END markers so output and exit status are unambiguous — exactly as Phoenix does.

    Construction opens a socket, so it is gated: pass ``allow_hardware=True`` knowingly."""

    def __init__(self, ip: str, allow_hardware: bool = False, timeout: float = 7.0):
        if not allow_hardware:
            raise RuntimeError("FactoryTerminal opens a network socket; pass allow_hardware=True")
        self._sock = socket.create_connection((ip, TELNET_PORT), timeout=timeout)
        self._sock.settimeout(1.0)
        self._buf = ""
        self._iac = bytearray()

    # -- raw Telnet read with inline IAC handling (refuse every option) --
    def _read(self) -> str:
        try:
            chunk = self._sock.recv(8192)
        except socket.timeout:
            return ""
        if not chunk:
            raise EOFError("factory terminal disconnected")
        out = bytearray()
        for b in chunk:
            if self._iac:
                self._iac.append(b)
                if len(self._iac) == 3:
                    _, verb, opt = self._iac
                    if verb in (251, 253):             # WILL / DO  -> refuse
                        reply = 254 if verb == 251 else 252  # DONT / WONT
                        self._sock.sendall(bytes((255, reply, opt)))
                    self._iac.clear()
            elif b == 255:                              # IAC
                self._iac.append(b)
            else:
                out.append(b)
        return out.decode("latin-1").replace("\r", "")

    def _wait(self, pattern: str, seconds: float) -> str:
        deadline = time.monotonic() + seconds
        acc = self._buf
        while time.monotonic() < deadline:
            if re.search(pattern, acc, re.MULTILINE | re.IGNORECASE):
                self._buf = acc
                return acc
            acc += self._read()
            if len(acc) > 2 * 1024 * 1024:
                raise IOError("oversized factory response")
            time.sleep(0.01)
        raise TimeoutError(f"factory terminal did not match {pattern!r} in {seconds}s")

    def _line(self, text: str) -> None:
        self._sock.sendall((text + "\r\n").encode("latin-1"))

    def login(self) -> None:
        reply = self._wait(r"login:\s*$|password:\s*$|^[^\n]*#\s*$", 20)
        if re.search(r"login:\s*$", reply, re.IGNORECASE):
            self._line("root")
            self._buf = ""
            reply = self._wait(r"password:\s*$|^[^\n]*#\s*$", 10)
        if re.search(r"password:\s*$", reply, re.IGNORECASE):
            self._line("")                              # no password
            self._buf = ""
            self._wait(r"^[^\n]*#\s*$", 10)
        self._buf = ""
        if self.run("id -u") != "0":
            raise IOError("factory terminal is not root")
        self.run("stty -echo")

    def run(self, command: str, seconds: float = 30.0) -> str:
        """Run one line, return its stdout, raise unless it exited 0 (matches Phoenix)."""
        if "\r" in command or "\n" in command:
            raise ValueError("factory command must be one line")
        tag = "JBX_" + hashlib.sha1(f"{time.time_ns()}{command}".encode()).hexdigest()[:24]
        self._buf = ""
        self._line(f"printf '\\n%s\\n' '{tag}_BEGIN'; {command}; code=$?; "
                   f"printf '\\n%s:%s\\n' '{tag}_END' \"$code\"")
        result = self._wait(rf"^{tag}_END:[0-9]+\s*$", seconds)
        begin = re.search(rf"^{tag}_BEGIN\s*$", result, re.MULTILINE)
        end = re.search(rf"^{tag}_END:([0-9]+)\s*$", result, re.MULTILINE)
        if not begin or not end:
            raise IOError("factory command framing not found")
        if end.group(1) != "0":
            raise IOError(f"factory command exited {end.group(1)}: {command!r}")
        return result[begin.end():end.start()].strip()

    def read_file(self, path: str) -> bytes:
        return _octal(self.run("od -v -b " + quote(path), 60))

    def close(self) -> None:
        try:
            self._sock.close()
        except OSError:
            pass


# --- The install orchestration -----------------------------------------------------------------

class UnsupportedBox(Exception):
    """The box on the wire is not the supported model in factory mode; nothing was written."""


class FactorySession:
    """Verify a box in factory mode and (only when asked, with hardware allowed) set it to boot
    JoshBox from the stick. Read-only until ``install`` is called."""

    def __init__(self, ip: str, allow_hardware: bool = False):
        self.ip = ip
        self._allow = allow_hardware
        self._term: FactoryTerminal | None = None
        self.review: dict | None = None
        self.cid_sha256: str | None = None

    # -- commands this session would send, as plain strings (pure; safe to show in a dry run) --
    @staticmethod
    def write_commands(startup_value: str) -> list[str]:
        """The exact factory-shell commands a real install would send, in order. RUNLEVEL first
        (leave factory mode / normal boot), then STARTUP (the JoshBox boot hook)."""
        return [_ENV_WRITER + "RUNLEVEL 1",
                _ENV_WRITER + "STARTUP " + quote(startup_value)]

    def _connect(self) -> FactoryTerminal:
        if self._term is None:
            self._term = FactoryTerminal(self.ip, allow_hardware=self._allow)
            self._term.login()
        return self._term

    def inspect(self) -> dict:
        """Read-only identity + environment check. Raises UnsupportedBox on any mismatch.

        Returns a review dict: identity, current STARTUP/RUNLEVEL, boot slots, cid_sha256."""
        term = self._connect()
        cmdline = term.run("cat /proc/cmdline")
        model = term.run("tr '\\000' ' ' < /proc/device-tree/model")
        if (not re.search(r"\brunlevel=4\b", cmdline)
                or "HYBROAD_PARTITION" in cmdline
                or "HYBROAD_WAYLAND_PARTITION" in cmdline
                or SUPPORTED_MODEL not in model):
            raise UnsupportedBox("not the supported factory mode / board; nothing changed")
        cid = term.run("cat " + MMC_CID_PATH).strip()
        if not re.fullmatch(r"[0-9a-fA-F]{32}", cid):
            raise UnsupportedBox("cannot verify device identity (eMMC CID)")
        self.cid_sha256 = hashlib.sha256(cid.encode("ascii")).hexdigest()
        copies = [parse_env(_octal(term.run(NVRAM_READ.format(part=part), 60)))
                  for part in NVRAM_PARTITIONS]
        if copies[0] != copies[1]:
            raise UnsupportedBox("the two NVRAM copies differ; review before any write")
        env = copies[0]
        runlevel = env.get("RUNLEVEL", (0, None))[1]
        if runlevel != "4":
            raise UnsupportedBox(f"box is not in factory mode (RUNLEVEL={runlevel})")
        self.review = {
            "identity": model.strip() + " / M616T factory",
            "cid_sha256": self.cid_sha256,
            "runlevel": runlevel,
            "kernel": env.get("KERNEL", (0, None))[1],
            "rootfs": env.get("ROOTFS", (0, None))[1],
            "startup": env.get("STARTUP", (0, None))[1],
            "startup_absent": "STARTUP" not in env,
            "env": env,
        }
        return self.review

    def _verify_contains(self, name: str, value: str) -> None:
        """Re-read both NVRAM copies and confirm both now hold name=value (matches Phoenix's
        two-copy Require())."""
        term = self._term
        assert term is not None
        for part in NVRAM_PARTITIONS:
            env = parse_env(_octal(term.run(NVRAM_READ.format(part=part), 60)))
            if env.get(name, (0, None))[1] != value:
                raise IOError(f"NVRAM readback of {part} does not show {name}={value!r}; "
                              "keep the box powered on and review the session log")

    def install(self, startup_value: str, reboot: bool = True) -> dict:
        """Set STARTUP (JoshBox boot hook) + RUNLEVEL 1, verifying both NVRAM copies after each,
        then reboot. Requires a prior inspect() and allow_hardware=True. State-changing."""
        if not self._allow:
            raise RuntimeError("install writes NVRAM; construct the session with allow_hardware=True")
        if self.review is None:
            raise RuntimeError("call inspect() first")
        term = self._connect()
        # Re-check identity right before writing (Phoenix does this; the box could have changed).
        cid = term.run("cat " + MMC_CID_PATH).strip()
        if hashlib.sha256(cid.encode("ascii")).hexdigest() != self.cid_sha256:
            raise UnsupportedBox("device identity changed; nothing written")
        if hashlib.sha256(term.read_file(UTILITY)).hexdigest() != UTILITY_SHA256:
            raise UnsupportedBox("stock factory tool SHA-256 differs; nothing written")
        term.run(_ENV_WRITER + "RUNLEVEL 1")
        self._verify_contains("RUNLEVEL", "1")
        term.run(_ENV_WRITER + "STARTUP " + quote(startup_value))
        self._verify_contains("STARTUP", startup_value)
        result = {"STARTUP": startup_value, "RUNLEVEL": "1", "rebooted": reboot}
        if reboot:
            try:
                term.run("cd /; sync; /sbin/reboot", 8)
            except (EOFError, TimeoutError):
                pass  # the box drops the connection as it reboots; expected
        return result

    def close(self) -> None:
        if self._term is not None:
            self._term.close()
            self._term = None
