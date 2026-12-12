"""Run a bounded, loopback-only synthetic PVR on the Fetch RAM boot."""

import argparse
from contextlib import ExitStack
import hashlib
from http.server import ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import platform
import signal
import subprocess
from threading import Thread
import time
from urllib.parse import urlencode
from urllib.request import urlopen

from pvr.dvb import programmes, sections
from pvr.tvheadend import Tvheadend
from tools.check_recording_ts import inspect
from tools.htsp_fixture import exercise_timeshift
from tools.serve_pvr_fixture import multiplex_handler
from tools.tvh_fixture_setup import (configure_muxes, configure_timeshift, eventually,
                                     fixture_options, port, seed_config, stop_process,
                                     xmltv_fixture)


# Recording floor for the 512 MiB Fetch RAM root. Tvheadend defaults to 1000
# and clamps values below 50 MiB.
DVR_FREE_MIB = 64


def dvr_outcome(entries, identifier):
    """Finished row, or a RuntimeError carrying the backend's own failure.

    `entries` is the all-DVR grid, read through the runner's own API helper so
    the runner does not depend on a newer staged `pvr.tvheadend` client.
    """
    row = next((r for r in entries if r.get("uuid") == identifier), None)
    if row is None:
        return None
    if row.get("sched_status") in ("recordingError", "completedError",
                                   "completedWarning", "completedRerecord"):
        raise RuntimeError(f"Fixture DVR failed: {row.get('status')} ({row.get('sched_status')})")
    if row.get("sched_status") == "completed":
        return row
    return None


def check_runtime(runtime):
    """Check the staged runtime's local manifest after archive authentication."""
    root = runtime.resolve(strict=True)
    checked = set()
    for line in (root / "SHA256SUMS").read_text().splitlines():
        digest, name = line.split("  ", 1)
        rel = Path(name)
        candidate = root / rel
        if rel.is_absolute() or ".." in rel.parts or not candidate.is_file() or candidate.is_symlink():
            raise ValueError("Unsafe runtime manifest entry")
        if not candidate.resolve().is_relative_to(root):
            raise ValueError("Runtime file escapes its directory")
        with candidate.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                raise ValueError(f"Runtime checksum failed: {rel}")
        checked.add(name)
    needed = {"lib/ld-linux-armhf.so.3", "usr/bin/tvheadend",
              "usr/share/tvheadend/data/conf/profiles"}
    if not needed.issubset(checked):
        raise ValueError("Runtime manifest does not cover the required components")


def verify_ts(data):
    summary = inspect(io.BytesIO(data))
    packets = [data[i:i + 188] for i in range(0, len(data), 188)]
    services = {p for pat in sections(packets, 0) for p in programmes(pat)}
    if (summary["transport_errors"] or len(services) != 1
            or not all(any(pmt[0] == 2 for pmt in sections(packets, p.pmt_pid))
                       for p in services)):
        raise ValueError("Expected one clear service with a CRC-verified PAT and PMT")
    return summary


