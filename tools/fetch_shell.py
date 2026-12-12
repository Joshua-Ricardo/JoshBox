#!/usr/bin/env python3
"""Exclusive, journaled access to the Fetch diagnostic shell over UART.

Only exact named commands from READ_ONLY are transmitted. Each is framed by
markers so the reply is bounded and its exit status is known. `listen`
transmits nothing. Any new state-changing command must be reviewed and added
explicitly; this tool has no free-form send path.
"""
import argparse
import base64
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import gzip
import hashlib
import os
from pathlib import Path
import re
import secrets
import sys
import termios
import time

ROOT = Path(__file__).resolve().parent.parent
LOCK = ROOT / "private" / "uart.lock"
JOURNAL_DIR = ROOT / "bootlogs"
MAX_REPLY = 1024 * 1024

STAGE = "/tmp/recording-stage"
READ_ONLY = {
    "ident": "uname -a; cat /proc/uptime; id -u; date -u +%s",
    "mounts": "cat /proc/mounts",
    "partitions": "cat /proc/partitions",
    "memory": "head -5 /proc/meminfo; df -m /tmp",
    "processes": "ps w",
    "usb": "for d in /sys/bus/usb/devices/*; do test -r $d/idVendor && echo $(basename $d) $(cat $d/idVendor):$(cat $d/idProduct) $(cat $d/product 2>/dev/null); done",
    "dmesg-tail": "dmesg | tail -40",
    "stage-list": f"ls -la {STAGE} /tmp/fetch-pvr 2>&1 | head -60",
    "tvh-physical-log": f"tail -c 6000 {STAGE}/tvh-physical.log",
    "tvh-physical-r2-log": f"grep -v ' HTTP/1.1\" 200' {STAGE}/tvh-physical-r2.log | tail -c 6000",
    "tvh-physical-r3-log": f"grep -v ' HTTP/1.1\" 200' {STAGE}/tvh-physical-r3.log | tail -c 6000",
    "tvh-bench3-log": "grep -v ' HTTP/1.1\" 200' /tmp/joshbox-tvh-bench3/tvheadend.log | tail -c 8000",
    "tvh-bench-log": "grep -v ' HTTP/1.1\" 200' /tmp/joshbox-tvh-bench/tvheadend.log | tail -c 8000",
    "tvh-bench-list": "ls -laR /tmp/joshbox-tvh-bench 2>&1 | head -80",
    "network": "ip addr 2>&1 || ifconfig -a",
    "listeners": "netstat -ltn 2>/dev/null || cat /proc/net/tcp",
    "launch-logs": (f"for f in {STAGE}/pvr.log {STAGE}/desktop.log /tmp/joshbox-state/native-desktop.log "
                    "/tmp/fetch-tuner/tmp/nx.log; do echo \"--- $f\"; test -e $f && grep -v ' HTTP/1.1\" 200' $f | tail -12; done"),
    "nx-log-tail": "tail -6 /tmp/fetch-tuner/tmp/nx.log; dmesg | tail -5",
    "nx-log-head": "head -8 /tmp/fetch-tuner/tmp/nx.log; grep -n -i -E 'unknown|invalid|error' /tmp/fetch-tuner/tmp/nx.log | head -5",
    "scan-progress": f"wc -l {STAGE}/titles.jsonl; tail -2 {STAGE}/titles.jsonl; grep /dev/sda /proc/mounts || echo HDD_UNMOUNTED",
    "scan-results": f"cat {STAGE}/titles.jsonl",
    "boot-log": "cat /tmp/joshbox-boot.log; echo ---; tail -8 /tmp/recording-stage/desktop.log /tmp/joshbox-state/native-desktop.log 2>&1",
    "ir-codes": "grep -oE 'PLAYER_(IR|KEY) CODE=[0-9a-f]+|PLAYER_(TRICK|SPEED|RATE|SEEK|RESUME)[^ ]*.{0,60}' /tmp/joshbox-state/native-desktop.log | sort | uniq -c | sort -rn | head -40",
    "nav-head": "cd /tmp/fetch-tuner/media/hdd/PVR && f=$(ls record*.nav | head -1) && ls -l $f ${f%.nav}.mpg && hexdump -C $f | head -8",
    "restarts": "grep -nE 'started|exited|Traceback|Error|RuntimeError' /tmp/recording-stage/desktop.log /tmp/joshbox-state/native-desktop.log | tail -40; uptime; free -m",
    "crash-context": "for n in $(grep -n '^Traceback' /tmp/joshbox-state/native-desktop.log | cut -d: -f1); do echo '=== at line' $n; sed -n \"$((n-14)),$((n+9))p\" /tmp/joshbox-state/native-desktop.log | cut -c1-150; done; dmesg | grep -iE 'oom|killed|segfault' | tail -5",
    "tuner-log": "grep -v HEARTBEAT /tmp/fetch-tuner/tmp/manager.log | tail -30; grep NATIVE_LIVE /tmp/joshbox-state/native-desktop.log | tail -10",
    "scan-report": "for d in /mnt/fl-state/joshbox-state /tmp/joshbox-state; do test -e $d/scan.json && { echo $d; grep -oE '\"(label|locked|error|name)\": [^,]+' $d/scan.json | tr '\\n' ' ' | sed 's/\"label\"/\\n&/g'; echo; }; done",
    "desktop-log": "grep -E 'NATIVE_PLAYER|play|PLAYER|rror' /tmp/joshbox-state/native-desktop.log | tail -25; ls /tmp/joshbox-state; tail -15 /tmp/fetch-tuner/tmp/player.log 2>&1",
    "stage-sums": f"cd {STAGE} && sha256sum * 2>&1 | head -40",
    "tuner-status": "wget -q -T 3 -O - http://127.0.0.1:9990/status 2>&1 | head -c 4000",
}
# Tvheadend free-space retest round. Each round uses new upload names, a new
# work directory and a new log, so the device never overwrites evidence.
# Round 2 (2026-12-07) failed on a newer pvr client method; round 3 avoids it.
ROUND = 3
R2_FILES = {f"r{ROUND}-run_tvh_ram_fixture.py": "tools/run_tvh_ram_fixture.py",
            f"r{ROUND}-tvh_fixture_setup.py": "tools/tvh_fixture_setup.py"}
