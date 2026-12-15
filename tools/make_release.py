#!/usr/bin/env python3
"""Cut a JoshBox over-the-air release: build the payload, sign it, and publish it.

The box's updater (pvr/update.py) pulls from this project's GitHub releases. A release is a
flat set of assets at `releases/<tag>/download/`:

  * the payload files (stage1.sh, init.sh, usb-id.txt, f00.txt, fetch-ram.tar.gz, the tuner
    binaries, SHA256SUMS, version.txt, ...) -- exactly what gets written to the USB stick;
  * manifest.json  -- {"version", "files": {name: {"sha256", "bytes"}}};
  * manifest.json.sig -- HMAC-SHA256 of manifest.json with the private update key.

The box downloads manifest.json, checks the signature with the key it already holds, then
downloads and verifies every listed file (against both the manifest and the payload's own
SHA256SUMS). Anything unsigned or mismatched is refused, so only a release signed with the
real key installs.

Building the payload needs the signed kernel/runtime blobs under build/launch/ and the tuner
binaries under private/ -- these live outside the public repo. On this Pi they are in the
sibling FetchLinux checkout; point --artifacts at it (the default) and this tool links them in.

    # dry run: build + sign into build/release/, print the gh command, upload nothing
    python3 tools/make_release.py 0.1.0-rc.1

    # build, tag, and publish the GitHub release (needs gh installed and authenticated)
    python3 tools/make_release.py 0.1.0-rc.1 --tag --publish --prerelease

Nothing is pushed or published unless you pass --tag / --publish.
"""
import argparse
import hashlib
import hmac
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# Payload files the box must presence-check (pvr/update.py REQUIRED). The manifest lists
# every file in the payload, not just these.
from pvr.update import REQUIRED  # noqa: E402


def link_artifacts(artifacts):
    """Make build/ and private/ resolve inside the repo (both are gitignored)."""
    for name in ("build", "private"):
        target = (artifacts / name).resolve()
        link = ROOT / name
        if link.exists() or link.is_symlink():
            continue
        if not target.is_dir():
            sys.exit(f"missing {name}/ for the build: expected {target}\n"
                     f"pass --artifacts to the checkout that has the kernel/runtime blobs")
        link.symlink_to(target)
        print(f"linked {name} -> {target}")


def build_payload(out, version, name):
    from tools import build_usb_payload
    build_usb_payload.build(out, box_name=name, version=version)
    have = {p.name for p in out.iterdir()}
    missing = REQUIRED - have
    if missing:
        sys.exit(f"payload is incomplete, missing: {', '.join(sorted(missing))}")


def load_key(path):
    """The HMAC key as raw bytes. The key file holds hex text, exactly like the "key" field of
    the box's update.json, which pvr/update.py decodes with bytes.fromhex(); signing with the
    hex text itself would produce signatures no box accepts."""
    key = bytes.fromhex(Path(path).read_text().strip())
    if len(key) < 16:
        raise ValueError("key is shorter than 16 bytes (the box refuses it)")
    return key


def write_manifest(payload, out, version, key):
    files = {}
    for path in sorted(payload.iterdir()):
        data = path.read_bytes()
        files[path.name] = {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
        shutil.copyfile(path, out / path.name)
    # Compact, stable JSON: the exact bytes we sign are the exact bytes the box verifies.
    manifest = json.dumps({"version": version, "files": files}, sort_keys=True,
                          separators=(",", ":")).encode()
    signature = hmac.new(key, manifest, hashlib.sha256).hexdigest()
    (out / "manifest.json").write_bytes(manifest)
    (out / "manifest.json.sig").write_text(signature + "\n")
    return files, signature


def git(*args):
    return subprocess.run(["git", "-C", str(ROOT), *args], check=True,
                          capture_output=True, text=True).stdout.strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("version", help="release version, e.g. 0.1.0-rc.1 (the tag is v<version>)")
    parser.add_argument("--artifacts", type=Path, default=ROOT.parent / "FetchLinux",
                        help="checkout holding build/ and private/ blobs (default: ../FetchLinux)")
    parser.add_argument("--key", type=Path, help="HMAC signing key (default: <artifacts>/private/update-key)")
    parser.add_argument("--name", help="box name to brand in (default: JoshBox)")
    parser.add_argument("--out", type=Path, default=ROOT / "build/release",
                        help="where to assemble the release assets")
    parser.add_argument("--notes", type=Path, help="release-notes file for the GitHub release")
    parser.add_argument("--repo", default="Joshua-Ricardo/JoshBox", help="owner/repo to publish to")
    parser.add_argument("--tag", action="store_true", help="create and push the git tag v<version>")
    parser.add_argument("--publish", action="store_true", help="create the GitHub release (needs gh)")
    parser.add_argument("--prerelease", action="store_true", help="mark the GitHub release pre-release")
    args = parser.parse_args()

    version = args.version.lstrip("v")
    tag = f"v{version}"
    artifacts = args.artifacts.resolve()
    key_path = args.key or artifacts / "private/update-key"
    if not key_path.is_file():
        sys.exit(f"no signing key at {key_path} (keep it private; never commit it)")
    try:
        key = load_key(key_path)
    except ValueError as exc:
        sys.exit(f"bad signing key at {key_path}: {exc}")

    dirty = git("status", "--porcelain", "--untracked-files=no")
    if dirty:
        print("WARNING: working tree has uncommitted changes; a release should be built from a commit.")

    link_artifacts(artifacts)
    payload = ROOT / "build/usb/joshbox"
    print(f"building payload for {tag} ...")
    build_payload(payload, version, args.name)

    out = args.out
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    files, signature = write_manifest(payload, out, version, key)
    total = sum(f["bytes"] for f in files.values())
    print(f"assembled {len(files)} payload files ({total / 1e6:.1f} MB) + signed manifest in {out}")
    print(f"manifest signature: {signature[:16]}...")

    if args.tag:
        git("tag", "-a", tag, "-m", f"JoshBox {version}")
        git("push", "origin", tag)
        print(f"pushed tag {tag}")

    assets = sorted(str(p) for p in out.iterdir())
    if args.publish:
        if shutil.which("gh") is None:
            sys.exit("gh not found: install GitHub CLI and `gh auth login`, or publish manually (below)")
        cmd = ["gh", "release", "create", tag, "--repo", args.repo, "--title", f"JoshBox {version}"]
        cmd += ["--prerelease"] if args.prerelease else []
        cmd += ["--notes-file", str(args.notes)] if args.notes else ["--generate-notes"]
        cmd += assets
        subprocess.run(cmd, check=True)
        print(f"published {tag} to {args.repo}")
    else:
        pre = " --prerelease" if args.prerelease else ""
        print("\nassets are ready; to publish the release run:\n")
        print(f"  gh release create {tag} --repo {args.repo} --title 'JoshBox {version}'{pre} \\")
        print(f"    --generate-notes {out}/*")
        print("\n(or re-run this tool with --tag --publish once gh is authenticated.)")


if __name__ == "__main__":
    main()
