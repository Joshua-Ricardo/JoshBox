"""Recording discovery within an explicitly selected playback root."""
import json
from dataclasses import dataclass
from pathlib import Path
import stat


MAX_METADATA = 16 * 1024
MEDIA_SUFFIXES = {".ts", ".mts", ".m2ts", ".mpg"}


@dataclass(frozen=True)
class Recording:
    path: Path
    title: str
    duration_ms: int | None = None
    channel: str = ""
    index: Path | None = None
    description: str = ""
    recorded_at: str = ""
    show: str = ""  # series name, for grouping into folders
    growing: bool = False  # a Tvheadend recording still in progress (Recording now)
    started_at: float | None = None  # Unix start of a growing recording (its live edge)

    def verify(self, root):
        path = confined_file(self.path, root)
        if path is None:
            raise ValueError("Recording is unavailable")
        with path.open("rb") as source:
            sample = source.read(3 * 204)
        suffix = path.suffix.lower()
        formats = ((4, 192), (0, 188), (0, 204)) if suffix in (".mts", ".m2ts") else (
            (0, 188), (0, 204), (4, 192)
        )
        if not any(all(sample[offset + size * n:offset + size * n + 1] == b"\x47"
                       for n in range(3)) for offset, size in formats):
            raise ValueError("File has no recognised TS packet sync")
        return path


PROBE_BYTES = 4 * 1024 * 1024  # phoenix-player's probe window


def _section(packet):
    """Return the PSI section start of a 188-byte packet with payload_unit_start, or None."""
    if packet[0] != 0x47 or not packet[1] & 0x40 or not (packet[3] >> 4) & 1:
        return None
    at = 4 + (1 + packet[4] if (packet[3] >> 4) & 2 else 0)
    if at >= 188:
        return None
    at += 1 + packet[at]
    return at if at + 8 <= 188 else None


def present_pmt(path):
    """For a TS whose PAT lists programmes it does not carry (stock Fetch recordings),
    return the PMT PID that is present; None when the first listed PMT is present."""
    with open(path, "rb") as source:
        data = source.read(PROBE_BYTES)
    listed, present = [], set()
    for at in range(0, len(data) - 187, 188):
        packet = data[at:at + 188]
        pid = (packet[1] & 31) << 8 | packet[2]
        start = _section(packet)
        if start is None:
            continue
        if pid == 0 and not listed and packet[start] == 0:
            end = min(188, start + 3 + ((packet[start + 1] & 15) << 8 | packet[start + 2]) - 4)
            listed = [(packet[j + 2] & 31) << 8 | packet[j + 3]
                      for j in range(start + 8, end - 3, 4) if packet[j] | packet[j + 1]]
        elif packet[start] == 2:
            present.add(pid)
    if not listed or listed[0] in present:
        return None
    return next((pid for pid in listed if pid in present), None)


def confined_file(path, root):
    """Allow regular files and aliases that resolve within the selected root."""
    try:
        link_info = path.lstat()
        if not (stat.S_ISREG(link_info.st_mode) or stat.S_ISLNK(link_info.st_mode)):
            return None
        resolved = path.resolve(strict=True)
        if resolved.is_relative_to(root) and resolved.is_file():
            return resolved
    except (OSError, RuntimeError, ValueError):
        pass
    return None


def read_metadata(path, root):
    metadata = confined_file(path.with_suffix(path.suffix + ".json"), root)
    if metadata is None:
        return {}
    try:
        with metadata.open("rb") as source:
            raw = source.read(MAX_METADATA + 1)
        data = json.loads(raw) if len(raw) <= MAX_METADATA else {}
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _entries(root, recursive):
    for entry in sorted(root.iterdir()):
        if recursive and entry.is_dir() and not entry.is_symlink():
            try:
                yield from sorted(entry.iterdir())
            except OSError:
                continue
        else:
            yield entry


def discover_recordings(root, recursive=False):
    """Return transport streams in a directory (and, if recursive, its direct
    subdirectories, as Tvheadend writes one folder per title) without probing them."""
    root = Path(root).resolve(strict=True)
    found = {}
    for entry in _entries(root, recursive):
        if entry.suffix.lower() not in MEDIA_SUFFIXES or entry.name.startswith("recording-menu-"):
            continue
        path = confined_file(entry, root)
        if path is None or path in found or path.name.startswith("recording-menu-"):
            continue
        metadata = read_metadata(path, root)
        if not metadata and entry != path:
            metadata = read_metadata(entry, root)
        title = metadata.get("title")
        if not isinstance(title, str) or not title.strip():
            title = path.stem.replace("-", " ").replace("_", " ")
        duration = metadata.get("duration_ms")
        # The vendor player takes a signed 32-bit millisecond argument.
        if type(duration) is not int or not 0 < duration <= 0x7fffffff:
            duration = None
        index = None
        if metadata.get("index_verified") is True:
            index = (confined_file(path.with_suffix(".nav"), root)
                     or confined_file(entry.with_suffix(".nav"), root))
        text = [value.strip()[:240] if isinstance(value, str) else ""
                for value in (metadata.get("channel"), metadata.get("description"),
                              metadata.get("recorded_at"))]
        show = metadata.get("show")
        if show == "Uploads" and metadata.get("channel") == "Uploaded":
            show = ""  # early uploads had their own folder; they now sit with the rest
        found[path] = Recording(path, title.strip()[:240], duration, text[0], index,
                                text[1], text[2], show.strip()[:240] if isinstance(show, str) else "")
    return sorted(found.values(), key=lambda item: (item.title.casefold(), item.path.name))
