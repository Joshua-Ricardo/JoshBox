"""tools/deploy.py: per-box control key handling, and refusing to push to a normal box."""
import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import deploy  # noqa: E402


class DeployTest(unittest.TestCase):
    def test_key_as_shown_on_the_tv(self):
        key = bytes(range(16))
        shown = " ".join(key.hex()[i:i + 4] for i in range(0, 32, 4))
        self.assertEqual(deploy.parse_key(shown), key)
        self.assertEqual(deploy.parse_key(key.hex().upper() + "\n"), key)
        for bad in ("", "abcd", "zz" * 16):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                deploy.parse_key(bad)

    def test_saved_key_is_private_and_per_host(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = deploy.key_file(Path(tmp) / "keys", "joshbox.local")
            self.assertEqual(path.name, "control-key-joshbox.local")
            self.assertNotEqual(path, deploy.key_file(Path(tmp) / "keys", "mums-box.local"))
            deploy.save_key(path, bytes(16))
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(deploy.parse_key(path.read_text()), bytes(16))
            self.assertEqual(deploy.key_file(tmp, "../x").name, "control-key-.._x")

    def test_push_refuses_a_box_not_in_developer_mode(self):
        # Issue #16: such a box ignores this machine and would install the GitHub release.
        self.assertIn("not in developer mode", deploy.push_refusal({"dev": False}))
        self.assertIn("not in developer mode", deploy.push_refusal({}))
        self.assertIsNone(deploy.push_refusal({"dev": True}))


if __name__ == "__main__":
    unittest.main()
