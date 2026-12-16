"""Over-the-air updates of the JoshBox boot payload on the USB stick (owner, 2026-12-10).

A short-lived process (nothing stays in RAM between runs):

    python3 -I update.py check|install --state <state> [--stick /mnt/fl-state]
                                       [--download <HDD>/JoshBox/updates]

Source: a shipped box is pinned to this project's GitHub releases (DEFAULT_SOURCE) and
needs no configuration: it trusts only the Ed25519 public keys built into the payload
(pvr/release_keys.py; owner decision 2026-12-15). In developer mode (devmode.py) the
optional <state>/update.json may point updates at a local server, {"url": "http://<pi>:8765/"},
or at another repo, {"source": "github", "github": "owner/repo"}, and may add a developer's
own Ed25519 key, "public_key": "<64 hex>". Transition only, developer mode only: a legacy
HMAC "key" in update.json is still accepted (RELEASING.md, "Moving a box to Ed25519").

* manifest.json lists {"version", "files": {name: {"sha256", "bytes"}}}. Its Ed25519
  signature (128 hex digits) comes in the X-JoshBox-Ed25519 header or as
  manifest.json.ed25519. Anything unsigned is ignored, so a changed URL cannot install
  anything.
* Versions: a shipped box installs only a release version (X.Y.Z or X.Y.Z-rc.N, compared
  as semver) newer than the one installed and the one running, so an old signed release
  cannot be replayed to downgrade it. Developer mode installs any signed version.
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
import binascii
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
import urllib.error
import urllib.parse
import urllib.request

# `python3 -I` leaves this folder off sys.path: add the bundle root (pvr/ is inside it).
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pvr import ed25519  # noqa: E402
from pvr.release_keys import RELEASE_PUBLIC_KEYS  # noqa: E402

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}")
FORBIDDEN = {"config.bin", "secure_factory.bin"}
REQUIRED = {"stage1.sh", "init.sh", "usb-id.txt", "SHA256SUMS", "f00.txt", "fetch-ram.tar.gz"}
MAX_FILE = 64 << 20
MAX_TOTAL = 128 << 20
MAX_MANIFEST = 64 << 10
TIMEOUT = 30
AGENT = {"User-Agent": "JoshBox-update/3"}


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


VERSION = re.compile(r"v?(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})"
                     r"(?:-([0-9A-Za-z-]{1,20}(?:\.[0-9A-Za-z-]{1,20}){0,4}))?")


def release_version(text):
    """A comparable key for a release version (semver precedence: 1.2.0-rc.2 < 1.2.0 <
    1.10.0), or None for anything else, such as a developer build's "2026-12-15 10:00 abc"."""
    match = VERSION.fullmatch(str(text).strip())
    if match is None:
        return None
    major, minor, patch, pre = match.groups()
    if pre is None:
        tail = (1,)  # a release sorts after its pre-releases
    else:
        tail = (0, tuple((0, int(part), "") if part.isdigit() else (1, 0, part)
                         for part in pre.split(".")))
    return (int(major), int(minor), int(patch)) + tail


def public_keys(values):
    """Valid 32-byte keys from hex strings; anything malformed is skipped."""
    keys = []
    for value in values:
        try:
            key = bytes.fromhex(str(value))
        except ValueError:
            continue
        if len(key) == 32 and key not in keys:
            keys.append(key)
    return keys


