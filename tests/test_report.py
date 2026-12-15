"""Report a problem (desktop_report.py): the scrubber, the bounded report, the GitHub link,
the TV card and the read-only /report page on the share server."""
import http.client
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
import urllib.parse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "vendor-userspace/desktop"))
import desktop_report  # noqa: E402
from desktop_report import scrub  # noqa: E402
import share_server  # noqa: E402

# Personal data that must never survive scrub(), each inside a realistic log line.
PERSONAL = {
    "192.168.1.40": "SHARE client 192.168.1.40:51234 connected",
    "10.0.0.7": "update source unreachable at 10.0.0.7",
    "172.20.3.4": "route via 172.20.3.4 failed",
    "fe80::1c2b:3cff:fe4d:5e6f": "mdns from fe80::1c2b:3cff:fe4d:5e6f%eth0 failed",
    "2001:db8:85a3::8a2e:370:7334": "connect [2001:db8:85a3::8a2e:370:7334]:443 timed out",
    "00:1A:2b:3C:4d:5E": "eth0 hwaddr 00:1A:2b:3C:4d:5E link up",
    "a4-83-e7-11-22-33": "dhcp client a4-83-e7-11-22-33 lease",
    "Smith Family WiFi": "wlan0: Trying to associate (SSID='Smith Family WiFi' freq=2437 MHz)",
    "Telstra1234": "wpa_supplicant: ssid=Telstra1234 psk=hunter2 failed",
    "hunter2": "wpa_supplicant: ssid=Telstra1234 psk=hunter2 failed",
    "josh-laptop": "reply sent to josh-laptop.local error",
    "mynas": "mount of mynas.lan failed",
    "joe@example.com": "notify joe@example.com failed",
    "Joshs-iPhone": "client Joshs-iPhone timed out",
    "The Late Movie": 'dvr: "The Late Movie" on "Seven" recording failed: no free adapter',
    "Seven": 'dvr: "The Late Movie" on "Seven" recording failed: no free adapter',
    "Bluey Camping": "FileNotFoundError: [Errno 2] No such file or directory: "
                     "'/tmp/fetch-tuner/media/hdd/JoshBox/recordings/Bluey/Bluey Camping.ts'",
    "Gardening Australia": "NATIVE_FILE_DELETE Gardening Australia 2026-12-01.ts",
    "Hard Quiz": "RECORDER error title=Hard Quiz channel=ABC TV start=1",
    "ABC TV": "RECORDER error title=Hard Quiz channel=ABC TV start=1",
    "Movie Night": "upload failed: Movie Night.mkv",
    "SN1234567890AB": "board serial: SN1234567890AB",
    "4526de991fdbac3f51eebba68ec6cd2a": "dvr: entry 4526de991fdbac3f51eebba68ec6cd2a failed",
    "123e4567-e89b-12d3-a456-426614174000": "device uuid 123e4567-e89b-12d3-a456-426614174000",
    "http://192.168.1.10:8000/joshbox/": "UPDATE state=error url http://192.168.1.10:8000/joshbox/ failed",
    "api.github.com": "connect to api.github.com timed out",
    "/home/pi": "open /home/pi/notes/todo.txt failed",
    "Secret Show": "error opening \"/media/usb/Secret Show/part 1.mpg\"",
    "abcdef0123": "Authorization: abcdef0123",
    "0412345678901": "caller 0412345678901 rejected",
}


