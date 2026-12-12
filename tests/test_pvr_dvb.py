import unittest

from pvr.dvb import (ElementaryStream, Programme, Service, mpeg_crc32, programmes,
                     sections, services, streams)


def pat(entries):
    body = bytes.fromhex("0001c10000") + b"".join(
        service.to_bytes(2, "big") + (0xE000 | pid).to_bytes(2, "big")
        for service, pid in entries
    )
    frame = (0xB000 | (len(body) + 4)).to_bytes(2, "big")
    data = b"\0" + frame + body
    return data + mpeg_crc32(data).to_bytes(4, "big")


def packet(counter, data, first=False):
    return bytes((0x47, 0x40 if first else 0, 0, 0x10 | counter)) + data.ljust(184, b"\xff")


class DVBTests(unittest.TestCase):
    def test_split_pat_continuity_and_duplicate(self):
        entries = [(i, 0x200 + i) for i in range(1, 50)]
        data = pat(entries)
        first = packet(15, b"\0" + data[:183], True)
        last = packet(0, data[183:])
        result = list(sections([first, first, last], 0))
        self.assertEqual(result, [data])
        self.assertEqual(list(programmes(result[0])), [Programme(*item) for item in entries])
        self.assertEqual(list(sections([first, packet(1, data[183:])], 0)), [])

    def test_crc_and_pointer(self):
        self.assertEqual(mpeg_crc32(b"123456789"), 0x0376E6E7)
        data = pat([(0, 0x10), (1, 0x101)])
        damaged = data[:-1] + bytes([data[-1] ^ 1])
        self.assertEqual(list(sections([packet(0, b"\0" + damaged, True)], 0)), [])
        result = list(sections([packet(0, b"\x02\xff\xff" + data, True)], 0))
        self.assertEqual(list(programmes(result[0])), [Programme(1, 0x101)])

    def test_eit_event_clock_and_truncation(self):
        from datetime import datetime, timedelta, timezone
        from pvr.dvb import Event, events

        # MJD 51544 is 2000-01-01. The on-air start and duration are BCD.
        table = bytes.fromhex("4eb01b0001c1000000010001004e0002c9582359590130008000")
        table += mpeg_crc32(table).to_bytes(4, "big")
        expected = Event(1, 2, datetime(2000, 1, 1, 23, 59, 59, tzinfo=timezone.utc),
                         timedelta(minutes=90))
        self.assertEqual(list(events(table)), [expected])
        with self.assertRaisesRegex(ValueError, "Truncated EIT"):
            list(events(table[:-1]))

    def test_australian_nominal_channel_centres(self):
        from pvr.dvb import australian_terrestrial_channels

        plan = {label: (frequency, bandwidth)
                for label, frequency, bandwidth in australian_terrestrial_channels()}
        self.assertEqual(len(plan), 32)
        self.assertEqual(plan["9A"], (205_500_000, 7_000_000))
        self.assertEqual(plan["51"], (690_500_000, 7_000_000))

    def test_sdt_service_names_and_bounds(self):
        description = b"\x01\x03ABC\x06\x15News!"
        entry = bytes.fromhex("0065ff80") + bytes([len(description) + 2, 0x48,
                                                  len(description)]) + description
        body = bytes.fromhex("0001c100000001ff") + entry
        raw = bytes([0x42]) + (0xb000 | (len(body) + 4)).to_bytes(2, "big") + body
        table = raw + mpeg_crc32(raw).to_bytes(4, "big")
        self.assertEqual(list(services(table)), [Service(101, "ABC", "News!", False)])
        with self.assertRaisesRegex(ValueError, "Truncated SDT"):
            list(services(table[:-1]))

    def test_pmt_streams_and_descriptor_bounds(self):
        body = bytes.fromhex("0065c10000e100f00002e100f00003e101f000")
        raw = bytes([2]) + (0xb000 | (len(body) + 4)).to_bytes(2, "big") + body
        table = raw + mpeg_crc32(raw).to_bytes(4, "big")
        self.assertEqual(list(streams(table)), [ElementaryStream(101, 2, 256),
                                                 ElementaryStream(101, 3, 257)])
        with self.assertRaisesRegex(ValueError, "Truncated PMT"):
            list(streams(table[:-1]))
