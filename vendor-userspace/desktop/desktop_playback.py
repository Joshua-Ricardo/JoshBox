"""Single-process playback lifecycle for the existing Phoenix hardware player."""
from dataclasses import dataclass
import json
from pathlib import Path
import os
import subprocess
import time

from desktop_media import confined_file, present_pmt

# Inside the chroot; see fetch-pat.c.
PAT_SHIM = "/tmp/fetch-pat.so"
SAVE_EVERY = 15  # seconds between resume-mark saves while playing
WATCHED_MS = 60000  # in the last 5% (at most this), a recording counts as finished
MAX_MARKS = 2000


@dataclass(frozen=True)
class Status:
    pos: int
    rate: int
    bytes_read: int
    state: int = -1  # NEXUS_PlaybackState: 1 playing, 2 paused

    @property
    def paused(self):
        return self.state == 2 or self.rate == 0

    @classmethod
    def read(cls, path):
        try:
            with path.open("r", encoding="ascii") as source:
                line = source.read(513)
            if len(line) > 512:
                return None
            fields = dict(field.split("=", 1) for field in line.split())
            status = cls(int(fields["POS"]), int(fields["RATE"]), int(fields["BYTES"]),
                         int(fields.get("STATE", -1)))
            return status if status.pos >= 0 and status.bytes_read >= 0 else None
        except (OSError, KeyError, ValueError):
            return None


@dataclass(frozen=True)
class PlaybackEvent:
    kind: str
    elapsed: float
    returncode: int | None = None


def stop(process):
    if process is not None and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=2)