BENCH = f"/tmp/joshbox-tvh-bench{ROUND}"
RUN_LOG = f"{STAGE}/tvh-physical-r{ROUND}.log"


def r2_command():
    """Install the two verified uploads over their RAM copies and start the
    bounded loopback fixture as nobody, exactly as in the first physical run
    apart from a fresh work directory and log name."""
    checks = "".join(
        f"{hashlib.sha256((ROOT / repo).read_bytes()).hexdigest()}  {STAGE}/{name}\\n"
        for name, repo in R2_FILES.items())
    copies = "; ".join(f"cp {STAGE}/{name} /tmp/fetch-pvr/{repo}" for name, repo in R2_FILES.items())
    runner = ("import os,sys; os.setgroups([]); os.setgid(65534); os.setuid(65534); "
              "os.execv(sys.executable,[sys.executable,\"-m\",\"tools.run_tvh_ram_fixture\","
              "\"--arm-runtime\",\"/tmp/fetch-pvr/tvh-root\",\"--fixture-a\",\"fixture-a.ts\","
              "\"--fixture-b\",\"fixture-b.ts\",\"--work\",\"" + BENCH + "\","
              "\"--http-port\",\"9981\",\"--htsp-port\",\"9982\",\"--timeshift\",\"--hold\",\"12\"])")
    return (f"set -e; test \"$(stat -f -c %T /tmp)\" = tmpfs; "
            f"if grep -Eq '^/dev/(mmcblk|sd)' /proc/mounts; then exit 3; fi; "
            f"test ! -e {BENCH}; "
            f"if ps w | grep -v grep | grep -q usr/bin/tvheadend; then exit 4; fi; "
            f"printf '{checks}' | sha256sum -c -; {copies}; chmod a+r /tmp/fetch-pvr/tools/*.py; "
            f"(cd /tmp/fetch-pvr && timeout 190 python3 -c '{runner}'; echo TVH_PHYSICAL_EXIT=$?) "
            f"</dev/null >{RUN_LOG} 2>&1 & echo TVH_R{ROUND}_STARTED")


# Launch of the current system on a fresh diagnostic boot (approved 2026-12-08).
LAUNCH_DIR = ROOT / "build" / "launch"
CHROOT = "/tmp/fetch-tuner"
APP = "/tmp/joshbox-app"
PVR = "/tmp/fetch-pvr"
NXSERVER = ("chroot /tmp/fetch-tuner /lib/ld-linux-armhf.so.3 --library-path /lib "
            "/usr/local/bin/nxserver/nxserver -sd off -frontend off -avc51 -hdcp_version follow "
            "-memconfig videoDecoder,0,4096,2160 -memconfig display,0,4096,2160 -ms12 "
            "-heap export,4M -heap video_secure,140M -heap gfx,500M -spd Phoenix,Phoenix_PVR "
            "-fbsize 1920,1080 -display_format 1080p50 -dropFrame disable -ignore_video_edid")  # earlier "0<" was a redirect