class ScrubTest(unittest.TestCase):
    def test_removes_every_kind_of_personal_data(self):
        for secret, line in PERSONAL.items():
            with self.subTest(secret=secret):
                cleaned = scrub(line)
                self.assertNotIn(secret.lower(), cleaned.lower(), cleaned)

    def test_scrubs_a_whole_log_at_once(self):
        log = "\n".join(PERSONAL.values())
        cleaned = scrub(log)
        self.assertEqual(len(cleaned.splitlines()), len(PERSONAL))
        for secret in PERSONAL:
            self.assertNotIn(secret.lower(), cleaned.lower())

    def test_keeps_what_helps_to_find_a_fault(self):
        kept = [
            "NATIVE_CEC_ERROR TimeoutExpired",
            '  File "/tmp/joshbox/desktop_ui.py", line 532, in key',
            "KeyError: 'start'",
            "2026-12-10 10:04:53.179 [  ERROR] http: bind 127.0.0.1:9981 failed",
            "share exited 1",
            "JoshBox version 1.2.3 at 10:04:53",
            "/tmp/fetch-tuner/media/hdd unmounted",
            "RECORDER_PASS mode=hdd free=227043 errors=1",
            "OSError: [Errno 28] No space left on device",
            "listening on [::1]:80 and 0.0.0.0:80",
        ]
        for line in kept:
            with self.subTest(line=line):
                self.assertEqual(scrub(line), line)

    def test_keeps_the_box_name_only(self):
        self.assertEqual(scrub("MDNS_READY joshbox.local"), "MDNS_READY joshbox.local")
        self.assertEqual(scrub("MDNS_READY bobs-box.local", "bobs-box"), "MDNS_READY bobs-box.local")
        self.assertNotIn("bobs-box", scrub("MDNS_READY bobs-box.local", "joshbox"))

    def test_code_paths_keep_only_the_file_name(self):
        self.assertEqual(scrub('  File "/home/someone/joshbox/pvr/update.py", line 3, in run'),
                         '  File ".../update.py", line 3, in run')
        self.assertEqual(scrub("open /mnt/fl-state/joshbox-state/logs/boot.log"),
                         "open /mnt/fl-state/joshbox-state/logs/boot.log")

    def test_quoted_text_is_hidden_unless_it_looks_like_code(self):
        self.assertEqual(scrub('subscribing to "My Kitchen Rules"'), 'subscribing to "<text>"')
        self.assertEqual(scrub("KeyError: 'disp_title'"), "KeyError: 'disp_title'")
        self.assertEqual(scrub("bad value b'Seinfeld'"), "bad value b'<text>'")

    def test_bounds_lines_and_control_characters(self):
        cleaned = scrub("x" * 5000 + "\x1b[31m")
        self.assertLessEqual(len(cleaned), desktop_report.LINE_MAX)
        self.assertNotIn("\x1b", scrub("a\x1b[31mb"))

    def test_scrub_is_idempotent(self):
        once = scrub("\n".join(PERSONAL.values()))
        self.assertEqual(scrub(once), once)


TRACE = """NATIVE_DESKTOP ready
Traceback (most recent call last):
  File "/tmp/joshbox/native.py", line 700, in run
    label = rows[menu.setting][0]
            ~~~~^^^^^^^^^^^^^^
  File "/tmp/joshbox/native.py", line 10, in open_it
    open('/tmp/fetch-tuner/media/hdd/JoshBox/recordings/Bluey/Bluey Camping.ts')
FileNotFoundError: [Errno 2] No such file or directory: '/tmp/fetch-tuner/media/hdd/JoshBox/recordings/Bluey/Bluey Camping.ts'
LIVE_DECODE_ERROR OSError
LIVE_DECODE_ERROR OSError
client 192.168.1.40 failed
"""


class ReportTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.state, self.logs = root / "state", root / "logs"
        (self.logs / "previous").mkdir(parents=True)
        self.state.mkdir()
        (self.logs / "native-desktop.log").write_text(TRACE)
        (self.logs / "desktop.log").write_text("share started\nshare exited 1\nshare started\n"
                                               "share exited 1\nrecorder exited -9\n")
        (self.logs / "tvheadend.log").write_text(
            '2026-12-10 10:04:53.179 [  ERROR] dvr: "Seinfeld" on "Seven": recording failed\n'
            '2026-12-10 10:04:54.000 [   INFO] dvr: Entry 4526de991fdbac3f51eebba68ec6cd2a for "Seinfeld"\n'
            "2026-12-10 10:04:55.000 [WARNING] tbl-eit: EIT configuration file missing\n")
        (self.logs / "memory.log").write_text("MemTotal error=none\n" * 10)
        (self.logs / "previous/share.log").write_text(
            'Traceback (most recent call last):\n  File "/x/share_server.py", line 1, in m\n'
            "    boom()\nRuntimeError: boom at 10.1.2.3\n")
        (self.state / "recorder.json").write_text(json.dumps({
            "mode": "hdd", "recording": ["Seinfeld"], "next": {"title": "Bluey", "start": 1000 + 7200},
            "errors": ["3 channels waiting for the Tvheadend mux scan"], "clock_ok": True,
            "channels": 30, "updated": 940, "missed": [{"title": "Bluey"}]}))
        (self.state / "update-status.json").write_text(json.dumps({
            "state": "error", "message": "Update failed, nothing changed",
            "detail": "<urlopen error host 192.168.1.5 unreachable>", "checked": 400}))
        (self.state / "scan.json").write_text(json.dumps({"finished": 100, "results": [
            {"label": "6", "locked": True, "services": [{"name": "ABC TV"}, {"name": "ABC Kids"}]},
            {"label": "7", "locked": False, "error": "OSError: lock HTTP 500"}]}))
        (self.state / "devmode").write_text("x")

    def facts(self, **kwargs):
        return desktop_report.collect(self.state, (), self.logs, "joshbox", "1.4.0", "4 tuners, 1 busy",
                                      hdd=self.tmp.name, now=1000, uptime=4000, **kwargs)

    def test_collects_the_state_and_the_problems(self):
        facts = self.facts()
        self.assertEqual(facts["uptime"], "1 h 6 min")
        self.assertEqual(facts["restarts"], {"share": 2, "recorder": 1})
        self.assertEqual(facts["failed_recordings"], 1)
        self.assertEqual(facts["missed"], 1)
        self.assertEqual(facts["developer_mode"], "on")
        self.assertIn("next recording in 2 h 0 min", facts["recorder"])
        self.assertIn("1 of 2 frequencies locked, 2 services, 1 errors", facts["scan"])
        name, trace, count = facts["tracebacks"][0]
        self.assertEqual((name, count), ("native-desktop.log", 1))
        self.assertTrue(trace[-1].startswith("FileNotFoundError"))
        self.assertIn('File "/tmp/joshbox/native.py", line 700, in run', trace)
        self.assertNotIn("Bluey", "\n".join(trace))
        self.assertTrue(any("LIVE_DECODE_ERROR OSError  (x2)" in line for line in facts["problems"]))
        self.assertFalse(any("EIT" in line or "memory.log" in line for line in facts["problems"]))
        self.assertEqual(facts["previous"][0][1][-1], "RuntimeError: boom at <ip>")

    def test_report_text_is_scrubbed_and_bounded(self):
        report = desktop_report.text(self.facts())
        for secret in ("Seinfeld", "Bluey", "192.168", "10.1.2.3", "4526de99", "ABC TV", "Seven"):
            self.assertNotIn(secret, report)
        for wanted in ("Version: 1.4.0", "Service restarts: recorder x1, share x2", "Tuners: 4 tuners, 1 busy",
                       "Updates: Update failed, nothing changed [error]", "Recent errors:", "Before the last restart:"):
            self.assertIn(wanted, report)
        self.assertLessEqual(len(report.encode()), desktop_report.MAX_REPORT)

    def test_a_huge_log_still_gives_a_small_report(self):
        noisy = "".join(f"Traceback (most recent call last):\n  File \"/x/m{n}.py\", line {n}, in f\n"
                        f"    g()\nValueError{n}Error: bad {n}\nTHING_{n}_ERROR failed {'z' * 300}\n"
                        for n in range(3000))
        (self.logs / "native-desktop.log").write_text(noisy)
        report = desktop_report.text(self.facts())
        self.assertLessEqual(len(report.encode()), desktop_report.MAX_REPORT)
        self.assertLessEqual(len(desktop_report.text(self.facts(), limit=800).encode()), 800)

    def test_missing_state_and_logs(self):
        facts = desktop_report.collect(None, (), None, now=0, uptime=None, hdd="/nonexistent/hdd")
        report = desktop_report.text(facts)
        self.assertIn("Recorder: not running", report)
        self.assertIn("hard drive not found", report)
        self.assertIn("Service restarts: none", report)

    def test_issue_link_is_prefilled_and_fits(self):
        report = desktop_report.text(self.facts())
        url = desktop_report.issue_url(report, "1.4.0")
        self.assertTrue(url.startswith("https://github.com/Joshua-Ricardo/JoshBox/issues/new?"))
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        self.assertEqual(query["labels"], ["bug"])
        self.assertEqual(query["title"], ["Problem report: JoshBox 1.4.0"])
        self.assertIn(report, query["body"][0])
        big = "\n".join(f"line {n} " + "é%&" * 30 for n in range(400))
        url = desktop_report.issue_url(big, "1.4.0")
        self.assertLessEqual(len(url), desktop_report.MAX_URL)
        body = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["body"][0]
        self.assertIn("shortened", body)
        self.assertIn("line 0 ", body)

    def test_tv_card(self):
        title, subtitle, rows, footer = desktop_report.card(self.facts())
        self.assertEqual(title, "Report a problem")
        self.assertLessEqual(len(rows), 10)  # fits the help card on a 720-line screen
        joined = " ".join(text for _, text in rows)
        self.assertIn("http://joshbox.local/report", joined)
        self.assertIn("Service restarts 3", joined)
        self.assertNotIn("Seinfeld", joined)
        from desktop_ui import Menu, desktop
        menu = Menu([])
        menu.help = desktop_report.card(self.facts())
        self.assertIn("Report a problem", desktop(menu).texts())

    def test_tuner_summary_without_a_manager(self):
        import socket
        with socket.socket() as unused:
            unused.bind(("127.0.0.1", 0))
            port = unused.getsockname()[1]
        self.assertIsNone(desktop_report.tuner_summary(("127.0.0.1", port), timeout=1))


