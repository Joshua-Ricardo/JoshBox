import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from pvr import update  # noqa: E402
from tools import make_release  # noqa: E402

KEY_HEX = bytes(range(32)).hex()


class ReleaseSigningTest(unittest.TestCase):
    def test_release_signature_verifies_on_the_box(self):
        with tempfile.TemporaryDirectory() as temp:
            temp = Path(temp)
            key_file = temp / "update-key"
            key_file.write_text(KEY_HEX + "\n")
            payload, out, state = temp / "payload", temp / "out", temp / "state"
            for folder in (payload, out, state):
                folder.mkdir()
            for name in update.REQUIRED | {"version.txt"}:
                (payload / name).write_bytes(name.encode() + b"\n")

            files, signature = make_release.write_manifest(payload, out, "1.2.3",
                                                           make_release.load_key(key_file))

            # The box holds the same hex text in update.json and decodes it with fromhex.
            (state / "update.json").write_text(json.dumps({"key": KEY_HEX}))
            _, box_key, _ = update.load_config(state)
            version, listed = update.check_manifest((out / "manifest.json").read_bytes(),
                                             (out / "manifest.json.sig").read_text(), box_key)
            self.assertEqual(version, "1.2.3")
            self.assertEqual(listed, files)

    def test_bad_key_files_are_refused(self):
        with tempfile.TemporaryDirectory() as temp:
            key_file = Path(temp) / "update-key"
            for text in ("not hex", "00ff"):
                key_file.write_text(text)
                with self.subTest(text=text), self.assertRaises(ValueError):
                    make_release.load_key(key_file)


if __name__ == "__main__":
    unittest.main()
