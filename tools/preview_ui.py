#!/usr/bin/env python3
"""Render JoshBox desktop screens to PNG on the Pi, through the real surface.c code.

Builds a host copy of fetch-surface (tools/surface_host.c) and the glyph atlas, feeds it
the frames desktop_ui.desktop() draws for sample menus, and writes one PNG per screen.
"""
import argparse
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "vendor-userspace/desktop"), str(ROOT)]
from argb_png import convert  # noqa: E402
from desktop_guide import Guide, GuideChannel, GuideCursor, GuideEvent  # noqa: E402
from desktop_live import Channel  # noqa: E402
from desktop_media import Recording  # noqa: E402
from desktop_playback import Status  # noqa: E402
from desktop_ui import MAIN, Folder, Menu, Programme, desktop, group_library  # noqa: E402

BUILD = ROOT / "build/desktop"


def build():
    atlas = BUILD / "jbfont.bin"
    if not atlas.exists():
        subprocess.run([sys.executable, str(ROOT / "tools/build_font_atlas.py"), str(atlas)], check=True)
    binary = BUILD / "host/surface"
    binary.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["gcc", "-O2", "-w", "-DSURFACE_HOST", "-D_start=surface_main",
                    f'-DATLAS_PATH="{atlas}"', "-D__aeabi_uidiv=host_uidiv",
                    str(ROOT / "vendor-userspace/desktop/surface.c"), str(ROOT / "tools/surface_host.c"),
                    "-o", str(binary)], check=True)
    return binary


def sample_guide(now):
    names = [(2, "ABC TV"), (3, "SBS"), (7, "Seven"), (9, "Nine"), (10, "10"), (22, "ABC Kids"),
             (30, "SBS World Movies"), (72, "7mate"), (73, "7two"), (90, "9Go!")]
    shows = ["Drama: The Harbour", "News", "The Late Movie", "Quiz Night", "Sport Tonight",
             "Documentary Hour", "Kids Cartoons", "Garden Makeover", "Comedy Repeat", "Brain Teasers"]
    channels, events = [], {}
    base = now - now % 1800
    for index, (number, name) in enumerate(names):
        uuid = f"{index:032x}"
        channels.append(GuideChannel(uuid, name, number))
        at = base - 1800 * (index % 3) - 600 * (index % 2)
        items = []
        for k in range(10):
            length = 1800 * (1 + (index + k) % 3)
            state = "recording" if (index, k) == (6, 1) else "scheduled" if (index, k) == (7, 2) else ""
            if (index, k) == (5, 2):
                at += length
                continue
            items.append(GuideEvent(at, at + length, shows[(index * 3 + k) % len(shows)], 100 + k, state,
                                    "", "", "Tensions rise when an old friend returns to town."))
            at += length
        events[uuid] = items
    return Guide(tuple(channels), events, (base - 7200, base + 6 * 3600))


