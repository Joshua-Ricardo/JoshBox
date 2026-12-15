"""setup/joshbox_setup.py copy_to_stick: never a half-written joshbox/ (issue #17)."""
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "setup"))
import joshbox_setup  # noqa: E402


def payload(folder, text):
    folder.mkdir(parents=True)
    (folder / "f00.txt").write_text(text)
    (folder / "SHA256SUMS").write_text(f"{hashlib.sha256(text.encode()).hexdigest()}  f00.txt\n")


class CopyToStickTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, self.tmp)
        self.stick = self.tmp / "stick"
        (self.stick / "phoenix").mkdir(parents=True)

    def test_swaps_in_and_keeps_the_previous_payload(self):
        payload(self.tmp / "one", "one")
        payload(self.tmp / "two", "two")
        joshbox_setup.copy_to_stick(self.tmp / "one", self.stick)
        self.assertEqual((self.stick / "joshbox/f00.txt").read_text(), "one")
        joshbox_setup.copy_to_stick(self.tmp / "two", self.stick)
        self.assertEqual((self.stick / "joshbox/f00.txt").read_text(), "two")
        self.assertEqual((self.stick / "joshbox.old/f00.txt").read_text(), "one")
        self.assertFalse((self.stick / "joshbox.new").exists())

    def test_a_bad_copy_leaves_the_stick_unchanged(self):
        payload(self.tmp / "one", "one")
        joshbox_setup.copy_to_stick(self.tmp / "one", self.stick)
        payload(self.tmp / "bad", "bad")
        (self.tmp / "bad/f00.txt").write_text("changed")  # does not match its SHA256SUMS
        with self.assertRaises(SystemExit):
            joshbox_setup.copy_to_stick(self.tmp / "bad", self.stick)
        self.assertEqual((self.stick / "joshbox/f00.txt").read_text(), "one")
        self.assertFalse((self.stick / "joshbox.new").exists())
        self.assertFalse((self.stick / "joshbox.old").exists())

    def test_problems_are_named(self):
        payload(self.tmp / "p", "x")
        self.assertIsNone(joshbox_setup.payload_problem(self.tmp / "p"))
        (self.tmp / "p/f00.txt").unlink()
        self.assertIn("missing", joshbox_setup.payload_problem(self.tmp / "p"))
        self.assertEqual(joshbox_setup.payload_problem(self.tmp), "no SHA256SUMS")

    def test_sync_is_optional_on_windows(self):
        with mock.patch.object(joshbox_setup.os, "sync", create=True) as sync:
            joshbox_setup.sync()
        sync.assert_called_once()


if __name__ == "__main__":
    unittest.main()
