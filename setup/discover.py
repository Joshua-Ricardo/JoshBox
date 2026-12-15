"""Find a Fetch box that is in factory mode, by its pseudo-random 10.x address.

Two ways, quietest first:

  passive   Watch a packet capture for anything the box sends from a 10.x address (an ARP
            or any IPv4 packet). Capturing needs root, so the setup tool never captures: it
            prints the exact `sudo tcpdump ...` command (tcpdump_command) and only *reads*
            the capture file, unprivileged (watch_pcap). Nothing is sent. Whether a stock box
            in factory mode sends anything on its own is not yet known; the first hardware
            test settles it.

  active    Phoenix's method (EthernetDiscovery.cs, pinned 9b40ee1): ARP "who-has" each
            likely 10.x address from the link-local sender 169.254.254.1 and accept only a
            reply addressed back to this PC. No PC address alias is needed. It needs a raw
            socket (root), so it is a separate, gated command the owner runs knowingly:

                sudo python3 discover.py probe --interface eth0 --go

            Use it only if the passive capture stays silent.

Parsing, packet building and the address maths run in tests; every socket is gated behind
allow_hardware=True. Nothing here changes the box.
"""
from __future__ import annotations

import argparse
import ipaddress
import os
import socket
import struct
import sys
import time

import factory_address

# --- Phoenix facts (EthernetDiscovery.cs, pinned 9b40ee1) ------------------------------------

# The sender address Phoenix puts in its probes: link-local, so no PC address is needed.
PROBE_SENDER_IP = "169.254.254.1"
# Phoenix's pacing: 10 000 probes a second on a cable, 2 000 over Wi-Fi.
PROBES_PER_SECOND = {False: 10_000, True: 2_000}

# What the passive capture keeps: ARP from anyone, and IPv4 sent from a 10.x address.
CAPTURE_FILTER = "arp or (ip and src net 10.0.0.0/8)"

ETH_ARP, ETH_IPV4, ETH_VLAN = 0x0806, 0x0800, 0x8100
LINKTYPE_ETHERNET, LINKTYPE_LINUX_SLL = 1, 113


def is_factory_address(address) -> bool:
    """Phoenix's FactoryAddress.IsAllowed: 10.a.b.c with a, b in 0..253 (not both 0) and
    c in 1..253. Takes a dotted string or a 32-bit int."""
    if isinstance(address, str):
        try:
            value = int(ipaddress.IPv4Address(address.strip()))
        except ipaddress.AddressValueError:
            return False
    else:
        value = int(address)
    return ((value >> 24) == 10 and ((value >> 16) & 255) < 254 and ((value >> 8) & 255) < 254
            and 0 < (value & 255) < 254 and (value & 0x00FFFF00) != 0)


def seed_for(address: str, max_seed: int = 2000):
    """The smallest seed below max_seed that predicts `address`, or None. Evidence for the
    small-seed hypothesis in factory_address.py; never used to reject an address."""
    for seed in range(max_seed):
        if factory_address.address_for_seed(seed) == address:
            return seed
    return None


def mac_text(mac: bytes) -> str:
    return ":".join(f"{b:02x}" for b in mac)


def parse_mac(text: str) -> bytes:
    parts = text.strip().split(":")
    if len(parts) != 6:
        raise ValueError(f"not a MAC address: {text!r}")
    return bytes(int(p, 16) for p in parts)


# --- Active probe packets (Phoenix ArpPackets) ------------------------------------------------

def arp_request(src_mac: bytes, target: str) -> bytes:
    """Phoenix's ArpPackets.Request: a 60-byte broadcast ARP who-has `target`, sender
    169.254.254.1 at `src_mac`."""
    if len(src_mac) != 6:
        raise ValueError("Ethernet MAC required")
    if not is_factory_address(target):
        raise ValueError("factory discovery only probes valid setup addresses")
    frame = bytearray(60)
    frame[0:6] = b"\xff" * 6
    frame[6:12] = src_mac
    frame[12:14] = struct.pack("!H", ETH_ARP)
    frame[14:22] = struct.pack("!HHBBH", 1, ETH_IPV4, 6, 4, 1)
    frame[22:28] = src_mac
    frame[28:32] = socket.inet_aton(PROBE_SENDER_IP)
    frame[38:42] = socket.inet_aton(target)
    return bytes(frame)


