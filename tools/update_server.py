#!/usr/bin/env python3
"""Offer a JoshBox build to a box in developer mode as an over-the-air update (pvr/update.py).

Developer-mode testing only (owner decision 2026-12-15): a normal box ignores this server and
takes updates only from the project's GitHub releases.

    python3 tools/update_server.py init                     # once: private/update.json for a stick
    python3 tools/build_usb_payload.py                      # build what to offer, then
    python3 tools/update_server.py serve                    # sign it on the fly and offer it
    python3 tools/update_server.py serve --release build/release/0.1.0-rc.1   # a signed release

Serves read-only: manifest.json, its signatures and <name> from one folder; nothing else.

Signatures. manifest.json.ed25519 / the X-JoshBox-Ed25519 header: Ed25519 with --sign-key,
default <keys>/release-ed25519.key, else <keys>/dev-ed25519.key (made by `init` when there is
no release key). A developer-mode box trusts the built-in release keys plus a "public_key"
in its update.json. Transition only: manifest.json.sig / X-JoshBox-Signature, HMAC-SHA256
with the old shared key (<keys>/update-key, or --legacy-hmac-key), which updaters from
before Ed25519 need. With --release the signatures are the release's own files, unchanged.
"""
import argparse
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import sys
import urllib.parse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import signing  # noqa: E402

PAYLOAD = ROOT / "build/usb/joshbox"
KEYS = ROOT.parent / "FetchLinux/private"  # the maintainer's keys, outside this repo (--keys)
FORBIDDEN = {"config.bin", "secure_factory.bin"}
SIGNATURES = ("manifest.json.ed25519", "manifest.json.sig")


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


def signed(payload, seed=None, legacy_key=None, release=False):
    """(manifest bytes, {signature file name: text}) for what is offered now."""
    if release:
        body = (payload / "manifest.json").read_bytes()
        return body, {name: (payload / name).read_text().strip() for name in SIGNATURES
                      if (payload / name).is_file()}
    body = manifest(payload)
    signatures = {}
    if seed is not None:
        signatures["manifest.json.ed25519"] = signing.sign(seed, body).hex()
    if legacy_key is not None:
        signatures["manifest.json.sig"] = hmac.new(legacy_key, body, hashlib.sha256).hexdigest()
    return body, signatures


def handler(payload, seed=None, legacy_key=None, release=False):
    """Serve `payload` (a build/usb/joshbox folder signed on the fly, or with release=True a
    make_release.py output folder with its own signatures)."""
    headers_for = {"manifest.json.ed25519": "X-JoshBox-Ed25519", "manifest.json.sig": "X-JoshBox-Signature"}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            if os.environ.get("UPDATE_SERVER_VERBOSE"):
                super().log_message(fmt, *args)

        def do_GET(self):
            path = urllib.parse.urlsplit(self.path).path
            if path == "/manifest.json" or path[1:] in SIGNATURES:
                body, signatures = signed(payload, seed, legacy_key, release)
                if path == "/manifest.json":
                    return self.reply(body, "application/json",
                                      {headers_for[n]: v for n, v in signatures.items()})
                if path[1:] not in signatures:
                    return self.reply(b"not found\n", "text/plain", status=404)
                return self.reply(signatures[path[1:]].encode() + b"\n", "text/plain")
            # /files/<name>: the first updater (version 9a1aaca, on the box 2026-12-10).
            name = urllib.parse.unquote(path[len("/files/"):] if path.startswith("/files/") else path[1:])
            target = payload / name
            if (not name or "/" in name or name.startswith(".") or name.lower() in FORBIDDEN
                    or name == "manifest.json" or not target.is_file()):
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


def signing_keys(keys=KEYS, sign_key=None, legacy=None):
    """(Ed25519 seed or None, legacy HMAC key or None) from the key folder."""
    path = sign_key or next((p for p in (keys / "release-ed25519.key", keys / "dev-ed25519.key")
                             if p.is_file()), None)
    seed = signing.load_private(path) if path else None
    legacy = legacy or keys / "update-key"
    legacy_key = bytes.fromhex(legacy.read_text().strip()) if legacy.is_file() else None
    return seed, legacy_key


def address():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.168.1.1", 9))
            return probe.getsockname()[0]
        except OSError:
            return "127.0.0.1"


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument("action", choices=("init", "serve"))
    parser.add_argument("--payload", type=Path, default=PAYLOAD)
    parser.add_argument("--release", type=Path, help="serve a make_release.py folder as it is")
    parser.add_argument("--keys", type=Path, default=KEYS, help="key folder (default: ../FetchLinux/private)")
    parser.add_argument("--sign-key", type=Path, help="Ed25519 key file to sign with")
    parser.add_argument("--legacy-hmac-key", type=Path, help="old HMAC key (default: <keys>/update-key)")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    if args.action == "init":
        config = {"url": f"http://{address()}:{args.port}/"}
        if not (args.keys / "release-ed25519.key").is_file():
            dev = args.keys / "dev-ed25519.key"
            public = signing.public_key(signing.load_private(dev)) if dev.is_file() else signing.keygen(dev)
            config["public_key"] = public.hex()
        out = args.keys / "update.json"
        out.write_text(json.dumps(config) + "\n")
        os.chmod(out, 0o600)
        print(f"Copy {out} to a developer stick as joshbox-state/update.json (holds no secret)")
        return
    if args.release:
        body, signatures = signed(args.release, release=True)
        print(f"Offering release {json.loads(body)['version']} ({', '.join(signatures) or 'UNSIGNED'}) "
              f"on port {args.port}", flush=True)
        ThreadingHTTPServer(("0.0.0.0", args.port), handler(args.release, release=True)).serve_forever()
    seed, legacy_key = signing_keys(args.keys, args.sign_key, args.legacy_hmac_key)
    if seed is None and legacy_key is None:
        raise SystemExit("no signing key: run `init`, or pass --sign-key")
    print(f"Offering {json.loads(manifest(args.payload))['version']} on port {args.port}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", args.port), handler(args.payload, seed, legacy_key)).serve_forever()


if __name__ == "__main__":
    main()
