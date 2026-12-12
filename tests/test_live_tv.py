"""Live TV against a fake tuner manager serving synthetic DVB sections."""
import json
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "vendor-userspace/desktop"))
from pvr.dvb import mpeg_crc32  # noqa: E402
import desktop_live as live  # noqa: E402
from desktop_ui import Menu, desktop  # noqa: E402


def section(table, ext, body, syntax=True):
    length = len(body) + (9 if syntax else 0)
    head = bytes([table, (0xB0 if syntax else 0x70) | (length >> 8), length & 0xFF])
    if not syntax:
        return head + body
    data = head + ext.to_bytes(2, "big") + b"\xc1\x00\x00" + body
    return data + mpeg_crc32(data).to_bytes(4, "big")


def ts(pid, payload):
    """Split a section into 188-byte packets."""
    out, data, first = b"", b"\x00" + payload, True
    while data:
        chunk, data = data[:184], data[184:]
        flags = 0x40 if first else 0
        out += bytes([0x47, flags | (pid >> 8), pid & 0xFF, 0x10]) + chunk.ljust(184, b"\xff")
        first = False
    return out


def descriptor(tag, data):
    return bytes([tag, len(data)]) + data


def mux():
    pat = section(0x00, 0x1001, b"\x00\x00\xe0\x10" + b"\x02\x22\xe1\x00" + b"\x02\x28\xe1\x01"
                  + b"\x02\x30\xe1\x02")
    services = b""
    for sid, kind, name in ((0x222, 0x19, b"ABC HD"), (0x228, 0x02, b"ABC Jazz"),
                            (0x230, 0x0C, b"Data")):
        desc = descriptor(0x48, bytes([kind, 3]) + b"ABC" + bytes([len(name)]) + name)
        services += sid.to_bytes(2, "big") + b"\xfc" + (0x8000 | len(desc)).to_bytes(2, "big") + desc
    sdt = section(0x42, 0x1001, b"\x10\x10\xff" + services)
    lcn = descriptor(0x83, b"\x02\x22\xfc\x15" + b"\x02\x28\xfc\xc8")
    loop = b"\x10\x01\x10\x10" + (0xF000 | len(lcn)).to_bytes(2, "big") + lcn
    nit = section(0x40, 0x3201, b"\xf0\x00" + (0xF000 | len(loop)).to_bytes(2, "big") + loop)
    return ts(0, pat) + ts(0x11, sdt) + ts(0x10, nit)


def eit(sid, number, name):
    text = descriptor(0x4D, b"eng" + bytes([len(name)]) + name + b"\x00")
    # 2026-12-08 = MJD 0xEA16 ... use 2022-04-08 (0xE91D) 10:00 UTC for 30 min.
    event = (b"\x00\x01" + b"\xe9\x1d\x10\x00\x00" + b"\x00\x30\x00"
             + (0x8000 | len(text)).to_bytes(2, "big") + text)
    body = b"\x10\x01\x10\x10\x01\x4e" + event
    data = bytes([0x4E, 0xB0 | ((len(body) + 9) >> 8), (len(body) + 9) & 0xFF]) + sid.to_bytes(2, "big") \
        + bytes([0xC1, number, 1]) + body
    return ts(0x12, data + mpeg_crc32(data).to_bytes(4, "big"))


TDT = ts(0x14, b"\x70\x70\x05\xe9\x1d\x10\x10\x00")  # 10:10 UTC: 20 min left


class FakeManager:
    def __init__(self, locked=(177_500_000,)):
        self.locked = set(locked)
        self.server = socket.create_server(("127.0.0.1", 0))
        self.port = self.server.getsockname()[1]
        self.paths = []
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                client, _ = self.server.accept()
            except OSError:
                return
            threading.Thread(target=self.handle, args=(client,), daemon=True).start()

    def handle(self, client):
        with client:
            request = b""
            while b"\r\n\r\n" not in request:
                request += client.recv(1024)
            path = request.split()[1].decode()
            self.paths.append(path)
            kind, *args = path.strip("/").split("/")
            if kind == "status":
                body = json.dumps({"slots": [{"state": "idle"}] * 3 + [{"state": "quarantined"}]})
                client.sendall(f"HTTP/1.1 200 OK\r\n\r\n{body}".encode())
            elif kind == "lock":
                locked = int(int(args[0]) in self.locked)
                client.sendall(f'HTTP/1.1 200 OK\r\n\r\n{{"locked":{locked}}}'.encode())
            elif kind == "mux":
                client.sendall(b"HTTP/1.1 200 OK\r\n\r\n" + mux() * 3)
            elif kind == "live" and int(args[0]) in self.locked:
                client.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
                try:
                    for _ in range(200):
                        client.sendall(eit(int(args[1]), 0, b"News") + eit(int(args[1]), 1, b"Weather")
                                       + TDT + b"\x47\x1f\xff\x10" + b"\xff" * 184)
                        time.sleep(0.01)
                except OSError:
                    pass
            else:
                client.sendall(b"HTTP/1.1 503 Service Unavailable\r\n\r\nTuner unavailable\n")

    def close(self):
        self.server.close()


