"""Build the reproducible JoshBox application bundle.

The board's compatibility runtime and test media are staged separately.
"""

import argparse
import gzip
import hashlib
import io
import sys
import tarfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))  # tools/ on path for both run modes
import branding  # noqa: E402
DESKTOP = ROOT / "vendor-userspace/desktop"
SOURCE_FILES = {
    name: DESKTOP / name
    for name in ("native.py", "desktop_media.py", "desktop_playback.py", "desktop_services.py", "desktop_stock.py", "desktop_live.py", "desktop_ui.py", "dvr_done.py", "serve.py",
                 "desktop_index.py", "desktop_dvr.py", "desktop_timeshift.py", "desktop_remote.py", "desktop_update.py", "desktop_cec.py", "desktop_upload.py", "upload_convert.py", "desktop_news.py", "whats_new.txt", "splash.py",
                 "share_server.py", "desktop_font.py", "desktop_guide.py", "devmode.py", "desktop_web.py", "desktop_report.py")
}
SOURCE_FILES.update({
    "pvr/tvheadend.py": ROOT / "pvr/tvheadend.py",
    "pvr/dvb.py": ROOT / "pvr/dvb.py",
    "pvr/recorder.py": ROOT / "pvr/recorder.py",
    "pvr/settings.py": ROOT / "pvr/settings.py",
    "pvr/hdd.py": ROOT / "pvr/hdd.py",  # init.sh's HDD layout check, before the desktop
    "pvr/xmltv.py": ROOT / "pvr/xmltv.py",
    "pvr/update.py": ROOT / "pvr/update.py",
    "pvr/ed25519.py": ROOT / "pvr/ed25519.py",
    "pvr/release_keys.py": ROOT / "pvr/release_keys.py",
    "supervise.py": ROOT / "vendor-userspace/runtime/supervise.py",
    "arm/fetch-surface": ROOT / "build/desktop/surface/surface",
    "arm/jb-cec": ROOT / "build/desktop/surface/jb-cec",
    # Inter 4.1 glyph atlas (tools/build_font_atlas.py); desktop_font.py reads it here and
    # init.sh copies it into the chroot for fetch-surface (/tmp/jbfont.bin).
    "jbfont.bin": ROOT / "build/desktop/jbfont.bin",
    "arm/nx-remote": ROOT / "build/remote-demo/nx-remote",
    "arm/fetch-pat.so": ROOT / "build/desktop/fetch-pat/fetch-pat.so",
    # Repackage-only ffmpeg for uploads (tools/build_ffmpeg.sh); init.sh moves it to the HDD.
    "arm/ffmpeg-tools.tar.gz": ROOT / "build/ffmpeg/ffmpeg-tools.tar.gz",
})


def build(output, files=SOURCE_FILES, box_name=None):
    display, host = branding.resolve(box_name)
    payload = {}
    for rel, path in files.items():
        data = path.read_bytes()
        if rel in branding.RULE_FILES:  # brand only the files with rewrite rules
            data = branding.rewrite(rel, data.decode(), display, host).encode()
        payload[rel] = data
    payload["SHA256SUMS"] = "".join(
        f"{hashlib.sha256(data).hexdigest()}  {name}\n" for name, data in sorted(payload.items())
    ).encode()
    with output.open("xb") as disk:
        with gzip.GzipFile(filename="", fileobj=disk, mode="wb", mtime=0) as compressed:
            with tarfile.open(fileobj=compressed, mode="w", format=tarfile.USTAR_FORMAT) as tar:
                for name, data in sorted(payload.items()):
                    info = tarfile.TarInfo(name)
                    info.size = len(data)
                    info.mode = 0o755 if name.startswith("arm/") else 0o644
                    tar.addfile(info, io.BytesIO(data))
    return hashlib.sha256(output.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--name", help="box name to brand in (default: JoshBox)")
    args = parser.parse_args()
    print(f"{build(args.output, box_name=args.name)}  {args.output}")


if __name__ == "__main__":
    main()
