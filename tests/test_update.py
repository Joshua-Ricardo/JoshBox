import hashlib
import hmac
import json
import os
import urllib.error
import urllib.request
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest import mock
from http.server import ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tools"), str(ROOT / "vendor-userspace/desktop")]
from pvr import ed25519, update  # noqa: E402
import update_server  # noqa: E402
from desktop_update import Updater  # noqa: E402

KEY = bytes(range(32))  # legacy HMAC key (old boxes' update.json)
SEED = bytes(range(100, 132))  # test release key (Ed25519 seed)
PUBLIC = ed25519.public_key(SEED)
OTHER_SEED = bytes(range(200, 232))


def payload(folder, version, extra=b""):
    folder.mkdir(parents=True)
    files = {"stage1.sh": b"#!/bin/bash\n" + extra, "init.sh": b"init\n", "usb-id.txt": b"JOSHBOX_USB_V1\n",
             "f00.txt": b"boot\n", "fetch-ram.tar.gz": b"ram" * 1000}
    for name, data in files.items():
        (folder / name).write_bytes(data)
    (folder / "SHA256SUMS").write_text("".join(f"{hashlib.sha256(d).hexdigest()}  {n}\n"
                                               for n, d in sorted(files.items())))
    (folder / "version.txt").write_text(version + "\n")


def built_in(*keys):
    """Pretend the payload was built with these release keys."""
    return mock.patch.object(update, "RELEASE_PUBLIC_KEYS", tuple(k.hex() for k in keys))


class ServedUpdate(unittest.TestCase):
    """A stick with v1, a local server offering v2, and a box state folder."""
    served_version = "v2"
    installed_version = "v1"

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, self.tmp)
        self.served = self.tmp / "served"
        payload(self.served, self.served_version, b"new")
        self.serve(SEED, None)
        self.stick = self.tmp / "stick"
        payload(self.stick / "joshbox", self.installed_version)
        self.state = self.stick / "joshbox-state"
        self.state.mkdir()
        (self.state / "devmode").write_text("test")  # exercise the dev path (local test server)
        self.configure()
        patcher = built_in(PUBLIC)
        patcher.start()
        self.addCleanup(patcher.stop)

    def serve(self, seed, legacy, folder=None, release=False):
        if getattr(self, "server", None) is not None:
            self.server.shutdown()
            self.server.server_close()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), update_server.handler(
            folder or self.served, seed, legacy, release=release))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(lambda server=self.server: (server.shutdown(), server.server_close()))
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}/"

    def configure(self, **extra):
        (self.state / "update.json").write_text(json.dumps({"url": self.base, **extra}))

    def github(self):
        """An opener that sends the pinned GitHub URL to the local server instead."""
        def opener(request, **kwargs):
            url = request.full_url.replace(update.DEFAULT_SOURCE, self.base)
            return urllib.request.urlopen(urllib.request.Request(url, headers=dict(request.headers)), **kwargs)
        return opener


