import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tools.verify_bolt_dump import recover


class BoltDumpTests(unittest.TestCase):
    def test_recovers_only_complete_matching_range(self):
        data = bytes(range(20))
        first = b"02800000  " + data[:16].hex(" ").encode() + b"  sample\r\n"
        last = b"02800010  " + data[16:].hex(" ").encode() + b"  dc\r\n"
        digest = hashlib.sha256(data).hexdigest()
        self.assertEqual(recover(first + last, 0x02800000, 20, digest), data)
        with self.assertRaisesRegex(ValueError, "No contiguous"):
            recover(first + b"unrelated output\r\n" + last, 0x02800000, 20, digest)
        with self.assertRaisesRegex(ValueError, "No contiguous"):
            recover(first + last, 0x02800000, 20, "0" * 64)

    def test_cli_creates_private_file_and_refuses_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp, "source.log")
            output = Path(tmp, "sample.bin")
            source.write_bytes(b"02800000  00 01 02 03  ....\r\n")
            digest = hashlib.sha256(bytes(range(4))).hexdigest()
            command = [
                sys.executable, "tools/verify_bolt_dump.py", str(source), "02800000",
                "0x4", digest, str(output),
            ]
            subprocess.run(command, check=True, capture_output=True)
            self.assertEqual(output.read_bytes(), bytes(range(4)))
            self.assertEqual(output.stat().st_mode & 0o777, 0o600)
            self.assertNotEqual(subprocess.run(command, capture_output=True).returncode, 0)
