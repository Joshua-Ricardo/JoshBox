#!/usr/bin/env python3
"""Cut a JoshBox over-the-air release: build the payload, sign it, and publish it.

Owner decision 2026-12-15: every release is a GitHub Release on this (public) repository, and
boxes download updates only from there. A release is a flat set of assets at
`releases/<tag>/download/`:

  * the payload files (stage1.sh, init.sh, usb-id.txt, f00.txt, fetch-ram.tar.gz, the tuner
    binaries, SHA256SUMS, version.txt, ...) -- exactly what gets written to the USB stick;
  * manifest.json  -- {"version", "files": {name: {"sha256", "bytes"}}}, compact and sorted;
  * manifest.json.ed25519 -- Ed25519 signature of manifest.json (128 hex digits), made with
    the release key, whose public half is built into every payload (pvr/release_keys.py);
  * manifest.json.sig -- only with --legacy-hmac-key: HMAC-SHA256 with the old shared key,
    for boxes still running an updater from before Ed25519 (RELEASING.md, transition).

The box checks the manifest signature, refuses a version that isn't newer than what it has,
then downloads and verifies every listed file (against both the manifest and the payload's
own SHA256SUMS).

    # once: make the release key (private half outside the repo) and add its public half
    python3 tools/make_release.py keygen

    # build + sign into build/release/<version>/; nothing is uploaded
    python3 tools/make_release.py 0.1.0

    # a developer-mode release for the Pi's update server (never published)
    python3 tools/make_release.py 0.1.0-rc.1 --local
    python3 tools/update_server.py serve --release build/release/0.1.0-rc.1

    # publish the GitHub release (needs gh installed and authenticated; owner's go-ahead)
    python3 tools/make_release.py 0.1.0 --publish

Building the payload needs the signed kernel/runtime blobs under build/launch/ and the tuner
binaries under private/ -- these live outside the public repo. On this Pi they are in the
sibling FetchLinux checkout; point --artifacts at it (the default) and this tool links them in.
Nothing is pushed or published unless you pass --tag / --publish.
"""
import argparse
import hashlib
import hmac
import json
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

# Payload files the box must presence-check (pvr/update.py REQUIRED). The manifest lists
# every file in the payload, not just these.
from pvr.update import FORBIDDEN, REQUIRED, release_version  # noqa: E402
import signing  # noqa: E402

DEFAULT_ARTIFACTS = ROOT.parent / "FetchLinux"
KEY_NAME = "release-ed25519.key"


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
    """The legacy HMAC key as raw bytes. The key file holds hex text, exactly like the "key"
    field of an old box's update.json, which its updater decodes with bytes.fromhex()."""
    key = bytes.fromhex(Path(path).read_text().strip())
    if len(key) < 16:
        raise ValueError("key is shorter than 16 bytes (the box refuses it)")
    return key


