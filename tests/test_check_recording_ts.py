import io
import unittest

from tools.check_recording_ts import inspect


def packet(count, payload=0):
    return bytes((0x47, 0, 100, 0x10 | count)) + bytes([payload]) * 184


class RecordingTests(unittest.TestCase):
    def test_continuity_wrap_duplicates_and_gaps(self):
        report = inspect(io.BytesIO(packet(15) + packet(0) + packet(0) + packet(2, 1)))
        self.assertEqual(report["pids"], [100])
        self.assertEqual(report["continuity_gaps"], 1)
        self.assertEqual(report["duplicates"], 1)

    def test_truncated_recording_fails(self):
        with self.assertRaisesRegex(ValueError, "Truncated"):
            inspect(io.BytesIO(packet(1)[:-1]))
