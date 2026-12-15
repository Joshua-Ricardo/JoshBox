#!/usr/bin/env python3
"""Deploy a build to a JoshBox in developer mode over the home network, and read its state.

    python3 tools/deploy.py pair                # once per box: type the key from the TV
    python3 tools/deploy.py status              # version, update state, why it is busy
    python3 tools/deploy.py logs native-desktop.log [--bytes 20000]
    python3 tools/deploy.py push [--no-build | --release DIR] [--restart]

Each box makes its own control key at first start; it is shown on the TV (System tab, only
in developer mode). `pair` asks for it, checks it against the box and keeps it in
<keys>/control-key-<host> (mode 600). --key-file uses another file (a box from before
per-box keys answers to the old shared key: --key-file ../FetchLinux/private/update-key).

push builds the USB payload (or takes a make_release.py --local folder with --release),
offers it (tools/update_server.py, in this process) and asks the box to install it (signed
/control/api request: only status, check, install and restart exist). It refuses a box
that is not in developer mode: such a box ignores this machine and would install the latest
GitHub release instead. The box downloads to its HDD, checks every file, writes the stick
and keeps the previous payload as joshbox.old. --restart then restarts the box once it is
idle and waits for it to come back on the new version. The box refuses to restart while a
recording runs or is due within 10 minutes.

Owner decision 2026-12-10 (later): deploy-and-restart is allowed when nothing is recording or
due soon. Developer-mode testing only (2026-12-15): releases go out as GitHub Releases.
"""
import argparse
import getpass
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import update_server  # noqa: E402


def parse_key(text):
    """The key as typed from the TV ("ab12 cd34 ..."), as bytes; ValueError if it isn't one."""
    key = bytes.fromhex(re.sub(r"[\s:-]", "", text))
    if len(key) < 16:
        raise ValueError("a control key is at least 32 hex digits")
    return key


def key_file(keys, host):
    return Path(keys) / f"control-key-{re.sub(r'[^A-Za-z0-9.-]', '_', host)}"


def save_key(path, key):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_name(path.name + ".new")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w") as out:
        out.write(key.hex() + "\n")
    os.replace(temporary, path)


def call(host, action, key):
    body = json.dumps({"action": action, "time": time.time(), "nonce": secrets.token_hex(8)}).encode()
    request = urllib.request.Request(
        f"http://{host}/control/api", data=body, method="POST",
        headers={"Content-Type": "application/json",
                 "X-JoshBox-Signature": hmac.new(key, body, hashlib.sha256).hexdigest()})
    try:
        with urllib.request.urlopen(request, timeout=15) as reply:
            return reply.status, json.loads(reply.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read() or b"{}")


def wait_for(host, key, done, limit, every=5):
    end = time.monotonic() + limit
    while time.monotonic() < end:
        try:
            status, answer = call(host, "status", key)
            if status == 200 and done(answer):
                return answer
        except (OSError, ValueError):
            pass
        time.sleep(every)
    return None


def push_refusal(answer):
    """Why push must not go ahead on this box (issue #16), or None."""
    if not answer.get("dev"):
        return ("The box is not in developer mode: it ignores this machine and would install the "
                "latest GitHub release instead. Turn developer mode on (TV › System › OK five times).")
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("action", choices=("pair", "status", "logs", "push"))
    parser.add_argument("name", nargs="?", help="log name for 'logs'")
    parser.add_argument("--host", default="joshbox.local")
    parser.add_argument("--keys", type=Path, default=update_server.KEYS,
                        help="key folder (default: ../FetchLinux/private)")
    parser.add_argument("--key-file", type=Path, help="control key file (default: <keys>/control-key-<host>)")
    parser.add_argument("--bytes", type=int, default=20000)
    parser.add_argument("--no-build", action="store_true")
    parser.add_argument("--release", type=Path, help="offer a make_release.py folder instead of building")
    parser.add_argument("--restart", action="store_true", help="restart once installed (box must be idle)")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    if args.action == "logs":
        url = f"http://{args.host}/logs/{args.name or ''}" + (f"?bytes={args.bytes}" if args.name else "")
        with urllib.request.urlopen(url, timeout=15) as reply:
            sys.stdout.write(reply.read().decode("utf-8", "replace"))
        return 0
    path = args.key_file or key_file(args.keys, args.host)
    if args.action == "pair":
        try:
            key = parse_key(getpass.getpass(f"Control key shown on {args.host}'s TV (System tab): "))
        except ValueError as error:
            print(f"That isn't a control key: {error}")
            return 1
        status, answer = call(args.host, "status", key)
        if status != 200:
            print(f"The box refused that key ({status} {answer.get('error', '')})")
            return 1
        save_key(path, key)
        print(f"Paired: the key is kept in {path}")
        return 0
    try:
        key = parse_key(path.read_text())
    except (OSError, ValueError):
        print(f"No control key at {path}: run `python3 tools/deploy.py pair --host {args.host}` first")
        return 1
    status, answer = call(args.host, "status", key)
    if args.action == "status":
        print(json.dumps(answer, indent=1))
        return 0 if status == 200 else 1
    if status != 200:
        print(f"The box refused the request ({status} {answer.get('error', '')})")
        return 1
    refusal = push_refusal(answer)
    if refusal:
        print(refusal)
        return 1
    if args.release:
        version = json.loads((args.release / "manifest.json").read_bytes())["version"]
        server_handler = update_server.handler(args.release, release=True)
    else:
        payload = ROOT / "build/usb/joshbox"
        if not args.no_build:
            subprocess.run([sys.executable, str(ROOT / "tools/build_usb_payload.py")], check=True,
                           stdout=subprocess.DEVNULL)
        version = (payload / "version.txt").read_text().strip()
        seed, legacy_key = update_server.signing_keys(args.keys)
        if seed is None and legacy_key is None:
            print(f"No signing key in {args.keys}: run `python3 tools/update_server.py init`")
            return 1
        server_handler = update_server.handler(payload, seed, legacy_key)
    here = update_server.address()
    if here not in str(answer.get("source", "")):
        print(f"Note: the box's update source is {answer.get('source')!r}, not this machine "
              f"({here}:{args.port}); set it on http://{args.host}/control")
    server = update_server.ThreadingHTTPServer(("0.0.0.0", args.port), server_handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        print(f"Offering {version}", flush=True)
        status, answer = call(args.host, "install", key)
        print(answer.get("message", answer), flush=True)
        if status != 200:
            return 1
        result = wait_for(args.host, key, lambda a: not a.get("running")
                          and a["update"].get("state") in ("ready", "current", "error"), 900)
        if result is None or result["update"].get("state") == "error":
            print("Install failed:", (result or {}).get("update", {}).get("message", "timed out"))
            return 1
        print(result["update"].get("message"), flush=True)
    finally:
        server.shutdown()
    if not args.restart:
        print("Installed. It is used from the next start (Settings › Restart JoshBox).")
        return 0
    status, answer = call(args.host, "restart", key)
    print(answer.get("message"), flush=True)
    if status != 200:
        return 1
    time.sleep(30)
    back = wait_for(args.host, key, lambda a: a.get("installed") == version, 600, every=10)
    print(f"Back on {version}" if back else "The box has not come back on the new version within 10 minutes")
    return 0 if back else 1


if __name__ == "__main__":
    sys.exit(main())
