"""Native check of fetch-pat.c against phoenix-player's own probe functions."""
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
SHIM = ROOT / "vendor-userspace/desktop/fetch-pat.c"
PLAYER = ROOT / "build/remote-menu/phoenix-player.c"
SAMPLE = ROOT / "private/overnight-dev/stock-pvr-sample.ts"

HARNESS = r"""
#include <stdio.h>
#include <stdlib.h>
enum { NEXUS_VideoCodec_eMpeg2 = 2, NEXUS_VideoCodec_eH264 = 27, NEXUS_VideoCodec_eH265 = 36,
       NEXUS_AudioCodec_eMpeg = 1, NEXUS_AudioCodec_eAacAdts = 2, NEXUS_AudioCodec_eAacPlusLoas = 3,
       NEXUS_AudioCodec_eAc3 = 4, NEXUS_AudioCodec_eAc3Plus = 5 };
struct media { unsigned vpid, vcodec, apid, acodec, arank, pcr; int found; };
size_t fetch_pat_patch(unsigned char *, size_t, size_t, unsigned);
PROBE
static unsigned char b[4 << 20];
int main(int argc, char **argv)
{
    FILE *f = fopen(argv[1], "rb");
    unsigned pmt = (unsigned)atoi(argv[2]), chunk = (unsigned)atoi(argv[3]);
    size_t n = 0, r, skip = 0;
    struct media m = {0};
    while ((r = fread(b + n, 1, chunk, f)) > 0) {
        if (pmt) skip = fetch_pat_patch(b + n, r, skip, pmt);
        n += r;
    }
    probe_buffer(b, n, &m);
    printf("%d %u %u %u %u\n", m.found, m.vpid, m.vcodec, m.apid, m.acodec);
    return 0;
}
"""


@unittest.skipUnless(shutil.which("gcc") and PLAYER.exists() and SAMPLE.exists(), "local sources")
class FetchPatTest(unittest.TestCase):
    def probe(self, pmt, chunk):
        source = PLAYER.read_text()
        start = source.index("static void parse_pmt(")
        end = source.index("static int probe_file(")
        with TemporaryDirectory() as tmp:
            harness = Path(tmp) / "harness.c"
            harness.write_text(HARNESS.replace("PROBE", source[start:end]))
            binary = Path(tmp) / "harness"
            subprocess.run(["gcc", "-O1", "-Wall", "-DFETCH_PAT_TEST", "-o", str(binary),
                            str(harness), str(SHIM)], check=True)
            out = subprocess.run([str(binary), str(SAMPLE), str(pmt), str(chunk)],
                                 check=True, capture_output=True, text=True).stdout
        return [int(x) for x in out.split()]

    def test_stock_sample_needs_and_gets_patch(self):
        self.assertEqual(self.probe(0, 65536)[0], 0)
        # Each read patches whole packets only; the PAT repeats every few hundred packets.
        for chunk in (65536, 100003, 1001, 1 << 20):
            found, vpid, vcodec, apid, acodec = self.probe(0x101, chunk)
            self.assertEqual((found, vpid, vcodec), (1, 0x201, 2), chunk)
            self.assertTrue(apid, chunk)
