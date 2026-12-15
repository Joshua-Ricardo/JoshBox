#!/usr/bin/env python3
"""JoshBox recording reconciler (docs/RECORDING_SPEC.md).

Applies the stick's state (channels.json, rules.json) to the loopback Tvheadend on
every pass, sets the clock from the broadcast TDT, and writes recorder.json for the
desktop. Tvheadend's own configuration is treated as disposable.
"""
import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import socket
import sys
import time
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pvr import dvb, settings, xmltv  # noqa: E402
from pvr.tvheadend import BackendError, Tvheadend, failure_reason  # noqa: E402

MANAGER = ("127.0.0.1", 9990)
NETWORK = "JoshBox DVB-T"
# Earlier names of the same network (issue #8): an existing Tvheadend config keeps its
# network, muxes and channels, renamed, instead of gaining a second, empty network.
OLD_NETWORKS = ("FetchLinux DVB-T",)
MAX_STREAMS = 3  # tuners 1-3; tuner 4 is the desktop's live tuner
# Seconds Tvheadend waits for a mux's first tables (scan) or stream data. Its "15" default
# for IPTV networks is only shown in the web UI's create form (src/prop.c); a network
# created through the API keeps in_max_timeout 0, which mpegts_input_grace raises to 5 s.
# 5 s is too short for the tuner manager to allocate a tuner, lock DVB-T and start the
# stream: muxes with signal (CH40 carries the broadcast clock) failed "scan no data" 5 s
# after tuning (owner's box, 2026-12-12 and 2026-12-15).
MAX_TIMEOUT = 30
OWNER = "joshbox:"
PATHNAME = "$t/$t - %F %R$n.$x"
DEDUP = {"all": 0, "episode": 1, "subtitle": 2, "daily": 5, "unique": 14}
PRIORITY = {"important": 0, "high": 1, "normal": 2, "low": 3}
VALID_CLOCK_YEAR = 2025
CLOCK_EVERY = 6 * 3600
CLOCK_RETRY = 300  # until the first broadcast time (saved/NTP time may be approximate)
# Failed Tvheadend mux scans (scan_result FAIL, "scan no data") are only retried by
# Tvheadend at its next start, leaving their channels unrecordable for the whole boot.
# Re-queue them ourselves: one mux per pass, after 10, 20, 40, 80 minutes, then give up
# until the next boot; never while recording or within 15 minutes of a recording.
RESCAN_FIRST = 600
RESCAN_MAX = 4
RESCAN_QUIET = 900
FAILED_DAYS = 7  # recorder.json lists failed recordings that ended this recently (issue #3)
FAILED_LIMIT = 10
SCAN_FAILED = (2, "FAIL")  # mpegts_mux scan_result MM_SCAN_FAIL
SCAN_IDLE = (0, "IDLE")  # scan_state MM_SCAN_STATE_IDLE
SCAN_PENDING = 1  # MM_SCAN_STATE_PEND: saving it queues a user scan (lower priority than DVR)


def mux_url(frequency):
    return f"http://127.0.0.1:{MANAGER[1]}/mux/{int(frequency)}/7"


# ---- Tvheadend configuration seed (first start of an empty config directory) ----

def seed_config(config, tvh_root):
    """Create a minimal config: loopback admin ACL, enabled profiles, OTA EPG.
    Does nothing when the directory already holds a configuration."""
    config = Path(config)
    if config.is_dir() and any(config.iterdir()):
        return False
    config.mkdir(parents=True, exist_ok=True, mode=0o700)
    defaults = Path(tvh_root) / "usr/share/tvheadend/data/conf"
    profiles = config / "profile"
    profiles.mkdir(mode=0o700)
    for profile in json.loads((defaults / "profiles").read_text()):
        (profiles / uuid4().hex).write_text(json.dumps(dict(profile, enabled=True)))
    epg = config / "epggrab"
    epg.mkdir(mode=0o700)
    (epg / "config").write_text(json.dumps({"ota_initial": True, "ota_cron": "0 */4 * * *"}))
    access = config / "accesscontrol"
    access.mkdir(mode=0o700)
    (access / uuid4().hex).write_text(json.dumps({
        "index": 1, "enabled": True, "username": "*", "prefix": "127.0.0.1/32",
        "streaming": ["basic", "advanced", "htsp"],
        "dvr": ["basic", "htsp", "all", "all_rw", "failed"],
        "webui": True, "admin": True, "wizard": False,
        "comment": "JoshBox loopback (Tvheadend binds 127.0.0.1 only)",
    }))
    return True


