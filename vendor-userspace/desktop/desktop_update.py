"""Software update and restart, from the TV (Settings) and http://joshbox.local/control.

Updates come only from this project's GitHub releases, signed with Ed25519 (owner decision
2026-12-15; pvr/update.py). The box checks when idle and asks on the TV before installing;
Restart is in Settings and on the web page. Nothing runs between update checks (pvr/update.py
is a short-lived process), so idle RAM is unchanged. A local update server on the Pi
(tools/update_server.py) is for developer mode only.

Restarting is refused while a recording runs or one starts within 10 minutes. The web page
uses a per-start form token (another site cannot press its buttons); tools/deploy.py uses
/control/api, signed (HMAC-SHA256) with this box's own control key, and only for status,
check, install and restart.

The control key is made on the box the first time the share server starts (random, 128 bits,
<state>/control-key, mode 600) and never leaves it over the network. The developer reads it
off the TV: System tab, shown only in developer mode (or once over the serial console). Each
box has its own, so knowing one box's key gives nothing on another.
"""
import hashlib
import hmac
import html
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import threading
import time
import urllib.parse

import devmode
import desktop_web
from pvr.update import load_config

IDLE_AFTER = 600.0  # no key pressed for this long, nothing playing or recording
CHECK_EVERY = 6 * 3600.0
RECORDING_MARGIN = 600
API_WINDOW = 300  # signed requests must be this fresh (seconds)
ACTIONS = ("check", "install", "restart")
CONTROL_KEY = "control-key"


def control_key(state_dir, create=True):
    """This box's /control/api key (16 random bytes, kept as hex in <state>/control-key,
    mode 600), made the first time it is needed. None when it can't be read or made."""
    path = Path(state_dir) / CONTROL_KEY
    for _ in range(2):
        try:
            key = bytes.fromhex(path.read_text().strip())
            return key if len(key) >= 16 else None
        except FileNotFoundError:
            if not create:
                return None
        except (OSError, ValueError):
            return None
        try:  # O_EXCL: the desktop and the share server may both get here first
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            continue
        except OSError:
            return None
        with os.fdopen(descriptor, "w") as out:
            out.write(secrets.token_hex(16) + "\n")
            out.flush()
            os.fsync(out.fileno())
        print("JOSHBOX_CONTROL_KEY created", flush=True)
    return None


def spaced(key):
    """The key as the TV shows it: groups of four hex digits."""
    text = key.hex()
    return " ".join(text[i:i + 4] for i in range(0, len(text), 4))


def busy_reason(state_dir, now=None, margin=RECORDING_MARGIN):
    """Why the box should not restart (or lend a tuner) now, or None."""
    try:
        summary = json.loads((Path(state_dir) / "recorder.json").read_text())
        if summary.get("recording"):
            return "a recording is running"
        start = (summary.get("next") or {}).get("start")
    except (OSError, ValueError, AttributeError):
        return "the recorder has not reported yet"
    now = time.time() if now is None else now
    if type(start) in (int, float) and start - now < margin:
        return "a recording starts within 10 minutes"
    return None


