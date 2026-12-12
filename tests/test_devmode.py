import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "vendor-userspace/desktop"))
import devmode  # noqa: E402


class DevModeTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, self.dir)

    def test_off_by_default(self):
        self.assertFalse(devmode.enabled(self.dir))

    def test_enable_then_disable(self):
        devmode.enable(self.dir, reason="stick")
        self.assertTrue(devmode.enabled(self.dir))
        self.assertEqual((self.dir / "devmode").read_text().strip(), "stick")
        devmode.disable(self.dir)
        self.assertFalse(devmode.enabled(self.dir))

    def test_marker_is_owner_only(self):
        devmode.enable(self.dir)
        mode = stat.S_IMODE((self.dir / "devmode").stat().st_mode)
        self.assertEqual(mode & 0o077, 0, oct(mode))  # no group/other access

    def test_reads_fail_safe(self):
        self.assertFalse(devmode.enabled(None))
        self.assertFalse(devmode.enabled(self.dir / "does-not-exist"))

    def test_disable_is_idempotent(self):
        devmode.disable(self.dir)  # nothing there yet
        self.assertFalse(devmode.enabled(self.dir))


if __name__ == "__main__":
    unittest.main()