def arp_reply(frame: bytes, local_mac: bytes):
    """Phoenix's ArpPackets.Reply: (ip, mac) if `frame` is an ARP reply to one of our probes
    (sent to our MAC, for 169.254.254.1, from a valid factory address), else None."""
    p = frame
    if (len(p) < 42 or p[12:14] != b"\x08\x06" or p[14:16] != b"\x00\x01"
            or p[16:18] != b"\x08\x00" or p[18] != 6 or p[19] != 4 or p[20:22] != b"\x00\x02"):
        return None
    if p[0:6] != local_mac or p[32:38] != local_mac or p[22:28] != p[6:12] or p[22:28] == local_mac:
        return None
    address = socket.inet_ntoa(p[28:32])
    if not is_factory_address(address) or socket.inet_ntoa(p[38:42]) != PROBE_SENDER_IP:
        return None
    return address, bytes(p[22:28])


# --- Passive: what a captured frame says about the box ----------------------------------------

def sighting(frame: bytes, linktype: int = LINKTYPE_ETHERNET, ignore_macs=()):
    """(ip, mac, kind) if `frame` was sent by a host using a factory-style 10.x address, else
    None. kind is "arp" or "ipv4". Frames from `ignore_macs` (this PC) are skipped."""
    if linktype == LINKTYPE_ETHERNET:
        if len(frame) < 14:
            return None
        src_mac = bytes(frame[6:12])
        at, ethertype = 14, struct.unpack("!H", frame[12:14])[0]
        if ethertype == ETH_VLAN and len(frame) >= 18:
            at, ethertype = 18, struct.unpack("!H", frame[16:18])[0]
    elif linktype == LINKTYPE_LINUX_SLL:
        if len(frame) < 16:
            return None
        halen = struct.unpack("!H", frame[4:6])[0]
        src_mac = bytes(frame[6:6 + min(halen, 6)])
        at, ethertype = 16, struct.unpack("!H", frame[14:16])[0]
    else:
        return None
    if src_mac in ignore_macs:
        return None
    body = frame[at:]
    if ethertype == ETH_ARP:
        if len(body) < 28 or body[0:2] != b"\x00\x01" or body[2:4] != b"\x08\x00":
            return None
        ip = socket.inet_ntoa(body[14:18])
        return (ip, bytes(body[8:14]), "arp") if is_factory_address(ip) else None
    if ethertype == ETH_IPV4:
        if len(body) < 20 or body[0] >> 4 != 4:
            return None
        ip = socket.inet_ntoa(body[12:16])
        return (ip, src_mac, "ipv4") if is_factory_address(ip) else None
    return None


class PcapReader:
    """Incremental reader for the classic libpcap format that `tcpdump -w` writes. feed()
    bytes as they arrive (a growing file or a pipe); it returns whole packets as
    (linktype, frame) and keeps a partial record for the next call."""

    def __init__(self):
        self._buf = b""
        self._endian = None
        self.linktype = None

    def feed(self, data: bytes) -> list[tuple[int, bytes]]:
        self._buf += data
        packets = []
        if self._endian is None:
            if len(self._buf) < 24:
                return packets
            magic = self._buf[:4]
            if magic in (b"\xd4\xc3\xb2\xa1", b"\x4d\x3c\xb2\xa1"):
                self._endian = "<"
            elif magic in (b"\xa1\xb2\xc3\xd4", b"\xa1\xb2\x3c\x4d"):
                self._endian = ">"
            else:
                raise ValueError("not a pcap capture (use tcpdump -w, not pcapng)")
            self.linktype = struct.unpack(self._endian + "I", self._buf[20:24])[0] & 0x0FFFFFFF
            self._buf = self._buf[24:]
        while len(self._buf) >= 16:
            captured = struct.unpack(self._endian + "I", self._buf[8:12])[0]
            if captured > 262144:
                raise ValueError("corrupt pcap record")
            if len(self._buf) < 16 + captured:
                break
            packets.append((self.linktype, self._buf[16:16 + captured]))
            self._buf = self._buf[16 + captured:]
        return packets


