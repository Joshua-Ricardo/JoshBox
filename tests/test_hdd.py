"""HDD guard: any stock-layout Fetch disk is used, anything else is left alone.

Owner decision 2026-12-15 (gift boxes): accept any stock-layout Fetch HDD, whatever its
size, keep the stock recordings, write only under /JoshBox/, never format or partition.
Before, only the owner's exact disk (sda 1953525168 sda1 1 1953520064) was accepted.
Nothing here touches a real disk: sysfs and the device are fakes, and init.sh's mount,
umount and blockdev are shell stubs that only log.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "vendor-userspace/desktop"))
from pvr import hdd  # noqa: E402
from desktop_font import BODY, width as text_width  # noqa: E402

OWNER = (1953525168, 1, 1953520064)  # the owner's 1 TB disk
TWO_TB = (3907029168, 1, 3907024000)
HALF_TB = (976773168, 2048, 976771072)


def fake_disk(base, layout=OWNER, partitions=("sda1",), bus="ata1/host0/sata", magic=b"XFSB",
              removable="0"):
    """A sysfs tree (base/sys) and a partition image (base/sda1) like the box's."""
    sys_block = base / "sys"
    sys_block.mkdir()
    device = base / "sda1"
    device.write_bytes(magic + b"\0" * 508)
    if layout is None:
        return sys_block, device
    size, start, length = layout
    target = base / "devices" / bus
    target.mkdir(parents=True)
    disk = sys_block / "sda"
    disk.mkdir()
    (disk / "device").symlink_to(target)
    (disk / "size").write_text(f"{size}\n")
    (disk / "removable").write_text(removable + "\n")
    for name in partitions:
        part = sys_block / name
        part.mkdir()
        (part / "start").write_text(f"{start}\n")
        (part / "size").write_text(f"{length}\n")
    (sys_block / "sdb").mkdir()  # the stick: never looked at
    (sys_block / "sdb1").mkdir()
    return sys_block, device


