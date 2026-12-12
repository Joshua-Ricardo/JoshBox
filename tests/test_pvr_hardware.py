import unittest

from pvr.hardware import Channel, MockTelevisionHardware


class MockHardwareTests(unittest.TestCase):
    def test_leases_share_multiplex_and_release_capacity(self):
        a = Channel(101, "One", 177_500_000)
        b = Channel(102, "Two", a.frequency_hz)
        c = Channel(201, "Three", 184_500_000)
        packet = b"\x47" + bytes(187)
        backend = MockTelevisionHardware({a: (packet,), b: (), c: ()}, tuners=1)
        self.assertEqual(backend.scan(), (a, b, c))
        with backend.open_tuner(a) as stream:
            self.assertEqual(list(stream.packets()), [packet])
            with backend.open_tuner(b):
                with self.assertRaisesRegex(RuntimeError, "No tuner"):
                    backend.open_tuner(c)
        with backend.open_tuner(c):
            stream.close()

    def test_rejects_non_transport_packet(self):
        with self.assertRaisesRegex(ValueError, "188-byte"):
            MockTelevisionHardware({Channel(1, "One", 1): (b"no",)})
