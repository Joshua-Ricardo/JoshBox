"""Ten-foot navigation and drawing for the JoshBox desktop (fetch-surface commands)."""
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import time

from desktop_font import (BODY, BODY_BOLD, CAPTION, DIGITS, DISPLAY, HEADING, SMALL, SMALL_BOLD,
                          TITLE, clean, ellipsize, width as text_width, wrap)
from desktop_stock import FILE as STOCK_FILE
from desktop_guide import ROWS as GUIDE_ROWS, SLOT, WINDOW, Guide, GuideCursor
from desktop_remote import LABELS, LEARNABLE

WIDTH, HEIGHT = 1280, 720
PAGE_SIZE = 6  # list rows per page

# Palette: deep navy, light focus cards, warm orange brand accent, red for recording.
BG_TOP, BG_BOTTOM = 0xff0a0f1a, 0xff131c2e
CARD, CARD_RAISED, LINE = 0xff172033, 0xff1e2a41, 0xff2b3852
FOCUS, FOCUS_TEXT = 0xfff1f4f9, 0xff0d1422
TEXT, MUTED, FAINT = 0xfff1f4f9, 0xff9ba8bf, 0xff667591
ACCENT, ACCENT_SOFT = 0xffff8a3d, 0x33ff8a3d
REC = 0xffff4757
OK_GREEN = 0xff3ddc84
SCRIM = 0xb0060a12
# Older names, kept for callers and tests.
BACKGROUND, PANEL, HIGHLIGHT = BG_TOP, CARD, FOCUS


@dataclass(frozen=True)
class Programme:
    title: str
    detail: str = ""
    description: str = ""
    event_id: int | None = None
    rule_id: str = ""  # a JoshBox recording rule (Recordings > Recording rules)
    channel_uuid: str = ""  # a Tvheadend channel
    channel: str = ""  # its name, to watch it live
    start: int = 0
    stop: int = 0
    dvr_state: str = ""  # scheduled / recording when Tvheadend has an entry
    dvr_uuid: str = ""


@dataclass(frozen=True)
class Folder:
    """A group of recordings shown as one row (a series, or Continue watching)."""
    title: str
    items: tuple
    duration_ms: None = None
    channel: str = ""
    recorded_at: str = ""
    description: str = ""


RECORDING_NOW = "Recording now"
CONTINUE = "Continue watching"


def group_library(recordings, resumed=(), recording_now=()):
    """Top-level rows: Recording now, Continue watching, then series folders, then single
    recordings (owner request 2026-12-10), each sorted by title. A series with one
    recording stays a single row."""
    groups = {}
    for recording in recordings:
        name = getattr(recording, "show", "") or ""
        groups.setdefault(name.casefold() if name else id(recording), []).append(recording)
    rows = []
    for items in groups.values():
        name = getattr(items[0], "show", "")
        rows.append(Folder(name, tuple(items)) if name and len(items) > 1 else items[0])
    rows.sort(key=lambda row: (not isinstance(row, Folder), row.title.casefold()))
    if resumed:
        rows.insert(0, Folder(CONTINUE, tuple(resumed)))
    if recording_now:
        rows.insert(0, Folder(RECORDING_NOW, tuple(recording_now)))
    return rows


@dataclass(frozen=True)
class App:
    name: str
    heading: str
    detail: str


APPS = (
    App("Home", "Home", ""),
    App("Live TV", "Channels", "Aerial reception is unverified"),
    App("TV Guide", "TV Guide", "The guide needs the recorder (Tvheadend)"),
    App("Recordings", "Recordings", "Press OK to browse recordings"),
    App("Settings", "Settings", "Press OK to change settings"),
    App("System", "System", ""),
)
MAIN = tuple(app.name for app in APPS)
TAB_LABELS = {"TV Guide": "Guide"}
TOAST_SECONDS = 4.0
TOAST_LIMIT = 3
ADVANCED = "Advanced"  # the Settings row that opens the one-time setup items


def clock_text(moment=None, *, seconds=False):
    moment = datetime.fromtimestamp(time.time() if moment is None else moment)
    hour = moment.hour % 12 or 12
    return f"{hour}:{moment.minute:02d}{' am' if moment.hour < 12 else ' pm'}"


def short_time(moment):
    moment = datetime.fromtimestamp(moment)
    hour = moment.hour % 12 or 12
    return f"{hour}:{moment.minute:02d}" + ("am" if moment.hour < 12 else "pm")


def day_text(moment, now=None):
    now = time.time() if now is None else now
    day = datetime.fromtimestamp(moment).date()
    today = datetime.fromtimestamp(now).date()
    delta = (day - today).days
    if delta == 0:
        return "Today"
    if delta == 1:
        return "Tomorrow"
    when = datetime.fromtimestamp(moment)
    return f"{when:%a} {when.day} {when:%b}"  # no %-d: musl strftime lacks it


def slot_text(start, stop, now=None):
    return f"{day_text(start, now)}  {short_time(start)} – {short_time(stop)}"


