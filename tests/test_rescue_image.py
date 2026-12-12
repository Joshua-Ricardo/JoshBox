from pathlib import Path
import struct
import tempfile
import unittest

from rescue.check_image import inspect
from rescue.dtb import derive


class RescueImageTests(unittest.TestCase):
    def test_checks_arm_header_and_appended_device_tree(self):
        with tempfile.TemporaryDirectory() as name:
            path = Path(name)
            kernel = bytearray(48)
            struct.pack_into("<III", kernel, 0x24, 0x016F2818, 0, len(kernel))
            tree = bytearray(40)
            struct.pack_into(">II", tree, 0, 0xD00DFEED, len(tree))
            (path / "rescue.zImage").write_bytes(kernel)
            (path / "m616t.dtb").write_bytes(tree)
            (path / "rescue-appended.zimg").write_bytes(kernel + tree)
            (path / "rescue.cpio").write_bytes(b"070701")
            self.assertEqual(inspect(path), 88)
            (path / "rescue-appended.zimg").write_bytes(kernel)
            with self.assertRaisesRegex(ValueError, "appended image"):
                inspect(path)

    def test_rejects_incomplete_bolt_tree(self):
        with tempfile.TemporaryDirectory() as name:
            path = Path(name)
            capture = path / "capture"
            capture.write_bytes(b"BOLT> dt show\r\n/dts-v1/;\r\n/ {\r\n")
            with self.assertRaisesRegex(ValueError, "No complete"):
                derive(capture, path / "rescue.dtb")