def pcap_header(linktype: int = LINKTYPE_ETHERNET) -> bytes:
    """A little-endian pcap file header (for tests and hand-made captures)."""
    return struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, linktype)


def pcap_record(frame: bytes, when: float = 0.0) -> bytes:
    seconds = int(when)
    return struct.pack("<IIII", seconds, int((when - seconds) * 1e6), len(frame), len(frame)) + frame


class Sightings:
    """Collects distinct (ip, mac) sightings from pcap bytes, in first-seen order."""

    def __init__(self, ignore_macs=()):
        self._reader = PcapReader()
        self._ignore = tuple(ignore_macs)
        self.found: dict = {}

    def feed(self, chunk: bytes) -> None:
        for linktype, frame in self._reader.feed(chunk):
            hit = sighting(frame, linktype, self._ignore)
            if hit is None:
                continue
            ip, mac, kind = hit
            entry = self.found.setdefault((ip, mac), {"ip": ip, "mac": mac_text(mac),
                                                      "kinds": set(), "count": 0})
            entry["kinds"].add(kind)
            entry["count"] += 1

    def results(self) -> list[dict]:
        return list(self.found.values())


def follow(path: str, seconds: float, poll: float = 0.25, stop=None):
    """Yield byte chunks from a capture file as tcpdump writes it (or stdin for "-"), for up
    to `seconds`. Read-only and unprivileged. `stop(chunk)` returning True ends it early."""
    deadline = time.monotonic() + seconds
    if path == "-":
        stream = sys.stdin.buffer
    else:
        while not os.path.exists(path):
            if time.monotonic() >= deadline:
                return
            time.sleep(poll)
        stream = open(path, "rb")
    try:
        while time.monotonic() < deadline:
            chunk = stream.read1(65536) if path == "-" else stream.read(65536)
            if chunk:
                yield chunk
                if stop and stop(chunk):
                    return
            elif path == "-":
                return
            else:
                time.sleep(poll)
    finally:
        if path != "-":
            stream.close()


def watch_pcap(path: str, seconds: float, ignore_macs=(), first: bool = True) -> list[dict]:
    """Read a capture (a file tcpdump is writing, or "-") for up to `seconds` and return the
    factory-address sightings. With first=True it returns as soon as one is seen."""
    seen = Sightings(ignore_macs)

    def stop(chunk):
        seen.feed(chunk)
        return first and bool(seen.found)

    for _ in follow(path, seconds, stop=stop):
        pass
    return seen.results()


def tcpdump_command(interface: str, out_path: str, user: str | None = None) -> str:
    """The exact capture command for the owner (it needs sudo; this tool never runs it).
    -Z drops tcpdump back to the owner's user so the file stays readable; -U writes each
    packet straight away so the setup tool sees it at once. Nothing is transmitted."""
    user = user or os.environ.get("USER") or "pi"
    return (f"sudo tcpdump -i {interface} -n -U -s 256 -Z {user} -w {out_path} "
            f"'{CAPTURE_FILTER}'")


# --- Raw-socket paths (root; gated) ------------------------------------------------------------

def listen(interface: str, seconds: float = 20.0, allow_hardware: bool = False, ignore_macs=()):
    """Raw-socket passive watch, for a caller that already has CAP_NET_RAW. Returns
    (ip, mac) or None. Gated: pass allow_hardware=True knowingly."""
    if not allow_hardware:
        raise RuntimeError("listen() touches the network card; call with allow_hardware=True")
    sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(0x0003))
    try:
        sock.bind((interface, 0))
        sock.settimeout(1.0)
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            try:
                frame = sock.recv(2048)
            except socket.timeout:
                continue
            hit = sighting(frame, LINKTYPE_ETHERNET, ignore_macs)
            if hit:
                return hit[0], hit[1]
        return None
    finally:
        sock.close()


