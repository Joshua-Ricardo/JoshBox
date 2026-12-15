import contextlib
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest import mock
from http.server import ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tools")]
from pvr import ed25519, update  # noqa: E402
from tools import make_release  # noqa: E402
import signing  # noqa: E402
import update_server  # noqa: E402

LEGACY_HEX = bytes(range(32)).hex()
SEED = bytes(range(50, 82))
PUBLIC = ed25519.public_key(SEED)


def payload(folder, version):
    folder.mkdir()
    files = {name: name.encode() + b"\n" for name in update.REQUIRED - {"SHA256SUMS", "usb-id.txt"}}
    files["usb-id.txt"] = b"JOSHBOX_USB_V1\n"
    files["version.txt"] = version.encode() + b"\n"
    for name, data in files.items():
        (folder / name).write_bytes(data)
    (folder / "SHA256SUMS").write_text("".join(f"{hashlib.sha256(d).hexdigest()}  {n}\n"
                                               for n, d in sorted(files.items())))


def old_box_accepts(manifest, signature, key):
    """What the 7b528aa updater (HMAC only) checks before it downloads anything."""
    expected = hmac.new(key, manifest, hashlib.sha256).hexdigest()
    parsed = json.loads(manifest)
    return (hmac.compare_digest(expected, signature.strip().lower())
            and update.REQUIRED <= set(parsed["files"])
            and not any(n.endswith((".sig", ".part")) for n in parsed["files"]))


class ReleaseSigningTest(unittest.TestCase):
    def setUp(self):
        self.temp = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, self.temp)
        patcher = mock.patch.object(update, "RELEASE_PUBLIC_KEYS", (PUBLIC.hex(),))
        patcher.start()
        self.addCleanup(patcher.stop)

    def release(self, version="1.2.3", legacy=True):
        payload(self.temp / f"payload-{version}", version)
        out = self.temp / f"out-{version}"
        out.mkdir()
        legacy_key = bytes.fromhex(LEGACY_HEX) if legacy else None
        files, signature = make_release.write_manifest(self.temp / f"payload-{version}", out, version,
                                                       SEED, legacy_key)
        return out, files, signature

    def test_release_signature_verifies_on_the_box(self):
        out, files, signature = self.release()
        manifest = (out / "manifest.json").read_bytes()
        self.assertEqual((out / "manifest.json.ed25519").read_text().strip(), signature)
        state = self.temp / "state"
        state.mkdir()
        config = update.load_config(state)  # a normal box: no update.json at all
        self.assertEqual(update.authenticate(manifest, config, signature), "ed25519")
        version, listed = update.check_manifest(manifest)
        self.assertEqual((version, listed), ("1.2.3", files))
        self.assertEqual(sorted(p.name for p in out.iterdir()),
                         sorted(set(files) | {"manifest.json", "manifest.json.ed25519", "manifest.json.sig"}))
        # Tampering with one byte, or another key, is refused.
        with self.assertRaises(update.UpdateError):
            update.authenticate(manifest.replace(b"1.2.3", b"1.2.4"), config, signature)
        other = dict(config, keys=[ed25519.public_key(bytes(32))])
        with self.assertRaises(update.UpdateError):
            update.authenticate(manifest, other, signature)

    def test_legacy_signature_is_what_the_old_updater_checks(self):
        out, _, _ = self.release()
        manifest = (out / "manifest.json").read_bytes()
        sig = (out / "manifest.json.sig").read_text()
        self.assertTrue(old_box_accepts(manifest, sig, bytes.fromhex(LEGACY_HEX)))
        self.assertFalse(old_box_accepts(manifest, sig, bytes(32)))
        out, _, _ = self.release("1.2.4", legacy=False)
        self.assertFalse((out / "manifest.json.sig").exists())

    def test_release_folder_served_by_the_pi(self):
        # Release A (make_release --local) offered by update_server --release: the old updater
        # reads the HMAC header, a new box the Ed25519 one; both match the release's own files.
        out, _, signature = self.release("0.1.0-rc.1")
        server = ThreadingHTTPServer(("127.0.0.1", 0), update_server.handler(out, release=True))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_address[1]}/"
        body, headers = update.fetch(base + "manifest.json", 1 << 16)
        self.assertEqual(body, (out / "manifest.json").read_bytes())
        self.assertEqual(headers[update.ED25519_HEADER], signature)
        self.assertTrue(old_box_accepts(body, headers[update.HMAC_HEADER], bytes.fromhex(LEGACY_HEX)))
        self.assertEqual(update.fetch(base + "manifest.json.sig", 256)[0].decode().strip(),
                         headers[update.HMAC_HEADER])
        self.assertEqual(update.fetch(base + "f00.txt", 256)[0], b"f00.txt\n")
        state = self.temp / "dev-state"
        state.mkdir()
        (state / "devmode").write_text("test")
        (state / "update.json").write_text(json.dumps({"url": base, "key": LEGACY_HEX}))
        version, _, method = update.manifest(base, update.load_config(state))
        self.assertEqual((version, method), ("0.1.0-rc.1", "ed25519"))

    def test_payload_must_carry_the_release_version(self):
        payload(self.temp / "p", "1.0.0")
        with self.assertRaises(ValueError):
            make_release.manifest_bytes(self.temp / "p", "1.0.1")
        (self.temp / "p" / "config.bin").write_bytes(b"x")
        with self.assertRaises(ValueError):
            make_release.manifest_bytes(self.temp / "p", "1.0.0")

    def test_bad_legacy_key_files_are_refused(self):
        key_file = self.temp / "update-key"
        for text in ("not hex", "00ff"):
            key_file.write_text(text)
            with self.subTest(text=text), self.assertRaises(ValueError):
                make_release.load_key(key_file)