class UpdateTest(ServedUpdate):
    def test_non_dev_box_is_pinned_to_github_and_needs_no_update_json(self):
        # Without the developer-mode marker the url override, extra keys and the legacy HMAC
        # key are all ignored; the built-in release key is all it trusts.
        (self.state / "devmode").unlink()
        self.configure(key=KEY.hex(), public_key=ed25519.public_key(OTHER_SEED).hex())
        config = update.load_config(self.state)
        self.assertEqual(config["base"], update.DEFAULT_SOURCE)
        self.assertEqual(config["source"], "GitHub " + update.RELEASE_REPO)
        self.assertEqual((config["keys"], config["hmac"], config["dev"]), ([PUBLIC], None, False))
        (self.state / "update.json").unlink()
        self.assertEqual(update.load_config(self.state)["keys"], [PUBLIC])
        # With the marker, the local url is honoured again.
        (self.state / "devmode").write_text("test")
        self.configure()
        self.assertEqual(update.load_config(self.state)["base"], self.base)

    def test_a_build_without_a_release_key_has_updates_off(self):
        (self.state / "devmode").unlink()
        with built_in():
            self.assertIsNone(update.load_config(self.state))
            self.assertEqual(update.run(self.stick, self.state, False)["state"], "off")

    def test_developer_extras(self):
        other = ed25519.public_key(OTHER_SEED)
        self.configure(public_key=other.hex(), key=KEY.hex())
        config = update.load_config(self.state)
        self.assertEqual((config["keys"], config["hmac"]), ([PUBLIC, other], KEY))
        self.configure(public_key=[other.hex(), "zz", "00"], key="00ff")  # bad ones are skipped
        config = update.load_config(self.state)
        self.assertEqual((config["keys"], config["hmac"]), ([PUBLIC, other], None))
        (self.state / "update.json").write_text(json.dumps({"source": "github", "github": "someone/fork"}))
        self.assertEqual(update.load_config(self.state)["base"],
                         "https://github.com/someone/fork/releases/latest/download/")
        (self.state / "update.json").unlink()  # developer mode without a file: GitHub, built-in key
        self.assertEqual(update.load_config(self.state)["base"], update.DEFAULT_SOURCE)

    def test_check_then_install_swaps_the_payload(self):
        status = update.run(self.stick, self.state, False)
        self.assertEqual((status["state"], status["signed"]), ("available", "ed25519"))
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

    def test_signature_from_header_or_file(self):
        body, headers = update.fetch(self.base + "manifest.json", 1 << 16)
        signature = update.fetch(self.base + "manifest.json.ed25519", 512)[0].decode().strip()
        self.assertEqual(headers[update.ED25519_HEADER], signature)
        self.assertTrue(ed25519.verify(PUBLIC, body, bytes.fromhex(signature)))
        self.assertEqual(headers[update.HMAC_HEADER], "")  # no legacy key given to this server
        with self.assertRaises(urllib.error.HTTPError):
            update.fetch(self.base + "manifest.json.sig", 256)
        # Without the header (GitHub sends none) the detached file is used.
        def no_headers(request, **kwargs):
            reply = urllib.request.urlopen(request, **kwargs)
            del reply.headers[update.ED25519_HEADER]
            return reply
        self.assertEqual(update.manifest(self.base, update.load_config(self.state), no_headers)[2], "ed25519")
        status = update.locked_run(self.stick, self.state, True, self.tmp / "hdd/updates")
        self.assertEqual(status["state"], "ready")
        self.assertTrue((self.tmp / "hdd/updates/v2/stage1.sh").is_file())

    def test_first_updater_layout_still_served(self):
        self.assertEqual(update.fetch(self.base + "files/init.sh", 100)[0], b"init\n")
        with self.assertRaises(OSError):
            update.fetch(self.base + "files/../SHA256SUMS", 100)

    def test_wrong_key_changes_nothing(self):
        self.serve(OTHER_SEED, None)
        self.configure()
        status = update.locked_run(self.stick, self.state, True, self.tmp / "hdd/updates")
        self.assertEqual(status["state"], "error")
        self.assertIn("wrong key", status["message"])
        self.assertIn("signature", status["detail"])
        self.assertEqual(update.current_version(self.stick), "v1")
        self.assertFalse((self.stick / "joshbox.old").exists())

    def test_unsigned_changes_nothing(self):
        self.serve(None, None)
        self.configure()
        status = update.run(self.stick, self.state, True)
        self.assertEqual((status["state"], status["message"]), ("error", "The update service isn't trusted (wrong key)"))
        self.assertEqual(update.current_version(self.stick), "v1")

    def test_tampered_manifest_is_refused(self):
        def tamper(request, **kwargs):
            reply = urllib.request.urlopen(request, **kwargs)
            if request.full_url.endswith("manifest.json"):
                data = reply.read().replace(b'"v2"', b'"v9"')
                reply.read = lambda limit=-1, data=data: data
            return reply
        status = update.run(self.stick, self.state, True, opener=tamper)
        self.assertEqual(status["state"], "error")
        self.assertIn("signature", status["detail"])
        self.assertEqual(update.current_version(self.stick), "v1")

    def test_legacy_hmac_only_in_developer_mode(self):
        # Transition: the Pi's old shared key still works for a developer-mode box ...
        self.serve(None, KEY)
        self.configure(key=KEY.hex())
        status = update.locked_run(self.stick, self.state, True, self.tmp / "hdd/updates")
        self.assertEqual((status["state"], status["signed"]), ("ready", "hmac"))
        # ... the wrong legacy key does not ...
        self.configure(key=bytes(32).hex())
        self.assertEqual(update.run(self.stick, self.state, False)["state"], "error")
        # ... and a normal box never accepts HMAC, even with the key in its update.json.
        (self.state / "devmode").unlink()
        self.configure(key=KEY.hex())
        status = update.run(self.stick, self.state, False, opener=self.github())
        self.assertEqual((status["state"], status["message"]), ("error", "The update service isn't trusted (wrong key)"))

    def test_both_signatures_prefers_ed25519(self):
        self.serve(SEED, KEY)
        self.configure(key=KEY.hex())
        self.assertEqual(update.run(self.stick, self.state, False)["signed"], "ed25519")

    def test_bad_payload_changes_nothing(self):
        (self.served / "SHA256SUMS").write_text("0" * 64 + "  stage1.sh\n")
        status = update.locked_run(self.stick, self.state, True, self.tmp / "hdd/updates")
        self.assertEqual(status["state"], "error")
        self.assertEqual(update.current_version(self.stick), "v1")
        self.assertFalse((self.stick / "joshbox.new").exists())

    def test_version_txt_must_match_the_manifest(self):
        files = {n: {"sha256": "0" * 64, "bytes": 1} for n in update.REQUIRED}
        (self.served / "version.txt").write_text("v3\n")
        sums = (self.served / "SHA256SUMS").read_text()
        entries = {p.name: {"sha256": hashlib.sha256(p.read_bytes()).hexdigest(), "bytes": p.stat().st_size}
                   for p in self.served.iterdir()}
        self.assertTrue(files and sums)
        with self.assertRaises(update.UpdateError):
            update.verify(self.served, entries, "v2")
        update.verify(self.served, entries, "v3")

    def test_boot_loader_files_are_refused(self):
        for bad in ("config.bin", "manifest.json.ed25519", "x.sig"):
            body = json.dumps({"version": "v3", "files": {
                n: {"sha256": "0" * 64, "bytes": 1} for n in sorted(update.REQUIRED | {bad})}}).encode()
            with self.subTest(bad=bad), self.assertRaises(update.UpdateError):
                update.check_manifest(body)
        (self.served / "config.bin").write_bytes(b"x")
        self.assertNotIn("config.bin", json.loads(update_server.manifest(self.served))["files"])

    def test_interrupted_install_is_put_back(self):
        (self.stick / "joshbox").rename(self.stick / "joshbox.old")
        update.run(self.stick, self.state, False)
        self.assertEqual(update.current_version(self.stick), "v1")


