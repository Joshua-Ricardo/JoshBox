import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
import factory_address  # noqa: E402


class FactoryAddressTest(unittest.TestCase):
    def test_matches_the_glibc_reference(self):
        factory_address._self_test()  # raises on mismatch
        self.assertEqual(factory_address.address_for_seed(2), "10.226.67.98")

    def test_small_seeds_first_and_deduplicated(self):
        got = list(factory_address.likely_addresses(8))
        self.assertEqual(got[0], "10.129.144.179")
        self.assertEqual(len(got), len(set(got)))          # no repeats
        self.assertNotIn("10.129.144.179", got[1:])        # seed 0 and 1 collapse to one
        for address in got:
            parts = address.split(".")
            self.assertEqual(parts[0], "10")
            self.assertTrue(all(0 <= int(p) <= 253 for p in parts[1:]))
            self.assertNotEqual((parts[1], parts[2]), ("0", "0"))
            self.assertNotEqual(parts[3], "0")


if __name__ == "__main__":
    unittest.main()
