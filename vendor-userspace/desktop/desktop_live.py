"""Live TV through the Phoenix tuner manager on 127.0.0.1:9990 (no Tvheadend).

Endpoints (pinned PhoenixDVR 9b40ee1e, tuner-manager/manager.c):
  /status            JSON slot states
  /lock/<hz>/7       tune one of tuners 1-3, report {"locked":0|1}
  /mux/<hz>/7        whole multiplex as MPEG-TS (scan reads a few seconds)
  /live/<hz>/<sid>   decode one service on the reserved tuner 4 to the screen. The
                     service's TS is also sent on the connection, and the manager ends
                     the session if a send blocks for 100 ms, so it must be drained.
The manager cannot be restarted without a reboot; this module never stops it.
"""
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import queue
import socket
import threading
import time

from pvr import dvb

MANAGER = ("127.0.0.1", 9990)
SCAN_SECONDS = 6
SCAN_LIMIT = 12 * 1024 * 1024
TV_TYPES = {0x01, 0x11, 0x16, 0x19, 0x1F}
RADIO_TYPES = {0x02, 0x0A}


@dataclass(frozen=True)
class Channel:
    lcn: int
    name: str
    frequency: int
    sid: int
    label: str = ""
    radio: bool = False

    @property
    def title(self):
        return f"{self.lcn} {self.name}" if self.lcn else self.name


def http_get(path, timeout):
    """One GET; returns (status, body). Bodies here are small JSON replies."""
    with socket.create_connection(MANAGER, timeout=timeout) as connection:
        connection.sendall(f"GET {path} HTTP/1.0\r\n\r\n".encode("ascii"))
        data = b""
        while len(data) < 65536:
            chunk = connection.recv(4096)
            if not chunk:
                break
            data += chunk
    head, _, body = data.partition(b"\r\n\r\n")
    fields = head.split()
    if len(fields) < 2 or not fields[1].isdigit():
        raise OSError("Malformed tuner manager reply")
    return int(fields[1]), body


def open_stream(path, timeout):
    """Send GET and read the reply headers; returns (status, socket, first body bytes)."""
    connection = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    # Slack for the manager's 100 ms send timeout while Python is busy elsewhere.
    connection.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
    connection.settimeout(timeout)
    try:
        connection.connect(MANAGER)
        connection.sendall(f"GET {path} HTTP/1.0\r\n\r\n".encode("ascii"))
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = connection.recv(4096)
            if not chunk or len(data) > 8192:
                raise OSError("Tuner manager closed the connection")
            data += chunk
        head, _, body = data.partition(b"\r\n\r\n")
        fields = head.split()
        status = int(fields[1]) if len(fields) > 1 and fields[1].isdigit() else 0
        return status, connection, body
    except BaseException:
        connection.close()
        raise


def packets(data):
    """Whole 188-byte packets, resynchronising on 0x47."""
    at = data.find(b"\x47")
    while 0 <= at <= len(data) - 188:
        if data[at] == 0x47:
            yield data[at:at + 188]
            at += 188
        else:
            at = data.find(b"\x47", at + 1)


def _sections(data, pid):
    try:
        return list(dvb.sections(packets(data), pid))
    except ValueError:
        return []


def logical_channels(section):
    """{service_id: lcn} from an actual-network NIT (Australian descriptor 0x83)."""
    found = {}
    if len(section) < 16 or section[0] != 0x40 or not section[5] & 1:
        return found
    end = len(section) - 4
    at = 10 + (int.from_bytes(section[8:10], "big") & 0xFFF)
    if at + 2 > end:
        return found
    at += 2
    while at + 6 <= end:
        size = int.from_bytes(section[at + 4:at + 6], "big") & 0xFFF
        stop = min(end, at + 6 + size)
        try:
            for tag, data in dvb.descriptors(section[at + 6:stop]):
                if tag == 0x83:
                    for i in range(0, len(data) - 3, 4):
                        found[int.from_bytes(data[i:i + 2], "big")] = (
                            int.from_bytes(data[i + 2:i + 4], "big") & 0x3FF)
        except ValueError:
            pass
        at = stop
    return found