# Detached (own session), because stopping the supervisor also stops whoever asked. $1 is
# the supervisor's process id: never a name pattern (2026-12-10: `pkill -f` on a pattern
# also matched this script's own command line, so it stopped itself before rebooting).
# Each step is traced to the HDD logs, then to the stick once the HDD is unmounted, so
# a restart that goes wrong can be read afterwards at joshbox.local/logs.
SHUTDOWN = r"""
hdd=/tmp/fetch-tuner/media/hdd stick=/mnt/fl-state
trace() {
  line="$(date +%H:%M:%S) $*"
  echo "JOSHBOX_RESTART $*" > /dev/console 2>/dev/null
  { grep -q " $hdd xfs rw" /proc/mounts && echo "$line" >> $hdd/JoshBox/logs/restart-trace.log; } 2>/dev/null ||
  { grep -q " $stick vfat rw" /proc/mounts && mkdir -p $stick/joshbox-state/logs &&
    echo "$line" >> $stick/joshbox-state/logs/restart-trace.log; } 2>/dev/null
}
trace "begin supervisor=$1"
sleep 1
case "$1" in ''|*[!0-9]*) ;; *) kill -TERM "$1" 2>/dev/null ;; esac
i=0
while [ -n "$1" ] && kill -0 "$1" 2>/dev/null && [ $i -lt 25 ]; do sleep 1; i=$((i+1)); done
trace "services stopped after ${i}s"
sync
for m in $hdd $stick; do
  grep -q " $m " /proc/mounts || continue
  if umount "$m" 2>/dev/null; then r=unmounted
  elif mount -o remount,ro "$m" 2>/dev/null; then r=read-only
  else r=busy; fi
  trace "$m $r"
done
sync
reboot
sleep 20
echo "JOSHBOX_RESTART init did not reboot; forcing" > /dev/console 2>/dev/null
sync
reboot -f
"""


def supervisor_pid(pid=None, proc=Path("/proc")):
    """The supervise.py process above this one (desktop or share server), or None."""
    pid = os.getpid() if pid is None else pid
    for _ in range(6):
        try:
            stat = (proc / str(pid) / "stat").read_text()
            pid = int(stat.rsplit(")", 1)[1].split()[1])  # field 4: parent
            command = (proc / str(pid) / "cmdline").read_bytes().split(b"\0")
        except (OSError, ValueError, IndexError):
            return None
        if pid <= 1:
            return None
        if any(part.endswith(b"supervise.py") for part in command):
            return pid
    return None


def restart(state_dir, reason, runner=None, log=print):
    """Restart the Fetch (the stick boots JoshBox again). Returns (ok, message)."""
    busy = busy_reason(state_dir)
    if busy:
        return False, f"Not restarting: {busy}"
    log(f"JOSHBOX_RESTART reason={reason}", flush=True)
    try:
        with open(Path(state_dir) / "restart.log", "a") as record:
            record.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {reason}\n")
    except OSError:
        pass
    os.sync()
    runner = runner or (lambda argv: subprocess.Popen(
        argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True))
    try:
        runner(["sh", "-c", SHUTDOWN, "joshbox-restart", str(supervisor_pid() or "")])
    except OSError as error:
        return False, f"Restart failed: {error.__class__.__name__}"
    return True, "Restarting JoshBox"


class Updater:
    def __init__(self, state_dir, script, stick=Path("/mnt/fl-state"), download=None,
                 clock=time.monotonic, popen=subprocess.Popen):
        self.state_dir, self.script = Path(state_dir), Path(script)
        self.stick, self.download = Path(stick), download
        self.clock, self.popen = clock, popen
        self.process, self.action = None, None
        self.last_check = None

    def enabled(self):
        """A stick payload to update, and a key to check releases with (built in)."""
        return (self.stick / "joshbox").is_dir() and load_config(self.state_dir) is not None

    def status(self):
        """The last check's result, or {} when it no longer applies: it offered a release that
        is older than the one running (e.g. "ready: 0.1.0-rc.1" saved before the stick was
        moved on to rc.2), so the TV checks again instead of repeating an old offer. An offer
        equal to the running version stays: label() reads it as "All up to date"."""
        try:
            value = json.loads((self.state_dir / "update-status.json").read_text())
        except (OSError, ValueError):
            return {}
        if not isinstance(value, dict):
            return {}
        from pvr.update import release_version
        offered, running = release_version(value.get("available", "")), \
            release_version(self.running_version())
        if (value.get("state") in ("ready", "available") and offered is not None
                and running is not None and offered < running):
            return {}
        return value

    def label(self):
        if not self.enabled():
            return "Off (no release key in this build)"
        if self.running():
            return "Installing…" if self.action == "install" else "Checking…"
        status = self.status()
        if status.get("state") == "ready" and status.get("available") == self.running_version():
            return "All up to date"  # the restart has happened since the update was installed
        return status.get("message") or "Not checked yet"

    def running_version(self):
        from pvr.update import running_version
        return running_version()

    def running(self):
        if self.process is not None and self.process.poll() is not None:
            self.process = None
        return self.process is not None

    def start(self, action):
        if self.running() or not self.enabled():
            return False
        argv = [sys.executable, "-I", str(self.script), action,
                "--stick", str(self.stick), "--state", str(self.state_dir)]
        if self.download is not None:
            argv += ["--download", str(self.download)]
        self.process = self.popen(argv, stdin=subprocess.DEVNULL)
        self.action = action
        if action == "check":
            self.last_check = self.clock()
        print(f"JOSHBOX_UPDATE {action}", flush=True)
        return True

    def choose(self):
        """OK on the TV: install when an update is waiting, otherwise check."""
        return self.start("install" if self.status().get("state") == "available" else "check")

    def tick(self, idle=False):
        """From the desktop loop. True when a run just finished (show the result).
        Checks only while the box is idle, at most every 6 hours."""
        if self.process is not None:
            if self.process.poll() is None:
                return False
            self.process = None
            return True
        if idle and (self.last_check is None or self.clock() - self.last_check >= CHECK_EVERY):
            self.start("check")
        return False

    def stop(self):
        """Stop a check; an install is left to finish (it guards its own renames)."""
        if self.process is not None and self.action == "check" and self.process.poll() is None:
            self.process.terminate()


