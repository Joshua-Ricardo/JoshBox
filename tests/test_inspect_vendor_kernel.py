import gzip
import struct
import unittest

from tools.inspect_vendor_kernel import inspect


class VendorKernelTests(unittest.TestCase):
    def test_wrapped_synthetic_zimage_and_config(self):
        config = b"IKCFG_ST" + gzip.compress(b"CONFIG_ARM=y\nCONFIG_MODULES=y\n") + b"IKCFG_ED"
        compressed = gzip.compress(b"Linux version 4.1.20-example (synthetic)\0" + config)
        header = bytearray(64)
        struct.pack_into("<III", header, 36, 0x016F2818, 0, len(header) + len(compressed))
        result = inspect(bytes(512) + header + compressed)
        self.assertEqual(result["offset"], 512)
        self.assertEqual(result["release"], "4.1.20-example")
        self.assertEqual(result["embedded_config"], {"ARM": "y", "MODULES": "y"})

    def test_no_version_claim_for_opaque_image(self):
        self.assertIsNone(inspect(bytes(range(256)) * 10)["release"])


class KernelSlotComparisonTests(unittest.TestCase):
    def test_shared_prefix_padding_and_complete_pages(self):
        from tools.inspect_vendor_kernel import compare_slots

        prefix = b"head" * 1024
        left = prefix + b"a" * 4100 + b"\0" * 100
        right = prefix + b"b" * 4100 + b"\0" * 100
        report = compare_slots(left, right)
        self.assertEqual(report["common_prefix_bytes"], 4096)
        self.assertEqual(report["equal_full_4k_blocks_before_padding"], 1)
        self.assertEqual(report["slots"][0]["last_nonzero_exclusive"], 8196)
        self.assertEqual(report["slots"][1]["zero_tail_bytes"], 100)
