import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs

from pvr.tvheadend import BackendError, Tvheadend


native = runpy.run_path(str(Path(__file__).resolve().parents[1] /
                            "vendor-userspace/desktop/native.py"))
from desktop_media import Recording, discover_recordings
from desktop_playback import Playback, Status
from desktop_services import PvrPanels, rejection
from desktop_font import ellipsize, width as text_width
from desktop_ui import BODY, Frame


def ts_packet(size=188, offset=0):
    return b"\0" * offset + b"\x47" + b"\0" * (size - offset - 1)


def collection(count):
    return [Recording(Path(f"/tmp/{n}.ts"), f"Programme {n}") for n in range(count)]


class NativeDesktopTest(unittest.TestCase):
    def setUp(self):
        self.menu = native["Menu"](collection(9))
        self.desktop = native["desktop"]

    def test_navigation_and_return(self):
        self.assertIsNone(self.menu.key("left"))
        for key in ("right", "right", "right", "ok"):
            self.assertEqual(self.menu.key(key), "draw")
        for row, change in ((0, None), (1, "down")):
            if change:
                self.assertEqual(self.menu.key(change), "draw")
            self.assertEqual(self.menu.key("ok"), "play")
            self.assertEqual(self.menu.recording, row)
            self.assertTrue(self.desktop(self.menu).encode().startswith(
                b"C 0 0 1280 720 00000000\n"))
            self.assertEqual(self.menu.key("ok"), "osd")
            self.menu.osd = False
            self.assertEqual(self.desktop(self.menu).encode(), b"C 0 0 1280 720 00000000\nP\n")
            self.assertEqual(self.menu.key("down"), "osd")
            self.assertTrue(self.menu.osd)
            self.assertEqual(self.menu.key("back"), "stop")
            self.assertEqual(self.menu.recording, row)
        self.assertEqual(self.menu.key("back"), "draw")
        self.assertIsNone(self.menu.recording)
        self.assertEqual(self.menu.tab, 3)
        self.assertEqual(self.menu.key("back"), "draw")
        self.assertEqual(self.menu.tab, 0)

    def test_scroll_highlight_and_natural_end(self):
        self.menu.tab = 3
        self.menu.key("ok")
        for _ in range(30):
            self.menu.key("down")
        self.assertEqual(self.menu.recording, 8)
        self.assertEqual(self.menu.key("ok"), "play")
        self.menu.finish("Recording finished")
        self.assertEqual(self.menu.recording, 8)
        self.assertFalse(self.menu.playing)
        self.assertEqual(self.menu.notice, "Recording finished")

    def test_unavailable_library_has_dismissible_error(self):
        menu = native["Menu"]([])
        menu.tab = 3
        self.assertEqual(menu.key("ok"), "draw")
        self.assertTrue(menu.error)
        self.assertIsNone(menu.key("right"))
        self.assertEqual(menu.key("back"), "draw")
        self.assertFalse(menu.error)

    def test_frames_fit_surface(self):
        for tab in range(len(native["MAIN"])):
            self.menu.tab = tab
            rows = self.desktop(self.menu, ["A" * 1000]).encode().decode().splitlines()
            self.assertEqual(rows.pop(), "P")
            for row in rows:
                command, *fields = row.split(" ")
                self.assertIn(command, ("R", "C", "O", "G", "H", "T", "K"))
                self.assertLess(len(row.encode()), 1024)  # surface.c line limit
                if command == "T":
                    x, y, font = map(int, fields[:3])
                    self.assertTrue(0 <= x < 1280 and 0 <= y < 720 and 0 <= font <= 8)
                    continue
                if command == "K" and not fields:
                    continue
                x, y, width, height = map(int, fields[:4])
                self.assertTrue(0 <= x < x + width <= 1280, row)
                self.assertTrue(0 <= y < y + height <= 720, row)

    def test_text_is_measured_and_cut(self):
        cut = ellipsize("A very long programme title " * 10, BODY, 300)
        self.assertTrue(cut.endswith("…"))
        self.assertLessEqual(text_width(cut, BODY), 300)
        frame = Frame(0)
        frame.text(100, 100, "Okay shows the channel’s programmes\x07", BODY, width=2000)
        self.assertEqual(frame.texts(), ["Okay shows the channel’s programmes"])
        frame.text(500, 50, "Right", align="right")
        self.assertIn(b"T ", frame.encode())

    def test_recording_failures_explain_what_to_do(self):
        messages = {rejection(BackendError(text)) for text in (
            "Tvheadend did not confirm a recording", "Tvheadend response unavailable or invalid",
            "Tvheadend returned HTTP 400")}
        self.assertEqual(len(messages), 3)
        for message in messages:
            self.assertNotIn("Tvheadend", message)
            self.assertNotIn("rejected", message)
            # A toast is one line at most 620 px wide (desktop_ui.toast_layer).
            self.assertLessEqual(text_width(message, BODY) + 64, 620, message)

    def test_local_backend_projection_and_programme_dialog(self):
        schedules = []
        job_requests = []

        class Fixture(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path.startswith("/api/channel/grid?"):
                    self.send_error(503)
                    return
                if self.path.startswith("/api/dvr/entry/grid_upcoming?"):
                    self.reply({"entries": []})
                    return
                if self.path.startswith("/api/dvr/entry/grid?"):
                    job_requests.append(self.path)
                    self.reply({"entries": [
                        {"disp_title": "Upcoming", "status": "Scheduled", "start": 1},
                        {"disp_title": "Good recording", "status": "Completed OK", "start": 2},
                        {"disp_title": "Losing timer", "status": "File missing", "start": 3},
                    ]})
                    return
                if not self.path.startswith("/api/epg/events/grid?"):
                    self.send_error(404)
                    return
                self.reply({"entries": [
                    {"title": "A programme", "start": 1, "channelName": "Test",
                     "description": "Programme details", "eventId": 127}
                ]})

            def do_POST(self):
                if self.path != "/api/dvr/entry/create_by_event":
                    self.send_error(404)
                    return
                body = self.rfile.read(int(self.headers["Content-Length"]))
                fields = parse_qs(body.decode(), keep_blank_values=True)
                # Mirror Tvheadend api_dvr.c api_dvr_entry_create_from_single(): without
                # both config_uuid and event_id the request fails with EINVAL (HTTP 400).
                if "config_uuid" not in fields or "event_id" not in fields:
                    self.send_error(400)
                    return
                schedules.append(body)
                self.reply({"uuid": "c" * 32})

            def reply(self, data):
                body = json.dumps(data).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
            worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
            worker.start()
            self.menu.tab = 2
            backend = Tvheadend(f"http://127.0.0.1:{server.server_port}")
            panels = PvrPanels(backend, BackendError)
            try:
                for future in panels.futures.values():
                    future.result(timeout=2)
                self.assertTrue(panels.update(self.menu))
                self.assertIn("unavailable", self.menu.service_status["Live TV"])
                self.assertEqual(self.menu.key("ok"), "draw")
                self.assertEqual(self.menu.key("ok"), "draw")
                self.assertEqual(self.menu.information.description, "Programme details")
                self.assertEqual([a for a, _ in self.menu.info_options()], ["schedule", "close"])
                self.assertEqual(self.menu.key("down"), "draw")
                self.assertEqual(self.menu.key("ok"), "draw")  # Close
                self.assertIsNone(self.menu.information)
                self.assertFalse(schedules)
                self.assertEqual(self.menu.key("ok"), "draw")
                self.assertEqual(self.menu.key("ok"), "schedule")
                self.assertTrue(panels.schedule(self.menu.information.event_id))
                self.assertFalse(panels.schedule(self.menu.information.event_id))
                panels.schedule_result.result(timeout=2)
                self.assertTrue(panels.update(self.menu))
                self.assertEqual(self.menu.notice, "Recording request accepted")
                self.assertEqual(len(schedules), 1)
                self.assertEqual(parse_qs(schedules[0].decode(), keep_blank_values=True),
                                 {"event_id": ["127"], "config_uuid": [""]})
                panels.futures["DVR Jobs"].result(timeout=2)
                panels.update(self.menu)
                self.assertEqual(len(job_requests), 2)
            finally:
                panels.close()
                server.shutdown()
                worker.join(timeout=2)

        # A normal OK still opens local media. The jobs list is a distinct option.
        self.menu.information = None
        self.menu.programme = None
        self.assertEqual(self.menu.key("right"), "draw")
        self.assertEqual(self.menu.section, "Recordings")
        self.assertEqual(self.menu.key("ok"), "draw")
        self.assertEqual(self.menu.recording, 0)
        self.assertEqual(self.menu.key("back"), "draw")
        self.assertIsNone(self.menu.recording)
        self.assertEqual(self.menu.key("down"), "draw")
        self.assertEqual(self.menu.key("ok"), "draw")
        jobs = self.menu.programmes["DVR Jobs"]
        self.assertEqual([job.description for job in jobs],
                         ["Scheduled", "Completed OK", "File missing"])
        self.assertTrue(all(job.event_id is None for job in jobs))
        self.assertEqual(self.menu.key("down"), "draw")
        self.assertEqual(self.menu.key("down"), "draw")
        self.assertEqual(self.menu.key("ok"), "draw")
        self.assertEqual(self.menu.information.description, "File missing")


class SettingsRowsTest(unittest.TestCase):
    """Settings keeps everyday items at the top and moves one-time setup to Advanced."""
    EVERYDAY = ["What's new", "Software update", "Network address", "Report a problem", "Restart JoshBox",
                "Advanced"]
    ONE_TIME = ["Learn remote buttons", "TV guide region", "Switch the TV off and on with JoshBox",
                "Test HDMI-CEC", "Recording light", "Test the front lights", "Share recordings on the network",
                "Update source"]

    def rows(self, advanced, share=True, updates=True):
        remote = type("Remote", (), {"learned": {"ok": 1}})()
        updater = type("Updater", (), {"enabled": lambda self: updates, "label": lambda self: "All up to date"})()
        with tempfile.TemporaryDirectory() as state, \
                patch.dict(native["settings_rows"].__globals__, network_address=lambda: None):
            return native["settings_rows"](state, remote, share, updater, advanced)

    def test_split(self):
        top, advanced = self.rows(False), self.rows(True)
        self.assertEqual([label for label, _ in top], self.EVERYDAY)
        self.assertEqual([label for label, _ in advanced], self.ONE_TIME)
        self.assertEqual(top[-1][0], native["ADVANCED"])  # Advanced is at the bottom
        self.assertIn("/report", dict(top)["Report a problem"])

    def test_optional_rows(self):
        self.assertNotIn("Software update", dict(self.rows(False, updates=False)))
        advanced = dict(self.rows(True, share=False, updates=False))
        self.assertNotIn("Share recordings on the network", advanced)
        self.assertNotIn("Update source", advanced)

    def test_every_setting_still_has_its_action(self):
        source = (Path(__file__).resolve().parents[1] / "vendor-userspace/desktop/native.py").read_text()
        for label in self.ONE_TIME + self.EVERYDAY:
            if label in ("Network address", "Advanced"):
                continue  # information only / opened by desktop_ui
            self.assertIn(f'label == "{label}"', source.replace("\\'", "'"), label)


class MediaTest(unittest.TestCase):
    def test_discovery_metadata_index_and_links(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "media"
            root.mkdir()
            playable = root / "film.ts"
            playable.write_bytes(ts_packet() * 3)
            playable.with_suffix(".nav").write_bytes(b"nav")
            playable.with_suffix(".ts.json").write_text(json.dumps({
                "title": "Evening news", "duration_ms": 39000, "channel": "Test",
                "index_verified": True,
            }))
            (root / "alias.ts").symlink_to(playable.name)
            (root / "recording-menu-2.ts").write_bytes(ts_packet() * 3)
            outside = root.parent / "outside.ts"
            outside.write_bytes(ts_packet() * 3)
            (root / "escape.ts").symlink_to(outside)
            os.mkfifo(root / "pipe.ts")
            self.assertEqual(discover_recordings(root), [Recording(
                playable, "Evening news", 39000, "Test", playable.with_suffix(".nav"))])

    def test_verify_valid_and_invalid_streams(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            media = root / "test.m2ts"
            media.write_bytes(ts_packet(192, 4) * 3)
            entry = Recording(media, "Test")
            self.assertEqual(entry.verify(root), media)
            media.write_bytes(b"invalid")
            with self.assertRaisesRegex(ValueError, "TS packet"):
                entry.verify(root)
            media.unlink()
            with self.assertRaisesRegex(ValueError, "unavailable"):
                entry.verify(root)

    def test_invalid_metadata_degrades_to_filename(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / "Test_file.ts"
            path.write_bytes(ts_packet() * 3)
            sidecar = path.with_suffix(".ts.json")
            sidecar.write_text('{"duration_ms": true, "title": []}')
            self.assertEqual(discover_recordings(root), [Recording(path, "Test file")])
            sidecar.write_text(" " * 20000)
            self.assertEqual(discover_recordings(root), [Recording(path, "Test file")])

    def test_exported_mpg_has_ts_validation_and_unverified_index_is_ignored(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / "exported.mpg"
            path.write_bytes(ts_packet() * 3)
            path.with_suffix(".nav").write_bytes(b"stock format not verified")
            recording, = discover_recordings(root)
            self.assertIsNone(recording.index)
            self.assertEqual(recording.verify(root), path)


class Process:
    def __init__(self, hung=False):
        self.returncode = None
        self.terminated = self.killed = False
        self.hung = hung

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        if not self.hung:
            self.returncode = -15

    def wait(self, timeout=None):
        if self.returncode is None:
            raise subprocess.TimeoutExpired("fake-player", timeout)
        return self.returncode

    def kill(self):
        self.killed = True
        self.returncode = -9


class PlaybackTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        media_root = self.root / "tmp"
        media_root.mkdir()
        self.media = media_root / "programme.ts"
        self.media.write_bytes(ts_packet() * 3)
        self.calls = []
        self.now = 10.0
        self.hung = False

        def spawn(command, **kwargs):
            if self.hung == "error":
                raise OSError("fake spawn failure")
            child = Process(self.hung)
            self.calls.append((child, command, kwargs))
            return child

        self.player = Playback(self.root, media_root, ["test-player"], spawn=spawn,
                               clock=lambda: self.now)
        self.addCleanup(self.player.stop)

    def status(self, pos, rate=1000, data=12):
        self.player.status_path.write_text(f"POS={pos} RATE={rate} BYTES={data} TICK=1\n")

    def test_stock_pat_uses_shim_only_when_needed(self):
        sample = Path(__file__).resolve().parents[1] / "private/overnight-dev/stock-pvr-sample.ts"
        if not sample.exists():
            self.skipTest("local stock sample")
        stock = self.media.with_name("record1.mpg")
        stock.write_bytes(sample.read_bytes())
        with patch.dict(os.environ, {"LD_PRELOAD": "/evil.so"}):
            self.assertTrue(self.player.start(Recording(stock, "Stock")))
            env = self.calls[-1][2]["env"]
            self.assertNotIn("LD_PRELOAD", env)  # shim not staged: no preload at all
            self.player.stop()
            (self.root / "tmp/fetch-pat.so").write_bytes(b"x")
            self.assertTrue(self.player.start(Recording(stock, "Stock")))
            env = self.calls[-1][2]["env"]
            self.assertEqual((env["LD_PRELOAD"], env["FETCH_PAT_FILE"], env["FETCH_PMT_PID"]),
                             ("/tmp/fetch-pat.so", "/tmp/record1.mpg", str(0x101)))
            self.player.stop()
            self.assertTrue(self.player.start(Recording(self.media, "Plain")))
            self.assertNotIn("LD_PRELOAD", self.calls[-1][2]["env"])

    def test_repeated_activation_then_end_returns_without_replay(self):
        with patch.dict(os.environ, {"PLAYER_FINISH_AT_END": "1",
                                     "PLAYER_START_MS": "7000", "PLAYER_DURATION_MS": "7000"}):
            entry = Recording(self.media, "Programme")
            self.assertTrue(self.player.start(entry))
            self.assertFalse(self.player.start(entry))
        child, command, kwargs = self.calls[0]
        self.assertEqual(command, ["test-player", "/tmp/programme.ts"])
        self.assertFalse(any(key in kwargs["env"] for key in
                             ("PLAYER_FINISH_AT_END", "PLAYER_START_MS", "PLAYER_DURATION_MS")))
        self.status(9600, rate=0)
        self.now += 1
        self.assertEqual(self.player.poll().kind, "data")
        self.assertEqual(self.player.status, Status(9600, 0, 12))
        self.status(9700)
        self.assertIsNone(self.player.poll())
        self.assertEqual(self.player.status, Status(9700, 1000, 12))
        child.returncode = 0
        self.now += 20
        self.assertEqual(self.player.poll().kind, "ended")
        self.assertIsNone(self.player.poll())
        self.assertEqual(len(self.calls), 1)

    def test_stop_and_indexed_resume(self):
        index = self.media.with_suffix(".nav")
        index.write_bytes(b"index")
        entry = Recording(self.media, "Programme", 40000, index=index)
        self.player.start(entry)
        self.status(12000)
        self.player.stop()
        self.assertTrue(self.calls[0][0].terminated)
        self.player.start(entry)
        child, command, kwargs = self.calls[1]
        self.assertEqual(command[-1], "/tmp/programme.nav")
        self.assertEqual(kwargs["env"]["PLAYER_START_MS"], "12000")
        self.assertEqual(kwargs["env"]["PLAYER_DURATION_MS"], "40000")
        child.returncode = 0
        self.player.poll()
        self.player.start(entry)
        self.assertNotIn("PLAYER_START_MS", self.calls[-1][2]["env"])

    def test_missing_invalid_spawn_error_and_player_failure(self):
        with self.assertRaisesRegex(ValueError, "unavailable"):
            self.player.start(Recording(self.root / "absent.ts", "Missing"))
        self.media.write_bytes(b"invalid")
        with self.assertRaisesRegex(ValueError, "TS packet"):
            self.player.start(Recording(self.media, "Invalid"))
        self.assertFalse(self.calls)
        self.media.write_bytes(ts_packet() * 3)
        self.hung = "error"
        with self.assertRaises(OSError):
            self.player.start(Recording(self.media, "Can't start"))
        self.assertIsNone(self.player.process)
        self.hung = False
        self.player.start(Recording(self.media, "Fails"))
        self.calls[-1][0].returncode = 4
        self.assertEqual(self.player.poll().kind, "failed")
        self.assertIsNone(self.player.process)

    def test_hung_startup_ignores_stale_status_and_escalates_stop(self):
        self.hung = True
        self.status(122000)
        self.player.start(Recording(self.media, "Hung"))
        self.assertFalse(self.player.status_path.exists())
        self.now += 9
        self.assertEqual(self.player.poll().kind, "timeout")
        self.assertTrue(self.calls[0][0].killed)
        self.assertIsNone(self.player.process)

    def test_real_child_reports_data_and_is_reaped_on_end(self):
        status = self.player.status_path
        program = ("from pathlib import Path\nimport sys, time\n"
                   "Path(sys.argv[1]).write_text('POS=80 RATE=1000 BYTES=188')\n"
                   "time.sleep(0.4)\n")
        player = Playback(self.root, self.media.parent,
                          [sys.executable, "-c", program, str(status)])
        self.addCleanup(player.stop)
        self.assertTrue(player.start(Recording(self.media, "Child process")))
        child = player.process
        events = []
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline and player.process is not None:
            event = player.poll()
            if event is not None:
                events.append(event.kind)
            time.sleep(0.01)
        self.assertEqual(events, ["data", "ended"])
        self.assertEqual(child.returncode, 0)
        self.assertIsNone(player.process)
