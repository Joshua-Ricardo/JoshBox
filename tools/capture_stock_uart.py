"""Passively capture Fetch UART bytes after an approved stock boot."""
import argparse
from datetime import datetime, timezone
import os
from pathlib import Path
import time

from tools.bolt_acquire import dedicated_uart


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--journal", required=True, type=Path)
    parser.add_argument("--seconds", type=int, default=180)
    args = parser.parse_args()
    if not 1 <= args.seconds <= 300:
        parser.error("Capture duration must be between 1 and 300 seconds")
    try:
        timing = args.journal.with_name(args.journal.name + ".timing.tsv")
        with dedicated_uart("/dev/serial0", args.journal) as console, open(
            timing, "x", opener=lambda path, flags: os.open(path, flags, 0o600)
        ) as index:
            start = time.monotonic_ns()
            index.write("utc\telapsed_ns\toffset\tlength\n")

            def record(offset, length):
                stamp = datetime.now(timezone.utc).isoformat()
                index.write(f"{stamp}\t{time.monotonic_ns() - start}\t{offset}\t{length}\n")
                index.flush()

            offset = 0
            record(offset, 0)
            print("UART capture ready. This process sends no serial commands.", flush=True)
            deadline = time.monotonic() + args.seconds
            while time.monotonic() < deadline:
                data = console.port.read(4096)
                if data:
                    console.journal.write(data)
                    console.journal.flush()
                    record(offset, len(data))
                    offset += len(data)
            record(offset, 0)
            print(f"Captured {offset} raw bytes at 115200 8N1.", flush=True)
    except (OSError, RuntimeError) as exc:
        parser.exit(1, f"Capture stopped: {exc}\n")


if __name__ == "__main__":
    main()