class LiveTvTest(unittest.TestCase):
    def setUp(self):
        self.manager = FakeManager()
        self.addCleanup(self.manager.close)
        original = live.MANAGER
        live.MANAGER = ("127.0.0.1", self.manager.port)
        self.addCleanup(setattr, live, "MANAGER", original)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name)

    def test_parse_mux(self):
        channels = live.parse_mux(mux(), 177_500_000, "6")
        self.assertEqual([(c.lcn, c.name, c.sid, c.radio) for c in channels],
                         [(21, "ABC HD", 0x222, False), (200, "ABC Jazz", 0x228, True)])

    def test_scan_writes_channels_and_report(self):
        plan = [("6", 177_500_000, 7_000_000), ("7", 184_500_000, 7_000_000)]
        scanner = live.Scanner(self.state, plan=plan)
        scanner.thread.join(10)
        self.assertEqual([c.name for c in scanner.channels], ["ABC HD", "ABC Jazz"])
        report = json.loads((self.state / "scan.json").read_text())["results"]
        self.assertEqual([r["locked"] for r in report], [True, False])
        self.assertEqual([c.title for c in live.load_channels(self.state)], ["21 ABC HD", "200 ABC Jazz"])

    def test_live_session_now_next_and_clock(self):
        channel = live.Channel(21, "ABC HD", 177_500_000, 0x222, "6")
        session = live.LiveSession(channel)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and (session.next is None or session.clock is None):
            time.sleep(0.05)
        self.assertEqual(session.state, "playing")
        self.assertEqual((session.now.name, session.next.name), ("News", "Weather"))
        self.assertEqual(session.remaining_minutes(), 20)
        session.close()
        self.assertFalse(session.thread.is_alive())

    def test_busy_tuner_is_retried_after_a_channel_change(self):
        answers = [503, 503, 200]

        class Connection:
            def close(self): pass
            def settimeout(self, value): pass
            def recv_into(self, buffer): return 0
            def shutdown(self, how): pass

        def opener(path, timeout):
            return answers.pop(0), Connection(), b""
        session = live.LiveSession(live.Channel(7, "Seven", 177_500_000, 1), opener=opener)
        session.thread.join(5)
        self.assertEqual(answers, [])
        self.assertEqual(session.error, "The tuner closed the stream")  # it played, then ended
        session.close()

    def test_no_signal_and_controller(self):
        self.addCleanup(setattr, live, "BUSY_RETRY", live.BUSY_RETRY)
        live.BUSY_RETRY = 0.3
        controller = live.LiveTV(self.state)
        self.assertIn("1 QUARANTINED", controller.tuner_status())
        controller.watch(live.Channel(1, "Nothing", 184_500_000, 1))
        controller.session.thread.join(5)
        scan, session = controller.snapshot()
        self.assertEqual((session["state"], session["error"]), ("failed", "No signal or tuner busy"))
        controller.close()

    def test_menu_flow(self):
        menu = Menu()
        menu.live_tv = True
        menu.tab = 1
        self.assertEqual(menu.key("ok"), "draw")
        self.assertEqual(menu.channel, 0)
        self.assertEqual(menu.key("ok"), "scan")
        menu.scan = {"done": 3, "total": 32, "label": "8", "found": 2, "locked": 1}
        self.assertIsNone(menu.key("ok"))  # already scanning
        desktop(menu)
        menu.channels = [live.Channel(2, "ABC", 1, 1), live.Channel(7, "Seven", 2, 2)]
        menu.key("down")
        self.assertEqual(menu.key("ok"), "tune")
        self.assertTrue(menu.watching)
        menu.live = {"state": "playing", "error": "", "now": "News", "next": "", "left": 5}
        self.assertIn("News", " ".join(desktop(menu).texts()))
        menu.osd = False
        self.assertEqual(desktop(menu).encode(), b"C 0 0 1280 720 00000000\nP\n")
        self.assertEqual(menu.key("up"), "tune")
        self.assertEqual(menu.current_channel.name, "Seven")
        self.assertEqual(menu.key("up"), "tune")  # wraps
        self.assertEqual(menu.current_channel.name, "ABC")
        menu.live = {"state": "failed", "error": "No signal or tuner busy"}
        menu.osd = False
        self.assertIn("No signal or tuner busy", desktop(menu).texts())  # errors stay visible
        self.assertEqual(menu.key("back"), "unwatch")
        self.assertFalse(menu.watching)
        self.assertEqual(menu.channel, 1)


if __name__ == "__main__":
    unittest.main()
