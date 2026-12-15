"""Report a problem: a short, scrubbed health report a non-technical owner can pass on.

Settings › Report a problem shows a summary on the TV; http://<box>.local/report shows the
whole report with "Copy report" and "Open a GitHub issue" (prefilled, for the owner to
review and submit themselves). Nothing is ever sent from the box, and the box holds no
tokens.

The report says what state the box is in (version, uptime, storage, recorder, tuners,
updates, channel scan) and what went wrong recently (service restarts, Python tracebacks,
failed recordings, update and scan errors), read from the service logs and state files.
Every line goes through scrub(), which removes personal data: IP and MAC addresses,
host names other than the box's own, Wi-Fi names, e-mail addresses, URLs, serial numbers
and long ids, programme and recording titles, and file paths that could contain titles.
The whole report is bounded (MAX_REPORT bytes). Python stdlib only; reads bounded log tails.
"""
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import socket
import time
import urllib.parse

ISSUES = "https://github.com/Joshua-Ricardo/JoshBox/issues/new"
MAX_REPORT = 6000  # bytes of report text
MAX_URL = 7800  # GitHub refuses issue URLs much past ~8 KB
LOG_TAIL = 64 * 1024  # bytes read from the end of each log
LINE_MAX = 200
# The service logs in RAM (supervise.py LOGS); their HDD copies are only a fallback.
LIVE_LOGS = ("/tmp/joshbox-state/native-desktop.log", "/tmp/recording-stage/desktop.log",
             "/tmp/fetch-tuner/tmp/manager.log", "/tmp/joshbox-network.log",
             "/tmp/joshbox-state/tvheadend.log", "/tmp/joshbox-state/recorder.log",
             "/tmp/joshbox-state/share.log", "/tmp/joshbox-boot.log")
HDD = Path("/tmp/fetch-tuner/media/hdd/JoshBox")
SKIP_LOGS = ("memory.log",)  # numbers only, nothing that went wrong

# -- scrubbing -------------------------------------------------------------------------------

# Folder names JoshBox itself uses: a path made only of these says nothing about the owner.
SAFE_DIRS = frozenset("""
tmp fetch-tuner media hdd JoshBox state logs previous recordings uploads updates tools tvheadend
tvh-root tvh-config mnt fl-state joshbox-state joshbox joshbox.new joshbox.old joshbox.staged
recording-stage lib opt tuner-libs stock-extra proc sys dev usr bin sbin etc var run PVR
FetchLinux dvr arm pvr desktop runtime python3 python3.14 site-packages share
""".split())
CODE_FILE = re.compile(r"[A-Za-z0-9_.-]{1,60}\.(?:py|pyc|so|c|h|sh|log|json|txt|xml|tar|gz|bin)")
MEDIA_EXT = r"(?:ts|m2ts|mts|mpg|mpeg|mkv|mp4|m4v|avi|mov|nav|mda|vob|srt|nfo|jpg|jpeg|png)"

URL = re.compile(r"\b[A-Za-z][A-Za-z0-9+.-]{1,15}://[^\s\"'<>]+")
EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")
MAC = re.compile(r"(?<![\w:-])(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}(?![\w:-])")
UUID = re.compile(r"\b[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}\b")
LONG_HEX = re.compile(r"\b(?=[0-9A-Fa-f]*\d)[0-9A-Fa-f]{12,}\b")
LONG_NUMBER = re.compile(r"(?<![\d.])\d{9,}(?![\d.])")
IPV4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
IPV6 = re.compile(r"(?<![\w:.])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?:%[\w.-]+)?(?![\w:])")
LOCAL_HOST = re.compile(r"\b[A-Za-z0-9](?:[A-Za-z0-9-]{0,62})\.(?:local|lan|home|internal|localdomain|home\.arpa)\b",
                        re.IGNORECASE)