# ---- Rules ----

def load_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _clock_text(value):
    return isinstance(value, str) and re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value)


def valid_rules(data):
    """Normalised rules; invalid entries are dropped (and reported)."""
    rules, errors = [], []
    for item in data if isinstance(data, list) else []:
        if not isinstance(item, dict):
            continue
        rule_id, title = item.get("id"), item.get("title")
        if not (isinstance(rule_id, str) and re.fullmatch(r"[a-z0-9-]{1,40}", rule_id)
                and isinstance(title, str) and 0 < len(title.strip()) <= 120):
            errors.append(f"invalid rule {str(rule_id)[:40]!r}")
            continue
        match = item.get("match", "contains")
        if match not in ("contains", "exact", "regex"):
            errors.append(f"{rule_id}: unknown match")
            continue
        if match == "regex":
            try:
                re.compile(title)
            except re.error:
                errors.append(f"{rule_id}: invalid regex")
                continue
        weekdays = item.get("weekdays", [1, 2, 3, 4, 5, 6, 7])
        if not (isinstance(weekdays, list) and weekdays
                and all(type(d) is int and 1 <= d <= 7 for d in weekdays)):
            errors.append(f"{rule_id}: invalid weekdays")
            continue
        rule = {"id": rule_id, "title": title.strip(), "match": match,
                "channel": item.get("channel") if isinstance(item.get("channel"), str) else "",
                "dedup": item.get("dedup", "unique") if item.get("dedup", "unique") in DEDUP else "unique",
                "enabled": item.get("enabled", True) is not False,
                "weekdays": sorted(set(weekdays)),
                "priority": item.get("priority", "normal") if item.get("priority", "normal") in PRIORITY
                else "normal"}
        for key in ("start", "start_window"):
            if _clock_text(item.get(key)):
                rule[key] = item[key]
        for key, top in (("min_minutes", 600), ("max_count", 1000)):
            if type(item.get(key)) is int and 0 < item[key] <= top:
                rule[key] = item[key]
        rules.append(rule)
    return rules, errors


def title_regex(rule):
    if rule["match"] == "regex":
        return rule["title"]
    escaped = re.sub(r"([.^$*+?()\[\]{}|\\])", r"\\\1", rule["title"])
    return f"^{escaped}$" if rule["match"] == "exact" else escaped


def autorec_conf(rule, channel_uuid, config_uuid):
    conf = {"enabled": rule["enabled"], "name": rule["title"][:60], "title": title_regex(rule),
            "fulltext": False, "channel": channel_uuid or "", "weekdays": rule["weekdays"],
            "record": DEDUP[rule["dedup"]], "pri": PRIORITY[rule["priority"]],
            "comment": OWNER + rule["id"], "config_name": config_uuid,
            "start": rule.get("start", "Any"), "start_window": rule.get("start_window", "Any"),
            "minduration": rule.get("min_minutes", 0) * 60, "maxcount": rule.get("max_count", 0)}
    return conf


def add_series_rule(path, title, channel=""):
    """Desktop "Record every episode": record this exact title (case-insensitive, anchored)
    on the programme's channel, unique episodes. A "contains" rule matched any title holding
    the words anywhere, on any channel ("Dune" also recorded "Lady Of The Dunes ...").

    Rules written by older builds ({"match": "contains", "channel": ""}) still load and work
    unchanged; choosing the series again upgrades that rule in place to this form. Returns
    False when an equivalent rule already exists."""
    rules = load_json(path, [])
    if not isinstance(rules, list):
        rules = []
    title = title.strip()
    channel = channel.strip() if isinstance(channel, str) else ""
    for rule in rules:
        if not (isinstance(rule, dict) and str(rule.get("title", "")).strip().casefold()
                == title.casefold()):
            continue
        if rule.get("match", "contains") == "contains" and not rule.get("channel"):
            rule.update(title=title, match="exact", channel=channel)  # old Series-button rule
            write_json(path, rules)
            return True
        return False
    base = re.sub(r"[^a-z0-9]+", "-", title.casefold()).strip("-")[:30] or "rule"
    taken = {r.get("id") for r in rules if isinstance(r, dict)}
    rule_id, n = base, 2
    while rule_id in taken:
        rule_id, n = f"{base[:26]}-{n}", n + 1
    rules.append({"id": rule_id, "title": title, "match": "exact", "channel": channel,
                  "dedup": "unique", "enabled": True})
    write_json(path, rules)
    return True


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".new")
    temporary.write_text(json.dumps(value, indent=1), encoding="utf-8")
    os.replace(temporary, path)