def run(args):
    runtime = args.arm_runtime.resolve(strict=True)
    check_runtime(runtime)
    work = args.work.resolve()
    if subprocess.check_output(["stat", "-f", "-c", "%T", str(work.parent)],
                               text=True, timeout=4).strip() != "tmpfs":
        raise ValueError("Fixture working directory must be created under tmpfs")
    free = os.statvfs(work.parent)
    if free.f_bavail * free.f_frsize < (DVR_FREE_MIB + 16) * 1024 * 1024:
        raise ValueError(f"Fixture requires {DVR_FREE_MIB + 16} MiB free in tmpfs before startup")

    sources = {(177500000, 7): args.fixture_a, (184500000, 7): args.fixture_b}
    for pair, fixture in sources.items():
        if fixture.is_symlink() or not fixture.is_file() or not 0 < fixture.stat().st_size <= 8 << 20:
            raise ValueError("Expected bounded regular synthetic TS fixtures")
        sources[pair] = fixture.resolve()
    config, recordings = seed_config(runtime, work, explicit_acl=True)
    env = dict(os.environ, HOME=str(work), DBUS_SYSTEM_BUS_ADDRESS=f"unix:path={work}/disabled-bus")
    binary = str(runtime / "usr/bin/tvheadend")
    if args.qemu_arm is not None:
        command = [str(args.qemu_arm.resolve(strict=True)), "-cpu", "cortex-a15", "-L",
                   str(runtime), "-E", f"LD_LIBRARY_PATH={runtime}/lib", binary]
    else:
        if platform.machine() != "armv7l":
            raise ValueError("Run on the ARMv7 Fetch or specify the host QEMU executable")
        command = [str(runtime / "lib/ld-linux-armhf.so.3"), "--library-path",
                   str(runtime / "lib"), binary]
    options = fixture_options(command, work=work, env=env)
    http_port, htsp_port = args.http_port or port(), args.htsp_port or port()
    if http_port == htsp_port:
        raise ValueError("Use distinct HTTP and HTSP ports")
    base = f"http://127.0.0.1:{http_port}"
    backend = Tvheadend(base)

    def api(path, **fields):
        data = urlencode(fields).encode() if fields else None
        with urlopen(f"{base}/api/{path}", data=data, timeout=4) as response:
            return json.load(response)

    with ExitStack() as stack:
        muxes = stack.enter_context(ThreadingHTTPServer(
            ("127.0.0.1", 0), multiplex_handler(sources, 500000)))
        worker = Thread(target=muxes.serve_forever, daemon=True)
        worker.start()
        stack.callback(worker.join, 3)
        stack.callback(muxes.shutdown)
        log = stack.enter_context((work / "tvheadend.log").open("xb"))
        process = subprocess.Popen([*command, "-S", "-c", str(config),
                                    "-b", "127.0.0.1", "--http_port", str(http_port),
                                    "--htsp_port", str(htsp_port), *options],
                                   cwd=work, env=env, stdout=log, stderr=subprocess.STDOUT)
        stack.callback(stop_process, process)

        def ready():
            if process.poll() is not None:
                raise RuntimeError(f"Tvheadend exited with status {process.returncode}; see {log.name}")
            return api("serverinfo")

        info = eventually(ready, seconds=20)
        channels, dvr = configure_muxes(api, backend, muxes.server_port, recordings, max_streams=2,
                                        free_mib=DVR_FREE_MIB)
        xmltv_fixture(api, work, channels[101])
        with urlopen(backend.stream_url(channels[101]), timeout=12) as live:
            checked = verify_ts(live.read(188 * 250))
        eventually(lambda: not backend.tuner_status(), seconds=15)
        print(f"TVH_RAM_READY version={info.get('sw_version')} http={base} "
              f"htsp=127.0.0.1:{htsp_port} services={len(channels)} "
              f"live_packets={checked['packets']}", flush=True)
        start = int(time.time()) + 2
        identifier = backend.schedule_manual(channels[101], start, start + 12,
                                             "JoshBox RAM fixture", config_uuid=dvr["uuid"])
        row = eventually(lambda: dvr_outcome(
            api("dvr/entry/grid", limit=100)["entries"], identifier), seconds=40)
        if row.get("errors") or row.get("data_errors"):
            raise ValueError("Fixture DVR reported recording errors")
        with urlopen(backend.recording_url(identifier), timeout=8) as media:
            checked = verify_ts(media.read(188 * 250))
        print(f"TVH_RAM_RECORDING packets={checked['packets']} storage={backend.storage()}", flush=True)
        if args.timeshift:
            configure_timeshift(api)
            exercise_timeshift(htsp_port, "Fixture Red")
        if args.hold:
            try:
                process.wait(timeout=args.hold)
            except subprocess.TimeoutExpired:
                pass
            else:
                raise RuntimeError(f"Tvheadend exited with status {process.returncode}")
    print("TVH_RAM_STOPPED", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arm-runtime", type=Path, required=True)
    parser.add_argument("--fixture-a", type=Path, required=True)
    parser.add_argument("--fixture-b", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True, help="new directory under tmpfs")
    parser.add_argument("--qemu-arm", type=Path, help="run the same fixture under a host emulator")
    parser.add_argument("--http-port", type=int, default=0)
    parser.add_argument("--htsp-port", type=int, default=0)
    parser.add_argument("--timeshift", action="store_true")
    parser.add_argument("--hold", type=int, default=0, help="seconds to retain loopback services after verification")
    args = parser.parse_args()
    if (not 0 <= args.hold <= 1800
            or any(value and not 1024 <= value <= 65535 for value in (args.http_port, args.htsp_port))):
        parser.error("Hold must be 0–1800 seconds, and ports must be ephemeral or unprivileged")
    signal.signal(signal.SIGTERM, lambda *_: signal.default_int_handler(signal.SIGINT, None))
    try:
        run(args)
    except KeyboardInterrupt:
        parser.exit(130)
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, f"RAM fixture failed: {exc}\n")


if __name__ == "__main__":
    main()
