import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vendor-userspace/desktop"))
import desktop_stock  # noqa: E402

TS = b"\x47" + b"\x00" * 187


def row(rid, name, start, end, **extra):
    meta = json.dumps({"name": name, "startDate": start, "endDate": end, **extra})
    return f'INSERT INTO recordings(id,meta_data,state) VALUES ("{rid}","{meta.replace(chr(34), chr(34) * 2)}","x");\n'


class StockLibraryTest(unittest.TestCase):
    def test_rows_match_files_by_end_time(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "PVR").mkdir()
            base = 1_700_000_000
            for n, end in ((1, base + 3600), (2, base + 7200), (3, base + 9999)):
                path = root / "PVR" / f"record{n}.mpg"
                path.write_bytes(TS * 3)
                os.utime(path, (end + 20, end + 20))
            (root / "PVR" / "record1.nav").write_bytes(b"x")
            (root / "PVR" / "record2.nav").write_bytes(b"n" * 32)
            (root / "sql_backup_recordings.txt").write_text(
                row(1, "Zebra Show", base * 1000, (base + 3600) * 1000, channelName="ABC",
                    episodeTitle="Pilot")
                + row(2, "Alpha", (base + 3600) * 1000, (base + 7200) * 1000)
                + row(3, "Orphan row", 1000, 2000)
                + "INSERT INTO other VALUES (1);\n")
            found = desktop_stock.stock_recordings(root)
            self.assertEqual([r.title for r in found], ["Alpha", "record3", "Zebra Show: Pilot"])
            zebra = found[2]
            self.assertEqual(zebra.path.name, "record1.mpg")
            self.assertEqual(zebra.duration_ms, 3_600_000)
            self.assertEqual(zebra.channel, "ABC")
            self.assertIsNone(zebra.index)
            self.assertEqual(zebra.show, "Zebra Show")
            self.assertEqual(found[0].index.name, "record2.nav")
            self.assertEqual(zebra.verify(root / "PVR"), zebra.path)

    def test_missing_catalogue_lists_files(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "PVR").mkdir()
            (root / "PVR" / "record7.mpg").write_bytes(TS * 3)
            self.assertEqual([r.title for r in desktop_stock.stock_recordings(root)], ["record7"])


if __name__ == "__main__":
    unittest.main()