def manifest_bytes(payload, version):
    """Compact, stable JSON: the exact bytes we sign are the exact bytes the box verifies."""
    files = {}
    for path in sorted(payload.iterdir()):
        if not path.is_file() or path.name.lower() in FORBIDDEN:
            raise ValueError(f"payload holds {path.name!r}, which a box would refuse")
        data = path.read_bytes()
        files[path.name] = {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
    if (payload / "version.txt").read_text().strip() != version:
        raise ValueError("the payload's version.txt is not the release version")
    return files, json.dumps({"version": version, "files": files}, sort_keys=True,
                             separators=(",", ":")).encode()


def write_manifest(payload, out, version, seed, legacy_key=None):
    """Copy the payload to out/ and write manifest.json, manifest.json.ed25519 and (with a
    legacy HMAC key) manifest.json.sig. Returns (files, Ed25519 signature hex)."""
    files, manifest = manifest_bytes(payload, version)
    for name in files:
        shutil.copyfile(payload / name, out / name)
    signature = signing.sign(seed, manifest).hex()
    (out / "manifest.json").write_bytes(manifest)
    (out / "manifest.json.ed25519").write_text(signature + "\n")
    if legacy_key is not None:
        (out / "manifest.json.sig").write_text(hmac.new(legacy_key, manifest, hashlib.sha256).hexdigest() + "\n")
    return files, signature


def keygen(args):
    path = args.key or args.artifacts.resolve() / "private" / KEY_NAME
    try:
        public = signing.keygen(path)
    except FileExistsError:
        sys.exit(f"{path} already exists; not replacing a release key")
    added = signing.add_built_in_key(public)
    print(f"private key: {path} (mode 600; back it up offline, never commit or share it)")
    print(f"public key:  {public.hex()}")
    print(f"{'added to' if added else 'already in'} {signing.RELEASE_KEYS}: "
          "commit that change before building a release")
    return 0


def git(*args):
    return subprocess.run(["git", "-C", str(ROOT), *args], check=True,
                          capture_output=True, text=True).stdout.strip()


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["keygen"]:
        parser = argparse.ArgumentParser(prog="make_release.py keygen",
                                         description="Make the Ed25519 release key (once).")
        parser.add_argument("--artifacts", type=Path, default=DEFAULT_ARTIFACTS)
        parser.add_argument("--key", type=Path, help=f"where to write it (default: <artifacts>/private/{KEY_NAME})")
        return keygen(parser.parse_args(argv[1:]))

    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("version", help="release version X.Y.Z or X.Y.Z-rc.N (the tag is v<version>)")
    parser.add_argument("--artifacts", type=Path, default=DEFAULT_ARTIFACTS,
                        help="checkout holding build/ and private/ blobs (default: ../FetchLinux)")
    parser.add_argument("--key", type=Path, help=f"Ed25519 release key (default: <artifacts>/private/{KEY_NAME})")
    parser.add_argument("--legacy-hmac-key", type=Path,
                        help="also write manifest.json.sig with this old HMAC key (transition only)")
    parser.add_argument("--name", help="box name to brand in (default: JoshBox)")
    parser.add_argument("--out", type=Path, help="where to assemble the assets (default: build/release/<version>)")
    parser.add_argument("--local", action="store_true",
                        help="a developer-mode release for tools/update_server.py; never tagged or published")
    parser.add_argument("--notes", type=Path, help="release-notes file for the GitHub release")
    parser.add_argument("--repo", default="Joshua-Ricardo/JoshBox", help="owner/repo to publish to")
    parser.add_argument("--tag", action="store_true", help="create and push the git tag v<version>")
    parser.add_argument("--publish", action="store_true", help="create the GitHub release (needs gh)")
    parser.add_argument("--prerelease", action="store_true",
                        help="mark it pre-release (boxes never see it: they follow releases/latest)")
    args = parser.parse_args(argv)

    version = args.version[1:] if args.version.startswith("v") else args.version
    if release_version(version) is None:
        sys.exit(f"{version!r} is not a release version (X.Y.Z or X.Y.Z-rc.N); boxes would refuse it")
    if args.local and (args.tag or args.publish):
        sys.exit("--local releases are for the Pi's update server only: no --tag or --publish")
    tag = f"v{version}"
    artifacts = args.artifacts.resolve()
    key_path = args.key or artifacts / "private" / KEY_NAME
    if not key_path.is_file():
        sys.exit(f"no release key at {key_path}: run `python3 tools/make_release.py keygen` once")
    try:
        seed = signing.load_private(key_path)
        legacy = load_key(args.legacy_hmac_key) if args.legacy_hmac_key else None
    except (OSError, ValueError) as exc:
        sys.exit(f"bad key: {exc}")
    public = signing.public_key(seed).hex()
    if public not in signing.built_in_keys():
        sys.exit(f"the release key's public half {public[:16]}... is not in pvr/release_keys.py:\n"
                 "boxes updated to this release could not check the next one. Add it and commit.")

    dirty = git("status", "--porcelain", "--untracked-files=no")
    if dirty:
        if args.publish or args.tag:
            sys.exit("the working tree has uncommitted changes: publish only from a clean commit")
        print("WARNING: working tree has uncommitted changes; a release should be built from a commit.")
    commit = git("rev-parse", "HEAD")

    link_artifacts(artifacts)
    payload = ROOT / "build/usb/joshbox"
    print(f"building payload for {tag} from {commit[:12]} ...")
    build_payload(payload, version, args.name)

    out = args.out or ROOT / "build/release" / version
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    try:
        files, signature = write_manifest(payload, out, version, seed, legacy)
    except ValueError as exc:
        sys.exit(f"cannot sign this payload: {exc}")
    total = sum(f["bytes"] for f in files.values())
    print(f"assembled {len(files)} payload files ({total / 1e6:.1f} MB) + signed manifest in {out}")
    print(f"Ed25519 signature: {signature[:16]}...  key {public[:16]}..."
          + ("  + legacy HMAC manifest.json.sig" if legacy else ""))

    if args.local:
        print(f"\nlocal release ready; offer it to a developer-mode box with:\n\n"
              f"  python3 tools/update_server.py serve --release {out}")
        return 0

    if args.tag:
        git("tag", "-a", tag, "-m", f"JoshBox {version}", commit)
        git("push", "origin", tag)
        print(f"pushed tag {tag}")

    assets = sorted(str(p) for p in out.iterdir())
    cmd = ["gh", "release", "create", tag, "--repo", args.repo, "--target", commit,
           "--title", f"JoshBox {version}"]
    cmd += ["--prerelease"] if args.prerelease else ["--latest"]
    cmd += ["--notes-file", str(args.notes)] if args.notes else ["--generate-notes"]
    if args.publish:
        if shutil.which("gh") is None:
            sys.exit("gh not found: install GitHub CLI and `gh auth login`, or publish manually (below)")
        subprocess.run(cmd + assets, check=True)
        print(f"published {tag} to {args.repo}")
    else:
        print("\nassets are ready; to publish the release run:\n")
        print("  " + " ".join(cmd) + f" {out}/*")
        print("\n(or re-run this tool with --publish once gh is authenticated.)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
