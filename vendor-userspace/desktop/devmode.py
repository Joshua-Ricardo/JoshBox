"""Developer mode: unlocks the network actions that are locked on a shipped box.

Why this exists: the web control page (http://<host>.local/control) is reachable by any
device on the home network, and its buttons would otherwise let that device restart the box,
trigger updates, or repoint the update source. On a normal box all of that is locked and the
update source is hardcoded to the project's own GitHub releases (see pvr/update.py), so a box
on an untrusted network cannot be rebooted or fed a different update source.

Developer mode turns those capabilities back on for people who actually work on JoshBox. It is
off by default and is enabled only by someone with real access to the box:

  * a prepared stick carrying the secret flag (`setup/joshbox_setup.py --dev`), which the box
    copies to the HDD on boot; or
  * removing it again from the control page once you are in.

The state is a marker file in the box's state directory, which lives on the HDD (mode 700),
so it survives reboots and is never exposed on the network. Reads fail safe: any error means
developer mode is off.
"""
import json
import os
from pathlib import Path

MARKER = "devmode"            # the marker in the box state dir that means "developer mode on"
STICK_FLAG = "devmode"        # same name on the stick's joshbox-state; init.sh promotes it
SOURCE_KEYS = ("url", "source", "github")  # update.json's server override (developer only)


def enabled(state_dir):
    """True only if the marker is present and readable; any error means off."""
    try:
        return (Path(state_dir) / MARKER).is_file()
    except (OSError, TypeError):
        return False


def enable(state_dir, reason="stick"):
    path = Path(state_dir) / MARKER
    path.write_text(str(reason)[:80] + "\n")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return True


def disable(state_dir):
    try:
        (Path(state_dir) / MARKER).unlink()
    except (FileNotFoundError, TypeError):
        pass
    forget_source(state_dir)
    return True


def forget_source(state_dir):
    """Back to the project's GitHub releases (owner request 2026-12-16): a local update
    server is for developer mode only, so leaving developer mode erases update.json's
    url/source/github override. A normal box ignores it anyway (pvr/update.py load_config);
    erasing it means turning developer mode on again starts from GitHub, not an old address.
    Other entries (extra public_key) stay. True when something was removed."""
    path = Path(state_dir) / "update.json"
    try:
        config = json.loads(path.read_text())
    except (OSError, ValueError, TypeError):
        return False
    if not isinstance(config, dict) or not any(key in config for key in SOURCE_KEYS):
        return False
    for key in SOURCE_KEYS:
        config.pop(key, None)
    temporary = path.with_name("update.json.new")
    try:
        temporary.write_text(json.dumps(config, indent=1) + "\n")
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    except OSError:
        return False
    print("JOSHBOX_UPDATE_SOURCE reset to GitHub (developer mode off)", flush=True)
    return True


def tidy(state_dir):
    """At start: a box that is not in developer mode keeps no local update server."""
    if not enabled(state_dir):
        forget_source(state_dir)