def set_source(state_dir, url):
    """Developer mode: point updates at another server. The trusted keys stay the same (the
    built-in release keys, plus any "public_key" already in update.json)."""
    parts = urllib.parse.urlsplit(url.strip())
    if parts.scheme not in ("http", "https") or not parts.hostname or len(url) > 200:
        return False
    path = Path(state_dir) / "update.json"
    try:
        config = json.loads(path.read_text())
    except FileNotFoundError:
        config = {}
    except (OSError, ValueError):
        return False
    if not isinstance(config, dict):
        return False
    config.update(url=url.strip(), source="url")
    temporary = path.with_name("update.json.new")
    temporary.write_text(json.dumps(config) + "\n")
    os.replace(temporary, path)
    return True


class Control:
    """http://joshbox.local/control and the signed /control/api used by tools/deploy.py."""

    def __init__(self, updater, state_dir, restarter=restart, clock=time.time):
        self.updater, self.state_dir = updater, Path(state_dir)
        self.restarter, self.clock = restarter, clock
        self.token = secrets.token_hex(16)
        self.seen = {}  # nonce -> time, against replays
        control_key(self.state_dir)  # made at the first start, so it is ready to read on the TV

    def key(self):
        return control_key(self.state_dir)

    def summary(self):
        status = self.updater.status()
        dev = devmode.enabled(self.state_dir)
        # A normal box: always this project's GitHub releases (hardcoded; cannot be changed).
        config = load_config(self.state_dir)
        source = config["source"] if config else ""
        return {"installed": (Path(self.updater.stick) / "joshbox/version.txt").read_text().strip()
                if (Path(self.updater.stick) / "joshbox/version.txt").is_file() else "",
                "update": status, "running": self.updater.running() and self.updater.action,
                "busy": busy_reason(self.state_dir), "source": source,
                "enabled": self.updater.enabled(), "dev": dev}

    def act(self, action, form=None):
        if action == "check" or action == "install":
            started = self.updater.start(action)
            return started, (f"Update {action} started" if started
                             else "An update is already running, or updates are off")
        if action == "restart":
            if self.updater.running() and self.updater.action == "install":
                return False, "Not restarting: an update is being installed"
            busy = busy_reason(self.state_dir)
            if busy:
                return False, f"Not restarting: {busy}"
            # Answer first; restart a moment later (restart() checks again).
            timer = threading.Timer(2.0, self.restarter, (self.state_dir, "web"))
            timer.daemon = True
            timer.start()
            return True, "Restarting JoshBox: back in about 2 minutes"
        if action == "source":
            ok = set_source(self.state_dir, (form or {}).get("url", ""))
            return ok, "Update source saved" if ok else "That is not an http(s) address"
        if action == "devmode":  # only reachable in developer mode: this turns it back off
            devmode.disable(self.state_dir)
            return True, "Developer mode turned off"
        return False, "Unknown action"

    def browser(self, action, body):
        form = {k: v[0] for k, v in urllib.parse.parse_qs(body.decode("utf-8", "replace")).items()}
        if not hmac.compare_digest(form.get("token", ""), self.token):
            return 403, "This page has expired: reload it and try again."
        # The page token is served to anyone on the network, so the browser cannot do anything
        # that changes the box unless developer mode is on (enabled only with real access to the
        # box). Developer mode itself is never turned on from here.
        if not devmode.enabled(self.state_dir):
            return 403, ("Developer mode is off. Restart, updates and the update source are "
                         "locked on a normal box (see CONTRIBUTING.md).")
        ok, message = self.act(action, form)
        return (200 if ok else 409), message

    def api(self, body, signature):
        """{"action", "time", "nonce"} signed with this box's control key (HMAC-SHA256 hex)."""
        key = self.key()
        if key is None:
            return 404, {"error": "no control key on this box"}
        expected = hmac.new(key, body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, (signature or "").strip().lower()):
            return 403, {"error": "bad signature"}
        try:
            request = json.loads(body)
            action, sent, nonce = request["action"], float(request["time"]), str(request["nonce"])[:64]
        except (ValueError, KeyError, TypeError):
            return 400, {"error": "bad request"}
        now = self.clock()
        self.seen = {n: t for n, t in self.seen.items() if now - t < 2 * API_WINDOW}
        if abs(now - sent) > API_WINDOW or nonce in self.seen:
            return 403, {"error": "stale or repeated request (check the box clock)"}
        self.seen[nonce] = now
        if action == "status":
            return 200, self.summary()
        if action not in ACTIONS:
            return 400, {"error": "action not allowed"}
        ok, message = self.act(action)
        return (200 if ok else 409), {"ok": ok, "message": message, **self.summary()}

    def page(self, message=""):
        info = self.summary()
        update = info["update"]
        dev = info["dev"]
        rows = [("Installed", info["installed"] or "unknown"),
                ("Update", update.get("message", "Not checked yet")),
                ("Update source", info["source"] or "none (updates off)"),
                ("Restart", f"not now: {info['busy']}" if info["busy"] else "allowed"),
                ("Developer mode", "on" if dev else "off")]
        button = lambda action, label, extra="": (
            f'<form method="post" action="/control/{action}"{extra}>'
            f'<input type="hidden" name="token" value="{self.token}"><button>{label}</button></form>')
        confirm = ' onsubmit="return confirm(\'Restart JoshBox now?\')"'
        if dev:
            controls = (
                f"<p>{button('check', 'Check for updates')}"
                f"{button('install', 'Install update') if update.get('state') == 'available' else ''}"
                f"{button('restart', 'Restart JoshBox', confirm)}"
                f"{button('devmode', 'Turn off developer mode')}</p>"
                '<form method="post" action="/control/source">'
                f'<input type="hidden" name="token" value="{self.token}">'
                f'<input name="url" size="32" value="{html.escape(info["source"])}"> '
                "<button>Set update source</button></form>")
        else:
            controls = ('<p class="hint">Developer mode is off: restart, updates and the update '
                        "source are locked, and updates come only from the project's GitHub "
                        "releases. See CONTRIBUTING.md to enable developer mode on a box.</p>")
        message_html = f'<p class="hint">{html.escape(message)}</p>' if message else ""
        table = "".join(f"<tr><th>{html.escape(k)}</th><td>{html.escape(str(v))}</td></tr>"
                        for k, v in rows)
        body = (f"<h1>Control</h1>{message_html}"
                f'<div class="card"><table>{table}</table></div>{controls}')
        return desktop_web.shell(f"{desktop_web.BRAND} control", body, active="/control")
