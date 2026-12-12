#!/usr/bin/env python3
"""Bounded loopback/RAM launcher for an already booted Fetch diagnostic."""

import argparse
import fcntl
import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

# python3 -I leaves the script's folder off sys.path: add the bundle (pvr/ is inside it),
# then the repository root for the repository layout.
sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    from pvr import settings as owner_settings
except ImportError:  # repository layout
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from pvr import settings as owner_settings


VENDOR = Path("/tmp/fetch-tuner")
WORK = Path("/tmp/joshbox-state")
BUNDLE = Path(__file__).resolve().parent


def backing_filesystem(path, mounts=Path("/proc/mounts")):
    target = path.resolve()
    parents = set(target.parents) | {target}
    matches = []
    for line in mounts.read_text().splitlines():
        _, path, kind, *_ = line.split()
        mount = Path(path.replace(r"\040", " "))
        if mount in parents:
            matches.append((len(mount.parts), kind))
    return max(matches)[1] if matches else None


@dataclass
class Service:
    name: str
    argv: list
    environment: dict
    process: subprocess.Popen | None = None
    failures: int = 0
    retry: float = 0

    def tick(self, now, state, retries):
        if self.process is not None:
            status = self.process.poll()
            if status is None:
                return
            self.stop()
            print(f"{self.name} exited {status}", flush=True)
            self.failures = retries + 1 if status == 0 else self.failures + 1
            self.retry = now + 2
        if self.failures > retries or now < self.retry:
            return
        try:
            with (state / f"{self.name}.log").open("ab") as log:
                self.process = subprocess.Popen(
                    self.argv, env=self.environment, cwd=state,
                    stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
        except OSError as exc:
            self.failures += 1
            self.retry = now + 2
            print(f"{self.name} launch failed with errno {exc.errno}", flush=True)
            return
        print(f"{self.name} started", flush=True)

    def stop(self):
        if self.process is None:
            return
        process, self.process = self.process, None
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        finally:
            # A failed parent may have left children in its own process group.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


HDD_MOUNT = "/tmp/fetch-tuner/media/hdd"
STATE_MOUNT = "/mnt/fl-state"


def removable(device):
    name = device.removeprefix("/dev/")
    if not (name.startswith("sd") and len(name) == 4 and name[3] == "1"):
        return False
    try:
        return (Path("/sys/block") / name[:3] / "removable").read_text().strip() == "1"
    except OSError:
        return False


def storage_mounts_allowed(mounts, hdd=False, hdd_rw=False):
    """Allow no internal storage, except (for the desktop) the original HDD
    mounted read-only without log recovery at the player's media path, or, with
    the owner's recorder approval (init.sh checks the marker), read-write there."""
    for line in mounts.splitlines():
        fields = line.split()
        if len(fields) < 4 or not fields[0].startswith(("/dev/mmcblk", "/dev/sd")):
            continue
        options = fields[3].split(",")
        if hdd and fields[:3] == ["/dev/sda1", HDD_MOUNT, "xfs"] \
                and options[0] == "ro" and "norecovery" in options:
            continue
        if hdd_rw and fields[:3] == ["/dev/sda1", HDD_MOUNT, "xfs"] and options[0] == "rw" \
                and {"nodev", "nosuid", "noexec"} <= set(options):
            continue
        # The JoshBox USB stick, for resume positions (see init.sh).
        if fields[1:3] == [STATE_MOUNT, "vfat"] and removable(fields[0]):
            continue
        return False
    return True


def desktop_services(mode, pvr=False, recorder=False, share=False):
    environment = dict(os.environ)
    if mode == "off":
        return []
    if mode == "http":
        return [Service("web-desktop", [sys.executable, "-I", str(BUNDLE / "serve.py")], environment)]
    if not (VENDOR / "tmp/nxserver_ipc").is_socket():
        raise ValueError("The NEXUS server socket is missing")
    if "nxserver_ipc" not in Path("/proc/net/unix").read_text():
        raise ValueError("The NEXUS server socket has no live owner")
    for name in ("fetch-surface", "nx-remote", "phoenix-player"):
        if not (VENDOR / "tmp" / name).is_file():
            raise ValueError(f"Missing staged {name}")
    argv = [sys.executable, "-I", str(BUNDLE / "native.py")]
    if recorder:
        argv += ["--recorder", recorder]
    elif pvr:
        argv.append("--tvheadend")
    if share:
        argv.append("--share")
    return [Service("native-desktop", argv, environment)]


def state_directory():
    """HDD, then stick, then RAM (pvr/settings.py)."""
    return owner_settings.state_directory(ram=WORK)


def recorder_paths(mode):
    """(Tvheadend config, recordings) for a recorder mode; see docs/RECORDING_SPEC.md."""
    if mode == "hdd":
        base = VENDOR / "media/hdd/JoshBox"
        return base / "tvheadend", base / "recordings"
    return WORK / "tvh-config", VENDOR / "media/ram-recordings"


def recorder(mode):
    config, recordings = recorder_paths(mode)
    argv = [sys.executable, "-I", str(BUNDLE / "pvr/recorder.py"), "run",
            "--state", str(state_directory()), "--recordings", str(recordings),
            "--mode", mode, "--free-mib", "20480" if mode == "hdd" else "64",
            "--tvh-config", str(config)]
    return Service("recorder", argv, dict(os.environ))


def share(hdd_logs=None):
    """Read-only home-network sharing of recordings (share_server.py; Settings turns it off),
    plus logs and status at http://joshbox.local/logs/ and /status.json."""
    argv = [sys.executable, "-I", str(BUNDLE / "share_server.py"), "--state", str(state_directory()),
            "--root", str(VENDOR / "media/hdd/JoshBox/recordings"),
            "--root", str(VENDOR / "media/ram-recordings"), "--stock-hdd", str(VENDOR / "media/hdd")]
    if hdd_logs is not None:
        argv += ["--logs", str(hdd_logs)]
    argv += ["--stick-logs", str(Path(STATE_MOUNT) / "joshbox-state/logs")]
    argv += ["--update-script", str(BUNDLE / "pvr/update.py"), "--stick", STATE_MOUNT]
    if hdd_logs is not None:
        argv += ["--download", str(hdd_logs.parent / "updates"), "--uploads", str(hdd_logs.parent / "uploads")]
    for source in LOGS:
        argv += ["--live-log", source]
    return Service("share", argv, dict(os.environ))


def tvheadend(state, config=None, hdd=False):
    root = state / "tvh-root"
    config = state / "tvh-config" if config is None else config
    binary = root / "usr/bin/tvheadend"
    lean_loader = root / "lib/ld-linux-armhf.so.3"
    loader = lean_loader if lean_loader.is_file() else root / "lib/ld-musl-armhf.so.1"
    if not binary.is_file() or not loader.is_file() or not config.is_dir():
        raise ValueError("Stage the reviewed ARMv7 Tvheadend root and fixture config first")
    if any(backing_filesystem(path) != "tmpfs" for path in (binary, loader)):
        raise ValueError("Tvheadend root must remain on tmpfs")
    if backing_filesystem(config) != ("xfs" if hdd else "tmpfs"):
        raise ValueError("Tvheadend config must be on tmpfs, or on the approved HDD in hdd mode")
    environment = dict(os.environ, DBUS_SYSTEM_BUS_ADDRESS=f"unix:path={state}/unavailable-dbus")
    environment.pop("LD_LIBRARY_PATH", None)
    argv = [str(loader), "--library-path", f"{root}/lib:{root}/usr/lib", str(binary),
            "-S", "-c", str(config), "-b", "127.0.0.1", "--http_port", "9981",
            "--htsp_port", "9982"]
    if loader != lean_loader:
        argv.extend(("-a", "-1", "--nosatipcli", "--satip_rtsp", "-1"))
    return Service("tvheadend", argv, environment)


LOGS = ("/tmp/joshbox-state/native-desktop.log", "/tmp/recording-stage/desktop.log",
        "/tmp/fetch-tuner/tmp/manager.log", "/tmp/joshbox-network.log",
        "/tmp/joshbox-state/tvheadend.log", "/tmp/joshbox-state/recorder.log",
        "/tmp/joshbox-state/share.log", "/tmp/joshbox-boot.log",
        "/tmp/fetch-tuner/tmp/nx.log",  # NEXUS server: CEC driver messages (2026-12-11)
        "/tmp/joshbox-splash.log")
LOG_BYTES = 256 * 1024


def memory_line(services, meminfo=Path("/proc/meminfo")):
    """One line for memory.log: free RAM, RAM-disk use and each service's resident size."""
    fields = {}
    try:
        for line in meminfo.read_text().splitlines():
            key, _, value = line.partition(":")
            fields[key] = int(value.split()[0]) // 1024
    except (OSError, ValueError, IndexError):
        pass
    parts = [time.strftime("%Y-%m-%dT%H:%M:%S"),
             *(f"{k}={fields[k]}M" for k in ("MemTotal", "MemAvailable", "Shmem", "Cached") if k in fields)]
    for service in services:
        if service.process is None:
            continue
        try:
            for line in Path(f"/proc/{service.process.pid}/status").read_text().splitlines():
                if line.startswith("VmRSS:"):
                    parts.append(f"{service.name}={int(line.split()[1]) // 1024}M")
        except (OSError, ValueError):
            pass
    return " ".join(parts) + "\n"


class LogCopier:
    """Copy bounded log tails (and a memory line) to the stick and, in HDD mode, to
    JoshBox/logs on the HDD (served at http://joshbox.local/logs/) every minute. After
    an automatic boot the serial console is silent, so these are the only diagnostics."""

    def __init__(self, target, services, every=60, sources=LOGS, extra=()):
        self.targets = [t for t in (target, *extra) if t is not None]
        self.target = target
        self.services, self.every, self.sources = services, every, sources
        self.due = time.monotonic() + 20

    def flush(self):
        """Copy now (the supervisor is stopping: a restart must not lose the last minute)."""
        self.due = 0.0
        self.tick(time.monotonic())

    def tick(self, now):
        if now < self.due or not self.targets:
            return
        self.due = now + self.every
        line = memory_line(self.services)
        for target in self.targets:
            try:
                target.mkdir(exist_ok=True)
                with (target / "memory.log").open("a") as memory:
                    memory.write(line)
                for source in map(Path, self.sources):
                    if not source.is_file():
                        continue
                    with source.open("rb") as handle:
                        handle.seek(max(0, source.stat().st_size - LOG_BYTES))
                        data = handle.read(LOG_BYTES)
                    temporary = target / (source.name + ".new")
                    temporary.write_bytes(data)
                    os.replace(temporary, target / source.name)
            except OSError as exc:
                print(f"log copy failed with errno {exc.errno}", flush=True)


HDD_LOGS = VENDOR / "media/hdd/JoshBox/logs"


def start_hdd_logs(path=HDD_LOGS):
    """JoshBox/logs on the HDD for this boot; the last boot's set moves to previous/."""
    try:
        if not path.parent.is_dir():
            return None
        path.mkdir(mode=0o755, exist_ok=True)
        previous = path / "previous"
        previous.mkdir(mode=0o755, exist_ok=True)
        for old in previous.iterdir():
            if old.is_file():
                old.unlink()
        for log in path.iterdir():
            if log.is_file():
                os.replace(log, previous / log.name)
        return path
    except OSError as exc:
        print(f"HDD logs unavailable (errno {exc.errno})", flush=True)
        return None


def log_target(hdd_logs=None):
    """Logs go to the stick only when the HDD cannot hold them."""
    if hdd_logs is not None:
        return None
    usb = Path(STATE_MOUNT) / "joshbox-state"
    return usb / "logs" if usb.is_dir() else None


def run(services, state, limit, retries=2, copier=None):
    end = float("inf") if limit is None else time.monotonic() + limit
    try:
        while time.monotonic() < end:
            now = time.monotonic()
            for service in services:
                service.tick(now, state, retries)
            if copier is not None:
                copier.tick(now)
            if all(s.process is None and s.failures > retries for s in services):
                break
            time.sleep(0.2)
    finally:
        for service in reversed(services):
            service.stop()
        if copier is not None:
            copier.flush()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--desktop", choices=("off", "http", "native"), default="off")
    parser.add_argument("--tvheadend", action="store_true")
    parser.add_argument("--pvr-client", action="store_true",
                        help="connect the desktop to an already running loopback Tvheadend")
    parser.add_argument("--recorder", choices=("off", "ram", "hdd"), default="off",
                        help="Tvheadend recording with the JoshBox reconciler (docs/RECORDING_SPEC.md)")
    parser.add_argument("--share", action="store_true",
                        help="serve recordings read-only to the home network (web, M3U, DLNA)")
    parser.add_argument("--seconds", type=int, default=120, choices=range(1, 1801), metavar="1–1800")
    parser.add_argument("--persistent", action="store_true",
                        help="standalone boot: no time cap, and restart failed services indefinitely")
    options = parser.parse_args()
    if not (options.tvheadend or options.desktop != "off"):
        parser.error("Select at least one service")
    if backing_filesystem(WORK) != "tmpfs" or WORK.is_symlink():
        parser.error("The session directory must be on tmpfs")
    recording = options.recorder != "off"
    if recording and options.tvheadend:
        parser.error("--recorder starts its own Tvheadend")
    # The plain --tvheadend bench keeps internal storage unmounted. In recorder mode the
    # HDD may be read-only, or read-write only when init.sh found the owner's marker.
    if not storage_mounts_allowed(Path("/proc/mounts").read_text(),
                                  hdd=not options.tvheadend,
                                  hdd_rw=options.recorder == "hdd"):
        parser.error("Internal storage must be unmounted")
    os.umask(0o077)
    WORK.mkdir(mode=0o700, exist_ok=True)
    try:
        services = [tvheadend(WORK)] if options.tvheadend else []
    except ValueError as exc:
        parser.error(str(exc))
    if recording:
        # Recording is optional: without a staged Tvheadend the desktop still starts.
        try:
            config, _ = recorder_paths(options.recorder)
            services = [tvheadend(WORK, config, hdd=options.recorder == "hdd"), recorder(options.recorder)]
        except ValueError as exc:
            print(f"Recorder unavailable: {exc}", flush=True)
            recording = False
    try:
        services += desktop_services(options.desktop, options.tvheadend or options.pvr_client,
                                     recorder=options.recorder if recording else False,
                                     share=options.share)
    except ValueError as exc:
        if not services:
            parser.error(str(exc))
        print(f"Desktop unavailable: {exc}", flush=True)

    hdd_logs = start_hdd_logs() if options.recorder == "hdd" and recording else None
    if options.share:
        services.append(share(hdd_logs))

    def terminate(signum, frame):
        raise SystemExit(0)

    fd = os.open(WORK / "supervise.lock", os.O_CREAT | os.O_NOFOLLOW | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.error("A JoshBox supervisor already owns this session directory")
        signal.signal(signal.SIGTERM, terminate)
        if options.persistent:
            run(services, WORK, None, retries=1_000_000,
                copier=LogCopier(log_target(hdd_logs), services, extra=(hdd_logs,)))
        else:
            run(services, WORK, options.seconds)


if __name__ == "__main__":
    main()