GUARD = ("set -e; test \"$(uname -r)\" = 4.1.20-1.9; test \"$(stat -f -c %T /tmp)\" = tmpfs; "
         "if grep -Eq '^/dev/(mmcblk|sd)' /proc/mounts; then exit 3; fi; ")


def manifest():
    import json
    return json.loads((LAUNCH_DIR / "MANIFEST.json").read_text())


def verify(*names):
    entries = manifest()
    lines = "".join(f"{entries[n]['sha256']}  {STAGE}/{n}\\n" for n in names)
    return f"printf '{lines}' | sha256sum -c -; "


def launch_prepare():
    return GUARD + f"test ! -e {STAGE}; mkdir -m 700 {STAGE}; echo LAUNCH_STAGE_READY"


def launch_runtime():
    return (GUARD + verify("stage-runtime.sh", "debugfs.tar", "runtime.SHA256SUMS", "phoenix-player",
                           "nx-remote", "browser.sh", "motion-tone-1080p.ts", "recording-menu-1.ts",
                           "recording-menu-2.ts", "recording-2.ts")
            + f"test ! -e {CHROOT}; sh {STAGE}/stage-runtime.sh")


def launch_nxserver():
    return (GUARD + f"test -c {CHROOT}/dev/nexus; "
            "if grep -q nxserver_ipc /proc/net/unix; then exit 5; fi; "
            f"({NXSERVER} </dev/null >{CHROOT}/tmp/nx.log 2>&1 &); i=0; "
            "while ! grep -q nxserver_ipc /proc/net/unix; do i=$((i+1)); test $i -lt 40; sleep 1; done; "
            "echo NXSERVER_READY")


def launch_pvr():
    runner = ("import os,sys; os.setgroups([]); os.setgid(65534); os.setuid(65534); "
              "os.execv(sys.executable,[sys.executable,\"-m\",\"tools.run_tvh_ram_fixture\","
              f"\"--arm-runtime\",\"{PVR}/tvh-root\",\"--fixture-a\",\"fixture-a.ts\","
              "\"--fixture-b\",\"fixture-b.ts\",\"--work\",\"/tmp/joshbox-pvr-live\","
              "\"--http-port\",\"9981\",\"--htsp-port\",\"9982\",\"--timeshift\",\"--hold\",\"1800\"])")
    return (GUARD + verify("tvh-lean-root.tar.gz", "tvh-fixture-tools.tar.gz")
            + f"test ! -e {PVR}; test ! -e /tmp/joshbox-pvr-live; "
            "if ps w | grep -v grep | grep -q usr/bin/tvheadend; then exit 4; fi; "
            f"mkdir -m 755 {PVR} {PVR}/tvh-root; tar -xzf {STAGE}/tvh-lean-root.tar.gz -C {PVR}/tvh-root; "
            f"tar -xzf {STAGE}/tvh-fixture-tools.tar.gz -C {PVR}; cd {PVR}; sha256sum -c SHA256SUMS >/dev/null; "
            f"chmod -R a+rX {PVR}; (timeout 1900 python3 -c '{runner}'; echo PVR_EXIT=$?) "
            f"</dev/null >{STAGE}/pvr.log 2>&1 & echo PVR_STARTED")


def launch_desktop():
    return (GUARD + verify("fetch-ram.tar.gz")
            + f"grep -q nxserver_ipc /proc/net/unix; test ! -e {APP}; mkdir -m 700 {APP}; "
            f"tar -xzf {STAGE}/fetch-ram.tar.gz -C {APP}; cd {APP}; sha256sum -c SHA256SUMS >/dev/null; "
            f"cp arm/fetch-surface arm/nx-remote arm/fetch-pat.so {CHROOT}/tmp/; "
            "if ps w | grep -v grep | grep -q supervise.py; then exit 6; fi; "
            f"(python3 -I supervise.py --desktop native --pvr-client --seconds 1800 "
            f"</dev/null >{STAGE}/desktop.log 2>&1 &); echo DESKTOP_STARTED")


def launch_stop():
    return ("for p in $(ps w | grep -v grep | grep -E 'supervise.py|run_tvh_ram_fixture' | "
            "awk '{print $1}'); do kill -TERM $p || :; done; echo LAUNCH_STOP_SENT")