class Playback:
    def __init__(self, chroot, media_root, command, *, spawn=subprocess.Popen,
                 clock=time.monotonic, state_file=None, indexer=None, sleep=time.sleep):
        self.chroot = Path(chroot).resolve()
        roots = media_root if isinstance(media_root, (list, tuple)) else (media_root,)
        self.media_roots = tuple(Path(root).resolve() for root in roots)
        if not all(root.is_relative_to(self.chroot) for root in self.media_roots):
            raise ValueError("Media root must be inside the playback chroot")
        self.media_root = self.media_roots[0]
        self.command = command
        self.spawn = spawn
        self.clock = clock
        self.status_path = self.chroot / "tmp/player-status"
        self.process = self.recording = self.status = None
        # Resume marks: {"path|size|mtime_ns": ms}. state_file is the only thing written,
        # and only when given; media files are never written.
        self.state_file = Path(state_file) if state_file else None
        self.resume = self._load()
        self.saved = 0.0
        self.started = 0.0
        self.has_data = False
        self.media_key = None
        # Growing files (docs/RECORDING_SPEC.md): `mkindex -follow` while they play.
        self.indexer = indexer
        self.sleep = sleep
        self.follower = None
        self.growing_nav = None
        self.buffer = False  # playing the live pause buffer

    def _load(self):
        try:
            with self.state_file.open("rb") as source:
                data = json.loads(source.read(1 << 20))
            return {key: value for key, value in data.items()
                    if isinstance(key, str) and type(value) is int and 0 < value <= 0x7fffffff}
        except (AttributeError, OSError, ValueError):
            return {}

    def _save(self):
        if self.state_file is None:
            return
        marks = dict(list(self.resume.items())[-MAX_MARKS:])
        temporary = self.state_file.with_name(self.state_file.name + ".new")
        try:
            temporary.write_text(json.dumps(marks, sort_keys=True), encoding="utf-8")
            os.replace(temporary, self.state_file)
        except OSError:
            pass

    @staticmethod
    def key(path):
        target = Path(path).resolve(strict=True)
        stat_result = target.stat()
        return f"{target}|{stat_result.st_size}|{stat_result.st_mtime_ns}"

    def resume_for(self, recording):
        """The saved position in ms for a recording that can seek (has an index)."""
        if recording.index is None:
            return None
        try:
            return self.resume.get(self.key(recording.path))
        except (OSError, RuntimeError):
            return None

    def _mark(self, position):
        if not (self.recording and self.recording.index and position and position.bytes_read):
            return
        duration = self.recording.duration_ms
        if duration is not None and position.pos >= duration - min(WATCHED_MS, duration // 20):
            self.resume.pop(self.media_key, None)
        elif 1000 <= position.pos <= 0x7fffffff:
            self.resume.pop(self.media_key, None)  # keep most recent last
            self.resume[self.media_key] = position.pos

    def forget(self, path):
        """Drop the resume mark of a deleted recording."""
        prefix = str(Path(path).resolve()) + "|"
        stale = [key for key in self.resume if key.startswith(prefix)]
        for key in stale:
            del self.resume[key]
        if stale:
            self._save()

    def _timeshift_command(self):
        """The player command with -timeshift (wait for more data at end of file)."""
        return list(self.command) + ["-timeshift"]

    def _wait_for_index(self, nav, seconds=5.0):
        waited = 0.0
        while waited < seconds:
            try:
                if nav.stat().st_size > 0:
                    return True
            except OSError:
                pass
            if self.follower is not None and self.follower.poll() is not None:
                return False
            self.sleep(0.1)
            waited += 0.1
        return False

    def _stop_follower(self):
        if self.follower is not None:
            from desktop_index import stop_group
            stop_group(self.follower)
            self.follower = None
        if self.growing_nav is not None:
            self.growing_nav.unlink(missing_ok=True)
            self.growing_nav = None

    def start_buffer(self, ts, nav, start_ms, paused=True):
        """Live pause: play the growing buffer from start_ms, paused once a picture is up.
        The player then owns the remote; nothing is saved as a resume mark."""
        if self.process is not None:
            return False
        environment = os.environ.copy()
        for key in ("LD_PRELOAD", "FETCH_PAT_FILE", "FETCH_PMT_PID", "PLAYER_DURATION_MS",
                    "PLAYER_FINISH_AT_END"):
            environment.pop(key, None)
        environment.update(PLAYER_START_MS=str(max(0, int(start_ms))))
        if paused:
            environment["PLAYER_PAUSE_AFTER_START"] = "1"
        arguments = self._timeshift_command() + ["/" + Path(ts).relative_to(self.chroot).as_posix(),
                                                 "/" + Path(nav).relative_to(self.chroot).as_posix()]
        self.status_path.unlink(missing_ok=True)
        self.process = self.spawn(arguments, stdin=subprocess.DEVNULL, env=environment)
        self.recording, self.media_key, self.status, self.has_data = None, None, None, False
        self.buffer = True
        self.started = self.saved = self.clock()
        return True

    def start(self, recording, from_start=False):
        if self.process is not None:
            return False
        root = next((root for root in self.media_roots
                     if Path(recording.path).resolve().is_relative_to(root)), self.media_root)
        target = recording.verify(root)
        index = confined_file(recording.index, root) if recording.index else None
        stat_result = target.stat()
        media_key = f"{target}|{stat_result.st_size}|{stat_result.st_mtime_ns}"
        self.status_path.unlink(missing_ok=True)
        environment = os.environ.copy()
        for key in ("PLAYER_FINISH_AT_END", "PLAYER_PAUSE_AFTER_START",
                    "PLAYER_DURATION_MS", "PLAYER_START_MS", "LD_PRELOAD",
                    "FETCH_PAT_FILE", "FETCH_PMT_PID"):
            environment.pop(key, None)
        if recording.duration_ms is not None:
            environment["PLAYER_DURATION_MS"] = str(recording.duration_ms)
        argument = "/" + target.relative_to(self.chroot).as_posix()
        arguments = self.command + [argument]
        if getattr(recording, "growing", False):
            # In progress: follow the end of the file and index it as it grows.
            arguments = self._timeshift_command() + [argument]
            if self.indexer is not None and index is None:
                nav = target.with_name(target.name + ".nav.growing")
                nav.unlink(missing_ok=True)
                self.follower = self.indexer.follow(target, nav)
                if self.follower is not None:
                    self.growing_nav = nav
                    if self._wait_for_index(nav):
                        index = nav
                    else:
                        self._stop_follower()
        pmt = present_pmt(target)
        if pmt is not None and (self.chroot / PAT_SHIM.lstrip("/")).is_file():
            environment.update(LD_PRELOAD=PAT_SHIM, FETCH_PAT_FILE=argument,
                               FETCH_PMT_PID=str(pmt))
        if index is not None:
            arguments.append("/" + index.relative_to(self.chroot).as_posix())
            resume = None if from_start or self.growing_nav else self.resume.get(media_key)
            if resume:
                environment["PLAYER_START_MS"] = str(resume)
        try:
            process = self.spawn(arguments, stdin=subprocess.DEVNULL, env=environment)
        except OSError:
            self._stop_follower()
            raise
        self.process, self.recording = process, recording
        self.buffer = False
        self.started = self.saved = self.clock()
        self.media_key = media_key
        self.status = None
        self.has_data = False
        return True

    def poll(self):
        if self.process is None:
            return None
        elapsed = self.clock() - self.started
        result = self.process.poll()
        if result is not None:
            if result == 0 and self.media_key and self.resume.pop(self.media_key, None) is not None:
                self._save()
            self._stop_follower()
            self.process = self.recording = self.status = None
            self.buffer = False
            return PlaybackEvent("ended" if result == 0 else "failed", elapsed, result)
        self.status = Status.read(self.status_path)
        if self.has_data and self.clock() - self.saved >= SAVE_EVERY:
            self.saved = self.clock()
            before = dict(self.resume)
            self._mark(self.status)
            if self.resume != before:
                self._save()
        if not self.has_data and self.status is not None and self.status.bytes_read:
            self.has_data = True
            return PlaybackEvent("data", elapsed)
        if not self.has_data and elapsed >= 8:
            self.stop()
            return PlaybackEvent("timeout", elapsed)
        return None

    def stop(self):
        position = Status.read(self.status_path) if self.process is not None else None
        before = dict(self.resume)
        self._mark(position)
        if self.resume != before:
            self._save()
        stop(self.process)
        self._stop_follower()
        self.process = self.recording = self.status = None
        self.buffer = False
