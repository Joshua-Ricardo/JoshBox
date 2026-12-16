#!/usr/bin/env python3
"""Remote-operated Fetch desktop with a replaceable renderer and player."""

import argparse
import json
import os
from pathlib import Path
import platform
import selectors
import shutil
import signal
import subprocess
import sys
import threading
import time

# The RAM supervisor uses python3 -I; only load modules from the staged application.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from desktop_dvr import DvrMonitor, forget_files, manager_get
from desktop_remote import Learning, Remote
from desktop_index import Indexer
from desktop_media import Recording, discover_recordings
from desktop_timeshift import SWITCH_BACK_MS, PauseWatch, buffer_factory
from desktop_live import LiveTV
from desktop_playback import Playback, stop
from desktop_stock import delete_stock, is_stock, stock_recordings, writable as stock_writable
from desktop_services import MissedNotices, PvrPanels, delete_rule, rule_programmes
from desktop_ui import ADVANCED, CONTINUE, MAIN, Menu, desktop, group_library
from desktop_cec import CecTest
from desktop_update import IDLE_AFTER, Updater, busy_reason, restart as restart_box

try:
    from pvr import settings as owner_settings
    from pvr import hdd as hdd_status
    from pvr.xmltv import REGIONS, ZONES, status_text
except ImportError:  # repository layout without PYTHONPATH
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from pvr import settings as owner_settings
    from pvr import hdd as hdd_status
    from pvr.xmltv import REGIONS, ZONES, status_text


ROOT = "/tmp/fetch-tuner"
LOADER = ["chroot", ROOT, "/lib/ld-linux-armhf.so.3", "--library-path"]
PLAYER = LOADER + ["/lib:/opt/tuner-libs:/opt/stock-extra",
                   "/tmp/phoenix-player", "-once", "-gui", "off"]
SLOW_LOOP_MS = 80  # log housekeeping that holds up the remote for longer than this
# Seconds the "Playing ..." banner stays on screen after playback starts or a key press.
OSD_SECONDS = 5
DIGIT_SECONDS = 2  # number entry tunes this long after the last digit
HOSTNAME = "joshbox"
# Settings > Recording light: what lights up while Tvheadend records. GPIO 38 is the
# vendor library's "IR LED" (Phoenix's guess for recording); the internet light's second
# colour and the power light's standby colour are known to be visible.
RECORD_LIGHTS = ("both", "gpio38", "internet", "power", "off")
RECORD_LIGHT_LABELS = {"both": "GPIO 38 + internet light", "gpio38": "GPIO 38 only",
                       "internet": "Internet light, second colour", "power": "Power light, standby colour",
                       "off": "Off"}
LIGHT_TEST = (("GPIO 38 on (the guessed recording light)", "/gpio/38/1", "/gpio/38/0"),
              ("GPIO 42 on (internet light, second colour)", "/gpio/42/1", "/gpio/42/0"),
              ("GPIO 48 on (internet light)", "/gpio/48/1", "/gpio/48/0"),
              ("Power light in its standby colour", "/led/power/standby", "/led/power/on"),
              ("Power light off", "/led/power/off", "/led/power/on"))
LIGHT_STEP_SECONDS = 4