def service_types(section):
    """{service_id: (name, service_type)} from an actual-transport SDT."""
    found = {}
    if len(section) < 15 or section[0] != 0x42 or not section[5] & 1:
        return found
    at, end = 11, len(section) - 4
    while at + 5 <= end:
        stop = min(end, at + 5 + (int.from_bytes(section[at + 3:at + 5], "big") & 0xFFF))
        sid = int.from_bytes(section[at:at + 2], "big")
        try:
            for tag, data in dvb.descriptors(section[at + 5:stop]):
                if tag == 0x48 and len(data) >= 3:
                    name_at = 2 + data[1]
                    if name_at < len(data):
                        name = dvb.display_text(data[name_at + 1:name_at + 1 + data[name_at]])
                        found[sid] = (name, data[0])
        except ValueError:
            pass
        at = stop
    return found


def parse_mux(data, frequency, label=""):
    """Channels carried by one captured multiplex."""
    sids = [p.service_id for section in _sections(data, 0x00)
            for p in dvb.programmes(section)]
    names, lcns = {}, {}
    for section in _sections(data, 0x11):
        names.update(service_types(section))
    for section in _sections(data, 0x10):
        lcns.update(logical_channels(section))
    channels = []
    for sid in dict.fromkeys(sids):
        name, kind = names.get(sid, (f"Service {sid}", 0x01))
        if kind not in TV_TYPES | RADIO_TYPES:
            continue
        channels.append(Channel(lcns.get(sid, 0), name.strip()[:60] or f"Service {sid}",
                                frequency, sid, label, kind in RADIO_TYPES))
    return channels


def sort_channels(channels):
    unique = {}
    for channel in channels:
        unique.setdefault((channel.lcn, channel.name.casefold()), channel)
    return sorted(unique.values(), key=lambda c: (c.radio, c.lcn == 0, c.lcn, c.name.casefold()))


def _mjd_time(data):
    days = int.from_bytes(data[:2], "big")
    clock = [(b >> 4) * 10 + (b & 15) for b in data[2:5]]
    return (datetime(1858, 11, 17, tzinfo=timezone.utc) + timedelta(days=days)
            + timedelta(hours=clock[0], minutes=clock[1], seconds=clock[2]))


def broadcast_time(packet):
    """UTC from a TDT/TOT packet (PID 0x14), else None."""
    if ((packet[1] & 31) << 8 | packet[2]) != 0x14 or not packet[1] & 0x40:
        return None
    at = 4 + (1 + packet[4] if packet[3] & 0x20 else 0)
    if at >= 188:
        return None
    at += 1 + packet[at]
    if at + 8 > 188 or packet[at] not in (0x70, 0x73):
        return None
    try:
        return _mjd_time(packet[at + 3:at + 8])
    except ValueError:
        return None


BUSY_RETRY = 8.0  # seconds to keep asking for the live tuner after "busy"