# ---- Clock ----

def read_clock(frequency, seconds=8):
    """Read TDT/TOT from a multiplex through the tuner manager; (utc, offset) or None."""
    connection = socket.create_connection(MANAGER, timeout=20)
    try:
        connection.sendall(f"GET /mux/{int(frequency)}/7 HTTP/1.0\r\n\r\n".encode())
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = connection.recv(4096)
            if not chunk or len(data) > 8192:
                return None
            data += chunk
        head, _, data = data.partition(b"\r\n\r\n")
        if b" 200 " not in head.split(b"\r\n")[0] + b" ":
            return None
        end, found, offset = time.monotonic() + seconds, None, None
        connection.settimeout(2)
        buffer = bytearray(data)
        while time.monotonic() < end and (found is None or offset is None):
            at = buffer.find(b"\x47")
            while 0 <= at <= len(buffer) - 188:
                packet = bytes(buffer[at:at + 188])
                if packet[0] == 0x47:
                    result = dvb.broadcast_clock(packet)
                    if result:
                        found = found or result[0]
                        offset = offset if offset is not None else result[1]
                    at += 188
                else:
                    at = buffer.find(b"\x47", at + 1)
            del buffer[:max(0, at if at >= 0 else len(buffer))]
            chunk = connection.recv(65536)
            if not chunk:
                break
            buffer += chunk
        return (found, offset) if found else None
    finally:
        connection.close()


def clock_offset(state, when, broadcast):
    """The local offset to record in clock.json (issue #6). The TOT's first 'AUS' entry
    differs between multiplexes (+600/+660 on the owner's box) and a TDT carries none
    (None was written): the guide region's DST-aware offset wins, then the broadcast's,
    then the last good value, then Sydney's."""
    if broadcast is None:
        previous = load_json(Path(state) / "clock.json", {})
        broadcast = previous.get("offset_minutes") if isinstance(previous, dict) else None
    return settings.local_offset(state, when, broadcast)


def set_clock(utc):
    time.clock_settime(time.CLOCK_REALTIME, utc.timestamp())


def clock_valid(now=None):
    return (now or datetime.now(timezone.utc)).year >= VALID_CLOCK_YEAR


# ---- Reconciler ----

