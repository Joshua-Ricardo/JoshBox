import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vendor-userspace/desktop"))
from desktop_media import Recording  # noqa: E402
from desktop_playback import Playback  # noqa: E402
from desktop_ui import CONTINUE, Folder, Menu, desktop, group_library  # noqa: E402

TS = b"\x47" + b"\x00" * 187


def rec(title, show=""):
    return Recording(Path(f"/m/{title}.mpg"), title, 60000, show=show, index=Path("/m/x.nav"))


class LibraryMenuTest(unittest.TestCase):
    def setUp(self):
        self.simpsons = [rec("Simpsons: A", "Simpsons"), rec("Simpsons: B", "Simpsons")]
        self.movie = rec("Babe", "Babe")
        self.menu = Menu(self.simpsons + [self.movie])
        self.menu.tab = 3

    def test_grouping(self):
        rows = group_library(self.menu.library, resumed=[self.movie])
        self.assertEqual([r.title for r in rows], [CONTINUE, "Simpsons", "Babe"])  # folders first
        self.assertIsInstance(rows[1], Folder)
        self.assertEqual(rows[2], self.movie)

    def test_open_folder_play_and_back_out(self):
        self.assertEqual(self.menu.key("ok"), "draw")
        self.assertEqual([r.title for r in self.menu.recordings], ["Simpsons", "Babe"])
        self.assertEqual(self.menu.key("ok"), "draw")
        self.assertEqual(self.menu.recordings, self.simpsons)
        frame = desktop(self.menu).encode()
        self.assertTrue(frame.endswith(b"P\n"))
        self.menu.key("down")
        self.assertEqual(self.menu.key("ok"), "play")
        self.assertFalse(self.menu.play_from_start)
        self.menu.finish("done")
        self.assertEqual(self.menu.recordings[self.menu.recording].title, "Simpsons: B")
        self.assertEqual(self.menu.key("back"), "draw")
        self.assertEqual(self.menu.recordings[self.menu.recording].title, "Simpsons")
        self.menu.key("back")
        self.assertIsNone(self.menu.recording)

    def test_resume_prompt(self):
        self.menu.resume_lookup = lambda r: 754000 if r is self.movie else None
        self.menu.key("ok")
        self.menu.key("down")  # Babe is below the Simpsons folder
        self.assertEqual(self.menu.key("ok"), "draw")
        self.assertEqual(self.menu.resume_prompt, [754000, 0])
        desktop(self.menu)
        self.assertEqual(self.menu.key("back"), "draw")
        self.assertIsNone(self.menu.resume_prompt)
        self.assertFalse(self.menu.playing)
        self.menu.key("ok")
        self.menu.key("down")
        self.assertEqual(self.menu.key("ok"), "play")
        self.assertTrue(self.menu.play_from_start)
        self.assertTrue(self.menu.playing)


class Child:
    def __init__(self):
        self.returncode = None

    def poll(self):
        return self.returncode

    def terminate(self):
        self.returncode = -15

    def wait(self, timeout=None):
        return self.returncode


class ResumeStoreTest(unittest.TestCase):
    def test_marks_survive_restart_and_start_over(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "tmp").mkdir()
            media = root / "tmp/show.ts"
            media.write_bytes(TS * 3)
            nav = root / "tmp/show.nav"
            nav.write_bytes(b"n" * 32)
            state = root / "resume.json"
            calls = []

            def spawn(command, **kwargs):
                calls.append(kwargs["env"])
                return Child()

            entry = Recording(media, "Show", 3_600_000, index=nav)
            first = Playback(root, root / "tmp", ["p"], spawn=spawn, state_file=state)
            first.start(entry)
            first.status_path.write_text("POS=754000 RATE=1000 BYTES=9 TICK=1\n")
            first.stop()
            self.assertEqual(list(json.loads(state.read_text()).values()), [754000])
            second = Playback(root, root / "tmp", ["p"], spawn=spawn, state_file=state)
            self.assertEqual(second.resume_for(entry), 754000)
            second.start(entry)
            self.assertEqual(calls[-1]["PLAYER_START_MS"], "754000")
            second.stop()
            second.start(entry, from_start=True)
            self.assertNotIn("PLAYER_START_MS", calls[-1])
            # Near the end counts as watched and clears the mark.
            second.status_path.write_text("POS=3590000 RATE=1000 BYTES=9 TICK=1\n")
            second.stop()
            self.assertEqual(json.loads(state.read_text()), {})
            self.assertIsNone(second.resume_for(Recording(media, "Show")))


if __name__ == "__main__":
    unittest.main()
