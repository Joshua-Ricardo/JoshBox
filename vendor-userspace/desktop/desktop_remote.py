"""Fetch remote buttons: known IR words, a learned map and a log of unknown codes.

The ten buttons below were captured from the physical remote (docs/PHYSICAL_REMOTE.md,
docs/STANDALONE.md) and match phoenix-player's own table. The stock key map with the
other buttons lives on the box's internal storage, which JoshBox does not read, so the
rest are learned on the TV: Settings > Learn remote buttons. Results are kept on the stick:

* joshbox-state/remote-map.json      {"buttons": {"power": "xxxxxxxx", ...}}
* joshbox-state/remote-unknown.json  every code with no meaning yet, with a press count
"""
import json
import os
from pathlib import Path
import re
import time

KNOWN = {
    "up": "3dc24664", "down": "3bc44664", "left": "3ec14664", "right": "3cc34664",
    "ok": "c7384664", "back": "2ad54664", "play": "25da4664", "stop": "32cd4664",
    "ff": "33cc4664", "rw": "22dd4664",
}

# The owner's remote (2026-12-09 list), learned in this order. Labels are the buttons'
# own names ("Press the ... button"). Volume and mute drive the TV's sound bar, not the box.
# The 123 button switches the remote to a mode where it sends digits, Text, AV and TV off.
LEARNABLE = (
    ("power", "Power (the normal off button)"), ("ch_up", "Channel up"),
    ("ch_down", "Channel down"), ("menu", "Menu"), ("search", "Search (magnifier)"),
    ("apps", "Apps"), ("info", "Info"), ("exit", "Exit"), ("record", "Record"),
    ("red", "Red"), ("green", "Green"), ("yellow", "Yellow"), ("blue", "Blue"),
    *((str(n), f"Number {n} (press 123 first)") for n in (1, 2, 3, 4, 5, 6, 7, 8, 9, 0)),
    ("text", "Text (123 mode)"), ("av", "AV (123 mode)"), ("tv_off", "TV off (123 mode)"),
)
# What each physical button does: the name the menus act on.
ACTIONS = {"menu": "home", "search": "guide", "apps": "recordings", "av": "tv", "tv_off": "power"}
LABELS = {name: label.split(" (")[0] for name, label in LEARNABLE} | {
    "up": "Up", "down": "Down", "left": "Left", "right": "Right", "ok": "OK", "back": "Back",
    "play": "Pause", "stop": "Stop", "ff": "Fast forward", "rw": "Rewind",
    # Actions named after the button that does them.
    "home": "Menu", "guide": "Search", "recordings": "Apps", "tv": "AV"}
MAP_VERSION = 3  # remote-map.json written with this button list (3: channel up/down)
CODE = re.compile(r"[0-9a-f]{8}")
UNKNOWN_WRITE_SECONDS = 5


# Learned from the owner's Fetch remote on 2026-12-09: only buttons whose names matched the
# remote itself. A remote-map.json on the stick overrides any of these.
DEFAULT_LEARNED = {
    "0": "f40b4664", "1": "fd024664", "2": "fc034664", "3": "fb044664", "4": "fa054664",
    "5": "f9064664", "6": "f8074664", "7": "f7084664", "8": "f6094664", "9": "f50a4664",
    "blue": "37c84664", "exit": "1be44664", "green": "36c94664", "info": "2ed14664",
    "power": "a25d4664", "record": "2dd24664", "red": "31ce4664", "text": "19e64664",
    "yellow": "38c74664",
}


