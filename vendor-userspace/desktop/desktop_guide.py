"""TV guide grid model: channels down, time across (docs/RECORDING_SPEC.md, TV guide).

Events come from Tvheadend in time windows (PvrPanels.guide_window). Nothing here talks
to the network, so the grid's navigation is testable on its own.
"""
from dataclasses import dataclass, field
import time

SLOT = 30 * 60           # grid columns are half hours
WINDOW = 2 * 3600        # the visible width of the grid
LOAD_AHEAD = 4 * 3600    # each guide request covers this much from the window start
ROWS = 8                 # channel rows on screen


@dataclass(frozen=True)
class GuideEvent:
    start: int
    stop: int
    title: str
    event_id: int | None = None
    state: str = ""          # Tvheadend dvrState: scheduled, recording, ...
    dvr_uuid: str = ""
    subtitle: str = ""
    summary: str = ""


@dataclass(frozen=True)
class GuideChannel:
    uuid: str
    name: str
    number: int | None = None

    @property
    def label(self):
        return str(self.number) if self.number else ""


@dataclass
class Guide:
    channels: tuple = ()
    events: dict = field(default_factory=dict)  # uuid -> [GuideEvent] by start
    loaded: tuple = (0, 0)                      # (from, to) the events cover

    def __post_init__(self):
        self.by_name = {c.name.casefold(): c for c in self.channels}

    def channel_named(self, name):
        return self.by_name.get(str(name).casefold())

    def event_at(self, uuid, moment):
        for event in self.events.get(uuid, ()):
            if event.start <= moment < event.stop:
                return event
            if event.start > moment:
                break
        return None

    def next_after(self, uuid, moment):
        return next((e for e in self.events.get(uuid, ()) if e.start >= moment), None)

    def previous_before(self, uuid, moment):
        found = None
        for event in self.events.get(uuid, ()):
            if event.stop > moment:
                break
            found = event
        return found

    def now_next(self, uuid, now=None):
        now = time.time() if now is None else now
        current = self.event_at(uuid, now)
        following = self.next_after(uuid, current.stop if current else now)
        return current, following

    def covers(self, start, stop):
        return self.loaded[0] <= start and stop <= self.loaded[1]


def slot_floor(moment):
    return int(moment) // SLOT * SLOT


class GuideCursor:
    """Selected channel row, focus time and the visible window of the grid."""

    def __init__(self, guide, now=None):
        self.guide = guide
        now = time.time() if now is None else now
        self.row = 0
        self.top = 0
        self.time = int(now)
        self.start = slot_floor(now)

    @property
    def channel(self):
        if 0 <= self.row < len(self.guide.channels):
            return self.guide.channels[self.row]
        return None

    @property
    def event(self):
        channel = self.channel
        return self.guide.event_at(channel.uuid, self.time) if channel else None

    def gap(self):
        """(start, stop) of the empty span around the focus time on this channel."""
        channel = self.channel
        if channel is None:
            return self.time, self.time + SLOT
        before = self.guide.previous_before(channel.uuid, self.time)
        after = self.guide.next_after(channel.uuid, self.time)
        # One cell between programmes (as the grid draws it); half hours with no guide at all.
        start = before.stop if before else slot_floor(self.time)
        stop = after.start if after else max(start, slot_floor(self.time)) + SLOT
        return start, max(stop, start + 60)

    def _visible(self, now):
        earliest = slot_floor(now)
        self.time = max(self.time, int(now))
        while self.time >= self.start + WINDOW:
            self.start += SLOT
        while self.time < self.start and self.start > earliest:
            self.start -= SLOT
        self.start = max(self.start, earliest)
        if self.row < self.top:
            self.top = self.row
        elif self.row >= self.top + ROWS:
            self.top = self.row - ROWS + 1

    def move(self, key, now=None):
        """Arrow, page and skip keys. Returns True when the selection moved."""
        now = time.time() if now is None else now
        count = len(self.guide.channels)
        if not count:
            return False
        before = (self.row, self.time, self.start)
        if key in ("up", "down"):
            self.row = max(0, min(count - 1, self.row + (1 if key == "down" else -1)))
        elif key in ("page_up", "page_down"):
            self.row = max(0, min(count - 1, self.row + (ROWS if key == "page_down" else -ROWS)))
        elif key == "right":
            event = self.event
            target = event.stop if event else self.gap()[1]
            self.time = max(target, int(now))
        elif key == "left":
            event = self.event
            edge = event.start if event else self.gap()[0]
            if edge <= now:
                self.time = int(now)
            else:
                previous = self.guide.event_at(self.channel.uuid, edge - 1)
                self.time = max(previous.start if previous else edge - SLOT, int(now))
        elif key in ("later", "earlier"):
            step = WINDOW if key == "later" else -WINDOW
            self.time = max(int(now), self.time + step)
            self.start = max(slot_floor(now), self.start + step)
        elif key == "now":
            self.time, self.start = int(now), slot_floor(now)
        self._visible(now)
        return (self.row, self.time, self.start) != before

    def needs(self):
        """The time range the screen shows, for loading events."""
        return self.start, self.start + WINDOW
