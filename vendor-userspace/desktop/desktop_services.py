"""Project local PVR grids into small desktop lists, off the input thread."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
import json
import os
from pathlib import Path
import sys
import time
import re

from desktop_font import BODY, ellipsize, width as text_width
from desktop_guide import LOAD_AHEAD, Guide, GuideChannel, GuideEvent, slot_floor
from desktop_ui import Programme

try:
    from pvr.tvheadend import failure_reason
except ImportError:  # repository layout without PYTHONPATH
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from pvr.tvheadend import failure_reason

TOAST_TEXT = 620 - 64 - 4  # desktop_ui.toast_layer: one line at most 620 px (4 px for joins)
MISSED = "Missed"  # DVR Jobs rows for failed recordings start with this (Recordings badge)


def missed_text(entry):
    """One-line toast for a failed recording from recorder.json (issue #3)."""
    prefix = "Not recording: " if entry.get("now") else "Missed: "
    suffix = f" — {entry.get('reason') or 'it could not be recorded'}"
    title = str(entry.get("title") or "a recording")
    room = TOAST_TEXT - text_width(prefix + suffix, BODY)
    if room < 120:  # a long reason: the title matters more
        return prefix + ellipsize(title, BODY, TOAST_TEXT - text_width(prefix, BODY))
    return prefix + ellipsize(title, BODY, room) + suffix


class MissedNotices:
    """Toast each failed recording once: recorder.json "failed", with the uuids already
    shown kept in missed-seen.json beside it (so a restart does not repeat them)."""
    INTERVAL = 20

    def __init__(self, state_dir, clock=time.monotonic):
        self.state_dir = Path(state_dir)
        self.clock = clock
        self.checked = None
        self.stamp = None

    def poll(self, menu):
        if self.checked is not None and self.clock() - self.checked < self.INTERVAL:
            return False
        self.checked = self.clock()
        summary = self.state_dir / "recorder.json"
        try:
            stamp = summary.stat().st_mtime_ns
            if stamp == self.stamp:
                return False
            self.stamp = stamp
            failed = json.loads(summary.read_text(encoding="utf-8")).get("failed")
        except (OSError, ValueError, AttributeError):
            return False
        failed = [f for f in failed if isinstance(f, dict) and isinstance(f.get("uuid"), str)] \
            if isinstance(failed, list) else []
        seen_file = self.state_dir / "missed-seen.json"
        try:
            seen = json.loads(seen_file.read_text(encoding="utf-8"))
            seen = [u for u in seen if isinstance(u, str)] if isinstance(seen, list) else []
        except (OSError, ValueError):
            seen = []
        new = [f for f in failed if f["uuid"] not in seen]
        if not new:
            return False
        if len(new) == 1:
            menu.toast(missed_text(new[0]), "error", seconds=20)
        else:
            menu.toast(f"{len(new)} recordings were missed: see Recordings › Scheduled", "error", seconds=20)
        try:
            temp = seen_file.with_name(seen_file.name + ".new")
            temp.write_text(json.dumps((seen + [f["uuid"] for f in new])[-100:]), encoding="utf-8")
            os.replace(temp, seen_file)
        except OSError:
            pass
        return True


def rejection(error):
    """A short, actionable toast for a recording request that failed (one line, 620 px)."""
    text = str(error)
    if "did not confirm" in text:
        return "Not recorded: this programme has already ended"
    if "unavailable" in text:
        return "The recorder is still starting: try again in a minute"
    return "Could not set this recording: please try again"


def rule_programmes(path):
    """Recording rules from rules.json as list rows (Recordings > Recording rules)."""
    try:
        rules = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ()
    rows = []
    for rule in rules if isinstance(rules, list) else []:
        if not (isinstance(rule, dict) and isinstance(rule.get("id"), str)
                and isinstance(rule.get("title"), str) and rule["title"].strip()):
            continue
        channel = rule.get("channel") if isinstance(rule.get("channel"), str) and rule.get("channel") else "Any channel"
        state = "On" if rule.get("enabled", True) is not False else "Off"
        detail = "   ".join((state, str(rule.get("match", "contains")).capitalize(), channel))
        rows.append(Programme(rule["title"].strip()[:240], detail, "", None, rule["id"]))
    return tuple(rows)


def delete_rule(path, rule_id):
    """Remove one rule from rules.json; the recorder deletes its Tvheadend autorec."""
    path = Path(path)
    try:
        rules = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    kept = [r for r in rules if not (isinstance(r, dict) and r.get("id") == rule_id)]
    if len(kept) == len(rules):
        return False
    temporary = path.with_name(path.name + ".new")
    temporary.write_text(json.dumps(kept, indent=1), encoding="utf-8")
    os.replace(temporary, path)
    return True


class PvrPanels:
    REFRESH = 300  # seconds; the guide fills in as Tvheadend grabs EIT

    def __init__(self, backend, backend_error, names=("Live TV", "TV Guide", "DVR Jobs")):
        self.backend = backend
        self.backend_error = backend_error
        self.names = tuple(names)
        self.executor = ThreadPoolExecutor(max_workers=1)
        self.futures = {name: self.executor.submit(self.fetch, name) for name in self.names}
        self.fetched = time.monotonic()
        self.schedule_result = None
        self.guide_file = None  # xmltv.json, rewritten by the recorder after each import
        self.guide_seen = False  # not looked yet (None: no file)
        self.monitor = None  # desktop_dvr.DvrMonitor when the recorder runs
        self.now_result = None  # pending "record from live" lookup
        self.guide_result = None  # pending guide window
        self.guide_wanted = None  # a window asked for while one was loading
        self.guide_fetched = 0.0
        self.guide_status = lambda: ""  # internet guide state (pvr/xmltv.py status)

    def guide_window(self, start):
        """Channels and every event from `start` for LOAD_AHEAD seconds, as a Guide."""
        try:
            rows = self.backend.channels(limit=2000)
        except self.backend_error:
            return None, "Local television service is unavailable"
        channels = []
        for row in rows:
            name, uuid, number = row.get("name"), row.get("uuid"), row.get("number")
            if isinstance(name, str) and name.strip() and isinstance(uuid, str) and row.get("enabled", True):
                channels.append(GuideChannel(uuid, name.strip()[:80],
                                             number if type(number) is int and number > 0 else None))
        channels.sort(key=lambda c: (c.number or 10 ** 6, c.name.casefold()))
        stop = start + LOAD_AHEAD
        try:
            rows = self.backend.events_between(start, stop)
        except (self.backend_error, ValueError):
            return Guide(tuple(channels), {}, (0, 0)), "The guide is unavailable"
        events = {}
        for row in rows:
            title, begin, end, uuid = row.get("title"), row.get("start"), row.get("stop"), row.get("channelUuid")
            if not (isinstance(title, str) and title.strip() and type(begin) is int and type(end) is int
                    and begin < end and isinstance(uuid, str)):
                continue
            raw_id = row.get("eventId")
            text = row.get("summary") or row.get("description") or ""
            dvr_uuid = row.get("dvrUuid")
            events.setdefault(uuid, []).append(GuideEvent(
                begin, end, title.strip()[:160],
                raw_id if type(raw_id) is int and 0 < raw_id <= 0xffffffff else None,
                str(row.get("dvrState") or "")[:20],
                dvr_uuid if isinstance(dvr_uuid, str) else "",
                str(row.get("subtitle") or "").strip()[:160], str(text).strip()[:400]))
        for items in events.values():
            items.sort(key=lambda e: e.start)
        message = "" if channels else "No channels yet: scan in Live TV first"
        return Guide(tuple(channels), events, (start, stop)), message

    def guide_stamp(self):
        try:
            return self.guide_file.stat().st_mtime_ns if self.guide_file is not None else None
        except OSError:
            return None

    def load_guide(self, start=None):
        """Fetch the guide window starting at `start` (default: now) in the background."""
        start = slot_floor(time.time() if start is None else start)
        if self.guide_result is not None:
            self.guide_wanted = start
            return False
        self.guide_result = self.executor.submit(self.guide_window, start)
        self.guide_fetched = time.monotonic()
        return True

    def fetch(self, name):
        method = {"Live TV": "channels", "TV Guide": "guide", "DVR Jobs": "jobs"}[name]
        grid = getattr(self.backend, method, None)
        if grid is None:
            return (), "DVR job status is unavailable"
        try:
            rows = grid(limit=100)
        except self.backend_error:
            return (), "Local television service is unavailable"
        programmes = []
        for row in rows:
            event_id = None
            if name == "Live TV":
                title = row.get("name")
                channel = row.get("number")
                metadata = f"Channel {channel}" if type(channel) is int else ""
            else:
                is_job = name == "DVR Jobs"
                title = (row.get("disp_title") or row.get("title")) if is_job else row.get("title")
                channel = row.get("channelName")
                timestamp = row.get("start")
                try:
                    slot = datetime.fromtimestamp(timestamp).strftime("%a %H:%M")
                except (OSError, OverflowError, TypeError, ValueError):
                    slot = ""
                metadata = "   ".join(value for value in
                                       (slot, channel) if isinstance(value, str) and value)
                raw_id = row.get("eventId")
                if not is_job and type(raw_id) is int and 0 < raw_id <= 0xffffffff:
                    event_id = raw_id
            if isinstance(title, str) and title.strip():
                if name == "DVR Jobs":
                    status = row.get("status") or row.get("sched_status")
                    detail = status if isinstance(status, str) else "Status is unavailable"
                    reason = failure_reason(row.get("status"))
                    if reason and row.get("sched_status") in ("completedError", "completedRerecord",
                                                              "completedWarning", "recordingError"):
                        detail = f"{MISSED}: {reason}"
                    metadata = "   ".join(value for value in (detail, metadata) if value)
                else:
                    detail = row.get("description") or row.get("summary")
                programmes.append(Programme(title.strip()[:240], metadata[:120],
                                             detail.strip()[:240] if isinstance(detail, str) else "",
                                             event_id))
        return tuple(programmes), "" if programmes else "No items were returned"

    def update(self, menu):
        redraw = False
        if not self.futures and time.monotonic() - self.fetched >= self.REFRESH:
            self.fetched = time.monotonic()
            self.futures = {name: self.executor.submit(self.fetch, name) for name in self.names}
        for name, future in tuple(self.futures.items()):
            if not future.done():
                continue
            self.futures.pop(name)
            menu.programmes[name], menu.service_status[name] = future.result()
            if menu.programme_panel == name:
                if menu.programme is not None:
                    rows = menu.programmes[name]
                    menu.programme = min(menu.programme, len(rows) - 1) if rows else None
                redraw |= not menu.playing
        stamp = self.guide_stamp()
        if stamp != self.guide_seen:  # the recorder just imported the internet guide
            if self.guide_seen is not False and self.guide_wanted is None:
                self.guide_wanted = menu.cursor.start if menu.cursor is not None else slot_floor(time.time())
            self.guide_seen = stamp
        if self.guide_result is None and (self.guide_wanted is not None
                                          or time.monotonic() - self.guide_fetched >= self.REFRESH):
            wanted, self.guide_wanted = self.guide_wanted, None
            if wanted is None and menu.cursor is not None:
                wanted = menu.cursor.start
            self.load_guide(wanted)
        if self.guide_result is not None and self.guide_result.done():
            guide, message = self.guide_result.result()
            self.guide_result = None
            if guide is not None:
                menu.guide = guide
                if menu.cursor is not None:
                    menu.cursor.guide = guide
                    menu.cursor.row = min(menu.cursor.row, max(0, len(guide.channels) - 1))
            menu.service_status["TV Guide"] = message
            menu.service_status["Guide source"] = (self.guide_status()
                                                   or "Internet guide off: choose a region in Settings")
            redraw |= not menu.playing and (menu.section in ("TV Guide", "Live TV", "Home")
                                            or menu.watching)
        if self.now_result is not None and self.now_result.done():
            programme, message = self.now_result.result()
            self.now_result = None
            if menu.watching:
                if programme is not None:
                    menu.open_information(programme, record=True)
                    menu.osd = True
                else:
                    menu.notice = message
                redraw = True
        if self.schedule_result is not None and self.schedule_result.done():
            accepted, message = self.schedule_result.result()
            menu.toast(message, "ok" if accepted else "error")
            if accepted and "DVR Jobs" not in self.futures:
                self.futures["DVR Jobs"] = self.executor.submit(self.fetch, "DVR Jobs")
            if accepted:  # show the new REC marks in the guide
                self.guide_wanted = menu.cursor.start if menu.cursor is not None else slot_floor(time.time())
            self.schedule_result = None
            redraw = True  # toasts show over playback too
        return redraw

    def lookup_now(self, channel_name):
        """Find the programme on air on a live channel (Tvheadend channel of the same name)."""
        if self.now_result is not None:
            return False
        self.now_result = self.executor.submit(self.now_event, channel_name)
        return True

    def now_event(self, channel_name):
        try:
            channels = self.backend.channels(limit=1000)
            uuid = next((row.get("uuid") for row in channels
                         if str(row.get("name", "")).casefold() == channel_name.casefold()), None)
            if uuid is None:
                return None, "This channel is not in the recorder yet"
            for row in self.backend.now_on(uuid):
                event_id, title = row.get("eventId"), row.get("title")
                if type(event_id) is int and 0 < event_id <= 0xffffffff and isinstance(title, str):
                    detail = "   ".join(v for v in ("On now", channel_name) if v)
                    description = row.get("description") or row.get("summary") or ""
                    return Programme(title.strip()[:240], detail[:120],
                                     str(description).strip()[:240], event_id), ""
            # No guide yet (the aerial guide fills in slowly): offer the next hour instead.
            return Programme(f"{channel_name}: the next hour", "No guide information yet", "",
                             None, "", uuid), ""
        except (self.backend_error, ValueError):
            return None, "The recorder is unavailable"

    def schedule(self, event_id, channel_uuid="", start=0, stop=0):
        if self.schedule_result is not None:
            return False
        self.schedule_result = self.executor.submit(self.schedule_event, event_id, channel_uuid,
                                                    start, stop)
        return True

    def duplicate(self, channel_uuid, start, stop, event_id=None):
        """An existing recording of this event, or of the same channel at an overlapping
        time: its title, else None. One channel is never recorded twice at once."""
        for row in self.backend.scheduled(limit=500):
            if row.get("sched_status") not in ("scheduled", "recording"):
                continue
            if event_id is not None and row.get("broadcast") == event_id:
                return str(row.get("disp_title") or "this programme")
            begin, end = row.get("start_real", row.get("start")), row.get("stop_real", row.get("stop"))
            if (channel_uuid and row.get("channel") == channel_uuid and type(begin) is int
                    and type(end) is int and begin < stop and end > start):
                return str(row.get("disp_title") or "this channel")
        return None

    def schedule_now(self, channel_uuid, title, minutes=60):
        """Record a channel from now for a fixed time (no guide event available)."""
        if self.schedule_result is not None:
            return False
        self.schedule_result = self.executor.submit(self.record_now, channel_uuid, title, minutes)
        return True

    def record_now(self, channel_uuid, title, minutes):
        start = int(time.time())
        try:
            existing = self.duplicate(channel_uuid, start, start + minutes * 60)
            if existing is not None:
                return False, f"Already recording this channel ({existing})"
            self.backend.schedule_manual(channel_uuid, start, start + minutes * 60, title)
        except (self.backend_error, ValueError) as error:
            return False, rejection(error)
        return True, f"Recording the next {minutes} minutes"

    def cancel(self, entry_uuid, recording):
        if self.schedule_result is not None or not entry_uuid:
            return False
        self.schedule_result = self.executor.submit(self.cancel_entry, entry_uuid, recording)
        return True

    def cancel_entry(self, entry_uuid, recording):
        try:
            self.backend.cancel(entry_uuid, recording=recording)
        except (self.backend_error, ValueError):
            return False, "The recording could not be cancelled"
        return True, "Recording stopped" if recording else "Recording cancelled"

    def schedule_event(self, event_id, channel_uuid="", start=0, stop=0):
        try:
            existing = self.duplicate(channel_uuid, start, stop, event_id)
            if existing is not None:
                return False, f"Already set to record: {existing}"
            self.backend.schedule_event(event_id)
        except (self.backend_error, ValueError) as error:
            return False, rejection(error)
        return True, "Recording request accepted"

    def close(self):
        self.executor.shutdown(wait=False, cancel_futures=True)
