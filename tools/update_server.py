#!/usr/bin/env python3
"""Offer a built USB payload to JoshBox as an over-the-air update (pvr/update.py).

    python3 tools/update_server.py init    # once: key + update.json for the stick
    python3 tools/build_usb_payload.py     # build what to offer
    python3 tools/update_server.py serve   # while the box updates (Ctrl-C to stop)

The key lives in private/update-key (git-ignored). Copy private/update.json to the stick
as joshbox-state/update.json; the box then checks this server and the owner installs
from Settings > Software update. Serves read-only: manifest.json (HMAC-signed) and
<name> from the payload folder; nothing else. The same layout works as GitHub release
assets (manifest.json, manifest.json.sig and the files), for later.
"""
import argparse
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import socket
import urllib.parse

ROOT = Path(__file__).resolve().parents[1]
PAYLOAD = ROOT / "build/usb/joshbox"
KEY = ROOT / "private/update-key"
FORBIDDEN = {"config.bin", "secure_factory.bin"}


def manifest(payload):
    files = {}
    for path in sorted(payload.iterdir()):
        if path.is_file() and path.name.lower() not in FORBIDDEN:
            files[path.name] = {"sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                                "bytes": path.stat().st_size}
    version = (payload / "version.txt").read_text().strip() if (payload / "version.txt").is_file() else ""
    if not version:
        raise SystemExit("The payload has no version.txt: rebuild it with tools/build_usb_payload.py")
    return json.dumps({"version": version, "files": files}, indent=1).encode()


def handler(payload, key):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            if os.environ.get("UPDATE_SERVER_VERBOSE"):
                super().log_message(fmt, *args)

        def do_GET(self):
            path = urllib.parse.urlsplit(self.path).path
            if path in ("/manifest.json", "/manifest.json.sig"):
                body = manifest(payload)
                signature = hmac.new(key, body, hashlib.sha256).hexdigest()
                if path.endswith(".sig"):
                    return self.reply(signature.encode(), "text/plain")
                return self.reply(body, "application/json", {"X-JoshBox-Signature": signature})
            # /files/<name>: the first updater (version 9a1aaca, on the box 2026-12-10).
            name = urllib.parse.unquote(path[len("/files/"):] if path.startswith("/files/") else path[1:])
            target = payload / name
            if (not name or "/" in name or name.startswith(".") or name.lower() in FORBIDDEN
                    or not target.is_file()):
                return self.reply(b"not found\n", "text/plain", status=404)
            return self.reply(target.read_bytes(), "application/octet-stream")

        def reply(self, body, kind, headers=None, status=200):
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)
    return Handler


def address():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.168.1.1", 9))
            return probe.getsockname()[0]
        except OSError:
            return "127.0.0.1"


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("action", choices=("init", "serve"))
    parser.add_argument("--payload", type=Path, default=PAYLOAD)
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    if args.action == "init":
        if not KEY.exists():
            KEY.parent.mkdir(exist_ok=True)
            KEY.write_text(secrets.token_hex(32) + "\n")
            os.chmod(KEY, 0o600)
        config = {"url": f"http://{address()}:{args.port}/", "key": KEY.read_text().strip()}
        out = KEY.with_name("update.json")
        out.write_text(json.dumps(config) + "\n")
        os.chmod(out, 0o600)
        print(f"Copy {out} to the stick as joshbox-state/update.json")
        return
    key = bytes.fromhex(KEY.read_text().strip())
    print(f"Offering {json.loads(manifest(args.payload))['version']} on port {args.port}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", args.port), handler(args.payload, key)).serve_forever()


if __name__ == "__main__":
    main()
