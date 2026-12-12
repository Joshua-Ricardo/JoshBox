"""Hardware boundary for tuner allocation and packet delivery."""

from dataclasses import dataclass
from typing import Iterator, Protocol


@dataclass(frozen=True)
class Channel:
    service_id: int
    name: str
    frequency_hz: int


class TunerLease(Protocol):
    def packets(self) -> Iterator[bytes]: ...
    def close(self) -> None: ...


class TelevisionHardware(Protocol):
    def scan(self) -> tuple[Channel, ...]: ...
    def open_tuner(self, channel: Channel) -> TunerLease: ...


class MockTunerLease:
    def __init__(self, backend, channel):
        self._backend = backend
        self.channel = channel
        self._closed = False

    def packets(self):
        for packet in self._backend.fixtures[self.channel]:
            if self._closed:
                raise RuntimeError("Tuner lease has closed")
            yield packet

    def close(self):
        if not self._closed:
            self._backend.release(self.channel.frequency_hz)
            self._closed = True

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()


class MockTelevisionHardware:
    """Allocate a tuner per frequency, with deterministic synthetic packet input."""

    def __init__(self, fixtures: dict[Channel, tuple[bytes, ...]], tuners: int = 4):
        if tuners < 1:
            raise ValueError("At least one tuner is required")
        if any(len(p) != 188 or p[0] != 0x47 for stream in fixtures.values() for p in stream):
            raise ValueError("Expected 188-byte transport packets")
        self.fixtures = dict(fixtures)
        self._tuners = tuners
        self._usage: dict[int, int] = {}

    def scan(self):
        return tuple(sorted(self.fixtures, key=lambda c: (c.frequency_hz, c.service_id)))

    def open_tuner(self, channel):
        if channel not in self.fixtures:
            raise ValueError("Unknown channel")
        frequency = channel.frequency_hz
        if frequency not in self._usage and len(self._usage) == self._tuners:
            raise RuntimeError("No tuner available for another multiplex")
        self._usage[frequency] = self._usage.get(frequency, 0) + 1
        return MockTunerLease(self, channel)

    def release(self, frequency):
        self._usage[frequency] -= 1
        if not self._usage[frequency]:
            del self._usage[frequency]