# Read-only stock HDD inspection (approved 2026-12-08). The disk identity and
# geometry checks match the 2026-12-06 guarded probe.
HDD_MOUNT = "/tmp/fetch-hdd-ro"
SCAN = "/tmp/joshbox-scan"
SCAN_FILES = {"scan_pvr_titles.py": "tools/scan_pvr_titles.py", "scan-dvb.py": "pvr/dvb.py"}
HDD_GUARD = (GUARD + f"h={HDD_MOUNT}; test \"$(cat /sys/class/block/sda/size)\" = 1953525168; "
             "test \"$(cat /sys/class/block/sda1/start)\" = 1; "
             "test \"$(cat /sys/class/block/sda1/size)\" = 1953520064; "
             "readlink -f /sys/class/block/sda/device | grep -q 'sata'; mkdir -p $h; "
             "blockdev --setro /dev/sda; blockdev --setro /dev/sda1; "
             "test \"$(blockdev --getro /dev/sda)\" = 1; test \"$(blockdev --getro /dev/sda1)\" = 1; "
             "mount -t xfs -o ro,norecovery,nodev,nosuid,noexec /dev/sda1 $h; "
             "grep \"^/dev/sda1 $h xfs ro,\" /proc/mounts | grep -qw norecovery || { umount $h; exit 7; }; ")
# BusyBox ash did not run an EXIT trap in these subshells (2026-12-08), so every
# HDD operation unmounts explicitly, whatever its body returned.
HDD_RELEASE = "umount /tmp/fetch-hdd-ro; if grep -q ' /tmp/fetch-hdd-ro ' /proc/mounts; then exit 8; fi; "


def hdd_index():
    return (HDD_GUARD + "rc=0; (set -e; cd $h/PVR; "
            "for f in .MediaIndexFILE .MediaIndexFILE_ch_val dlna.txt; do echo \"=== $f $(sha256sum $f | cut -c1-64)\"; "
            "gzip -c $f | base64; done) || rc=$?; cd /; " + HDD_RELEASE + "exit $rc")


def hdd_scan_prepare():
    checks = "".join(f"{hashlib.sha256((ROOT / repo).read_bytes()).hexdigest()}  {STAGE}/{name}\\n"
                     for name, repo in SCAN_FILES.items())
    return (GUARD + f"printf '{checks}' | sha256sum -c -; test ! -e {SCAN}; "
            f"mkdir -p {SCAN}/tools {SCAN}/pvr; cp {STAGE}/scan_pvr_titles.py {SCAN}/tools/; "
            f"cp {STAGE}/scan-dvb.py {SCAN}/pvr/dvb.py; : > {SCAN}/pvr/__init__.py; echo SCAN_READY")


def hdd_scan():
    return (f"set -e; test -r {SCAN}/pvr/dvb.py; test ! -e {STAGE}/titles.jsonl; (" + HDD_GUARD
            + f"rc=0; timeout 1800 python3 -I {SCAN}/tools/scan_pvr_titles.py $h/PVR || rc=$?; "
            + HDD_RELEASE + f"echo SCAN_EXIT=$rc) </dev/null >{STAGE}/titles.jsonl 2>&1 & echo SCAN_STARTED")


# State-changing operations, each reviewed and run only after owner approval.
def hdd_tree():
    """Directory totals and candidate database files, names and sizes only."""
    return (HDD_GUARD + "rc=0; (set -e; cd $h; du -k -d 2 . | sort -rn | head -50; echo === FILES; "
            "find . -xdev -type f -size -65536k ! -path './PVR/*' ! -path './chrome_config/*' "
            "\\( -name '*.db' -o -name '*.sqlite*' -o -name '*.xml' -o -name '*.json' -o -name '*.dat' "
            "-o -name '*.inf' -o -name '*.ini' -o -name '*.txt' \\) -exec ls -l {} + | head -80) || rc=$?; "
            "cd /; " + HDD_RELEASE + "exit $rc")


def hdd_recordings_db():
    """Export only the stock recordings table backups (no account data)."""
    return (HDD_GUARD + "rc=0; (set -e; cd $h; for f in sql_backup_recordings.txt sql_backup_series_tag.txt; "
            "do echo \"=== $f $(sha256sum $f | cut -c1-64)\"; gzip -9 -c $f | base64; done) || rc=$?; "
            "cd /; " + HDD_RELEASE + "exit $rc")


def hdd_unmount():
    return "set -e; cd /; " + HDD_RELEASE + "echo HDD_UNMOUNTED"


APPROVED = {f"tvh-rerun-r{ROUND}": r2_command, "hdd-unmount": hdd_unmount,
            "launch-prepare": launch_prepare, "launch-runtime": launch_runtime,
            "launch-nxserver": launch_nxserver, "launch-pvr": launch_pvr,
            "launch-desktop": launch_desktop, "launch-stop": launch_stop,
            "hdd-index": hdd_index, "hdd-scan-prepare": hdd_scan_prepare,
            "hdd-scan": hdd_scan, "hdd-tree": hdd_tree, "hdd-recordings-db": hdd_recordings_db}
