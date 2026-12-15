import hashlib
import json
import urllib.request
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tools"), str(ROOT / "vendor-userspace/desktop")]
from pvr import update  # noqa: E402
import update_server  # noqa: E402
from desktop_update import Updater  # noqa: E402

KEY = bytes(range(32))


def payload(folder, version, extra=b""):
    folder.mkdir(parents=True)
    files = {"stage1.sh": b"#!/bin/bash\n" + extra, "init.sh": b"init\n", "usb-id.txt": b"JOSHBOX_USB_V1\n",
             "f00.txt": b"boot\n", "fetch-ram.tar.gz": b"ram" * 1000}
    for name, data in files.items():
        (folder / name).write_bytes(data)
    (folder / "SHA256SUMS").write_text("".join(f"{hashlib.sha256(d).hexdigest()}  {n}\n"
                                               for n, d in sorted(files.items())))
    (folder / "version.txt").write_text(version + "\n")


class UpdateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, self.tmp)
        self.served = self.tmp / "served"
        payload(self.served, "v2", b"new")
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), update_server.handler(self.served, KEY))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.stick = self.tmp / "stick"
        payload(self.stick / "joshbox", "v1")
        self.state = self.stick / "joshbox-state"
        self.state.mkdir()
        (self.state / "devmode").write_text("test")  # exercise the dev path (local test server)
        self.configure(KEY)

    def configure(self, key):
        url = f"http://127.0.0.1:{self.server.server_address[1]}/"
        (self.state / "update.json").write_text(json.dumps({"url": url, "key": key.hex()}))

    def test_non_dev_box_is_pinned_to_github(self):
        # Without the developer-mode marker the url override is ignored and the source is the
        # project's GitHub releases; a device on the network cannot repoint it.
        (self.state / "devmode").unlink()
        base, key, label = update.load_config(self.state)
        self.assertEqual(base, update.DEFAULT_SOURCE)
        self.assertEqual(label, "GitHub " + update.RELEASE_REPO)
        # With the marker, the local url is honoured again.
        (self.state / "devmode").write_text("test")
        self.assertEqual(update.load_config(self.state)[0].rstrip("/") + "/",
                         f"http://127.0.0.1:{self.server.server_address[1]}/")

    def test_check_then_install_swaps_the_payload(self):
        self.assertEqual(update.run(self.stick, self.state, False)["state"], "available")
        self.assertEqual(update.current_version(self.stick), "v1")
        status = update.locked_run(self.stick, self.state, True, self.tmp / "hdd/updates")
        self.assertEqual(status["state"], "ready", status)
        self.assertEqual(update.current_version(self.stick), "v2")
        self.assertEqual((self.stick / "joshbox/stage1.sh").read_bytes(), b"#!/bin/bash\nnew")
        self.assertEqual((self.stick / "joshbox.old/version.txt").read_text(), "v1\n")
        self.assertFalse((self.stick / "joshbox.new").exists())
        self.assertTrue((self.state / "update.json").exists())  # state is untouched
        self.assertEqual(update.run(self.stick, self.state, False)["state"], "current")

    def test_installed_but_not_restarted_says_restart_then_all_up_to_date(self):
        update.locked_run(self.stick, self.state, True, self.tmp / "hdd/updates")
        status = update.run(self.stick, self.state, False, running="v1")
        self.assertEqual((status["state"], status["message"]), ("ready", "Update to version v2: restart JoshBox"))
        served = []
        status = update.run(self.stick, self.state, True, running="v1",
                            opener=lambda request, **k: served.append(request.full_url) or urllib.request.urlopen(request, **k))
        self.assertEqual(status["state"], "ready")
        self.assertTrue(all("manifest" in url for url in served), served)  # nothing downloaded again
        status = update.run(self.stick, self.state, False, running="v2")
        self.assertEqual((status["state"], status["message"]), ("current", "All up to date"))

    def test_downloads_to_the_hdd_first_and_accepts_a_signature_file(self):
        update_server_manifest = update_server.manifest(self.served)
        import hmac as h
        sig = h.new(KEY, update_server_manifest, "sha256").hexdigest()
        version, files = update.check_manifest(update_server_manifest, sig, KEY)
        status = update.locked_run(self.stick, self.state, True, self.tmp / "hdd/updates")
        self.assertEqual(status["state"], "ready")
        self.assertTrue((self.tmp / "hdd/updates/v2/stage1.sh").is_file())
        base = f"http://127.0.0.1:{self.server.server_address[1]}/"
        data, header = update.fetch(base + "manifest.json", 1 << 16)
        self.assertEqual(update.fetch(base + "manifest.json.sig", 256)[0].decode(), header)

    def test_first_updater_layout_still_served(self):
        base = f"http://127.0.0.1:{self.server.server_address[1]}/"
        self.assertEqual(update.fetch(base + "files/init.sh", 100)[0], b"init\n")
        with self.assertRaises(OSError):
            update.fetch(base + "files/../SHA256SUMS", 100)

    def test_wrong_key_changes_nothing(self):
        self.configure(bytes(32))
        status = update.locked_run(self.stick, self.state, True, self.tmp / "hdd/updates")
        self.assertEqual(status["state"], "error")
        self.assertIn("wrong key", status["message"])
        self.assertIn("signature", status["detail"])
        self.assertEqual(update.current_version(self.stick), "v1")
        self.assertFalse((self.stick / "joshbox.old").exists())

    def test_bad_payload_changes_nothing(self):
        (self.served / "SHA256SUMS").write_text("0" * 64 + "  stage1.sh\n")
        status = update.locked_run(self.stick, self.state, True, self.tmp / "hdd/updates")
        self.assertEqual(status["state"], "error")
        self.assertEqual(update.current_version(self.stick), "v1")
        self.assertFalse((self.stick / "joshbox.new").exists())

    def test_boot_loader_files_are_refused(self):
        body = json.dumps({"version": "v3", "files": {
            n: {"sha256": "0" * 64, "bytes": 1} for n in sorted(update.REQUIRED | {"config.bin"})}}).encode()
        with self.assertRaises(update.UpdateError):
            update.check_manifest(body, __import__("hmac").new(KEY, body, "sha256").hexdigest(), KEY)
        (self.served / "config.bin").write_bytes(b"x")
        self.assertNotIn("config.bin", json.loads(update_server.manifest(self.served))["files"])

    def test_interrupted_install_is_put_back(self):
        (self.stick / "joshbox").rename(self.stick / "joshbox.old")
        update.run(self.stick, self.state, False)
        self.assertEqual(update.current_version(self.stick), "v1")

    def test_off_without_config(self):
        (self.state / "update.json").unlink()
        self.assertEqual(update.run(self.stick, self.state, False)["state"], "off")