def load_config(state, built_in=None):
    """{"base", "source", "keys", "hmac", "dev"} or None when updates are off.

    A normal box needs no update.json: it is pinned to DEFAULT_SOURCE and trusts only the
    built-in release keys; anything in update.json is ignored. Developer mode honours the
    url/github override, an extra "public_key" and (transition only) the legacy HMAC "key"."""
    built_in = RELEASE_PUBLIC_KEYS if built_in is None else built_in
    config = {"base": DEFAULT_SOURCE, "source": "GitHub " + RELEASE_REPO,
              "keys": public_keys(built_in), "hmac": None, "dev": dev_mode(state)}
    if not config["dev"]:
        return config if config["keys"] else None
    try:
        extra = json.loads((Path(state) / "update.json").read_text())
        if not isinstance(extra, dict):
            extra = {}
    except (OSError, ValueError):
        extra = {}
    added = extra.get("public_key", [])
    config["keys"] += [k for k in public_keys(added if isinstance(added, list) else [added])
                       if k not in config["keys"]]
    try:
        legacy = bytes.fromhex(str(extra["key"]))
        config["hmac"] = legacy if len(legacy) >= 16 else None
    except (KeyError, ValueError):
        pass
    if extra.get("source") == "github":
        repo = str(extra.get("github", ""))
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
            return None
        config.update(base=f"https://github.com/{repo}/releases/latest/download/", source="GitHub " + repo)
    elif extra.get("url"):
        url = str(extra["url"])
        parts = urllib.parse.urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            return None
        config.update(base=url.rstrip("/") + "/", source=parts.netloc)
    return config if (config["keys"] or config["hmac"]) else None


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
    """(body, headers) of a GET, refusing anything larger than limit."""
    with opener(urllib.request.Request(url, headers=AGENT), timeout=TIMEOUT) as reply:
        data = reply.read(limit + 1)
        headers = {name: reply.headers.get(name, "") for name in (ED25519_HEADER, HMAC_HEADER)}
    if len(data) > limit:
        raise UpdateError("response too large")
    return data, headers


ED25519_HEADER = "X-JoshBox-Ed25519"
HMAC_HEADER = "X-JoshBox-Signature"  # legacy HMAC-SHA256 (developer mode transition only)


def signed_by(data, keys, signature):
    """True when the hex Ed25519 signature of data verifies with one of keys."""
    try:
        raw = binascii.unhexlify("".join(str(signature).split()))
    except (binascii.Error, ValueError):
        return False
    return len(raw) == 64 and any(ed25519.verify(key, data, raw) for key in keys)


def authenticate(data, config, ed25519_signature="", hmac_signature=""):
    """"ed25519" or "hmac": how the exact manifest bytes are signed by a trusted key.
    Raises UpdateError otherwise."""
    if signed_by(data, config["keys"], ed25519_signature):
        return "ed25519"
    if config.get("hmac") and hmac_signature:
        expected = hmac.new(config["hmac"], data, hashlib.sha256).hexdigest()
        if hmac.compare_digest(expected, str(hmac_signature).strip().lower()):
            return "hmac"
    raise UpdateError("manifest signature does not match (wrong key or not our server)")


def check_manifest(data):
    """(version, files) from manifest bytes that authenticate() has accepted."""
    try:
        manifest = json.loads(data)
    except ValueError as error:
        raise UpdateError("manifest is not JSON") from error
    if not isinstance(manifest, dict):
        raise UpdateError("manifest is incomplete")
    files = manifest.get("files")
    version = manifest.get("version")
    if not isinstance(version, str) or not version or not isinstance(files, dict):
        raise UpdateError("manifest is incomplete")
    total = 0
    for name, entry in files.items():
        if (not NAME.fullmatch(name) or name.lower() in FORBIDDEN
                or name.endswith((".sig", ".part", ".ed25519"))):
            raise UpdateError(f"refused file name {name!r}")
        if not (isinstance(entry, dict) and re.fullmatch(r"[0-9a-f]{64}", str(entry.get("sha256")))
                and type(entry.get("bytes")) is int and 0 <= entry["bytes"] <= MAX_FILE):
            raise UpdateError(f"bad entry for {name}")
        total += entry["bytes"]
    if total > MAX_TOTAL or not REQUIRED <= set(files):
        raise UpdateError("manifest does not describe a complete payload")
    return version[:80], files


def signature_file(url, opener):
    """A detached signature, or "" when the server has none (404)."""
    try:
        return fetch(url, 512, opener)[0].decode("ascii", "replace")
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return ""
        raise


def manifest(base, config, opener=urllib.request.urlopen):
    """Fetch, authenticate and parse manifest.json: (version, files, how it was signed).
    The signature is checked on the raw bytes before they are parsed."""
    data, headers = fetch(base + "manifest.json", MAX_MANIFEST, opener)
    ed_signature, hmac_signature = headers.get(ED25519_HEADER, ""), headers.get(HMAC_HEADER, "")
    if not ed_signature and config["keys"]:
        ed_signature = signature_file(base + "manifest.json.ed25519", opener)
    if signed_by(data, config["keys"], ed_signature):
        method = "ed25519"
    else:
        if config.get("hmac") and not hmac_signature:
            hmac_signature = signature_file(base + "manifest.json.sig", opener)
        method = authenticate(data, dict(config, keys=[]), "", hmac_signature)
    version, files = check_manifest(data)
    return version, files, method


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