class LayoutTest(unittest.TestCase):
    def check(self, **kwargs):
        with tempfile.TemporaryDirectory() as temp:
            return hdd.check(*fake_disk(Path(temp), **kwargs))

    def test_any_size_of_stock_disk_is_accepted(self):
        for layout in (OWNER, TWO_TB, HALF_TB):
            state, detail = self.check(layout=layout)
            self.assertEqual(state, "stock", (layout, detail))
            self.assertIn(f"sda1 {layout[1]} {layout[2]} xfs", detail)

    def test_anything_else_is_unrecognised(self):
        cases = {
            "two partitions": dict(partitions=("sda1", "sda2")),
            "not XFS": dict(magic=b"\x53\xef\0\0"),
            "partition not filling the disk": dict(layout=(3907029168, 1, 1953520064)),
            "partition past the end": dict(layout=(1953525168, 2048, 1953525168)),
            "partition far from the front": dict(layout=(1953525168, 1048576, 1952476592)),
            "too small to be a Fetch HDD": dict(layout=(62914560, 1, 62900000)),
            "removable": dict(removable="1"),
        }
        for name, kwargs in cases.items():
            state, detail = self.check(**kwargs)
            self.assertEqual(state, "unrecognised", (name, detail))

    def test_no_internal_disk_is_missing(self):
        self.assertEqual(self.check(layout=None)[0], "missing")
        # sda on USB (no HDD; the stick took the name) is not the internal disk.
        self.assertEqual(self.check(bus="usb1/1-1/host0")[0], "missing")

    def test_markers(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.assertEqual(hdd.markers(root)[0], "unrecognised")
            (root / "PVR").write_text("a file, not the folder")
            self.assertEqual(hdd.markers(root)[0], "unrecognised")
            (root / "PVR").unlink()
            (root / "PVR").mkdir()
            (root / "sql_backup_recordings.txt").write_text("")
            self.assertEqual(hdd.markers(root), ("stock", "PVR catalogue"))
            (root / "PVR").rmdir()
            (root / "JoshBox").mkdir()  # a disk JoshBox already uses
            self.assertEqual(hdd.markers(root)[0], "stock")

    def test_status_and_notices(self):
        with tempfile.TemporaryDirectory() as temp:
            status = Path(temp) / "hdd.json"
            self.assertEqual(hdd.notice(status), "")
            self.assertEqual(hdd.main(["status", "unrecognised", "sda1 is not XFS", "--file", str(status)]), 0)
            self.assertEqual(json.loads(status.read_text())["state"], "unrecognised")
            self.assertEqual(hdd.notice(status, toast=True),
                             "Disk not recognised — recordings kept in memory")
            hdd.write_status("writable", path=status)
            self.assertEqual(hdd.notice(status), "")
            hdd.write_status("readonly", path=status)
            self.assertEqual(hdd.notice(status, toast=True), "")  # the owner's choice: no toast
            self.assertIn("read-only", hdd.notice(status))  # but the System tab says it
        for message in hdd.MESSAGES.values():
            # A toast is one line at most 620 px wide (desktop_ui.toast_layer).
            self.assertLessEqual(text_width(message, BODY) + 64, 620, message)


class InitScriptTest(unittest.TestCase):
    """Run init.sh's HDD step under `set -e` with logging stubs for mount and friends."""

    def run_step(self, base, sys_block, device, readonly=False, pvr=True):
        script = (ROOT / "vendor-userspace/usb/init.sh.in").read_text()
        step = script[script.index('h="$t/media/hdd"\n'):script.index("step desktop\n")]
        step = step.replace("/proc/mounts", '"$MOUNTS"').replace("/mnt/fl-state/joshbox-state", '"$st"')
        app = base / "app"
        (app / "pvr").mkdir(parents=True)
        (app / "pvr/hdd.py").write_text(
            f"import sys\nsys.path.insert(0, {str(ROOT / 'pvr')!r})\nimport hdd\n"
            f"hdd.SYS_BLOCK, hdd.DEVICE, hdd.STATUS = {str(sys_block)!r}, {str(device)!r}, "
            f"{str(base / 'hdd.json')!r}\nsys.exit(hdd.main())\n")
        st = base / "stick"
        st.mkdir()
        if readonly:
            (st / "hdd-readonly").write_text("")
        if pvr:
            (base / "t/media/hdd-probe/PVR").mkdir(parents=True)
        mounts = base / "mounts"
        mounts.write_text("")
        stubs = """set -e
mount() { echo "mount $*" >> "$CALLS"; for a; do last=$a; done; case "$*" in *ro,norecovery*)
  echo "/dev/sda1 $last xfs ro,norecovery 0 0" >> "$MOUNTS";; esac; }
umount() { echo "umount $*" >> "$CALLS"; : > "$MOUNTS"; }
blockdev() { echo "blockdev $*" >> "$CALLS"; [ "$1" != --getro ] || echo 1; }
restore_clock() { :; }
"""
        env = dict(os.environ, t=str(base / "t"), app=str(app), st=str(st), MOUNTS=str(mounts),
                   CALLS=str(base / "calls"))
        result = subprocess.run(["sh", "-c", stubs + step + "\necho DONE\n"], env=env,
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("DONE", result.stdout)
        calls = (base / "calls").read_text() if (base / "calls").exists() else ""
        status = json.loads((base / "hdd.json").read_text())["state"]
        return result.stdout, calls, status

    def test_different_size_stock_disk_is_mounted_read_write(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            out, calls, status = self.run_step(base, *fake_disk(base, layout=TWO_TB))
            self.assertIn("JOSHBOX_HDD_WRITABLE", out)
            self.assertEqual(status, "writable")
            self.assertIn("rw,noatime,nodev,nosuid,noexec", calls)
            # The read-only probe came first and was removed again.
            self.assertLess(calls.index("ro,norecovery"), calls.index("rw,noatime"))
            self.assertIn("umount " + str(base / "t/media/hdd-probe"), calls)
            self.assertTrue((base / "t/media/hdd/JoshBox/recordings").is_dir())
            self.assertNotIn("mkfs", calls + out)

    def test_unrecognised_disk_is_never_mounted_read_write(self):
        cases = {"two partitions": dict(partitions=("sda1", "sda2")), "ext4": dict(magic=b"\0\0\0\0")}
        for name, kwargs in cases.items():
            with tempfile.TemporaryDirectory() as temp:
                base = Path(temp)
                out, calls, status = self.run_step(base, *fake_disk(base, **kwargs))
                self.assertEqual(status, "unrecognised", name)
                self.assertEqual(calls, "", name)  # not even the read-only probe
                self.assertIn("JOSHBOX_HDD_SKIPPED", out)
                self.assertFalse((base / "t/media/hdd/JoshBox").exists())

    def test_xfs_disk_without_stock_folder_is_left_alone(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            out, calls, status = self.run_step(base, *fake_disk(base), pvr=False)
            self.assertEqual(status, "unrecognised")
            self.assertIn("ro,norecovery", calls)
            self.assertNotIn("rw,", calls)
            self.assertIn("no PVR folder", out)

    def test_missing_disk_and_readonly_opt_out(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            out, calls, status = self.run_step(base, *fake_disk(base, layout=None))
            self.assertEqual((status, calls), ("missing", ""))
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            out, calls, status = self.run_step(base, *fake_disk(base), readonly=True)
            self.assertEqual(status, "readonly")
            self.assertIn("blockdev --setro /dev/sda1", calls)
            self.assertNotIn("rw,", calls)


if __name__ == "__main__":
    unittest.main()
