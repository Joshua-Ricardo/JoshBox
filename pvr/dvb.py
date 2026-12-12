"""Read standard MPEG-TS service information from an offline stream."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone


@dataclass(frozen=True)
class Programme:
    service_id: int
    pmt_pid: int


def mpeg_crc32(data):
    crc = 0xFFFFFFFF
    for byte in data:
        crc ^= byte << 24
        for _ in range(8):
            crc = ((crc << 1) ^ (0x04C11DB7 if crc & 0x80000000 else 0)) & 0xFFFFFFFF
    return crc


def sections(packets, pid):
    """Yield complete, CRC-verified long sections for one PID."""
    pending = bytearray()
    previous = None

    def drain():
        while len(pending) >= 3:
            if pending[0] == 0xFF:
                pending.clear()
                return
            length = ((pending[1] & 0x0F) << 8) | pending[2]
            if not pending[1] & 0x80 or not 9 <= length <= 4093:
                pending.clear()
                return
            end = 3 + length
            if len(pending) < end:
                return
            data = bytes(pending[:end])
            del pending[:end]
            if mpeg_crc32(data) == 0:
                yield data

    for packet in packets:
        if len(packet) != 188 or packet[0] != 0x47:
            raise ValueError("Expected 188-byte transport packets")
        if ((packet[1] & 0x1F) << 8) | packet[2] != pid:
            continue
        control = (packet[3] >> 4) & 3
        if packet[1] & 0x80 or packet[3] & 0xC0 or control == 0:
            pending.clear()
            previous = None
            continue
        offset = 4
        if control & 2:
            unrestricted = 183 if control == 2 else 182
            if packet[4] > unrestricted:
                pending.clear()
                previous = None
                continue
            offset = 5 + packet[4]
            if packet[4] and packet[5] & 0x80:
                pending.clear()
                previous = None
        if not control & 1:
            continue
        counter = packet[3] & 15
        if previous is not None:
            last_counter, last_packet = previous
            if counter == last_counter and packet == last_packet:
                continue
            if counter != (last_counter + 1) & 15:
                pending.clear()
        previous = counter, packet
        payload = packet[offset:]
        if packet[1] & 0x40:
            pointer = payload[0]
            if 1 + pointer > len(payload):
                pending.clear()
                continue
            if pending:
                pending.extend(payload[1:1 + pointer])
                yield from drain()
            pending[:] = payload[1 + pointer:]
        elif pending:
            pending.extend(payload)
        yield from drain()


def programmes(section):
    """Read one current PAT section. Network entries are omitted."""
    if len(section) < 12 or section[0] != 0 or not section[5] & 1:
        return
    entries = section[8:-4]
    if len(entries) % 4:
        raise ValueError("Malformed PAT entries")
    for offset in range(0, len(entries), 4):
        service, pid = entries[offset:offset + 2], entries[offset + 2:offset + 4]
        service_id = int.from_bytes(service, "big")
        if service_id:
            yield Programme(service_id, int.from_bytes(pid, "big") & 0x1FFF)


def descriptors(data):
    offset = 0
    while offset < len(data):
        if len(data) - offset < 2:
            raise ValueError("Truncated DVB descriptor header")
        tag, length = data[offset:offset + 2]
        end = offset + 2 + length
        if end > len(data):
            raise ValueError("Truncated DVB descriptor")
        yield tag, data[offset + 2:end]
        offset = end


def _text(value):
    """Decode common ASCII and explicit UTF-8 strings; other encodings remain unlabelled."""
    if value.startswith(b"\x15"):
        return value[1:].decode("utf-8", errors="replace")
    return value.decode("ascii") if all(0x20 <= byte < 0x7f for byte in value) else ""


@dataclass(frozen=True)
class Service:
    service_id: int
    provider: str
    name: str
    conditional_access: bool


def services(section):
    """Read service names from a current actual-transport SDT section."""
    if len(section) < 15 or section[0] != 0x42 or not section[5] & 1:
        return
    offset, end = 11, len(section) - 4
    while offset < end:
        header = section[offset:offset + 5]
        if len(header) < 5 or offset + 5 > end:
            raise ValueError("Truncated SDT service")
        stop = offset + 5 + (int.from_bytes(header[3:5], "big") & 0xfff)
        if stop > end:
            raise ValueError("Truncated SDT descriptors")
        name = provider = ""
        for tag, data in descriptors(section[offset + 5:stop]):
            if tag != 0x48:
                continue
            if len(data) < 3:
                raise ValueError("Truncated service descriptor")
            provider_end = 2 + data[1]
            if provider_end >= len(data) or provider_end + 1 + data[provider_end] != len(data):
                raise ValueError("Invalid service descriptor strings")
            provider = _text(data[2:provider_end])
            name = _text(data[provider_end + 1:])
        yield Service(int.from_bytes(header[:2], "big"), provider, name, bool(header[3] & 0x10))
        offset = stop


@dataclass(frozen=True)
class ElementaryStream:
    service_id: int
    stream_type: int
    pid: int


def streams(section):
    """Read elementary stream types and PIDs from a current PMT section."""
    if len(section) < 16 or section[0] != 2 or not section[5] & 1:
        return
    offset = 12 + (int.from_bytes(section[10:12], "big") & 0xfff)
    end = len(section) - 4
    service_id = int.from_bytes(section[3:5], "big")
    if offset > end:
        raise ValueError("Truncated PMT programme descriptors")
    while offset < end:
        if end - offset < 5:
            raise ValueError("Truncated PMT stream")
        stream_type = section[offset]
        pid = int.from_bytes(section[offset + 1:offset + 3], "big") & 0x1fff
        offset += 5 + (int.from_bytes(section[offset + 3:offset + 5], "big") & 0xfff)
        if offset > end:
            raise ValueError("Truncated PMT stream descriptors")
        yield ElementaryStream(service_id, stream_type, pid)


@dataclass(frozen=True)
class Event:
    service_id: int
    event_id: int
    start: datetime
    duration: timedelta


def _bcd_clock(data, *, duration=False):
    values = []
    for byte in data:
        tens, units = byte >> 4, byte & 15
        if tens > 9 or units > 9:
            raise ValueError("Invalid DVB BCD time")
        values.append(tens * 10 + units)
    hours, minutes, seconds = values
    if (not duration and hours > 23) or minutes > 59 or seconds > 59:
        raise ValueError("Invalid DVB time field")
    return timedelta(hours=hours, minutes=minutes, seconds=seconds)


def events(section):
    """Read event times from a current DVB EIT section, in UTC."""
    if len(section) < 18 or not 0x4E <= section[0] <= 0x6F or not section[5] & 1:
        return
    service_id = int.from_bytes(section[3:5], "big")
    offset = 14
    end = len(section) - 4
    while offset < end:
        if end - offset < 12:
            raise ValueError("Truncated EIT event")
        header = section[offset:offset + 12]
        descriptor_size = int.from_bytes(header[10:12], "big") & 0xFFF
        offset += 12 + descriptor_size
        if offset > end:
            raise ValueError("Truncated EIT descriptors")
        if header[2:7] == b"\xff" * 5:
            continue
        date = datetime(1858, 11, 17, tzinfo=timezone.utc)
        date += timedelta(days=int.from_bytes(header[2:4], "big"))
        start = date + _bcd_clock(header[4:7])
        yield Event(service_id, int.from_bytes(header[:2], "big"), start,
                    _bcd_clock(header[7:10], duration=True))


def australian_terrestrial_channels():
    """Yield nominal ACMA channel labels, centres in Hz and bandwidth in Hz."""
    vhf = zip(("6", "7", "8", "9", "9A", "10", "11", "12"),
              range(177_500_000, 226_500_001, 7_000_000))
    uhf = ((str(channel), 529_500_000 + 7_000_000 * (channel - 28))
           for channel in range(28, 52))
    for label, frequency in (*vhf, *uhf):
        yield label, frequency, 7_000_000


def display_text(value):
    """Lenient DVB string decoding for display: explicit UTF-8 or the default
    table read as Latin-1, with control and emphasis codes removed."""
    if not value:
        return ""
    if value[0] == 0x15:
        return value[1:].decode("utf-8", errors="replace").strip()
    if value[0] < 0x20:
        value = value[1:]
    return "".join(ch for ch in value.decode("latin-1") if ch.isprintable()).strip()


@dataclass(frozen=True)
class EventTitle:
    service_id: int
    section_number: int
    event: Event
    name: str
    text: str


def event_titles(section):
    """Read event names from a current EIT section. `event` is None when the
    broadcast leaves the start time undefined."""
    if len(section) < 18 or not 0x4E <= section[0] <= 0x6F or not section[5] & 1:
        return
    service_id = int.from_bytes(section[3:5], "big")
    offset, end = 14, len(section) - 4
    while offset < end:
        if end - offset < 12:
            raise ValueError("Truncated EIT event")
        header = section[offset:offset + 12]
        size = int.from_bytes(header[10:12], "big") & 0xFFF
        if offset + 12 + size > end:
            raise ValueError("Truncated EIT descriptors")
        event = None
        if header[2:7] != b"\xff" * 5:
            date = datetime(1858, 11, 17, tzinfo=timezone.utc)
            date += timedelta(days=int.from_bytes(header[2:4], "big"))
            event = Event(service_id, int.from_bytes(header[:2], "big"),
                          date + _bcd_clock(header[4:7]),
                          _bcd_clock(header[7:10], duration=True))
        name = text = ""
        for tag, data in descriptors(section[offset + 12:offset + 12 + size]):
            if tag == 0x4D and len(data) >= 5 and not name:
                name_end = 4 + data[3]
                if name_end < len(data):
                    name = display_text(data[4:name_end])
                    text = display_text(data[name_end + 1:name_end + 1 + data[name_end]])
        offset += 12 + size
        yield EventTitle(service_id, section[6], event, name, text)


def broadcast_clock(packet):
    """(UTC datetime, local offset minutes or None) from a TDT (0x70) or TOT (0x73)
    packet on PID 0x14, else None. The TOT offset is the first 'AUS' entry."""
    if len(packet) != 188 or packet[0] != 0x47 or ((packet[1] & 31) << 8 | packet[2]) != 0x14:
        return None
    if not packet[1] & 0x40:
        return None
    at = 4 + (1 + packet[4] if packet[3] & 0x20 else 0)
    if at >= 188:
        return None
    at += 1 + packet[at]
    if at + 8 > 188 or packet[at] not in (0x70, 0x73):
        return None
    field = packet[at + 3:at + 8]
    try:
        utc = (datetime(1858, 11, 17, tzinfo=timezone.utc)
               + timedelta(days=int.from_bytes(field[:2], "big")) + _bcd_clock(field[2:5]))
    except ValueError:
        return None
    offset = None
    if packet[at] == 0x73 and at + 10 <= 188:
        loop_end = min(188, at + 10 + (int.from_bytes(packet[at + 8:at + 10], "big") & 0xFFF))
        try:
            for tag, data in descriptors(packet[at + 10:loop_end]):
                if tag != 0x58:
                    continue
                for i in range(0, len(data) - 12, 13):
                    if data[i:i + 3] == b"AUS" and offset is None:
                        hours = (data[i + 4] >> 4) * 10 + (data[i + 4] & 15)
                        minutes = (data[i + 5] >> 4) * 10 + (data[i + 5] & 15)
                        offset = (hours * 60 + minutes) * (-1 if data[i + 3] & 1 else 1)
        except ValueError:
            pass
    return utc, offset
