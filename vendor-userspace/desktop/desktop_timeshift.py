"""Live pause buffer (docs/RECORDING_SPEC.md, Live pause), after Phoenix DVR's Timeshift.

The live session's drain thread appends the /live stream to live.ts. Old data is released
with fallocate(PUNCH_HOLE | KEEP_SIZE), so file offsets, and therefore the player's
positions and the growing NAV index, stay valid while disk or RAM use stays bounded.
"""
import ctypes
import os
from pathlib import Path
import threading
import time

FALLOC_PUNCH = 0x03  # FALLOC_FL_KEEP_SIZE | FALLOC_FL_PUNCH_HOLE
SWITCH_BACK_MS = 1500  # the paused picture is this far before the moment Play was pressed
MIN_LAG_MS = 10000  # the buffer plays smoothly only this far behind live (Phoenix, Nov 2026)
LIVE_EDGE_MS = 2500  # back to the tuner when playing this close to live, after a pause
JUMP_LIVE_MS = 15000  # fast forward pressed this close to live jumps straight to live
READY_MS = 4000  # pause is offered once the buffer holds this much (and is indexed)


def punch_hole(fd, length):
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        fallocate = libc.fallocate64 if hasattr(libc, "fallocate64") else libc.fallocate
    except (OSError, AttributeError):
        return False
    fallocate.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_longlong, ctypes.c_longlong]
    return fallocate(fd, FALLOC_PUNCH, 0, length) == 0


def mem_available_mib(path=Path("/proc/meminfo")):
    try:
        for line in path.read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        pass
    return 0


class PauseBuffer:
    def __init__(self, folder, *, keep_seconds, keep_bytes, max_bytes, step,
                 punch=punch_hole, clock=time.time, log=print):
        self.folder = Path(folder)
        self.ts, self.nav = self.folder / "live.ts", self.folder / "live.nav"
        self.keep_seconds, self.keep_bytes = keep_seconds, keep_bytes
        self.max_bytes, self.step = max_bytes, step
        self.punch, self.clock, self.log = punch, clock, log
        self.lock = threading.Lock()
        self.out = None
        self.started_at = None
        self.written = self.freed = 0
        self.marks = []  # (time, bytes written), oldest first
        self.full = False

    def named(self, name):
        """Use <name>.ts / <name>.nav (two buffers: live TV and the last channel)."""
        self.ts, self.nav = self.folder / f"{name}.ts", self.folder / f"{name}.nav"
        return self

    def open(self):
        self.folder.mkdir(parents=True, exist_ok=True)
        self.remove()
        self.out = open(self.ts, "wb")
        self.started_at, self.written, self.freed, self.marks, self.full = None, 0, 0, [], False

    def write(self, data):
        """Called from the drain thread. Returns False once the buffer stopped."""
        with self.lock:
            if self.out is None or self.full:
                return False
            if self.started_at is None:
                self.started_at = self.clock()
            try:
                self.out.write(data)
                self.out.flush()
            except OSError:  # disk or RAM full: keep live TV, stop buffering
                self.full = True
                self.log("TIMESHIFT_WRITE_FAILED", flush=True)
                return False
            self.written += len(data)
            if not self.marks or self.written - self.marks[-1][1] >= self.step:
                self.marks.append((self.clock(), self.written))
                self._trim()
            if self.written - self.freed >= self.max_bytes:
                self.full = True
                self.log(f"TIMESHIFT_FULL BYTES={self.written}", flush=True)
                return False
            return True

    def _trim(self):
        limit = self.clock() - self.keep_seconds
        upto = max(0, self.written - self.keep_bytes)
        while self.marks and self.marks[0][0] < limit:
            upto = max(upto, self.marks.pop(0)[1])
        upto -= upto % self.step
        if upto > self.freed:
            if self.punch(self.out.fileno(), upto):
                self.freed = upto
            else:
                self.log("TIMESHIFT_TRIM_UNSUPPORTED", flush=True)
                self.punch = lambda fd, length: False
                self.full = self.written >= self.keep_bytes  # cannot roll: stop at the cap

    def buffered_ms(self, at=None):
        if self.started_at is None:
            return 0
        return max(0, int(((at or self.clock()) - self.started_at) * 1000))

    def earliest_ms(self):
        """Oldest position still held (rolling window)."""
        if not self.written or not self.freed:
            return 0
        return int(self.buffered_ms() * self.freed / self.written) + 2000

    def ready(self):
        try:
            indexed = self.nav.stat().st_size > 0
        except OSError:
            indexed = False
        return indexed and self.buffered_ms() >= READY_MS and not self.full

    def remove(self):
        for path in (self.ts, self.nav):
            try:
                path.unlink()
            except OSError:
                pass

    def close(self):
        with self.lock:
            if self.out is not None:
                try:
                    self.out.close()
                except OSError:
                    pass
                self.out = None
        self.remove()


def buffer_factory(mode, chroot, *, log=print):
    """A PauseBuffer for this recorder mode, or None when pause is unavailable."""
    if mode == "hdd":
        folder = Path(chroot) / "media/hdd/JoshBox/timeshift"
        return lambda: PauseBuffer(folder, keep_seconds=4 * 3600, keep_bytes=24 << 30,
                                   max_bytes=24 << 30, step=64 << 20, log=log)
    if mem_available_mib() < 256:
        log("TIMESHIFT_UNAVAILABLE low memory", flush=True)
        return None
    folder = Path(chroot) / "tmp/timeshift"
    return lambda: PauseBuffer(folder, keep_seconds=4 * 3600, keep_bytes=64 << 20,
                               max_bytes=1 << 30, step=16 << 20, log=log)


class PauseWatch:
    """Decides when buffer playback returns to the live tuner (fed with player status).

    Nothing is skipped (owner, 2026-12-09: "skips the end section and you miss some of the
    live tv"). After a pause, playback carries on from the paused point however close to
    live it is. Fast forward runs into the end of the buffer, where the player drops to
    normal speed by itself (timeshifting end-of-stream action); only then, playing at
    normal speed within LIVE_EDGE_MS of live, does the tuner take over. Pressing fast
    forward when already within JUMP_LIVE_MS of live is a request to jump to live."""

    def __init__(self):
        self.near = 0
        self.fast = False
        self.ff_from = None  # lag when fast forward began

    def go_live(self, status, buffered_ms):
        if status is None:
            return False
        lag = buffered_ms - status.pos
        fast = status.rate > 1000
        if fast and not self.fast:
            self.ff_from = lag
        self.fast = fast
        if fast:
            self.near = 0
            return self.ff_from is not None and self.ff_from < JUMP_LIVE_MS
        if status.paused or status.rate != 1000:
            self.near = 0
            return False
        self.near = self.near + 1 if lag < LIVE_EDGE_MS else 0
        return self.near >= 3