APPROVED_TIMEOUT = {"hdd-index": 240, "hdd-recordings-db": 290, "launch-runtime": 240, "launch-nxserver": 60, "launch-pvr": 90,
                    "launch-desktop": 60}
BOOT_COMMAND = "batch -fatfs usbdisk0:phoenix/d00.txt"
USB_BOOT_COMMAND = "batch -fatfs usbdisk0:joshbox/f00.txt"
# BOLT runs STARTUP during autostart, before choosing the stock kernel slot. These are
# the only environment writes this tool can send, and each needs the owner's approval.
STARTUP_VALUE = f"waitusb -t=10 && {USB_BOOT_COMMAND}"
# Robust boot: BOLT loads the JoshBox batch from usbdisk0 only, so a second USB device
# (e.g. a DVD drive) that takes the usbdisk0 slot sends the box to stock Fetch instead.
# Trying usbdisk0/1/2 in turn finds the stick wherever it lands. VERIFY ON THE BOX FIRST:
# `show usb` to see the numbering with the extra device in, and that BOLT honours `||`
# (the single-disk STARTUP_VALUE only uses `&&`, which is confirmed). docs/BOOT_ONLY_JOSHBOX.md.
_TRY = " || ".join(f"batch -fatfs usbdisk{n}:joshbox/f00.txt" for n in (0, 1, 2))
ROBUST_STARTUP_VALUE = f"waitusb -t=10 && {_TRY}"
# "Only JoshBox": if the stick is not found on any slot, reboot and retry rather than fall
# through to stock Fetch. Keeps the stock boot files intact (serial can interrupt autostart
# to recover) while never booting Fetch. Also unverified until tested on the box.
ONLY_JOSHBOX_STARTUP_VALUE = f"{ROBUST_STARTUP_VALUE} || reboot"
BOLT_WRITES = {
    "bolt-set-startup": f'setenv -p STARTUP "{STARTUP_VALUE}"',
    "bolt-set-startup-robust": f'setenv -p STARTUP "{ROBUST_STARTUP_VALUE}"',
    "bolt-set-startup-only-joshbox": f'setenv -p STARTUP "{ONLY_JOSHBOX_STARTUP_VALUE}"',
    "bolt-unset-startup": "unsetenv STARTUP",
}
# Read-only BOLT displays, used to confirm the USB numbering before changing STARTUP.
BOLT_READS = {
    "bolt-printenv": "printenv",
    "bolt-show-usb": "show usb",
    "bolt-show-devices": "show devices",
}
# printenv lines that identify this unit are not echoed (the journal keeps the raw text).
PRIVATE_ENV = re.compile(r"^\s*(BOARDSN|ETH0_HWADDR|MACADDR|SERIAL\S*|STB_ID|\S*KEY\S*)\s.*$", re.M)


def unlock_constants():
    """Reuse the reviewed unlock code and triggers from bolt_unlock.py."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("bolt_unlock", ROOT / "bolt_unlock.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.UNLOCK_CODE, tuple(t.encode() for t in module.TRIGGERS)


def catch_bolt(fd, journal, seconds=150):
    """After a reboot, interrupt autostart with Ctrl-C and unlock to BOLT>."""
    code, triggers = unlock_constants()
    deadline = time.monotonic() + seconds
    seen = bytearray()
    triggered, last_try = False, 0.0
    while time.monotonic() < deadline:
        seen += read_for(fd, journal, 0.03)
        del seen[:-65536]
        if b"BOLT>" in seen:
            return True
        if not triggered:
            os.write(fd, b"\x03")
            triggered = any(t in seen for t in triggers)
        elif time.monotonic() - last_try >= 1.5:
            last_try = time.monotonic()
            seen.clear()
            for ch in code:
                os.write(fd, ch.encode())
                time.sleep(0.01)
            os.write(fd, b"\r")
            seen += read_for(fd, journal, 1.0, until=lambda d: b"BOLT>" in d)
            if b"BOLT>" in seen:
                return True
        else:
            os.write(fd, b"\x03")
    return False
UPLOAD_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
ANSI = re.compile(rb"\x1b\[[0-?]*[ -/]*[@-~]")


def frame(command, nonce):
    """Marker framing that cannot match the shell's echo of the command."""
    return (f"echo FL_B''EGIN_{nonce}; ( {command} ) 2>&1; "
            f"echo FL_E''ND_{nonce}_$?\r").encode("ascii")