DOMAIN = re.compile(r"\b(?:[A-Za-z0-9-]{1,63}\.)+(?:com|net|org|au|nz|uk|io|arpa)\b", re.IGNORECASE)
DEVICE = re.compile(r"\b[\w-]+(?:'s|s)?[ -](?:iPhone|iPad|MacBook(?:-\w+)?|iMac|Galaxy|Pixel|Laptop|PC|Desktop)\b",
                    re.IGNORECASE)
# key=value / key: value pairs whose value is personal. Free-text values (titles) run to the
# next key=value or the end of the line; the others stop at the next space.
TEXT_KEYS = (r"title|disp_title|subtitle|name|channel|channelname|show|programme|program|episode|series"
             r"|description|summary|filename|file|path|folder|ssid|essid|wifi|network|hostname|host|user|username")
SECRET_KEYS = r"psk|pass|password|passwd|token|secret|key|serial|serialno|serial_number|sn|mac|hwaddr|ether|cookie|authorization|auth|email|ip|address|addr|bssid"
TEXT_VALUE = re.compile(rf"(?i)\b({TEXT_KEYS})(\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|.*?)(?=\s+[A-Za-z_]+=|\s*$)")
SECRET_VALUE = re.compile(rf"(?i)\b({SECRET_KEYS})(\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|[^\s,;]+)")
MEDIA_PATH = re.compile(rf"(?:(?<=^)|(?<=[\s\"'=(\[,:]))(?:/|~/|\.\.?/)[^\"'<>\n]*?\.{MEDIA_EXT}\b", re.IGNORECASE)
# A file name with spaces ("The Late Movie.ts") takes the words before it too, up to a log
# marker (NATIVE_FILE_DELETE), a "key:" or "key=" or a quote.
MEDIA_NAME = re.compile(rf"(?<![^\s\"'=:])(?:(?!(?-i:[A-Z0-9_]{{3,}})\b)[^\s\"'<>/=:]+ )*[^\s\"'<>/=:]*\.{MEDIA_EXT}\b",
                        re.IGNORECASE)
PATH = re.compile(r"(?:(?<=^)|(?<=[\s\"'=(\[,]))(?:~)?/[^\s\"'<>,;()\[\]]*")
QUOTED = re.compile(r"(?<![\w])(b?)([\"'])([^\"'\n]{0,300})\2")
SAFE_QUOTED = re.compile(r"[a-z0-9_.\-/<>]{1,40}|<[a-z]+>|[A-Za-z0-9_]{1,40}\.py")
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def _path(match):
    text = match.group(0)
    parts = [p for p in text.strip("~").split("/") if p]
    if all(p in SAFE_DIRS for p in parts):
        return text
    if parts and all(p in SAFE_DIRS for p in parts[:-1]) and CODE_FILE.fullmatch(parts[-1]):
        return text
    if parts and CODE_FILE.fullmatch(parts[-1]) and not re.search(MEDIA_EXT + "$", parts[-1]):
        return ".../" + parts[-1]  # code and logs: the name helps, the folders could be anyone's
    return "<path>"


def _ipv6(match):
    text = match.group(0)
    try:
        address = ipaddress.IPv6Address(text.split("%")[0])
    except ValueError:
        return text  # a clock time such as 10:04:53, not an address
    return text if address.is_loopback or address.is_unspecified else "<ip>"


def _ipv4(match):
    text = match.group(0)
    try:
        address = ipaddress.IPv4Address(text)
    except ValueError:
        return text  # a version number such as 1.2.3.400
    return text if address.is_loopback or address.is_unspecified else "<ip>"


def _quoted(match):
    prefix, quote, inner = match.groups()
    if SAFE_QUOTED.fullmatch(inner) and not re.search(r"\." + MEDIA_EXT + "$", inner, re.IGNORECASE):
        return match.group(0)
    return f"{prefix}{quote}<text>{quote}"