class VersionTest(unittest.TestCase):
    def test_semver_order(self):
        ordered = ["0.1.0-rc.1", "0.1.0-rc.2", "0.1.0-rc.10", "0.1.0", "0.1.1", "0.2.0", "0.10.0", "1.0.0-alpha",
                   "1.0.0-alpha.1", "1.0.0-alpha.beta", "1.0.0-beta", "1.0.0", "v1.0.1"]
        keys = [update.release_version(v) for v in ordered]
        self.assertNotIn(None, keys)
        self.assertEqual(keys, sorted(keys))
        self.assertEqual(len(set(keys)), len(keys))

    def test_not_releases(self):
        for text in ("", "v2", "1.0", "2026-12-15 10:00 abc123+", "1.0.0-", "01.0.0", "1.0.0+build",
                     "1.0.0-rc..1", "1.0.0 ", "1.0.0\n1.0.1"):
            if text == "1.0.0 ":  # surrounding space is tolerated (read from a file)
                self.assertIsNotNone(update.release_version(text))
                continue
            self.assertIsNone(update.release_version(text), text)


class DowngradeTest(ServedUpdate):
    served_version = "1.1.0"
    installed_version = "1.2.0"

    def setUp(self):
        super().setUp()
        (self.state / "devmode").unlink()  # a normal box, pinned to "GitHub" (the local server)

    def offer(self, version):
        import shutil
        shutil.rmtree(self.served)
        payload(self.served, version, b"new")

    def test_older_or_equal_release_is_not_installed(self):
        requests = []

        def opener(request, **kwargs):
            requests.append(request.full_url)
            return self.github()(request, **kwargs)
        for version in ("1.1.0", "1.2.0-rc.3", "0.9.9"):
            self.offer(version)
            status = update.run(self.stick, self.state, True, opener=opener, running="1.2.0")
            self.assertEqual(status["state"], "current", version)
            self.assertIn("not newer than 1.2.0", status["detail"])
        self.assertTrue(all("manifest" in url for url in requests), requests)  # nothing downloaded
        self.assertEqual(update.current_version(self.stick), "1.2.0")
        self.assertFalse((self.stick / "joshbox.old").exists())

    def test_running_version_counts_too(self):
        self.offer("1.2.5")
        status = update.run(self.stick, self.state, False, opener=self.github(), running="1.3.0")
        self.assertEqual(status["state"], "current")

    def test_newer_release_installs(self):
        self.offer("1.2.1-rc.1")
        status = update.run(self.stick, self.state, True, self.tmp / "hdd", opener=self.github(), running="1.2.0")
        self.assertEqual(status["state"], "ready", status)
        self.assertEqual(update.current_version(self.stick), "1.2.1-rc.1")

    def test_a_developer_build_takes_any_release(self):
        (self.stick / "joshbox/version.txt").write_text("2026-12-15 10:00 abc123+\n")
        self.offer("0.1.0")
        status = update.run(self.stick, self.state, False, opener=self.github(), running="")
        self.assertEqual(status["state"], "available")

    def test_a_normal_box_refuses_a_non_release_version(self):
        self.offer("2026-12-15 10:00 abc123+")
        status = update.run(self.stick, self.state, True, opener=self.github(), running="1.2.0")
        self.assertEqual((status["state"], status["message"]),
                         ("error", "The update service offered something that isn't a release"))

    def test_developer_mode_never_downgrades(self):
        # Owner request 2026-12-16: a bad release, once replaced, must not come back.
        (self.state / "devmode").write_text("test")
        self.configure()
        status = update.run(self.stick, self.state, True, self.tmp / "hdd", running="1.2.0")
        self.assertEqual(status["state"], "current", status)
        self.assertEqual(update.current_version(self.stick), "1.2.0")

    def test_developer_mode_may_reinstall_the_same_release(self):
        (self.state / "devmode").write_text("test")
        self.configure()
        self.offer("1.2.0")
        status = update.run(self.stick, self.state, False, running="1.1.9")
        self.assertNotEqual(status["state"], "error", status)

    def test_an_older_staged_offer_is_not_ready(self):
        # 2026-12-16: the box ran rc.2 from a hand-written stick while joshbox.staged and the
        # offer still named rc.1; it must say up to date, not "restart for rc.1".
        self.offer("1.1.0")
        (self.stick / "joshbox.staged").write_text("1.1.0\n")
        status = update.run(self.stick, self.state, False, opener=self.github(), running="1.2.0")
        self.assertEqual(status["state"], "current", status)


