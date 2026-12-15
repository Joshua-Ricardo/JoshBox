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

# Phoenix's DeviceReview.MemoryLayout (Core.cs): the stock MEMCONFIG it supports. JoshBox's own
# f00.txt passes the same vmalloc/bmem values to the kernel (tools/build_usb_payload.py).
MEMORY_LAYOUT = "vmalloc=380m bmem=768m@1279m bmem=970m@2099m"

# --- JoshBox's own requirements (what its stick boot assumes) -------------------------------
# f00.txt always boots flash0.kernel0, and stage-runtime.sh reads the vendor runtime from the
# slot-0 root (mmcblk0p9, this exact geometry) and checks it against runtime.SHA256SUMS. So a
# box must run slot 0 and hold the same stock files as the owner's box (firmware 3.7.12261).
JOSHBOX_SLOTS = ("0", "0")                       # (KERNEL, ROOTFS)
RUNTIME_PARTITION = "mmcblk0p9"
RUNTIME_GEOMETRY = {"start": "335906", "size": "786432"}   # sectors; as stage-runtime.sh
# The stick the box must see (rdinit in f00.txt and stage1.sh look for these markers).
STICK_MARKERS = {"phoenix/usb-id.txt": "PHOENIX_INSTALLER_USB_V2",
                 "joshbox/usb-id.txt": "JOSHBOX_USB_V1"}
# Small boot files read back from the stick in the box and checked against its SHA256SUMS
# (Phoenix reads its own boot files back the same way before writing STARTUP).
STICK_BOOT_FILES = ("f00.txt", "stage1.sh", "init.sh", "usb-id.txt", "stage-runtime.sh",
                    "runtime.SHA256SUMS")
_MOUNT_RE = re.compile(r"^/mnt/[A-Za-z0-9/_-]+$")   # Phoenix's FindUsbMount pattern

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

    def __init__(self, ip: str, allow_hardware: bool = False, timeout: float = 7.0,
                 source: str | None = None, transcript: str | None = None):
        if not allow_hardware:
            raise RuntimeError("FactoryTerminal opens a network socket; pass allow_hardware=True")
        # Like Phoenix's DirectSocket: bind to the temporary PC address on the box's /24.
        self._sock = socket.create_connection((ip, TELNET_PORT), timeout=timeout,
                                              source_address=(source, 0) if source else None)
        self._sock.settimeout(1.0)
        self._buf = ""
        self._iac = bytearray()
        # Phoenix keeps factory-terminal.log; so do we (private evidence, never in Git).
        self._log = open(transcript, "a", encoding="utf-8") if transcript else None

    def _note(self, direction: str, text: str) -> None:
        if self._log:
            self._log.write(f"{time.strftime('%H:%M:%S')} {direction} {text}\n")
            self._log.flush()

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
        text = out.decode("latin-1").replace("\r", "")
        if text:
            self._note("<<", text)
        return text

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
        self._note(">>", text)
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

    def read_file(self, path: str, seconds: float = 60.0) -> bytes:
        return _octal(self.run("od -v -b " + quote(path), seconds))

    def close(self) -> None:
        try:
            self._sock.close()
        except OSError:
            pass
        if self._log:
            self._log.close()
            self._log = None


# --- Pure helpers for the pre-flight checks (tested offline) -----------------------------------

def parse_sums(text: str) -> list[tuple[str, str]]:
    """Parse a `sha256sum` list into [(sha256, relative path)]. Refuses anything odd (absolute
    paths, "..", bad hashes) so a stick can never steer what is read on the box."""
    out = []
    for line in text.splitlines():
        if not line.strip():
            continue
        match = re.fullmatch(r"([0-9a-f]{64}) [ *](\S+)", line.strip())
        if not match:
            raise ValueError(f"bad checksum line: {line!r}")
        rel = match.group(2)
        if rel.startswith("/") or ".." in rel.split("/") or not re.fullmatch(r"[A-Za-z0-9._/+-]+", rel):
            raise ValueError(f"unsafe checksum path: {rel!r}")
        out.append((match.group(1), rel))
    if not out:
        raise ValueError("empty checksum list")
    return out


