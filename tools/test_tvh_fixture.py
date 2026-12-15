"""Exercise a real Tvheadend process using two synthetic localhost multiplexes."""
import argparse
from contextlib import ExitStack
from http.client import RemoteDisconnected
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Thread
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from pvr.tvheadend import Tvheadend
from tools.htsp_fixture import exercise_timeshift
from tools.serve_pvr_fixture import multiplex_handler
from tools.tvh_fixture_setup import (SERVICES, configure_muxes, configure_timeshift,
                                     eventually, fixture_options, port, seed_config, stop_process,
                                     xmltv_fixture)


def video_check(root, env, source, sid, seek=False):
    name, dimensions = SERVICES[sid]
    result = subprocess.run([
        str(root / "root/usr/bin/ffprobe"), "-v", "error", "-show_entries",
        "stream=codec_type,width,height:format=duration", "-of", "json", str(source),
    ], check=True, env=env, timeout=15, capture_output=True, text=True)
    probe = json.loads(result.stdout)
    video = [(item["width"], item["height"]) for item in probe["streams"]
             if item["codec_type"] == "video"]
    if video != [dimensions]:
        raise ValueError(f"{name}: expected only {dimensions} video, found {video}")
    if seek:
        duration = float(probe["format"]["duration"])
        if duration < 16:
            raise ValueError(f"{name}: short recording, {duration:.2f}s for a 20s timer")
        playback = subprocess.run([
            str(root / "root/usr/bin/ffmpeg"), "-nostdin", "-v", "warning",
            "-ss", "2", "-i", str(source), "-map", "0:v:0", "-frames:v", "12",
            "-f", "framehash", "-",
        ], check=True, env=env, timeout=20, capture_output=True, text=True)
        frames = [line for line in playback.stdout.splitlines() if line and not line.startswith("#")]
        if len(frames) != 12:
            raise ValueError(f"{name}: could not decode 12 frames from the resume offset")