class Remote:
    def __init__(self, state_dir, clock=time.monotonic):
        self.state_dir = Path(state_dir) if state_dir is not None else None
        self.clock = clock
        self.version = None
        self.learned = self.load()
        self.unknown = self.load_unknown()
        self.unknown_written = 0.0
        self.unknown_dirty = False
        self.rebuild()

    def path(self, name):
        return None if self.state_dir is None else self.state_dir / name

    def load(self):
        try:
            data = json.loads(self.path("remote-map.json").read_text(encoding="utf-8"))
            buttons = data.get("buttons", {}) if isinstance(data, dict) else {}
            self.version = data.get("version") if isinstance(data, dict) else None
        except (AttributeError, OSError, ValueError):
            buttons = {}
        names = dict(LEARNABLE)
        learned = dict(DEFAULT_LEARNED)
        if not isinstance(buttons, dict):
            return learned
        chosen = {name: code for name, code in buttons.items()
                if name in names and isinstance(code, str) and CODE.fullmatch(code)
                and code not in KNOWN.values()}
        taken = set(chosen.values())
        learned = {name: code for name, code in learned.items() if code not in taken}
        learned.update(chosen)
        return learned

    def load_unknown(self):
        try:
            data = json.loads(self.path("remote-unknown.json").read_text(encoding="utf-8"))
        except (AttributeError, OSError, ValueError):
            return {}
        codes = data.get("codes", {}) if isinstance(data, dict) else {}
        return {code: value for code, value in codes.items()
                if CODE.fullmatch(code) and isinstance(value, dict)} if isinstance(codes, dict) else {}

    def rebuild(self):
        self.keys = {code: name for name, code in KNOWN.items()}
        self.keys.update({code: ACTIONS.get(name, name) for name, code in self.learned.items()})

    def needs_learning(self):
        """True until the remote is learned with the current button list."""
        return self.version != MAP_VERSION

    def name(self, code):
        """The button name for an IR word, or None (logged to remote-unknown.json)."""
        code = code.lower()
        name = self.keys.get(code)
        if name is None and CODE.fullmatch(code):
            entry = self.unknown.setdefault(code, {"count": 0})
            entry["count"] = int(entry.get("count", 0)) + 1
            entry["last"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            self.unknown_dirty = True
            self.flush_unknown()
        return name

    def flush_unknown(self, force=False):
        if not self.unknown_dirty or self.state_dir is None:
            return
        if not force and self.clock() - self.unknown_written < UNKNOWN_WRITE_SECONDS:
            return
        self.unknown_written, self.unknown_dirty = self.clock(), False
        write_json(self.path("remote-unknown.json"), {
            "note": "IR words the desktop received with no meaning yet (desktop_remote.py)",
            "codes": dict(sorted(self.unknown.items()))})

    def save(self, learned):
        self.learned = dict(learned)
        self.version = MAP_VERSION
        self.rebuild()
        for code in learned.values():
            self.unknown.pop(code, None)
        self.unknown_dirty = True
        if self.state_dir is not None:
            write_json(self.path("remote-map.json"), {
                "note": "Fetch remote buttons learned on the TV (Settings > Learn remote buttons)",
                "version": MAP_VERSION,
                "buttons": dict(sorted(self.learned.items())),
                "known": KNOWN})
            self.flush_unknown(force=True)

    def volume_keys(self):
        """PLAYER_VOLUME_KEYS for phoenix-player: "up,down,mute" IR words, or ''."""
        codes = [self.learned.get(name, "") for name in ("vol_up", "vol_down", "mute")]
        return ",".join(codes) if any(codes) else ""


class Learning:
    """Settings > Learn remote buttons: one button at a time.

    Any new code is stored for the button shown. Right skips a button the remote does not
    have, Left goes back one, Back finishes (everything learned so far is kept)."""

    def __init__(self, learned=None):
        self.learned = dict(learned or {})
        # Start at the first button not learned yet (new buttons after an update); a
        # remote that knows them all starts at the beginning, to change any of them.
        self.step = next((i for i, (name, _) in enumerate(LEARNABLE) if name not in self.learned), 0)
        self.message = ""
        self.done = False

    @property
    def current(self):
        return LEARNABLE[self.step] if self.step < len(LEARNABLE) else None

    def press(self, code):
        """Handle one fresh IR word; returns True when the screen should be redrawn."""
        code = code.lower()
        known = {value: key for key, value in KNOWN.items()}.get(code)
        if known == "back":
            self.done = True
            return True
        if known == "right":
            self.advance("Skipped")
            return True
        if known == "left":
            self.step = max(0, self.step - 1)
            self.message = ""
            return True
        if known is not None:
            self.message = f"That is the {LABELS[known]} button, which is already known"
            return True
        if not CODE.fullmatch(code) or self.current is None:
            return False
        name, label = self.current
        other = next((n for n, c in self.learned.items() if c == code and n != name), None)
        if other is not None:
            self.message = f"That button is already {LABELS[other]}. Press {label}, or Right to skip"
            return True
        self.learned[name] = code
        self.advance(f"{label} learned")
        return True

    def advance(self, message):
        self.step += 1
        self.message = message
        if self.step >= len(LEARNABLE):
            self.done = True


def write_json(path, value):
    path = Path(path)
    temporary = path.with_name(path.name + ".new")
    try:
        temporary.write_text(json.dumps(value, indent=1) + "\n", encoding="utf-8")
        os.replace(temporary, path)
    except OSError:
        pass
