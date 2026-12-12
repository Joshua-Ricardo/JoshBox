"""Over-the-air updates of the JoshBox boot payload on the USB stick (owner, 2026-12-10).

A short-lived process (nothing stays in RAM between runs):

    python3 -I update.py check|install --state <state> [--stick /mnt/fl-state]
                                       [--download <HDD>/JoshBox/updates]

Source: a shipped box is pinned to this project's GitHub releases (DEFAULT_SOURCE); the
update.json only supplies the signing key, and its url/github override is ignored unless
developer mode is on (devmode.py). In developer mode <state>/update.json may point updates
at a local server, {"url": "http://<pi>:8765/", "key": "<64 hex>"}, or at another repo with
{"source": "github", "github": "owner/repo", "key": ...}. The key never leaves the box and
the Pi; without the file updates are off.

* manifest.json lists {"version", "files": {name: {"sha256", "bytes"}}}. Its HMAC-SHA256
  with the key comes in the X-JoshBox-Signature header or as manifest.json.sig. Anything
  unsigned is ignored, so a changed URL cannot install anything.
* Plain file names only. config.bin and secure_factory.bin are refused: the Fetch boot
  loader flashes those if it finds them on the stick.
* Install: download to the HDD (updates/<version>/), check every file against the
  manifest and the payload's own SHA256SUMS (what stage1.sh verifies at boot), copy to
  the stick as joshbox.new/, check again, then two renames: joshbox ->
  joshbox.old, joshbox.new -> joshbox. Used from the next start; joshbox.old
  stays for a roll-back (docs/RECOVERY.md). Without a writable HDD it downloads straight
  into joshbox.new/.

Status for the TV and joshbox.local/control: <state>/update-status.json.
"""
import argparse
import fcntl
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import shutil
import signal
import sys
import time
import urllib.parse
import urllib.request

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}")
FORBIDDEN = {"config.bin", "secure_factory.bin"}
REQUIRED = {"stage1.sh", "init.sh", "usb-id.txt", "SHA256SUMS", "f00.txt", "fetch-ram.tar.gz"}
MAX_FILE = 64 << 20
MAX_TOTAL = 128 << 20
MAX_MANIFEST = 64 << 10
TIMEOUT = 30
AGENT = {"User-Agent": "JoshBox-update/2"}


class UpdateError(Exception):
    pass


# The only update source a shipped box will use. It is hardcoded here, not read from the box,
# so a device on the network cannot repoint updates: even with a stolen page token, the source
# stays this repository's GitHub releases. Only developer mode (devmode marker) lets the box
# use the url/github override in update.json instead.
RELEASE_REPO = "Joshua-Ricardo/JoshBox"
DEFAULT_SOURCE = f"https://github.com/{RELEASE_REPO}/releases/latest/download/"


def dev_mode(state):
    try:
        return (Path(state) / "devmode").is_file()
    except (OSError, TypeError):
        return False