class KeygenTest(unittest.TestCase):
    def setUp(self):
        self.temp = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, self.temp)
        self.keys_file = self.temp / "release_keys.py"
        # The real file with its keys taken out: these tests start from an empty tuple.
        text = (ROOT / "pvr/release_keys.py").read_text()
        head, _, tail = text.partition("RELEASE_PUBLIC_KEYS = (")
        lines = tail.partition("\n)")[0].splitlines()
        kept = [line for line in lines if not line.strip().startswith('"')]
        self.keys_file.write_text(head + "RELEASE_PUBLIC_KEYS = (" + "\n".join(kept) + "\n)\n")

    def test_keygen_writes_a_private_file_and_adds_the_public_key(self):
        path = self.temp / "private/release-ed25519.key"
        with mock.patch.object(signing, "RELEASE_KEYS", self.keys_file), \
                contextlib.redirect_stdout(io.StringIO()) as printed:
            self.assertEqual(make_release.main(["keygen", "--key", str(path)]), 0)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        seed = signing.load_private(path)
        public = ed25519.public_key(seed)
        self.assertIn(public.hex(), printed.getvalue())
        self.assertNotIn(seed.hex(), printed.getvalue())  # the private key is never printed
        self.assertEqual(signing.built_in_keys(self.keys_file), [public.hex()])
        namespace = {}
        exec(self.keys_file.read_text(), namespace)  # still valid Python, one key
        self.assertEqual(namespace["RELEASE_PUBLIC_KEYS"], (public.hex(),))
        with self.assertRaises(SystemExit), contextlib.redirect_stdout(io.StringIO()), \
                mock.patch.object(signing, "RELEASE_KEYS", self.keys_file):
            make_release.main(["keygen", "--key", str(path)])  # never overwrites
        self.assertEqual(signing.load_private(path), seed)

    def test_add_is_idempotent_and_keeps_order(self):
        first, second = ed25519.public_key(bytes(32)), ed25519.public_key(bytes(31) + b"\1")
        self.assertTrue(signing.add_built_in_key(first, self.keys_file, today="2026-12-15"))
        self.assertFalse(signing.add_built_in_key(first, self.keys_file))
        self.assertTrue(signing.add_built_in_key(second, self.keys_file))
        self.assertEqual(signing.built_in_keys(self.keys_file), [first.hex(), second.hex()])

    def test_the_repository_holds_no_private_key(self):
        # keygen's private-file name never appears in the tree, and every built-in key is a
        # valid public key (a point on the curve).
        self.assertFalse(list(ROOT.glob("**/release-ed25519.key")))
        for key in signing.built_in_keys():
            self.assertIsNotNone(ed25519._decode(bytes.fromhex(key)))

    def test_private_key_must_be_private(self):
        path = self.temp / "k"
        path.write_text(SEED.hex() + "\n")
        os.chmod(path, 0o644)
        with self.assertRaises(ValueError):
            signing.load_private(path)
        os.chmod(path, 0o600)
        self.assertEqual(signing.load_private(path), SEED)
        self.assertTrue(ed25519.verify(PUBLIC, b"m", signing.sign(SEED, b"m")))

    def test_main_refuses_before_building(self):
        key = self.temp / "k"
        key.write_text(SEED.hex() + "\n")
        os.chmod(key, 0o600)
        for argv, message in ((["1.0"], "not a release version"),
                              (["1.0.0", "--local", "--publish", "--key", str(key)], "--local"),
                              (["1.0.0", "--key", str(self.temp / "none")], "no release key"),
                              (["1.0.0", "--key", str(key)], "not in pvr/release_keys.py")):
            with self.subTest(argv=argv), self.assertRaises(SystemExit) as caught, \
                    mock.patch.object(make_release, "build_payload") as build, \
                    mock.patch.object(signing, "RELEASE_KEYS", self.keys_file):
                make_release.main(argv)
            self.assertIn(message, str(caught.exception))
            build.assert_not_called()


if __name__ == "__main__":
    unittest.main()
