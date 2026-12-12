"""Read-only library of the original Fetch recordings on the internal HDD.

Titles come from the stock software's `sql_backup_recordings.txt` at the HDD
root. Each row links to its `recordN.mpg` by the recording end time against the
file's modification time (verified 686/686 unique on 2026-12-08). Reading writes
nothing. Owner decision 2026-12-10: single recordings may be deleted from the TV
(`delete_stock`): only that recording's .mpg, .mda and .nav. The catalogue file is
left as it is; a row whose file is gone no longer matches and is skipped.
"""
import os
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re

from desktop_media import Recording, confined_file

MAX_SQL = 8 * 1024 * 1024
MATCH_SECONDS = 120
# Fetch is sold in Australia; show eastern standard time without a tz database.
LOCAL = timezone(timedelta(hours=10))
INSERT = re.compile(r'^INSERT INTO recordings\(id,meta_data,[^)]*\) VALUES \("(\d+)","((?:[^"]|"")*)"')
FILE = re.compile(r"record(\d+)\.mpg")


def rows(sql_path):
    """Yield metadata dictionaries from the stock recordings SQL backup."""
    with open(sql_path, "rb") as source:
        raw = source.read(MAX_SQL + 1)
    if len(raw) > MAX_SQL:
        raise ValueError("Recording catalogue is unexpectedly large")
    for line in raw.decode("utf-8", "replace").splitlines():
        match = INSERT.match(line)
        if not match:
            continue
        try:
            data = json.loads(match.group(2).replace('""', '"'))
        except ValueError:
            continue
        if isinstance(data, dict):
            yield data


def _text(value, limit=240):
    return value.strip()[:limit] if isinstance(value, str) else ""


def _millis(value):
    return value if type(value) is int and 0 < value < 1 << 45 else None


def nav_index(path, pvr):
    """The stock recorder's Broadcom NAV index beside recordN.mpg (32-byte entries)."""
    index = confined_file(path.with_suffix(".nav"), pvr)
    try:
        return index if index is not None and index.stat().st_size >= 32 else None
    except OSError:
        return None


def title_of(row):
    name, episode = _text(row.get("name")), _text(row.get("episodeTitle"))
    if name and episode and episode.casefold() != name.casefold():
        return f"{name}: {episode}"[:240]
    return name or episode


def stock_recordings(hdd_root):
    """Return Recording entries for PVR/recordN.mpg under a read-only HDD root."""
    root = Path(hdd_root).resolve(strict=True)
    pvr = root / "PVR"
    files = []
    for entry in pvr.iterdir():
        if FILE.fullmatch(entry.name):
            path = confined_file(entry, pvr)
            if path is not None:
                files.append((path.stat().st_mtime, path))
    files.sort()
    sql = confined_file(root / "sql_backup_recordings.txt", root)
    catalogue = list(rows(sql)) if sql is not None else []
    used, entries = set(), []
    for row in catalogue:
        end = _millis(row.get("endDate"))
        if end is None or not files:
            continue
        mtime, path = min(files, key=lambda item: abs(item[0] - end / 1000))
        if abs(mtime - end / 1000) > MATCH_SECONDS or path in used:
            continue
        used.add(path)
        start = _millis(row.get("startDate"))
        duration = end - start if start and 0 < end - start <= 0x7fffffff else None
        aired = (datetime.fromtimestamp(start / 1000, LOCAL).strftime("%Y-%m-%d %H:%M")
                 if start else "")
        entries.append((title_of(row) or path.stem, start or 0, Recording(
            path, title_of(row) or path.stem, duration, _text(row.get("channelName")),
            nav_index(path, pvr), _text(row.get("description")), aired, _text(row.get("name")))))
    for _, path in files:
        if path not in used:
            entries.append((path.stem, 0, Recording(path, path.stem, index=nav_index(path, pvr))))
    # Group a show's episodes together, oldest first.
    entries.sort(key=lambda item: (item[0].split(":")[0].casefold(), item[1], item[2].path.name))
    return [recording for *_, recording in entries]


def writable(hdd_root):
    """True when the HDD's PVR folder is on a read-write mount."""
    try:
        pvr = Path(hdd_root).resolve(strict=True) / "PVR"
        return pvr.is_dir() and not os.statvfs(pvr).f_flag & os.ST_RDONLY and os.access(pvr, os.W_OK)
    except OSError:
        return False


def is_stock(path, hdd_root):
    """True for PVR/recordN.mpg directly under this HDD root (no links, no other files)."""
    try:
        pvr = Path(hdd_root).resolve(strict=True) / "PVR"
        path = Path(path)
        return (FILE.fullmatch(path.name) is not None and not path.is_symlink()
                and path.parent.resolve(strict=True) == pvr and path.is_file())
    except (OSError, RuntimeError):
        return False


def delete_stock(path, hdd_root):
    """Delete one original recording: recordN.mpg and its .mda and .nav. Returns the
    number of files removed (0 when the path is not a stock recording)."""
    if not is_stock(path, hdd_root) or not writable(hdd_root):
        return 0
    path = Path(path)
    removed = 0
    for victim in (path, path.with_suffix(".mda"), path.with_suffix(".nav")):
        try:
            if victim.is_file() and not victim.is_symlink():
                victim.unlink()
                removed += 1
        except OSError:
            if victim == path:
                return 0
    return removed