def runtime_box_path(rel: str) -> str:
    """Where a runtime.SHA256SUMS entry comes from on the slot-0 root, exactly as
    stage-runtime.sh copies it with debugfs (paths relative to that filesystem's root)."""
    if rel == "tmp/nexus.ko":
        return "local/lib/modules/nexus.ko"
    match = re.fullmatch(r"lib/([^/]+)", rel)
    if match:
        return "local/lib/" + match.group(1)
    match = re.fullmatch(r"usr/local/bin/nxserver/([^/]+)", rel)
    if match:
        return "local/bin/nxserver/" + match.group(1)
    raise ValueError(f"runtime.SHA256SUMS lists {rel!r}, which this check does not know how "
                     "to find on the box; update runtime_box_path()")


def parse_mounts(text: str) -> list[tuple[str, str, str, str]]:
    """/proc/mounts as [(device, mount point, type, options)], octal escapes decoded."""
    def unescape(field):
        return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), field)
    out = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 4:
            out.append((unescape(parts[0]), unescape(parts[1]), parts[2], parts[3]))
    return out


def runtime_root(mounts, cmdline: str) -> str | None:
    """Where the slot-0 root (mmcblk0p9) is mounted on the running stock system, or None."""
    for device, mount, _type, _opts in mounts:
        if device == "/dev/" + RUNTIME_PARTITION:
            return mount
    if re.search(r"\broot=/dev/" + RUNTIME_PARTITION + r"\b", cmdline):
        for device, mount, _type, _opts in mounts:
            if mount == "/" and device in ("/dev/root", "rootfs"):
                return "/"
    return None


def stick_mounts(mounts) -> list[tuple[str, str]]:
    """FAT mounts the stock system made under /mnt (Phoenix's FindUsbMount): [(device, mount)]."""
    return [(device, mount) for device, mount, kind, _opts in mounts
            if kind == "vfat" and _MOUNT_RE.match(mount)]


def join(root: str, rel: str) -> str:
    return root.rstrip("/") + "/" + rel


def slot_problem(env: dict) -> str | None:
    """A plain reason this box's NVRAM is not one JoshBox supports, or None. Phoenix's rules
    (valid KERNEL/ROOTFS slot, exact MEMCONFIG), then JoshBox's own: slot 0."""
    kernel = env.get("KERNEL", (0, None))[1]
    rootfs = env.get("ROOTFS", (0, None))[1]
    memory = env.get("MEMCONFIG", (0, None))[1]
    if kernel not in ("0", "1") or rootfs not in ("0", "1"):
        return f"unsupported firmware slot selection (KERNEL={kernel}, ROOTFS={rootfs})"
    if memory != MEMORY_LAYOUT:
        return f"unsupported memory layout (MEMCONFIG={memory!r})"
    if (kernel, rootfs) != JOSHBOX_SLOTS:
        return (f"this box runs its software from slot {kernel}/{rootfs}; JoshBox has only been "
                "proven on boxes running slot 0, which it boots from")
    return None


# --- The install orchestration -----------------------------------------------------------------

class UnsupportedBox(Exception):
    """The box on the wire is not one JoshBox supports, or a check failed. Nothing was written."""


