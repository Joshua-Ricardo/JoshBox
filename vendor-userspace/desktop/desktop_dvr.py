"""Tvheadend DVR state for the desktop: recordings in progress, file -> entry mapping,
deletion and the front-panel recording LED (docs/RECORDING_SPEC.md)."""
from http.client import HTTPConnection, HTTPException
from pathlib import Path
import threading
import time

MANAGER = ("127.0.0.1", 9990)


def manager_get(path, timeout=6):
    """GET a tuner manager control path; returns (status, body) or None."""
    connection = HTTPConnection(*MANAGER, timeout=timeout)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        return response.status, response.read(256)
    except (OSError, HTTPException):
        return None
    finally:
        connection.close()


class DvrMonitor:
    """Polls Tvheadend every `interval` seconds in a thread. snapshot() never blocks."""

    def __init__(self, backend, backend_error, *, led=None, interval=20, log=print):
        self.backend = backend
        self.backend_error = backend_error
        self.led = led if led is not None else (lambda state: manager_get(f"/led/recording/{state}"))
        self.interval = interval
        self.log = log
        self.lock = threading.Lock()
        self.active = ()  # dicts: uuid, title, show, channel, filename, stop
        self.entries = {}  # resolved filename -> (uuid, sched_status)
        self.led_state = None
        self.ok = False
        self.stop_event = threading.Event()
        self.thread = None

    def refresh(self):
        try:
            upcoming = self.backend.scheduled(limit=500)
            finished = self.backend.recordings(limit=2000)
        except self.backend_error:
            with self.lock:
                self.ok = False
            return False
        active, entries = [], {}
        for row in list(upcoming) + list(finished):
            uuid, filename = row.get("uuid"), row.get("filename")
            if not isinstance(uuid, str) or not isinstance(filename, str) or not filename:
                continue
            status = row.get("sched_status", "")
            entries[str(Path(filename))] = (uuid, status)
            if status == "recording":
                title = row.get("disp_title") or row.get("title") or Path(filename).stem
                active.append({"uuid": uuid, "title": str(title)[:240], "filename": filename,
                               "channel": str(row.get("channelname") or row.get("channelName") or "")[:80],
                               "subtitle": str(row.get("disp_subtitle") or "")[:240],
                               "stop": row.get("stop"),
                               "start": (row.get("start_real") if type(row.get("start_real")) is int
                                         else row.get("start") if type(row.get("start")) is int else None)})
        with self.lock:
            self.active, self.entries, self.ok = tuple(active), entries, True
        state = "on" if active else "off"
        if state != self.led_state:
            self.led_state = state
            self.led(state)
            self.log(f"DVR_LED {state}", flush=True)
        return True

    def snapshot(self):
        with self.lock:
            return self.active, dict(self.entries)

    def entry_for(self, path):
        with self.lock:
            return self.entries.get(str(Path(path)))

    def delete(self, path):
        """Stop (if recording) and remove the Tvheadend entry that owns `path`."""
        entry = self.entry_for(path)
        if entry is None:
            self.refresh()
            entry = self.entry_for(path)
        if entry is None:
            return False
        uuid, status = entry
        try:
            if status == "recording":
                self.backend.api("dvr/entry/stop", uuid=uuid)
            self.backend.api("dvr/entry/remove", uuid=uuid)
        except (self.backend_error, ValueError):
            return False
        self.refresh()
        return True

    def start(self):
        def loop():
            while not self.stop_event.is_set():
                self.refresh()
                if self.stop_event.wait(self.interval):
                    return
        self.thread = threading.Thread(target=loop, daemon=True)
        self.thread.start()

    def close(self):
        self.stop_event.set()


def forget_files(ts):
    """After Tvheadend removed a recording: drop our own index and sidecar beside it."""
    ts = Path(ts)
    for path in (ts.with_suffix(".nav"), ts.with_name(ts.name + ".json"),
                 ts.with_name(ts.name + ".nav.growing")):
        try:
            path.unlink()
        except OSError:
            pass
