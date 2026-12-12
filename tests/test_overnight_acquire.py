import hashlib
import io
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
import zlib

from tools.bolt_acquire import Bolt, read_command
from tools.capture_bolt_gpt import geometry
from tools.check_gpt import HEADER, validate
from tools.remote_chunks import receive
from tools.run_bolt_backup import backup


class UART:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.writes = []

    def write(self, data):
        self.writes.append(data)
        return len(data)

    def read(self, _size):
        return next(self.responses)


def response(body, status=0):
    return body + f"\r\n*** command status = {status}\r\nBOLT> ".encode()


INFO = response(b"Total memory: 3072MB\r\nBoot Device: EMMC\r\n0x06FFC000 - 0x09200000")


class OvernightTests(unittest.TestCase):
    def test_read_scratch_range_and_hash_with_strict_status(self):
        digest = "a" * 64
        port = UART([
            INFO, response(b" 1024 bytes read\r\nEntry address is 0x2800000", 1024),
            response(b"Software SHA:\r\n  " + digest.encode()),
        ])
        log = io.BytesIO()
        bolt = Bolt(port, log)
        bolt.diagnostic("info")
        bolt.load("flash0", 0, 1024)
        self.assertEqual(bolt.checksum(), digest)
        self.assertIn(b"-max=0x400 flash0:", log.getvalue())
        for arguments in (("flash3", 0, 512), ("flash1", 0x200000, 512),
                          ("flash0", 1, 512), ("flash0", 0, 0x400200),
                          ("flash0.Android", 0, 4608)):
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                read_command(*arguments)

    def test_failed_read_halts_without_more_serial_writes(self):
        port = UART([INFO, response(b"could not load", -1)])
        bolt = Bolt(port, io.BytesIO())
        bolt.diagnostic("info")
        with self.assertRaises(RuntimeError):
            bolt.load("flash0", 0, 512)
        with self.assertRaises(RuntimeError):
            bolt.diagnostic("info")
        self.assertEqual(len(port.writes), 2)

    def test_remote_receipt_resumes_with_independent_checksum(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "chunk"
            manifest = root / "manifest.json"
            data = bytes(512)
            digest = hashlib.sha256(data).hexdigest()
            source.write_bytes(data)
            expected = f"512 {digest}"
            with patch("tools.remote_chunks.ssh", return_value=expected) as network:
                receipt = receive("run-1", "flash0", 0, source, digest, manifest)
                receive("run-1", "flash0", 0, source, digest, manifest)
            self.assertEqual([call.args[0] for call in network.call_args_list], ["put", "check", "check"])
            self.assertEqual(json.loads(manifest.read_text())["chunks"][receipt["file"]], receipt)
            self.assertTrue(source.exists())

    def test_gpt_validates_redundancy_and_both_crcs(self):
        disk = bytearray(100 * 512)
        table = bytearray(512)
        table[:16] = bytes([1]) * 16
        struct.pack_into("<QQ", table, 32, 10, 20)
        for current, alternate, index in ((1, 99, 2), (99, 1, 98)):
            header = bytearray(HEADER.pack(
                b"EFI PART", 0x10000, 92, 0, 0, current, alternate, 3, 97,
                bytes([2]) * 16, index, 4, 128, zlib.crc32(table),
            ))
            struct.pack_into("<I", header, 16, zlib.crc32(header))
            disk[current * 512:current * 512 + len(header)] = header
            disk[index * 512:(index + 1) * 512] = table
        self.assertEqual(geometry(disk[512:1024], 1, 100), (1024, 512))
        self.assertEqual(geometry(disk[99 * 512:], 99, 100), (98 * 512, 512))
        self.assertEqual(validate(io.BytesIO(disk), len(disk))["partitions"][0]["start_lba"], 10)
        disk[98 * 512] ^= 1
        with self.assertRaisesRegex(ValueError, "partition-array CRC"):
            validate(io.BytesIO(disk), len(disk))

    def test_orchestrator_keeps_completed_local_chunk_after_upload_failure(self):
        class Board:
            def diagnostic(self, name):
                return b"192.168.77.2 255.255.255.0 gateway not set nameserver not set"

            def load(self, region, offset, size):
                self.loaded = region, offset, size

            def checksum(self):
                return "a" * 64

            def export(self):
                pass

        def fixture(_listener, _peer, target, _size, _digest, **_kwargs):
            target.write_bytes(b"verified against mock BOLT")

        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            board = Board()
            with (
                patch("tools.run_bolt_backup.MIN_FREE", 0),
                patch("tools.run_bolt_backup.accept", side_effect=fixture),
                patch("tools.run_bolt_backup.receive", side_effect=OSError("lost SSH")),
            ):
                with self.assertRaisesRegex(OSError, "lost SSH"):
                    backup(board, None, "run-1", "flash1", work, work / "manifest.json", 1)
            self.assertTrue((work / "flash1-00000000.bin").exists())
            self.assertTrue((work / "flash1-00000000.bin.sha256").exists())
            self.assertFalse((work / "manifest.json").exists())