def parse_reply(raw, nonce):
    clean = ANSI.sub(b"", raw).replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    begin = re.search(rb"(?m)^FL_BEGIN_" + nonce.encode() + rb"$", clean)
    end = re.search(rb"(?m)^FL_END_" + nonce.encode() + rb"_(\d+)$", clean)
    if not (begin and end and begin.end() < end.start()):
        return None
    body = clean[begin.end():end.start()].strip(b"\n")
    return body.decode("utf-8", "replace"), int(end.group(1))


@contextmanager
def uart(path, journal_path):
    LOCK.parent.mkdir(mode=0o700, exist_ok=True)
    with open(LOCK, "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("Another JoshBox UART owner holds the lock")
        fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        try:
            fcntl.ioctl(fd, termios.TIOCEXCL)
            attrs = termios.tcgetattr(fd)
            attrs[0] = 0
            attrs[1] = 0
            attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
            attrs[3] = 0
            attrs[4] = attrs[5] = termios.B115200
            attrs[6][termios.VMIN], attrs[6][termios.VTIME] = 0, 0
            termios.tcsetattr(fd, termios.TCSANOW, attrs)
            JOURNAL_DIR.mkdir(exist_ok=True)
            with open(journal_path, "ab") as journal:
                os.chmod(journal_path, 0o600)
                yield fd, journal
        finally:
            os.close(fd)


def read_for(fd, journal, seconds, until=None):
    data = bytearray()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            chunk = os.read(fd, 4096)
        except BlockingIOError:
            chunk = b""
        if chunk:
            journal.write(chunk)
            journal.flush()
            data.extend(chunk)
            if len(data) > MAX_REPLY:
                raise RuntimeError("UART reply exceeded limit")
            if until and until(bytes(data)):
                break
        else:
            time.sleep(0.02)
    return bytes(data)


def execute(fd, journal, command, timeout):
    nonce = secrets.token_hex(4)
    stamp(journal, f"exec {nonce}")
    os.write(fd, frame(command, nonce))
    raw = read_for(fd, journal, min(timeout, 300),
                   until=lambda d: parse_reply(d, nonce) is not None)
    reply = parse_reply(raw, nonce)
    if reply is None:
        tail = ANSI.sub(b"", raw[-600:]).decode("utf-8", "replace")
        raise RuntimeError(f"No framed reply:\n{tail}")
    return reply


# 900 raw bytes (about 1.25 KB per line) is proven; 1800 overran the Fetch
# UART receive path, which has no flow control.
def upload_commands(data, name, chunk=900):
    """Shell commands creating STAGE/name from data; refuses existing names."""
    if not UPLOAD_NAME.fullmatch(name):
        raise ValueError("Upload name must be a short plain file name")
    target = f"{STAGE}/{name}"
    packed = gzip.compress(data, mtime=0)
    yield (f"set -e; umask 077; test -d {STAGE}; test ! -e {target}; rm -f {target}.gz; "
           f": > {target}.gz")
    for i in range(0, len(packed), chunk):
        text = base64.b64encode(packed[i:i + chunk]).decode("ascii")
        yield f"set -e; test -s {target}.gz -o {i} -eq 0; printf '%s' '{text}' | base64 -d >> {target}.gz"
    digest = hashlib.sha256(data).hexdigest()
    yield (f"set -e; gunzip {target}.gz; test \"$(sha256sum {target} | cut -d' ' -f1)\" = {digest}; "
           f"echo UPLOAD_VERIFIED {digest}")


PROBE = b"echo FL_PROBE_$((6*7))\r"


def classify(raw):
    """'shell' when the Linux shell evaluated the probe, 'bolt' at BOLT."""
    clean = ANSI.sub(b"", raw).replace(b"\r", b"\n")
    if re.search(rb"(?m)^FL_PROBE_42$", clean):
        return "shell"
    if b"BOLT>" in clean and b"Invalid command" in clean:
        return "bolt"
    return None


def probe(fd, journal):
    """Single-segment probe: harmless in BOLT and in the shell."""
    stamp(journal, "probe")
    os.write(fd, PROBE)
    return classify(read_for(fd, journal, 4, until=lambda d: classify(d) is not None))


def stamp(journal, text):
    now = datetime.now(timezone.utc).isoformat()
    journal.write(f"\n[{now} fetch_shell {text}]\n".encode())
    journal.flush()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", default="/dev/serial0")
    parser.add_argument("--journal", type=Path,
                        default=JOURNAL_DIR / f"fetch-shell-{datetime.now():%Y%m%d}.log")
    sub = parser.add_subparsers(dest="action", required=True)
    listen = sub.add_parser("listen", help="passively read without transmitting")
    listen.add_argument("--seconds", type=float, default=3)
    run = sub.add_parser("run", help="run named read-only commands")
    run.add_argument("names", nargs="+", choices=sorted(READ_ONLY))
    run.add_argument("--timeout", type=float, default=15)
    upload = sub.add_parser("upload", help="copy a reviewed file to the RAM stage")
    upload.add_argument("name", choices=sorted({**R2_FILES, **SCAN_FILES}))
    approved = sub.add_parser("approved", help="run one owner-approved operation")
    approved.add_argument("name", choices=sorted(APPROVED))
    launch = sub.add_parser("upload-launch", help="upload build/launch files listed in its manifest")
    launch.add_argument("names", nargs="*")
    sub.add_parser("interrupt", help="send one Ctrl-C to discard a partial input line, then probe")
    sub.add_parser("reboot-to-bolt", help="shell only: reboot the Fetch and unlock BOLT")
    sub.add_parser("bolt-printenv", help="BOLT only: print the environment (identifiers hidden)")
    sub.add_parser("bolt-show-usb", help="BOLT only, read-only: show usb (USB device numbering)")
    sub.add_parser("bolt-show-devices", help="BOLT only, read-only: show devices")
    for name, command in BOLT_WRITES.items():
        sub.add_parser(name, help=f"BOLT only, owner approval required: {command}")
    listen_boot = sub.add_parser("listen-boot", help="send nothing; report boot markers after a power cycle")
    listen_boot.add_argument("--seconds", type=int, default=240)
    sub.add_parser("catch-bolt", help="owner power-cycles the Fetch; interrupt autostart and unlock BOLT")
    sub.add_parser("boot-usb", help=f"BOLT only: waitusb, then {USB_BOOT_COMMAND}; watch for JOSHBOX_READY")
    sub.add_parser("boot-diagnostic", help=f"at BOLT only, run: {BOOT_COMMAND}")
    args = parser.parse_args()

    with uart(args.port, args.journal) as (fd, journal):
        if args.action == "listen":
            stamp(journal, f"listen {args.seconds}s")
            data = read_for(fd, journal, min(args.seconds, 60))
            sys.stdout.write(ANSI.sub(b"", data).decode("utf-8", "replace"))
            print(f"\n[listen: {len(data)} bytes]")
            return 0
        if args.action == "listen-boot":
            stamp(journal, f"listen-boot {args.seconds}s (no input)")
            marks = (b"JOSHBOX_READY", b"JOSHBOX_BOOT_FAILED", b"JOSHBOX_STAGE1_STOPPED",
                     b"Kernel panic")
            raw = read_for(fd, journal, min(args.seconds, 600), until=lambda d: any(m in d for m in marks))
            text = ANSI.sub(b"", raw).decode("utf-8", "replace").replace("\r", "")
            keep = ("STARTUP", "Starting HYBROAD", "get kernel index", "BOOT CMDLINE", "Verify",
                    "JOSHBOX", "waitusb", "status", "can not find", "Boot failed")
            print("\n".join(l for l in text.splitlines() if any(k in l for k in keep))[-4000:])
            print(f"[listen-boot: {len(raw)} bytes]")
            return 0 if b"JOSHBOX_READY" in raw else 2
        # Only Ctrl-C and the unlock code are sent (no probe text), as in reboot-to-bolt.
        if args.action == "catch-bolt":
            stamp(journal, "catch-bolt (owner power cycle)")
            ok = catch_bolt(fd, journal, seconds=180)
            print("BOLT_READY" if ok else "BOLT prompt not reached; check power and the serial wiring")
            return 0 if ok else 2
        read_for(fd, journal, 0.3)  # drain stale output
        if args.action == "interrupt":
            stamp(journal, "interrupt ctrl-c")
            os.write(fd, b"\x03")
            read_for(fd, journal, 1)
            print(f"console state after Ctrl-C: {probe(fd, journal)}")
            return 0
        state = probe(fd, journal)
        if args.action == "reboot-to-bolt":
            if state != "shell":
                print(f"Refusing: console state is {state}, not the Linux shell")
                return 2
            stamp(journal, "reboot")
            os.write(fd, b"reboot\r")
            ok = catch_bolt(fd, journal)
            print("BOLT_READY" if ok else "BOLT prompt not reached; check the console")
            return 0 if ok else 2
        if args.action in BOLT_READS or args.action in BOLT_WRITES:
            if state != "bolt":
                print(f"Refusing: console state is {state}, not BOLT")
                return 2
            command = BOLT_READS.get(args.action) or BOLT_WRITES[args.action]
            stamp(journal, command)
            os.write(fd, command.encode("ascii") + b"\r")
            raw = read_for(fd, journal, 10, until=lambda d: b"command status" in d and d.rstrip().endswith(b"BOLT>"))
            text = ANSI.sub(b"", raw).decode("utf-8", "replace").replace("\r", "")
            print(PRIVATE_ENV.sub(lambda m: f"{m.group(1)} <hidden>", text))
            status = re.search(r"command status = (-?\d+)", text)
            return 0 if status and status.group(1) == "0" else 2
        if args.action == "boot-usb":
            if state != "bolt":
                print(f"Refusing to boot: console state is {state}, not BOLT")
                return 2
            stamp(journal, "waitusb")
            os.write(fd, b"waitusb -t=10\r")
            raw = read_for(fd, journal, 20, until=lambda d: b"command status" in d and b"BOLT>" in d)
            status = re.search(rb"command status = (-?\d+)", raw)
            if not status or status.group(1) != b"0":
                print("waitusb did not report status 0:\n" + ANSI.sub(b"", raw).decode("utf-8", "replace")[-800:])
                return 2
            stamp(journal, f"boot {USB_BOOT_COMMAND}")
            os.write(fd, USB_BOOT_COMMAND.encode("ascii") + b"\r")
            marks = (b"JOSHBOX_READY", b"JOSHBOX_BOOT_FAILED", b"JOSHBOX_STAGE1_STOPPED",
                     b"Kernel panic", b"command status = -")
            raw = read_for(fd, journal, 300, until=lambda d: any(m in d for m in marks))
            raw += read_for(fd, journal, 3)
            text = ANSI.sub(b"", raw).decode("utf-8", "replace").replace("\r", "")
            print("\n".join(l for l in text.splitlines() if "JOSHBOX" in l or "status" in l
                            or "Verify" in l or "error" in l.lower() or "Welcome" in l)[-3000:])
            return 0 if b"JOSHBOX_READY" in raw else 2
        if args.action == "boot-diagnostic":
            if state != "bolt":
                print(f"Refusing to boot: console state is {state}, not BOLT")
                return 2
            stamp(journal, f"boot {BOOT_COMMAND}")
            os.write(fd, BOOT_COMMAND.encode("ascii") + b"\r")
            raw = read_for(fd, journal, 300,
                           until=lambda d: b"Welcome to Phoenix diagnostics" in d)
            raw += read_for(fd, journal, 4)
            text = ANSI.sub(b"", raw).decode("utf-8", "replace").replace("\r", "")
            print("\n".join(line for line in text.splitlines()
                            if not line.endswith(": OK"))[-2500:])
            return 0 if b"Welcome to Phoenix diagnostics" in raw else 2
        if state != "shell":
            print(f"Console state is {state}; the diagnostic shell is not at its prompt")
            return 2
        if args.action == "upload-launch":
            entries = manifest()
            for name in args.names or list(entries):
                data = (LAUNCH_DIR / name).read_bytes()
                if hashlib.sha256(data).hexdigest() != entries[name]["sha256"]:
                    raise SystemExit(f"Local {name} does not match MANIFEST.json")
                started = time.monotonic()
                for command in upload_commands(data, name):
                    body, code = execute(fd, journal, command, 30)
                    if code:
                        print(f"{name}: upload step failed (exit {code}):\n{body}")
                        return 2
                print(f"{name}: {body.strip()} in {time.monotonic() - started:.0f}s", flush=True)
            return 0
        if args.action == "upload":
            data = (ROOT / {**R2_FILES, **SCAN_FILES}[args.name]).read_bytes()
            for command in upload_commands(data, args.name):
                body, code = execute(fd, journal, command, 30)
                if code:
                    print(f"Upload step failed (exit {code}):\n{body}")
                    return 2
            print(body)
            return 0
        if args.action == "approved":
            body, code = execute(fd, journal, APPROVED[args.name](),
                                 APPROVED_TIMEOUT.get(args.name, 60))
            print(f"== {args.name} (exit {code}) ==\n{body}")
            return code
        status = 0
        for name in args.names:
            nonce = secrets.token_hex(4)
            stamp(journal, f"run {name} {nonce}")
            os.write(fd, frame(READ_ONLY[name], nonce))
            raw = read_for(fd, journal, min(args.timeout, 120),
                           until=lambda d: parse_reply(d, nonce) is not None)
            reply = parse_reply(raw, nonce)
            if reply is None:
                tail = ANSI.sub(b"", raw[-600:]).decode("utf-8", "replace")
                print(f"== {name}: no framed reply ==\n{tail}")
                return 2
            body, code = reply
            print(f"== {name} (exit {code}) ==\n{body}")
            status = status or code
        return status


if __name__ == "__main__":
    sys.exit(main())