def scrub(text, box_name="joshbox"):
    """`text` with personal data replaced by <placeholders>, one line at a time.

    Keeps what helps to find a fault (log markers, error names, Python file names and line
    numbers, loopback addresses, clock times, version numbers, counts) and the box's own
    name; removes everything that could identify the owner, their network or what they watch.
    """
    box = (box_name or "").lower()
    lines = []
    for line in str(text).splitlines():
        line = CONTROL.sub(" ", line)
        line = URL.sub("<url>", line)
        line = EMAIL.sub("<email>", line)
        line = MAC.sub("<mac>", line)
        line = UUID.sub("<id>", line)
        line = LONG_HEX.sub("<id>", line)
        line = IPV4.sub(_ipv4, line)
        line = IPV6.sub(_ipv6, line)
        line = LOCAL_HOST.sub(lambda m: m.group(0) if m.group(0).lower() == f"{box}.local" else "<host>", line)
        line = DOMAIN.sub("<host>", line)
        line = DEVICE.sub("<device>", line)
        line = SECRET_VALUE.sub(lambda m: f"{m.group(1)}{m.group(2)}<removed>", line)
        line = TEXT_VALUE.sub(lambda m: f"{m.group(1)}{m.group(2)}<removed>", line)
        line = MEDIA_PATH.sub("<recording>", line)
        line = MEDIA_NAME.sub("<recording>", line)
        line = PATH.sub(_path, line)
        line = QUOTED.sub(_quoted, line)
        line = LONG_NUMBER.sub("<number>", line)
        if len(line) > LINE_MAX:
            line = line[:LINE_MAX - 1] + "…"
        lines.append(line.rstrip())
    return "\n".join(lines)


# -- reading the box -------------------------------------------------------------------------

def tail(path, size=LOG_TAIL):
    """The last `size` bytes of a log as text (whole lines), or ""."""
    try:
        path = Path(path)
        if not path.is_file() or path.is_symlink():
            return ""
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            end = handle.tell()
            handle.seek(max(0, end - size))
            data = handle.read(size)
        if end > size:
            data = data.partition(b"\n")[2]  # drop the cut-off first line
        return data.decode("utf-8", errors="replace")
    except OSError:
        return ""


def log_files(live=LIVE_LOGS, logs_dir=None):
    """{name: path}: each service log, from RAM when it is there, else its HDD copy."""
    found = {}
    if logs_dir is not None and Path(logs_dir).is_dir():
        try:
            for path in sorted(Path(logs_dir).iterdir()):
                if path.is_file() and path.suffix == ".log" and path.name not in SKIP_LOGS:
                    found[path.name] = path
        except OSError:
            pass
    for path in map(Path, live):
        if path.is_file() and path.name not in SKIP_LOGS:
            found[path.name] = path
    return found


TRACEBACK = "Traceback (most recent call last):"
RESTART = re.compile(r"^([\w.-]{1,40}) (exited (-?\d+)|launch failed.*)$")
PROBLEM = re.compile(r"(?i)\b(?:error|exception|failed|failure|fatal|panic|quarantined|timed out|timeout"
                     r"|not running|unavailable|missed|aborted)\b|_ERROR\b|_FAILED\b")
NOISE = re.compile(r"(?i)\[\s*(?:INFO|DEBUG|TRACE|NOTICE)\]|errors=0\b|EIT configuration")
DVR_FAILED = re.compile(r"(?i)\bdvr\b.*\b(?:fail|failed|missed|aborted|error|no free adapter|not enough)")


def tracebacks(text, frames=3):
    """[(summary lines)] for each Python traceback: the last `frames` frames and the error."""
    found, current = [], None
    for line in text.splitlines():
        if line.startswith(TRACEBACK):
            current = []
            continue
        if current is None:
            continue
        if line.startswith((" ", "\t")) or not line.strip():
            current.append(line.rstrip())
            continue
        if line.startswith("During handling") or line.startswith("The above exception"):
            continue
        # The error line ends the traceback.
        frame_lines = []
        for entry in current:
            if entry.lstrip().startswith("File "):
                frame_lines.append([entry.strip()])
            elif frame_lines and entry.strip() and not set(entry.strip()) <= set("^~ "):
                frame_lines[-1].append("    " + entry.strip())
        kept = [line for frame in frame_lines[-frames:] for line in frame]
        found.append(kept + [line.strip()])
        current = None
    return found


