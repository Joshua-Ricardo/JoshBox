"""Features adopted from Phoenix DVR release 36 (docs/RECORDING_SPEC.md): NAV indexer,
watching while recording, deletion, live pause, record from live and the recording LED."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "vendor-userspace/desktop"))
from desktop_dvr import DvrMonitor, forget_files  # noqa: E402
from desktop_index import Indexer, MIN_BYTES, SETTLE_SECONDS  # noqa: E402
from desktop_live import Channel, LiveTV  # noqa: E402
from desktop_media import Recording, discover_recordings  # noqa: E402
from desktop_playback import Playback, Status  # noqa: E402
from desktop_services import PvrPanels  # noqa: E402
from desktop_timeshift import MIN_LAG_MS, READY_MS, PauseBuffer, PauseWatch, punch_hole  # noqa: E402
from desktop_ui import MAIN, RECORDING_NOW, Folder, Menu, Programme, desktop, group_library  # noqa: E402


class Result:
    def __init__(self, returncode, stdout=""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, ""


class Child:
    def __init__(self):
        self.returncode = None
        self.pid = 999999
        self.terminated = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated, self.returncode = True, 0

    def kill(self):
        self.terminate()

    def wait(self, timeout=None):
        return self.returncode


class Backend:
    def __init__(self):
        self.calls = []
        self.upcoming = []
        self.finished = []

    def scheduled(self, limit=100):
        return self.upcoming

    def recordings(self, limit=100):
        return self.finished

    def api(self, path, **fields):
        self.calls.append((path, fields))
        return {}

    def channels(self, limit=100):
        return [{"name": "ABC TV", "uuid": "a" * 32}]

    def now_on(self, uuid):
        assert uuid == "a" * 32
        return [{"eventId": 77, "title": "News", "description": "Headlines."}]


class Fail(Exception):
    pass


def recording_tree(root, *, age=SETTLE_SECONDS + 10, sidecar=True, size=MIN_BYTES):
    folder = root / "media/ram-recordings/News"
    folder.mkdir(parents=True)
    ts = folder / "News - 2026-12-08 19-00.ts"
    ts.write_bytes(b"\x47" + b"\0" * (size - 1))
    old = ts.stat().st_mtime - age
    os.utime(ts, (old, old))
    if sidecar:
        ts.with_name(ts.name + ".json").write_text(json.dumps({"title": "News", "show": "News"}))
    return ts


class IndexerTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "tmp").mkdir()
        (self.root / "tmp/mkindex").write_bytes(b"elf")
        self.commands = []

    def indexer(self, results):
        def run(command, **kwargs):
            self.commands.append((command, kwargs))
            result = results.pop(0)
            if result.returncode == 0 and len(command) > 9:  # write the .nav.tmp it was given
                (self.root / command[-1].lstrip("/")).write_bytes(b"\0" * 64)
            return result
        return Indexer(self.root, [self.root / "media/ram-recordings"], run=run,
                       popen=lambda command, **kwargs: (self.commands.append((command, kwargs)), Child())[1],
                       log=lambda *a, **k: None)

    def test_probe_index_and_discovery(self):
        ts = recording_tree(self.root)
        indexer = self.indexer([Result(2, "usage: mkindex [-follow] input.ts output.nav\n"), Result(0)])
        self.assertEqual(indexer.pass_once(), 1)
        probe, index = self.commands
        self.assertEqual(probe[1]["env"]["LD_BIND_NOW"], "1")
        self.assertEqual(probe[0][3:5], ["chroot", str(self.root)])
        self.assertEqual(index[0][-2:], ["/media/ram-recordings/News/News - 2026-12-08 19-00.ts",
                                         "/media/ram-recordings/News/News - 2026-12-08 19-00.nav.tmp"])
        self.assertNotIn("LD_PRELOAD", index[1]["env"])
        nav = ts.with_suffix(".nav")
        self.assertTrue(nav.is_file())
        self.assertTrue(json.loads(ts.with_name(ts.name + ".json").read_text())["index_verified"])
        found = discover_recordings(self.root / "media/ram-recordings", recursive=True)
        self.assertEqual(found[0].index, nav)
        self.assertEqual(indexer.pending(), [])  # done; nothing to redo

    def test_unresolved_symbols_disable_indexing(self):
        recording_tree(self.root)
        indexer = self.indexer([Result(127, "symbol lookup error: undefined symbol: tsindex_feed\n")])
        self.assertEqual(indexer.pass_once(), 0)
        self.assertFalse(indexer.enabled)
        self.assertIn("unavailable", indexer.state)
        self.assertIsNone(indexer.follow(Path("a"), Path("b")))

    def test_skips_unsettled_small_unfinished_and_failed(self):
        indexer = self.indexer([Result(2, "usage: mkindex\n"), Result(1, "MKINDEX_ERROR no video pid found\n")])
        ts = recording_tree(self.root, age=10)
        self.assertEqual(indexer.pending(), [])  # still being written
        os.utime(ts, (0, 1000))
        self.assertEqual(indexer.pending(), [ts])
        ts.with_name(ts.name + ".json").unlink()
        self.assertEqual(indexer.pending(), [])  # no sidecar: Tvheadend has not finished
        ts.with_name(ts.name + ".json").write_text("{}")
        self.assertEqual(indexer.pass_once(), 0)
        self.assertFalse(ts.with_suffix(".nav").exists())
        self.assertFalse(ts.with_suffix(".nav.tmp").exists())
        self.assertEqual(indexer.pending(), [])  # the failure is remembered

    def test_follow_and_busy_wait(self):
        indexer = self.indexer([Result(2, "usage: mkindex\n")])
        child = indexer.follow(self.root / "tmp/timeshift/live.ts", self.root / "tmp/timeshift/live.nav")
        self.assertIsInstance(child, Child)
        command, kwargs = self.commands[-1]
        self.assertEqual(command[-3:], ["-follow", "/tmp/timeshift/live.ts", "/tmp/timeshift/live.nav"])
        self.assertTrue(kwargs["start_new_session"])


class PlaybackGrowingTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = self.root / "media/ram-recordings/News"
        self.folder.mkdir(parents=True)
        (self.root / "tmp").mkdir()
        self.ts = self.folder / "News.ts"
        self.ts.write_bytes((b"\x47" + b"\0" * 187) * 4)
        self.spawned = []

        class FollowIndexer:
            def __init__(inner):
                inner.child = Child()

            def follow(inner, ts, nav):
                nav.write_bytes(b"\0" * 32)
                return inner.child

        self.indexer = FollowIndexer()
        self.playback = Playback(self.root, [self.root / "media/ram-recordings"], ["player"],
                                 spawn=lambda command, **kwargs: (self.spawned.append((command, kwargs)), Child())[1],
                                 indexer=self.indexer, sleep=lambda s: None)

    def test_recording_in_progress_follows_and_cleans_up(self):
        self.assertTrue(self.playback.start(Recording(self.ts, "News", growing=True)))
        command, kwargs = self.spawned[-1]
        self.assertEqual(command, ["player", "-timeshift", "/media/ram-recordings/News/News.ts",
                                   "/media/ram-recordings/News/News.ts.nav.growing"])
        self.assertNotIn("PLAYER_START_MS", kwargs["env"])
        self.playback.stop()
        self.assertTrue(self.indexer.child.terminated)
        self.assertFalse(self.ts.with_name("News.ts.nav.growing").exists())

    def test_live_buffer_starts_paused_at_position(self):
        buffer = self.root / "tmp/timeshift"
        buffer.mkdir()
        self.assertTrue(self.playback.start_buffer(buffer / "live.ts", buffer / "live.nav", 61500))
        command, kwargs = self.spawned[-1]
        self.assertEqual(command, ["player", "-timeshift", "/tmp/timeshift/live.ts", "/tmp/timeshift/live.nav"])
        self.assertEqual((kwargs["env"]["PLAYER_START_MS"], kwargs["env"]["PLAYER_PAUSE_AFTER_START"]),
                         ("61500", "1"))
        self.assertTrue(self.playback.buffer)
        self.playback.stop()
        self.assertFalse(self.playback.buffer)

    def test_forget_resume_mark(self):
        key = f"{self.ts.resolve()}|1|2"
        self.playback.resume = {key: 5000, "/other|1|2": 7000}
        self.playback.forget(self.ts)
        self.assertEqual(self.playback.resume, {"/other|1|2": 7000})


class DvrMonitorTest(unittest.TestCase):
    def test_active_led_mapping_and_delete(self):
        backend, leds = Backend(), []
        backend.upcoming = [{"uuid": "1" * 32, "sched_status": "recording", "disp_title": "News",
                             "filename": "/r/News/News.ts", "channelname": "ABC TV"},
                            {"uuid": "2" * 32, "sched_status": "scheduled", "disp_title": "Later"}]
        backend.finished = [{"uuid": "3" * 32, "sched_status": "completed", "filename": "/r/Old/Old.ts"}]
        monitor = DvrMonitor(backend, Fail, led=leds.append, log=lambda *a, **k: None)
        self.assertTrue(monitor.refresh())
        active, entries = monitor.snapshot()
        self.assertEqual([(a["title"], a["channel"]) for a in active], [("News", "ABC TV")])
        self.assertEqual(set(entries), {"/r/News/News.ts", "/r/Old/Old.ts"})
        self.assertEqual(leds, ["on"])
        self.assertTrue(monitor.delete("/r/News/News.ts"))
        self.assertEqual([c[0] for c in backend.calls], ["dvr/entry/stop", "dvr/entry/remove"])
        backend.upcoming = []
        backend.calls.clear()
        monitor.refresh()
        self.assertEqual(leds, ["on", "off"])
        self.assertTrue(monitor.delete("/r/Old/Old.ts"))
        self.assertEqual(backend.calls, [("dvr/entry/remove", {"uuid": "3" * 32})])
        self.assertFalse(monitor.delete("/elsewhere/stock.mpg"))

    def test_forget_files(self):
        with tempfile.TemporaryDirectory() as temp:
            ts = Path(temp) / "a.ts"
            for name in ("a.nav", "a.ts.json", "a.ts.nav.growing", "keep.ts"):
                (Path(temp) / name).write_text("x")
            forget_files(ts)
            self.assertEqual(sorted(p.name for p in Path(temp).iterdir()), ["keep.ts"])


class PauseBufferTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name) / "timeshift"
        self.now = 1000.0
        self.punched = []

    def buffer(self, punch=None, keep_bytes=4096):
        def fake_punch(fd, length):
            self.punched.append(length)
            return True
        return PauseBuffer(self.folder, keep_seconds=3600, keep_bytes=keep_bytes, max_bytes=1 << 20,
                           step=1024, punch=punch or fake_punch, clock=lambda: self.now,
                           log=lambda *a, **k: None)

    def test_rolling_window_ready_and_close(self):
        buffer = self.buffer()
        buffer.open()
        for _ in range(10):
            self.assertTrue(buffer.write(b"\x47" * 1024))
            self.now += 0.5
        self.assertEqual(buffer.ts.stat().st_size, 10240)  # offsets never change
        self.assertEqual(buffer.freed, 10240 - 4096)  # only the newest keep_bytes are held
        self.assertFalse(buffer.ready())  # no index yet
        buffer.nav.write_bytes(b"\0" * 32)
        self.now -= 5 - READY_MS / 1000 + 0.5  # back to just under READY_MS of buffer
        self.assertFalse(buffer.ready())
        self.now += 1
        self.assertTrue(buffer.ready())
        self.assertGreater(buffer.earliest_ms(), 0)
        buffer.close()
        self.assertFalse(buffer.ts.exists() or buffer.nav.exists())
        self.assertFalse(buffer.write(b"x"))

    def test_without_hole_punching_it_stops_at_the_cap(self):
        buffer = self.buffer(punch=lambda fd, length: False, keep_bytes=2048)
        buffer.open()
        results = [buffer.write(b"\x47" * 1024) for _ in range(5)]
        self.assertIn(False, results)
        self.assertTrue(buffer.full)
        buffer.close()

    def test_real_hole_punch_keeps_size(self):
        self.folder.mkdir()
        path = self.folder / "punch.bin"
        with open(path, "wb") as out:
            out.write(b"\x47" * (1 << 20))
            out.flush()
            if not punch_hole(out.fileno(), 1 << 19):
                self.skipTest("filesystem without hole punching")
        self.assertEqual(path.stat().st_size, 1 << 20)
        self.assertEqual(path.read_bytes()[:4], b"\0\0\0\0")


class PauseWatchTest(unittest.TestCase):
    def test_short_pause_keeps_playing_from_the_paused_point(self):
        watch = PauseWatch()
        self.assertFalse(watch.go_live(Status(55000, 0, 1, 2), 60000))
        for _ in range(5):  # 5 s behind live: nothing is skipped
            self.assertFalse(watch.go_live(Status(55500, 1000, 1, 1), 60500))

    def test_fast_forward_runs_to_the_end_then_live(self):
        watch = PauseWatch()
        self.assertFalse(watch.go_live(Status(30000, 0, 1, 2), 90000))
        self.assertFalse(watch.go_live(None, 90000))
        # 80x from a minute behind: no early jump (it used to skip up to 320 s).
        self.assertFalse(watch.go_live(Status(40000, 80000, 1, 1), 90000))
        self.assertFalse(watch.go_live(Status(85000, 80000, 1, 1), 90000))
        # The player reached the end and dropped to normal speed: then the tuner.
        self.assertFalse(watch.go_live(Status(88500, 1000, 1, 1), 90000))
        self.assertFalse(watch.go_live(Status(89000, 1000, 1, 1), 90500))
        self.assertTrue(watch.go_live(Status(89500, 1000, 1, 1), 91000))

    def test_fast_forward_close_to_live_jumps(self):
        watch = PauseWatch()
        self.assertFalse(watch.go_live(Status(80000, 1000, 1, 1), 90000))
        self.assertTrue(watch.go_live(Status(80500, 2000, 1, 1), 90500))


class LivePauseWiringTest(unittest.TestCase):
    def test_watch_buffers_indexes_and_switches_decode(self):
        with tempfile.TemporaryDirectory() as temp:
            sessions, controls, follows = [], [], []

            class Session:
                def __init__(self, channel, buffer=None):
                    self.buffer = buffer
                    sessions.append(self)

                def close(self):
                    self.closed = True

            class Follow:
                def follow(self, ts, nav):
                    follows.append((ts.name, nav.name))
                    return Child()

            buffers = lambda: PauseBuffer(Path(temp) / "ts", keep_seconds=60, keep_bytes=1 << 20,
                                          max_bytes=1 << 22, step=1 << 16, log=lambda *a, **k: None)
            live = LiveTV(temp, session=Session, buffers=buffers, indexer=Follow(),
                          control=lambda path: (controls.append(path), (200, b'{"decoding":0}'))[1])
            channel = Channel(2, "ABC TV", 226500000, 0x201, "11", False)
            live.watch(channel)
            self.assertIs(sessions[0].buffer, live.buffer)
            self.assertEqual(follows, [("live.ts", "live.nav")])
            self.assertFalse(live.pause_ready())
            self.assertTrue(live.decode(False))
            self.assertTrue(live.decode(True))
            self.assertEqual(controls, ["/decode/off", "/decode/on"])
            ts = live.buffer.ts
            live.stop()
            self.assertIsNone(live.buffer)
            self.assertFalse(ts.exists())


class MenuTest(unittest.TestCase):
    def test_delete_prompt_for_dvr_recordings_only(self):
        dvr = Recording(Path("/r/News.ts"), "News")
        stock = Recording(Path("/hdd/PVR/record1.mpg"), "Stock")
        menu = Menu([dvr, stock])
        menu.can_delete = lambda r: r is dvr
        menu.tab = MAIN.index("Recordings")
        menu.key("ok")
        menu.recordings, menu.recording = [dvr, stock], 1
        self.assertEqual(menu.key("ok"), "play")  # stock: plays straight away
        menu.playing = False
        menu.recording = 0
        self.assertEqual(menu.key("ok"), "draw")
        self.assertEqual(menu.prompt_options, ["play", "delete"])
        menu.key("down")
        self.assertEqual(menu.key("ok"), "draw")
        self.assertTrue(menu.confirm_delete)
        desktop(menu)
        self.assertEqual(menu.key("back"), "draw")
        self.assertFalse(menu.confirm_delete)
        menu.key("ok")
        self.assertEqual(menu.key("ok"), "delete")
        self.assertIsNone(menu.resume_prompt)

    def test_resume_and_delete_options(self):
        dvr = Recording(Path("/r/News.ts"), "News")
        menu = Menu([dvr])
        menu.can_delete = lambda r: True
        menu.resume_lookup = lambda r: 90000
        menu.recordings, menu.recording, menu.tab = [dvr], 0, MAIN.index("Recordings")
        menu.key("ok")
        self.assertEqual(menu.prompt_options, ["resume", "start", "forget", "delete"])
        menu.key("down")
        self.assertEqual(menu.key("ok"), "play")
        self.assertTrue(menu.play_from_start)

    def test_live_keys(self):
        menu = Menu([])
        menu.channels = [Channel(2, "ABC TV", 226500000, 0x201, "11", False)]
        menu.channel, menu.watching = 1, True
        self.assertEqual(menu.key("play"), "pause")
        self.assertEqual(menu.key("ok"), "osd")  # no recorder: OK only shows the banner
        menu.series = True
        self.assertEqual(menu.key("ok"), "osd")  # no guide for this channel: still the banner
        self.assertIsNone(menu.information)
        self.assertEqual(menu.key("record"), "record_live")
        menu.timeshifted = True
        for key in ("back", "home", "ok", "play", "up"):
            self.assertIsNone(menu.key(key))
        menu.osd = False
        self.assertEqual(len(desktop(menu, (), Status(1, 1000, 1, 1)).commands), 1)  # clear
        menu.behind_ms = 42000
        texts = desktop(menu, (), Status(1, 0, 1, 2)).texts()  # paused banner
        self.assertIn("Paused", texts)
        self.assertIn("00:42 behind live", texts)

    def test_recording_now_first(self):
        now = Recording(Path("/r/a.ts"), "Live one", growing=True)
        rows = group_library([Recording(Path("/r/b.ts"), "B")], [], [now])
        self.assertIsInstance(rows[0], Folder)
        self.assertEqual((rows[0].title, rows[0].items), (RECORDING_NOW, (now,)))


class RecordFromLiveTest(unittest.TestCase):
    def test_now_event_and_dialog(self):
        panels = PvrPanels(Backend(), Fail, names=())
        self.addCleanup(panels.close)
        programme, message = panels.now_event("abc tv")
        self.assertEqual((programme.title, programme.event_id, message), ("News", 77, ""))
        self.assertEqual(panels.now_event("Nine")[1], "This channel is not in the recorder yet")
        menu = Menu([])
        menu.watching, menu.series = True, True
        self.assertTrue(panels.lookup_now("ABC TV"))
        panels.now_result.result(timeout=5)
        self.assertTrue(panels.update(menu))
        self.assertEqual(menu.information.event_id, 77)
        self.assertIn("Record", desktop(menu).texts())  # the dialog draws over live TV
        self.assertEqual(menu.key("ok"), "schedule")


class PayloadTest(unittest.TestCase):
    def test_mkindex_is_pinned(self):
        source = (ROOT / "tools/build_usb_payload.py").read_text()
        self.assertIn("089cc01598e5d8e147fab01bfe4b000384858e30203a39a61337281e5a496e88", source)
        init = (ROOT / "vendor-userspace/usb/init.sh.in").read_text()
        self.assertIn('cp "$s/mkindex" "$t/tmp/mkindex"', init)
        self.assertIn('[ ! -e "$st/network-off" ]', init)
        self.assertLess(init.index("step clock"), init.index("step hdd"))


if __name__ == "__main__":
    unittest.main()