class UpdaterTest(unittest.TestCase):
    def test_label_after_the_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            stick, state = Path(tmp) / "stick", Path(tmp) / "state"
            (stick / "joshbox").mkdir(parents=True)
            state.mkdir()
            (state / "update.json").write_text("{}")
            (state / "update-status.json").write_text(json.dumps(
                {"state": "ready", "available": "v2", "message": "Update to version v2: restart JoshBox"}))
            updater = Updater(state, "update.py", stick=stick)
            updater.running_version = lambda: "v1"
            self.assertEqual(updater.label(), "Update to version v2: restart JoshBox")
            updater.running_version = lambda: "v2"
            self.assertEqual(updater.label(), "All up to date")

    def test_checks_only_when_idle_and_owner_installs(self):
        with tempfile.TemporaryDirectory() as tmp:
            stick = Path(tmp) / "stick"
            state = Path(tmp) / "hdd/state"
            (stick / "joshbox").mkdir(parents=True)
            state.mkdir(parents=True)
            now, runs = [0.0], []

            class Process:
                def __init__(self, argv, **kw):
                    runs.append(argv[3])
                    self.argv, self.code = argv, None

                def poll(self):
                    return self.code

            updater = Updater(state, "update.py", stick=stick, download=Path(tmp) / "hdd/updates",
                              clock=lambda: now[0], popen=Process)
            self.assertFalse(updater.enabled())
            (state / "update.json").write_text("{}")
            self.assertFalse(updater.tick(idle=False))
            self.assertEqual(runs, [])  # busy: no check
            updater.tick(idle=True)
            self.assertEqual(runs, ["check"])
            self.assertIn("--download", updater.process.argv)
            self.assertFalse(updater.start("check"))  # one at a time
            updater.process.code = 0
            (state / "update-status.json").write_text(json.dumps({"state": "available", "message": "Update available: v2"}))
            self.assertTrue(updater.tick(idle=True))
            self.assertIsNone(updater.process)  # nothing left running
            updater.tick(idle=True)
            self.assertEqual(runs, ["check"])  # not again for 6 hours
            now[0] = 6 * 3600
            updater.tick(idle=True)
            self.assertEqual(runs, ["check", "check"])
            updater.process.code = 0
            updater.tick()
            self.assertEqual(updater.label(), "Update available: v2")
            updater.choose()
            self.assertEqual(runs[-1], "install")


