import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "vendor-userspace/desktop"), str(ROOT)]
from desktop_upload import Uploads  # noqa: E402
import upload_convert  # noqa: E402


class UploadReceiveTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, self.tmp)
        (self.tmp / "JoshBox/recordings").mkdir(parents=True)
        self.started = []
        self.free = [500 << 30]
        self.uploads = Uploads(self.tmp / "JoshBox/uploads", self.tmp / "JoshBox/recordings", "t.tar.gz",
                               "upload_convert.py", token="abc",
                               popen=lambda argv, **k: self.started.append(argv) or type("P", (), {"poll": lambda s: None})(),
                               free=lambda path: self.free[0])

    def test_stores_the_file_and_starts_one_converter(self):
        status, _ = self.uploads.receive("Holiday%20video.mp4", 5, "abc", io.BytesIO(b"12345"))
        self.assertEqual(status, 200)
        stored = list((self.tmp / "JoshBox/uploads/incoming").iterdir())
        self.assertEqual(len(stored), 1)
        self.assertTrue(stored[0].name.endswith("-Holiday video.mp4"))
        self.assertEqual(stored[0].read_bytes(), b"12345")
        self.uploads.receive("b.mkv", 2, "abc", io.BytesIO(b"12"))
        self.assertEqual(len(self.started), 1)  # still running: it picks up the second file

    def test_refusals(self):
        self.assertEqual(self.uploads.receive("a.mp4", 5, "wrong", io.BytesIO(b"12345"))[0], 403)
        self.assertEqual(self.uploads.receive("a.exe", 5, "abc", io.BytesIO(b"12345"))[0], 415)
        self.assertEqual(self.uploads.receive("..%2F..%2Fa.mp4", 5, "abc", io.BytesIO(b"12345"))[0], 200)
        self.assertFalse((self.tmp / "a.mp4").exists())  # the path part is dropped
        self.assertEqual(self.uploads.receive("a.mp4", 10, "abc", io.BytesIO(b"12345"))[0], 400)  # cut short
        self.free[0] = 21 << 30
        self.assertEqual(self.uploads.receive("a.mp4", 1 << 30, "abc", io.BytesIO(b""))[0], 507)
        leftovers = [p.name for p in (self.tmp / "JoshBox/uploads/incoming").iterdir()]
        self.assertFalse([n for n in leftovers if n.endswith(".part")])
        self.assertIn("Upload to JoshBox", self.uploads.page())


class ConvertPlanTest(unittest.TestCase):
    def probe(self, *streams, duration="61.5"):
        return {"streams": [dict(index=i, **s) for i, s in enumerate(streams)], "format": {"duration": duration}}

    def test_keeps_playable_streams(self):
        maps, duration, note = upload_convert.plan(self.probe(
            {"codec_type": "video", "codec_name": "h264"}, {"codec_type": "audio", "codec_name": "aac"},
            {"codec_type": "audio", "codec_name": "opus"}, {"codec_type": "subtitle", "codec_name": "srt"}))
        self.assertEqual(maps, ["-map", "0:0", "-map", "0:1"])
        self.assertEqual(duration, 61500)
        self.assertIn("left out", note)

    def test_refuses_video_the_box_cannot_decode(self):
        with self.assertRaises(ValueError) as caught:
            upload_convert.plan(self.probe({"codec_type": "video", "codec_name": "vp9"}))
        self.assertIn("vp9", str(caught.exception))
        with self.assertRaises(ValueError):
            upload_convert.plan(self.probe({"codec_type": "audio", "codec_name": "aac"}))

    def test_cover_art_is_not_the_video(self):
        maps, _, note = upload_convert.plan(self.probe(
            {"codec_type": "video", "codec_name": "mjpeg", "disposition": {"attached_pic": 1}},
            {"codec_type": "video", "codec_name": "hevc"}, {"codec_type": "audio", "codec_name": "ac3"}))
        self.assertEqual(maps, ["-map", "0:1", "-map", "0:2"])

    def test_titles(self):
        self.assertEqual(upload_convert.safe_title("1a2b3c4d-My Trip: Day 1.mp4"), "My Trip Day 1")
        self.assertEqual(upload_convert.safe_title("1a2b3c4d-....mkv"), "Upload")


if __name__ == "__main__":
    unittest.main()


class UploadListingTest(unittest.TestCase):
    def test_uploads_sit_with_the_other_recordings(self):
        from desktop_media import discover_recordings
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, tmp)
        (tmp / "Uploads").mkdir()
        for name, show in (("Old", "Uploads"), ("New", None)):
            (tmp / f"Uploads/{name}.ts").write_bytes(b"\x47" * 188)
            meta = {"title": name, "channel": "Uploaded"} | ({"show": show} if show else {})
            (tmp / f"Uploads/{name}.ts.json").write_text(json.dumps(meta))
        found = discover_recordings(tmp, recursive=True)
        self.assertEqual(sorted((r.title, r.show) for r in found), [("New", ""), ("Old", "")])
