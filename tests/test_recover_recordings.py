import os
from pathlib import Path
import tempfile
import unittest

from tools.recover_recordings import catalogue, classify, export, sidecar_candidates, verify
from tools.stage_recovered_media import stage


def packets(packet_bytes=188, scrambled=False):
    header = bytes((0x47, 0, 0x20, 0x90 if scrambled else 0x10))
    if packet_bytes == 192:
        header = b"\0" * 4 + header
    return (header + b"\0" * (packet_bytes - len(header))) * 24


class RecoveryTest(unittest.TestCase):
    def setUp(self):
        self.workspace = tempfile.TemporaryDirectory()
        self.addCleanup(self.workspace.cleanup)
        self.parent = Path(self.workspace.name)
        self.source = self.parent / "source"
        self.source.mkdir()
        (self.source / "season").mkdir()
        (self.source / "season" / "episode").write_bytes(packets())
        (self.source / "index").write_bytes(b"SQLite format 3\x00")
        self.destination = self.parent / "export"

    def test_stage_verified_clear_media_with_owner_label(self):
        export(self.source, self.destination, ["season/episode"])
        playback = self.parent / "playback"
        staged = stage(self.destination, playback, ["season/episode"],
                       {"season/episode": {"title": "Fixture", "index_verified": True}})
        self.assertEqual(staged[0]["file"], "recovered-0001.ts")
        self.assertEqual((playback / "recovered-0001.ts").read_bytes(), packets())
        self.assertIn("Fixture", (playback / "recovered-0001.ts.json").read_text())
        self.assertNotIn("index_verified", (playback / "recovered-0001.ts.json").read_text())

    def test_stage_rejects_changed_media(self):
        export(self.source, self.destination, ["season/episode"])
        media = self.destination / "season/episode"
        media.write_bytes(packets()[:-1] + b"x")
        playback = self.parent / "playback"
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            stage(self.destination, playback, ["season/episode"], {})
        self.assertFalse(playback.exists())

    def test_catalogue_records_unknown_extensions_and_packet_formats(self):
        os.symlink("index", self.source / "alias")
        os.mkfifo(self.source / "pipe")
        report = catalogue(self.source)
        self.assertEqual([entry["path"] for entry in report], ["index", "season/episode"])
        self.assertEqual(report[0]["kind"], "sqlite")
        self.assertEqual(report[1]["kind"], "transport_stream")
        for packet_size in (188, 192, 204):
            self.assertEqual(classify("video", packets(packet_size))[1]["packet_bytes"], packet_size)

    def test_export_readback_and_tamper_detection(self):
        report = export(self.source, self.destination, ["season/episode", "index"])
        self.assertEqual(verify(self.destination), 2)
        self.assertEqual((self.destination / "season" / "episode").read_bytes(), packets())
        self.assertEqual(report["files"][0]["bytes"], len(packets()))
        with self.assertRaises(FileExistsError):
            export(self.source, self.destination, ["index"])
        (self.destination / "season" / "episode").write_bytes(packets(scrambled=True))
        with self.assertRaisesRegex(ValueError, "verification failed"):
            verify(self.destination)

    def test_reject_escape_symlinks_fifos_and_duplicates(self):
        os.symlink("season", self.source / "alias")
        os.mkfifo(self.source / "pipe")
        for paths in (
            ["../outside"], ["index", "index"], ["alias/episode"],
            ["pipe"], [str(self.source / "index")],
        ):
            with self.subTest(paths=paths):
                with self.assertRaises((ValueError, OSError)):
                    export(self.source, self.destination, paths)
                self.assertFalse(self.destination.exists())
        with self.assertRaises(ValueError):
            export(self.source, self.source / "result", ["index"])

    def test_scrambling_flags_require_supported_recovery(self):
        (self.source / "protected.ts").write_bytes(packets(scrambled=True))
        entry = next(item for item in catalogue(self.source) if item["path"] == "protected.ts")
        self.assertGreater(entry["sample_scrambled_packets"], 0)
        with self.assertRaisesRegex(ValueError, "Scrambling flags"):
            export(self.source, self.destination, ["protected.ts"])
        self.assertFalse(self.destination.exists())

    def test_sidecars_must_share_stem_and_directory(self):
        for name in ("season/episode.mpg", "season/episode.mda", "episode.nav"):
            (self.source / name).touch()
        self.assertEqual(sidecar_candidates(catalogue(self.source)), [
            {"media": "season/episode.mpg", "sidecars": ["season/episode.mda"]},
        ])


if __name__ == "__main__":
    unittest.main()
