import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools import acquire_emmc


class AcquireTests(unittest.TestCase):
    def test_capture_spools_images_and_writes_receipt_after_size_checks(self):
        def receive(args, *, stdout, **kwargs):
            self.assertIn("-oStrictHostKeyChecking=yes", args)
            self.assertEqual(args[-2], "mmcblk0")
            stdout.write(b"test")

        sizes = {name: 4 for name in acquire_emmc.REGIONS.values()}
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(acquire_emmc, "EXPECTED_BYTES", sizes), \
                patch.object(acquire_emmc.subprocess, "run", side_effect=receive) as ssh:
            dest = Path(tmp, "new")
            acquire_emmc.acquire("mmcblk0", dest, Path(tmp, "known_hosts"))
            self.assertEqual(ssh.call_count, 3)
            self.assertEqual((dest / "emmc-user.img").read_bytes(), b"test")
            self.assertIn(hashlib.sha256(b"test").hexdigest(), (dest / "receipt.json").read_text())
            with self.assertRaises(FileExistsError):
                acquire_emmc.acquire("mmcblk0", dest, Path(tmp, "known_hosts"))

    def test_short_copy_has_no_receipt_or_final_image(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(acquire_emmc.subprocess, "run"):
            dest = Path(tmp, "new")
            with self.assertRaisesRegex(ValueError, "expected"):
                acquire_emmc.acquire("mmcblk0", dest, Path(tmp, "known_hosts"))
            self.assertEqual(list(dest.iterdir()), [])