class Surface:
    def __init__(self):
        self.process = subprocess.Popen(
            LOADER + ["/lib", "/tmp/fetch-surface"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        )
        self.output = b""
        self.failed = 0  # frames the compositor refused in a row (retried by native.run)
        self.last = None  # the frame on screen, to skip identical redraws
        self.shown = False

    def present(self, frame):
        data = frame.encode()
        if data == self.last:
            return True  # identical to what is on screen: nothing to draw
        self.last = None
        self.process.stdin.write(data)
        self.process.stdin.flush()
        deadline = time.monotonic() + 2
        with selectors.DefaultSelector() as selector:
            selector.register(self.process.stdout, selectors.EVENT_READ)
            while selector.select(max(0, deadline - time.monotonic())):
                data = os.read(self.process.stdout.fileno(), 4096)
                if not data:
                    break
                *lines, self.output = (self.output + data).split(b"\n")
                for line in lines:
                    print(line.decode(errors="replace"), flush=True)
                if b"SURFACE_PRESENTED" in lines:
                    self.failed = 0
                    self.last = data
                    if not self.shown:  # the boot animation (splash.py) stops now
                        self.shown = True
                        try:
                            Path("/tmp/joshbox-desktop-shown").touch()
                        except OSError:
                            pass
                    return True
                if b"SURFACE_PRESENT_FAILED" in lines:
                    # The compositor refused this frame (video windows changing as the
                    # player starts or exits). surface.c attaches again on the next frame.
                    self.failed += 1
                    return False
                if time.monotonic() >= deadline:
                    break
        raise RuntimeError("NEXUS surface did not acknowledge frame")

    def close(self):
        try:
            if self.process.poll() is None:
                self.process.stdin.write(b"Q\n")
                self.process.stdin.close()
                self.process.wait(timeout=3)
        except (BrokenPipeError, subprocess.TimeoutExpired):
            stop(self.process)
        finally:
            self.process.stdin.close()
            self.process.stdout.close()



def system_info(media_root, state_dir=None):
    from pvr.update import running_version
    lines = [f"JoshBox version {running_version() or 'unknown'}",
             f"Kernel {platform.release()}", f"Architecture {platform.machine()}"]
    if state_dir is not None:
        import devmode
        if devmode.enabled(state_dir):
            lines.append("Developer mode  ON — restart/update controls unlocked")
            # tools/deploy.py pair asks for this: shown only in developer mode, i.e. to someone
            # holding the remote in front of the TV; it never goes over the network.
            from desktop_update import control_key, spaced
            key = control_key(state_dir)
            if key is not None:
                lines.append(f"Control key  {spaced(key)}")
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                lines.append(f"Available RAM {int(line.split()[1]) // 1024} MiB")
                break
    except (IndexError, OSError, ValueError):
        pass
    try:
        available = shutil.disk_usage(media_root).free // (1024 * 1024)
        lines.append(f"Media volume free {available} MiB")
    except OSError:
        pass
    return lines


def recorder_lines(state_dir, indexer=None):
    """System tab: recorder mode, free space, current/next recording, clock and indexer."""
    import json
    lines = []
    try:
        summary = json.loads((Path(state_dir) / "recorder.json").read_text())
        free = summary.get("free_mib")
        lines.append(f"Recorder {str(summary.get('mode', '')).upper()}"
                     + (f"   {free} MiB free" if type(free) is int else ""))
        nxt = summary.get("next")
        if summary.get("recording"):
            lines.append("Recording now: " + ", ".join(summary["recording"])[:80])
        elif isinstance(nxt, dict) and type(nxt.get("start")) is int:
            when = time.strftime("%a %H:%M", time.localtime(nxt["start"]))
            lines.append(f"Next recording {when}: {nxt.get('title', '')}"[:90])
    except (OSError, ValueError, AttributeError):
        pass
    try:
        clock = json.loads((Path(state_dir) / "clock.json").read_text())
        lines.append(f"Clock from {clock.get('source', 'unknown')}   {time.strftime('%a %Y-%m-%d %H:%M %Z')}")
    except (OSError, ValueError, AttributeError):
        lines.append("Clock not set yet   " + time.strftime("%Y-%m-%d %H:%M %Z"))
    guide = status_text(Path(state_dir) / "xmltv.json")
    if guide:
        lines.append("Internet guide: " + guide)
    if indexer is not None:
        lines.append(indexer.state)
    return lines


def apply_timezone(state_dir):
    """Local time for the guide and clock: the guide region's zone, else the broadcast offset."""
    region = owner_settings.load(state_dir)["guide_region"]
    zone = ZONES.get(region)
    if zone is None:
        try:
            import json
            offset = int(json.loads((Path(state_dir) / "clock.json").read_text()).get("offset_minutes"))
            sign = "-" if offset >= 0 else "+"  # POSIX TZ offsets are west-positive
            zone = f"<{offset // 60:+03d}>{sign}{abs(offset) // 60}:{abs(offset) % 60:02d}"
        except (OSError, ValueError, TypeError, AttributeError):
            zone = "UTC0"
    if os.environ.get("TZ") != zone:
        os.environ["TZ"] = zone
        time.tzset()


def network_address():
    from share_server import interface_address
    return interface_address()


CEC = LOADER + ["/lib", "/tmp/jb-cec"]
REWIND_MS = 15000  # Rewind while watching live starts this far back
RECORDING_MARGIN = 600  # the last-channel buffer gives its tuner back this long before a recording


def recording_soon(state_dir, now=None, margin=RECORDING_MARGIN):
    """True while the recorder (recorder.json) is recording, or has a recording starting
    within `margin` s (or has not reported): the last-channel buffer then leaves tuners
    1-3 to Tvheadend, and Restart waits."""
    return busy_reason(state_dir, now, margin) is not None


CEC_LOCK = threading.Lock()  # one jb-cec at a time: a second Open fails (CEC_OPEN_FAILED)


def cec_probe(command=CEC, delay=30.0, state_dir=None):
    """Once per start, 30 s in: log the CEC settings and status, then ask the TV and an
    audio system questions that change nothing (power status, vendor, CEC version,
    physical address, name, active source), so the replies show the HDMI layout without
    the owner at the TV (2026-12-11)."""
    def run():
        time.sleep(delay)
        current = owner_settings.load(state_dir) if state_dir is not None else owner_settings.DEFAULTS
        for argv in (["probe"], ["query", current["cec_physical"], str(current["cec_device"]),
                                 current["cec_logical"]]):
            with CEC_LOCK:
                try:
                    result = subprocess.run(command + argv, capture_output=True, timeout=40,
                                            stdin=subprocess.DEVNULL)
                    for line in result.stdout.decode(errors="replace").splitlines()[:80]:
                        print(f"NATIVE_CEC_PROBE {line[:400]}", flush=True)
                    print(f"NATIVE_CEC_PROBE {argv[0]} rc={result.returncode}", flush=True)
                except (OSError, subprocess.TimeoutExpired) as error:
                    print(f"NATIVE_CEC_PROBE_ERROR {error.__class__.__name__}", flush=True)
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


def cec_command(mode, physical="1000", device=4, logical="4", command=CEC, done=None, method="a"):
    """Run jb-cec (standby, on or listen) in the background; log its output and hand the
    lines to done(). A TV without CEC simply ignores it."""
    def run():
        lines = []
        try:
            with CEC_LOCK:
                result = subprocess.run(command + [mode, physical, str(device), logical, method],
                                        capture_output=True, timeout=40, stdin=subprocess.DEVNULL)
            lines = result.stdout.decode(errors="replace").splitlines()
            print(f"NATIVE_CEC {mode} {physical}/{device}/{logical}/{method} rc={result.returncode} "
                  f"{' '.join(lines)[:4000]}", flush=True)
        except (OSError, subprocess.TimeoutExpired) as error:
            print(f"NATIVE_CEC_ERROR {error.__class__.__name__}", flush=True)
        if done is not None:
            done(lines)
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


def delete_recording_file(row, inside):
    """Delete a recording that Tvheadend does not know (uploads) and its .json sidecar,
    only when inside(path) (JoshBox's own recordings folders) and it is not growing."""
    path = Path(row.path)
    if getattr(row, "growing", False) or not inside(path) or not path.is_file():
        return False
    try:
        path.unlink()
    except OSError:
        return False
    path.with_name(path.name + ".json").unlink(missing_ok=True)
    print(f"NATIVE_FILE_DELETE {path.name}", flush=True)
    return True


def tv_power(standby, physical="1000", device=4, logical="4", command=CEC, method="a"):
    """HDMI-CEC: TV to standby, or on (vendor-userspace/desktop/cec.c)."""
    return cec_command("standby" if standby else "on", physical, device, logical, command, method=method)


def settings_rows(state_dir, remote, share_enabled, updater=None, advanced=False):
    """Settings: everyday items, then Advanced; with advanced=True, the one-time setup
    items (remote, guide region, lights, TV control, sharing, update source). The labels
    are what the "setting" action in run() acts on."""
    current = owner_settings.load(state_dir)
    if advanced:
        rows = [("Learn remote buttons", f"{len(remote.learned)} learned"),
                ("TV guide region", current["guide_region"] or "Off (aerial guide only)"),
                ("Switch the TV off and on with JoshBox", "On (HDMI-CEC)" if current["tv_power"] else "Off"),
                ("Test HDMI-CEC", f"Finds what your TV responds to (now HDMI {current['cec_physical'][0]})"),
                ("Recording light", RECORD_LIGHT_LABELS.get(current.get("record_light"), "GPIO 38 + internet light")),
                ("Test the front lights", "Shows each light in turn")]
        if share_enabled:
            rows.append(("Share recordings on the network", "On" if current["share"] else "Off"))
        if updater is not None and updater.enabled():
            from pvr.update import load_config
            config = load_config(state_dir)
            rows.append(("Update source", config["source"] if config else "Not set"))
        return rows
    address = network_address()
    rows = [("What's new", "About this update, and what to try next")]
    if updater is not None and updater.enabled():
        rows.append(("Software update", updater.label()))
    if address and share_enabled and current["share"]:
        rows.append(("Recordings on your network", f"http://{HOSTNAME}.local/  ·  http://{address}/"))
    else:
        rows.append(("Network address", address or "Not connected"))
    rows.append(("Report a problem", f"Open http://{report_host()}.local/report on a phone"))
    rows.append(("Restart JoshBox", "Press OK twice"))
    rows.append((ADVANCED, "Remote, guide region, TV control, lights, sharing"))
    return rows


def report_host():
    """The box's <name>.local (share_server's, which a branded build renames)."""
    try:
        from share_server import HOSTNAME as host
    except ImportError:
        host = HOSTNAME
    return host


def problem_card(state_dir):
    """Settings › Report a problem: the scrubbed summary card (desktop_report)."""
    import desktop_report
    hdd_logs = owner_settings.HDD_JOSHBOX / "logs"
    facts, _ = desktop_report.build(state_dir, desktop_report.LIVE_LOGS,
                                    hdd_logs if hdd_logs.is_dir() else None, report_host(),
                                    desktop_report.tuner_summary())
    print("NATIVE_REPORT shown", flush=True)
    return desktop_report.card(facts)


def record_light(state_dir, network_up=network_address):
    """The DvrMonitor LED callback for Settings > Recording light."""
    def led(state):
        try:
            choice = owner_settings.load(state_dir).get("record_light", "both") if state_dir else "both"
        except (OSError, ValueError):
            choice = "both"
        on = state == "on"
        if choice in ("both", "gpio38"):
            manager_get("/led/recording/" + ("on" if on else "off"), timeout=2)
        elif not on:
            manager_get("/led/recording/off", timeout=2)
        if choice in ("both", "internet"):
            manager_get("/led/internet/" + ("alert" if on else "on" if network_up() else "off"), timeout=2)
        if choice == "power":
            manager_get("/led/power/" + ("standby" if on else "on"), timeout=2)
    return led


def home_lines(menu, state_dir, monitor=None):
    """Home page cards: (heading, value, detail)."""
    import json
    cards = []
    active = monitor.snapshot()[0] if monitor is not None else ()
    if active:
        cards.append(("Recording now", active[0]["title"],
                      f"{len(active)} recordings" if len(active) > 1 else active[0]["channel"]))
    else:
        try:
            nxt = json.loads((Path(state_dir) / "recorder.json").read_text()).get("next")
        except (OSError, ValueError, AttributeError):
            nxt = None
        if isinstance(nxt, dict) and type(nxt.get("start")) is int:
            from desktop_ui import day_text, short_time
            when = f"{day_text(nxt['start'])} {short_time(nxt['start'])}"
            cards.append(("Next recording", str(nxt.get("title", "")), when))
        else:
            cards.append(("Recordings", f"{len(menu.library)} in your library", "Nothing scheduled"))
    cards.append(("Live TV", f"{len(menu.channels)} channels",
                  f"{len(menu.guide.channels)} in the guide" if menu.guide.channels else "Guide loading"))
    try:
        free = shutil.disk_usage(Path(ROOT) / "media/hdd/JoshBox").free
        cards.append(("Storage", f"{free / 1e9:.0f} GB free", "Internal hard drive"))
    except OSError:
        cards.append(("Storage", "Memory only", "Recordings need the hard drive"))
    address = network_address()
    cards.append(("Network", f"{HOSTNAME}.local" if address else "Not connected",
                  address or "Plug in Ethernet"))
    return cards


def playback_key(status):
    if status is not None:
        return status.pos // 1000, status.rate, bool(status.bytes_read)
    return None


def run(menu, playback, renderer, panels=None, live=None, remote=None, state_dir=None,
        share_enabled=False, updater=None, missed=None):
    listener = None
    remote = remote if remote is not None else Remote(None)
    os.environ["PLAYER_VOLUME_KEYS"] = remote.volume_keys()
    try:
        listener = subprocess.Popen(LOADER + ["/lib", "/tmp/nx-remote"], stdout=subprocess.PIPE)

        retry_at = 0.0

        def present():
            nonlocal retry_at
            system = system_info(playback.media_root, state_dir) if MAIN[menu.tab] == "System" else ()
            if system:
                system = list(menu.system_extra()) + list(system)
            if system and live is not None:
                system = [live.tuner_status(), f"TV channels {len(live.channels)}"] + system
            if renderer.present(desktop(menu, system, playback.status)) is False:
                retry_at = time.monotonic() + 0.3
            else:
                retry_at = 0.0

        light_test = None  # [step, due] while Settings > Test the front lights runs
        restart_armed = 0.0  # Settings > Restart JoshBox: a second OK within 5 s restarts
        cec_test = None  # Settings > Test HDMI-CEC while it runs
        last_key = time.monotonic()

        def light_step():
            nonlocal light_test
            step, _ = light_test
            if step > 0:
                manager_get(LIGHT_TEST[step - 1][2], timeout=2)
            if step >= len(LIGHT_TEST):
                stop_light_test()
                return
            label, on, _ = LIGHT_TEST[step]
            manager_get(on, timeout=2)
            menu.light_test = f"{step + 1} of {len(LIGHT_TEST)}:  {label}"
            light_test = [step + 1, time.monotonic() + LIGHT_STEP_SECONDS]
            print(f"NATIVE_LIGHT_TEST {on}", flush=True)

        def stop_light_test():
            nonlocal light_test
            if light_test is not None and 0 < light_test[0] <= len(LIGHT_TEST):
                manager_get(LIGHT_TEST[light_test[0] - 1][2], timeout=2)
            light_test, menu.light_test = None, None
            manager_get("/led/power/on", timeout=2)
            manager_get("/led/internet/" + ("on" if network_address() else "off"), timeout=2)
            if monitor is not None and monitor.led_state == "on":
                monitor.led("on")

        def watch_channel(index, reason):
            """Leave whatever plays and watch live channel `index` (1-based)."""
            if playback.process is not None:
                playback.stop()
            menu.playing = False
            menu.cursor, menu.recording, menu.stack = None, None, []
            menu.tab, menu.channel, menu.watching = MAIN.index("Live TV"), index, True
            menu.osd, menu.osd_until = True, 0.0
            live.watch(menu.current_channel)
            menu.live = {"state": "tuning"}
            print(f"NATIVE_LIVE watch ({reason})", flush=True)

        def caught_up(recording):
            """A recording in progress reached its live edge: switch to its channel live."""
            index = menu.live_channel(recording.channel) if live is not None else None
            if index is None:
                playback.stop()
                menu.finish("You have caught up with this recording")
                return
            watch_channel(index, "caught up with the recording")
            menu.notice = "Caught up: now watching live"

        with selectors.DefaultSelector() as selector:
            selector.register(listener.stdout, selectors.EVENT_READ)
            present()
            print("NATIVE_DESKTOP_READY", flush=True)
            event_buffer = b""
            pause_watch = growing_watch = None
            ignore_keys_until = 0.0
            monitor = getattr(panels, "monitor", None)

            def back_to_live(reason):
                nonlocal ignore_keys_until
                if playback.process is not None:
                    playback.stop()
                live.decode(True)
                menu.timeshifted, menu.behind_ms = False, 0
                menu.osd, menu.osd_until = True, time.monotonic() + OSD_SECONDS
                # The key that ended the player (Back) also reaches us: let it pass.
                ignore_keys_until = time.monotonic() + 1.0
                print(f"NATIVE_LIVE back to live ({reason})", flush=True)
                present()

            digits_due = 0.0

            def tune_digits():
                number, menu.digits = menu.digits, ""
                index = next((i for i, c in enumerate(menu.channels, 1)
                              if getattr(c, "lcn", None) == int(number)), None)
                if index is None:
                    menu.notice = f"There is no channel {number}"
                    menu.osd, menu.osd_until = True, time.monotonic() + OSD_SECONDS
                    return
                menu.channel, menu.watching, menu.notice = index, True, ""
                menu.osd, menu.osd_until = True, 0.0
                live.watch(menu.current_channel)
                menu.live = {"state": "tuning"}
                print(f"NATIVE_LIVE number {number}", flush=True)

            def standby(on):
                if on:
                    if menu.timeshifted:
                        back_to_live("standby")
                    playback.stop()
                    if live is not None:
                        live.stop()
                    menu.playing = menu.watching = False
                    menu.live, menu.information, menu.resume_prompt = None, None, None
                    menu.tab, menu.recording, menu.programme, menu.stack = 0, None, None, []
                    menu.channel = menu.cursor = menu.setting = None
                    menu.learning, menu.digits = None, ""
                menu.standby = on
                manager_get("/led/power/" + ("standby" if on else "on"), timeout=2)
                current = owner_settings.load(state_dir)
                if current["tv_power"]:
                    tv_power(on, current["cec_physical"], current["cec_device"], current["cec_logical"],
                             method=current["cec_method"])
                print(f"NATIVE_POWER {'standby' if on else 'on'}", flush=True)

            loop_started = time.monotonic()
            while renderer.process.poll() is None and listener.poll() is None:
                if retry_at and time.monotonic() >= retry_at:
                    present()
                if light_test is not None and time.monotonic() >= light_test[1]:
                    light_step()
                    present()
                growing = playback.recording if menu.playing else None
                if growing is not None and getattr(growing, "growing", False) and growing.started_at:
                    # Same rules as live pause (desktop_timeshift.PauseWatch): nothing skipped.
                    if growing_watch is None or growing_watch[0] is not growing:
                        growing_watch = (growing, PauseWatch())
                    status = playback.status
                    edge = (time.time() - growing.started_at) * 1000
                    if (status is not None and status.bytes_read
                            and growing_watch[1].go_live(status, edge)):
                        growing_watch = None
                        caught_up(growing)
                        present()
                else:
                    growing_watch = None
                if menu.digits and digits_due and time.monotonic() >= digits_due and live is not None:
                    digits_due = 0.0
                    tune_digits()
                    present()
                remote.flush_unknown()
                previous_status = playback_key(playback.status)
                event = playback.poll()
                if menu.timeshifted:
                    if event is not None and event.kind in ("ended", "failed", "timeout"):
                        back_to_live(event.kind)
                        event = None
                    elif playback.process is not None and live.buffer is not None:
                        buffered = live.buffer.buffered_ms()
                        status = playback.status
                        behind = buffered - status.pos if status is not None else 0
                        if abs(behind - menu.behind_ms) >= 1000:
                            menu.behind_ms = behind
                            present()
                        if pause_watch.go_live(status, buffered):
                            back_to_live("live edge")
                    elif live.buffer is None:
                        back_to_live("buffer closed")
                if event is not None:
                    print(f"NATIVE_PLAYER {event.kind} rc={event.returncode} "
                          f"elapsed={event.elapsed:.3f}s", flush=True)
                    row = (menu.recordings[menu.recording] if menu.playing and menu.recording is not None
                           and menu.recording < len(menu.recordings) else None)
                    if (event.kind in ("ended", "failed") and row is not None
                            and getattr(row, "growing", False)):
                        caught_up(row)  # the end of a recording in progress is live TV
                        present()
                        event = None
                if event is not None:
                    if event.kind == "ended":
                        menu.finish("Recording finished")
                        present()
                    elif event.kind in ("failed", "timeout"):
                        message = ("The player reported an error" if event.kind == "failed"
                                   else "The player did not report media data")
                        menu.finish(message, error=True)
                        present()
                if event is not None and event.kind == "data":
                    menu.osd_until = time.monotonic() + OSD_SECONDS
                if live is not None:
                    scan, session = live.snapshot()
                    if (scan, session) != (menu.scan, menu.live):
                        if session and session["state"] == "playing" and (
                                not menu.live or menu.live.get("state") != "playing"):
                            menu.osd_until = time.monotonic() + OSD_SECONDS
                        if scan and scan.get("finished") and menu.channels is not live.channels:
                            menu.channels = live.channels
                            print(f"NATIVE_LIVE scan finished channels={len(live.channels)}", flush=True)
                        if session != menu.live and session:
                            print(f"NATIVE_LIVE {session['state']} {session['error']}", flush=True)
                        menu.scan, menu.live = scan, session
                        if menu.watching or menu.section in ("Live TV", "System"):
                            present()
                    if menu.section == "Live TV" and not menu.watching:
                        text = live.tuner_status()
                        if text != menu.tuner_text:
                            menu.tuner_text = text
                            present()
                if ((menu.playing or menu.watching) and menu.osd_until
                        and time.monotonic() >= menu.osd_until):
                    menu.osd_until = 0
                    menu.osd = False
                    present()
                elif ((menu.playing or menu.timeshifted)
                      and previous_status != playback_key(playback.status)):
                    present()
                if panels is not None and panels.update(menu):
                    present()
                if missed is not None and missed.poll(menu):
                    present()  # a failed recording (issue #3): shown once, over playback too
                if cec_test is not None and not cec_test.done and menu.help != cec_test.card():
                    menu.help = cec_test.card()  # e.g. the listening result arrived
                    present()
                idle = (time.monotonic() - last_key > IDLE_AFTER and not menu.playing
                        and not menu.watching and not recording_soon(state_dir))
                if updater is not None and updater.tick(idle):
                    status = updater.status()
                    if status.get("state") in ("available", "ready", "error"):
                        menu.toast(status.get("message", ""), "error" if status["state"] == "error" else "ok",
                                   seconds=10)
                    present()
                if live is not None:
                    live.maintain()
                    if live.adopted_ms >= 20000:
                        minutes = live.adopted_ms // 60000
                        menu.toast(f"Back on {live.current.name}: rewind up to "
                                   + (f"{minutes} min" if minutes else f"{live.adopted_ms // 1000} s"), "ok")
                        live.adopted_ms = 0
                        present()
                if menu.expire_toasts():
                    present()
                spent = (time.monotonic() - loop_started) * 1000
                if spent > SLOW_LOOP_MS:  # anything here delays the next button press
                    print(f"NATIVE_SLOW loop_ms={spent:.0f} tab={menu.tab} watching={menu.watching} "
                          f"playing={menu.playing}", flush=True)
                if not selector.select(timeout=0.1):
                    loop_started = time.monotonic()
                    continue
                loop_started = time.monotonic()
                data = os.read(listener.stdout.fileno(), 4096)
                if not data:
                    break
                *lines, event_buffer = (event_buffer + data).split(b"\n")
                if len(event_buffer) > 512:
                    event_buffer = b""
                for line in lines:
                    fields = line.decode(errors="replace").split()
                    if len(fields) < 4 or fields[0] != "IR" or fields[2:4] != ["00000000", "00000010"]:
                        continue
                    if time.monotonic() < ignore_keys_until:
                        continue
                    if menu.learning is not None:
                        if menu.learning.press(fields[1]):
                            if menu.learning.learned != remote.learned:
                                remote.save(menu.learning.learned)
                                os.environ["PLAYER_VOLUME_KEYS"] = remote.volume_keys()
                            if menu.learning.done:
                                count = len(menu.learning.learned)
                                menu.learning, menu.notice = None, f"{count} remote buttons learned and saved"
                                print(f"NATIVE_REMOTE learned={count}", flush=True)
                            present()
                        continue
                    last_key = time.monotonic()
                    if cec_test is not None:  # Settings > Test HDMI-CEC owns the remote
                        cec_test.key(remote.name(fields[1]) or "")
                        menu.help = None if cec_test.done else cec_test.card()
                        if cec_test.done:
                            cec_test = None
                        present()
                        continue
                    action = menu.key(remote.name(fields[1]))
                    if action is None:
                        continue
                    started = time.monotonic()
                    if action in ("schedule", "record_now", "series") and live is not None:
                        live.release_background("recording requested")  # recordings first
                    if action == "osd":
                        menu.osd_until = time.monotonic() + OSD_SECONDS
                    if action == "stop":
                        playback.stop()
                    elif action == "power":
                        standby(not menu.standby)
                    elif action == "digits":
                        digits_due = time.monotonic() + DIGIT_SECONDS
                        if len(menu.digits) == 3:
                            digits_due = time.monotonic()
                    elif action == "digits_now":
                        digits_due = time.monotonic()
                    elif action == "guide_load" and panels is not None:
                        if menu.cursor is not None:
                            panels.load_guide(menu.cursor.start)
                    elif action == "watch" and live is not None:
                        index = menu.live_channel(menu.information.channel)
                        menu.information = None
                        if index is not None:
                            watch_channel(index, "from the guide")
                    elif action == "cancel_recording" and panels is not None:
                        item = menu.information
                        menu.notice = ("Cancelling the recording" if panels.cancel(
                            item.dvr_uuid, item.dvr_state == "recording")
                            else "A recording request is already pending")
                        menu.information = None
                    elif action == "forget":
                        row = menu.recordings[menu.recording]
                        playback.forget(row.path)
                        menu.notice = "Removed from Continue watching"
                        if menu.stack and menu.stack[-1][0][menu.stack[-1][1]].title == CONTINUE:
                            menu.recordings = [r for r in menu.recordings if r is not row]
                            if not menu.recordings:
                                menu.recordings, menu.recording, menu.stack = menu.library_view(), 0, []
                            else:
                                menu.recording = min(menu.recording, len(menu.recordings) - 1)
                        elif not menu.stack:
                            menu.recordings = menu.library_view()
                            menu.recording = min(menu.recording, len(menu.recordings) - 1)
                        print("NATIVE_DVR forget resume", flush=True)
                    elif action == "light_test_stop":
                        stop_light_test()
                    elif action == "devmode" and state_dir is not None:
                        import devmode
                        if devmode.enabled(state_dir):
                            devmode.disable(state_dir)
                            menu.notice = "Developer mode disabled"
                        else:
                            devmode.enable(state_dir, "remote")
                            menu.notice = (f"Developer mode enabled — restart and update controls "
                                           f"unlocked at http://{HOSTNAME}.local/control")
                        print(f"NATIVE_DEVMODE {'on' if devmode.enabled(state_dir) else 'off'}", flush=True)
                    elif action == "setting" and state_dir is not None:
                        label = menu.settings_rows()[menu.setting][0]
                        current = owner_settings.load(state_dir)
                        if label == "Learn remote buttons":
                            menu.learning, menu.setting = Learning(remote.learned), None
                        elif label == "TV guide region":
                            choices = ("",) + REGIONS
                            region = choices[(choices.index(current["guide_region"]) + 1) % len(choices)
                                             if current["guide_region"] in choices else 1]
                            owner_settings.save(state_dir, guide_region=region)
                            apply_timezone(state_dir)
                            menu.notice = (f"Guide region {region}: the guide downloads within a minute"
                                           if region else "Internet guide off")
                        elif label == "Recording light":
                            options = RECORD_LIGHTS
                            choice = current.get("record_light", "both")
                            choice = options[(options.index(choice) + 1) % len(options)
                                             if choice in options else 0]
                            owner_settings.save(state_dir, record_light=choice)
                            menu.notice = "Recording light: " + RECORD_LIGHT_LABELS[choice]
                            if monitor is not None and monitor.led_state == "on":
                                monitor.led("on")
                        elif label == "Test the front lights":
                            light_test = [0, 0.0]
                            light_step()
                        elif label == "Report a problem":
                            menu.help = problem_card(state_dir)
                        elif label == "What's new":
                            import desktop_news
                            menu.help = desktop_news.card() or ("What's new", "Nothing written for this update", [])
                        elif label == "Test HDMI-CEC":
                            cec_test = CecTest(state_dir, cec_command)
                            menu.help = cec_test.card()
                        elif label == "Switch the TV off and on with JoshBox":
                            owner_settings.save(state_dir, tv_power=not current["tv_power"])
                            menu.notice = ("The TV follows JoshBox's power button" if not current["tv_power"]
                                           else "The TV is left alone")
                        elif label == "Software update" and updater is not None:
                            if updater.running():
                                menu.notice = updater.label()
                            elif (updater.status().get("state") == "ready"
                                  and updater.label() != "All up to date"):
                                menu.notice = updater.label()
                            else:
                                updater.choose()
                                menu.notice = ("Installing the update: keep JoshBox on"
                                               if updater.action == "install" else "Checking for an update")
                        elif label == "Update source":
                            menu.notice = f"Change it at http://{HOSTNAME}.local/control"
                        elif label == "Restart JoshBox":
                            busy = busy_reason(state_dir)
                            if updater is not None and updater.running() and updater.action == "install":
                                menu.notice = "Wait for the update to finish installing"
                            elif busy:
                                menu.toast(f"Not restarting: {busy}", "error")
                            elif time.monotonic() < restart_armed:
                                menu.toast("Restarting JoshBox: back in about 2 minutes", "ok", seconds=30)
                                present()
                                ok, message = restart_box(state_dir, "settings")
                                if not ok:
                                    menu.toast(message, "error")
                            else:
                                restart_armed = time.monotonic() + 5
                                menu.toast("Press OK again to restart JoshBox", seconds=5)
                        elif label == "Share recordings on the network":
                            owner_settings.save(state_dir, share=not current["share"])
                            menu.notice = "Sharing " + ("on" if not current["share"] else "off")
                    elif action == "scan" and live is not None:
                        live.scan()
                        menu.scan = live.snapshot()[0]
                    elif action == "tune" and live is not None and menu.current_channel:
                        live.watch(menu.current_channel)
                        menu.live = {"state": "tuning"}
                    elif action == "unwatch" and live is not None:
                        live.stop()
                        menu.live = None
                    elif action in ("pause", "rewind") and live is not None:
                        if live.pause_ready():
                            start = live.buffer.buffered_ms() - SWITCH_BACK_MS
                            if action == "rewind":  # play from 15 s back; Rewind again goes faster
                                start = max(live.buffer.earliest_ms(), start - REWIND_MS)
                            if live.decode(False) and playback.start_buffer(
                                    live.buffer.ts, live.buffer.nav, start, paused=action == "pause"):
                                menu.timeshifted, pause_watch = True, PauseWatch()
                                print(f"NATIVE_LIVE paused start_ms={start}", flush=True)
                            else:
                                live.decode(True)
                                menu.notice = "Pause is unavailable"
                        else:
                            menu.notice = ("Pause is getting ready" if live.buffer is not None
                                           else "Pause is unavailable")
                        menu.osd, menu.osd_until = True, time.monotonic() + OSD_SECONDS
                    elif action == "record_live" and panels is not None and menu.current_channel:
                        item = menu.channel_programme(menu.current_channel)
                        if item is not None:
                            menu.open_information(item, record=True)
                        elif panels.lookup_now(menu.current_channel.name):
                            menu.notice = "Finding the programme on now"
                        menu.osd, menu.osd_until = True, time.monotonic() + OSD_SECONDS
                    elif action in ("delete", "delete_folder"):
                        if action == "delete":
                            rows, folder = [menu.recordings[menu.recording]], None
                        else:
                            folder, rows = menu.folder_delete
                            menu.folder_delete = None

                        def delete_one(row):
                            removed = menu.stock_delete(row.path)  # None: not an original recording
                            if removed is not None:
                                print(f"NATIVE_STOCK_DELETE files={removed}", flush=True)
                            if removed is not None:
                                return bool(removed)
                            if monitor is not None and monitor.delete(row.path):
                                return True
                            # Not a Tvheadend entry (uploads, 2026-12-10): remove the file and
                            # its sidecar, only inside JoshBox's own recordings folders.
                            return menu.delete_file(row)

                        gone = []
                        for row in rows:
                            if delete_one(row):
                                forget_files(row.path)
                                playback.forget(row.path)
                                gone.append(row)
                        menu.forget_deleted(gone)
                        menu.library = [r for r in menu.library if all(r is not g for g in gone)]
                        if folder is not None:  # back to the top level, rebuilt without them
                            menu.recordings, menu.recording, menu.stack = menu.library_view(), 0, []
                        else:
                            menu.recordings = [r for r in menu.recordings if all(r is not g for g in gone)]
                            if not menu.recordings and menu.stack:
                                # The folder is empty now: rebuild the top level.
                                menu.recordings, menu.recording, menu.stack = menu.library_view(), 0, []
                        if not menu.recordings:
                            menu.recording = None
                        else:
                            menu.recording = min(menu.recording or 0, len(menu.recordings) - 1)
                        print(f"NATIVE_DVR deleted {len(gone)} of {len(rows)}", flush=True)
                        if len(gone) == len(rows):
                            menu.toast("Recording deleted" if folder is None
                                       else f"Deleted {len(gone)} recordings from {folder.title}", "ok")
                        elif gone:
                            menu.toast(f"Deleted {len(gone)} of {len(rows)} recordings", "error")
                        else:
                            menu.error = "Could not delete the recording"
                    elif action == "series" and menu.rules_file is not None:
                        from pvr.recorder import add_series_rule
                        title = menu.information.title
                        try:
                            added = add_series_rule(menu.rules_file, title, menu.information.channel)
                            menu.notice = ("Series rule added   recordings follow the guide" if added
                                           else "A rule for this series already exists")
                        except OSError:
                            menu.notice = "Could not save the series rule"
                        menu.programmes["Rules"] = rule_programmes(menu.rules_file)
                        menu.information = None
                    elif action == "delete_rule" and menu.rules_file is not None:
                        removed = delete_rule(menu.rules_file, menu.information.rule_id)
                        menu.notice = "Rule deleted" if removed else "The rule was already removed"
                        menu.programmes["Rules"] = rows = rule_programmes(menu.rules_file)
                        menu.information = None
                        menu.programme = min(menu.programme or 0, len(rows) - 1) if rows else None
                    elif action == "record_now" and panels is not None:
                        item = menu.information
                        menu.notice = ("Requesting a recording" if panels.schedule_now(item.channel_uuid, item.title)
                                       else "A recording request is already pending")
                        menu.information = None
                    elif action == "schedule":
                        menu.notice = ("Requesting a recording" if panels.schedule(
                            menu.information.event_id, menu.information.channel_uuid,
                            menu.information.start, menu.information.stop)
                                       else "A recording request is already pending")
                        menu.information = None
                    present()
                    print(f"NATIVE_DESKTOP {action} tab={menu.tab} row={menu.recording} "
                          f"ack_ms={(time.monotonic() - started) * 1000:.1f}", flush=True)
                    if action == "play":
                        try:
                            playback.start(menu.recordings[menu.recording],
                                           from_start=menu.play_from_start)
                        except (OSError, ValueError) as error:
                            # Avoid writing local recording names into public operational logs.
                            message = str(error) if isinstance(error, ValueError) else "Could not open recording"
                            menu.finish(message, error=True)
                            present()
            # A manual shutdown raises SystemExit from the signal handler.
            # Falling out of the input loop means one of the owned clients lost service.
            raise RuntimeError("A desktop renderer or remote input client exited")
    finally:
        if updater is not None:
            updater.stop()
        try:
            playback.stop()
            if live is not None:
                live.close()
        finally:
            try:
                stop(listener)
            finally:
                if listener is not None:
                    listener.stdout.close()
                renderer.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--media-root", type=Path, default=Path(ROOT) / "tmp")
    parser.add_argument("--preview", type=Path, help="write the frame's surface commands instead of starting hardware")
    parser.add_argument("--section", choices=MAIN, default="Home", help="initial page in the preview")
    parser.add_argument("--tvheadend", nargs="?", const="http://127.0.0.1:9981",
                        help="show channel and EPG grids from a local Tvheadend")
    parser.add_argument("--recorder", choices=("ram", "hdd"),
                        help="Tvheadend records (docs/RECORDING_SPEC.md); live TV stays on tuner 4")
    parser.add_argument("--stock-hdd", type=Path, default=Path(ROOT) / "media/hdd",
                        help="read-only mount of the original Fetch HDD (inside the chroot)")
    parser.add_argument("--state-file", type=Path,
                        default=owner_settings.state_directory() / "resume.json",
                        help="resume positions; settings and the rest share its folder")
    parser.add_argument("--share", action="store_true",
                        help="the home-network sharing server runs (Settings shows its switch)")
    args = parser.parse_args()
    media_root = args.media_root.resolve()
    load_error = ""
    try:
        recordings = discover_recordings(media_root)
    except OSError:
        recordings = []
        load_error = "Media directory is unavailable"
    roots = [media_root]
    # JoshBox DVR recordings (Tvheadend, one folder per title): HDD or RAM test mode.
    # Rescanned whenever the library opens, so new recordings appear without a restart.
    dvr_roots = [Path(ROOT) / "media/hdd/JoshBox/recordings", Path(ROOT) / "media/ram-recordings"]
    roots += [d.resolve() for d in dvr_roots]
    if (args.stock_hdd / "PVR").is_dir():
        try:
            recordings = recordings + stock_recordings(args.stock_hdd)
            roots.append(args.stock_hdd.resolve() / "PVR")
        except (OSError, ValueError):
            load_error = "The HDD recordings could not be read"
    static_recordings = list(recordings)  # local media and the stock HDD library
    dvr_resolved = [d.resolve() for d in dvr_roots]
    monitor = None

    def in_dvr(path):
        try:
            resolved = Path(path).resolve()
        except (OSError, RuntimeError):
            return False
        return any(resolved.is_relative_to(root) for root in dvr_resolved)

    def recording_now():
        """Recordings in progress (Tvheadend), playable while they grow."""
        if monitor is None:
            return []
        rows = []
        for item in monitor.snapshot()[0]:
            path = Path(item["filename"])
            if in_dvr(path) and path.is_file():
                title = item["title"] + (": " + item["subtitle"] if item["subtitle"] else "")
                rows.append(Recording(path, title[:240], None, item["channel"], None, "",
                                      "", item["title"], growing=True,
                                      started_at=item.get("start")))
        return rows


    def dvr_recordings(skip=()):
        found = []
        for dvr in dvr_roots:
            if dvr.is_dir():
                try:
                    found += [r for r in discover_recordings(dvr, recursive=True)
                              if str(Path(r.path).resolve()) not in skip]
                except OSError:
                    pass
        return found

    recordings = static_recordings + dvr_recordings()
    menu = Menu(recordings)
    menu.delete_file = lambda row: delete_recording_file(row, in_dvr)
    stock_hdd = args.stock_hdd if (args.stock_hdd / "PVR").is_dir() else None

    def can_delete(recording):
        # JoshBox recordings, and (owner decision 2026-12-10) original Fetch recordings
        # on the HDD when it is mounted read-write.
        return in_dvr(recording.path) or (stock_hdd is not None and is_stock(recording.path, stock_hdd)
                                           and stock_writable(stock_hdd))
    menu.can_delete = can_delete
    menu.stock_delete = lambda path: (delete_stock(path, stock_hdd) if stock_hdd is not None
                                      and is_stock(path, stock_hdd) else None)
    if args.preview is not None:
        menu.tab = MAIN.index(args.section)
        if args.section == "Recordings":
            menu.key("ok")
        frame = desktop(menu, system_info(media_root))
        args.preview.write_bytes(frame.encode())  # fetch-surface commands (tools/preview_ui.py renders PNGs)
        return

    state_dir = args.state_file.parent
    try:
        import desktop_news
        news = desktop_news.unseen(state_dir)
        if news is not None:
            menu.help = news  # once, the first time this update starts
    except Exception as error:  # never stop the desktop over it
        print(f"NATIVE_NEWS_ERROR {error.__class__.__name__}", flush=True)
    apply_timezone(state_dir)
    remote = Remote(state_dir if state_dir.is_dir() else None)
    if (Path(ROOT) / CEC[-1].lstrip("/")).is_file():  # CEC runs inside the tuner chroot
        cec_probe(state_dir=state_dir)
    import devmode
    devmode.tidy(state_dir)  # developer mode off: updates only from GitHub releases
    updater = Updater(state_dir, Path(owner_settings.__file__).with_name("update.py"),
                      stick=owner_settings.STICK,
                      download=owner_settings.HDD_JOSHBOX / "updates" if args.recorder == "hdd" else None)
    menu.settings_rows = lambda: settings_rows(state_dir, remote, args.share, updater, menu.in_advanced)
    # Background indexing waits during playback and live TV (the live buffer has its own
    # follower), so it never competes with pause and FF/RW.
    indexer = Indexer(ROOT, dvr_roots, busy=lambda: playback.process is not None or menu.watching
                      or menu.timeshifted)
    playback = Playback(ROOT, roots, PLAYER, state_file=args.state_file, indexer=indexer)
    menu.resume_lookup = playback.resume_for

    def library_view():
        growing = recording_now()
        menu.library = static_recordings + dvr_recordings({str(r.path.resolve()) for r in growing})
        marked = {key.rsplit("|", 2)[0]: order for order, key in enumerate(playback.resume)}
        resumed = sorted((r for r in menu.library if str(r.path) in marked and r.index is not None),
                         key=lambda r: -marked[str(r.path)])
        return group_library(menu.library, resumed, growing)

    menu.library_view = library_view

    def forget_deleted(rows):
        """Deleted originals leave the start-up list too, or the next rebuild brings them
        back (2026-12-10: Delete folder removed 45 originals, which then reappeared)."""
        gone = {id(r) for r in rows}
        static_recordings[:] = [r for r in static_recordings if id(r) not in gone]
    menu.forget_deleted = forget_deleted
    menu.system_extra = lambda: [line for line in [hdd_status.notice()] if line] + (
        recorder_lines(args.state_file.parent, indexer) if args.recorder else [indexer.state])
    menu.notice = load_error
    disk = hdd_status.notice(toast=True)  # owner, 2026-12-15: say so, never fail silently
    if disk:
        menu.toast(disk, "error", seconds=30)
    if remote.needs_learning():
        menu.toast("New remote buttons to learn: Settings › Advanced"
                   if remote.version == 2 else "Teach JoshBox your remote: Settings › Advanced",
                   seconds=20)
    menu.home_lines = lambda: home_lines(menu, state_dir, monitor)
    panels = live = missed = None
    if args.tvheadend is None:
        live = LiveTV(args.state_file.parent, buffers=buffer_factory(args.recorder or "ram", ROOT),
                      indexer=indexer)
        live.background_ok = lambda: not recording_soon(state_dir)
        menu.live_tv, menu.channels = True, live.channels
        if args.recorder:
            from pvr.tvheadend import BackendError, Tvheadend
            backend = Tvheadend("http://127.0.0.1:9981")
            panels = PvrPanels(backend, BackendError, names=("DVR Jobs",))
            panels.guide_status = lambda: status_text(state_dir / "xmltv.json")
            panels.guide_file = state_dir / "xmltv.json"
            panels.load_guide()
            panels.monitor = monitor = DvrMonitor(backend, BackendError, led=record_light(state_dir))
            missed = MissedNotices(state_dir)  # issue #3: failed recordings, once each
            monitor.start()
            menu.series, menu.rules_file = True, args.state_file.parent / "rules.json"
            menu.programmes["Rules"] = rule_programmes(menu.rules_file)
            menu.service_status.update({"TV Guide": "Loading the guide channels",
                                        "DVR Jobs": "Loading recordings", "Rules": ""})
    else:
        try:
            from pvr.tvheadend import BackendError, Tvheadend
            panels = PvrPanels(Tvheadend(args.tvheadend), BackendError)
            menu.service_status.update({name: "Loading local television data"
                                        for name in ("Live TV", "TV Guide", "DVR Jobs")})
        except ImportError:
            menu.service_status.update({name: "Tvheadend client is unavailable"
                                        for name in ("Live TV", "TV Guide")})
        except ValueError as error:
            parser.error(str(error))

    def finish(signum, frame):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, finish)
    indexer.start()
    try:
        run(menu, playback, Surface(), panels, live, remote, state_dir, args.share, updater,
            missed=missed)
    finally:
        indexer.close()
        if monitor is not None:
            monitor.close()
        if panels is not None:
            panels.close()


if __name__ == "__main__":
    main()
