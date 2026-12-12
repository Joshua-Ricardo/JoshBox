"""Boot animation (owner request 2026-12-11): fills the black gap between the
bootloader's "preparing system" and the desktop.

init.sh starts it as soon as nxserver is up. It draws the JoshBox logo, a sliding bar and
the boot step it reads from /tmp/joshbox-boot.log, about 12 frames a second, until the
desktop has drawn its first frame (native.py creates SHOWN) or after LIMIT seconds.
"""
import argparse
import math
import os
from pathlib import Path
import selectors
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from desktop_font import BODY, DISPLAY  # noqa: E402
from desktop_ui import ACCENT, HEIGHT, LINE, MUTED, TEXT, WIDTH, Frame, text_width  # noqa: E402

SHOWN = Path("/tmp/joshbox-desktop-shown")
BOOT_LOG = Path("/tmp/joshbox-boot.log")
LOADER = ["chroot", "/tmp/fetch-tuner", "/lib/ld-linux-armhf.so.3", "--library-path", "/lib",
          "/tmp/fetch-surface"]
LIMIT = 120
FRAME_SECONDS = 1 / 12
STEPS = {"tuner": "Starting the tuners", "state": "Loading your settings", "clock": "Setting the clock",
         "hdd": "Checking the hard drive", "desktop": "Starting JoshBox", "recorder": "Starting the recorder"}
BAR_WIDTH, BAR_HEIGHT = 360, 6


def current_step(log=BOOT_LOG):
    try:
        lines = log.read_text(errors="replace").splitlines()[-40:]
    except OSError:
        return "Starting up"
    for line in reversed(lines):
        if line.startswith("JOSHBOX_READY"):
            return "Almost ready"
        if line.startswith("JOSHBOX_STEP "):
            return STEPS.get(line.split()[1], "Starting up")
    return "Starting up"


def draw(t, step):
    frame = Frame()
    name_width = text_width("JoshBox", DISPLAY)
    dot = 26
    left = (WIDTH - name_width - dot - 18) // 2
    top = HEIGHT // 2 - 70
    # The logo's dot breathes.
    glow = int(70 + 60 * (0.5 + 0.5 * math.sin(t * 3)))
    frame.round(left - 8, top + 10, dot + 16, dot + 16, (dot + 16) // 2, glow << 24 | (ACCENT & 0xffffff))
    frame.round(left, top + 18, dot, dot, dot // 2, ACCENT)
    frame.text(left + dot + 18, top, "JoshBox", DISPLAY, TEXT)
    # A segment slides along the bar.
    x, y = (WIDTH - BAR_WIDTH) // 2, top + 96
    frame.round(x, y, BAR_WIDTH, BAR_HEIGHT, BAR_HEIGHT // 2, LINE)
    segment = 110
    position = (math.sin(t * 2.2) * 0.5 + 0.5) * (BAR_WIDTH - segment)
    frame.round(x + int(position), y, segment, BAR_HEIGHT, BAR_HEIGHT // 2, ACCENT)
    frame.text(WIDTH // 2, y + 26, step, BODY, MUTED, align="center")
    return frame


def run(limit=LIMIT):
    process = subprocess.Popen(LOADER, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    start = time.monotonic()
    selector = selectors.DefaultSelector()
    selector.register(process.stdout, selectors.EVENT_READ)
    frames = 0
    try:
        while time.monotonic() - start < limit and not SHOWN.exists():
            began = time.monotonic()
            process.stdin.write(draw(began - start, current_step()).encode())
            process.stdin.flush()
            output = b""
            while b"SURFACE_PRESENT" not in output and selector.select(1.0):
                data = os.read(process.stdout.fileno(), 4096)
                if not data:
                    raise RuntimeError("fetch-surface stopped")
                output += data
            frames += 1
            time.sleep(max(0.0, FRAME_SECONDS - (time.monotonic() - began)))
    finally:
        print(f"SPLASH frames={frames} seconds={time.monotonic() - start:.1f} "
              f"desktop_shown={SHOWN.exists()}", flush=True)
        try:
            process.stdin.write(b"Q\n")
            process.stdin.close()
            process.wait(timeout=3)
        except (OSError, subprocess.TimeoutExpired):
            process.kill()


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--preview", type=Path, help="write one frame's commands here instead")
    parser.add_argument("--limit", type=float, default=LIMIT)
    args = parser.parse_args()
    if args.preview is not None:
        args.preview.write_bytes(draw(0.6, "Starting the tuners").encode())
        return
    run(args.limit)


if __name__ == "__main__":
    main()