class ControlTest(unittest.TestCase):
    def setUp(self):
        from desktop_update import Control
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, self.tmp)
        self.state = self.tmp / "state"
        self.state.mkdir()
        (self.tmp / "joshbox").mkdir()
        (self.state / "update.json").write_text(json.dumps({"url": "http://pi:8765/", "key": KEY.hex()}))
        (self.state / "devmode").write_text("test")  # most Control tests use the unlocked path
        (self.state / "recorder.json").write_text(json.dumps({"recording": [], "next": None}))
        self.started, self.restarts = [], []
        test = self

        class FakeUpdater(Updater):
            def start(self, action):
                test.started.append(action)
                return True

        self.updater = FakeUpdater(self.state, "update.py", stick=self.tmp)
        self.control = Control(self.updater, self.state,
                               restarter=lambda state, why: self.restarts.append(why), clock=lambda: 1000.0)

    def signed(self, action, nonce="n1", when=1000.0, key=KEY):
        import hmac
        body = json.dumps({"action": action, "time": when, "nonce": nonce}).encode()
        return body, hmac.new(key, body, "sha256").hexdigest()

    def test_signed_api_allows_only_the_listed_actions(self):
        status, answer = self.control.api(*self.signed("install"))
        self.assertEqual((status, answer["ok"]), (200, True))
        self.assertEqual(self.started, ["install"])
        self.assertEqual(self.control.api(*self.signed("install"))[0], 403)  # replayed nonce
        self.assertEqual(self.control.api(*self.signed("check", "n2", when=0.0))[0], 403)  # stale
        self.assertEqual(self.control.api(*self.signed("check", "n3", key=bytes(32)))[0], 403)  # wrong key
        self.assertEqual(self.control.api(*self.signed("shell", "n4"))[0], 400)
        self.assertEqual(self.control.api(*self.signed("status", "n5"))[0], 200)

    def test_restart_waits_for_recordings(self):
        (self.state / "recorder.json").write_text(json.dumps({"recording": ["News"], "next": None}))
        status, answer = self.control.api(*self.signed("restart"))
        self.assertEqual(status, 409)
        self.assertIn("recording", answer["message"])
        from desktop_update import restart
        calls = []
        ok, message = restart(self.state, "test", runner=lambda argv: calls.append(argv), log=lambda *a, **k: None)
        self.assertFalse(ok)
        self.assertEqual(calls, [])  # never reached reboot
        (self.state / "recorder.json").write_text(json.dumps({"recording": [], "next": None}))
        ok, _ = restart(self.state, "test", runner=lambda argv: calls.append(argv), log=lambda *a, **k: None)
        self.assertTrue(ok)
        script = calls[0][2]
        self.assertEqual(calls[0][:2], ["sh", "-c"])
        # Services stop and disks are released before the reboot; nothing else is touched.
        self.assertEqual(calls[0][3:], ["joshbox-restart", ""])  # no supervisor above a test
        self.assertNotIn("pkill", script)  # a name pattern matched the script itself
        self.assertLess(script.index('kill -TERM "$1"'), script.index("umount"))
        self.assertLess(script.index("umount"), script.index("reboot"))
        self.assertNotRegex(script, r"\b(mkfs\S*|dd|rm|flash\S*|nvram|blockdev)\b")
        self.assertTrue((self.state / "restart.log").read_text().endswith("test\n"))

    def test_browser_needs_the_page_token(self):
        self.assertEqual(self.control.browser("check", b"token=wrong")[0], 403)
        self.assertEqual(self.control.browser("check", f"token={self.control.token}".encode())[0], 200)
        self.assertEqual(self.started, ["check"])
        body = f"token={self.control.token}&url=http%3A%2F%2F192.168.1.50%3A8765%2F".encode()
        self.assertEqual(self.control.browser("source", body)[0], 200)
        saved = json.loads((self.state / "update.json").read_text())
        self.assertEqual((saved["url"], saved["key"]), ("http://192.168.1.50:8765/", KEY.hex()))
        bad = f"token={self.control.token}&url=file%3A%2F%2F%2Fetc".encode()
        self.assertEqual(self.control.browser("source", bad)[0], 409)
        self.assertIn("Restart JoshBox", self.control.page())

    def test_browser_is_locked_without_developer_mode(self):
        (self.state / "devmode").unlink()
        token = f"token={self.control.token}".encode()
        for action in ("check", "install", "restart", "source"):
            status, message = self.control.browser(action, token)
            self.assertEqual(status, 403, action)
            self.assertIn("Developer mode is off", message)
        self.assertEqual(self.started, [])  # nothing was started
        self.assertEqual(self.restarts, [])  # nothing was restarted
        page = self.control.page()
        self.assertNotIn("Restart JoshBox", page)  # no action buttons
        self.assertNotIn("Set update source", page)
        self.assertIn("Developer mode is off", page)

    def test_turn_off_developer_mode_button_reaches_the_box(self):
        # The page's "Turn off developer mode" button posts to /control/devmode; the share
        # server must route it to Control.browser (which itself requires developer mode).
        import http.client
        import share_server
        server = ThreadingHTTPServer(("127.0.0.1", 0), share_server.handler(None, control=self.control))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def post(path, body):
            connection = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
            connection.request("POST", path, body, {"Content-Type": "application/x-www-form-urlencoded"})
            response = connection.getresponse()
            data = response.read()
            connection.close()
            return response.status, data

        self.assertIn('action="/control/devmode"', self.control.page())
        token = f"token={self.control.token}"
        self.assertEqual(post("/control/devmode", "token=wrong")[0], 403)
        self.assertTrue((self.state / "devmode").is_file())
        status, page = post("/control/devmode", token)
        self.assertEqual(status, 200)
        self.assertIn(b"Developer mode turned off", page)
        self.assertFalse((self.state / "devmode").exists())
        # Once off, the browser can neither use nor re-enable it.
        self.assertEqual(post("/control/devmode", token)[0], 403)
        self.assertFalse((self.state / "devmode").exists())
        self.assertEqual(post("/control/shell", token)[0], 404)

    def test_signed_api_still_works_without_developer_mode(self):
        # The key-signed API (tools/deploy.py) is strong auth, so it is not gated by dev mode.
        (self.state / "devmode").unlink()
        status, answer = self.control.api(*self.signed("check"))
        self.assertEqual((status, answer["ok"]), (200, True))
        self.assertEqual(self.started, ["check"])
        self.assertEqual(answer["source"], "GitHub " + update.RELEASE_REPO)


