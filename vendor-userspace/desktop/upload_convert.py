#!/usr/bin/env python3
"""Repackage uploaded videos for JoshBox (owner request 2026-12-10).

    python3 -I upload_convert.py --uploads <HDD>/JoshBox/uploads
        --recordings <HDD>/JoshBox/recordings --tools ffmpeg-tools.tar.gz

Started by the share server after each upload; handles every finished file in
uploads/incoming/, then exits (nothing stays running). ffmpeg and ffprobe (built from
source with only the demuxers, the MPEG-TS muxer and the stream converters: no codecs,
see docs/RECORDING_SPEC.md) are unpacked into RAM for the run and removed afterwards.

Nothing is re-encoded: the video must already be a kind the box decodes (H.264, HEVC
or MPEG-2); audio tracks the box cannot play are left out. The result is
recordings/Uploads/<title>.ts with <title>.ts.json, so the menus list it with the other
recordings (no folder, owner request 2026-12-10), index it for fast forward and can delete it like any recording.
Status for the upload page: uploads/status.json.
"""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import time

VIDEO = {"h264", "hevc", "mpeg2video"}
AUDIO = {"aac", "ac3", "eac3", "mp2", "mp3"}
TOOLS_DIR = Path("/tmp/jb-ffmpeg")
KEEP_JOBS = 30


def safe_title(name):
    stem = Path(name).stem
    stem = re.sub(r"^[0-9a-f]{8}-", "", stem)  # the upload id
    title = re.sub(r"[^\w .,()'&!+-]", " ", stem).strip(" .")
    return re.sub(r"\s+", " ", title)[:120] or "Upload"


class Status:
    def __init__(self, path):
        self.path = path

    def load(self):
        try:
            jobs = json.loads(self.path.read_text())
            return jobs if isinstance(jobs, list) else []
        except (OSError, ValueError):
            return []

    def set(self, name, state, message="", **extra):
        jobs = [j for j in self.load() if isinstance(j, dict) and j.get("name") != name]
        jobs.append({"name": name, "state": state, "message": message, "time": time.time(), **extra})
        temporary = self.path.with_name(self.path.name + ".new")
        temporary.write_text(json.dumps(jobs[-KEEP_JOBS:], indent=1) + "\n")
        os.replace(temporary, self.path)
        print(f"UPLOAD {state} {name} {message}", flush=True)


def unpack_tools(archive, target=TOOLS_DIR):
    shutil.rmtree(target, ignore_errors=True)
    target.mkdir(mode=0o700, parents=True)
    with tarfile.open(archive) as tar:
        members = [m for m in tar.getmembers() if m.name in ("ffmpeg", "ffprobe") and m.isfile()]
        tar.extractall(target, members=members, filter="data")
    for name in ("ffmpeg", "ffprobe"):
        os.chmod(target / name, 0o700)
    return target / "ffmpeg", target / "ffprobe"


def plan(probe):
    """(-map arguments, duration_ms, note) or raises ValueError with a message for the owner."""
    streams = probe.get("streams") or []
    video = [s for s in streams if s.get("codec_type") == "video"
             and not (s.get("disposition") or {}).get("attached_pic")]
    if not video:
        raise ValueError("No video found in this file")
    usable = [s for s in video if s.get("codec_name") in VIDEO]
    if not usable:
        raise ValueError(f"The video is {video[0].get('codec_name', 'an unknown kind')}; JoshBox plays "
                         "H.264, HEVC and MPEG-2 without converting")
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    playable = [s for s in audio if s.get("codec_name") in AUDIO]
    maps = ["-map", f"0:{usable[0]['index']}"]
    for stream in playable:
        maps += ["-map", f"0:{stream['index']}"]
    note = ""
    if audio and not playable:
        note = f"no sound: the audio is {audio[0].get('codec_name')}"
    elif len(playable) < len(audio):
        note = "some audio tracks left out"
    try:
        duration = int(float((probe.get("format") or {}).get("duration")) * 1000)
    except (TypeError, ValueError):
        duration = None
    return maps, duration if duration and 0 < duration <= 0x7FFFFFFF else None, note


def convert(source, recordings, ffmpeg, ffprobe, status, run=subprocess.run):
    name = source.name
    title = safe_title(name)
    folder = recordings / "Uploads"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{title}.ts"
    number = 2
    while target.exists():
        target = folder / f"{title} ({number}).ts"
        number += 1
    status.set(name, "converting", "Checking the file")
    probed = run([str(ffprobe), "-v", "error", "-print_format", "json", "-show_streams", "-show_format",
                  str(source)], capture_output=True, timeout=300)
    try:
        if probed.returncode != 0:
            raise ValueError("Not a video file JoshBox can read")
        maps, duration, note = plan(json.loads(probed.stdout))
    except ValueError as error:
        source.unlink(missing_ok=True)
        status.set(name, "failed", str(error)[:200])
        return False
    status.set(name, "converting", "Repackaging for JoshBox")
    partial = target.with_name(target.name + ".part")
    result = run([str(ffmpeg), "-nostdin", "-v", "error", "-y", "-i", str(source), *maps, "-c", "copy",
                  "-f", "mpegts", str(partial)], capture_output=True, timeout=6 * 3600)
    if result.returncode != 0 or not partial.is_file() or partial.stat().st_size < 188 * 100:
        partial.unlink(missing_ok=True)
        source.unlink(missing_ok=True)
        detail = result.stderr.decode(errors="replace").strip().splitlines()[-1:] or ["unknown error"]
        status.set(name, "failed", f"Repackaging failed: {detail[0][:160]}")
        return False
    os.replace(partial, target)
    sidecar = {"title": target.stem, "channel": "Uploaded",
               "recorded_at": time.strftime("%a %d %b %Y")}
    if duration:
        sidecar["duration_ms"] = duration
    target.with_name(target.name + ".json").write_text(json.dumps(sidecar) + "\n")
    source.unlink(missing_ok=True)
    status.set(name, "done", f"Ready in Recordings: {target.stem}" + (f" ({note})" if note else ""))
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--uploads", type=Path, required=True)
    parser.add_argument("--recordings", type=Path, required=True)
    parser.add_argument("--tools", type=Path, required=True)
    args = parser.parse_args()
    incoming = args.uploads / "incoming"
    status = Status(args.uploads / "status.json")
    with open(args.uploads / "convert.lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0  # already converting; it picks up new files before it exits
        tools = None
        try:
            while True:
                waiting = sorted((p for p in incoming.iterdir() if p.is_file() and not p.name.endswith(".part")),
                                 key=lambda p: p.stat().st_mtime) if incoming.is_dir() else []
                if not waiting:
                    return 0
                if tools is None:
                    try:
                        tools = unpack_tools(args.tools)
                    except (OSError, tarfile.TarError) as error:
                        for source in waiting:
                            status.set(source.name, "failed", f"The converter is missing ({error.__class__.__name__})")
                            source.unlink(missing_ok=True)
                        return 1
                for source in waiting:
                    try:
                        convert(source, args.recordings, *tools, status)
                    except (OSError, subprocess.TimeoutExpired) as error:
                        source.unlink(missing_ok=True)
                        status.set(source.name, "failed", f"Repackaging failed: {error.__class__.__name__}")
        finally:
            shutil.rmtree(TOOLS_DIR, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