def run_case(root, work, fixture, max_streams, tvh_root, tvh_command, *,
             television=False, timeshift=False, timer_contention=False):
    config_root, recording_dir = seed_config(tvh_root, work)
    lib = root / "root/usr/lib/aarch64-linux-gnu"
    env = dict(os.environ, HOME=str(work), DBUS_SYSTEM_BUS_ADDRESS=f"unix:path={work}/disabled-bus",
               LD_LIBRARY_PATH=os.pathsep.join(str(lib / sub) for sub in
                                              (".", "blas", "lapack", "pulseaudio")))
    http_port = port()
    htsp_port = port()
    while htsp_port == http_port:
        htsp_port = port()
    base = f"http://127.0.0.1:{http_port}"
    backend = Tvheadend(base)

    def api(path, **fields):
        data = urlencode(fields).encode() if fields else None
        with urlopen(f"{base}/api/{path}", data=data, timeout=4) as response:
            return json.load(response)

    def open_live(sid):
        return urlopen(backend.stream_url(channels[sid]), timeout=12)

    def verify_live(sid, stream):
        path = work / f"live-{sid}.ts"
        data = stream.read(188 * 150)
        if len(data) != 188 * 150:
            raise ValueError(f"Short stream for service {sid}: {len(data)} bytes")
        path.write_bytes(data)
        video_check(root, env, path, sid)

    def recording(sid, start):
        name, _ = SERVICES[sid]
        return backend.schedule_manual(channels[sid], start, start + 20,
                                       f"Fixture {name}", config_uuid=config["uuid"],
                                       priority=1)

    def growing(sid):
        path = recording_dir / f"Fixture {SERVICES[sid][0]}.ts"
        return path.stat().st_size if path.is_file() else 0

    def verify_recording(sid, entry):
        row = eventually(lambda: next((r for r in backend.recordings()
                                       if r["uuid"] == entry), None), seconds=50)
        file = recording_dir / f"Fixture {SERVICES[sid][0]}.ts"
        if row.get("errors") or row.get("data_errors"):
            raise ValueError(f"Recording reported errors: {row}")
        video_check(root, env, file, sid, seek=True)
        request = Request(backend.recording_url(entry), headers={"Range": "bytes=188-375"})
        with urlopen(request, timeout=10) as response, file.open("rb") as output:
            output.seek(188)
            if response.status != 206 or response.read() != output.read(188):
                raise ValueError("Recording HTTP playback did not return the requested packet")
        print(f"Recording {sid}: {file.stat().st_size} bytes, HTTP range and decoded seek passed",
              flush=True)

    options = fixture_options(tvh_command, work=work, env=env)

    with ExitStack() as stack:
        log = stack.enter_context((work / "tvheadend.log").open("wb"))
        process = subprocess.Popen([
            *tvh_command, "-C", "-S", "-c", str(config_root),
            "-b", "127.0.0.1", "--http_port", str(http_port), "--htsp_port", str(htsp_port),
            *options,
        ], cwd=work, env=env, stdout=log, stderr=subprocess.STDOUT)
        stack.callback(stop_process, process)

        def server_ready():
            if process.poll() is not None:
                raise RuntimeError(f"Tvheadend exited with status {process.returncode}; see {log.name}")
            return api("serverinfo")

        eventually(server_ready)
        channels, config = configure_muxes(api, backend, fixture.server_port,
                                          recording_dir, max_streams)
        if max_streams == 1:
            with open_live(101) as red, open_live(102) as green:
                verify_live(101, red)
                verify_live(102, green)
                if len(backend.tuner_status()) != 1:
                    raise ValueError("Same-multiplex subscriptions did not share a single input")
            print("One input: simultaneous services 101 and 102 verified", flush=True)
            xmltv_fixture(api, work, channels[101])
            start = int(time.time()) + 3
            entry = recording(101, start)
            if timer_contention:
                competing = backend.schedule_manual(channels[201], start + 7, start + 14,
                    "Fixture competing timer", config_uuid=config["uuid"], priority=4)
            before = eventually(lambda: growing(101))
            try:
                with open_live(201):
                    raise ValueError("Competing multiplex unexpectedly accepted")
            except HTTPError as exc:
                with exc:
                    if exc.code != 503:
                        raise
                rejection = "HTTP 503"
            except RemoteDisconnected:
                rejection = "closed without HTTP headers"
            detail = f"Couldn't start streaming /stream/channel/{channels[201]}?profile=pass, No free adapter"
            eventually(lambda: detail in (work / "tvheadend.log").read_text(), seconds=5)
            print(f"One input: competing live request {rejection}; Tvheadend: No free adapter",
                  flush=True)
            eventually(lambda: growing(101) > before, seconds=10)
            verify_recording(101, entry)
            if timer_contention:
                def failed_timer():
                    return next((row for row in backend.jobs()
                                 if row["uuid"] == competing
                                 and row.get("sched_status") == "completedError"), None)

                failure = eventually(failed_timer)
                detail = 'Recording unable to start: "Fixture competing timer": No free adapter'
                if detail not in (work / "tvheadend.log").read_text():
                    raise ValueError("Competing timer failed without the expected input conflict")
                print(f"One input: competing timer reported {failure.get('status')}; "
                      "Tvheadend logged No free adapter", flush=True)
            with open_live(201) as blue:
                verify_live(201, blue)
            print("One input: service 201 verified after recording released the input", flush=True)
            guide = next(row for row in backend.guide()
                         if row["title"] == "Synthetic guide programme")
            entry = backend.schedule_event(guide["eventId"], config_uuid=config["uuid"])
            eventually(lambda: any(row["uuid"] == entry for row in backend.scheduled()))
            storage = backend.storage()
            if not 0 < storage["free"] <= storage["total"]:
                raise ValueError(f"Unexpected recorder storage response: {storage}")
            print("Desktop adapter: guide scheduling and recorder storage passed", flush=True)
        else:
            start = int(time.time()) + 3
            red, blue = recording(101, start), recording(201, start)
            eventually(lambda: growing(101) and growing(201))
            if len(backend.tuner_status()) != 2:
                raise ValueError("Expected two active IPTV multiplex inputs during recordings")
            first = growing(101), growing(201)
            eventually(lambda: growing(101) > first[0] and growing(201) > first[1], seconds=10)
            print("Two inputs: both recordings grew while tuned to separate multiplexes", flush=True)
            verify_recording(101, red)
            verify_recording(201, blue)
        if timeshift:
            configure_timeshift(api)
            exercise_timeshift(htsp_port, "Fixture Red")
        if tvh_command[0] != str(tvh_root / "usr/bin/tvheadend"):
            usage = [line for line in Path(f"/proc/{process.pid}/status").read_text().splitlines()
                     if line.startswith(("VmRSS:", "VmHWM:"))]
            print("QEMU and guest process memory", " ".join(usage), flush=True)
        if television:
            subprocess.run([
                sys.executable, "-m", "pvr.television", "--port", str(http_port),
                "--player", str(root / "root/usr/bin/ffplay"),
            ], env=env, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runtime", type=Path)
    parser.add_argument("work", type=Path, help="new directory for config and recordings")
    parser.add_argument("--television", action="store_true", help="open the terminal TV after the tests")
    parser.add_argument("--timer-contention", action="store_true",
                        help="schedule a lower-priority timer that overlaps a busy input")
    parser.add_argument("--timeshift", action="store_true", help="exercise HTSP pause and rewind")
    parser.add_argument("--arm-runtime", type=Path, help="extracted ARMv7 Tvheadend root (tools/build_tvh_lean.sh)")
    parser.add_argument("--qemu-arm", type=Path, default=Path("build/host/usr/bin/qemu-arm"))
    args = parser.parse_args()
    root = args.runtime.resolve()
    tvh_root = args.arm_runtime.resolve() if args.arm_runtime else root / "root"
    tvh_binary = tvh_root / "usr/bin/tvheadend"
    tvh_command = [str(tvh_binary)]
    if args.arm_runtime:
        if not args.qemu_arm.is_file():
            parser.error("QEMU ARM user emulator unavailable")
        tvh_command = [str(args.qemu_arm.resolve()), "-cpu", "cortex-a15", "-L", str(tvh_root),
                       "-E", f"LD_LIBRARY_PATH={tvh_root}/lib:{tvh_root}/usr/lib", str(tvh_binary)]
    if not tvh_binary.is_file():
        parser.error("Tvheadend executable unavailable")
    work = args.work.resolve()
    work.mkdir(mode=0o700)
    multiplexes = {(177500000, 7): root / "fixture-a.ts", (184500000, 7): root / "fixture-b.ts"}
    if not all(path.is_file() for path in multiplexes.values()):
        parser.error("Generate both multiplexes with tools/prepare_tvh_fixture.sh --fixtures-only")
    with ThreadingHTTPServer(("127.0.0.1", 0), multiplex_handler(multiplexes, 500000)) as fixture:
        worker = Thread(target=fixture.serve_forever, daemon=True)
        worker.start()
        try:
            run_case(root, work / "one-input", fixture, 1, tvh_root, tvh_command,
                     timer_contention=args.timer_contention)
            run_case(root, work / "two-inputs", fixture, 2, tvh_root, tvh_command,
                     television=args.television, timeshift=args.timeshift)
        finally:
            fixture.shutdown()
            worker.join(timeout=3)


if __name__ == "__main__":
    main()
