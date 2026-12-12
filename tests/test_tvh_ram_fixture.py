import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tools.run_tvh_ram_fixture import check_runtime


class RamTvheadendFixtureTest(unittest.TestCase):
    def test_rejects_runtime_path_outside_manifest_root(self):
        with TemporaryDirectory() as temporary:
            base = Path(temporary)
            root = base / "runtime"
            root.mkdir()
            asset = base / "unrelated"
            asset.write_bytes(b"test")
            digest = hashlib.sha256(asset.read_bytes()).hexdigest()
            (root / "SHA256SUMS").write_text(f"{digest}  ../unrelated\n")
            with self.assertRaisesRegex(ValueError, "Unsafe runtime manifest entry"):
                check_runtime(root)

    def test_verifies_contents_and_required_files(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            entries = ["lib/ld-linux-armhf.so.3", "usr/bin/tvheadend",
                       "usr/share/tvheadend/data/conf/profiles"]
            manifest = root / "SHA256SUMS"
            digest = hashlib.sha256(b"sample").hexdigest()
            manifest.write_text("".join(f"{digest}  {entry}\n" for entry in entries))
            for entry in entries:
                path = root / entry
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"sample")
            check_runtime(root)
            (root / entries[1]).write_bytes(b"modified")
            with self.assertRaisesRegex(ValueError, "Runtime checksum failed"):
                check_runtime(root)
            manifest.write_text(f"{digest}  {entries[0]}\n")
            with self.assertRaisesRegex(ValueError, "manifest does not cover"):
                check_runtime(root)


class DvrOutcomeTest(unittest.TestCase):
    def test_waits_for_missing_or_running_entry(self):
        from tools.run_tvh_ram_fixture import dvr_outcome
        self.assertIsNone(dvr_outcome([], "a"))
        self.assertIsNone(dvr_outcome([{"uuid": "a", "sched_status": "recording"}], "a"))

    def test_returns_completed_entry(self):
        from tools.run_tvh_ram_fixture import dvr_outcome
        row = {"uuid": "a", "sched_status": "completed"}
        self.assertIs(dvr_outcome([row], "a"), row)

    def test_raises_backend_failure_instead_of_timing_out(self):
        from tools.run_tvh_ram_fixture import dvr_outcome
        row = {"uuid": "a", "sched_status": "completedError", "status": "Not enough disk space"}
        with self.assertRaisesRegex(RuntimeError, "Not enough disk space"):
            dvr_outcome([row], "a")
