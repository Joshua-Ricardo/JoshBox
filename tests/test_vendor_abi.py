import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools.vendor_abi import inspect


class VendorABITests(unittest.TestCase):
    def test_reports_loader_and_imported_versions(self):
        output = """  Class: ELF32
  Data: 2's complement, little endian
  Type: DYN
  Machine: ARM
  Flags: 0x5000400, Version5 EABI, hard-float ABI
      [Requesting program interpreter: /lib/ld-linux-armhf.so.3]
 0x00000001 (NEEDED) Shared library: [libc.so.6]
Version definition section '.gnu.version_d' contains 1 entry:
  0x0010: Rev: 1 Name: EXPORTED_ONLY
Version needs section '.gnu.version_r' contains 1 entry:
  0x0040: Name: GLIBC_2.18
  0x0050: Name: GLIBC_2.4
  Tag_CPU_arch: v7
  Tag_ABI_VFP_args: VFP registers
"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "example")
            path.touch()
            with patch("tools.vendor_abi.subprocess.run") as readelf:
                readelf.return_value = subprocess.CompletedProcess([], 0, stdout=output)
                result = inspect(path)
                self.assertEqual(result["interpreter"], "/lib/ld-linux-armhf.so.3")
                self.assertEqual(result["needed"], ["libc.so.6"])
                self.assertEqual(result["symbol_versions_needed"], ["GLIBC_2.18", "GLIBC_2.4"])
                self.assertEqual(result["vfp_args"], "VFP registers")
                self.assertEqual(readelf.call_args.args[0][0], "readelf")

    def test_rejects_directory_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, "regular file"):
                inspect(Path(tmp))
