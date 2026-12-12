#!/usr/bin/env python3
"""Inspect timing-independent transport integrity in an offline 188-byte TS recording."""

import argparse
import json
from pathlib import Path
import stat

PACKET_SIZE = 188


def inspect(stream):
    counts = {"packets": 0, "transport_errors": 0, "continuity_gaps": 0, "duplicates": 0}
    previous = {}
    seen = set()
    while packet := stream.read(PACKET_SIZE):
        if len(packet) != PACKET_SIZE or packet[0] != 0x47:
            raise ValueError(f"Truncated packet or lost sync after packet {counts['packets']}")
        counts["packets"] += 1
        pid = ((packet[1] & 0x1F) << 8) | packet[2]
        if pid == 0x1FFF:
            continue
        seen.add(pid)
        if packet[1] & 0x80:
            counts["transport_errors"] += 1
            previous.pop(pid, None)
            continue
        control = (packet[3] >> 4) & 3
        if control == 0:
            raise ValueError(f"Reserved adaptation control in packet {counts['packets']}")
        if control & 2:
            adaptation_size = packet[4]
            if (control == 2 and adaptation_size != 183) or (control == 3 and adaptation_size > 182):
                raise ValueError(f"Invalid adaptation length in packet {counts['packets']}")
            if adaptation_size and packet[5] & 0x80:
                previous.pop(pid, None)
        if not control & 1:
            continue
        current = packet[3] & 15
        if pid in previous:
            last, last_packet = previous[pid]
            if current == last and packet == last_packet:
                counts["duplicates"] += 1
            elif current != ((last + 1) & 15):
                counts["continuity_gaps"] += 1
        previous[pid] = current, packet
    if not counts["packets"]:
        raise ValueError("No transport packets")
    counts["pids"] = sorted(seen)
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recording", type=Path)
    args = parser.parse_args()
    try:
        if not stat.S_ISREG(args.recording.lstat().st_mode):
            raise ValueError("Expected an offline regular recording file")
        with args.recording.open("rb") as stream:
            print(json.dumps(inspect(stream), indent=2))
    except (ValueError, OSError) as exc:
        parser.exit(1, f"Recording check stopped: {exc}\n")


if __name__ == "__main__":
    main()
