#!/usr/bin/env python3
"""Assemble the files uploaded to a fresh Fetch RAM diagnostic for a launch.

Output goes to an ignored build directory with MANIFEST.json (name, size,
SHA-256). Proprietary vendor files are not included: the device extracts
them read-only from its own active slot during stage-runtime.sh.
"""
import argparse
import gzip
import hashlib
import io
import json
from pathlib import Path
import shutil
import sys
import tarfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.build_ram_bundle import build as build_bundle  # noqa: E402

TRANSFER = ROOT / "build/remote-menu/transfer"
FIXTURES = ROOT / "build/tvh-lean/physical-tools"
COPIES = {
    "stage-runtime.sh": ROOT / "vendor-userspace/remote/stage-runtime.sh",
    "browser.sh": ROOT / "vendor-userspace/remote/browser.sh",
    "debugfs.tar": TRANSFER / "debugfs.tar",
    "runtime.SHA256SUMS": TRANSFER / "runtime.SHA256SUMS",
    "phoenix-player": TRANSFER / "phoenix-player",
    "nx-remote": ROOT / "build/remote-demo/nx-remote",
    "motion-tone-1080p.ts": TRANSFER / "motion-tone-1080p.ts",
    "recording-menu-1.ts": TRANSFER / "recording-menu-1.ts",
    "recording-menu-2.ts": TRANSFER / "recording-menu-2.ts",
    "recording-2.ts": TRANSFER / "recording-2.ts",
    "tvh-lean-root.tar.gz": ROOT / "build/tvh-lean/tvh-lean-root.tar.gz",
}
FIXTURE_TOOLS = {
    "fixture-a.ts": FIXTURES / "fixture-a.ts",
    "fixture-b.ts": FIXTURES / "fixture-b.ts",
    **{f"pvr/{n}": ROOT / "pvr" / n for n in ("__init__.py", "dvb.py", "tvheadend.py")},
    **{f"tools/{n}": ROOT / "tools" / n for n in (
        "__init__.py", "check_recording_ts.py", "htsp_fixture.py", "run_tvh_ram_fixture.py",
        "serve_pvr_fixture.py", "tvh_fixture_setup.py")},
}


def deterministic_tar(output, files):
    payload = {name: path.read_bytes() for name, path in files.items() if path.exists()}
    payload["SHA256SUMS"] = "".join(
        f"{hashlib.sha256(data).hexdigest()}  {name}\n"
        for name, data in sorted(payload.items())).encode()
    with output.open("xb") as disk, gzip.GzipFile(filename="", fileobj=disk, mode="wb", mtime=0) as gz:
        with tarfile.open(fileobj=gz, mode="w", format=tarfile.USTAR_FORMAT) as tar:
            for name, data in sorted(payload.items()):
                info = tarfile.TarInfo(name)
                info.size, info.mode = len(data), 0o644
                tar.addfile(info, io.BytesIO(data))


def build(out, box_name=None):
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    for name, source in COPIES.items():
        shutil.copyfile(source, out / name)
    build_bundle(out / "fetch-ram.tar.gz", box_name=box_name)
    deterministic_tar(out / "tvh-fixture-tools.tar.gz", FIXTURE_TOOLS)
    manifest = {}
    for path in sorted(out.iterdir()):
        data = path.read_bytes()
        manifest[path.name] = {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    (out / "MANIFEST.json").write_text(json.dumps(manifest, indent=1) + "\n")
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "build/launch")
    parser.add_argument("--name", help="box name to brand in (default: JoshBox)")
    args = parser.parse_args()
    manifest = build(args.out, box_name=args.name)
    for name, item in manifest.items():
        print(f"{item['sha256']}  {item['size']:>9}  {name}")
    print(f"total {sum(i['size'] for i in manifest.values())} bytes")


if __name__ == "__main__":
    main()
