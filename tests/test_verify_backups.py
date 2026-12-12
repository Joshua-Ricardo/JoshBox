import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools.verify_backups import verify


class BackupTests(unittest.TestCase):
    @patch("tools.verify_backups.EXPECTED_BYTES", {"sample.img": 3})
    def test_requires_two_distinct_equal_sized_copies_with_identical_hashes(self):
        with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
            first, second = Path(first), Path(second)
            original, copy = first / "sample.img", second / "sample.img"
            original.write_bytes(b"abc")
            copy.write_bytes(b"abc")
            self.assertEqual(verify(first, second)["sample.img"]["bytes"], 3)
            copy.write_bytes(b"xyz")
            with self.assertRaisesRegex(ValueError, "differs"):
                verify(first, second)
            copy.write_bytes(b"xy")
            with self.assertRaisesRegex(ValueError, "3 bytes"):
                verify(first, second)
            with self.assertRaisesRegex(ValueError, "same file"):
                verify(first, first)
