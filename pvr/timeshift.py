"""Bounded packet history for a live stream."""
from collections import deque
from itertools import islice


class Timeshift:
    def __init__(self, capacity):
        if capacity < 1:
            raise ValueError("Packet capacity must be positive")
        self._packets = deque(maxlen=capacity)
        self.live = 0

    @property
    def oldest(self):
        return self.live - len(self._packets)

    def append(self, packet):
        if len(packet) != 188 or packet[0] != 0x47:
            raise ValueError("Expected a 188-byte transport packet")
        self._packets.append(bytes(packet))
        self.live += 1

    def read(self, cursor, limit):
        """Return a new cursor and a bounded snapshot, or report expired data."""
        if not self.oldest <= cursor <= self.live or limit < 0:
            raise ValueError("Read is outside the retained timeshift window")
        start = cursor - self.oldest
        packets = tuple(islice(self._packets, start, start + min(limit, self.live - cursor)))
        return cursor + len(packets), packets
