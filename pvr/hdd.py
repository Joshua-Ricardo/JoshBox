#!/usr/bin/env python3
"""Is the internal disk a stock Fetch recording disk? (init.sh, step hdd)

Owner decision 2026-12-15: JoshBox writes to any HDD with the stock Fetch layout, only
under /JoshBox/, and keeps the stock recordings. It never formats or partitions a disk.
Before that (2026-12-09) only the owner's own 1 TB disk was accepted, by exact size.

What the stock software leaves on its disk (FetchLinux docs/HDD_RECOVERY.md and
RECORDING_SPEC.md; /proc/partitions and the guarded read-only mount, 2026-12-06/07):

- the internal SATA disk is sda, not removable;
- it holds exactly one partition, sda1, starting near the front (sector 1 on the owner's
  disk) and filling the disk but for a few thousand sectors at the end;
- sda1 is XFS ("XFSB" superblock magic at byte 0);
- its root has the stock recordings folder PVR/ (recordN.mpg, .mda, .nav), next to the
  stock catalogue sql_backup_recordings.txt once something has been recorded.

None of it depends on the disk's size, so a 500 GB or 2 TB disk counts too. Anything else
(no disk, more partitions, another file system, no PVR/) is "unrecognised": init.sh then
leaves the disk alone (no read-write mount) and JoshBox records into memory, saying so on
screen (STATUS, read by native.py).

`check` reads sysfs and the first bytes of /dev/sda1 only. `markers` looks at a read-only
(ro,norecovery) mount that init.sh makes and removes again. Neither writes anything.
"""
import argparse
import json
import os
from pathlib import Path
import re
import sys

SYS_BLOCK = Path("/sys/class/block")
DEVICE = Path("/dev/sda1")
STATUS = Path("/tmp/joshbox-hdd.json")
DISK = "sda"
MIN_SECTORS = 100 * 2**30 // 512  # 100 GiB: every Fetch HDD is far bigger
MAX_START = 2048  # sectors before sda1 (1 on the owner's disk; 2048 is the modern default)
SLACK = 100  # at most 1/SLACK of the disk may lie outside sda1 (owner's disk: 5103 sectors)
STOCK_FOLDER = "PVR"
OURS = ("JoshBox", "FetchLinux")  # a disk JoshBox (or its FetchLinux forerunner) already uses
CATALOGUE = "sql_backup_recordings.txt"

MESSAGES = {  # one toast line each (desktop_ui.toast_layer: at most 620 px)
    "unrecognised": "Disk not recognised — recordings kept in memory",
    "missing": "No recording disk — recordings kept in memory",
    "skipped": "Disk could not be opened — recordings kept in memory",
    "readonly": "Disk is read-only — recordings kept in memory",
}
TOAST = ("unrecognised", "missing", "skipped")  # readonly is the owner's own choice


def _number(path):
    try:
        text = Path(path).read_text().strip()
    except OSError:
        return None
    return int(text) if text.isdigit() else None


def check(sys_block=SYS_BLOCK, device=DEVICE):
    """("stock", detail) for a stock-layout disk, ("missing", why) when there is no internal
    disk, ("unrecognised", why) for anything else. Read-only."""
    sys_block = Path(sys_block)
    disk = sys_block / DISK
    if not disk.exists():
        return "missing", "no sda"
    try:
        bus = os.path.realpath(disk / "device")
    except OSError:
        bus = ""
    if "sata" not in bus:
        return "missing", "sda is not the internal SATA disk"
    if _number(disk / "removable") not in (None, 0):
        return "unrecognised", "sda is removable"
    size = _number(disk / "size")
    if size is None or size < MIN_SECTORS:
        return "unrecognised", f"disk too small or unreadable ({size} sectors)"
    try:
        names = sorted(p.name for p in sys_block.iterdir() if re.fullmatch(DISK + r"\d+", p.name))
    except OSError:
        names = []
    if names != [DISK + "1"]:
        return "unrecognised", f"partitions {' '.join(names) or 'none'} (stock: sda1 only)"
    start, length = _number(sys_block / "sda1/start"), _number(sys_block / "sda1/size")
    if start is None or length is None or not 1 <= start <= MAX_START:
        return "unrecognised", f"sda1 starts at sector {start}"
    if start + length > size or size - length > size // SLACK:
        return "unrecognised", f"sda1 is {length} of {size} sectors (stock: the whole disk)"
    try:
        with open(device, "rb") as disk_file:
            magic = disk_file.read(4)
    except OSError as error:
        return "unrecognised", f"sda1 unreadable ({error.__class__.__name__})"
    if magic != b"XFSB":
        return "unrecognised", "sda1 is not XFS"
    return "stock", f"sda {size} sda1 {start} {length} xfs"


def markers(root):
    """("stock", detail) when the mounted file system has the stock PVR/ folder (or one
    JoshBox already made), else ("unrecognised", why)."""
    root = Path(root)

    def folder(name):
        path = root / name
        return path.is_dir() and not path.is_symlink()

    found = [name for name in (STOCK_FOLDER,) + OURS if folder(name)]
    if not found:
        return "unrecognised", "no PVR folder (not a Fetch recording disk)"
    catalogue = (root / CATALOGUE).is_file()
    return "stock", " ".join(found) + (" catalogue" if catalogue else "")


def write_status(state, detail="", path=STATUS):
    """What the desktop shows: writable, readonly, unrecognised, missing or skipped."""
    path = Path(path)
    temp = path.with_name(path.name + ".new")
    temp.write_text(json.dumps({"state": state, "detail": detail[:200]}) + "\n")
    os.replace(temp, path)


def notice(path=STATUS, toast=False):
    """The on-screen message for the recorded state, or "" when the HDD is in use (or no
    status was recorded: a desktop started without init.sh). With toast=True, "" too for
    the read-only mount the owner chose with hdd-readonly on the stick."""
    try:
        state = json.loads(Path(path).read_text()).get("state")
    except (OSError, ValueError, AttributeError):
        return ""
    if toast and state not in TOAST:
        return ""
    return MESSAGES.get(state, "")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    one = sub.add_parser("check", help="sysfs and superblock (read-only); exit 0 if stock layout")
    one.add_argument("--sys", type=Path, default=SYS_BLOCK)
    one.add_argument("--device", type=Path, default=DEVICE)
    two = sub.add_parser("markers", help="exit 0 if the mounted root has the stock PVR/ folder")
    two.add_argument("root", type=Path)
    three = sub.add_parser("status", help="record the outcome for the desktop")
    three.add_argument("state", choices=("writable", "readonly", "unrecognised", "missing", "skipped"))
    three.add_argument("detail", nargs="?", default="")
    three.add_argument("--file", type=Path, default=STATUS)
    args = parser.parse_args(argv)
    if args.command == "status":
        write_status(args.state, args.detail, args.file)
        return 0
    state, detail = check(args.sys, args.device) if args.command == "check" else markers(args.root)
    print(f"{state}: {detail}")
    return 0 if state == "stock" else 1


if __name__ == "__main__":
    sys.exit(main())
