"""Broadcom NAV indexes for JoshBox recordings (docs/RECORDING_SPEC.md, Trick modes).

Runs the Phoenix DVR release 36 `mkindex` (GPL-3.0, source dvr/source/player/mkindex.c
at 9b40ee1e; binary pinned by SHA-256 in tools/build_usb_payload.py) inside the vendor
chroot. Only files under the JoshBox DVR roots are indexed; stock recordings already
have their own .nav files and are never touched.
"""
import json
import os
from pathlib import Path
import signal
import subprocess
import threading
import time

MKINDEX = "/tmp/mkindex"
LIBRARIES = "/lib:/opt/tuner-libs:/opt/stock-extra"  # the player's library path
SETTLE_SECONDS = 180  # a file this recently changed is probably still recording
MIN_BYTES = 1 << 20
INTERVAL = 60


def sidecar_path(ts):
    return ts.with_name(ts.name + ".json")


def read_sidecar(ts):
    try:
        data = json.loads(sidecar_path(ts).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def mark_indexed(ts):
    data = read_sidecar(ts)
    if data is None:
        return False
    data["index_verified"] = True
    out = sidecar_path(ts)
    temporary = out.with_name(out.name + ".new")
    temporary.write_text(json.dumps(data, indent=1), encoding="utf-8")
    os.replace(temporary, out)
    return True


def stop_group(process, grace=2):
    if process is None or process.poll() is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        process.terminate()
    try:
        process.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            process.kill()
        process.wait(timeout=2)


class Indexer:
    """Indexes finished DVR recordings one at a time, never while something plays."""

    def __init__(self, chroot, roots, *, busy=lambda: False, run=subprocess.run,
                 popen=subprocess.Popen, clock=time.time, log=print):
        self.chroot = Path(chroot)
        self.roots = [Path(root) for root in roots]
        self.busy = busy
        self.run_command = run
        self.popen = popen
        self.clock = clock
        self.log = log
        self.failed = set()
        self.enabled = None  # None until probed
        self.done = 0
        self.state = "Indexer starting"
        self.stop_event = threading.Event()
        self.thread = None

    def command(self, *arguments, nice=10):
        return ["nice", "-n", str(nice), "chroot", str(self.chroot), "/lib/ld-linux-armhf.so.3",
                "--library-path", LIBRARIES, MKINDEX, *arguments]

    @staticmethod
    def environment(**extra):
        environment = {k: v for k, v in os.environ.items() if k not in ("LD_PRELOAD", "LD_LIBRARY_PATH")}
        environment.update(extra)
        return environment

    def inside(self, path):
        return "/" + Path(path).relative_to(self.chroot).as_posix()

    def probe(self):
        """True when mkindex is staged and every vendor symbol it needs resolves."""
        if not (self.chroot / MKINDEX.lstrip("/")).is_file():
            self.enabled, self.state = False, "Indexer not installed"
            self.log("INDEX_DISABLED not installed", flush=True)
            return False
        try:
            result = self.run_command(self.command(), stdin=subprocess.DEVNULL, capture_output=True,
                                      text=True, timeout=30, env=self.environment(LD_BIND_NOW="1"))
            ok = result.returncode == 2 and "usage: mkindex" in (result.stdout or "")
            detail = (result.stdout or result.stderr or "").strip().splitlines()[-1:] or [""]
        except (OSError, subprocess.SubprocessError) as error:
            ok, detail = False, [error.__class__.__name__]
        self.enabled = ok
        self.state = "Indexer ready" if ok else "Indexer unavailable on this firmware"
        self.log("INDEX_READY" if ok else f"INDEX_DISABLED {detail[0][:160]}", flush=True)
        return ok

    def candidates(self):
        for root in self.roots:
            if root.is_dir():
                yield from sorted(root.glob("*.ts"))
                yield from sorted(root.glob("*/*.ts"))

    def pending(self):
        now = self.clock()
        todo = []
        for ts in self.candidates():
            try:
                if ts.is_symlink():
                    continue
                info = ts.stat()
                if info.st_size < MIN_BYTES or now - info.st_mtime < SETTLE_SECONDS:
                    continue
                if (str(ts), info.st_size, info.st_mtime_ns) in self.failed:
                    continue
                data = read_sidecar(ts)
                if data is None:  # Tvheadend writes the sidecar when the recording ends
                    continue
                nav = ts.with_suffix(".nav")
                if (data.get("index_verified") is True and nav.is_file()
                        and nav.stat().st_mtime >= info.st_mtime):
                    continue
                todo.append(ts)
            except OSError:
                continue
        return todo

    def index_one(self, ts):
        nav = ts.with_suffix(".nav")
        temporary = nav.with_name(nav.name + ".tmp")
        info = ts.stat()
        started = time.monotonic()
        try:
            result = self.run_command(self.command(self.inside(ts), self.inside(temporary)),
                                      stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                      timeout=3600, env=self.environment())
            ok = result.returncode == 0 and temporary.is_file() and temporary.stat().st_size > 0
            detail = (result.stdout or "").strip().splitlines()[-1:] or [""]
        except (OSError, subprocess.SubprocessError) as error:
            ok, detail = False, [error.__class__.__name__]
        if ok:
            os.replace(temporary, nav)
            mark_indexed(ts)
            self.done += 1
            self.log(f"INDEX_DONE SECONDS={time.monotonic() - started:.0f}", flush=True)
        else:
            temporary.unlink(missing_ok=True)
            self.failed.add((str(ts), info.st_size, info.st_mtime_ns))
            self.log(f"INDEX_FAILED {detail[0][:160]}", flush=True)
        return ok

    def pass_once(self):
        if self.enabled is None:
            self.probe()
        if not self.enabled:
            return 0
        count = 0
        for ts in self.pending():
            while self.busy():
                if self.stop_event.wait(5):
                    return count
            if self.stop_event.is_set():
                return count
            self.state = "Indexing a new recording"
            count += self.index_one(ts)
        self.state = f"Indexer ready   {self.done} indexed" if self.done else "Indexer ready"
        return count

    def follow(self, ts, nav):
        """`mkindex -follow` for a growing file (recording in progress or live buffer).
        Returns the process (its own group) or None when indexing is unavailable."""
        if self.enabled is None:
            self.probe()
        if not self.enabled:
            return None
        # Normal priority: live pause and FF/RW need the index to keep up with the stream.
        return self.popen(self.command("-follow", self.inside(ts), self.inside(nav), nice=0),
                          stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, start_new_session=True, env=self.environment())

    def start(self):
        def loop():
            while not self.stop_event.is_set():
                try:
                    self.pass_once()
                except Exception as error:  # keep the desktop alive; report and retry
                    self.log(f"INDEX_ERROR {error.__class__.__name__}", flush=True)
                if self.stop_event.wait(INTERVAL):
                    return
        self.thread = threading.Thread(target=loop, daemon=True)
        self.thread.start()

    def close(self):
        self.stop_event.set()