def _count_line(text):
    """A line with its numbers and times folded, so repeats count as one problem."""
    return re.sub(r"\d+", "#", text)


def problems(name, text, box_name):
    """(restarts {service: count}, [problem lines], [tracebacks], failed recordings) from a log."""
    restarts, lines, failed_recordings = {}, {}, 0
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(TRACEBACK) or raw.startswith((" ", "\t")):
            continue
        restart = RESTART.match(line)
        if restart:
            restarts[restart.group(1)] = restarts.get(restart.group(1), 0) + 1
            continue
        if name == "tvheadend.log" and DVR_FAILED.search(line):
            failed_recordings += 1
        elif not PROBLEM.search(line) or NOISE.search(line):
            continue
        if re.match(r"^[\w.]+(?:Error|Exception|Exit|Interrupt)\b", line):
            continue  # a traceback's last line: reported with the traceback
        clean = scrub(line, box_name)
        key = _count_line(clean)
        count = lines.pop(key, (0, ""))[0]
        lines[key] = (count + 1, clean)  # newest last
    shown = [f"{text}  (x{count})" if count > 1 else text for count, text in lines.values()]
    return restarts, shown, tracebacks(text), failed_recordings


def _json(path):
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError, UnicodeDecodeError):
        return {}


def duration(seconds):
    seconds = int(max(0, seconds))
    days, seconds = divmod(seconds, 86400)
    hours, seconds = divmod(seconds, 3600)
    minutes = seconds // 60
    if days:
        return f"{days} d {hours} h"
    if hours:
        return f"{hours} h {minutes} min"
    return f"{minutes} min"


def tuner_summary(manager=("127.0.0.1", 9990), timeout=2):
    """The tuner service's slots as a line, asked over loopback; None when not answering."""
    try:
        with socket.create_connection(manager, timeout=timeout) as connection:
            connection.sendall(b"GET /status HTTP/1.0\r\n\r\n")
            data = b""
            while len(data) < 65536:
                chunk = connection.recv(8192)
                if not chunk:
                    break
                data += chunk
        slots = json.loads(data.split(b"\r\n\r\n", 1)[1]).get("slots", [])
    except (OSError, ValueError, IndexError, AttributeError):
        return None
    states = [slot.get("state") for slot in slots if isinstance(slot, dict)]
    busy = sum(state in ("starting", "streaming", "closing") for state in states)
    bad = sum(state == "quarantined" for state in states)
    return f"{len(states)} tuners, {busy} busy" + (f", {bad} QUARANTINED" if bad else "")