class SupervisorPidTest(unittest.TestCase):
    def test_walks_up_to_supervise(self):
        from desktop_update import supervisor_pid
        with tempfile.TemporaryDirectory() as tmp:
            proc = Path(tmp)
            for pid, parent, command in ((40, 30, b"python3\0-I\0native.py\0"),
                                         (30, 1, b"python3\0-I\0supervise.py\0--desktop\0native\0"),
                                         (50, 40, b"sh\0")):
                (proc / str(pid)).mkdir()
                (proc / str(pid) / "stat").write_text(f"{pid} (x y) S {parent} 1 1")
                (proc / str(pid) / "cmdline").write_bytes(command)
            self.assertEqual(supervisor_pid(40, proc), 30)
            self.assertEqual(supervisor_pid(50, proc), 30)
            self.assertIsNone(supervisor_pid(30, proc))  # its parent is init


class StateFolderTest(unittest.TestCase):
    def test_hdd_then_stick_then_ram(self):
        from pvr.settings import state_directory
        with tempfile.TemporaryDirectory() as tmp:
            hdd, usb, ram = Path(tmp) / "hdd", Path(tmp) / "usb", Path(tmp) / "ram"
            self.assertEqual(state_directory(hdd, usb, ram), ram)
            usb.mkdir()
            self.assertEqual(state_directory(hdd, usb, ram), usb)
            hdd.mkdir()
            self.assertEqual(state_directory(hdd, usb, ram), hdd)


class PlainMessageTest(unittest.TestCase):
    def test_messages(self):
        import urllib.error
        self.assertEqual(update.plain_error(urllib.error.URLError("refused")), "Couldn't connect to the update service")
        self.assertEqual(update.plain_error(ConnectionRefusedError()), "Couldn't connect to the update service")
        self.assertEqual(update.plain_error(update.UpdateError("manifest is incomplete")), "Couldn't check for updates")


if __name__ == "__main__":
    unittest.main()
