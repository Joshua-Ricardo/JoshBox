"""Guide grid, text, Continue watching, joshbox.local and the recording light."""
from pathlib import Path
import struct
import unittest.mock
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "vendor-userspace/desktop"), str(ROOT)]
from desktop_font import BODY, clean, ellipsize, width, wrap  # noqa: E402
from desktop_guide import SLOT, WINDOW, Guide, GuideChannel, GuideCursor, GuideEvent  # noqa: E402
from desktop_media import Recording  # noqa: E402
from desktop_ui import CONTINUE, MAIN, Folder, Menu, desktop  # noqa: E402
import share_server  # noqa: E402

NOW = 1_800_000_000 - 1_800_000_000 % SLOT + 600  # ten minutes into a half hour


def guide():
    a, b = "a" * 32, "b" * 32
    return Guide((GuideChannel(a, "Seven", 7), GuideChannel(b, "Nine", 9)), {
        a: [GuideEvent(NOW - 1200, NOW + 600, "News", 1),
            GuideEvent(NOW + 600, NOW + 2400, "Quiz", 2, "scheduled", "c" * 32),
            GuideEvent(NOW + 7200, NOW + 9000, "Movie", 3)],
        b: [GuideEvent(NOW - 600, NOW + 3000, "Footy", 4)],
    }, (NOW - 3600, NOW + 4 * 3600))


class GuideCursorTest(unittest.TestCase):
    def test_moves_between_programmes_and_gaps(self):
        cursor = GuideCursor(guide(), NOW)
        self.assertEqual(cursor.event.title, "News")
        self.assertTrue(cursor.move("right", NOW))
        self.assertEqual(cursor.event.title, "Quiz")
        self.assertTrue(cursor.move("right", NOW))
        self.assertIsNone(cursor.event)  # a gap: "No information"
        self.assertEqual(cursor.gap(), (NOW + 2400, NOW + 7200))  # one cell up to Movie
        cursor.move("right", NOW)
        self.assertEqual(cursor.event.title, "Movie")
        self.assertTrue(cursor.start <= cursor.time < cursor.start + WINDOW)  # scrolled into view
        cursor.move("left", NOW)
        self.assertIsNone(cursor.event)  # back into the gap
        cursor.move("left", NOW)
        self.assertEqual(cursor.event.title, "Quiz")
        cursor.move("left", NOW)
        cursor.move("left", NOW)  # never before now
        self.assertEqual(cursor.event.title, "News")

    def test_rows_keep_the_time_and_scroll(self):
        cursor = GuideCursor(guide(), NOW)
        cursor.move("right", NOW)  # Quiz, 7:10 onwards
        cursor.move("down", NOW)
        self.assertEqual((cursor.row, cursor.event.title), (1, "Footy"))
        self.assertFalse(cursor.move("down", NOW))  # last row
        cursor.move("later", NOW)
        self.assertGreater(cursor.start, NOW)
        cursor.move("now", NOW)
        self.assertEqual(cursor.start, NOW - 600)

    def test_guide_page_draws_selection_and_marks(self):
        menu = Menu([])
        menu.guide, menu.tab, menu.series = guide(), MAIN.index("TV Guide"), True
        self.assertEqual(menu.key("ok"), "guide_load")
        menu.cursor = GuideCursor(menu.guide, NOW)
        texts = desktop(menu).texts()
        self.assertIn("Seven", texts)
        self.assertIn("Footy", texts)
        menu.cursor.move("right", NOW)
        item = menu.guide_programme()
        self.assertEqual((item.title, item.dvr_state, item.dvr_uuid), ("Quiz", "scheduled", "c" * 32))
        menu.open_information(item, record=True)
        self.assertEqual(menu.info_options()[menu.info_choice][0], "cancel_recording")


class TextTest(unittest.TestCase):
    def test_typography_survives_and_unknown_characters_fall_back(self):
        self.assertEqual(clean("Okay shows the channel’s programmes"), "Okay shows the channel’s programmes")
        self.assertEqual(clean("Ｆｕｌｌ\u0007 ŵidth"), "Full width")
        self.assertNotIn("?", clean("Café – “quoted” … ★"))

    def test_ellipsis_and_wrap_fit(self):
        long = "The quick brown fox jumps over the lazy dog " * 6
        self.assertLessEqual(width(ellipsize(long, BODY, 400), BODY), 400)
        lines = wrap(long, BODY, 500, 2)
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[-1].endswith("…"))
        self.assertTrue(all(width(line, BODY) <= 500 for line in lines))


