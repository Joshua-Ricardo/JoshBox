from datetime import datetime, timedelta, timezone
import unittest

from pvr.hardware import Channel, MockTelevisionHardware
from pvr.schedule import Recording, first_conflict
from pvr.timeshift import Timeshift


class RecordingTests(unittest.TestCase):
    def test_schedule_shares_multiplex_and_reuses_tuner_at_end(self):
        start = datetime(2026, 12, 5, tzinfo=timezone.utc)
        cut = start + timedelta(minutes=30)
        end = cut + timedelta(minutes=30)
        a = Channel(1, "A", 177500000)
        b = Channel(2, "B", a.frequency_hz)
        c = Channel(3, "C", 184500000)
        schedule = [Recording(a, start, cut), Recording(b, start, cut)]
        self.assertIsNone(first_conflict(schedule + [Recording(c, cut, end)], 1))
        self.assertEqual(first_conflict(schedule + [Recording(c, start, end)], 1), start)

    def test_timeshift_expires_old_cursor_and_rewinds(self):
        channel = Channel(1, "A", 177500000)
        stream = tuple(b"\x47" + bytes([i]) * 187 for i in range(4))
        hardware = MockTelevisionHardware({channel: stream})
        history = Timeshift(3)
        with hardware.open_tuner(channel) as lease:
            for packet in lease.packets():
                history.append(packet)
        self.assertEqual(history.read(history.oldest, 2), (3, stream[1:3]))
        self.assertEqual(history.read(3, 10), (4, stream[3:]))
        self.assertEqual(history.read(history.live, 1), (4, ()))
        with self.assertRaises(ValueError):
            history.read(0, 1)
