"""Find a Fetch box that is in factory mode, by its pseudo-random 10.x address.

Two strategies, cheapest first:
  listen()  — watch quietly for any packet from the box (it may announce itself on link-up).
  probe()   — ARP each likely address (factory_address.likely_addresses) and see what answers.

Only listen() and the address maths run today. Active ARP probing needs a raw socket and a
direct or same-subnet link to the box; it is written but gated behind allow_hardware=True and
has not been run against a real box. Nothing here changes the box.
"""
from __future__ import annotations

import socket
import struct
import time

import factory_address


def _checksum_free_arp(src_mac: bytes, src_ip: str, target_ip: str) -> bytes:
    """A raw ARP 'who-has target_ip' request (Ethernet II)."""
    bcast = b"\xff\xff\xff\xff\xff\xff"
    eth = bcast + src_mac + struct.pack("!H", 0x0806)
    arp = struct.pack("!HHBBH", 1, 0x0800, 6, 4, 1)
    arp += src_mac + socket.inet_aton(src_ip)
    arp += b"\x00\x00\x00\x00\x00\x00" + socket.inet_aton(target_ip)
    return eth + arp


def listen(interface: str, seconds: float = 20.0, allow_hardware: bool = False):
    """Watch for an ARP from an unknown 10.x host for `seconds`. Returns (ip, mac) or None.

    Needs a raw socket (root / CAP_NET_RAW). Guarded: pass allow_hardware=True knowingly."""
    if not allow_hardware:
        raise RuntimeError("listen() touches the network card; call with allow_hardware=True")
    sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(0x0806))
    try:
        sock.bind((interface, 0))
        sock.settimeout(1.0)
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            try:
                frame = sock.recv(2048)
            except socket.timeout:
                continue
            if len(frame) < 42:
                continue
            sender_mac = frame[22:28]
            sender_ip = socket.inet_ntoa(frame[28:32])
            if sender_ip.startswith("10."):
                return sender_ip, sender_mac
        return None
    finally:
        sock.close()


def probe(interface: str, src_mac: bytes, src_ip: str, addresses, allow_hardware: bool = False,
          per_batch: int = 64, reply_wait: float = 0.4):
    """ARP each address; return the first that answers as (ip, mac), or None.

    Sends in small batches, then listens briefly for replies, so a near-the-front candidate is
    found fast. Needs a raw socket (root / CAP_NET_RAW) and — because ARP is link-local — a
    direct cable or the same L2 segment as the box. Written faithfully but NOT yet proven against
    a real box (the box test confirms whether discovery reaches the 10.x factory address over the
    home router or only on a direct cable); gated like listen()."""
    if not allow_hardware:
        raise RuntimeError("probe() sends packets; call with allow_hardware=True")
    wanted = {a: True for a in addresses}
    sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(0x0806))
    try:
        sock.bind((interface, 0))
        sock.settimeout(reply_wait)
        batch: list[str] = []
        for target in list(wanted):
            batch.append(target)
            if len(batch) < per_batch:
                continue
            hit = _send_and_listen(sock, interface, src_mac, src_ip, batch, wanted, reply_wait)
            if hit:
                return hit
            batch = []
        if batch:
            return _send_and_listen(sock, interface, src_mac, src_ip, batch, wanted, reply_wait)
        return None
    finally:
        sock.close()


def _send_and_listen(sock, interface, src_mac, src_ip, batch, wanted, reply_wait):
    for target in batch:
        sock.send(_checksum_free_arp(src_mac, src_ip, target))
    deadline = time.monotonic() + reply_wait
    while time.monotonic() < deadline:
        try:
            frame = sock.recv(2048)
        except socket.timeout:
            break
        if len(frame) < 42:
            continue
        opcode = struct.unpack("!H", frame[20:22])[0]
        sender_ip = socket.inet_ntoa(frame[28:32])
        if opcode == 2 and sender_ip in wanted:          # ARP reply from a candidate
            return sender_ip, frame[22:28]
    return None


def dry_run(max_seed: int = 300):
    """What probe() would try, without touching the network — safe to run anywhere."""
    return list(factory_address.likely_addresses(max_seed))


if __name__ == "__main__":
    plan = dry_run()
    print(f"would probe {len(plan)} likely factory addresses, starting with:")
    print("  " + ", ".join(plan[:8]) + ", …")