class LiveSession:
    """One /live connection. A drain thread only reads and copies out EIT/TDT packets;
    a parser thread reads now/next and the broadcast clock from them."""

    def __init__(self, channel, opener=open_stream, buffer=None, endpoint="live"):
        self.channel = channel
        self.endpoint = endpoint  # "live" (tuner 4, decoded) or "stream" (tuners 1-3, buffer only)
        self.opener = opener
        self.buffer = buffer  # desktop_timeshift.PauseBuffer: every byte is appended
        self.state = "tuning"  # tuning, playing, failed, ended
        self.error = ""
        self.now = self.next = None  # dvb.EventTitle
        self.clock = None  # (broadcast UTC, monotonic when read)
        self.bytes = 0
        self.closing = threading.Event()
        self.connection = None
        self.si = queue.Queue(maxsize=5000)
        self.thread = threading.Thread(target=self._drain, daemon=True)
        self.parser = threading.Thread(target=self._parse, daemon=True)
        self.thread.start()
        self.parser.start()

    def remaining_minutes(self):
        if not (self.now and self.now.event and self.clock):
            return None
        utc, seen = self.clock
        current = utc + timedelta(seconds=time.monotonic() - seen)
        end = self.now.event.start + self.now.event.duration
        left = (end - current).total_seconds()
        return max(0, -int(-left // 60)) if left > -60 else None  # round up

    def _want_si(self):
        return self.now is None or self.next is None or self.clock is None

    def _copy_si(self, data):
        for packet in packets(data):
            if ((packet[1] & 31) << 8 | packet[2]) in (0x12, 0x14):
                try:
                    self.si.put_nowait(bytes(packet))
                except queue.Full:
                    return

    def _drain(self):
        try:
            # The live tuner (the manager's last slot) is still closing the previous channel
            # for a moment after a channel change, and answers 503 until it is free: retry.
            deadline = time.monotonic() + BUSY_RETRY
            while True:
                try:
                    status, connection, body = self.opener(
                        f"/{self.endpoint}/{self.channel.frequency}/{self.channel.sid}", 25)
                except (OSError, ValueError) as error:
                    self.state = "failed"
                    self.error = f"Tuner service unavailable ({error.__class__.__name__})"
                    return
                if status != 503 or time.monotonic() >= deadline or self.closing.is_set():
                    break
                connection.close()
                self.closing.wait(0.25)
            if self.closing.is_set():
                connection.close()
                return
            self.connection = connection
            if status != 200:
                connection.close()
                self.state = "failed"
                self.error = "No signal or tuner busy" if status == 503 else f"Tuner error {status}"
                return
            self.state = "playing"
            connection.settimeout(1)
            buffer = bytearray(256 * 1024)
            # Packets straddling two reads are skipped; PSI repeats several times a second.
            deadline, idle = time.monotonic() + 30, 0
            self._copy_si(body)
            if self.buffer is not None and body:
                self.buffer.write(body)
            try:
                while not self.closing.is_set():
                    try:
                        count = connection.recv_into(buffer)
                    except socket.timeout:
                        idle += 1
                        if idle >= 15:
                            self.state, self.error = "failed", "No data from the tuner"
                            return
                        continue
                    if not count:
                        if not self.closing.is_set():
                            self.state, self.error = "ended", "The tuner closed the stream"
                        return
                    idle = 0
                    self.bytes += count
                    if self.buffer is not None:
                        self.buffer.write(memoryview(buffer)[:count])
                    if time.monotonic() < deadline and self._want_si():
                        self._copy_si(memoryview(buffer)[:count].tobytes())
            except OSError:
                if not self.closing.is_set():
                    self.state, self.error = "ended", "The tuner stream stopped"
            finally:
                connection.close()
        finally:
            try:
                self.si.put(None, timeout=1)
            except queue.Full:
                pass

    def _parse(self):
        def feed():
            while True:
                packet = self.si.get()
                if packet is None:
                    return
                if ((packet[1] & 31) << 8 | packet[2]) == 0x14:
                    if self.clock is None:
                        utc = broadcast_time(packet)
                        if utc is not None:
                            self.clock = (utc, time.monotonic())
                    continue
                yield packet

        try:
            for section in dvb.sections(feed(), 0x12):
                if section[0] != 0x4E or int.from_bytes(section[3:5], "big") != self.channel.sid:
                    continue
                try:
                    for title in dvb.event_titles(section):
                        if title.section_number == 0 and self.now is None:
                            self.now = title
                        elif title.section_number == 1 and self.next is None:
                            self.next = title
                except ValueError:
                    continue
        except ValueError:
            pass

    def close(self):
        self.closing.set()
        if self.connection is not None:
            try:
                self.connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        self.thread.join(timeout=3)


class Scanner:
    """Background scan of the Australian 7 MHz raster; writes channels.json and scan.json."""

    def __init__(self, state_dir, lock=None, capture=None, plan=None):
        self.state_dir = Path(state_dir)
        self.lock = lock or self._lock
        self.capture = capture or self._capture
        self.plan = list(plan if plan is not None else dvb.australian_terrestrial_channels())
        self.progress = {"done": 0, "total": len(self.plan), "label": "", "found": 0, "locked": 0}
        self.results = []
        self.channels = None  # set when finished
        self.error = ""
        self.cancel = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    @staticmethod
    def _lock(frequency):
        status, body = http_get(f"/lock/{frequency}/7", 20)
        if status != 200:
            raise OSError(f"lock HTTP {status}")
        return bool(json.loads(body or b"{}").get("locked"))

    @staticmethod
    def _capture(frequency):
        status, connection, data = open_stream(f"/mux/{frequency}/7", 20)
        data = bytearray(data)
        try:
            if status != 200:
                raise OSError(f"mux HTTP {status}")
            end = time.monotonic() + SCAN_SECONDS
            connection.settimeout(2)
            while time.monotonic() < end and len(data) < SCAN_LIMIT:
                chunk = connection.recv(65536)
                if not chunk:
                    break
                data += chunk
        finally:
            connection.close()
        return bytes(data)

    @property
    def running(self):
        return self.thread.is_alive()

    def _run(self):
        found = []
        try:
            for label, frequency, _bandwidth in self.plan:
                if self.cancel.is_set():
                    break
                self.progress["label"] = label
                entry = {"label": label, "frequency": frequency, "locked": False}
                try:
                    entry["locked"] = self.lock(frequency)
                    if entry["locked"]:
                        self.progress["locked"] += 1
                        data = self.capture(frequency)
                        channels = parse_mux(data, frequency, label)
                        entry.update(bytes=len(data), services=[asdict(c) for c in channels])
                        found += channels
                        self.progress["found"] = len(sort_channels(found))
                except (OSError, ValueError) as error:
                    entry["error"] = f"{error.__class__.__name__}: {error}"[:200]
                self.results.append(entry)
                self.progress["done"] += 1
            self.channels = sort_channels(found)
            self._write("channels.json", [asdict(c) for c in self.channels])
            self._write("scan.json", {"finished": time.time(), "results": self.results})
        except OSError as error:
            self.error = str(error)[:200]
            self.channels = sort_channels(found)

    def _write(self, name, value):
        self.state_dir.mkdir(parents=True, exist_ok=True)
        target = self.state_dir / name
        temporary = target.with_name(name + ".new")
        temporary.write_text(json.dumps(value, indent=1), encoding="utf-8")
        os.replace(temporary, target)


def load_channels(state_dir):
    try:
        data = json.loads((Path(state_dir) / "channels.json").read_text(encoding="utf-8"))
        return [Channel(**{k: v for k, v in item.items() if k in Channel.__dataclass_fields__})
                for item in data if isinstance(item, dict)]
    except (OSError, ValueError, TypeError):
        return []


BACKGROUND_SPARE = 2  # idle tuners (of 1-3) needed to start the last-channel buffer
BACKGROUND_CHECK = 5.0  # seconds between checks that a recording does not need it


@dataclass
class Background:
    channel: object
    session: object
    buffer: object
    follower: object


def same_channel(a, b):
    return a is not None and b is not None and (a.frequency, a.sid) == (b.frequency, b.sid)


class LiveTV:
    """Desktop-facing controller: channels, scanning, one live session, tuner status."""

    def __init__(self, state_dir, session=LiveSession, scanner=Scanner, status=None,
                 buffers=None, indexer=None, control=None):
        self.state_dir = Path(state_dir)
        # Live pause (docs/RECORDING_SPEC.md): a PauseBuffer factory and the NAV indexer.
        self.buffers, self.indexer = buffers, indexer
        self.control = control or (lambda path: http_get(path, 6))
        self.buffer = self.follower = None
        self.channels = load_channels(self.state_dir)
        self.session_type, self.scanner_type = session, scanner
        self.status_reader = status or (lambda: json.loads(http_get("/status", 3)[1]))
        self.session = self.scanner = None
        self.tuner_text, self.status_at = "Tuner service not checked", 0.0
        # The last channel keeps buffering on a spare tuner (1-3) after a channel change,
        # so going back to it can rewind into what played meanwhile (owner, 2026-12-10).
        self.current = None  # the channel being watched
        self.previous = None  # Background for the last channel, or None
        self.background_ok = lambda: True  # native.py: False when a recording starts soon
        self.checked_at = 0.0
        self.adopted_ms = 0  # buffer already held when the last channel was taken back

    def scan(self):
        if self.scanner is not None and self.scanner.running:
            return False
        self.stop()
        self.scanner = self.scanner_type(self.state_dir)
        return True

    def watch(self, channel):
        """Watch `channel` on the live tuner. The channel being left keeps buffering in the
        background when a tuner is spare; coming back to it adopts that buffer."""
        old = self._detach()
        previous, self.previous = self.previous, None
        self.adopted_ms = 0
        if previous is not None and same_channel(previous.channel, channel) and previous.session.state in (
                "tuning", "playing"):
            previous.session.close()  # free its tuner 1-3 first
            self.buffer, self.follower = previous.buffer, previous.follower
            self.adopted_ms = self.buffer.buffered_ms() if self.buffer is not None else 0
            print(f"LIVE_BACKGROUND adopted {channel.name} ms={self.adopted_ms}", flush=True)
        else:
            self._drop(previous)
            if self.buffers is not None:
                try:
                    taken = old.buffer.ts.stem if old is not None and old.buffer is not None else None
                    self.buffer = self.buffers().named("live2" if taken == "live" else "live")
                    self.buffer.open()
                except OSError:
                    self.buffer = None
            if self.buffer is not None and self.indexer is not None:
                self.follower = self.indexer.follow(self.buffer.ts, self.buffer.nav)
        self.current = channel
        self.session = (self.session_type(channel, buffer=self.buffer) if self.buffer is not None
                        else self.session_type(channel))
        if old is not None:
            self._keep_in_background(old)

    def _detach(self):
        """Stop the live session; return its channel, buffer and indexer (still running)."""
        if self.session is None:
            return None
        self.session.close()
        old = Background(self.current or self.session.channel, None, self.buffer, self.follower)
        self.session = self.buffer = self.follower = None
        return old

    def _keep_in_background(self, old):
        if old.buffer is None or old.follower is None or same_channel(old.channel, self.current):
            return self._drop(old)
        if not (self.background_ok() and self.spare_tuners() >= BACKGROUND_SPARE):
            print("LIVE_BACKGROUND skipped (tuners needed for recording)", flush=True)
            return self._drop(old)
        try:
            old.session = self.session_type(old.channel, buffer=old.buffer, endpoint="stream")
        except TypeError:  # a session type without background support
            return self._drop(old)
        self.previous = old
        print(f"LIVE_BACKGROUND buffering {old.channel.name}", flush=True)

    def _drop(self, entry):
        if entry is None:
            return
        if entry.session is not None:
            entry.session.close()
        if entry.follower is not None:
            from desktop_index import stop_group
            stop_group(entry.follower)
        if entry.buffer is not None:
            entry.buffer.close()

    def spare_tuners(self):
        """Idle tuners among 1-3 (Tvheadend's and the background buffer's)."""
        try:
            slots = self.status_reader().get("slots", [])
        except (OSError, ValueError, AttributeError):
            return 0
        return sum(1 for slot in slots[:3] if isinstance(slot, dict) and slot.get("state") == "idle")

    def release_background(self, reason):
        """Give the background tuner back at once (a recording was just requested)."""
        if self.previous is None:
            return False
        print(f"LIVE_BACKGROUND stopped ({reason})", flush=True)
        self._drop(self.previous)
        self.previous = None
        return True

    def maintain(self, now=None):
        """Every few seconds: give the background tuner back when a recording needs it
        (or its stream ended)."""
        now = time.monotonic() if now is None else now
        if self.previous is None or now - self.checked_at < BACKGROUND_CHECK:
            return False
        self.checked_at = now
        state = self.previous.session.state if self.previous.session is not None else "ended"
        reason = ("stream " + state if state not in ("tuning", "playing")
                  else "recording soon" if not self.background_ok()
                  else "tuners busy" if self.spare_tuners() < 1 else None)
        if reason is None:
            return False
        return self.release_background(reason)

    def pause_ready(self):
        return self.buffer is not None and self.follower is not None and self.buffer.ready()

    def decode(self, on):
        """Switch the tuner manager's live decode (off while the buffer plays)."""
        try:
            status, body = self.control("/decode/on" if on else "/decode/off")
            print(f"LIVE_DECODE {'ON' if on else 'OFF'} {status} {body[:40]!r}", flush=True)
            return status == 200
        except OSError as error:
            print(f"LIVE_DECODE_ERROR {error.__class__.__name__}", flush=True)
            return False

    def stop(self):
        """Leave live TV: the live session and the background buffer both end."""
        old = self._detach()
        self._drop(old)
        self._drop(self.previous)
        self.previous = self.current = None
        self.adopted_ms = 0

    def snapshot(self):
        """A comparable summary for the menu; native redraws when it changes."""
        scan = None
        if self.scanner is not None:
            progress = dict(self.scanner.progress)
            if not self.scanner.running and self.scanner.channels is not None:
                self.channels = self.scanner.channels
                progress["finished"] = True
            scan = progress
        live = None
        if self.session is not None:
            s = self.session
            minutes = s.remaining_minutes()
            live = {"state": s.state, "error": s.error,
                    "now": s.now.name if s.now else "", "next": s.next.name if s.next else "",
                    "left": minutes}
        return scan, live

    def tuner_status(self):
        if time.monotonic() - self.status_at >= 5:
            self.status_at = time.monotonic()
            try:
                slots = self.status_reader().get("slots", [])
                busy = sum(1 for slot in slots if slot.get("state") in ("starting", "streaming", "closing"))
                bad = sum(1 for slot in slots if slot.get("state") == "quarantined")
                self.tuner_text = (f"Tuner service ready  {len(slots)} tuners  {busy} busy"
                                   + (f"  {bad} QUARANTINED" if bad else ""))
            except (OSError, ValueError, AttributeError):
                self.tuner_text = "Tuner service is not running"
        return self.tuner_text

    def close(self):
        self.stop()
        if self.scanner is not None:
            self.scanner.cancel.set()
