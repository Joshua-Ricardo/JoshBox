#!/usr/bin/env python3
"""Assemble the joshbox/ directory added to the Phoenix USB stick.

The stick's existing phoenix/ files are reused (Alpine root and verifier)
and left unchanged. Output: build/usb/joshbox/ with SHA256SUMS.
"""
import argparse
import hashlib
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import build_launch_payload  # noqa: E402
from tools import branding  # noqa: E402
from tools.fetch_shell import NXSERVER  # noqa: E402

USB = ROOT / "vendor-userspace/usb"
MARKER = "JOSHBOX_USB_V1"
# Same signed kernel, slot 0 and arguments as Phoenix d00.txt; only the rdinit
# script differs. It mounts only removable disks, so the internal HDD is never
# probed, and it uses no double quotes inside the kernel's quoted argument.
RDINIT = (
    "shopt -s execfail; /bin/busybox sleep 8; /bin/busybox mount -t devtmpfs devtmpfs /dev; "
    "/bin/busybox mount -t proc proc /proc; /bin/busybox mount -t sysfs sysfs /sys; "
    "/bin/busybox mkdir -p /mnt/fl-usb; for s in /sys/block/sd?; do "
    "[ x$(/bin/busybox cat $s/removable) = x1 ] || continue; "
    "/bin/busybox mount -t vfat -o ro /dev/$(/bin/busybox basename $s)1 /mnt/fl-usb || continue; "
    f"[ x$(/bin/busybox cat /mnt/fl-usb/joshbox/usb-id.txt 2>/dev/null) = x{MARKER} ] && break; "
    "/bin/busybox umount /mnt/fl-usb; done; "
    "[ -f /mnt/fl-usb/joshbox/usb-id.txt ] || exec /bin/bash -i; "
    "/bin/busybox cp /mnt/fl-usb/joshbox/stage1.sh /fl-stage1 && exec /bin/bash /fl-stage1; "
    "exec /bin/bash -i")
KERNEL_ARGS = ("HYBROAD_7252 flash0.kernel0 root=0 rw runlevel=1 vmalloc=380m "
               "bmem=768m@1279m bmem=970m@2099m HYBROAD_SECURE_BOOT loglevel=4 "
               f"rdinit=/bin/bash -- -c \"{RDINIT}\"")
BOOT = f"boot flash0.kernel0 '{KERNEL_ARGS}'\n"
COMMAND_LINE_SIZE = 1024  # ARM Linux 4.1
FACTORY_FILES = {"config.bin", "secure_factory.bin"}
# PhoenixDVR release 36 tuner manager (GPL-3.0; source tuner-manager/manager.c at
# 9b40ee1e). The same binary drove the four MxL101 tuners on 2026-12-06.
TUNER_MANAGER = ROOT / "private/tuner-bringup/tuner-manager"
TUNER_MANAGER_SHA256 = "3f0c338170ea7724178fd0220299dda3883c514f69527f73c47c4f3bffb7e64c"
# PhoenixDVR release 36 NAV indexer (GPL-3.0; source dvr/source/player/mkindex.c at 9b40ee1e),
# from the signed update package's manifest (data/nexus-loader-test-v1/opt/frontend/mkindex).
MKINDEX = ROOT / "private/phoenix-release36/opt-frontend/mkindex"
MKINDEX_SHA256 = "089cc01598e5d8e147fab01bfe4b000384858e30203a39a61337281e5a496e88"


def build(out, box_name=None, version=None):
    display, host = branding.resolve(box_name)
    if '"' in RDINIT or "'" in RDINIT:
        raise ValueError("rdinit script must not contain quotes")
    if len(KERNEL_ARGS) >= COMMAND_LINE_SIZE - 64:
        raise ValueError(f"kernel command line too long: {len(KERNEL_ARGS)}")
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    launch = ROOT / "build/launch"
    build_launch_payload.build(launch, box_name=box_name)
    # No test clips: stage1 copies every listed file into RAM before anything starts.
    for name in ("stage-runtime.sh", "debugfs.tar", "runtime.SHA256SUMS", "phoenix-player",
                 "nx-remote", "fetch-ram.tar.gz", "tvh-lean-root.tar.gz"):
        shutil.copyfile(launch / name, out / name)
    shutil.copyfile(USB / "prune.txt", out / "prune.txt")
    manager = TUNER_MANAGER.read_bytes()
    if hashlib.sha256(manager).hexdigest() != TUNER_MANAGER_SHA256:
        raise ValueError("tuner-manager does not match the pinned release 36 binary")
    (out / "tuner-manager").write_bytes(manager)
    indexer = MKINDEX.read_bytes()
    if hashlib.sha256(indexer).hexdigest() != MKINDEX_SHA256:
        raise ValueError("mkindex does not match the pinned release 36 binary")
    (out / "mkindex").write_bytes(indexer)
    shutil.copyfile(USB / "stage1.sh", out / "stage1.sh")
    (out / "init.sh").write_text((USB / "init.sh.in").read_text()
                                 .replace("@NXSERVER@", NXSERVER)
                                 .replace(branding.HOST_TOKEN, host))
    (out / "usb-id.txt").write_text(MARKER + "\n")
    (out / "f00.txt").write_text(BOOT)
    # BOLT flashes usbdisk0:config.bin and secure_factory.bin at startup; never ship them.
    if any(p.name.lower() in FACTORY_FILES for p in out.iterdir()):
        raise ValueError("payload contains a file BOLT would flash")
    # Over-the-air updates compare this. make_release.py pins it to the release tag;
    # a plain build stamps the date + commit so dev builds stay distinguishable.
    (out / "version.txt").write_text((version or payload_version()) + "\n")
    sums = "".join(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n"
                   for p in sorted(out.iterdir()))
    (out / "SHA256SUMS").write_text(sums)
    return sums


def payload_version():
    import subprocess
    import time
    try:
        commit = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"],
                                capture_output=True, text=True, timeout=10).stdout.strip()
        dirty = subprocess.run(["git", "-C", str(ROOT), "status", "--porcelain", "--untracked-files=no"],
                               capture_output=True, text=True, timeout=10).stdout.strip()
    except OSError:
        commit, dirty = "", ""
    return time.strftime("%Y-%m-%d %H:%M") + (f" {commit}" if commit else "") + ("+" if dirty else "")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "build/usb/joshbox")
    parser.add_argument("--name", help="box name to brand in (default: JoshBox)")
    parser.add_argument("--version", help="pin version.txt (default: date + commit)")
    args = parser.parse_args()
    print(build(args.out, box_name=args.name, version=args.version), end="")
    print(f"kernel arguments: {len(KERNEL_ARGS)} bytes")


if __name__ == "__main__":
    main()
