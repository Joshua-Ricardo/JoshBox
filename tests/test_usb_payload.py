import hashlib
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

from tools import build_usb_payload as usb

ROOT = Path(__file__).resolve().parents[1]


class UsbPayloadTest(unittest.TestCase):
    def test_rdinit_only_mounts_removable_disks(self):
        self.assertIn("[ x$(/bin/busybox cat $s/removable) = x1 ] || continue", usb.RDINIT)
        self.assertNotIn("/dev/sd[a-z]1", usb.RDINIT)
        self.assertNotIn('"', usb.RDINIT)
        self.assertLess(len(usb.KERNEL_ARGS), 960)
        self.assertIn("HYBROAD_SECURE_BOOT", usb.KERNEL_ARGS)

    @unittest.skipUnless((ROOT / "build/remote-menu/transfer/debugfs.tar").exists(), "local artifacts")
    def test_payload_is_self_consistent(self):
        with TemporaryDirectory() as tmp:
            out = Path(tmp) / "joshbox"
            usb.build(out)
            listed = {}
            for line in (out / "SHA256SUMS").read_text().splitlines():
                digest, name = line.split("  ")
                listed[name] = digest
            self.assertEqual(set(listed), {p.name for p in out.iterdir()} - {"SHA256SUMS"})
            for name, digest in listed.items():
                self.assertEqual(hashlib.sha256((out / name).read_bytes()).hexdigest(), digest)
            init = (out / "init.sh").read_text()
            self.assertNotIn("@NXSERVER@", init)
            self.assertIn("--persistent", init)
            subprocess.run(["sh", "-n", str(out / "init.sh")], check=True)
            subprocess.run(["bash", "-n", str(out / "stage1.sh")], check=True)
            self.assertEqual((out / "usb-id.txt").read_text().strip(), usb.MARKER)


if __name__ == "__main__":
    unittest.main()