class ContinueWatchingTest(unittest.TestCase):
    def test_remove_from_continue_watching(self):
        movie = Recording(Path("/r/movie.ts"), "Movie", 7200000, index=Path("/r/movie.nav"))
        menu = Menu([movie])
        menu.resume_lookup = lambda r: 600000
        menu.tab = MAIN.index("Recordings")
        menu.recordings, menu.recording = [Folder(CONTINUE, (movie,))], 0
        menu.key("ok")  # open the folder
        self.assertEqual(menu.key("yellow"), "draw")
        self.assertEqual(menu.prompt_options[menu.resume_prompt[1]], "forget")
        self.assertIn("Remove from Continue watching", desktop(menu).texts())
        self.assertEqual(menu.key("ok"), "forget")


class MdnsTest(unittest.TestCase):
    def query(self, name, qtype=1, ident=7):
        return (struct.pack(">HHHHHH", ident, 0, 1, 0, 0, 0) + share_server.encode_name(name)
                + struct.pack(">HH", qtype, 0x8001))

    def test_answers_joshbox_local_only(self):
        ident, record, question = share_server.mdns_answer(self.query("JOSHBOX.local"), "192.168.1.40")
        self.assertEqual(ident, 7)
        self.assertTrue(record.endswith(bytes([192, 168, 1, 40])))
        reply = share_server.Responder.message(ident, record, question)
        self.assertEqual(struct.unpack_from(">HHHH", reply), (7, 0x8400, 1, 1))
        self.assertIsNone(share_server.mdns_answer(self.query("printer.local"), "192.168.1.40"))
        self.assertIsNone(share_server.mdns_answer(self.query("joshbox.local", qtype=28), "192.168.1.40"))
        self.assertIsNone(share_server.mdns_answer(b"\0" * 5, "192.168.1.40"))
        looped = struct.pack(">HHHHHH", 1, 0, 1, 0, 0, 0) + b"\xc0\x0c"  # pointer to itself
        self.assertIsNone(share_server.mdns_answer(looped, "192.168.1.40"))


class RecordLightTest(unittest.TestCase):
    def test_choices_drive_the_right_lights(self):
        import runpy
        from unittest.mock import patch
        from pvr import settings
        native = runpy.run_path(str(ROOT / "vendor-userspace/desktop/native.py"))
        with tempfile.TemporaryDirectory() as tmp:
            calls = []
            led = native["record_light"](tmp, network_up=lambda: True)
            with patch.dict(led.__globals__, {"manager_get": lambda path, timeout=6: calls.append(path)}):
                led("on")
                led("off")
                settings.save(tmp, record_light="power")
                led("on")
            self.assertEqual(calls, ["/led/recording/on", "/led/internet/alert",
                                     "/led/recording/off", "/led/internet/on",
                                     "/led/power/standby"])


if __name__ == "__main__":
    unittest.main()


class TvPowerTest(unittest.TestCase):
    def test_cec_helper_runs_in_the_background_and_logs(self):
        import io
        import runpy
        from contextlib import redirect_stdout
        native = runpy.run_path(str(ROOT / "vendor-userspace/desktop/native.py"))
        out = io.StringIO()
        with redirect_stdout(out):
            native["tv_power"](True, "3000", 3, "3", command=[sys.executable, "-c",
                               "import sys; print('CEC_STANDBY rc=0', *sys.argv[1:])"]).join(10)
            native["tv_power"](False, command=["/nonexistent/jb-cec"]).join(10)
        self.assertIn("NATIVE_CEC standby 3000/3/3/a rc=0 CEC_STANDBY rc=0 standby 3000 3 3 a", out.getvalue())
        self.assertIn("NATIVE_CEC_ERROR FileNotFoundError", out.getvalue())


