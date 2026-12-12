#!/usr/bin/env python3
"""Observe an existing Fetch console or summarize a local capture."""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

PROMPT = re.compile(rb"(?m)^BOLT>[ \t]*$")
STATUS = re.compile(rb"(?m)^\*\*\* command status = (-?\d+)[ \t]*$")
TERMINAL_ESCAPE = re.compile(rb"\x1b\[[0-?]*[ -/]*[@-~]")


def summarize(data):
    clean = TERMINAL_ESCAPE.sub(b"", data).replace(b"\r\n", b"\n")
    clean = clean.replace(b"\r", b"\n").rstrip(b"\n")
    statuses = STATUS.findall(clean)
    last_line = clean.rsplit(b"\n", 1)[-1]
    return {
        "ends_at_bolt_prompt": PROMPT.fullmatch(last_line) is not None,
        "bolt_prompt_lines": len(PROMPT.findall(clean)),
        "command_status_lines": len(statuses),
        "last_command_status": int(statuses[-1]) if statuses else None,
        "bytes": len(data),
    }


def capture_bolt():
    return subprocess.run(
        ["tmux", "capture-pane", "-t", "bolt", "-p", "-S", "-25"],
        capture_output=True, check=True, timeout=3,
    ).stdout


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("observe", help="summarize the existing bolt tmux pane")
    replay = commands.add_parser("replay", help="summarize an existing local capture")
    replay.add_argument("path", type=Path)
    args = parser.parse_args()
    try:
        data = capture_bolt() if args.action == "observe" else args.path.read_bytes()
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"Console observation failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(summarize(data), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
