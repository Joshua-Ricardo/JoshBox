#!/usr/bin/env python3
"""Tvheadend post-recording hook: write <file>.json for the JoshBox library.

Called as: dvr_done.py FILE TITLE SUBTITLE DESCRIPTION CHANNEL START STOP ERROR
(Tvheadend postproc %f %t %s %d %c %S %E %e; START/STOP are Unix seconds).
Writes only the sidecar beside FILE, and only when FILE is a regular file.
"""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys

STATE_DIRS = (Path("/tmp/fetch-tuner/media/hdd/JoshBox/state"), Path("/mnt/fl-state/joshbox-state"),
              Path("/tmp/joshbox-state"))


def local_offset():
    for directory in STATE_DIRS:
        try:
            value = json.loads((directory / "clock.json").read_text()).get("offset_minutes")
            if type(value) is int and -720 <= value <= 840:
                return value
        except (OSError, ValueError, AttributeError):
            continue
    return 600  # AEST when the broadcast gave no local time offset


def sidecar(arguments):
    path, title, subtitle, description, channel, start, stop, error = (arguments + [""] * 8)[:8]
    target = Path(path)
    if not target.is_file() or target.is_symlink():
        raise ValueError("recording file missing")
    try:
        start_s, stop_s = int(start), int(stop)
    except ValueError:
        start_s = stop_s = 0
    title = title.strip()[:200] or target.stem
    data = {"title": f"{title}: {subtitle.strip()}"[:240] if subtitle.strip() and
            subtitle.strip().casefold() != title.casefold() else title,
            "show": title, "channel": channel.strip()[:80], "description": description.strip()[:1000],
            "source": "joshbox-dvr"}
    if 0 < start_s < stop_s:
        data["duration_ms"] = min((stop_s - start_s) * 1000, 0x7fffffff)
        local = datetime.fromtimestamp(start_s, timezone(timedelta(minutes=local_offset())))
        data["recorded_at"] = local.strftime("%Y-%m-%d %H:%M")
    if error.strip() and error.strip().upper() != "OK":  # %e is "OK" on success
        data["error"] = error.strip()[:200]
    out = target.with_name(target.name + ".json")
    temporary = out.with_name(out.name + ".new")
    temporary.write_text(json.dumps(data, indent=1), encoding="utf-8")
    os.replace(temporary, out)
    return out


if __name__ == "__main__":
    try:
        print(f"DVR_DONE {sidecar(sys.argv[1:]).name}")
    except (OSError, ValueError) as exc:
        print(f"DVR_DONE_FAILED {exc}", file=sys.stderr)
        sys.exit(1)