class DiagnosticsTest(unittest.TestCase):
    def test_logs_and_status_over_http(self):
        import json
        import threading
        import urllib.error
        import urllib.request
        from http.server import ThreadingHTTPServer
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "hdd/previous").mkdir(parents=True)
            (tmp / "hdd/memory.log").write_text("mem\n")
            (tmp / "hdd/previous/recorder.log").write_text("old boot\n")
            (tmp / "secret.txt").write_text("no")
            live = tmp / "native-desktop.log"
            live.write_text("x" * 5000 + "NATIVE_DESKTOP_READY\n")
            (tmp / "state").mkdir()
            (tmp / "state/xmltv.json").write_text('{"mapped": 23}')
            diagnostics = share_server.Diagnostics(tmp / "hdd", [live], tmp / "state", ("127.0.0.1", 9))
            share = type("Share", (), {"enabled": lambda self: False})()  # sharing off: logs still work
            server = ThreadingHTTPServer(("127.0.0.1", 0), share_server.handler(share, diagnostics))
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.shutdown)
            base = f"http://127.0.0.1:{server.server_port}"

            def get(path):
                with urllib.request.urlopen(base + path, timeout=5) as reply:
                    return reply.read().decode()
            index = get("/logs/")
            self.assertIn("native-desktop.log", index)
            self.assertIn("previous/recorder.log", index)
            self.assertTrue(get("/logs/native-desktop.log").endswith("NATIVE_DESKTOP_READY\n"))
            self.assertEqual(len(get("/logs/native-desktop.log?bytes=1024")), 1024)
            self.assertEqual(get("/logs/previous/recorder.log"), "old boot\n")
            status = json.loads(get("/status.json"))
            self.assertEqual((status["xmltv"]["mapped"], status["tuners"]), (23, None))
            for bad in ("/logs/..%2Fsecret.txt", "/logs/../secret.txt", "/logs/previous/../../secret.txt"):
                with self.assertRaises(urllib.error.HTTPError):
                    get(bad)
            with self.assertRaises(urllib.error.HTTPError):
                get("/")  # recordings still follow the sharing switch


class StockDeleteTest(unittest.TestCase):
    def test_deletes_only_one_original_recording_and_its_sidecars(self):
        from desktop_stock import delete_stock, is_stock
        with tempfile.TemporaryDirectory() as tmp:
            hdd = Path(tmp) / "hdd"
            pvr = hdd / "PVR"
            pvr.mkdir(parents=True)
            for name in ("record7.mpg", "record7.mda", "record7.nav", "record8.mpg", "record8.nav"):
                (pvr / name).write_bytes(b"x")
            (hdd / "sql_backup_recordings.txt").write_text("catalogue")
            outside = Path(tmp) / "record9.mpg"
            outside.write_bytes(b"x")
            (pvr / "record10.mpg").symlink_to(outside)
            self.assertTrue(is_stock(pvr / "record7.mpg", hdd))
            for bad in (outside, pvr / "record10.mpg", pvr / "record7.nav", hdd / "sql_backup_recordings.txt",
                        pvr / "../PVR/../sql_backup_recordings.txt"):
                self.assertFalse(is_stock(bad, hdd), bad)
                self.assertEqual(delete_stock(bad, hdd), 0)
            self.assertEqual(delete_stock(pvr / "record7.mpg", hdd), 3)
            self.assertEqual(sorted(p.name for p in pvr.iterdir()), ["record10.mpg", "record8.mpg", "record8.nav"])
            self.assertTrue(outside.exists())
            self.assertEqual((hdd / "sql_backup_recordings.txt").read_text(), "catalogue")
            self.assertEqual(delete_stock(pvr / "record7.mpg", hdd), 0)  # already gone