def verify(folder, files, version=None):
    """Every file matches the manifest, the payload's SHA256SUMS agrees, and its version.txt
    is the version the manifest was accepted for."""
    for name, entry in files.items():
        if not matches(folder / name, entry):
            raise UpdateError(f"{name} does not match the manifest")
    for line in (folder / "SHA256SUMS").read_text().splitlines():
        digest, _, name = line.partition("  ")
        if name not in files or files[name]["sha256"] != digest:
            raise UpdateError(f"SHA256SUMS disagrees about {name}")
    if (folder / "usb-id.txt").read_text().strip() != "JOSHBOX_USB_V1":
        raise UpdateError("not a JoshBox payload")
    if version is not None and "version.txt" in files:
        if (folder / "version.txt").read_text().strip() != version:
            raise UpdateError("version.txt disagrees with the manifest")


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
    verify(new, files, version)  # read back from the stick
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
    if "release version" in str(error):
        return "The update service offered something that isn't a release"
    return "Couldn't check for updates"


def folder_name(version):
    return re.sub(r"[^A-Za-z0-9._-]", "_", version)


def newest(*versions):
    """The highest release version among these, as (key, text), or None."""
    known = [(release_version(v), v) for v in versions if release_version(v) is not None]
    return max(known) if known else None


def run(stick, state, act, download_root=None, opener=urllib.request.urlopen, running=None):
    stick, state = Path(stick), Path(state)
    config = load_config(state)
    if config is None:
        return write_status(state, state="off", message="Updates are off (no release key in this build)")
    base, source = config["base"], config["source"]
    if not (stick / "joshbox").is_dir() and (stick / "joshbox.old").is_dir():
        os.rename(stick / "joshbox.old", stick / "joshbox")  # an install was cut short
    installed = current_version(stick)
    try:
        version, files, method = manifest(base, config, opener)
        if not config["dev"] and release_version(version) is None:
            raise UpdateError(f"refused {version!r}: not a release version")
    except (OSError, ValueError, UpdateError) as error:
        return write_status(state, state="error", installed=installed, source=source,
                            message=plain_error(error), detail=str(error)[:160])
    # Never back to an older release, developer mode included (owner request 2026-12-16: a
    # bad release, once replaced, must not come back). Checked before the "ready" answer, so a
    # stale offer of an older version is never presented as an update.
    have = newest(installed, running_version() if running is None else running)
    offered = release_version(version)
    if have is not None and offered is not None and offered < have[0]:
        return write_status(state, state="current", message="All up to date", installed=installed,
                            available=version, source=source, running=have[1], signed=method,
                            detail=f"offered {version}, not newer than {have[1]}; ignored"[:160])
    staged_file = stick / "joshbox.staged"
    staged = staged_file.read_text().strip() if staged_file.is_file() else ""
    running = running_version() if running is None else running
    common = {"installed": installed, "available": version, "source": source, "running": running,
              "signed": method}
    # Compared before anything is downloaded (owner request 2026-12-11).
    if version == installed and running in (version, ""):
        return write_status(state, state="current", message="All up to date", **common)
    if version in (installed, staged):
        return write_status(state, state="ready", message=f"Update to version {version}: restart JoshBox",
                            **common)
    # Downgrade/replay protection: an older (or equal) signed release is never installed on a
    # normal box. Developer builds ("2026-12-15 10:00 abc") have no release order, so a box
    # running one takes any signed release.
    have = newest(installed, running)
    if have is not None and offered is not None and (offered <= have[0] if not config["dev"]
                                                     else offered < have[0]):
        return write_status(state, state="current", message="All up to date",
                            detail=f"offered {version}, not newer than {have[1]}; ignored"[:160], **common)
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
        verify(fetched, files, version)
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
