#!/usr/bin/env python3
"""List channel and programme names from the start of stock PVR recordings.

Opens each recordN.mpg read-only, reads at most --max-bytes from the start
and prints one JSON line per recording from the broadcast SDT (channel) and
EIT present/following (programme). Nothing is written to the source.
"""
import argparse
import json
import os
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pvr.dvb import event_titles, sections, services  # noqa: E402

SDT, EIT = 0x11, 0x12
NAME = re.compile(r"record(\d+)\.mpg")


def packets_for(data, pids):
    start = next((i for i in range(min(188, len(data)))
                  if data[i] == 0x47 and data[i + 188:i + 189] in (b"\x47", b"")), None)
    if start is None:
        return {}
    found = {pid: [] for pid in pids}
    for i in range(start, len(data) - 187, 188):
        packet = data[i:i + 188]
        if packet[0] != 0x47:
            continue
        pid = ((packet[1] & 0x1F) << 8) | packet[2]
        if pid in found:
            found[pid].append(packet)
    return found


def scan(path, max_bytes):
    with open(path, "rb", buffering=0) as stream:
        data = stream.read(max_bytes)
    found = packets_for(data, (SDT, EIT))
    row = {"file": path.name, "bytes": os.stat(path).st_size, "channel": "", "provider": "",
           "title": "", "text": "", "start": None, "minutes": None, "next_title": ""}
    names = {}
    for section in sections(found.get(SDT, []), SDT):
        for service in services(section):
            names[service.service_id] = (service.name, service.provider)
    present = following = None
    for section in sections(found.get(EIT, []), EIT):
        if section[0] != 0x4E:
            continue
        for item in event_titles(section):
            if item.section_number == 0 and present is None:
                present = item
            elif item.section_number == 1 and following is None:
                following = item
    service_id = present.service_id if present else next(iter(names), None)
    if service_id in names:
        row["channel"], row["provider"] = names[service_id]
    if present:
        row["title"], row["text"] = present.name, present.text[:160]
        if present.event:
            row["start"] = present.event.start.isoformat()
            row["minutes"] = round(present.event.duration.total_seconds() / 60)
    if following:
        row["next_title"] = following.name
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--max-bytes", type=int, default=4 << 20)
    args = parser.parse_args()
    if not 188 * 100 <= args.max_bytes <= 16 << 20:
        parser.error("--max-bytes must be between 18800 and 16 MiB")
    files = sorted((p for p in args.directory.iterdir() if NAME.fullmatch(p.name) and p.is_file()
                    and not p.is_symlink()), key=lambda p: int(NAME.fullmatch(p.name)[1]))
    for path in files:
        try:
            row = scan(path, args.max_bytes)
        except (OSError, ValueError) as exc:
            row = {"file": path.name, "error": type(exc).__name__}
        print(json.dumps(row, ensure_ascii=True), flush=True)
    print(json.dumps({"done": len(files)}), flush=True)


if __name__ == "__main__":
    main()