def collect(state_dir, live=LIVE_LOGS, logs_dir=None, box_name="joshbox", version="", tuners=None,
            hdd=HDD, now=None, uptime=None):
    """Everything the report says, as a dict of already scrubbed values."""
    now = time.time() if now is None else now
    state = Path(state_dir) if state_dir is not None else None
    facts = {"box": box_name, "version": version or "unknown",
             "created": time.strftime("%Y-%m-%d %H:%M %Z", time.localtime(now))}
    if uptime is None:
        try:
            uptime = float(Path("/proc/uptime").read_text().split()[0])
        except (OSError, ValueError, IndexError):
            uptime = None
    facts["uptime"] = duration(uptime) if uptime is not None else "unknown"
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                facts["memory"] = f"{int(line.split()[1]) // 1024} MiB free"
    except (OSError, ValueError, IndexError):
        pass
    if state is not None:
        facts["developer_mode"] = "on" if (state / "devmode").is_file() else "off"

    try:
        usage = shutil.disk_usage(hdd)
        writable = os.access(hdd, os.W_OK)
        facts["storage"] = (f"{usage.free / 1e9:.0f} GB free of {usage.total / 1e9:.0f} GB"
                            + ("" if writable else " (read-only)"))
    except OSError:
        facts["storage"] = "hard drive not found"

    recorder = _json(state / "recorder.json") if state is not None else {}
    if recorder:
        parts = [str(recorder.get("mode", "?")).upper()]
        if "clock_ok" in recorder:
            parts.append("clock OK" if recorder.get("clock_ok") else "no clock yet")
        if type(recorder.get("channels")) is int:
            parts.append(f"{recorder['channels']} channels")
        if isinstance(recorder.get("recording"), list):
            parts.append(f"{len(recorder['recording'])} recording now")
        nxt = recorder.get("next")
        if isinstance(nxt, dict) and type(nxt.get("start")) is int:
            parts.append(f"next recording in {duration(nxt['start'] - now)}" if nxt["start"] > now
                         else "next recording is due")
        if type(recorder.get("updated")) in (int, float):
            parts.append(f"updated {duration(now - recorder['updated'])} ago")
        facts["recorder"] = ", ".join(parts)
        facts["recorder_errors"] = [scrub(str(e), box_name) for e in recorder.get("errors", [])
                                    if isinstance(e, str)][-5:]
        missed = recorder.get("missed")
        if isinstance(missed, (list, dict)):
            facts["missed"] = len(missed)
        elif type(missed) is int:
            facts["missed"] = missed
    else:
        facts["recorder"] = "not running or no status yet"
        facts["recorder_errors"] = []

    update = _json(state / "update-status.json") if state is not None else {}
    if update:
        text = f"{update.get('message') or update.get('state', '?')} [{update.get('state', '?')}]"
        if update.get("detail") and update.get("state") == "error":
            text += f" ({update['detail']})"
        if type(update.get("checked")) in (int, float):
            text += f", checked {duration(now - update['checked'])} ago"
        facts["update"] = scrub(text, box_name)
    guide = _json(state / "xmltv.json") if state is not None else {}
    if guide:
        facts["guide"] = scrub(f"ok={guide.get('ok')} mapped={guide.get('mapped')} "
                               f"programmes={guide.get('programmes')}"
                               + (f" error={guide['error']}" if guide.get("error") else ""), box_name)
    scan = _json(state / "scan.json") if state is not None else {}
    if isinstance(scan.get("results"), list):
        results = [r for r in scan["results"] if isinstance(r, dict)]
        found = sum(len(r.get("services") or ()) for r in results)
        errors = sum(1 for r in results if r.get("error"))
        facts["scan"] = (f"{sum(1 for r in results if r.get('locked'))} of {len(results)} frequencies locked, "
                         f"{found} services, {errors} errors"
                         + (f", {duration(now - scan['finished'])} ago"
                            if type(scan.get("finished")) in (int, float) else ""))
    facts["tuners"] = tuners or "tuner service not answering"

    restarts, lines, traces, failed = {}, [], [], 0
    for name, path in log_files(live, logs_dir).items():
        found = problems(name, tail(path), box_name)
        for service, count in found[0].items():
            restarts[service] = restarts.get(service, 0) + count
        lines += [f"{name}: {line}" for line in found[1][-6:]]
        traces += [(name, trace) for trace in found[2]]
        failed += found[3]
    previous = []
    if logs_dir is not None and (Path(logs_dir) / "previous").is_dir():
        for name, path in log_files((), Path(logs_dir) / "previous").items():
            found = problems(name, tail(path), box_name)
            previous += [(name, trace) for trace in found[2]]
            previous += [(name, [f"{service} exited {count} time(s)"]) for service, count in found[0].items()]
    facts["restarts"] = restarts
    facts["problems"] = lines[-15:]
    facts["failed_recordings"] = failed
    unique = {}
    for name, trace in traces:
        key = _count_line("\n".join(trace))
        unique[key] = (name, trace, unique.get(key, (None, None, 0))[2] + 1)
    facts["tracebacks"] = [(name, [scrub(line, box_name) for line in trace], count)
                           for name, trace, count in list(unique.values())[-3:]]
    facts["previous"] = [(name, [scrub(line, box_name) for line in trace]) for name, trace in previous[-3:]]
    return facts


