#!/usr/bin/env python3
"""Receive exactly one checksum-verified BOLT TFTP upload."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import socket
import struct
import subprocess
import tempfile
import time

NAME = b"fetch-chunk.bin"
MAX_CHUNK = 0x400000
BLOCK = 512


def accept(listener, peer_ip, target, size, digest, interface=None, timeout=40):
    if not 0 < size <= MAX_CHUNK or not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("Receive size or checksum is outside the allowlist")
    if target.exists() or target.is_symlink():
        raise FileExistsError(target)
    deadline = time.monotonic() + timeout
    listener.settimeout(timeout)
    request, peer = listener.recvfrom(1024)
    fields = request[2:].split(b"\0")
    if (peer[0] != peer_ip or not request.startswith(b"\0\2")
            or fields[:2] != [NAME, b"octet"] or fields[-1:] != [b""]):
        raise ValueError("Unexpected TFTP write request")
    payload = bytearray()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as transfer:
        if interface:
            transfer.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, interface.encode() + b"\0")
        transfer.bind((listener.getsockname()[0], 0))
        transfer.connect(peer)
        expected = 1
        ack = struct.pack("!HH", 4, 0)
        transfer.send(ack)
        while time.monotonic() < deadline:
            transfer.settimeout(max(0.01, min(1.0, deadline - time.monotonic())))
            try:
                packet = transfer.recv(BLOCK + 5)
            except TimeoutError:
                transfer.send(ack)
                continue
            if len(packet) < 4 or len(packet) > BLOCK + 4:
                raise ValueError("Invalid TFTP DATA length")
            operation, number = struct.unpack_from("!HH", packet)
            if operation != 3 or number not in (expected - 1, expected):
                raise ValueError("Unexpected TFTP transfer block")
            if number == expected - 1:
                transfer.send(ack)
                continue
            content = packet[4:]
            payload.extend(content)
            if len(payload) > size:
                raise ValueError("TFTP payload exceeded expected size")
            ack = struct.pack("!HH", 4, number)
            if len(content) < BLOCK:
                if len(payload) != size or hashlib.sha256(payload).hexdigest() != digest:
                    raise ValueError("TFTP size or SHA-256 mismatch")
                publish(target, payload)
                transfer.send(ack)
                # Allow a bounded final retransmission if the ACK was lost.
                transfer.settimeout(1)
                try:
                    if transfer.recv(BLOCK + 5) == packet:
                        transfer.send(ack)
                except TimeoutError:
                    pass
                return
            transfer.send(ack)
            expected += 1
    raise TimeoutError("BOLT TFTP transfer timed out")


def publish(path, payload):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".incoming-", delete=False) as tmp:
        temporary = Path(tmp.name)
        try:
            tmp.write(payload)
            tmp.flush()
            os.fsync(tmp.fileno())
            os.link(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", type=Path)
    parser.add_argument("size", type=int)
    parser.add_argument("sha256")
    args = parser.parse_args()
    try:
        from tools.devnet import FETCH, PI, verify

        # Owner-provisioned system socket on standard TFTP port. The process
        # never creates a host-wide listener or changes network configuration.
        verify("eth0", "wlan0")
        with socket.socket(fileno=os.dup(0)) as listener:
            if (listener.getsockname() != (PI, 69)
                    or listener.getsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, 16).rstrip(b"\0")
                    != b"eth0"):
                raise ValueError("Expected the inherited eth0-bound development socket")
            accept(listener, FETCH, args.target, args.size, args.sha256, interface="eth0")
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"TFTP stopped: {exc}\n")



if __name__ == "__main__":
    main()