class UpdaterTest(unittest.TestCase):
    def test_a_stale_older_offer_is_forgotten(self):
        with tempfile.TemporaryDirectory() as tmp:
            stick, state = Path(tmp) / "stick", Path(tmp) / "state"
            (stick / "joshbox").mkdir(parents=True)
            state.mkdir()
            for saved in ("ready", "available"):
                (state / "update-status.json").write_text(json.dumps(
                    {"state": saved, "available": "0.1.0-rc.1",
                     "message": "Update to version 0.1.0-rc.1: restart JoshBox"}))
                updater = Updater(state, "update.py", stick=stick)
                updater.running_version = lambda: "0.1.0-rc.2"
                self.assertEqual(updater.status(), {}, saved)
                updater.running_version = lambda: "0.1.0-rc.1"
                self.assertEqual(updater.status()["available"], "0.1.0-rc.1")  # equal: kept (label() handles it)
                updater.running_version = lambda: "0.0.9"
                self.assertEqual(updater.status()["state"], saved)  # a real offer stays

    def test_label_after_the_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            stick, state = Path(tmp) / "stick", Path(tmp) / "state"
            (stick / "joshbox").mkdir(parents=True)
            state.mkdir()
            (state / "update-status.json").write_text(json.dumps(
                {"state": "ready", "available": "v2", "message": "Update to version v2: restart JoshBox"}))
            updater = Updater(state, "update.py", stick=stick)
            patcher = built_in(PUBLIC)
            patcher.start()
            self.addCleanup(patcher.stop)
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
            with built_in():
                self.assertFalse(updater.enabled())  # a build without a release key
                self.assertEqual(updater.label(), "Off (no release key in this build)")
            patcher = built_in(PUBLIC)
            patcher.start()
            self.addCleanup(patcher.stop)
            self.assertTrue(updater.enabled())  # no update.json needed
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

        patcher = built_in(PUBLIC)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.updater = FakeUpdater(self.state, "update.py", stick=self.tmp)
        self.control = Control(self.updater, self.state,
                               restarter=lambda state, why: self.restarts.append(why), clock=lambda: 1000.0)

    def signed(self, action, nonce="n1", when=1000.0, key=None):
        body = json.dumps({"action": action, "time": when, "nonce": nonce}).encode()
        return body, hmac.new(key or self.control.key(), body, "sha256").hexdigest()

    def test_each_box_makes_its_own_control_key_once(self):
        from desktop_update import Control, control_key, spaced
        path = self.state / "control-key"
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)  # made when the server started
        key = self.control.key()
        self.assertEqual(len(key), 16)
        self.assertNotEqual(key, KEY[:16])
        self.assertEqual(Control(self.updater, self.state).key(), key)  # kept across restarts
        self.assertEqual(control_key(self.state), key)
        self.assertEqual(spaced(key).replace(" ", ""), key.hex())
        self.assertEqual(len(spaced(key).split()), 8)
        other = self.tmp / "other"
        other.mkdir()
        self.assertNotEqual(control_key(other), key)  # another box, another key
        self.assertIsNone(control_key(self.tmp / "missing"))  # no state folder: no key, no crash
        self.assertIsNone(control_key(self.tmp / "nothing", create=False))
        # The old shared update key no longer opens /control/api.
        self.assertEqual(self.control.api(*self.signed("status", "old", key=KEY))[0], 403)

    def test_control_key_is_never_served(self):
        key = self.control.key().hex()
        self.assertNotIn(key, self.control.page())
        self.assertNotIn(key, json.dumps(self.control.api(*self.signed("status"))[1]))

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