class LastChannelBufferTest(unittest.TestCase):
    def setUp(self):
        from desktop_live import Channel, LiveTV
        from desktop_timeshift import PauseBuffer
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.sessions = []
        sessions = self.sessions

        class Session:
            def __init__(self, channel, buffer=None, endpoint="live"):
                self.channel, self.buffer, self.endpoint = channel, buffer, endpoint
                self.state, self.closed = "playing", False
                sessions.append(self)

            def close(self):
                self.closed = True

        class Child:
            def poll(self):
                return None

        class Follow:
            def follow(self, ts, nav):
                return Child()

        self.slots = ["idle", "idle", "idle", "streaming"]
        self.recording = [False]
        buffers = lambda: PauseBuffer(Path(self.tmp.name), keep_seconds=60, keep_bytes=1 << 20,
                                      max_bytes=1 << 22, step=1 << 16, log=lambda *a, **k: None)
        self.live = LiveTV(self.tmp.name, session=Session, buffers=buffers, indexer=Follow(),
                           status=lambda: {"slots": [{"state": s} for s in self.slots]})
        self.live.background_ok = lambda: not self.recording[0]
        import desktop_index
        patcher = unittest.mock.patch.object(desktop_index, "stop_group", lambda child: None)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.seven, self.nine = Channel(7, "Seven", 177_500_000, 1), Channel(9, "Nine", 191_625_000, 2)

    def test_going_back_adopts_the_last_channels_buffer(self):
        live = self.live
        live.watch(self.seven)
        seven_buffer = live.buffer
        seven_buffer.write(b"\x47" * 188)
        live.watch(self.nine)
        self.assertEqual(live.previous.channel, self.seven)
        self.assertEqual(live.previous.session.endpoint, "stream")  # tuners 1-3, not the live tuner
        self.assertIs(live.previous.buffer, seven_buffer)
        self.assertNotEqual(live.buffer.ts, seven_buffer.ts)  # live.ts and live2.ts
        nine_buffer = live.buffer
        live.watch(self.seven)  # back: Seven's buffer, with what played meanwhile
        self.assertIs(live.buffer, seven_buffer)
        self.assertTrue(live.previous.session.endpoint == "stream" and live.previous.buffer is nine_buffer)
        self.assertTrue(seven_buffer.ts.exists())
        live.stop()
        self.assertIsNone(live.previous)
        self.assertFalse(seven_buffer.ts.exists() or nine_buffer.ts.exists())

    def test_recordings_always_come_first(self):
        live = self.live
        self.recording[0] = True  # a recording is running or starts within 10 minutes
        live.watch(self.seven)
        live.watch(self.nine)
        self.assertIsNone(live.previous)  # no background tuner taken
        self.assertEqual([s.endpoint for s in self.sessions], ["live", "live"])
        self.recording[0] = False
        live.watch(self.seven)
        self.assertIsNotNone(live.previous)
        # Requesting a recording hands the tuner back at once.
        self.assertTrue(live.release_background("recording requested"))
        self.assertIsNone(live.previous)
        live.watch(self.nine)
        # Overlapping recordings take tuners: the buffer only starts with two spare and
        # leaves as soon as none is.
        self.slots = ["streaming", "idle", "streaming", "streaming"]
        live.watch(self.seven)
        self.assertIsNone(live.previous)
        self.slots = ["idle", "idle", "streaming", "streaming"]
        live.watch(self.nine)
        self.assertIsNotNone(live.previous)
        self.slots = ["streaming", "streaming", "streaming", "streaming"]
        self.assertTrue(live.maintain(now=10_000))
        self.assertIsNone(live.previous)

    def test_recording_soon_reads_the_recorder_summary(self):
        import json
        import runpy
        native = runpy.run_path(str(ROOT / "vendor-userspace/desktop/native.py"))
        soon = native["recording_soon"]
        state = Path(self.tmp.name)
        self.assertTrue(soon(state, now=1000))  # no summary yet: leave tuners alone
        (state / "recorder.json").write_text(json.dumps({"recording": [], "next": {"start": 1300}}))
        self.assertTrue(soon(state, now=1000))
        self.assertFalse(soon(state, now=0))
        (state / "recorder.json").write_text(json.dumps({"recording": ["News"], "next": None}))
        self.assertTrue(soon(state, now=0))


class CecTestWizardTest(unittest.TestCase):
    def run_keys(self, keys):
        from desktop_cec import CecTest
        from pvr import settings as owner_settings
        tmp = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, tmp)
        sent = []

        def send(mode, physical, device, logical, done, method):
            sent.append((mode, physical, device, logical, method))
            done(["CEC_STANDBY rc=0"])
        test = CecTest(tmp, send)
        for key in keys:
            test.key(key)
            self.assertEqual(len(test.card()), 4)
        return test, sent, owner_settings.load(tmp)

    def test_tries_ways_then_inputs_and_saves(self):
        test, sent, saved = self.run_keys(["ok", "right", "ok", "ok", "right", "right", "ok"])
        self.assertEqual(sent, [("standby", "1000", 4, "4", "a"), ("standby", "1000", 4, "4", "p"),
                                ("on", "1000", 4, "4", "p"), ("on", "2000", 4, "4", "p"),
                                ("on", "3000", 4, "4", "p")])
        self.assertEqual((saved["cec_method"], saved["cec_physical"]), ("p", "3000"))
        self.assertIn("HDMI 3", test.result)
        test.key("ok")
        self.assertTrue(test.done)

    def test_no_way_switches_off_but_inputs_are_still_tried(self):
        test, sent, saved = self.run_keys(["ok"] + ["right"] * 4 + ["ok", "ok"])
        self.assertEqual([s[4] for s in sent if s[0] == "standby"], ["a", "p", "f", "a"])
        self.assertNotIn("b", [s[4] for s in sent])  # never broadcast (the Sonos reacts)
        self.assertEqual(sent[-1], ("on", "1000", 4, "4", "a"))
        self.assertEqual((saved["cec_method"], saved["cec_physical"]), ("a", "1000"))
        self.assertIn("switching it off did not", test.result)

    def test_back_after_off_works_keeps_the_way(self):
        test, sent, saved = self.run_keys(["ok", "right", "right", "ok", "back"])
        self.assertEqual((saved["cec_device"], saved["cec_method"]), (4, "f"))
        self.assertIn("off works", test.result)


