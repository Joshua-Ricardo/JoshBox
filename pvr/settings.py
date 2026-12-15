"""Owner settings chosen on the TV (Settings tab): <state>/settings.json.

The state folder (settings, channels, guide, resume points, update status) is on the HDD
when it is writable (owner, 2026-12-10: only boot files stay on the stick), else on the
stick, else in RAM. init.sh copies the stick's folder to the HDD the first time.
"""
import json
import os
from pathlib import Path

HDD_STATE = Path("/tmp/fetch-tuner/media/hdd/JoshBox/state")
USB_STATE = Path("/mnt/fl-state/joshbox-state")  # also holds the boot flags (network-off, ...)
RAM_STATE = Path("/tmp/joshbox-state")
STICK = Path("/mnt/fl-state")
HDD_JOSHBOX = Path("/tmp/fetch-tuner/media/hdd/JoshBox")


def state_directory(hdd=HDD_STATE, usb=USB_STATE, ram=RAM_STATE):
    for folder in (hdd, usb):
        if folder.is_dir() and not folder.is_symlink() and os.access(folder, os.W_OK):
            return folder
    return ram

DEFAULTS = {"guide_region": "", "share": True, "record_light": "both", "tv_power": True,
            "cec_physical": "1000", "cec_device": 4,  # HDMI input 1, playback device
            "cec_logical": "4", "cec_method": "a"}  # set outright (hex); "ff" = let the CEC core claim one
CEC_DEVICES = (4, 3, 1)  # playback, tuner, recording
CEC_LOGICAL = ("4", "3", "1", "8", "b", "ff")
CEC_METHODS = ("a", "p", "f")  # jb-cec standby methods (cec.c)
RECORD_LIGHTS = ("both", "gpio38", "internet", "power", "off")


def load(state_dir):
    try:
        data = json.loads((Path(state_dir) / "settings.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    settings = dict(DEFAULTS)
    if isinstance(data, dict):
        if isinstance(data.get("guide_region"), str):
            settings["guide_region"] = data["guide_region"][:40]
        for key in ("share", "tv_power"):
            if isinstance(data.get(key), bool):
                settings[key] = data[key]
        if data.get("record_light") in RECORD_LIGHTS:
            settings["record_light"] = data["record_light"]
        if isinstance(data.get("cec_physical"), str) and len(data["cec_physical"]) == 4 and all(
                c in "0123456789abcdef" for c in data["cec_physical"]):
            settings["cec_physical"] = data["cec_physical"]
        if data.get("cec_device") in CEC_DEVICES:
            settings["cec_device"] = data["cec_device"]
        if data.get("cec_logical") in CEC_LOGICAL:
            settings["cec_logical"] = data["cec_logical"]
        if data.get("cec_method") in CEC_METHODS:
            settings["cec_method"] = data["cec_method"]
    return settings


def save(state_dir, **changes):
    settings = load(state_dir)
    if changes.get("record_light", "both") not in RECORD_LIGHTS:
        changes.pop("record_light")
    settings.update({key: value for key, value in changes.items() if key in DEFAULTS})
    path = Path(state_dir) / "settings.json"
    temporary = path.with_name(path.name + ".new")
    temporary.write_text(json.dumps(settings, indent=1) + "\n", encoding="utf-8")
    os.replace(temporary, path)
    return settings


# Local time for a guide region without the tz database (the box's root may not carry it).
# Standard offset in minutes and whether the state keeps daylight saving: since 2008 it
# starts on the first Sunday of October at 02:00 standard time and ends on the first
# Sunday of April at 03:00 daylight time (NSW, ACT, Victoria, Tasmania, South Australia).
REGION_TIME = {"Adelaide": (570, True), "Brisbane": (600, False), "Canberra": (600, True),
               "Darwin": (570, False), "Hobart": (600, True), "Melbourne": (600, True),
               "Perth": (480, False), "Sydney": (600, True)}
FALLBACK_REGION = "Sydney"  # no region chosen and no broadcast offset (issue #6)


def _first_sunday(year, month):
    from datetime import date
    first = date(year, month, 1)
    return first.toordinal() + (6 - first.weekday()) % 7


def region_offset(region, when):
    """Minutes east of UTC in a guide region at Unix time `when`, with daylight saving.
    None for an unknown region."""
    from datetime import date, datetime, timezone
    rule = REGION_TIME.get(region)
    if rule is None:
        return None
    standard, daylight = rule
    if not daylight:
        return standard
    year = datetime.fromtimestamp(when, timezone.utc).year

    def at(ordinal):  # 02:00 local standard time on that day, in Unix seconds
        day = date.fromordinal(ordinal)
        return datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp() + 7200 - standard * 60
    ends, starts = at(_first_sunday(year, 4)), at(_first_sunday(year, 10))
    return standard + 60 if when < ends or when >= starts else standard


def local_offset(state_dir, when, broadcast=None):
    """Offset for recording times (issue #6): the chosen guide region's (DST-aware), else
    the broadcast's TOT offset, else Sydney's. The TOT gives the first 'AUS' entry, which
    differs between multiplexes (600/660 seen) or is missing (TDT only), so the region wins."""
    region = load(state_dir)["guide_region"]
    offset = region_offset(region, when)
    if offset is not None:
        return offset
    if type(broadcast) is int and -720 <= broadcast <= 840:
        return broadcast
    return region_offset(FALLBACK_REGION, when)