# -- the report ------------------------------------------------------------------------------

def text(facts, limit=MAX_REPORT):
    """The full plain-text report, at most `limit` bytes."""
    out = [f"JoshBox problem report ({facts['created']})",
           f"Version: {facts['version']}   Box: {facts['box']}   Up for: {facts['uptime']}"]
    if facts.get("memory") or facts.get("developer_mode"):
        out.append(f"Memory: {facts.get('memory', '?')}   Developer mode: {facts.get('developer_mode', '?')}")
    out.append(f"Storage: {facts['storage']}")
    out.append(f"Recorder: {facts['recorder']}")
    out += [f"  - {line}" for line in facts["recorder_errors"]]
    out.append(f"Tuners: {facts['tuners']}")
    for key, label in (("update", "Updates"), ("guide", "Internet guide"), ("scan", "Last channel scan")):
        if facts.get(key):
            out.append(f"{label}: {facts[key]}")
    if facts.get("missed") is not None:
        out.append(f"Missed recordings (recorder): {facts['missed']}")
    out.append(f"Failed or missed recordings in the recorder log: {facts['failed_recordings']}")
    restarts = facts["restarts"]
    out.append("Service restarts: " + (", ".join(f"{s} x{n}" for s, n in sorted(restarts.items()))
                                       if restarts else "none"))
    if facts["tracebacks"]:
        out += ["", "Recent errors:"]
        for name, trace, count in facts["tracebacks"]:
            out.append(f"[{name}]" + (f" (x{count})" if count > 1 else ""))
            out += ["  " + line for line in trace]
    if facts["problems"]:
        out += ["", "Problems in the logs (newest last):"]
        out += ["  " + line for line in facts["problems"]]
    if facts["previous"]:
        out += ["", "Before the last restart:"]
        for name, trace in facts["previous"]:
            out.append(f"[{name}]")
            out += ["  " + line for line in trace]
    return bound("\n".join(out), limit)


def bound(report, limit):
    """Cut whole lines off the end until the report fits in `limit` UTF-8 bytes."""
    if len(report.encode()) <= limit:
        return report
    note = "\n… (report shortened)"
    lines = report.splitlines()
    while lines and len(("\n".join(lines) + note).encode()) > limit:
        lines.pop()
    return "\n".join(lines) + note


def summary_rows(facts):
    """The TV card's lines: the state in a few words, nothing to read closely."""
    rows = [("-", f"Version {facts['version']}  ·  up for {facts['uptime']}  ·  {facts['storage']}")]
    restarts = sum(facts["restarts"].values())
    issues = len(facts["tracebacks"]) + len(facts["problems"])
    rows.append(("-", f"Recorder: {facts['recorder']}"[:110]))
    rows.append(("-", f"Service restarts {restarts}  ·  errors found {issues}  ·  "
                      f"failed recordings {facts['failed_recordings']}"))
    if facts.get("update"):
        rows.append(("-", f"Updates: {facts['update']}"[:110]))
    return rows


def card(facts):
    """(title, subtitle, rows, footer) for desktop_ui.help_card."""
    url = f"http://{facts['box']}.local/report"
    rows = summary_rows(facts) + [
        ("#", "To report a problem"),
        ("-", f"On a phone or computer at home, open  {url}"),
        ("-", "Copy the report, or open a GitHub issue from that page."),
        ("-", "Nothing is sent by JoshBox itself, and personal details are left out.")]
    return ("Report a problem", "What JoshBox can tell about itself", rows, "Any button closes this")


