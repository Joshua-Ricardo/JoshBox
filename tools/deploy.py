#!/usr/bin/env python3
"""Deploy a build to JoshBox over the home network, and read its state.

    python3 tools/deploy.py status              # version, update state, why it is busy
    python3 tools/deploy.py logs native-desktop.log [--bytes 20000]
    python3 tools/deploy.py push [--no-build] [--restart]

push builds the USB payload, offers it (tools/update_server.py, in this process) and asks
the box to install it (signed /control/api request: only check, install, restart and
status exist). The box downloads to its HDD, checks every file, writes the stick and keeps
the previous payload as joshbox.old. --restart then restarts the box once it is idle
and waits for it to come back on the new version. The box refuses to restart while a
recording runs or is due within 10 minutes.

Owner decision 2026-12-10: the first software restart is done with the owner present.
"""
import argparse
import hashlib
import hmac
import json
from pathlib import Path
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

KEY = ROOT / "private/update-key"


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


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("action", choices=("status", "logs", "push"))
    parser.add_argument("name", nargs="?", help="log name for 'logs'")
    parser.add_argument("--host", default="joshbox.local")
    parser.add_argument("--bytes", type=int, default=20000)
    parser.add_argument("--no-build", action="store_true")
    parser.add_argument("--restart", action="store_true", help="restart once installed (box must be idle)")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    if args.action == "logs":
        url = f"http://{args.host}/logs/{args.name or ''}" + (f"?bytes={args.bytes}" if args.name else "")
        with urllib.request.urlopen(url, timeout=15) as reply:
            sys.stdout.write(reply.read().decode("utf-8", "replace"))
        return 0
    key = bytes.fromhex(KEY.read_text().strip())
    if args.action == "status":
        status, answer = call(args.host, "status", key)
        print(json.dumps(answer, indent=1))
        return 0 if status == 200 else 1
    payload = ROOT / "build/usb/joshbox"
    if not args.no_build:
        subprocess.run([sys.executable, str(ROOT / "tools/build_usb_payload.py")], check=True,
                       stdout=subprocess.DEVNULL)
    version = (payload / "version.txt").read_text().strip()
    server = update_server.ThreadingHTTPServer(("0.0.0.0", args.port), update_server.handler(payload, key))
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