class FactorySession:
    """Verify a box in factory mode and (only when asked, with hardware allowed) set it to boot
    JoshBox from the stick. Read-only until ``install`` is called.

    ``terminal`` lets the tests drive every check with a fake factory shell; real use leaves it
    out, and a FactoryTerminal is opened (only with allow_hardware=True)."""

    def __init__(self, ip: str, allow_hardware: bool = False, source: str | None = None,
                 transcript: str | None = None, terminal=None):
        self.ip = ip
        self._allow = allow_hardware
        self._source = source
        self._transcript = transcript
        self._term = terminal
        self.review: dict | None = None
        self.report: dict | None = None
        self.cid_sha256: str | None = None
        self._env: dict | None = None

    # -- commands this session would send, as plain strings (pure; safe to show in a dry run) --
    @staticmethod
    def write_commands(startup_value: str) -> list[str]:
        """The exact factory-shell commands a real install would send, in order. RUNLEVEL first
        (leave factory mode / normal boot), then STARTUP (the JoshBox boot hook)."""
        return [_ENV_WRITER + "RUNLEVEL 1",
                _ENV_WRITER + "STARTUP " + quote(startup_value)]

    def _connect(self):
        if self._term is None:
            self._term = FactoryTerminal(self.ip, allow_hardware=self._allow, source=self._source,
                                         transcript=self._transcript)
            self._term.login()
        return self._term

    def _read_env(self) -> list[dict]:
        term = self._connect()
        return [parse_env(_octal(term.run(NVRAM_READ.format(part=part), 60)))
                for part in NVRAM_PARTITIONS]

    def inspect(self) -> dict:
        """Read-only identity + environment check (Phoenix's Inspect). Raises UnsupportedBox
        with a plain message on any mismatch. Returns the review."""
        term = self._connect()
        cmdline = term.run("cat /proc/cmdline")
        model = term.run("tr '\\000' ' ' < /proc/device-tree/model")
        if (not re.search(r"\brunlevel=4\b", cmdline)
                or "HYBROAD_PARTITION" in cmdline
                or "HYBROAD_WAYLAND_PARTITION" in cmdline
                or SUPPORTED_MODEL not in model):
            raise UnsupportedBox("this is not a Fetch Mighty (BCM97252SSV) in factory mode. "
                                 "Nothing was changed.")
        cid = term.run("cat " + MMC_CID_PATH).strip()
        if not re.fullmatch(r"[0-9a-fA-F]{32}", cid):
            raise UnsupportedBox("cannot verify the device identity (eMMC CID). Nothing was changed.")
        self.cid_sha256 = hashlib.sha256(cid.encode("ascii")).hexdigest()
        copies = self._read_env()
        if copies[0] != copies[1]:
            raise UnsupportedBox("the two copies of the box's boot settings differ. Nothing was "
                                 "changed; this box needs a manual review.")
        env = copies[0]
        runlevel = env.get("RUNLEVEL", (0, None))[1]
        if runlevel != "4":
            raise UnsupportedBox(f"the box is not in factory mode (RUNLEVEL={runlevel}). "
                                 "Nothing was changed.")
        problem = slot_problem(env)
        if problem:
            raise UnsupportedBox(problem + ". Nothing was changed.")
        self._env = env
        self.review = {
            "identity": model.strip() + " / M616T factory",
            "cid_sha256": self.cid_sha256,
            "runlevel": runlevel,
            "kernel": env["KERNEL"][1],
            "rootfs": env["ROOTFS"][1],
            "memconfig": env["MEMCONFIG"][1],
            "startup": env.get("STARTUP", (0, None))[1],
            "startup_absent": "STARTUP" not in env,
            "cmdline": cmdline,
        }
        return self.review

    # -- pre-flight (read-only) --
    def _hash(self, path: str, seconds: float = 600.0) -> str | None:
        """SHA-256 of a file on the box, or None if it is missing. Uses the box's sha256sum if
        it has one, else reads the bytes over the terminal and hashes them here."""
        term = self._term
        if term.run(f"if [ -f {quote(path)} ]; then echo yes; else echo no; fi") != "yes":
            return None
        if self.report is not None and self.report.get("box_sha256sum") is None:
            self.report["box_sha256sum"] = term.run(
                "if command -v sha256sum >/dev/null 2>&1; then echo yes; else echo no; fi") == "yes"
        if self.report is not None and self.report.get("box_sha256sum"):
            match = re.match(r"([0-9a-f]{64})\b", term.run("sha256sum " + quote(path), seconds))
            if not match:
                raise IOError(f"unexpected sha256sum output for {path}")
            return match.group(1)
        return hashlib.sha256(term.read_file(path, seconds)).hexdigest()

    def preflight(self, expected_stick_sums: str | None = None,
                  allow_unverified_runtime: bool = False) -> dict:
        """Everything JoshBox needs, checked read-only before any write. Raises UnsupportedBox
        with a plain message on the first mismatch. Returns the report.

        1. the stock env tool is the exact binary Phoenix pins;
        2. the slot-0 root (mmcblk0p9) has the geometry stage-runtime.sh expects;
        3. exactly one prepared JoshBox stick is in the box, on partition 1 of a removable disk
           (what the f00.txt rdinit looks for), and its boot files read back intact;
        4. the vendor files on slot 0 match the stick's runtime.SHA256SUMS (the owner's stock
           firmware 3.7.12261), so the first JoshBox boot can start its runtime."""
        if self.review is None:
            raise RuntimeError("call inspect() first")
        term = self._connect()
        self.report = {"box_sha256sum": None}
        report = self.report
        if hashlib.sha256(term.read_file(UTILITY)).hexdigest() != UTILITY_SHA256:
            raise UnsupportedBox("the box's stock settings tool is not the version JoshBox and "
                                 "Phoenix expect (different firmware?). Nothing was changed.")
        report["utility_sha256"] = "ok"

        geometry = {k: term.run(f"cat /sys/class/block/{RUNTIME_PARTITION}/{k}") for k in RUNTIME_GEOMETRY}
        if geometry != RUNTIME_GEOMETRY:
            raise UnsupportedBox(f"the box's internal storage layout differs from the supported "
                                 f"one ({RUNTIME_PARTITION} {geometry}). Nothing was changed.")
        report["runtime_partition"] = "ok"

        mounts = parse_mounts(term.run("cat /proc/mounts"))
        sticks = []
        for device, mount in stick_mounts(mounts):
            markers = {rel: term.run(f"if [ -f {quote(join(mount, rel))} ]; then cat "
                                     f"{quote(join(mount, rel))}; fi")
                       for rel in STICK_MARKERS}
            if markers == STICK_MARKERS:
                sticks.append((device, mount))
        report["vfat_mounts"] = [m for _d, m in stick_mounts(mounts)]
        if not sticks:
            raise UnsupportedBox("the box can't see a prepared JoshBox stick. Put the stick (with "
                                 "phoenix/ and joshbox/ on it) in the box's REAR USB port, wait 15 "
                                 "seconds and run the check again. Nothing was changed.")
        if len(sticks) > 1:
            raise UnsupportedBox("more than one JoshBox stick is in the box. Leave only one. "
                                 "Nothing was changed.")
        device, mount = sticks[0]
        match = re.fullmatch(r"/dev/(sd[a-z])1", device)
        if not match or term.run(f"cat /sys/block/{match.group(1)}/removable") != "1":
            raise UnsupportedBox(f"the stick is mounted from {device}, but JoshBox only starts from "
                                 "partition 1 of a removable USB stick. Re-format it with one FAT32 "
                                 "partition (MBR), or use another stick. Nothing was changed.")
        report["stick"] = {"device": device, "mount": mount}

        stick_sums_text = term.read_file(join(mount, "joshbox/SHA256SUMS")).decode("latin-1")
        stick_sums = dict((rel, sha) for sha, rel in parse_sums(stick_sums_text))
        if expected_stick_sums is not None and parse_sums(expected_stick_sums) != parse_sums(stick_sums_text):
            raise UnsupportedBox("the stick in the box is not the JoshBox payload on this computer "
                                 "(SHA256SUMS differ). Copy it again with `prepare`. Nothing was changed.")
        for name in STICK_BOOT_FILES:
            data = term.read_file(join(mount, "joshbox/" + name))
            if stick_sums.get(name) != hashlib.sha256(data).hexdigest():
                raise UnsupportedBox(f"joshbox/{name} on the stick reads back wrong. Copy the stick "
                                     "again with `prepare`. Nothing was changed.")
            if name == "f00.txt" and not data.decode("latin-1").startswith("boot flash0.kernel0 "):
                raise UnsupportedBox("the stick's f00.txt does not boot flash0.kernel0. Nothing was changed.")
            if name == "runtime.SHA256SUMS":
                runtime_sums = parse_sums(data.decode("latin-1"))
        report["stick_readback"] = "ok"

        root = runtime_root(mounts, self.review.get("cmdline", ""))
        report["runtime_root"] = root
        if root is None:
            report["runtime"] = "unverified"
            if not allow_unverified_runtime:
                raise UnsupportedBox(
                    "can't read the box's stock software files to compare them with what JoshBox "
                    f"needs ({RUNTIME_PARTITION} is not mounted in factory mode). Nothing was "
                    "changed. See setup/README.md, First hardware test, for what to do.")
            return report
        mismatched = []
        for sha, rel in runtime_sums:
            actual = self._hash(join(root, runtime_box_path(rel)))
            if actual != sha:
                mismatched.append(rel + (" (missing)" if actual is None else ""))
        if mismatched:
            raise UnsupportedBox(
                "this box's stock software is not the version JoshBox was built for (Fetch "
                "firmware 3.7.12261, slot 0). Different files: " + ", ".join(mismatched)
                + ". Nothing was changed; JoshBox would show a black screen on this box.")
        report["runtime"] = f"ok ({len(runtime_sums)} files)"
        return report

    def _require(self, expected: dict) -> None:
        """Re-read both NVRAM copies and confirm each equals `expected` exactly (Phoenix's
        Require: names, values and flags)."""
        for part, env in zip(NVRAM_PARTITIONS, self._read_env()):
            if env != expected:
                raise IOError(f"NVRAM readback of {part} is not what was expected; keep the box "
                              "powered on and review the session log")

    def install(self, startup_value: str, reboot: bool = True) -> dict:
        """Set RUNLEVEL 1 then STARTUP (the JoshBox boot hook), verifying both whole NVRAM copies
        after each, then reboot. Requires inspect() and preflight() first and allow_hardware=True.
        State-changing."""
        if not self._allow:
            raise RuntimeError("install writes NVRAM; construct the session with allow_hardware=True")
        if self.review is None or self._env is None:
            raise RuntimeError("call inspect() first")
        if self.report is None:
            raise RuntimeError("call preflight() first")
        term = self._connect()
        # Re-check right before writing, as Phoenix does: same box, same settings, same tool.
        cid = term.run("cat " + MMC_CID_PATH).strip()
        if hashlib.sha256(cid.encode("ascii")).hexdigest() != self.cid_sha256:
            raise UnsupportedBox("device identity changed; nothing written")
        try:
            self._require(self._env)
        except IOError as exc:
            raise UnsupportedBox("the box's boot settings changed since the check; nothing written") from exc
        if hashlib.sha256(term.read_file(UTILITY)).hexdigest() != UTILITY_SHA256:
            raise UnsupportedBox("stock factory tool SHA-256 differs; nothing written")
        wanted = dict(self._env)
        wanted["RUNLEVEL"] = (self._env.get("RUNLEVEL", (0, ""))[0], "1")
        term.run(_ENV_WRITER + "RUNLEVEL 1")
        self._require(wanted)
        wanted["STARTUP"] = (self._env.get("STARTUP", (0, ""))[0], startup_value)
        term.run(_ENV_WRITER + "STARTUP " + quote(startup_value))
        self._require(wanted)
        result = {"STARTUP": startup_value, "RUNLEVEL": "1", "rebooted": reboot}
        if reboot:
            try:
                term.run("cd /; sync; /sbin/reboot", 8)
            except (EOFError, TimeoutError, OSError):
                pass  # the box drops the connection as it reboots; expected
        return result

    def close(self) -> None:
        if self._term is not None:
            self._term.close()
            self._term = None
