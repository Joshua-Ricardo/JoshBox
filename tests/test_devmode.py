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


class StickFlagTest(unittest.TestCase):
    """init.sh promotes the stick's devmode flag to the HDD once, then retires it."""

    def snippet(self):
        lines = (ROOT / "vendor-userspace/usb/init.sh.in").read_text().splitlines()
        start = next(i for i, line in enumerate(lines) if line.strip().startswith('[ -f "$st/devmode" ]'))
        end = start
        while lines[end].rstrip().endswith("&&"):
            end += 1
        return "\n".join(lines[start:end + 1])

    def boot(self, st, hs):
        import subprocess
        script = f'set -e\nst="{st}"\nhs="{hs}"\n{self.snippet()}\necho DONE\n'
        return subprocess.run(["sh", "-c", script], capture_output=True, text=True, check=True).stdout

    def test_turning_off_survives_a_reboot(self):
        with tempfile.TemporaryDirectory() as temp:
            st, hs = Path(temp) / "stick", Path(temp) / "hdd"
            st.mkdir()
            hs.mkdir()
            (st / "devmode").write_text("setup\n")
            out = self.boot(st, hs)
            self.assertIn("JOSHBOX_DEVMODE_FROM_STICK", out)
            self.assertTrue(devmode.enabled(hs))
            self.assertFalse((st / "devmode").exists())
            self.assertTrue((st / "devmode.used").exists())
            devmode.disable(hs)  # "Turn off developer mode"
            out = self.boot(st, hs)  # next boot
            self.assertIn("DONE", out)
            self.assertNotIn("JOSHBOX_DEVMODE_FROM_STICK", out)
            self.assertFalse(devmode.enabled(hs))

    def test_no_flag_no_hdd_is_harmless_under_set_e(self):
        with tempfile.TemporaryDirectory() as temp:
            self.assertIn("DONE", self.boot(Path(temp) / "stick", Path(temp) / "hdd"))
            self.assertFalse(devmode.enabled(Path(temp) / "hdd"))


if __name__ == "__main__":
    unittest.main()
