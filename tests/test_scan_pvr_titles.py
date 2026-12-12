from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from pvr.dvb import display_text, event_titles, mpeg_crc32
from tools.scan_pvr_titles import scan


def section(table_id, extension, body, section_number=0):
    length = 5 + len(body) + 4
    head = bytes([table_id, 0xF0 | (length >> 8), length & 0xFF]) + extension.to_bytes(2, "big")
    head += bytes([0xC1, section_number, 1])
    data = head + body
    return data + mpeg_crc32(data).to_bytes(4, "big")


def packetize(pid, data, counter=0):
    payload = b"\x00" + data
    packets = []
    for i in range(0, len(payload), 184):
        chunk = payload[i:i + 184].ljust(184, b"\xff")
        start = 0x40 if i == 0 else 0
        packets.append(bytes([0x47, start | (pid >> 8), pid & 0xFF, 0x10 | (counter & 15)]) + chunk)
        counter += 1
    return b"".join(packets)


def short_event(name, text):
    data = b"eng" + bytes([len(name)]) + name + bytes([len(text)]) + text
    return bytes([0x4D, len(data)]) + data


def eit(service_id, name, number):
    descriptor = short_event(name, b"A test programme")
    event = (b"\x00\x01" + b"\xe9\x1d" + b"\x20\x30\x00" + b"\x01\x00\x00"
             + bytes([0x80 | (len(descriptor) >> 8), len(descriptor) & 0xFF]) + descriptor)
    body = b"\x00\x01\x00\x01\x00\x4E" + event
    return section(0x4E, service_id, body, number)


def sdt(service_id, name):
    descriptor = bytes([0x48, 3 + len(b"ABC") + len(name), 1, 3]) + b"ABC" + bytes([len(name)]) + name
    service = service_id.to_bytes(2, "big") + b"\xfc" + bytes([0x80 | 0, len(descriptor)]) + descriptor
    return section(0x42, 0x1010, b"\x00\x01\xff" + service)


class TitleScanTest(unittest.TestCase):
    def test_reads_channel_present_and_following(self):
        stream = (b"\x00" * 0) + packetize(0x11, sdt(0x0401, b"ABC TV"))
        stream += packetize(0x12, eit(0x0401, b"\x05News at Seven", 0))
        stream += packetize(0x12, eit(0x0401, b"Weather", 1))
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "record7.mpg"
            path.write_bytes(stream)
            row = scan(path, 1 << 20)
        self.assertEqual(row["channel"], "ABC TV")
        self.assertEqual(row["title"], "News at Seven")
        self.assertEqual(row["next_title"], "Weather")
        self.assertEqual(row["minutes"], 60)
        self.assertTrue(row["start"].startswith("2022-04-08T20:30"))

    def test_missing_tables_leave_fields_empty(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "record1.mpg"
            path.write_bytes(b"\x47\x1f\xff\x10" + b"\xff" * 184)
            row = scan(path, 1 << 20)
        self.assertEqual((row["channel"], row["title"]), ("", ""))

    def test_display_text(self):
        self.assertEqual(display_text(b"\x15Caf\xc3\xa9"), "Café")
        self.assertEqual(display_text(b"\x05Plain"), "Plain")
        self.assertEqual(display_text(b"Two\x86 words"), "Two words")

    def test_undefined_start_keeps_offsets(self):
        descriptor = short_event(b"First", b"")
        undefined = b"\x00\x01" + b"\xff" * 5 + b"\x00\x30\x00" + bytes([0x80, len(descriptor)]) + descriptor
        descriptor2 = short_event(b"Second", b"")
        defined = b"\x00\x02\xe9\x1d\x20\x30\x00\x00\x30\x00" + bytes([0x80, len(descriptor2)]) + descriptor2
        items = list(event_titles(section(0x4E, 1, b"\x00\x01\x00\x01\x00\x4E" + undefined + defined)))
        self.assertEqual([i.name for i in items], ["First", "Second"])
        self.assertIsNone(items[0].event)


if __name__ == "__main__":
    unittest.main()
