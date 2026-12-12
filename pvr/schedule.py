"""Check recording windows against the tuner multiplex budget."""
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone

from pvr.hardware import Channel


@dataclass(frozen=True)
class Recording:
    channel: Channel
    start: datetime
    end: datetime

    def __post_init__(self):
        if self.start.utcoffset() is None or self.end.utcoffset() is None:
            raise ValueError("Recording timestamps must include a UTC offset")
        if self.end.astimezone(timezone.utc) <= self.start.astimezone(timezone.utc):
            raise ValueError("Recording must end after it starts")


def first_conflict(recordings, tuners):
    """Return the first over-capacity time, or None for a feasible schedule."""
    if tuners < 1:
        raise ValueError("At least one tuner is required")
    edges = [(time.astimezone(timezone.utc), change, job.channel.frequency_hz)
             for job in recordings for time, change in ((job.start, 1), (job.end, -1))]
    usage = Counter()
    for time, change, frequency in sorted(edges):
        usage[frequency] += change
        if usage[frequency] == 0:
            del usage[frequency]
        if len(usage) > tuners:
            return time
    return None
