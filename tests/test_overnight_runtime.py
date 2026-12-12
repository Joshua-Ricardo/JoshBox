import hashlib
import io
import json
import runpy
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
mmc = runpy.run_path(str(ROOT / "tools/mmc_suffix.py"))
bundle = runpy.run_path(str(ROOT / "tools/build_ram_bundle.py"))
runtime = runpy.run_path(str(ROOT / "vendor-userspace/runtime/supervise.py"))


class SuffixTest(unittest.TestCase):
    def test_roundtrip_and_corruption(self):
        sample = bytes(mmc["CHUNK"]) + b"GPT tail"
        start = 512
        package = mmc["pack"](io.BytesIO(bytes(start) + sample), start, start + len(sample))
        self.assertNotIn("gzip", package["chunks"][0])
        self.assertIn("gzip", package["chunks"][1])
        package = json.loads(json.dumps(package))
        with tempfile.TemporaryFile() as output:
            self.assertEqual(mmc["reconstruct"](package, output, start, start + len(sample)),
                             hashlib.sha256(sample).hexdigest())
        package["chunks"][1]["sha256"] = "0" * 64
        with tempfile.TemporaryFile() as output, self.assertRaises(ValueError):
            mmc["reconstruct"](package, output, start, start + len(sample))

    def test_short_or_over_budget(self):
        with self.assertRaises(OSError):
            mmc["pack"](io.BytesIO(b"a"), 0, 2)
        with self.assertRaises(ValueError):
            mmc["pack"](io.BytesIO(b"a"), 0, 1, limit=1)

    def test_changes_against_preserved_prefix(self):
        size = mmc["CHUNK"]
        unchanged = bytes(size)
        changed = b"x" + unchanged[1:]
        manifest = {"chunks": {
            f"flash0-{offset:08x}.bin": {
                "offset": offset, "bytes": size, "file": f"flash0-{offset:08x}.bin",
                "sha256": hashlib.sha256(unchanged).hexdigest(),
            } for offset in (0, size)
        }}
        rows = mmc["prefix_delta"](io.BytesIO(unchanged + changed), manifest, start=2 * size)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["offset"], size)
        self.assertEqual(rows[0]["sha256"], hashlib.sha256(changed).hexdigest())
        self.assertIn("gzip", rows[0])


class RamRuntimeTest(unittest.TestCase):
    def test_deterministic_bundle_and_hash(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            payload = base / "file"
            payload.write_text("demo")
            files = {"arm/program": payload}
            first, second = base / "first.tar.gz", base / "second.tar.gz"
            self.assertEqual(bundle["build"](first, files), bundle["build"](second, files))
            with tarfile.open(first, "r:gz") as archive:
                self.assertEqual(archive.extractfile("arm/program").read(), b"demo")
                self.assertEqual(archive.getmember("arm/program").mode, 0o755)
                self.assertIn(hashlib.sha256(b"demo").hexdigest().encode(),
                              archive.extractfile("SHA256SUMS").read())

    def test_child_is_reaped(self):
        with tempfile.TemporaryDirectory() as directory:
            service = runtime["Service"]("probe", [sys.executable, "-c", "import time; time.sleep(30)"], {})
            runtime["run"]([service], Path(directory), 0.25)
            self.assertIsNone(service.process)
            self.assertTrue((Path(directory) / "probe.log").is_file())

    def test_crashing_child_retries_without_stopping_peer(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            service = runtime["Service"]("crash", [sys.executable, "-c", "raise SystemExit(7)"], {})
            peer = runtime["Service"]("peer", [sys.executable, "-c", "import time; time.sleep(30)"], {})
            try:
                peer.tick(0, state, 1)
                service.tick(0, state, 1)
                service.process.wait(timeout=3)
                service.tick(1, state, 1)
                self.assertIsNone(service.process)
                service.tick(3, state, 1)
                service.process.wait(timeout=3)
                service.tick(4, state, 1)
                self.assertEqual(service.failures, 2)
                self.assertIsNone(service.process)
                self.assertIsNone(peer.process.poll())
            finally:
                service.stop()
                peer.stop()

    def test_most_specific_mount(self):
        with tempfile.TemporaryDirectory() as directory:
            mounts = Path(directory) / "mounts"
            mounts.write_text("x / ext4 rw 0 0\ny /tmp tmpfs rw 0 0\nz /tmp/wrong ext4 ro 0 0\n")
            self.assertEqual(runtime["backing_filesystem"](Path("/tmp/right"), mounts), "tmpfs")
            self.assertEqual(runtime["backing_filesystem"](Path("/tmp/wrong/data"), mounts), "ext4")


class StorageMountTest(unittest.TestCase):
    def test_only_readonly_hdd_for_desktop(self):
        check = runtime["storage_mounts_allowed"]
        hdd = "/dev/sda1 /tmp/fetch-tuner/media/hdd xfs ro,nosuid,nodev,noexec,relatime,norecovery 0 0\n"
        base = "tmpfs / tmpfs rw 0 0\n"
        self.assertTrue(check(base))
        self.assertTrue(check(base + hdd, hdd=True))
        self.assertFalse(check(base + hdd))
        self.assertFalse(check(base + hdd.replace("ro,", "rw,"), hdd=True))
        self.assertFalse(check(base + hdd.replace(",norecovery", ""), hdd=True))
        self.assertFalse(check(base + hdd.replace("media/hdd", "mnt"), hdd=True))
        self.assertFalse(check(base + "/dev/mmcblk0p1 /mnt vfat ro 0 0\n", hdd=True))
        self.assertFalse(check(base + "/dev/sdb1 /mnt vfat ro 0 0\n", hdd=True))

    def test_state_stick_only_when_removable(self):
        check = runtime["storage_mounts_allowed"]
        stick = "/dev/sdb1 /mnt/fl-state vfat rw,sync,noatime 0 0\n"
        removable = runtime["removable"]
        try:
            runtime["storage_mounts_allowed"].__globals__["removable"] = lambda device: device == "/dev/sdb1"
            self.assertTrue(check(stick))
            self.assertFalse(check(stick.replace("sdb1", "sda1")))
            self.assertFalse(check(stick.replace("/mnt/fl-state", "/mnt/other")))
        finally:
            runtime["storage_mounts_allowed"].__globals__["removable"] = removable
        self.assertFalse(removable("/dev/sda"))
        self.assertFalse(removable("/dev/mmcblk0p1"))