class DeleteRecordingFileTest(unittest.TestCase):
    def test_deletes_uploads_inside_the_recordings_folder_only(self):
        import contextlib, io, runpy
        native = runpy.run_path(str(ROOT / "vendor-userspace/desktop/native.py"))
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, tmp)
        inside = lambda p: Path(p).resolve().is_relative_to(tmp / "rec")
        (tmp / "rec/Uploads").mkdir(parents=True)
        video, other = tmp / "rec/Uploads/Trip.ts", tmp / "elsewhere.ts"
        for f in (video, video.with_name("Trip.ts.json"), other):
            f.write_text("x")
        row = lambda p, growing=False: type("R", (), {"path": str(p), "growing": growing})()
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(native["delete_recording_file"](row(video, growing=True), inside))
            self.assertFalse(native["delete_recording_file"](row(other), inside))
            self.assertTrue(native["delete_recording_file"](row(video), inside))
        self.assertEqual(sorted(p.name for p in tmp.rglob("*") if p.is_file()), ["elsewhere.ts"])


class FolderDeleteTest(unittest.TestCase):
    def test_red_on_a_folder_asks_with_counts_then_deletes(self):
        from desktop_media import Recording
        from desktop_ui import CONTINUE, Folder, MAIN, Menu, desktop
        news = [Recording(Path(f"/r/News {n}.ts"), f"News {n}") for n in range(3)]
        stock = Recording(Path("/hdd/PVR/record7.mpg"), "News old")
        live = Recording(Path("/r/News now.ts"), "News now", growing=True)
        menu = Menu(news)
        menu.can_delete = lambda r: True
        folder = Folder("News", tuple(news + [stock, live]))
        menu.tab = MAIN.index("Recordings")
        menu.key("ok")
        menu.recordings, menu.recording = [Folder(CONTINUE, tuple(news)), folder], 0
        menu.key("red")
        self.assertIsNone(menu.folder_delete)  # not for Continue watching
        menu.recording = 1
        self.assertEqual(menu.key("red"), "draw")
        _, rows = menu.folder_delete
        self.assertNotIn(live, rows)  # still recording: kept
        self.assertIn(stock, rows)
        desktop(menu)  # draws the count confirmation
        self.assertEqual(menu.key("back"), "draw")
        self.assertIsNone(menu.folder_delete)
        menu.key("red")
        self.assertEqual(menu.key("ok"), "delete_folder")


class DevModeShortcut(unittest.TestCase):
    """OK five times on the System tab is the hidden developer-mode toggle."""

    def menu(self):
        menu = Menu()
        menu.tab = MAIN.index("System")
        self.assertEqual(menu.section, "System")
        return menu

    def test_five_oks_return_devmode(self):
        menu = self.menu()
        for _ in range(4):
            self.assertEqual(menu.key("ok"), "draw")
        self.assertEqual(menu.key("ok"), "devmode")

    def test_any_other_key_resets_the_run(self):
        menu = self.menu()
        for _ in range(4):
            menu.key("ok")
        menu.key("down")  # interrupts the run
        self.assertEqual(menu.key("ok"), "draw")   # count restarted, not "devmode"

    def test_only_on_the_system_tab(self):
        menu = Menu()
        menu.tab = MAIN.index("Home")
        self.assertNotEqual(menu.key("ok"), "devmode")
