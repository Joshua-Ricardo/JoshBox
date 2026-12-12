import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import branding  # noqa: E402

DESKTOP = ROOT / "vendor-userspace/desktop"


class Resolve(unittest.TestCase):
    def test_default(self):
        for value in (None, "", "   ", "JoshBox", " JoshBox "):
            self.assertEqual(branding.resolve(value), ("JoshBox", "joshbox"))

    def test_custom_host_derivation(self):
        self.assertEqual(branding.resolve("Bob-box"), ("Bob-box", "bob-box"))
        self.assertEqual(branding.resolve("My TV!"), ("My TV!", "my-tv"))
        self.assertEqual(branding.resolve("  Lounge Room 2  "), ("Lounge Room 2", "lounge-room-2"))

    def test_bad_names_rejected(self):
        for bad in ('has"quote', "has\\slash", "line\nbreak", "x" * 41, "!!!", "   -  "):
            with self.assertRaises(ValueError):
                branding.resolve(bad)


class Rewrite(unittest.TestCase):
    def test_default_is_identity(self):
        for rel in branding.RULE_FILES:
            text = (DESKTOP / rel).read_text()
            self.assertEqual(branding.rewrite(rel, text, "JoshBox", "joshbox"), text)

    def test_hostname_line_rewritten(self):
        text = branding.rewrite("share_server.py", (DESKTOP / "share_server.py").read_text(),
                                "Bob-box", "bob-box")
        self.assertIn('HOSTNAME = "bob-box"', text)
        self.assertNotIn('HOSTNAME = "joshbox"', text)

    def test_display_word_rewritten_markers_kept(self):
        for rel in ("splash.py", "desktop_ui.py"):
            text = branding.rewrite(rel, (DESKTOP / rel).read_text(), "Bob-box", "bob-box")
            self.assertNotRegex(text, r"\bJoshBox\b")
            self.assertIn("Bob-box", text)

    def test_log_markers_untouched(self):
        # Word rewrite must not touch JOSHBOX_* markers that live elsewhere in the tree.
        sample = 'print("JOSHBOX_RESTART"); title = "JoshBox"'
        self.assertEqual(branding.rewrite("splash.py", sample, "Bob-box", "bob-box"),
                         'print("JOSHBOX_RESTART"); title = "Bob-box"')

    def test_missing_anchor_raises(self):
        with self.assertRaises(ValueError):
            branding.rewrite("share_server.py", "no anchor here", "Bob-box", "bob-box")


class InitTemplate(unittest.TestCase):
    def test_token_present_and_default_identity(self):
        template = (ROOT / "vendor-userspace/usb/init.sh.in").read_text()
        self.assertIn("hostname @BOX_HOST@", template)
        self.assertIn("hostname:@BOX_HOST@", template)
        # Default host restores the original literal exactly.
        self.assertIn("hostname joshbox", template.replace(branding.HOST_TOKEN, "joshbox"))


if __name__ == "__main__":
    unittest.main()