class Reconciler:
    def __init__(self, api, state_dir, recordings, mode, free_mib, *,
                 monotonic=time.monotonic, wallclock=time.time):
        self.api = api  # callable(path, **fields) -> dict
        self.monotonic, self.wallclock = monotonic, wallclock
        self.rescans = {}  # mux uuid -> [retries so far, monotonic time of the next retry]
        self.mux_rows = []
        self.state_dir = Path(state_dir)
        self.recordings = str(recordings)
        self.mode = mode
        self.free_mib = free_mib
        self.errors = []
        self.failures_logged = set()

    def grid(self, path, **query):
        return self.api(path, start=0, limit=2000, **query).get("entries", [])

    def network(self):
        """Our IPTV network's uuid: found by name (or an earlier name, then renamed), else
        created. If an earlier build already made a second, empty one beside the renamed
        network, the empty one is deleted; a network holding muxes is never deleted."""
        names = (NETWORK,) + OLD_NETWORKS
        found = [row for row in self.grid("mpegts/network/grid")
                 if row.get("networkname") in names and isinstance(row.get("uuid"), str)]
        if not found:
            self.api("mpegts/network/create", **{"class": "iptv_network"},
                     conf={"networkname": NETWORK, "max_streams": MAX_STREAMS,
                           "max_timeout": MAX_TIMEOUT, "skipinitscan": False})
            for row in self.grid("mpegts/network/grid"):
                if row.get("networkname") == NETWORK:
                    return row["uuid"]
            raise BackendError("Tvheadend did not create the IPTV network")

        def muxes(row):
            return row.get("num_mux") if type(row.get("num_mux")) is int else 0
        keep = max(found, key=lambda row: (muxes(row), row.get("networkname") == NETWORK))
        for row in found:
            if row is not keep and muxes(row) == 0 and "num_mux" in row:
                self.api("idnode/delete", uuid=row["uuid"])
                print(f"RECORDER_NETWORK removed empty duplicate {row['networkname']!r}", flush=True)
        node = {}
        if keep.get("networkname") != NETWORK:
            node["networkname"] = NETWORK
            print(f"RECORDER_NETWORK renamed {keep['networkname']!r} to {NETWORK!r}", flush=True)
        if keep.get("max_streams") != MAX_STREAMS:
            node["max_streams"] = MAX_STREAMS
        if keep.get("max_timeout") != MAX_TIMEOUT:
            node["max_timeout"] = MAX_TIMEOUT
        if node:
            self.api("idnode/save", node=dict(node, uuid=keep["uuid"]))
        return keep["uuid"]

    def muxes(self, network, channels):
        existing = {row.get("iptv_url"): row for row in self.grid("mpegts/mux/grid")}
        wanted = {}
        for channel in channels:
            wanted.setdefault(int(channel["frequency"]), channel.get("label", ""))
        for frequency, label in sorted(wanted.items()):
            url = mux_url(frequency)
            if url not in existing:
                self.api("mpegts/network/mux_create", uuid=network,
                         conf={"iptv_url": url, "iptv_muxname": f"CH{label} {frequency / 1e6:.1f} MHz",
                               "enabled": 1, "epg": 1})
        self.mux_rows = self.grid("mpegts/mux/grid")
        return {row.get("uuid"): row.get("iptv_url") for row in self.mux_rows}

    def retry_failed_scans(self):
        """Re-queue at most one of our failed mux scans (see RESCAN_FIRST). Returns the
        number of failed muxes that have used up their retries for this boot."""
        now = self.monotonic()
        prefix = f"http://127.0.0.1:{MANAGER[1]}/mux/"
        failed = {row["uuid"]: row for row in self.mux_rows
                  if isinstance(row.get("uuid"), str) and row.get("scan_result") in SCAN_FAILED
                  and str(row.get("iptv_url", "")).startswith(prefix)}
        self.rescans = {uuid: self.rescans.get(uuid, [0, now + RESCAN_FIRST]) for uuid in failed}
        due = [uuid for uuid, (tries, when) in self.rescans.items()
               if tries < RESCAN_MAX and when <= now and failed[uuid].get("scan_state") in SCAN_IDLE]
        if due and not self.recording_soon():
            uuid = min(due, key=lambda u: self.rescans[u])
            entry = self.rescans[uuid]
            self.api("idnode/save", node={"uuid": uuid, "scan_state": SCAN_PENDING})
            entry[0] += 1
            entry[1] = now + RESCAN_FIRST * 2 ** entry[0]
            name = str(failed[uuid].get("iptv_muxname") or "mux")[:40]
            print(f"RECORDER_RESCAN {name} retry={entry[0]}/{RESCAN_MAX}", flush=True)
        return sum(tries >= RESCAN_MAX for tries, _ in self.rescans.values())

    def recording_soon(self):
        """True while anything records, or a scheduled recording starts within RESCAN_QUIET
        (or its start is unknown): a scan must never compete with a recording for a tuner."""
        horizon = self.wallclock() + RESCAN_QUIET
        for row in self.grid("dvr/entry/grid_upcoming", sort="start", dir="ASC"):
            status = row.get("sched_status")
            if status == "recording":
                return True
            if status == "scheduled":
                start = row.get("start_real", row.get("start"))
                if not isinstance(start, (int, float)) or start <= horizon:
                    return True
        return False

    def channels(self, channels, mux_urls):
        services = self.grid("mpegts/service/grid")
        existing = self.grid("channel/grid")
        mapped = {service for row in existing for service in (row.get("services") or [])}
        by_key = {}
        for service in services:
            url = mux_urls.get(service.get("multiplex_uuid"))
            if url is not None and type(service.get("sid")) is int:
                by_key[(url, service["sid"])] = service
        result, missing = {}, 0
        for channel in channels:
            service = by_key.get((mux_url(channel["frequency"]), channel["sid"]))
            if service is None:
                missing += 1  # Tvheadend has not scanned this mux yet
                continue
            if service["uuid"] not in mapped:
                conf = {"name": channel["name"], "services": [service["uuid"]], "enabled": True}
                if channel.get("lcn"):
                    conf["number"] = channel["lcn"]
                self.api("channel/create", conf=conf)
        for row in self.grid("channel/grid"):
            result[row.get("name")] = row.get("uuid")
        return result, missing

    def dvr_config(self):
        rows = self.grid("dvr/config/grid")
        if not rows:
            raise BackendError("Tvheadend has no DVR configuration")
        config = rows[0]
        app = Path(__file__).resolve().parents[1]  # bundle: dvr_done.py beside pvr/
        hook = next((path for path in (app / "dvr_done.py", app / "vendor-userspace/desktop/dvr_done.py")
                     if path.is_file()), app / "dvr_done.py")
        node = {"uuid": config["uuid"], "storage": self.recordings, "pathname": PATHNAME,
                "pre-extra-time": 1, "post-extra-time": 5, "storage-mfree": self.free_mib,
                "postproc": f'{sys.executable} -I {hook} "%f" "%t" "%s" "%d" "%c" "%S" "%E" "%e"'}
        if any(config.get(key) != value for key, value in node.items() if key != "uuid"):
            self.api("idnode/save", node=node)
        return config["uuid"]

    def rules(self, rules, channel_uuids, config_uuid):
        owned = {}
        for row in self.grid("dvr/autorec/grid"):
            comment = row.get("comment") or ""
            if comment.startswith(OWNER):
                owned[comment[len(OWNER):]] = row
        for rule in rules:
            channel = channel_uuids.get(rule["channel"]) if rule["channel"] else ""
            if rule["channel"] and channel is None:
                self.errors.append(f"{rule['id']}: channel {rule['channel']!r} not found")
                continue
            conf = autorec_conf(rule, channel, config_uuid)
            row = owned.pop(rule["id"], None)
            if row is None:
                self.api("dvr/autorec/create", conf=conf)
            elif any(row.get(key) != value for key, value in conf.items() if key != "config_name"):
                self.api("idnode/save", node=dict(conf, uuid=row["uuid"]))
        for row in owned.values():  # removed from rules.json
            self.api("idnode/delete", uuid=row["uuid"])

    def summary(self):
        upcoming = self.grid("dvr/entry/grid_upcoming", sort="start", dir="ASC")
        nxt = next((row for row in upcoming if row.get("sched_status") == "scheduled"), None)
        recording = [row.get("disp_title", "") for row in upcoming
                     if row.get("sched_status") == "recording"]
        try:
            stat = os.statvfs(self.recordings)
            free = stat.f_bavail * stat.f_frsize // (1024 * 1024)
        except OSError:
            free = None
        return {"mode": self.mode, "free_mib": free, "recording": recording,
                "next": {"title": nxt.get("disp_title", ""), "start": nxt.get("start")} if nxt else None,
                "failed": self.failures(upcoming),
                "errors": self.errors[-10:], "updated": time.time()}

    def failures(self, upcoming=()):
        """Recordings that failed lately (issue #3: "No assigned adapters", "Time missed"
        were only in Tvheadend's log), newest first, for the desktop's notice. A recording
        that is failing right now ("recordingError") is listed at once."""
        since = self.wallclock() - FAILED_DAYS * 86400
        rows = [row for row in upcoming if row.get("sched_status") == "recordingError"]
        rows += self.grid("dvr/entry/grid_failed", sort="start", dir="DESC")
        failed, seen = [], set()
        for row in rows:
            uuid, status = row.get("uuid"), row.get("status")
            reason = failure_reason(status)
            stop = row.get("stop_real", row.get("stop"))
            start = row.get("start_real", row.get("start"))
            if (not isinstance(uuid, str) or uuid in seen or reason is None
                    or type(stop) is not int or type(start) is not int or stop < since):
                continue
            seen.add(uuid)
            failed.append({"uuid": uuid, "title": str(row.get("disp_title") or row.get("title") or "")[:120],
                           "channel": str(row.get("channelname") or "")[:80], "start": start,
                           "reason": reason, "status": status[:80],
                           "now": row.get("sched_status") == "recordingError"})
            if uuid not in self.failures_logged:
                self.failures_logged.add(uuid)
                self.diagnose(row)
        failed.sort(key=lambda item: item["start"], reverse=True)
        return failed[:FAILED_LIMIT]

    def diagnose(self, row):
        """Log a failure once, with the state of its channel's services and muxes. No
        titles are logged.

        "No assigned adapters" (SM_CODE_NO_ADAPTERS, Tvheadend 5abbcda4d src/service.c
        service_find_instance) means the channel offered no service instance at all: none
        of its services was enabled and verified on an enabled mux and network, or the
        channel had no services. Busy tuners give "No free adapter" instead. The owner's
        box (2026-12-15 09:27, same channel that recorded fine the day before, same
        Tvheadend process) logged nothing more at INFO level, so the cause is unconfirmed;
        this line records what Tvheadend's API shows when it happens."""
        status = str(row.get("status"))[:60]
        detail = ""
        try:
            channel = next((c for c in self.grid("channel/grid") if c.get("uuid") == row.get("channel")), None)
            services = set(channel.get("services") or []) if channel else set()
            muxes = {m.get("uuid"): m for m in self.mux_rows}
            parts = []
            for service in self.grid("mpegts/service/grid"):
                if service.get("uuid") in services:
                    mux = muxes.get(service.get("multiplex_uuid"), {})
                    parts.append(f"service enabled={service.get('enabled')} verified={service.get('verified')}"
                                 f" mux={str(mux.get('iptv_muxname', '?'))[:24]} mux_enabled={mux.get('enabled')}"
                                 f" scan={mux.get('scan_result')}")
            detail = (f" channel_enabled={channel.get('enabled')} " if channel else " channel=missing ") + (
                "; ".join(parts) or "no services")
        except BackendError as error:
            detail = f" diagnosis unavailable ({error.__class__.__name__})"
        print(f"RECORDER_FAILED {str(row.get('uuid'))[:8]} status={status!r}{detail}", flush=True)

    def run_once(self, clock_ok=True):
        self.errors = []
        state = self.state_dir
        channels = [c for c in load_json(state / "channels.json", [])
                    if isinstance(c, dict) and type(c.get("frequency")) is int and type(c.get("sid")) is int]
        rules, rule_errors = valid_rules(load_json(state / "rules.json", []))
        self.errors += rule_errors
        config_uuid = self.dvr_config()
        channel_uuids = {}
        if channels:
            network = self.network()
            mux_urls = self.muxes(network, channels)
            channel_uuids, missing = self.channels(channels, mux_urls)
            given_up = self.retry_failed_scans() if clock_ok else 0
            if missing:
                self.errors.append(f"{missing} channels waiting for the Tvheadend mux scan"
                                   + (f" ({given_up} frequencies failed to scan; they are tried"
                                      " again at the next restart)" if given_up else ""))
        if clock_ok:
            self.rules(rules, channel_uuids, config_uuid)
        else:
            self.errors.append("Recording rules wait for a valid clock (no broadcast time yet)")
        summary = self.summary()
        summary["clock_ok"] = clock_ok
        summary["channels"] = len(channel_uuids)
        write_json(state / "recorder.json", summary)
        return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    seed = sub.add_parser("seed")
    seed.add_argument("--config", type=Path, required=True)
    seed.add_argument("--tvh-root", type=Path, required=True)
    run = sub.add_parser("run")
    run.add_argument("--state", type=Path, required=True)
    run.add_argument("--recordings", type=Path, required=True)
    run.add_argument("--mode", choices=("ram", "hdd"), required=True)
    run.add_argument("--free-mib", type=int, required=True)
    run.add_argument("--interval", type=int, default=60)
    run.add_argument("--tvh-config", type=Path, help="Tvheadend config (for the XMLTV socket)")
    args = parser.parse_args()
    if args.action == "seed":
        print("RECORDER_SEEDED" if seed_config(args.config, args.tvh_root) else "RECORDER_CONFIG_KEPT")
        return
    args.recordings.mkdir(parents=True, exist_ok=True)
    backend = Tvheadend("http://127.0.0.1:9981", timeout=10)
    reconciler = Reconciler(backend.api, args.state, args.recordings, args.mode, args.free_mib)
    next_clock = 0.0  # read the broadcast time at once, whatever the clock says
    guide = xmltv.Schedule()
    importer = (xmltv.Importer(backend.api, args.tvh_config / "epggrab/xmltv.sock")
                if args.tvh_config else None)
    while True:
        if time.monotonic() >= next_clock:
            next_clock = time.monotonic() + CLOCK_RETRY
            channels = load_json(args.state / "channels.json", [])
            frequencies = dict.fromkeys(c["frequency"] for c in channels if isinstance(c, dict)
                                        and type(c.get("frequency")) is int)
            for frequency in list(frequencies)[:3]:  # up to three muxes, as Phoenix does
                try:
                    result = read_clock(frequency)
                except OSError:
                    result = None
                if result:
                    utc, broadcast = result
                    drift = abs(utc.timestamp() - time.time())
                    set_clock(utc)
                    offset = clock_offset(args.state, utc.timestamp(), broadcast)
                    write_json(args.state / "clock.json", {"source": "TDT", "offset_minutes": offset,
                                                          "broadcast_offset": broadcast,
                                                          "frequency": frequency, "set_at": utc.timestamp()})
                    print(f"RECORDER_CLOCK {utc.isoformat()} offset={offset} drift={drift:.0f}s", flush=True)
                    next_clock = time.monotonic() + CLOCK_EVERY
                    break
        if clock_valid():
            # A lower bound for the next boot (init.sh restores it before anything else).
            try:
                write_json(args.state / "last-time", int(time.time()))
            except OSError:
                pass
        channel_count = None
        try:
            summary = reconciler.run_once(clock_ok=clock_valid())
            channel_count = summary.get("channels")
            print(f"RECORDER_PASS mode={summary['mode']} free={summary['free_mib']} "
                  f"errors={len(summary['errors'])}", flush=True)
        except (BackendError, OSError, ValueError, KeyError) as error:
            print(f"RECORDER_ERROR {error.__class__.__name__}: {error}", flush=True)
        region = settings.load(args.state)["guide_region"]
        if importer is not None and clock_valid() and guide.ready(region, channel_count):
            refresh_guide_child(importer, guide, region, args.state)
        time.sleep(args.interval)