class ReportPageTest(unittest.TestCase):
    def setUp(self):
        from http.server import ThreadingHTTPServer
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        (root / "logs").mkdir()
        (root / "state").mkdir()
        live = root / "native-desktop.log"
        live.write_text("NATIVE_X_ERROR <script>alert(1)</script> from 192.168.1.40\n")
        self.diagnostics = share_server.Diagnostics(root / "logs", [live], root / "state", ("127.0.0.1", 9))
        share = type("Share", (), {"enabled": lambda self: False})()  # sharing off: /report still works
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), share_server.handler(share, self.diagnostics))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        try:
            connection.request(method, path, headers={"Connection": "close", **(headers or {})})
            reply = connection.getresponse()
            return reply.status, dict(reply.getheaders()), reply.read().decode()
        finally:
            connection.close()

    def test_report_page(self):
        status, headers, page = self.request("GET", "/report", {"Host": "evil.example:80"})
        self.assertEqual(status, 200)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertIn("Copy report", page)
        self.assertIn("Open a GitHub issue", page)
        self.assertIn('href="https://github.com/Joshua-Ricardo/JoshBox/issues/new?title=', page)
        self.assertIn('rel="noopener noreferrer"', page)
        self.assertIn('aria-current="page">Report a problem', page)  # the shared web shell
        self.assertNotIn("<script>alert", page)
        self.assertNotIn("192.168.1.40", page)
        self.assertNotIn("evil.example", page)  # the Host header is never reflected
        self.assertIn("NATIVE_X_ERROR", page)

    def test_query_strings_are_ignored_and_head_works(self):
        self.assertEqual(self.request("GET", "/report?x=<b>")[0], 200)
        status, headers, body = self.request("HEAD", "/report")
        self.assertEqual((status, body), (200, ""))
        self.assertGreater(int(headers["Content-Length"]), 0)

    def test_read_only(self):
        for method in ("POST", "PUT"):
            self.assertNotEqual(self.request(method, "/report")[0], 200)

    def test_needs_diagnostics(self):
        from http.server import ThreadingHTTPServer
        server = ThreadingHTTPServer(("127.0.0.1", 0), share_server.handler(None))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
        connection.request("GET", "/report")
        self.assertEqual(connection.getresponse().status, 404)
        connection.close()

    def test_only_home_network_clients(self):
        for address, allowed in (("192.168.1.5", True), ("127.0.0.1", True), ("8.8.8.8", False),
                                 ("2001:4860::8888", False)):
            self.assertEqual(share_server.allowed_client(address), allowed)


if __name__ == "__main__":
    unittest.main()
