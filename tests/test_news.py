from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "vendor-userspace/desktop"))
import desktop_news  # noqa: E402


class WhatsNewTest(unittest.TestCase):
    def test_shipped_text_fits_and_shows_once(self):
        title, _, rows, _ = desktop_news.card()
        self.assertTrue(title)
        self.assertLessEqual(len(desktop_news.NEWS.read_text().splitlines()) - 1, desktop_news.MAX_ROWS)
        self.assertTrue(all(kind in ("#", "-") for kind, _ in rows))
        with tempfile.TemporaryDirectory() as state:
            self.assertIsNotNone(desktop_news.unseen(state))
            self.assertIsNone(desktop_news.unseen(state))

    def test_missing_text(self):
        self.assertIsNone(desktop_news.card(Path("/nonexistent/whats_new.txt")))