def menus(now):
    recordings = [Recording(Path(f"/r/{t}.ts"), t, d, c, Path("/r/x.nav"), "", w, s)
                  for t, d, c, w, s in (("Bluey: Camping", 420000, "ABC Kids", "Mon 7:00am", "Bluey"),
                                        ("Bluey: Sleepytime", 420000, "ABC Kids", "Tue 7:00am", "Bluey"),
                                        ("The Late Movie", 7200000, "Seven", "Sat 9:30pm", ""),
                                        ("Gardening Australia", 1800000, "ABC TV", "Fri 7:30pm", ""),
                                        ("Hard Quiz", 1800000, "ABC TV", "Wed 8:00pm", ""))]
    growing = Recording(Path("/r/live.ts"), "Sport Tonight", None, "Nine", growing=True, started_at=now - 900)
    channels = [Channel(n, name, 177500000, 1) for n, name in
                ((2, "ABC TV"), (3, "SBS"), (7, "Seven"), (9, "Nine"), (10, "10"), (22, "ABC Kids"),
                 (30, "SBS World Movies"))]
    guide = sample_guide(now)

    def base(tab="Home"):
        menu = Menu(recordings)
        menu.live_tv, menu.series, menu.channels, menu.guide = True, True, channels, guide
        menu.tab = MAIN.index(tab)
        menu.resume_lookup = lambda r: 1260000 if r.title == "The Late Movie" else None
        menu.library_view = lambda: group_library(recordings, [recordings[2]], [growing])
        top = [("What's new", "About this update, and what to try next"),
               ("Software update", "All up to date"),
               ("Recordings on your network", "http://joshbox.local/  ·  http://192.168.1.40/"),
               ("Report a problem", "Open http://joshbox.local/report on a phone"),
               ("Restart JoshBox", "Press OK twice"),
               ("Advanced", "Remote, guide region, TV control, lights, sharing")]
        advanced = [("Learn remote buttons", "25 learned"), ("TV guide region", "Sydney"),
                    ("Switch the TV off and on with JoshBox", "On (HDMI-CEC)"),
                    ("Test HDMI-CEC", "Finds what your TV responds to (now HDMI 1)"),
                    ("Recording light", "GPIO 38 + internet light"),
                    ("Test the front lights", "Shows each light in turn"),
                    ("Share recordings on the network", "On"),
                    ("Update source", "Not set")]
        menu.settings_rows = lambda: advanced if menu.in_advanced else top
        menu.home_lines = lambda: [("Recording now", "Sport Tonight", "Nine"),
                                   ("Live TV", "52 channels", "52 in the guide"),
                                   ("Storage", "812 GB free", "Internal hard drive"),
                                   ("Network", "joshbox.local", "192.168.1.40")]
        menu.service_status["Guide source"] = "Guide for Sydney: 35 channels"
        return menu

    shots = {}
    shots["home"] = (base(), ())
    menu = base("Live TV")
    menu.channel = 3
    shots["live-channels"] = (menu, ())
    menu = base("TV Guide")
    shots["guide-tab"] = (menu, ())
    menu = base("TV Guide")
    menu.cursor = GuideCursor(guide, now)
    menu.cursor.row = 0
    shots["guide"] = (menu, ())
    menu = base("TV Guide")
    menu.cursor = GuideCursor(guide, now)
    menu.cursor.row = 6
    menu.cursor.move("right", now)
    shots["guide-later"] = (menu, ())
    menu = base("TV Guide")
    menu.cursor = GuideCursor(guide, now)
    menu.cursor.row = 2
    menu.key("record")
    shots["guide-record"] = (menu, ())
    menu = base("Recordings")
    menu.key("ok")
    shots["recordings"] = (menu, ())
    menu = base("Recordings")
    menu.can_delete = lambda r: True
    menu.recordings, menu.recording = list(recordings), 2
    menu.key("ok")
    shots["resume-prompt"] = (menu, ())
    menu = base("Recordings")
    menu.can_delete = lambda r: True
    menu.recordings, menu.recording = list(recordings), 2
    menu.toast("Recording request accepted", "ok")
    menu.toast("Already recording this channel (Sport Tonight)", "error")
    menu.toast("Guide for Sydney: 35 channels")
    shots["recordings-toasts"] = (menu, ())
    menu = base("Recordings")
    menu.recordings, menu.recording = list(recordings), 2
    menu.key("info")
    shots["recordings-help"] = (menu, ())
    menu = base("Settings")
    menu.setting = 2
    shots["settings"] = (menu, ())
    menu = base("Settings")
    menu.setting, menu.settings_advanced = 1, True
    shots["settings-advanced"] = (menu, ())
    import desktop_report
    menu = base("Settings")
    menu.setting = 3
    facts = {"box": "joshbox", "version": "2026.12.15", "uptime": "3 h 12 min",
             "storage": "812 GB free of 1000 GB",
             "recorder": "HDD, clock OK, 52 channels, 1 recording now, next recording in 2 h 5 min",
             "restarts": {"share": 1}, "tracebacks": [("native-desktop.log", ["ValueError: x"], 1)],
             "problems": [], "failed_recordings": 0, "update": "All up to date [current], checked 5 min ago"}
    menu.help = desktop_report.card(facts)
    shots["report-problem"] = (menu, ())
    shots["system"] = (base("System"), ["Tuner service ready  4 tuners  1 busy", "TV channels 52",
                                         "Recorder HDD   812345 MiB free", "Recording now: Sport Tonight",
                                         "Clock from TDT   Wed 2026-12-09 8:45 PM AEDT",
                                         "Internet guide: Guide for Sydney: 35 channels",
                                         "Kernel 4.1.20-1.9", "Available RAM 1010 MiB"])
    menu = base("Live TV")
    menu.channel, menu.watching, menu.osd = 3, True, True
    menu.live = {"state": "playing", "error": "", "now": "", "next": "", "left": None}
    shots["live-banner"] = (menu, ())
    menu = base("Recordings")
    menu.recordings, menu.recording, menu.playing, menu.osd = list(recordings), 2, True, True
    shots["playback"] = ((menu, (), Status(1260000, 1000, 5, 1)))
    menu = base("Live TV")
    menu.channel, menu.timeshifted, menu.behind_ms = 3, True, 83000
    shots["paused-live"] = ((menu, (), Status(1, 0, 5, 2)))
    import desktop_news
    menu = base("Recordings")
    menu.help = desktop_news.card()
    shots["whats-new"] = (menu, ())
    import splash
    shots["splash"] = (splash.draw(0.6, "Starting the tuners"),)
    return shots


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("output", type=Path)
    parser.add_argument("--only", nargs="*")
    args = parser.parse_args()
    binary = build()
    args.output.mkdir(parents=True, exist_ok=True)
    now = time.time()
    shots = menus(now)
    names = [n for n in shots if not args.only or n in args.only]
    with tempfile.TemporaryDirectory() as temp:
        stream = b"".join((shots[name][0] if len(shots[name]) == 1 else desktop(*shots[name])).encode()
                          for name in names) + b"Q\n"
        result = subprocess.run([str(binary)], input=stream, capture_output=True,
                                env={"SURFACE_OUT": temp})
        if b"INVALID" in result.stdout:
            print(result.stdout.decode(), file=sys.stderr)
        for index, name in enumerate(names):
            convert(Path(temp) / f"frame-{index:03d}.argb", args.output / f"{name}.png")
            print(args.output / f"{name}.png")


if __name__ == "__main__":
    main()