def refresh_guide(importer, guide, region, state):
    """Internet guide (pvr/xmltv.py); failures retry later and never stop recording."""
    try:
        result = importer.run(region)
        ok = result["mapped"] > 0
    except (xmltv.GuideError, BackendError, OSError, ValueError, KeyError) as error:
        message = str(error) if isinstance(error, xmltv.GuideError) else "Guide refresh failed"
        result, ok = {"region": region, "message": message[:120], "error": True}, False
    guide.done(ok)
    result["updated"] = time.time()
    try:
        write_json(state / "xmltv.json", result)
    except OSError:
        pass
    print(f"RECORDER_GUIDE region={region} ok={ok} mapped={result.get('mapped', 0)} "
          f"programmes={result.get('programmes', 0)}", flush=True)


def refresh_guide_child(importer, guide, region, state):
    """Run refresh_guide in a forked child: parsing the guide briefly needs tens of MiB,
    which Python would otherwise keep for the life of the recorder."""
    sys.stdout.flush()
    pid = os.fork()
    if pid == 0:
        code = 1
        try:
            refresh_guide(importer, guide, region, state)
            code = 0
        finally:
            sys.stdout.flush()
            os._exit(code)
    os.waitpid(pid, 0)
    result = load_json(state / "xmltv.json", {})
    guide.done(isinstance(result, dict) and not result.get("error") and result.get("mapped", 0) > 0)


if __name__ == "__main__":
    main()
