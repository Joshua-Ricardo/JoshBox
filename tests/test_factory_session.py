"""Tests for the factory-mode install logic that need no box: NVRAM parse/verify round-trips,
the exact write commands, shell quoting, octal decoding, and that every hardware entry point
refuses unless hardware is explicitly allowed."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "setup"))

import factory_session as fs  # noqa: E402


class QuotingTest(unittest.TestCase):
    def test_plain(self):
        self.assertEqual(fs.quote("RUNLEVEL"), "'RUNLEVEL'")

    def test_embedded_single_quote(self):
        # a' b  ->  'a'"'"' b'
        self.assertEqual(fs.quote("a' b"), "'a'\"'\"' b'")

    def test_startup_value_quotes_once(self):
        value = "waitusb -t=10 && batch -fatfs usbdisk0:joshbox/f00.txt"
        self.assertEqual(fs.quote(value), "'" + value + "'")


class NvramRoundTripTest(unittest.TestCase):
    def setUp(self):
        self.records = {
            "RUNLEVEL": (0, "4"),
            "KERNEL": (0, "0"),
            "ROOTFS": (0, "0"),
            "STARTUP": (2, "waitusb -t=10 && batch -fatfs usbdisk0:joshbox/f00.txt"),
        }

    def test_build_then_parse_is_identity(self):
        blob = fs.build_env(self.records)
        self.assertEqual(fs.parse_env(blob), self.records)

    def test_block_is_full_size(self):
        self.assertEqual(len(fs.build_env(self.records)), 2560)

    def test_flags_preserved(self):
        self.assertEqual(fs.parse_env(fs.build_env(self.records))["STARTUP"][0], 2)

    def test_bad_checksum_rejected(self):
        blob = bytearray(fs.build_env(self.records))
        blob[200] ^= 0xFF  # corrupt a value byte without fixing the checksum
        with self.assertRaises(ValueError):
            fs.parse_env(bytes(blob))

    def test_bad_header_rejected(self):
        blob = bytearray(fs.build_env(self.records))
        blob[4] ^= 0xFF  # break sum+inverse == 0xffffffff
        with self.assertRaises(ValueError):
            fs.parse_env(bytes(blob))

    def test_short_block_rejected(self):
        with self.assertRaises(ValueError):
            fs.parse_env(b"\x00" * 100)

    def test_missing_terminator_rejected(self):
        # Hand-build a block whose sized region has no trailing zero.
        body = bytes((1, len("A=1") + 1, 0)) + b"A=1"  # no terminator
        import struct
        out = bytearray(2560)
        checksum = sum(body) & 0xFFFFFFFF
        struct.pack_into("<III", out, 0, checksum, (~checksum) & 0xFFFFFFFF, len(body))
        out[160:160 + len(body)] = body
        with self.assertRaises(ValueError):
            fs.parse_env(bytes(out))


class OctalDecodeTest(unittest.TestCase):
    def test_decodes_od_output(self):
        # `od -v -b` style: an octal offset, then 3-digit octal bytes.
        text = "0000000 110 145 154 154 157\n0000005 012\n0000006\n"
        self.assertEqual(fs._octal(text), b"Hello\n")

    def test_rejects_non_octal(self):
        with self.assertRaises(ValueError):
            fs._octal("0000000 1a0\n")


class WriteCommandsTest(unittest.TestCase):
    def test_order_and_content(self):
        value = fs_startup = "waitusb -t=10 && batch -fatfs usbdisk0:joshbox/f00.txt"
        cmds = fs.FactorySession.write_commands(value)
        self.assertEqual(len(cmds), 2)
        self.assertTrue(cmds[0].endswith("-env RUNLEVEL 1"))      # RUNLEVEL first
        self.assertIn(fs.UTILITY, cmds[0])
        self.assertIn("-env STARTUP '" + fs_startup + "'", cmds[1])

    def test_uses_the_pinned_utility_and_lib_path(self):
        cmds = fs.FactorySession.write_commands("x")
        self.assertIn("LD_LIBRARY_PATH=/lib:/usr/lib:/home/hybroad/lib", cmds[0])
        self.assertTrue(cmds[0].startswith("LD_PRELOAD= "))


class HardwareGateTest(unittest.TestCase):
    def test_terminal_refuses_without_allow(self):
        with self.assertRaises(RuntimeError):
            fs.FactoryTerminal("10.0.0.1", allow_hardware=False)

    def test_install_refuses_without_allow(self):
        session = fs.FactorySession("10.0.0.1")  # allow_hardware defaults False
        session.review = {"startup": None}
        with self.assertRaises(RuntimeError):
            session.install("whatever")

    def test_constants_are_the_pinned_phoenix_values(self):
        self.assertEqual(fs.UTILITY, "/home/hybroad/bin/yuxing-utility.elf")
        self.assertEqual(fs.UTILITY_SHA256,
                         "ea990fceb3b6d41412fda8e739bf0ec39bbab05ce9158e41668864a859b318b4")
        self.assertEqual(fs.SUPPORTED_MODEL, "BCM97252SSV")


if __name__ == "__main__":
    unittest.main()