def load_config(state):
    """(base URL, key, source label) or None when updates are off.

    Non-developer boxes are pinned to DEFAULT_SOURCE regardless of any url/github override in
    update.json; only the key is taken from there. Developer mode honours the override."""
    try:
        config = json.loads((Path(state) / "update.json").read_text())
        key = bytes.fromhex(config["key"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    if len(key) < 16:
        return None
    if not dev_mode(state):
        return DEFAULT_SOURCE, key, "GitHub " + RELEASE_REPO
    if config.get("source") == "github":
        repo = str(config.get("github", ""))
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
            return None
        return f"https://github.com/{repo}/releases/latest/download/", key, "GitHub " + repo
    url = str(config.get("url", ""))
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    return url.rstrip("/") + "/", key, parts.netloc


RUNNING = Path("/tmp/recording-stage/version.txt")  # the payload copy this boot started from


def running_version(path=RUNNING):
    try:
        return Path(path).read_text().strip()[:80]
    except OSError:
        return ""


def current_version(stick):
    try:
        return (Path(stick) / "joshbox/version.txt").read_text().strip()[:80]
    except OSError:
        return ""


def fetch(url, limit, opener=urllib.request.urlopen):
    with opener(urllib.request.Request(url, headers=AGENT), timeout=TIMEOUT) as reply:
        data = reply.read(limit + 1)
        signature = reply.headers.get("X-JoshBox-Signature", "")
    if len(data) > limit:
        raise UpdateError("response too large")
    return data, signature


def check_manifest(data, signature, key):
    expected = hmac.new(key, data, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature.strip().lower()):
        raise UpdateError("manifest signature does not match (wrong key or not our server)")
    manifest = json.loads(data)
    files = manifest.get("files")
    version = manifest.get("version")
    if not isinstance(version, str) or not version or not isinstance(files, dict):
        raise UpdateError("manifest is incomplete")
    total = 0
    for name, entry in files.items():
        if not NAME.fullmatch(name) or name.lower() in FORBIDDEN or name.endswith((".sig", ".part")):
            raise UpdateError(f"refused file name {name!r}")
        if not (isinstance(entry, dict) and re.fullmatch(r"[0-9a-f]{64}", str(entry.get("sha256")))
                and type(entry.get("bytes")) is int and 0 <= entry["bytes"] <= MAX_FILE):
            raise UpdateError(f"bad entry for {name}")
        total += entry["bytes"]
    if total > MAX_TOTAL or not REQUIRED <= set(files):
        raise UpdateError("manifest does not describe a complete payload")
    return version[:80], files


def manifest(base, key, opener=urllib.request.urlopen):
    data, signature = fetch(base + "manifest.json", MAX_MANIFEST, opener)
    if not signature:
        signature = fetch(base + "manifest.json.sig", 256, opener)[0].decode("ascii", "replace")
    return check_manifest(data, signature, key)


def matches(path, entry):
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as source:
            for chunk in iter(lambda: source.read(1 << 20), b""):
                digest.update(chunk)
        return path.stat().st_size == entry["bytes"] and digest.hexdigest() == entry["sha256"]
    except OSError:
        return False


def download(base, name, entry, target, opener=urllib.request.urlopen):
    if matches(target / name, entry):
        return  # kept from an earlier, interrupted attempt
    digest, size = hashlib.sha256(), 0
    request = urllib.request.Request(base + urllib.parse.quote(name), headers=AGENT)
    with opener(request, timeout=TIMEOUT) as reply, open(target / (name + ".part"), "wb") as out:
        while True:
            chunk = reply.read(256 * 1024)
            if not chunk:
                break
            size += len(chunk)
            if size > entry["bytes"]:
                raise UpdateError(f"{name} is larger than the manifest says")
            digest.update(chunk)
            out.write(chunk)
    if size != entry["bytes"] or digest.hexdigest() != entry["sha256"]:
        raise UpdateError(f"{name} failed its checksum")
    os.replace(target / (name + ".part"), target / name)


def verify(folder, files):
    """Every file matches the manifest, and the payload's SHA256SUMS agrees."""
    for name, entry in files.items():
        if not matches(folder / name, entry):
            raise UpdateError(f"{name} does not match the manifest")
    for line in (folder / "SHA256SUMS").read_text().splitlines():
        digest, _, name = line.partition("  ")
        if name not in files or files[name]["sha256"] != digest:
            raise UpdateError(f"SHA256SUMS disagrees about {name}")
    if (folder / "usb-id.txt").read_text().strip() != "JOSHBOX_USB_V1":
        raise UpdateError("not a JoshBox payload")


def write_status(folder, **status):
    status["checked"] = time.time()
    path = Path(folder) / "update-status.json"
    temporary = path.with_name(path.name + ".new")
    try:
        temporary.write_text(json.dumps(status, indent=1) + "\n")
        os.replace(temporary, path)
    except OSError:
        pass
    print("UPDATE " + " ".join(f"{k}={v}" for k, v in status.items() if k != "checked"), flush=True)
    return status


def usable(folder):
    try:
        folder.mkdir(parents=True, exist_ok=True)
        return os.access(folder, os.W_OK)
    except OSError:
        return False


def install(stick, files, version, fetched):
    """Copy a checked download onto the stick and swap it in."""
    new, live, old = stick / "joshbox.new", stick / "joshbox", stick / "joshbox.old"
    if fetched != new:
        shutil.rmtree(new, ignore_errors=True)
        new.mkdir()
        for name in files:
            shutil.copyfile(fetched / name, new / name)
    if "version.txt" not in files:
        (new / "version.txt").write_text(version + "\n")
    os.sync()
    verify(new, files)  # read back from the stick
    shutil.rmtree(old, ignore_errors=True)
    signal.signal(signal.SIGTERM, signal.SIG_IGN)  # never stop between the two renames
    os.rename(live, old)
    os.rename(new, live)  # the only moment the boot files change
    (stick / "joshbox.staged").write_text(version + "\n")
    os.sync()


def connection_error(error):
    return isinstance(error, OSError) and not isinstance(error, (FileNotFoundError, PermissionError))


def plain_error(error):
    """Owner request 2026-12-11: short messages on the TV; the details go to the log."""
    if connection_error(error):
        return "Couldn't connect to the update service"
    if "signature" in str(error):
        return "The update service isn't trusted (wrong key)"
    return "Couldn't check for updates"


def folder_name(version):
    return re.sub(r"[^A-Za-z0-9._-]", "_", version)


def run(stick, state, act, download_root=None, opener=urllib.request.urlopen, running=None):
    stick, state = Path(stick), Path(state)
    config = load_config(state)
    if config is None:
        return write_status(state, state="off", message="Updates are off (no update.json)")
    base, key, source = config
    if not (stick / "joshbox").is_dir() and (stick / "joshbox.old").is_dir():
        os.rename(stick / "joshbox.old", stick / "joshbox")  # an install was cut short
    installed = current_version(stick)
    try:
        version, files = manifest(base, key, opener)
    except (OSError, ValueError, UpdateError) as error:
        return write_status(state, state="error", installed=installed, source=source,
                            message=plain_error(error), detail=str(error)[:160])
    staged_file = stick / "joshbox.staged"
    staged = staged_file.read_text().strip() if staged_file.is_file() else ""
    running = running_version() if running is None else running
    common = {"installed": installed, "available": version, "source": source, "running": running}
    # Compared before anything is downloaded (owner request 2026-12-11).
    if version == installed and running in (version, ""):
        return write_status(state, state="current", message="All up to date", **common)
    if version in (installed, staged):
        return write_status(state, state="ready", message=f"Update to version {version}: restart JoshBox",
                            **common)
    if not act:
        return write_status(state, state="available", message=f"Update available: {version}", **common)
    write_status(state, state="installing", message=f"Downloading {version}", **common)
    try:
        if download_root is not None and usable(Path(download_root)):
            for old in Path(download_root).iterdir():  # one download kept at a time
                if old.is_dir() and not old.is_symlink() and old.name != folder_name(version):
                    shutil.rmtree(old, ignore_errors=True)
            fetched = Path(download_root) / folder_name(version)
            fetched.mkdir(exist_ok=True)
        else:
            fetched = stick / "joshbox.new"
            shutil.rmtree(fetched, ignore_errors=True)
            fetched.mkdir()
        for name, entry in sorted(files.items()):
            download(base, name, entry, fetched, opener)
        verify(fetched, files)
        write_status(state, state="installing", message=f"Writing {version} to the USB stick", **common)
        install(stick, files, version, fetched)
    except (OSError, ValueError, UpdateError) as error:
        shutil.rmtree(stick / "joshbox.new", ignore_errors=True)
        if not (stick / "joshbox").exists() and (stick / "joshbox.old").exists():
            os.rename(stick / "joshbox.old", stick / "joshbox")  # never leave it unbootable
        return write_status(state, state="error", installed=installed, source=source,
                            message="Update failed, nothing changed" + (
                                ": couldn't connect to the update service" if connection_error(error) else ""),
                            detail=str(error)[:160])
    return write_status(state, state="ready", message=f"Update to version {version}: restart JoshBox",
                        **common)


def locked_run(stick, state, act, download_root=None, opener=urllib.request.urlopen):
    """One update process at a time (the TV and joshbox.local can both start one)."""
    Path(state).mkdir(parents=True, exist_ok=True)
    with open(Path(state) / "update.lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("UPDATE busy", flush=True)
            return {"state": "busy"}
        return run(stick, state, act, download_root, opener)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("action", choices=("check", "install"))
    parser.add_argument("--stick", type=Path, default=Path("/mnt/fl-state"))
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--download", type=Path)
    args = parser.parse_args()
    status = locked_run(args.stick, args.state, args.action == "install", args.download)
    return 0 if status["state"] in ("off", "current", "available", "ready", "busy") else 1


if __name__ == "__main__":
    sys.exit(main())