def issue_url(report, version="", base=ISSUES, limit=MAX_URL):
    """A GitHub "new issue" link with the report prefilled, trimmed to fit in `limit` chars."""
    title = f"Problem report: JoshBox {version}".strip()
    intro = ("**What went wrong?**\n(Describe what you were doing and what happened.)\n\n"
             "**Report from the box** (check it and remove anything you'd rather not share):\n")

    def build(body):
        query = urllib.parse.urlencode({"title": title, "labels": "bug",
                                        "body": intro + "```\n" + body + "\n```\n"},
                                       quote_via=urllib.parse.quote)
        return f"{base}?{query}"

    lines = report.splitlines()
    url = build(report)
    while len(url) > limit and lines:
        lines.pop()
        url = build("\n".join(lines) + "\n… (shortened: copy the full report from the box's page)")
    return url


def build(state_dir, live=LIVE_LOGS, logs_dir=None, box_name="joshbox", tuners=None, hdd=HDD):
    """(facts, report text) for this box now."""
    try:
        from pvr.update import running_version
        version = running_version()
    except ImportError:
        version = ""
    facts = collect(state_dir, live, logs_dir, box_name, version, tuners, hdd)
    return facts, text(facts)


SCRIPT = """<script>
(function(){var b=document.getElementById('copy'),t=document.getElementById('report'),
s=document.getElementById('copied');
function say(m){s.textContent=m}
b.onclick=function(){t.focus();t.select();t.setSelectionRange(0,t.value.length);var ok=false;
try{ok=document.execCommand('copy')}catch(e){}
if(ok){say('Copied. Paste it into a message or e-mail.');return}
if(navigator.clipboard){navigator.clipboard.writeText(t.value).then(function(){say('Copied.')},
function(){say('The text is selected: copy it with your device\\u2019s Copy command.')});return}
say('The text is selected: copy it with your device\\u2019s Copy command.')}})();
</script>"""


def page(facts, report):
    """The /report page: read-only, nothing leaves the box unless the owner sends it."""
    import html
    import desktop_web
    link = issue_url(report, facts.get("version", ""))
    shortened = "shortened" in urllib.parse.unquote(link.rpartition("body=")[2])
    rows = len(report.splitlines())
    body = (
        "<h1>Report a problem</h1>"
        f'<p class="muted">What {html.escape(desktop_web.BRAND)} can tell about itself right now. '
        "Personal details (network addresses, Wi-Fi and device names, programme titles) are left "
        "out. Nothing is sent anywhere unless you send it.</p>"
        '<div class="card">'
        f'<textarea id="report" readonly rows="{min(28, rows + 1)}" spellcheck="false" '
        'style="width:100%;font:13px/1.45 ui-monospace,Menlo,Consolas,monospace;border:0;'
        f'resize:vertical;background:transparent;color:inherit">{html.escape(report)}</textarea></div>'
        '<p><button type="button" id="copy">Copy report</button> '
        f'<a class="button" href="{html.escape(link, quote=True)}" target="_blank" '
        'rel="noopener noreferrer">Open a GitHub issue</a> <span id="copied" class="muted" role="status"></span></p>'
        '<div class="hint">"Open a GitHub issue" opens a form on GitHub with this report filled in. '
        "You can read and change everything there before you press Submit, and you need a "
        "(free) GitHub account. If you'd rather not, copy the report and send it to whoever "
        "gave you the box."
        + (" The report was too long for the link, so the issue form has a shortened copy: "
           "paste the full report there if you can." if shortened else "")
        + "</div>"
        f'<p class="muted">The same summary is on the TV: Settings › Report a problem. '
        f"Reload this page for a fresh report.</p>{SCRIPT}")
    return desktop_web.shell("Report a problem", body, active="/report", name=desktop_web.BRAND)