def probe(interface: str, src_mac: bytes, addresses, allow_hardware: bool = False,
          wireless: bool = False, grace: float = 3.0, progress=None):
    """Phoenix's active search: ARP each address from 169.254.254.1, paced like Phoenix, and
    return the first valid reply as (ip, mac), or None. Needs root and the same Ethernet
    segment as the box (a direct cable, or the same router/switch). Gated."""
    if not allow_hardware:
        raise RuntimeError("probe() sends packets; call with allow_hardware=True")
    rate = PROBES_PER_SECOND[wireless]
    sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(ETH_ARP))
    try:
        sock.bind((interface, 0))
        sock.setblocking(False)

        def drain():
            while True:
                try:
                    frame = sock.recv(2048)
                except (BlockingIOError, InterruptedError):
                    return None
                hit = arp_reply(frame, src_mac)
                if hit:
                    return hit

        start, sent, last_report = time.monotonic(), 0, 0.0
        for target in addresses:
            sock.send(arp_request(src_mac, target))
            sent += 1
            if sent % 256:
                continue
            hit = drain()
            if hit:
                return hit
            delay = sent / rate - (time.monotonic() - start)
            if delay > 0:
                time.sleep(delay)
            if progress and time.monotonic() - start - last_report >= 1:
                last_report = time.monotonic() - start
                progress(sent)
        deadline = time.monotonic() + grace
        while time.monotonic() < deadline:
            hit = drain()
            if hit:
                return hit
            time.sleep(0.05)
        return None
    finally:
        sock.close()


def dry_run(max_seed: int = 300):
    """What probe() would try, without touching the network — safe to run anywhere."""
    return list(factory_address.likely_addresses(max_seed))


def probe_main(argv=None) -> int:
    """`discover.py probe ...`: the owner's last-resort active search (run with sudo)."""
    parser = argparse.ArgumentParser(
        description="Phoenix-style active ARP search for a Fetch box in factory mode (needs root).")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("probe", help="ARP the likely factory addresses (or one --address)")
    p.add_argument("--interface", required=True, help="the PC's port facing the box, e.g. eth0")
    p.add_argument("--address", help="ask only this address, 20 times (Phoenix's Probe)")
    p.add_argument("--max-seed", type=int, default=20000, help="seeds to try (default 20000)")
    p.add_argument("--wifi", action="store_true", help="pace for Wi-Fi (2 000 probes a second)")
    p.add_argument("--go", action="store_true", help="actually send the ARP probes")
    args = parser.parse_args(argv)
    if args.address and not is_factory_address(args.address):
        print(f"{args.address} is not a factory-mode address (10.a.b.c).")
        return 2
    if not args.go:
        what = (f"ask {args.address} 20 times" if args.address
                else f"ARP the addresses from seeds 0..{args.max_seed - 1}")
        print(f"Dry run: would {what} on {args.interface} from {PROBE_SENDER_IP}. "
              "Add --go (as root) to send. Nothing was sent.")
        return 0
    with open(f"/sys/class/net/{args.interface}/address") as handle:
        mac = parse_mac(handle.read())
    hit = None
    if args.address:
        for attempt in range(1, 21):           # Phoenix: 20 tries, about a second each
            print(f"Asking for the box at {args.address} ({attempt} of 20)", flush=True)
            hit = probe(args.interface, mac, [args.address], allow_hardware=True, grace=1.0)
            if hit:
                break
    else:
        print(f"Working out the addresses for {args.max_seed} seeds...")
        targets = list(factory_address.likely_addresses(args.max_seed))
        print(f"Probing {len(targets)} addresses on {args.interface}...")
        hit = probe(args.interface, mac, targets, allow_hardware=True, wireless=args.wifi,
                    progress=lambda n: print(f"  {n} probes sent", flush=True))
    if not hit:
        print("No answer. Check the cable, that the box is in factory mode (wait 2 minutes after")
        print("the remote sequence), and try a larger --max-seed.")
        return 1
    print(f"FOUND the box at {hit[0]} (MAC {mac_text(hit[1])}).")
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 1:
        sys.exit(probe_main())
    plan = dry_run()
    print(f"would probe {len(plan)} likely factory addresses, starting with:")
    print("  " + ", ".join(plan[:8]) + ", ...")