class Menu:
    def __init__(self, recordings=()):
        # library: every recording; recordings: the rows currently listed (recordings
        # and Folder entries); stack: (rows, row) of the enclosing levels.
        self.library = list(recordings)
        self.recordings = recordings
        self.stack = []
        self.resume_lookup = lambda recording: None
        self.library_view = lambda: group_library(self.library)
        self.resume_prompt = None  # [position_ms or 0, choice] while asking play/resume/delete
        self.play_from_start = False
        # JoshBox DVR recordings can be deleted (desktop_dvr), and original Fetch ones
        # when the HDD is writable (owner decision 2026-12-10).
        self.can_delete = lambda recording: False
        self.stock_delete = lambda path: None  # native.py: deletes an original Fetch recording
        self.prompt_deletable = False
        self.confirm_delete = False
        self.folder_delete = None  # (Folder, deletable recordings) while Delete folder asks
        self.forget_deleted = lambda rows: None  # native.py: drop them from the start-up list
        self.delete_file = lambda row: False  # native.py: uploads and other non-Tvheadend files
        # Live pause: the player plays the buffer and reads the remote itself.
        self.timeshifted = False
        self.behind_ms = 0
        # Direct live TV (tuner manager): row 0 of the channel list is "Scan for channels".
        self.live_tv = False
        self.channels = []
        self.channel = None
        self.watching = False
        self.scan = None  # scanner progress dict, or None
        self.live = None  # live session summary while watching
        self.tuner_text = ""

        self.tab = 0
        self.recording = None
        self.playing = False
        self.toasts = []  # [(text, kind, expires)] newest last: drawn over everything
        self.help = None  # a help card's name ("recordings") while it is open
        self.error = ""
        self.programmes = {}
        self.service_status = {}
        self.programme = None
        self.recordings_choice = 0
        self.information = None
        self.info_choice = 0
        self.confirm_schedule = False  # second OK for destructive dialog options
        self.series = False  # the recorder accepts series rules (native --recorder)
        self.system_extra = lambda: ()  # recorder, clock and indexer lines (native)
        self.rules_file = None  # joshbox-state/rules.json when the recorder runs
        # Playback banner: shown on start and on any key, hidden by native.py after a delay.
        self.osd = True
        self.osd_until = 0.0
        # Remote: standby (Power), number entry while watching, Settings > Learn remote buttons.
        self.standby = False
        self.digits = ""
        self.learning = None  # desktop_remote.Learning while learning buttons
        self.system_taps = 0  # consecutive OK presses on the System tab (hidden dev-mode toggle)
        # Settings: rows of (label, value) from native.py; OK returns "setting". The last
        # row, Advanced, opens the one-time setup items (native.py reads settings_advanced).
        self.settings_rows = lambda: ()
        self.setting = None
        self.settings_advanced = False
        # TV Guide grid (desktop_guide): channels down, half hours across.
        self.guide = Guide()
        self.cursor = None  # GuideCursor while the grid has focus
        self.home_lines = lambda: ()  # Home status cards (native)
        self.light_test = None  # Settings > Test the front lights: text while it runs

    # -- state ---------------------------------------------------------------------------
    @property
    def scanning(self):
        return bool(self.scan) and not self.scan.get("finished")

    @property
    def current_channel(self):
        if self.channel and 0 < self.channel <= len(self.channels):
            return self.channels[self.channel - 1]
        return None

    # Status messages are toasts: semi-transparent cards stacked over everything that fade
    # after a few seconds. Setting `notice` adds one, so every message goes through here.
    @property
    def notice(self):
        return self.toasts[-1][0] if self.toasts else ""

    @notice.setter
    def notice(self, text):
        if text:
            self.toast(text)

    def toast(self, text, kind="info", seconds=TOAST_SECONDS, now=None):
        now = time.monotonic() if now is None else now
        kept = [t for t in self.toasts if t[0] != text and t[2] > now]
        self.toasts = kept[-(TOAST_LIMIT - 1):] + [(str(text), kind, now + seconds)]

    def expire_toasts(self, now=None):
        """Drop finished toasts; True when one went (the screen needs a redraw)."""
        now = time.monotonic() if now is None else now
        kept = [t for t in self.toasts if t[2] > now]
        changed = len(kept) != len(self.toasts)
        self.toasts = kept
        return changed

    @property
    def section(self):
        return MAIN[self.tab]

    @property
    def programme_panel(self):
        if self.section == "Recordings":
            return "Rules" if self.recordings_choice == 2 else "DVR Jobs"
        return self.section

    @property
    def recordings_choices(self):
        return 1 + ("DVR Jobs" in self.service_status) + ("Rules" in self.service_status)

    @property
    def in_advanced(self):
        """True while Settings › Advanced is open."""
        return self.settings_advanced and self.setting is not None

    @property
    def in_list(self):
        return (self.channel is not None or self.programme is not None or self.recording is not None
                or self.cursor is not None or self.setting is not None)

    @property
    def prompt_options(self):
        if self.resume_prompt is None:
            return []
        options = ["resume", "start"] if self.resume_prompt[0] else ["play"]
        if self.resume_prompt[0]:
            options.append("forget")
        return options + (["delete"] if self.prompt_deletable else [])

    def live_channel(self, name):
        """Index (1-based, as self.channel) of the live channel called `name`."""
        wanted = str(name).casefold()
        return next((i for i, c in enumerate(self.channels, 1)
                     if getattr(c, "name", "").casefold() == wanted), None)

    def info_options(self):
        """(action, label) choices of the information dialog."""
        item = self.information
        if item is None:
            return []
        now = time.time()
        airing = item.start <= now < item.stop if item.stop else bool(item.channel_uuid)
        watch = [("watch", "Watch now")] if (airing and item.channel and self.live_tv
                                              and self.live_channel(item.channel)) else []
        if item.rule_id:
            return [("delete_rule", "Delete this rule"), ("close", "Close")]
        if item.event_id is not None:
            if item.dvr_state in ("scheduled", "recording"):
                label = "Stop recording" if item.dvr_state == "recording" else "Cancel recording"
                options = watch + [("cancel_recording", label)]
            else:
                options = watch + [("schedule", "Record")]
                if self.series:
                    options.append(("series", "Record every episode"))
            return options + [("close", "Close")]
        if item.channel_uuid:
            return watch + ([("record_now", "Record the next hour")] if airing or not item.stop
                            else []) + [("close", "Close")]
        return [("close", "Close")]

    def open_information(self, item, *, record=False):
        self.information, self.confirm_schedule = item, False
        options = [action for action, _ in self.info_options()]
        self.info_choice = 0
        if record:
            for wanted in ("schedule", "record_now", "cancel_recording"):
                if wanted in options:
                    self.info_choice = options.index(wanted)
                    break
        elif "watch" in options and len(options) > 1 and self.watching:
            self.info_choice = options.index("watch") + 1

    def guide_programme(self):
        """The grid's selection as an information item."""
        cursor = self.cursor
        channel = cursor.channel if cursor else None
        if channel is None:
            return None
        event = cursor.event
        name = f"{channel.label}  {channel.name}".strip()
        if event is None:
            start, stop = cursor.gap()
            return Programme(f"{channel.name}", f"{slot_text(start, stop)}  ·  {name}",
                             "No guide information for this time", None, "", channel.uuid,
                             channel.name, start, stop)
        detail = f"{slot_text(event.start, event.stop)}  ·  {name}"
        text = " — ".join(v for v in (event.subtitle, event.summary) if v)
        return Programme(event.title, detail, text, event.event_id, "", channel.uuid, channel.name,
                         event.start, event.stop, event.state, event.dvr_uuid)

    def jump(self, section):
        """Guide, Recordings, TV and Home buttons: go straight to a section from anywhere."""
        action = "draw"
        watched = self.current_channel.name if self.watching and self.current_channel else None
        if self.playing:
            self.playing, action = False, "stop"
        elif self.watching:
            self.watching, action = False, "unwatch"
        self.tab, self.recording, self.programme, self.stack = MAIN.index(section), None, None, []
        self.channel = self.cursor = self.setting = None
        self.information, self.error, self.digits = None, "", ""
        if section == "Recordings" and self.library:
            self.recordings_choice = 0
            self.recordings, self.recording = self.library_view(), 0
        elif section == "TV Guide" and self.guide.channels:
            self.cursor = GuideCursor(self.guide)
            row = self.guide.channels.index(self.guide.channel_named(watched)) if (
                watched and self.guide.channel_named(watched)) else 0
            self.cursor.row = row
            self.cursor.top = max(0, min(row - GUIDE_ROWS // 2, len(self.guide.channels) - GUIDE_ROWS))
            if action == "draw":
                action = "guide_load"
        elif section == "Live TV" and self.live_tv:
            self.channel = 1 if self.channels else 0
        return action

    def unused(self, key):
        self.notice = f"{LABELS.get(key, key)} has no action here"
        return "draw"

    # -- keys ----------------------------------------------------------------------------
    def key(self, key):
        if key == "power":
            return "power"
        if key not in ("ok", None) or self.section != "System":
            self.system_taps = 0  # the hidden System-tab OK run must be uninterrupted
        if self.standby:
            return None
        if self.timeshifted:
            return None  # phoenix-player owns the remote until it exits
        if self.light_test is not None:
            return "light_test_stop" if key in ("back", "exit", "home", "ok") else None
        if self.help is not None:  # any button closes the help card
            self.help = None
            return "draw"
        if self.resume_prompt is not None or self.information is not None or self.error:
            key = {"exit": "back", "stop": "back"}.get(key, key)
        if self.folder_delete is not None:
            return self._folder_delete_key(key)
        if self.resume_prompt is not None:
            return self._prompt_key(key)
        if self.information is not None:
            return self._information_key(key)
        if self.error:
            if key in ("back", "ok", "home"):
                self.error = ""
                if key == "home":
                    self.tab, self.recording, self.stack = 0, None, []
                return "draw"
            return None
        if (key == "info" and self.section == "Recordings" and self.programme is None
                and not (self.playing or self.watching)):
            self.help = "recordings"
            return "draw"
        if key in ("guide", "recordings", "tv") or (key == "exit" and not (self.playing or self.watching)):
            return self.jump({"guide": "TV Guide", "recordings": "Recordings", "tv": "Live TV",
                              "exit": "Home"}[key])
        if self.playing:
            if key in ("back", "home", "stop", "exit"):
                self.playing = False
                if key == "home":
                    self.tab, self.recording, self.stack = 0, None, []
                return "stop"
            if key is None:
                return None
            self.osd = True
            return "osd"
        if self.watching:
            return self._watching_key(key)
        if key is None:
            return None
        if self.cursor is not None and self.section == "TV Guide":
            return self._guide_key(key)
        if self.in_list:
            key = {"ch_up": "left", "skip_back": "left", "ch_down": "right", "skip_fwd": "right",
                   "exit": "back"}.get(key, key)
        before = (self.tab, self.recording, self.programme, self.recordings_choice,
                  self.channel, self.notice, self.cursor, self.setting)
        if key == "home":
            self.tab, self.recording, self.programme = 0, None, None
            self.stack, self.channel, self.cursor, self.setting = [], None, None, None
        elif self.channel is not None and key.isdigit() and self.channels:
            self.digits = (self.digits + key)[-3:]
            return "digits"
        elif self.channel is not None:
            rows = len(self.channels) + 1
            if key == "up":
                self.channel = max(0, self.channel - 1)
            elif key == "down":
                self.channel = min(rows - 1, self.channel + 1)
            elif key == "left":
                self.channel = max(0, self.channel - PAGE_SIZE)
            elif key == "right":
                self.channel = min(rows - 1, self.channel + PAGE_SIZE)
            elif key in ("ok", "play"):
                if self.channel == 0:
                    return None if self.scanning else "scan"
                self.watching = True
                self.osd, self.osd_until = True, 0.0
                self.notice = ""
                return "tune"
            elif key in ("info", "record", "green") and self.channel:
                item = self.channel_programme(self.current_channel)
                if item is not None:
                    self.open_information(item, record=key != "info")
                    return "draw"
                return self.unused(key)
            elif key == "back":
                self.channel = None
        elif self.programme is not None:
            items = self.programmes[self.programme_panel]
            if key == "up":
                self.programme = max(0, self.programme - 1)
            elif key == "down":
                self.programme = min(len(items) - 1, self.programme + 1)
            elif key == "left":
                self.programme = max(0, self.programme - PAGE_SIZE)
            elif key == "right":
                self.programme = min(len(items) - 1, self.programme + PAGE_SIZE)
            elif key in ("ok", "record", "green", "info"):
                self.open_information(items[self.programme], record=key in ("record", "green"))
                return "draw"
            elif key == "back":
                self.programme = None
        elif self.setting is not None:
            rows = self.settings_rows()
            if key == "up":
                self.setting = max(0, self.setting - 1)
            elif key == "down":
                self.setting = min(len(rows) - 1, self.setting + 1)
            elif key == "ok" and not self.in_advanced and rows[self.setting][0] == ADVANCED:
                self.settings_advanced, self.setting = True, 0
                return "draw"
            elif key == "ok":
                return "setting"
            elif key == "back" and self.in_advanced:
                self.settings_advanced = False  # back to Settings, on the Advanced row
                labels = [label for label, _ in self.settings_rows()]
                self.setting = labels.index(ADVANCED) if ADVANCED in labels else 0
                return "draw"
            elif key == "back":
                self.setting = None
        elif self.recording is not None:
            if key == "up":
                self.recording = max(0, self.recording - 1)
            elif key == "down":
                self.recording = min(len(self.recordings) - 1, self.recording + 1)
            elif key == "left":
                self.recording = max(0, self.recording - PAGE_SIZE)
            elif key == "right":
                self.recording = min(len(self.recordings) - 1, self.recording + PAGE_SIZE)
            elif key in ("ok", "red", "play", "yellow"):
                row = self.recordings[self.recording]
                if key == "red" and isinstance(row, Folder):
                    # Owner, 2026-12-10: Delete folder, originals included, after a count.
                    rows = [r for r in row.items if self.can_delete(r) and not getattr(r, "growing", False)]
                    if row.title in (CONTINUE, RECORDING_NOW) or not rows:
                        return self.unused(key)
                    self.folder_delete = (row, rows)
                    return "draw"
                if key == "red" and not self.can_delete(row):
                    return self.unused(key)
                if key == "yellow" and (isinstance(row, Folder) or not self.resume_lookup(row)):
                    return self.unused(key)
                if isinstance(row, Folder):
                    self.stack.append((self.recordings, self.recording))
                    self.recordings, self.recording = list(row.items), 0
                    return "draw"
                position = self.resume_lookup(row)
                self.prompt_deletable = bool(self.can_delete(row))
                if key == "play" and not position:
                    position = None
                if (position or self.prompt_deletable) and key != "play":
                    self.resume_prompt = [position or 0, 0]
                    self.confirm_delete = False
                    options = self.prompt_options
                    if key == "red":  # Red: straight to Delete
                        self.resume_prompt[1] = options.index("delete")
                    elif key == "yellow":  # Yellow: straight to Remove from Continue watching
                        self.resume_prompt[1] = options.index("forget")
                    return "draw"
                self.play_from_start = False
                self.playing = True
                self.osd, self.osd_until = True, 0.0
                self.notice = ""
                return "play"
            elif key == "back":
                if self.stack:
                    self.recordings, self.recording = self.stack.pop()
                    return "draw"
                self.recording = None
        elif (self.section == "Recordings" and self.recordings_choices > 1
              and key in ("up", "down")):
            step = 1 if key == "down" else -1
            self.recordings_choice = max(0, min(self.recordings_choices - 1,
                                                self.recordings_choice + step))
        elif key in ("left", "up"):
            self.tab = max(self.tab - 1, 0)
        elif key in ("right", "down"):
            self.tab = min(self.tab + 1, len(MAIN) - 1)
        elif key == "ok" and self.section == "Live TV" and self.live_tv:
            self.channel = 1 if self.channels else 0
        elif key == "ok" and self.section == "TV Guide" and self.guide.channels:
            self.cursor = GuideCursor(self.guide)
            return "guide_load"
        elif key == "ok" and self.section == "System":
            # Hidden: OK five times on the System tab toggles developer mode, so a box can be
            # unlocked without re-preparing the stick. native.run writes the HDD marker.
            self.system_taps += 1
            if self.system_taps >= 5:
                self.system_taps = 0
                return "devmode"
            return "draw"
        elif key == "ok" and self.section == "Settings" and self.settings_rows():
            self.setting, self.settings_advanced = 0, False
        elif key == "ok" and self.section == "Recordings":
            if self.recordings_choice:
                panel = self.programme_panel
                if self.programmes.get(panel):
                    self.programme = 0
                else:
                    self.error = self.service_status.get(panel) or (
                        "No recording rules yet" if panel == "Rules" else "No recordings are scheduled")
                    return "draw"
            elif self.library:
                self.recordings, self.recording, self.stack = self.library_view(), 0, []
            else:
                self.error = "No recordings yet"
                return "draw"
        elif key == "ok" and self.programmes.get(self.section):
            self.programme = 0
        elif key == "back":
            self.tab = 0
        elif key not in ("up", "down", "left", "right", "ok", "back", "play", "ff", "rw", "stop"):
            return self.unused(key)
        if (self.tab, self.recording, self.programme, self.recordings_choice,
                self.channel) != before[:5]:
            self.notice = ""
        after = (self.tab, self.recording, self.programme, self.recordings_choice,
                 self.channel, self.notice, self.cursor, self.setting)
        return "draw" if before != after else None

    def _folder_delete_key(self, key):
        if key == "ok":
            return "delete_folder"
        if key in ("back", "home", "info", "exit"):
            self.folder_delete = None
            return "draw"
        return None

    def _prompt_key(self, key):
        options = self.prompt_options
        if key in ("up", "down", "left", "right") and not self.confirm_delete:
            step = 1 if key in ("down", "right") else -1
            self.resume_prompt[1] = max(0, min(len(options) - 1, self.resume_prompt[1] + step))
            return "draw"
        if key == "ok":
            option = options[self.resume_prompt[1]]
            if option == "delete":
                if not self.confirm_delete:
                    self.confirm_delete = True
                    return "draw"
                self.resume_prompt, self.confirm_delete = None, False
                return "delete"
            if option == "forget":
                self.resume_prompt = None
                return "forget"
            self.play_from_start = option == "start"
            self.resume_prompt = None
            self.playing, self.osd, self.osd_until = True, True, 0.0
            self.notice = ""
            return "play"
        if key == "back" and self.confirm_delete:
            self.confirm_delete = False
            return "draw"
        if key in ("back", "home", "info"):
            self.resume_prompt, self.confirm_delete = None, False
            if key == "home":
                self.tab, self.recording, self.stack = 0, None, []
            return "draw"
        return None

    def _information_key(self, key):
        options = self.info_options()
        if key in ("up", "down", "left", "right") and not self.confirm_schedule:
            step = 1 if key in ("down", "right") else -1
            self.info_choice = max(0, min(len(options) - 1, self.info_choice + step))
            return "draw"
        if key in ("record", "green"):
            actions = [action for action, _ in options]
            for wanted in ("schedule", "record_now"):
                if wanted in actions:
                    self.info_choice, key = actions.index(wanted), "ok"
                    break
        if key == "ok" and options:
            action = options[min(self.info_choice, len(options) - 1)][0]
            if action == "delete_rule" and not self.confirm_schedule:
                self.confirm_schedule = True
                return "draw"
            self.confirm_schedule = False
            if action == "close":
                self.information = None
                return "draw"
            return action
        if key == "back" and self.confirm_schedule:
            self.confirm_schedule = False
            return "draw"
        if key in ("back", "home", "info"):
            self.information, self.confirm_schedule = None, False
            if key == "home":
                self.tab, self.programme, self.cursor = 0, None, None
            return "draw"
        return None

    def _watching_key(self, key):
        if key in ("back", "home", "stop", "exit"):
            self.watching, self.digits = False, ""
            if key == "home":
                self.tab, self.channel = 0, None
            return "unwatch"
        if key == "play":
            return "pause"
        if key == "rw" and not self.digits:
            return "rewind"
        if key in ("record", "green") and self.series and not self.digits:
            return "record_live"
        if key in ("ok", "info") and not self.digits:
            # OK shows the banner, a second OK (or Info) opens the programme's details.
            item = self.channel_programme(self.current_channel)
            if item is not None and (key == "info" or self.osd):
                self.open_information(item)
                return "draw"
            self.osd = True
            return "osd"
        if key is not None and key.isdigit():
            self.digits = (self.digits + key)[-3:]
            self.osd, self.osd_until = True, 0.0
            return "digits"
        if key == "ok" and self.digits:
            return "digits_now"
        if key in ("up", "down", "ch_up", "ch_down") and self.channels:
            step = 1 if key in ("up", "ch_up") else -1  # Up is channel up (the next channel)
            self.channel = (self.channel - 1 + step) % len(self.channels) + 1
            self.osd, self.osd_until, self.digits = True, 0.0, ""
            return "tune"
        if key == "guide":
            return self.jump("TV Guide")
        if key is None:
            return None
        self.osd = True
        return "osd"

    def _guide_key(self, key):
        cursor = self.cursor
        moves = {"up": "up", "down": "down", "left": "left", "right": "right",
                 "ch_up": "page_up", "ch_down": "page_down", "ff": "later", "rw": "earlier",
                 "skip_fwd": "later", "skip_back": "earlier", "blue": "now"}
        if key in moves:
            if not cursor.move(moves[key]):
                return None
            self.notice = ""
            return "draw" if self.guide.covers(*cursor.needs()) else "guide_load"
        if key in ("ok", "info", "record", "green"):
            item = self.guide_programme()
            if item is None:
                return None
            self.open_information(item, record=key in ("record", "green"))
            return "draw"
        if key == "play":
            channel = cursor.channel
            index = self.live_channel(channel.name) if channel else None
            if index is None or not self.live_tv:
                self.notice = "This channel is not in the live channel list"
                return "draw"
            self.cursor, self.channel, self.watching = None, index, True
            self.tab = MAIN.index("Live TV")
            self.osd, self.osd_until = True, 0.0
            return "tune"
        if key in ("back", "exit"):
            self.cursor = None
            return "draw"
        if key == "home":
            self.cursor, self.tab = None, 0
            return "draw"
        if key.isdigit():
            return None
        return self.unused(key)

    def channel_programme(self, channel):
        """The information item for what a live channel is showing now."""
        if channel is None:
            return None
        guide_channel = self.guide.channel_named(channel.name)
        if guide_channel is None:
            return None
        now = time.time()
        event, _ = self.guide.now_next(guide_channel.uuid, now)
        name = f"{guide_channel.label}  {guide_channel.name}".strip()
        if event is None:
            return Programme(f"{channel.name}", f"On now  ·  {name}", "No guide information yet",
                             None, "", guide_channel.uuid, guide_channel.name)
        return Programme(event.title, f"{slot_text(event.start, event.stop)}  ·  {name}",
                         " — ".join(v for v in (event.subtitle, event.summary) if v),
                         event.event_id, "", guide_channel.uuid, guide_channel.name,
                         event.start, event.stop, event.state, event.dvr_uuid)

    def finish(self, message="", *, error=False):
        self.playing = False
        self.error = message if error else ""
        self.notice = "" if error else message


# ---------------------------------------------------------------------------------------
# Drawing: fetch-surface commands (surface.c). Text is measured with the same atlas.
class Frame:
    def __init__(self, background=None):
        self.commands = []
        if background is None:
            self.gradient(0, 0, WIDTH, HEIGHT, BG_TOP, BG_BOTTOM)
        else:
            self.commands.append(("C", 0, 0, WIDTH, HEIGHT, background))

    def rect(self, x, y, width, height, color):
        if width > 0 and height > 0:
            self.commands.append(("R", x, y, width, height, color))

    def round(self, x, y, width, height, radius, color):
        if width > 0 and height > 0:
            self.commands.append(("O", x, y, width, height, radius, color))

    def gradient(self, x, y, width, height, top, bottom):
        if width > 0 and height > 0:
            self.commands.append(("G", x, y, width, height, top, bottom))

    def hgradient(self, x, y, width, height, left, right):
        if width > 0 and height > 0:
            self.commands.append(("H", x, y, width, height, left, right))

    def clip(self, x=None, y=0, width=0, height=0):
        self.commands.append(("K",) if x is None else ("K", x, y, width, height))

    def text(self, x, y, text, font=BODY, color=TEXT, *, width=None, align="left"):
        """Draw one line; `width` cuts it with an ellipsis. Returns the drawn width."""
        line = ellipsize(text, font, width) if width is not None else clean(text, font)
        if not line:
            return 0
        drawn = text_width(line, font)
        if align == "right":
            x -= drawn
        elif align == "center":
            x -= drawn // 2
        self.commands.append(("T", x, y, font, color, line))
        return drawn

    def texts(self):
        """Every drawn string (tests and previews)."""
        return [command[5] for command in self.commands if command[0] == "T"]

    def encode(self):
        lines = []
        for command in self.commands:
            kind = command[0]
            if kind in ("R", "C"):
                lines.append("%s %d %d %d %d %08x" % command)
            elif kind == "O":
                lines.append("O %d %d %d %d %d %08x" % command[1:])
            elif kind in ("G", "H"):
                lines.append("%s %d %d %d %d %08x %08x" % command)
            elif kind == "K":
                lines.append("K" if len(command) == 1 else "K %d %d %d %d" % command[1:])
            else:
                _, x, y, font, color, line = command
                lines.append("T %d %d %d %08x %s" % (x, y, font, color, line.encode()[:900].decode(errors="ignore")))
        return ("\n".join(lines) + "\nP\n").encode()


def duration_text(milliseconds):
    seconds = max(0, int(milliseconds)) // 1000
    if seconds >= 3600:
        return f"{seconds // 3600}:{seconds // 60 % 60:02d}:{seconds % 60:02d}"
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


def minutes_text(milliseconds):
    minutes = max(0, int(milliseconds)) // 60000
    if minutes < 60:
        return f"{minutes} min"
    return f"{minutes // 60} h" + (f" {minutes % 60} min" if minutes % 60 else "")


def progress(frame, x, y, width, fraction, *, color=ACCENT, track=0x40ffffff, height=4):
    frame.round(x, y, width, height, height // 2, track)
    filled = int(width * max(0.0, min(1.0, fraction)))
    if filled >= height:
        frame.round(x, y, filled, height, height // 2, color)


def rec_dot(frame, x, y, size=12, color=REC):
    frame.round(x, y, size, size, size // 2, color)


def badge(frame, x, y, text, *, color=REC, text_color=TEXT, font=CAPTION):
    """A small pill; returns its width."""
    width = text_width(clean(text, font), font) + 16
    frame.round(x, y, width, 22, 11, color)
    frame.text(x + 8, y + 2, text, font, text_color)
    return width


# -- shared chrome ------------------------------------------------------------------------
LEFT, RIGHT_EDGE = 64, WIDTH - 64
CONTENT_TOP = 112


def top_bar(frame, menu):
    frame.round(LEFT, 34, 14, 14, 7, ACCENT)
    frame.text(LEFT + 22, 26, "JoshBox", TITLE, TEXT)
    x = LEFT + 172
    focus_tabs = not menu.in_list
    for index, app in enumerate(APPS):
        label = TAB_LABELS.get(app.name, app.name)
        width = text_width(label, BODY_BOLD) + 32
        selected = index == menu.tab
        if selected and focus_tabs:
            frame.round(x, 26, width, 38, 19, FOCUS)
            frame.text(x + 16, 34, label, BODY_BOLD, FOCUS_TEXT)
        elif selected:
            frame.text(x + 16, 34, label, BODY_BOLD, TEXT)
            frame.round(x + 16, 66, width - 32, 3, 1, ACCENT)
        else:
            frame.text(x + 16, 34, label, BODY, MUTED)
        x += width + 4
    frame.text(RIGHT_EDGE, 33, clock_text(), BODY_BOLD, TEXT, align="right")


def hints(frame, menu, text):
    frame.text(LEFT, 680, text, SMALL, FAINT, width=RIGHT_EDGE - LEFT)


BUTTON_COLORS = {"Red": 0xffe5484d, "Green": 0xff30a46c, "Yellow": 0xffffc53d, "Blue": 0xff3e7bfa}


def legend(frame, items, y=672):
    """Remote buttons and what they do: [(button, action)], coloured buttons as dots."""
    x = LEFT
    for button, action in items:
        color = BUTTON_COLORS.get(button)
        if color is not None:
            frame.round(x, y + 5, 16, 16, 8, color)
            x += 24
        else:
            x += badge(frame, x, y, button, color=CARD_RAISED, font=SMALL_BOLD) + 8
        frame.text(x, y + 1, action, SMALL, MUTED)
        x += text_width(clean(action, SMALL), SMALL) + 28


HELP = {
    "recordings": ("Recordings help", "What the buttons do here", (
        ("OK", "Play, or pick Resume / Start over"),
        ("Red", "Delete the selected recording or folder (asks first)"),
        ("Yellow", "Remove it from Continue watching"),
        ("◀ ▶", "Page up and down the list"),
        ("Back", "Up a folder, then back to the tabs"),
        ("Playing", "Pause, Rewind, Fast forward, ◀ ▶ jump 30 s, Stop"),
    )),
}


def help_card(frame, name):
    """A named help card, or (title, subtitle, rows, footer) from a step-by-step test."""
    title, subtitle, rows, *rest = HELP[name] if isinstance(name, str) else name
    footer = rest[0] if rest else "Any button closes this"
    frame.rect(0, 0, WIDTH, HEIGHT, SCRIM)
    width, height = (1100 if any(b in ("#", "-") for b, _ in rows) else 820), 150 + 44 * len(rows)
    x, y = (WIDTH - width) // 2, (HEIGHT - height) // 2
    frame.round(x, y, width, height, 20, CARD_RAISED)
    frame.text(x + 36, y + 28, title, TITLE, TEXT)
    frame.text(x + 36, y + 66, subtitle, SMALL, MUTED)
    at = y + 106
    for button, action in rows:
        color = BUTTON_COLORS.get(button)
        if button in ("#", "-"):  # What's new: a heading, or a full-width line
            frame.text(x + 36, at, action, BODY_BOLD if button == "#" else BODY,
                       TEXT if button == "#" else MUTED, width=width - 72)
            at += 44 if button == "-" else 40
            continue
        if color is not None:
            frame.round(x + 36, at + 4, 18, 18, 9, color)
            frame.text(x + 62, at, button, BODY_BOLD, TEXT)
        else:
            frame.text(x + 36, at, button, BODY_BOLD, TEXT)
        frame.text(x + 190, at, action, BODY, TEXT, width=width - 226)
        at += 44
    if footer:
        frame.text(x + 36, y + height - 40, footer, SMALL, FAINT)


TOAST_COLORS = {"info": ACCENT, "error": REC, "ok": OK_GREEN}


def toast_layer(frame, menu):
    """Newest at the bottom right, older ones above it; translucent so video shows through."""
    y = 640
    for text, kind, _ in reversed(menu.toasts):
        width = min(620, text_width(clean(text, BODY), BODY) + 64)
        x = RIGHT_EDGE - width
        y -= 54
        frame.round(x, y, width, 46, 14, 0xd8141c30)
        frame.round(x + 10, y + 15, 6, 16, 3, TOAST_COLORS.get(kind, ACCENT))
        frame.text(x + 32, y + 12, text, BODY, TEXT, width=width - 48)
        y -= 6


def dialog(frame, title, subtitle, body_lines, options, choice, footer, *, accent=ACCENT):
    """A centred card with a title, text and a vertical list of choices."""
    frame.rect(0, 0, WIDTH, HEIGHT, SCRIM)
    width = 720
    height = 118 + 30 * len(body_lines) + 58 * len(options) + (40 if footer else 0)
    x, y = (WIDTH - width) // 2, max(40, (HEIGHT - height) // 2)
    frame.round(x, y, width, height, 20, CARD_RAISED)
    frame.text(x + 36, y + 28, title, TITLE, TEXT, width=width - 72)
    frame.text(x + 36, y + 66, subtitle, SMALL, MUTED, width=width - 72)
    at = y + 104
    for line in body_lines:
        frame.text(x + 36, at, line, BODY, TEXT, width=width - 72)
        at += 30
    at += 8 if body_lines else 0
    for index, label in enumerate(options):
        selected = index == choice
        frame.round(x + 28, at, width - 56, 48, 12, FOCUS if selected else CARD)
        frame.text(x + 48, at + 12, label, BODY_BOLD if selected else BODY,
                   FOCUS_TEXT if selected else TEXT, width=width - 96)
        at += 58
    if footer:
        frame.text(x + 36, at + 6, footer, SMALL, MUTED, width=width - 72)


def list_rows(frame, count, selected, top_y, row_height, draw_row, *, page=PAGE_SIZE):
    """Paged list with a scroll indicator; draw_row(frame, index, y, selected)."""
    if selected is not None and selected < 0:
        selected = None  # an unfocused list: first page, nothing highlighted
    first = (selected // page) * page if selected is not None else 0
    for index in range(first, min(count, first + page)):
        draw_row(frame, index, top_y + (index - first) * row_height, index == selected)
    if count > page:
        track = page * row_height - 8
        frame.round(RIGHT_EDGE + 16, top_y, 4, track, 2, LINE)
        size = max(24, track * page // count)
        offset = (track - size) * first // max(1, count - page) if count > page else 0
        frame.round(RIGHT_EDGE + 16, top_y + offset, 4, size, 2, MUTED)


def row_card(frame, y, height, selected, *, x=LEFT, width=RIGHT_EDGE - LEFT):
    frame.round(x, y, width, height - 8, 14, FOCUS if selected else CARD)
    return (FOCUS_TEXT, 0xff4a5568) if selected else (TEXT, MUTED)


# -- overlays on video --------------------------------------------------------------------
def osd_panel(frame):
    frame.gradient(0, 440, WIDTH, 280, 0x00060a12, 0xe0060a12)


def live_banner(menu):
    frame = Frame(0)
    live = menu.live or {"state": "tuning"}
    state = live.get("state")
    if menu.digits:
        digits_box(frame, menu.digits)
    if not menu.osd and state == "playing":
        return frame
    channel = menu.current_channel
    osd_panel(frame)
    x, y = LEFT, 548
    number = str(getattr(channel, "lcn", "") or "") if channel else ""
    if number:
        frame.round(x, y + 4, 72, 52, 12, ACCENT)
        frame.text(x + 36, y + 12, number, TITLE, FOCUS_TEXT, align="center")
        x += 88
    name = getattr(channel, "name", None) or (channel.title if channel else "Live TV")
    frame.text(x, y, name, HEADING, TEXT, width=640)
    frame.text(RIGHT_EDGE, y + 6, clock_text(), TITLE, TEXT, align="right")
    item = menu.channel_programme(channel) if channel else None
    guide_now = None
    if item is not None and item.stop:
        guide_now = item
    if state == "tuning":
        line, second = "Tuning…", ""
    elif state != "playing":
        line, second = live.get("error") or "No signal", "Back returns to the channel list"
    elif guide_now is not None:
        line = f"Now  {guide_now.title}"
        _, following = menu.guide.now_next(guide_now.channel_uuid)
        second = (f"Next  {short_time(following.start)}  {following.title}" if following else "")
    else:
        left = live.get("left")
        line = ("Now  " + live["now"] + (f"   {left} min left" if left is not None else "")
                if live.get("now") else "No guide information yet")
        second = "Next  " + live["next"] if live.get("next") else ""
    if guide_now is not None and state == "playing":
        frame.text(x, y + 50, line, BODY_BOLD, TEXT, width=560)
        span = guide_now.stop - guide_now.start
        done = (time.time() - guide_now.start) / span if span > 0 else 0
        frame.text(x + 580, y + 52, f"{short_time(guide_now.start)} – {short_time(guide_now.stop)}",
                   SMALL, MUTED)
        progress(frame, x + 580, y + 80, RIGHT_EDGE - x - 580, done)
        if guide_now.dvr_state == "recording":
            badge(frame, RIGHT_EDGE - 54, y + 50, "REC")
    else:
        frame.text(x, y + 50, line, BODY_BOLD, TEXT, width=RIGHT_EDGE - x)
    frame.text(x, y + 84, second, SMALL, MUTED, width=RIGHT_EDGE - x - 300)
    frame.text(RIGHT_EDGE, y + 112, "▲▼ channel  ·  OK details  ·  Record  ·  Pause  ·  Search guide", CAPTION,
               FAINT, align="right")
    return frame


def digits_box(frame, digits):
    frame.round(RIGHT_EDGE - 240, 40, 240, 124, 20, CARD_RAISED)
    frame.text(RIGHT_EDGE - 120, 50, digits + "–" * (3 - len(digits)), DIGITS, TEXT, align="center")


def learning_screen(menu):
    learning = menu.learning
    frame = Frame()
    frame.text(LEFT, 48, "Learn remote buttons", HEADING, TEXT)
    frame.text(LEFT, 98, f"{len(learning.learned)} buttons learned so far", SMALL, MUTED)
    frame.round(LEFT, 150, RIGHT_EDGE - LEFT, 300, 24, CARD)
    current = learning.current
    if current is not None:
        frame.text(LEFT + 48, 186, f"Button {learning.step + 1} of {len(LEARNABLE)}", SMALL, MUTED)
        frame.text(LEFT + 48, 230, "Press", TITLE, MUTED)
        frame.text(LEFT + 48, 272, current[1], DISPLAY, TEXT, width=RIGHT_EDGE - LEFT - 96)
        progress(frame, LEFT + 48, 400, RIGHT_EDGE - LEFT - 96, learning.step / len(LEARNABLE))
    else:
        frame.text(LEFT + 48, 260, "All buttons done", DISPLAY, TEXT)
    frame.text(LEFT, 480, learning.message, BODY, TEXT, width=RIGHT_EDGE - LEFT)
    frame.text(LEFT, 620, "Not on your remote?  Right skips  ·  Left goes back  ·  Back saves and finishes",
               SMALL, FAINT)
    return frame


def scan_text(scan):
    if not scan:
        return ""
    if scan.get("finished"):
        return f"Scan finished  ·  {scan.get('locked', 0)} frequencies  ·  {scan.get('found', 0)} channels"
    return (f"Scanning {scan.get('label', '')}  ·  {scan.get('done', 0)} of {scan.get('total', 0)}"
            f"  ·  found {scan.get('found', 0)}")


def playback_osd(menu, status):
    recording = menu.recordings[menu.recording]
    frame = Frame(0)
    if not menu.osd:
        return frame
    osd_panel(frame)
    loading = not status or not status.bytes_read
    mode = "Loading" if loading else ("Paused" if status.paused else
                                      f"{status.rate // 1000}×" if status.rate > 1000 else
                                      f"Rewind {abs(status.rate) // 1000}×" if status.rate < 0 else "Playing")
    frame.text(LEFT, 560, recording.title, HEADING, TEXT, width=860)
    meta = "  ·  ".join(v for v in (getattr(recording, "channel", ""),
                                  getattr(recording, "recorded_at", "")) if v)
    frame.text(LEFT, 606, meta, SMALL, MUTED, width=860)
    if getattr(recording, "growing", False):
        badge(frame, RIGHT_EDGE - 54, 568, "REC")
    frame.text(RIGHT_EDGE - (70 if getattr(recording, "growing", False) else 0), 566, mode,
               BODY_BOLD, ACCENT if not loading else MUTED, align="right")
    if status and status.bytes_read:
        position = status.pos
        total = recording.duration_ms
        if getattr(recording, "growing", False) and recording.started_at:
            total = max(position, int((time.time() - recording.started_at) * 1000))
        frame.text(LEFT, 646, duration_text(position), SMALL_BOLD, TEXT)
        if total:
            frame.text(RIGHT_EDGE, 646, duration_text(total), SMALL, MUTED, align="right")
            progress(frame, LEFT + 90, 655, RIGHT_EDGE - LEFT - 180, position / total, height=6)
    return frame


def timeshift_osd(menu, status):
    frame = Frame(0)
    paused = status is not None and status.paused
    if not (menu.osd or paused):
        return frame
    osd_panel(frame)
    channel = menu.current_channel
    name = getattr(channel, "name", None) or (channel.title if channel else "Live TV")
    state = "Paused" if paused else (f"{status.rate // 1000}×" if status and status.rate > 1000 else
                                    f"Rewind {abs(status.rate) // 1000}×" if status and status.rate < 0
                                    else "Playing")
    frame.text(LEFT, 560, name, HEADING, TEXT, width=700)
    frame.text(RIGHT_EDGE, 566, state, BODY_BOLD, ACCENT, align="right")
    behind = f"{duration_text(menu.behind_ms)} behind live" if menu.behind_ms >= 1000 else "Live"
    frame.text(LEFT, 610, behind, BODY, MUTED)
    frame.text(RIGHT_EDGE, 646, "Pause  ·  Rewind  ·  Fast forward  ·  ◀ ▶ 30 s  ·  Back live", CAPTION, FAINT,
               align="right")
    return frame


# -- pages --------------------------------------------------------------------------------
def home_page(frame, menu, system):
    now = time.time()
    hour = datetime.fromtimestamp(now).hour
    greeting = "Good morning" if hour < 12 else "Good afternoon" if hour < 18 else "Good evening"
    frame.text(LEFT, 128, greeting, DISPLAY, TEXT)
    today = datetime.fromtimestamp(now)
    frame.text(LEFT, 190, f"{today:%A} {today.day} {today:%B}", TITLE, MUTED)
    cards = list(menu.home_lines()) or [("Live TV", f"{len(menu.channels)} channels", "")]
    width = (RIGHT_EDGE - LEFT - 24 * (len(cards) - 1)) // max(1, len(cards))
    for index, (heading, value, detail) in enumerate(cards[:4]):
        x = LEFT + index * (width + 24)
        frame.round(x, 268, width, 190, 20, CARD)
        frame.text(x + 28, 292, heading, SMALL_BOLD, MUTED, width=width - 56)
        for line_index, line in enumerate(wrap(value, TITLE, width - 56, 2)):
            frame.text(x + 28, 326 + line_index * 34, line, TITLE, TEXT)
        frame.text(x + 28, 412, detail, SMALL, MUTED, width=width - 56)
    frame.text(LEFT, 500, "Shortcuts", SMALL_BOLD, MUTED)
    tips = (("Search", "TV guide"), ("Apps", "Your recordings"), ("Menu", "This screen"),
            ("Record", "Record what you are watching"))
    x = LEFT
    for key, label in tips:
        w = badge(frame, x, 534, key, color=CARD_RAISED, font=SMALL_BOLD)
        frame.text(x + w + 10, 534, label, SMALL, MUTED)
        x += w + text_width(label, SMALL) + 44


def channel_row_texts(menu, channel, now):
    item = menu.guide.channel_named(channel.name)
    if item is None:
        return None, None
    return menu.guide.now_next(item.uuid, now)


def live_page(frame, menu):
    focused = menu.channel is not None
    count = len(menu.channels) + 1
    selected = menu.channel if focused else None
    now = time.time()
    frame.text(LEFT, CONTENT_TOP, "Channels", HEADING, TEXT)
    frame.text(RIGHT_EDGE, CONTENT_TOP + 12, scan_text(menu.scan) if menu.scanning else menu.tuner_text,
               SMALL, MUTED, align="right", width=560)

    def draw(frame, index, y, chosen):
        text, muted = row_card(frame, y, 66, chosen)
        if index == 0:
            frame.text(LEFT + 28, y + 17, scan_text(menu.scan) if menu.scanning else "Scan for channels",
                       BODY_BOLD, text)
            frame.text(RIGHT_EDGE - 24, y + 19, "Searches every Australian channel, about 2 minutes",
                       SMALL, muted, align="right")
            return
        channel = menu.channels[index - 1]
        frame.text(LEFT + 64, y + 17, str(channel.lcn or ""), TITLE, ACCENT if not chosen else text,
                   align="right")
        frame.text(LEFT + 84, y + 18, channel.name, BODY_BOLD, text, width=250)
        current, following = channel_row_texts(menu, channel, now)
        if channel.radio:
            frame.text(LEFT + 360, y + 19, "Radio", SMALL, muted)
        elif current is not None:
            frame.text(LEFT + 360, y + 9, current.title, BODY_BOLD if chosen else BODY, text, width=420)
            span = current.stop - current.start
            progress(frame, LEFT + 360, y + 42, 200, (now - current.start) / span if span else 0,
                     track=0x30808080)
            frame.text(LEFT + 572, y + 35, f"{max(0, int(current.stop - now) // 60)} min left",
                       CAPTION, muted)
            if current.state == "recording":
                rec_dot(frame, LEFT + 790, y + 25)
        else:
            frame.text(LEFT + 360, y + 19, "No guide information", SMALL, muted)
        if following is not None and not channel.radio:
            frame.text(LEFT + 820, y + 10, short_time(following.start), CAPTION, muted)
            frame.text(LEFT + 820, y + 30, following.title, SMALL, muted, width=RIGHT_EDGE - LEFT - 850)

    if not menu.live_tv:
        frame.text(LEFT, 200, menu.service_status.get("Live TV") or APPS[1].detail, BODY, MUTED)
        return
    if not menu.channels and not focused:
        frame.round(LEFT, 180, RIGHT_EDGE - LEFT, 160, 20, CARD)
        frame.text(LEFT + 36, 214, "No channels yet", TITLE, TEXT)
        frame.text(LEFT + 36, 258, "Press OK, then choose Scan for channels", BODY, MUTED)
        return
    list_rows(frame, count, selected if selected is not None else -1, 172, 70, draw)


GRID_LEFT = LEFT + 184
GRID_RIGHT = RIGHT_EDGE
GRID_TOP = 120
GRID_ROW = 44
CELL, CELL_PAST, CELL_EMPTY = 0xff1c2639, 0xff151d2c, 0xff111826
SELECT_LEFT, SELECT_RIGHT = 0xffe8590c, 0xfff7b733


def guide_page(frame, menu):
    """Phoenix-style grid: channels down the left, half hours across, details below."""
    guide = menu.guide
    focused = menu.cursor is not None
    cursor = menu.cursor or GuideCursor(guide)
    now = time.time()
    if not guide.channels:
        frame.text(LEFT, CONTENT_TOP, "TV Guide", HEADING, TEXT)
        frame.round(LEFT, 180, RIGHT_EDGE - LEFT, 160, 20, CARD)
        frame.text(LEFT + 36, 214, menu.service_status.get("TV Guide") or "Loading the guide…", TITLE, TEXT)
        frame.text(LEFT + 36, 258, menu.service_status.get("Guide source", ""), BODY, MUTED,
                   width=RIGHT_EDGE - LEFT - 72)
        return
    start = cursor.start
    end = start + WINDOW
    scale = (GRID_RIGHT - GRID_LEFT) / WINDOW
    # Ruler: the day, then a label and a divider per half hour.
    frame.text(LEFT, GRID_TOP - 34, day_text(start, now), BODY_BOLD, TEXT)
    for column in range(WINDOW // SLOT):
        x = GRID_LEFT + int(column * SLOT * scale)
        frame.rect(x, GRID_TOP - 36, 1, 30, LINE)
        frame.text(x + 12, GRID_TOP - 34, short_time(start + column * SLOT), BODY, MUTED)
    channels = guide.channels
    top = cursor.top
    selected_event = cursor.event if focused else None
    for row in range(top, min(len(channels), top + GUIDE_ROWS)):
        channel = channels[row]
        y = GRID_TOP + (row - top) * GRID_ROW
        height = GRID_ROW - 4
        row_selected = focused and row == cursor.row
        frame.rect(LEFT, y, GRID_LEFT - LEFT - 8, height, CARD_RAISED if row_selected else CARD)
        if row_selected:
            frame.rect(LEFT, y, 4, height, ACCENT)
        frame.text(LEFT + 14, y + 9, channel.label, BODY_BOLD, TEXT)
        frame.text(LEFT + 66, y + 11, channel.name, SMALL, TEXT if row_selected else MUTED,
                   width=GRID_LEFT - LEFT - 82)
        events = [e for e in guide.events.get(channel.uuid, ()) if e.stop > start and e.start < end]
        if not events:
            frame.rect(GRID_LEFT, y, GRID_RIGHT - GRID_LEFT, height, CELL_EMPTY)
            frame.text(GRID_LEFT + 14, y + 10, "No information", BODY, FAINT)
        edge = start
        for event in events + [None]:
            # Gaps between programmes are "No information" cells (selectable).
            gap_stop = event.start if event else end
            if gap_stop - edge >= 60 and events:
                x0 = GRID_LEFT + int((max(edge, start) - start) * scale)
                x1 = GRID_LEFT + int((min(gap_stop, end) - start) * scale)
                gap_chosen = row_selected and selected_event is None and edge <= cursor.time < gap_stop
                if gap_chosen:
                    frame.hgradient(x0, y, x1 - x0 - 4, height, SELECT_LEFT, SELECT_RIGHT)
                else:
                    frame.rect(x0, y, x1 - x0 - 4, height, CELL_EMPTY)
                if x1 - x0 > 120:
                    frame.text(x0 + 14, y + 10, "No information", BODY, TEXT if gap_chosen else FAINT,
                               width=x1 - x0 - 28)
            if event is None:
                break
            edge = event.stop
            x0 = GRID_LEFT + int((max(event.start, start) - start) * scale)
            x1 = GRID_LEFT + int((min(event.stop, end) - start) * scale)
            chosen = event == selected_event
            if chosen:
                frame.hgradient(x0, y, max(4, x1 - x0 - 4), height, SELECT_LEFT, SELECT_RIGHT)
            else:
                frame.rect(x0, y, max(4, x1 - x0 - 4), height, CELL_PAST if event.stop <= now else CELL)
            color = TEXT if chosen else (FAINT if event.stop <= now else TEXT)
            room = x1 - x0 - 28
            label_x = x0 + 14
            if event.start < start and room > 30:
                frame.text(label_x, y + 10, "‹", BODY, MUTED if not chosen else TEXT)
                label_x += 16
                room -= 16
            if event.stop > end and room > 30:
                frame.text(x1 - 18, y + 10, "›", BODY, MUTED if not chosen else TEXT)
                room -= 18
            if event.state in ("scheduled", "recording") and room > 30:
                rec_dot(frame, x1 - (36 if event.stop > end else 20), y + 15, 10)
                room -= 20
            if room > 12:
                frame.text(label_x, y + 9, event.title, BODY_BOLD if chosen else BODY, color, width=room)
    rows_shown = min(len(channels) - top, GUIDE_ROWS)
    bottom = GRID_TOP + rows_shown * GRID_ROW - 4
    if start <= now < end:
        x = GRID_LEFT + int((now - start) * scale)
        frame.rect(x - 1, GRID_TOP - 6, 2, bottom - GRID_TOP + 6, TEXT)
        frame.text(x, GRID_TOP - 16, "▼", CAPTION, TEXT, align="center")
    if len(channels) > GUIDE_ROWS:
        track = GUIDE_ROWS * GRID_ROW - 4
        size = max(24, track * GUIDE_ROWS // len(channels))
        offset = (track - size) * top // max(1, len(channels) - GUIDE_ROWS)
        frame.round(RIGHT_EDGE + 16, GRID_TOP, 4, track, 2, LINE)
        frame.round(RIGHT_EDGE + 16, GRID_TOP + offset, 4, size, 2, MUTED)
    frame.text(RIGHT_EDGE, GRID_TOP + GUIDE_ROWS * GRID_ROW + 2, clock_text(now), SMALL_BOLD, TEXT,
               align="right")
    # Details of the selection.
    panel_y, panel_h = 518, 150
    frame.rect(LEFT, panel_y, 290, panel_h, CARD_RAISED)
    frame.rect(LEFT + 290, panel_y, RIGHT_EDGE - LEFT - 290, panel_h, CARD)
    channel = cursor.channel if focused else None
    item = menu.guide_programme() if focused else None
    if channel is not None:
        frame.text(LEFT + 145, panel_y + 26, channel.label or "–", DISPLAY, MUTED, align="center")
        frame.text(LEFT + 145, panel_y + 96, channel.name, BODY, MUTED, align="center", width=260)
    else:
        frame.text(LEFT + 145, panel_y + 50, "Guide", TITLE, MUTED, align="center")
    x = LEFT + 324
    room = RIGHT_EDGE - x - 32
    if not any(guide.events.values()):
        # Channels but no programmes yet: say why instead of a grid of "No information".
        frame.text(x, panel_y + 28, "Waiting for guide information", TITLE, TEXT, width=room)
        source = menu.service_status.get("Guide source", "")
        frame.text(x, panel_y + 74, source or "The internet guide downloads a minute or two after start-up",
                   SMALL, MUTED, width=room)
        frame.text(x, panel_y + 100, menu.service_status.get("TV Guide", "")
                   or "Choose a region in Settings › Advanced › TV guide region if none is set", SMALL, MUTED,
                   width=room)
        return
    if item is None:
        frame.text(x, panel_y + 28, "Press OK to browse the guide", TITLE, TEXT, width=room)
        frame.text(x, panel_y + 74, menu.service_status.get("Guide source", ""), SMALL, MUTED, width=room)
        return
    drawn = frame.text(x, panel_y + 22, item.title, TITLE, TEXT, width=room - 200)
    tag = ("REC" if item.dvr_state == "recording" else "SET TO RECORD" if item.dvr_state == "scheduled"
           else "ON NOW" if item.start <= now < item.stop else "")
    if tag:
        badge(frame, x + drawn + 14, panel_y + 28, tag,
              color=REC if item.dvr_state else LINE, font=SMALL_BOLD)
    lines = wrap(item.description, SMALL, room, 2) if item.description else []
    for index, line in enumerate(lines):
        frame.text(x, panel_y + 66 + index * 22, line, SMALL, MUTED)
    span = f"{short_time(item.start)} – {short_time(item.stop)}"
    used = frame.text(x, panel_y + 116, span, SMALL_BOLD, TEXT)
    minutes = int(item.stop - item.start) // 60
    extra = f"{day_text(item.start, now)}  ·  {minutes} min"
    if item.start <= now < item.stop:
        extra += f", {int(item.stop - now) // 60} min left"
    extra += f"  ·  {channel.label}  {channel.name}".rstrip()
    frame.text(x + used + 12, panel_y + 116, extra, SMALL, MUTED, width=room - used - 12)


def recordings_page(frame, menu):
    if menu.recording is not None:
        path = " / ".join(["Recordings"] + [rows[row].title for rows, row in menu.stack])
        frame.text(LEFT, CONTENT_TOP, path if menu.stack else "Recordings", HEADING, TEXT,
                   width=RIGHT_EDGE - LEFT)

        def draw(frame, index, y, chosen):
            entry = menu.recordings[index]
            text, muted = row_card(frame, y, 74, chosen)
            if isinstance(entry, Folder):
                live = entry.title == RECORDING_NOW
                if live:
                    rec_dot(frame, LEFT + 28, y + 27, 14)
                frame.text(LEFT + (54 if live else 28), y + 12, entry.title, BODY_BOLD, text,
                           width=RIGHT_EDGE - LEFT - 200)
                frame.text(LEFT + (54 if live else 28), y + 38,
                           "Folder" if not live and entry.title != CONTINUE else
                           ("In progress" if live else "Pick up where you left off"), SMALL, muted)
                count = str(len(entry.items))
                w = text_width(count, SMALL_BOLD) + 20
                frame.round(RIGHT_EDGE - 28 - w, y + 22, w, 26, 13, LINE if not chosen else 0xffd5dbe6)
                frame.text(RIGHT_EDGE - 28 - w // 2, y + 25, count, SMALL_BOLD, text, align="center")
                return
            growing = getattr(entry, "growing", False)
            x = LEFT + 28
            if growing:
                rec_dot(frame, x, y + 27, 14)
                x += 26
            frame.text(x, y + 12, entry.title, BODY_BOLD, text, width=RIGHT_EDGE - x - 160)
            meta = "  ·  ".join(v for v in (entry.channel, entry.recorded_at) if v)
            frame.text(x, y + 39, meta or ("Recording now" if growing else ""), SMALL, muted,
                       width=RIGHT_EDGE - x - 200)
            if entry.duration_ms:
                frame.text(RIGHT_EDGE - 28, y + 14, minutes_text(entry.duration_ms), SMALL_BOLD, muted,
                           align="right")
                resume = menu.resume_lookup(entry)
                if resume:
                    progress(frame, RIGHT_EDGE - 148, y + 46, 120, resume / entry.duration_ms,
                             track=0x40808080)

        list_rows(frame, len(menu.recordings), menu.recording, 172, 80, draw)
        selected = menu.recordings[menu.recording]
        if isinstance(selected, Folder):
            count = len(selected.items)
            hint = f"{count} recording{'s' if count != 1 else ''}  ·  OK open  ·  Back return"
            hints(frame, menu, hint)
        else:
            items = [("OK", "Play")] + ([("Red", "Delete")] if menu.can_delete(selected) else [])
            if menu.resume_lookup(selected):
                items.append(("Yellow", "Remove from Continue watching"))
            legend(frame, items + [("Info", "Help"), ("Back", "Return")])
        return True
    if menu.programme is not None:
        entries = menu.programmes[menu.programme_panel]
        frame.text(LEFT, CONTENT_TOP, "Scheduled" if menu.programme_panel == "DVR Jobs" else "Recording rules",
                   HEADING, TEXT)

        def draw(frame, index, y, chosen):
            entry = entries[index]
            text, muted = row_card(frame, y, 74, chosen)
            frame.text(LEFT + 28, y + 12, entry.title, BODY_BOLD, text, width=RIGHT_EDGE - LEFT - 56)
            frame.text(LEFT + 28, y + 39, entry.detail, SMALL, muted, width=RIGHT_EDGE - LEFT - 56)

        list_rows(frame, len(entries), menu.programme, 172, 80, draw)
        return False
    frame.text(LEFT, CONTENT_TOP, "Recordings", HEADING, TEXT)
    labels = [("Library", f"{len(menu.library)} recordings" if menu.library else "Nothing recorded yet"),
              ("Scheduled", scheduled_summary(menu.programmes.get("DVR Jobs", ()))),
              ("Recording rules", f"{len(menu.programmes.get('Rules', ()))} series rules")][:menu.recordings_choices]
    width = (RIGHT_EDGE - LEFT - 24 * (len(labels) - 1)) // len(labels)
    for index, (label, detail) in enumerate(labels):
        x = LEFT + index * (width + 24)
        chosen = menu.recordings_choice == index and menu.recordings_choices > 1
        frame.round(x, 180, width, 150, 20, CARD_RAISED if chosen else CARD)
        if chosen:
            frame.round(x, 180, width, 4, 2, ACCENT)
        frame.text(x + 28, 206, label, TITLE, TEXT, width=width - 56)
        frame.text(x + 28, 250, detail, BODY, MUTED, width=width - 56)
    return False


def scheduled_summary(jobs):
    """Recordings › Scheduled card: the count, and how many were missed (issue #3)."""
    missed = sum(job.detail.startswith("Missed") for job in jobs)
    return f"{len(jobs)} upcoming and recent" + (f"  ·  {missed} missed" if missed else "")


def settings_page(frame, menu):
    frame.text(LEFT, CONTENT_TOP, "Settings › Advanced" if menu.in_advanced else "Settings", HEADING, TEXT)
    rows = list(menu.settings_rows())

    def draw(frame, index, y, chosen):
        label, value = rows[index]
        text, muted = row_card(frame, y, 66, chosen)
        frame.text(LEFT + 28, y + 17, label, BODY_BOLD, text, width=560)
        frame.text(RIGHT_EDGE - 28, y + 19, value, BODY, muted, width=520, align="right")

    list_rows(frame, len(rows), menu.setting if menu.setting is not None else -1, 172, 70, draw)


def system_page(frame, system):
    frame.text(LEFT, CONTENT_TOP, "System", HEADING, TEXT)
    lines = list(system)
    half = (len(lines) + 1) // 2
    column = (RIGHT_EDGE - LEFT - 24) // 2
    for side, chunk in enumerate((lines[:half], lines[half:])):
        x = LEFT + side * (column + 24)
        if not chunk:
            continue
        frame.round(x, 172, column, 40 + 34 * len(chunk), 20, CARD)
        for index, line in enumerate(chunk):
            frame.text(x + 28, 192 + index * 34, line, SMALL, TEXT, width=column - 56)


def desktop(menu, system=(), status=None):
    frame = screen(menu, system, status)
    if menu.help and not (menu.playing or menu.watching or menu.standby):
        help_card(frame, menu.help)
    if menu.toasts and not menu.standby and menu.learning is None:
        toast_layer(frame, menu)
    return frame


def screen(menu, system=(), status=None):
    if menu.standby:
        return Frame(0xff000000)
    if menu.learning is not None:
        return learning_screen(menu)
    if menu.timeshifted:
        return timeshift_osd(menu, status)
    if menu.watching:
        frame = live_banner(menu)
        if menu.information:
            information_dialog(frame, menu)
        return frame
    if menu.playing:
        return playback_osd(menu, status)

    frame = Frame()
    top_bar(frame, menu)
    section = menu.section
    hint = "◀ ▶ sections  ·  OK open  ·  Back home"
    if menu.digits and menu.channel is not None and section == "Live TV":
        live_page(frame, menu)
        digits_box(frame, menu.digits)
    elif section == "Home":
        home_page(frame, menu, system)
    elif section == "Live TV":
        live_page(frame, menu)
        if menu.channel is not None:
            hint = "OK watch  ·  Info details  ·  Record  ·  123 then a number jumps"
    elif section == "TV Guide":
        guide_page(frame, menu)
        if menu.cursor is not None:
            hint = ("OK details  ·  Record  ·  Pause watch  ·  Rewind / Fast forward ±2 hours  ·  "
                    "Blue now")
    elif section == "Recordings":
        if recordings_page(frame, menu):
            hint = None
        else:
            hint = "OK open  ·  Info help: deleting and other buttons  ·  ◀ ▶ sections"
    elif section == "Settings":
        settings_page(frame, menu)
        if menu.in_advanced:
            hint = "OK change  ·  Back to Settings"
        elif menu.setting is not None:
            hint = "OK change  ·  Back return"
    elif section == "System":
        system_page(frame, system)
    if hint is not None:
        hints(frame, menu, hint)
    if menu.light_test:
        dialog(frame, "Front light test", "Watch the front of the box", [menu.light_test], [], 0,
               "OK or Back stops the test")
    if menu.error:
        dialog(frame, "JoshBox", "Notice", wrap(menu.error, BODY, 640, 3), ["OK"], 0, "")
    if menu.resume_prompt is not None:
        position, choice = menu.resume_prompt
        options = menu.prompt_options
        recording = menu.recordings[menu.recording]
        labels = {"resume": f"Resume from {duration_text(position)}", "start": "Play from the start",
                  "play": "Watch now" if getattr(recording, "growing", False) else "Play",
                  "forget": "Remove from Continue watching",
                  "delete": "Delete recording"}
        if menu.confirm_delete:
            warning = ("Deleting stops this recording. " if getattr(recording, "growing", False)
                       else "Original Fetch recording. " if STOCK_FILE.fullmatch(Path(recording.path).name)
                       else "")
            footer = warning + "This cannot be undone.   OK delete  ·  Back cancel"
        else:
            footer = "OK select  ·  Back cancel"
        subtitle = "  ·  ".join(v for v in (recording.channel, recording.recorded_at) if v)
        dialog(frame, recording.title, subtitle or "Recording", [], [labels[o] for o in options], choice,
               footer, accent=REC if menu.confirm_delete else ACCENT)
    if menu.folder_delete is not None:
        folder, rows = menu.folder_delete
        originals = sum(1 for r in rows if STOCK_FILE.fullmatch(Path(r.path).name))
        kept = len(folder.items) - len(rows)
        lines = [f"{len(rows)} recording{'s' if len(rows) != 1 else ''} will be deleted"
                 + (f", {originals} of them original Fetch recordings" if originals else "") + "."]
        if kept:
            lines.append(f"{kept} still recording or not deletable will be kept.")
        dialog(frame, f"Delete the folder {folder.title}?", "Recordings", lines, ["Delete folder"], 0,
               "This cannot be undone.   OK delete  ·  Back cancel", accent=REC)
    if menu.information:
        information_dialog(frame, menu)
    return frame


def information_dialog(frame, menu):
    item = menu.information
    if not item:
        return frame
    options = menu.info_options()
    body = wrap(item.description, BODY, 640, 3) if item.description else []
    if item.dvr_state == "recording":
        body = ["Recording now"] + body
    elif item.dvr_state == "scheduled":
        body = ["Set to record"] + body
    footer = ("This deletes the rule.   OK confirm  ·  Back cancel" if menu.confirm_schedule
              else "OK select  ·  Back close")
    dialog(frame, item.title, item.detail, body[:4], [label for _, label in options],
           min(menu.info_choice, len(options) - 1), footer)
    return frame
