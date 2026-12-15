"""Run every program the box starts from the real bundle, the way the box starts it.

2026-12-10: supervise.py imported pvr/ in a way that only worked in the repository
layout; under `python3 -I` in the bundle it stopped at once and the box showed nothing.
"""
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import build_ram_bundle  # noqa: E402

# Started by init.sh, supervise.py, the desktop (update.py) and Tvheadend (dvr_done.py).
ENTRY_POINTS = ("supervise.py", "native.py", "share_server.py", "upload_convert.py", "splash.py", "pvr/recorder.py",
                "pvr/update.py", "pvr/hdd.py")


class BundleEntryPointTest(unittest.TestCase):
    def test_every_entry_point_starts_from_the_bundle(self):
        files = {name: path for name, path in build_ram_bundle.SOURCE_FILES.items()
                 if not name.startswith("arm/") or path.exists()}
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "fetch-ram.tar.gz"
            build_ram_bundle.build(archive, files)
            app = Path(tmp) / "app"
            with tarfile.open(archive) as tar:
                tar.extractall(app, filter="data")
            for entry in ENTRY_POINTS:
                if not (app / entry).exists():
                    continue
                result = subprocess.run([sys.executable, "-I", entry, "--help"], cwd=app,
                                        capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, 0, f"{entry}: {result.stderr[-600:]}")
            # dvr_done.py takes positional arguments: a missing file must fail cleanly.
            result = subprocess.run([sys.executable, "-I", "dvr_done.py", str(Path(tmp) / "none.ts")],
                                    cwd=app, capture_output=True, text=True, timeout=60)
            self.assertNotIn("ModuleNotFoundError", result.stderr)
            self.assertNotIn("ImportError", result.stderr)
            # The desktop's start-up, as far as drawing the first frame (2026-12-10: a line
            # that used the menu before it existed stopped the desktop at every start).
            for section in ("Recordings", "Settings"):
                frame = Path(tmp) / f"{section}.txt"
                result = subprocess.run([sys.executable, "-I", "native.py", "--preview", str(frame),
                                         "--section", section], cwd=app, capture_output=True,
                                        text=True, timeout=120)
                self.assertEqual(result.returncode, 0, f"native.py --preview: {result.stderr[-800:]}")
                self.assertTrue(frame.stat().st_size > 100)


if __name__ == "__main__":
    unittest.main()
