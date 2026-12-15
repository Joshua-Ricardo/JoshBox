"""Offline tests for the Ethernet factory-mode network install: passive discovery (pcap
parsing), Phoenix's ARP probe packets, the temporary PC address, the pre-flight checks and the
NVRAM write, all driven by a fake factory shell. Nothing here opens a socket to a device,
captures packets or needs root."""
import hashlib
import io
import os
import re
import struct
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "setup"))

import discover  # noqa: E402
import factory_session as fs  # noqa: E402
import joshbox_setup  # noqa: E402
import netsetup  # noqa: E402

PC_MAC = bytes.fromhex("dca632000001")
BOX_MAC = bytes.fromhex("0011220a0b0c")
BOX_IP = "10.129.144.179"


def eth(src, dst, ethertype, body):
    return dst + src + struct.pack("!H", ethertype) + body


def arp_body(op, sha, spa, tha, tpa):
    import socket
    return (struct.pack("!HHBBH", 1, 0x0800, 6, 4, op) + sha + socket.inet_aton(spa)
            + tha + socket.inet_aton(tpa))


def ipv4_body(src, dst):
    import socket
    return bytes([0x45, 0]) + b"\x00\x14" + b"\x00" * 8 + socket.inet_aton(src) + socket.inet_aton(dst)


# --- discovery ---------------------------------------------------------------------------------

class FactoryAddressRuleTest(unittest.TestCase):
    def test_phoenix_rule(self):
        self.assertTrue(discover.is_factory_address("10.129.144.179"))
        self.assertTrue(discover.is_factory_address("10.0.1.1"))
        for bad in ("10.0.0.5", "10.254.1.1", "10.1.254.1", "10.1.1.0", "10.1.1.254",
                    "192.168.1.10", "nonsense", "10.1.1"):
            self.assertFalse(discover.is_factory_address(bad), bad)

    def test_seed_hint(self):
        self.assertEqual(discover.seed_for(BOX_IP), 0)
        self.assertIsNone(discover.seed_for("10.1.2.3", max_seed=50))


class ArpProbeTest(unittest.TestCase):
    def test_request_matches_phoenix_layout(self):
        frame = discover.arp_request(PC_MAC, BOX_IP)
        self.assertEqual(len(frame), 60)
        self.assertEqual(frame[0:6], b"\xff" * 6)
        self.assertEqual(frame[6:12], PC_MAC)
        self.assertEqual(frame[12:14], b"\x08\x06")
        self.assertEqual(frame[20:22], b"\x00\x01")          # request
        self.assertEqual(frame[28:32], bytes([169, 254, 254, 1]))
        self.assertEqual(frame[38:42], bytes([10, 129, 144, 179]))

    def test_request_refuses_non_factory_targets(self):
        with self.assertRaises(ValueError):
            discover.arp_request(PC_MAC, "192.168.1.1")

    def reply(self, **change):
        values = dict(dst=PC_MAC, src=BOX_MAC, sha=BOX_MAC, spa=BOX_IP, tha=PC_MAC,
                      tpa=discover.PROBE_SENDER_IP)
        values.update(change)
        return eth(values["src"], values["dst"], 0x0806,
                   arp_body(2, values["sha"], values["spa"], values["tha"], values["tpa"]))

    def test_reply_accepted(self):
        self.assertEqual(discover.arp_reply(self.reply(), PC_MAC), (BOX_IP, BOX_MAC))

    def test_reply_rejections(self):
        for change in ({"dst": b"\xff" * 6}, {"tha": BOX_MAC}, {"tpa": "10.1.1.1"},
                       {"spa": "192.168.1.5"}, {"sha": PC_MAC, "src": PC_MAC},
                       {"sha": bytes(6)}):
            self.assertIsNone(discover.arp_reply(self.reply(**change), PC_MAC), change)


class PassiveCaptureTest(unittest.TestCase):
    def frames(self):
        return [
            eth(PC_MAC, b"\xff" * 6, 0x0806, arp_body(1, PC_MAC, "10.1.1.2", bytes(6), "10.1.1.3")),
            eth(bytes.fromhex("aabbccddeeff"), b"\xff" * 6, 0x0806,
                arp_body(1, bytes.fromhex("aabbccddeeff"), "192.168.1.1", bytes(6), "192.168.1.9")),
            eth(BOX_MAC, b"\xff" * 6, 0x0806, arp_body(1, BOX_MAC, BOX_IP, bytes(6), "10.129.144.1")),
            eth(BOX_MAC, PC_MAC, 0x0800, ipv4_body(BOX_IP, "10.129.144.1")),
        ]

    def test_sighting_kinds_and_filters(self):
        own, router, arp, ip = self.frames()
        self.assertIsNone(discover.sighting(own, ignore_macs=[PC_MAC]))
        self.assertIsNone(discover.sighting(router))
        self.assertEqual(discover.sighting(arp), (BOX_IP, BOX_MAC, "arp"))
        self.assertEqual(discover.sighting(ip), (BOX_IP, BOX_MAC, "ipv4"))

    def test_vlan_and_linux_cooked(self):
        _own, _router, arp, _ip = self.frames()
        tagged = arp[:12] + b"\x81\x00\x00\x05" + arp[12:]
        self.assertEqual(discover.sighting(tagged)[0], BOX_IP)
        sll = struct.pack("!HHH", 0, 1, 6) + BOX_MAC + b"\x00\x00" + b"\x08\x06" + arp[14:]
        self.assertEqual(discover.sighting(sll, discover.LINKTYPE_LINUX_SLL)[0], BOX_IP)

    def test_reader_handles_split_chunks(self):
        data = discover.pcap_header() + b"".join(discover.pcap_record(f) for f in self.frames())
        seen = discover.Sightings(ignore_macs=[PC_MAC])
        for i in range(0, len(data), 7):          # dribble it in like a growing file
            seen.feed(data[i:i + 7])
        [entry] = seen.results()
        self.assertEqual((entry["ip"], entry["mac"], entry["count"]),
                         (BOX_IP, "00:11:22:0a:0b:0c", 2))
        self.assertEqual(entry["kinds"], {"arp", "ipv4"})

    def test_big_endian_capture(self):
        header = struct.pack(">IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1)
        frame = self.frames()[2]
        record = struct.pack(">IIII", 0, 0, len(frame), len(frame)) + frame
        reader = discover.PcapReader()
        self.assertEqual(reader.feed(header + record), [(1, frame)])

    def test_rejects_pcapng(self):
        with self.assertRaises(ValueError):
            discover.PcapReader().feed(b"\x0a\x0d\x0d\x0a" + b"\x00" * 30)

    def test_watch_file_stops_at_first_sighting(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "factory.pcap")
            Path(path).write_bytes(discover.pcap_header()
                                   + b"".join(discover.pcap_record(f) for f in self.frames()))
            found = discover.watch_pcap(path, 5.0, ignore_macs=[PC_MAC])
            self.assertEqual(found[0]["ip"], BOX_IP)

    def test_watch_missing_file_times_out_empty(self):
        self.assertEqual(discover.watch_pcap("/nonexistent/x.pcap", 0.3), [])

    def test_tcpdump_command_is_listen_only(self):
        cmd = discover.tcpdump_command("eth0", "/tmp/f.pcap", user="pi")
        self.assertEqual(cmd, "sudo tcpdump -i eth0 -n -U -s 256 -Z pi -w /tmp/f.pcap "
                              "'arp or (ip and src net 10.0.0.0/8)'")

    def test_raw_socket_paths_are_gated(self):
        with self.assertRaises(RuntimeError):
            discover.listen("eth0")
        with self.assertRaises(RuntimeError):
            discover.probe("eth0", PC_MAC, [BOX_IP])

    def test_probe_cli_dry_run_sends_nothing(self):
        out = io.StringIO()
        with redirect_stdout(out), mock.patch("socket.socket") as sock:
            self.assertEqual(discover.probe_main(["probe", "--interface", "eth0"]), 0)
        sock.assert_not_called()
        self.assertIn("Nothing was sent", out.getvalue())


# --- the temporary PC address ------------------------------------------------------------------

class HostAliasTest(unittest.TestCase):
    def test_phoenix_last_octet_rule(self):
        self.assertEqual(netsetup.host_alias("10.129.144.179"), "10.129.144.178")
        self.assertEqual(netsetup.host_alias("10.1.2.4"), "10.1.2.5")
        self.assertEqual(netsetup.host_alias("10.1.2.1"), "10.1.2.2")
        self.assertEqual(netsetup.host_alias("10.1.2.253"), "10.1.2.252")

    def test_refuses_non_factory(self):
        with self.assertRaises(ValueError):
            netsetup.host_alias("192.168.1.5")

    def test_commands(self):
        add, remove = netsetup.alias_commands("10.1.2.5", "eth0")
        self.assertEqual(add, "sudo ip addr add 10.1.2.5/24 dev eth0")
        self.assertEqual(remove, "sudo ip addr del 10.1.2.5/24 dev eth0")

    def test_network_manager_commands(self):
        add, remove = netsetup.alias_commands("10.1.2.5", "eth0", network_manager=True)
        self.assertEqual(add, "sudo nmcli connection add type ethernet ifname eth0 con-name "
                              "joshbox-factory autoconnect no ipv4.method manual ipv4.addresses "
                              "10.1.2.5/24 ipv6.method disabled && sudo nmcli connection up "
                              "joshbox-factory")
        self.assertEqual(remove, "sudo nmcli connection delete joshbox-factory")
        self.assertEqual(netsetup.parse_nm_devices("wlan0:connected\neth0:unavailable\n"
                                                   "lo:connected (externally)\n"),
                         {"wlan0": "connected", "eth0": "unavailable",
                          "lo": "connected (externally)"})

    IP_OUTPUT = ("1: lo    inet 127.0.0.1/8 scope host lo\\       valid_lft forever\n"
                 "3: wlan0    inet 192.168.1.136/24 brd 192.168.1.255 scope global wlan0\\  x\n")

    def test_parse_ip_addr(self):
        parsed = netsetup.parse_ip_addr(self.IP_OUTPUT)
        self.assertEqual([(n, str(i)) for n, i in parsed],
                         [("lo", "127.0.0.1/8"), ("wlan0", "192.168.1.136/24")])

    def test_conflicts(self):
        home = netsetup.parse_ip_addr(self.IP_OUTPUT)
        self.assertIsNone(netsetup.alias_conflict(BOX_IP, "10.129.144.178", "eth0", home))
        ten = netsetup.parse_ip_addr("2: eth0    inet 10.0.0.5/8 brd 10.255.255.255 scope global eth0\n")
        self.assertIn("overlaps", netsetup.alias_conflict(BOX_IP, "10.129.144.178", "eth1", ten))
        added = netsetup.parse_ip_addr("2: eth0    inet 10.129.144.178/24 scope global eth0\n")
        self.assertIsNone(netsetup.alias_conflict(BOX_IP, "10.129.144.178", "eth0", added))
        self.assertIn("already used",
                      netsetup.alias_conflict(BOX_IP, "10.129.144.178", "eth1", added))

    def test_alias_ready_is_a_local_bind(self):
        self.assertTrue(netsetup.alias_ready("127.0.0.1"))
        self.assertFalse(netsetup.alias_ready("192.0.2.77"))   # TEST-NET; never local

    def test_interfaces_from_sysfs(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name, mac, state, wifi in (("lo", "00:00:00:00:00:00", "unknown", False),
                                           ("eth0", "dc:a6:32:00:00:01", "down", False),
                                           ("wlan0", "dc:a6:32:00:00:02", "up", True)):
                d = Path(tmp, name)
                d.mkdir()
                (d / "address").write_text(mac + "\n")
                (d / "operstate").write_text(state + "\n")
                if wifi:
                    (d / "wireless").mkdir()
            found = netsetup.list_interfaces(tmp)
            self.assertEqual([i["name"] for i in found], ["wlan0", "eth0"])
            self.assertEqual(netsetup.choose_interface(found)["name"], "wlan0")
            self.assertEqual(netsetup.choose_interface(found, "eth0")["name"], "eth0")
            with self.assertRaises(ValueError):
                netsetup.choose_interface(found, "eth9")
            with self.assertRaises(ValueError):
                netsetup.choose_interface([dict(found[1])])


# --- a fake factory shell ----------------------------------------------------------------------

def od(data: bytes) -> str:
    lines = []
    for at in range(0, len(data), 16):
        chunk = data[at:at + 16]
        lines.append(f"{at:07o} " + " ".join(f"{b:03o}" for b in chunk))
    lines.append(f"{len(data):07o}")
    return "\n".join(lines)


RUNTIME_FILES = {"lib/libnexus.so": b"nexus", "tmp/nexus.ko": b"module",
                 "usr/local/bin/nxserver/nxserver": b"server"}
BOOT = "boot flash0.kernel0 'HYBROAD_7252 flash0.kernel0 root=0 rw runlevel=1'\n"


def sums(files: dict) -> str:
    return "".join(f"{hashlib.sha256(v).hexdigest()}  {k}\n" for k, v in files.items())


class FakeBox:
    """Answers the exact commands FactorySession sends, like the stock factory shell would."""

    def __init__(self):
        self.env = {"RUNLEVEL": (0, "4"), "KERNEL": (0, "0"), "ROOTFS": (0, "0"),
                    "MEMCONFIG": (0, fs.MEMORY_LAYOUT), "SERIAL": (1, "x")}
        self.cmdline = "HYBROAD_7252 root=/dev/mmcblk0p9 runlevel=4"
        self.model = "Broadcom BCM97252SSV"
        self.cid = "0123456789abcdef0123456789abcdef"
        self.geometry = dict(fs.RUNTIME_GEOMETRY)
        self.removable = "1"
        self.mounts = ["/dev/mmcblk0p9 /mnt/root0 ext4 ro 0 0",
                       "/dev/sdb1 /mnt/usb/sdb1 vfat rw 0 0"]
        self.has_sha256sum = True
        self.files = {fs.UTILITY: FAKE_UTILITY}
        stick = {"usb-id.txt": b"JOSHBOX_USB_V1\n", "f00.txt": BOOT.encode(),
                 "stage1.sh": b"#!/bin/sh\n", "init.sh": b"#!/bin/sh\n",
                 "stage-runtime.sh": b"#!/bin/sh\n",
                 "runtime.SHA256SUMS": sums(RUNTIME_FILES).encode()}
        stick_sums = sums(stick).encode()
        for name, data in stick.items():
            self.files["/mnt/usb/sdb1/joshbox/" + name] = data
        self.files["/mnt/usb/sdb1/joshbox/SHA256SUMS"] = stick_sums
        self.files["/mnt/usb/sdb1/phoenix/usb-id.txt"] = b"PHOENIX_INSTALLER_USB_V2\n"
        for rel, data in RUNTIME_FILES.items():
            self.files["/mnt/root0/" + fs.runtime_box_path(rel)] = data
        self.sent = []
        self.rebooted = False

    # FactoryTerminal interface
    def run(self, command, seconds=30.0):
        self.sent.append(command)
        q = r"'([^']*)'"
        if command == "cat /proc/cmdline":
            return self.cmdline
        if command.startswith("tr "):
            return self.model
        if command == "cat " + fs.MMC_CID_PATH:
            return self.cid
        for part in fs.NVRAM_PARTITIONS:
            if command == fs.NVRAM_READ.format(part=part):
                return od(fs.build_env(self.env))
        m = re.fullmatch(r"cat /sys/class/block/mmcblk0p9/(start|size)", command)
        if m:
            return self.geometry[m.group(1)]
        if command == "cat /proc/mounts":
            return "\n".join(self.mounts)
        m = re.fullmatch(r"cat /sys/block/(sd[a-z])/removable", command)
        if m:
            return self.removable
        m = re.fullmatch(rf"if \[ -f {q} \]; then cat {q}; fi", command)
        if m:
            return self.files.get(m.group(1), b"").decode().strip()
        m = re.fullmatch(rf"if \[ -f {q} \]; then echo yes; else echo no; fi", command)
        if m:
            return "yes" if m.group(1) in self.files else "no"
        if command.startswith("if command -v sha256sum"):
            return "yes" if self.has_sha256sum else "no"
        m = re.fullmatch(rf"sha256sum {q}", command)
        if m:
            return hashlib.sha256(self.files[m.group(1)]).hexdigest() + "  " + m.group(1)
        if command.startswith(fs._ENV_WRITER):
            name, value = command[len(fs._ENV_WRITER):].split(" ", 1)
            if value.startswith("'"):
                value = value[1:-1].replace("'\"'\"'", "'")
            self.env[name] = (self.env.get(name, (0, ""))[0], value)
            return ""
        if command == "cd /; sync; /sbin/reboot":
            self.rebooted = True
            raise EOFError("factory terminal disconnected")
        raise AssertionError(f"unexpected factory command: {command!r}")

    def read_file(self, path, seconds=60.0):
        self.sent.append("od " + path)
        if path not in self.files:
            raise IOError(f"factory command exited 1: od {path}")
        return self.files[path]

    def close(self):
        pass


FAKE_UTILITY = b"stock-tool"
_REAL_UTILITY_SHA256 = fs.UTILITY_SHA256


def setUpModule():
    # The fake box's env tool is not the real binary; pin its hash for these tests only.
    fs.UTILITY_SHA256 = hashlib.sha256(FAKE_UTILITY).hexdigest()


def tearDownModule():
    fs.UTILITY_SHA256 = _REAL_UTILITY_SHA256


def session_for(box, allow=True):
    return fs.FactorySession(BOX_IP, allow_hardware=allow, terminal=box)


class PureHelpersTest(unittest.TestCase):
    def test_parse_sums_refuses_unsafe_paths(self):
        good = "a" * 64 + "  lib/libnexus.so\n"
        self.assertEqual(fs.parse_sums(good), [("a" * 64, "lib/libnexus.so")])
        for bad in ("a" * 64 + "  /etc/passwd", "a" * 64 + "  ../x", "xyz  lib/a", ""):
            with self.assertRaises(ValueError):
                fs.parse_sums(bad)

    def test_runtime_paths_follow_stage_runtime(self):
        self.assertEqual(fs.runtime_box_path("lib/libnxclient.so"), "local/lib/libnxclient.so")
        self.assertEqual(fs.runtime_box_path("tmp/nexus.ko"), "local/lib/modules/nexus.ko")
        self.assertEqual(fs.runtime_box_path("usr/local/bin/nxserver/sage_bl.bin"),
                         "local/bin/nxserver/sage_bl.bin")
        with self.assertRaises(ValueError):
            fs.runtime_box_path("etc/passwd")

    def test_stage_runtime_still_reads_what_we_check(self):
        script = (Path(__file__).resolve().parents[1]
                  / "vendor-userspace/remote/stage-runtime.sh").read_text()
        self.assertIn("block=/dev/" + fs.RUNTIME_PARTITION, script)
        for key, value in fs.RUNTIME_GEOMETRY.items():
            self.assertIn(f"mmcblk0p9/{key})\" = {value}", script)
        self.assertIn('dump /local/lib/modules/nexus.ko $t/tmp/nexus.ko', script)
        self.assertIn('rdump /local/bin/nxserver $t/usr/local/bin/', script)

    def test_memory_layout_matches_the_payload_kernel_args(self):
        text = (Path(__file__).resolve().parents[1] / "tools/build_usb_payload.py").read_text()
        vmalloc, bmem = fs.MEMORY_LAYOUT.split(" ", 1)
        self.assertIn(vmalloc + " ", text)
        self.assertIn(bmem, text)

    def test_mounts_and_runtime_root(self):
        mounts = fs.parse_mounts("/dev/sda1 /mnt/my\\040stick vfat rw 0 0\n"
                                 "/dev/root / ext4 ro 0 0\n")
        self.assertEqual(mounts[0][1], "/mnt/my stick")
        self.assertEqual(fs.runtime_root(mounts, "root=/dev/mmcblk0p9 runlevel=4"), "/")
        self.assertIsNone(fs.runtime_root(mounts, "root=/dev/mmcblk0p10"))
        self.assertEqual(fs.stick_mounts(fs.parse_mounts("/dev/sdb1 /mnt/usb/sdb1 vfat rw 0 0\n"
                                                         "/dev/sdc1 /media/x vfat rw 0 0\n")),
                         [("/dev/sdb1", "/mnt/usb/sdb1")])

    def test_slot_rules(self):
        env = {"KERNEL": (0, "0"), "ROOTFS": (0, "0"), "MEMCONFIG": (0, fs.MEMORY_LAYOUT)}
        self.assertIsNone(fs.slot_problem(env))
        self.assertIn("slot 1/1", fs.slot_problem(dict(env, KERNEL=(0, "1"), ROOTFS=(0, "1"))))
        self.assertIn("slot selection", fs.slot_problem(dict(env, KERNEL=(0, "2"))))
        self.assertIn("memory layout", fs.slot_problem(dict(env, MEMCONFIG=(0, "vmalloc=1m"))))


class InspectTest(unittest.TestCase):
    def test_happy_path(self):
        box = FakeBox()
        review = session_for(box).inspect()
        self.assertEqual((review["kernel"], review["rootfs"]), ("0", "0"))
        self.assertTrue(review["startup_absent"])
        self.assertNotIn("env", review)          # the NVRAM dump is never put in the review

    def test_refusals(self):
        cases = [("cmdline", "runlevel=1"), ("model", "Other board"), ("cid", "zz")]
        for attr, value in cases:
            box = FakeBox()
            setattr(box, attr, value)
            with self.assertRaises(fs.UnsupportedBox):
                session_for(box).inspect()
        for change in ({"KERNEL": (0, "1")}, {"MEMCONFIG": (0, "x")}, {"RUNLEVEL": (0, "1")}):
            box = FakeBox()
            box.env.update(change)
            with self.assertRaises(fs.UnsupportedBox) as caught:
                session_for(box).inspect()
            self.assertIn("Nothing was changed", str(caught.exception))
        self.assertFalse(any(c.startswith(fs._ENV_WRITER) for c in box.sent))


class PreflightTest(unittest.TestCase):
    def run_preflight(self, box, **kw):
        session = session_for(box)
        session.inspect()
        return session, session.preflight(**kw)

    def test_happy_path(self):
        box = FakeBox()
        _session, report = self.run_preflight(box)
        self.assertEqual(report["stick"], {"device": "/dev/sdb1", "mount": "/mnt/usb/sdb1"})
        self.assertEqual(report["runtime"], "ok (3 files)")
        self.assertFalse(any(c.startswith(fs._ENV_WRITER) for c in box.sent))

    def test_host_side_hash_when_box_has_no_sha256sum(self):
        box = FakeBox()
        box.has_sha256sum = False
        _session, report = self.run_preflight(box)
        self.assertEqual(report["runtime"], "ok (3 files)")
        self.assertIn("od /mnt/root0/local/lib/libnexus.so", box.sent)

    def expect_refusal(self, box, text, **kw):
        with self.assertRaises(fs.UnsupportedBox) as caught:
            self.run_preflight(box, **kw)
        self.assertIn(text, str(caught.exception))
        self.assertFalse(any(c.startswith(fs._ENV_WRITER) for c in box.sent))

    def test_wrong_env_tool(self):
        box = FakeBox()
        fs_sha = fs.UTILITY_SHA256
        self.addCleanup(setattr, fs, "UTILITY_SHA256", fs_sha)
        fs.UTILITY_SHA256 = "0" * 64
        self.expect_refusal(box, "settings tool")

    def test_runtime_mismatch(self):
        box = FakeBox()
        box.files["/mnt/root0/local/lib/libnexus.so"] = b"other firmware"
        self.expect_refusal(box, "lib/libnexus.so")

    def test_runtime_missing_file(self):
        box = FakeBox()
        del box.files["/mnt/root0/local/bin/nxserver/nxserver"]
        self.expect_refusal(box, "nxserver (missing)")

    def test_runtime_unreadable_needs_explicit_flag(self):
        box = FakeBox()
        box.mounts = box.mounts[1:]
        box.cmdline = "HYBROAD_7252 runlevel=4"
        self.expect_refusal(box, "not mounted")
        box = FakeBox()
        box.mounts = box.mounts[1:]
        box.cmdline = "HYBROAD_7252 runlevel=4"
        _session, report = self.run_preflight(box, allow_unverified_runtime=True)
        self.assertEqual(report["runtime"], "unverified")

    def test_no_stick(self):
        box = FakeBox()
        box.mounts = box.mounts[:1]
        self.expect_refusal(box, "REAR USB")

    def test_two_sticks(self):
        box = FakeBox()
        box.mounts.append("/dev/sdc1 /mnt/usb/sdc1 vfat rw 0 0")
        for rel, data in list(box.files.items()):
            if rel.startswith("/mnt/usb/sdb1/"):
                box.files[rel.replace("sdb1", "sdc1")] = data
        self.expect_refusal(box, "more than one")

    def test_stick_not_partition_one_of_removable(self):
        box = FakeBox()
        box.removable = "0"
        self.expect_refusal(box, "removable")

    def test_stick_readback_mismatch(self):
        box = FakeBox()
        box.files["/mnt/usb/sdb1/joshbox/stage1.sh"] = b"corrupt"
        self.expect_refusal(box, "stage1.sh")

    def test_stick_differs_from_host_payload(self):
        self.expect_refusal(FakeBox(), "SHA256SUMS differ",
                            expected_stick_sums="b" * 64 + "  f00.txt\n")

    def test_wrong_geometry(self):
        box = FakeBox()
        box.geometry["size"] = "1"
        self.expect_refusal(box, "storage layout")


class InstallTest(unittest.TestCase):
    def ready(self, box):
        session = session_for(box)
        session.inspect()
        session.preflight()
        return session

    def test_writes_runlevel_then_robust_startup_and_reboots(self):
        box = FakeBox()
        result = self.ready(box).install(joshbox_setup.STARTUP_ROBUST)
        writes = [c for c in box.sent if c.startswith(fs._ENV_WRITER)]
        self.assertEqual(writes, fs.FactorySession.write_commands(joshbox_setup.STARTUP_ROBUST))
        self.assertEqual(box.env["RUNLEVEL"], (0, "1"))
        self.assertEqual(box.env["STARTUP"], (0, joshbox_setup.STARTUP_ROBUST))
        self.assertEqual(box.env["SERIAL"], (1, "x"))          # everything else untouched
        self.assertTrue(box.rebooted and result["rebooted"])

    def test_needs_preflight_and_allow(self):
        box = FakeBox()
        session = session_for(box)
        session.inspect()
        with self.assertRaises(RuntimeError):
            session.install("x")
        with self.assertRaises(RuntimeError):
            fs.FactorySession(BOX_IP, terminal=box).install("x")

    def test_refuses_if_settings_changed_since_check(self):
        box = FakeBox()
        session = self.ready(box)
        box.env["STARTUP"] = (0, "something else")
        with self.assertRaises(fs.UnsupportedBox):
            session.install(joshbox_setup.STARTUP_ROBUST)
        self.assertFalse(any(c.startswith(fs._ENV_WRITER) for c in box.sent))

    def test_refuses_if_identity_changed(self):
        box = FakeBox()
        session = self.ready(box)
        box.cid = "f" * 32
        with self.assertRaises(fs.UnsupportedBox):
            session.install(joshbox_setup.STARTUP_ROBUST)

    def test_readback_failure_stops_before_startup(self):
        box = FakeBox()
        session = self.ready(box)
        original = box.run

        def lossy(command, seconds=30.0):
            out = original(command, seconds)
            if command.endswith("-env RUNLEVEL 1"):
                box.env["RUNLEVEL"] = (0, "4")       # the write did not stick
            return out
        box.run = lossy
        with self.assertRaises(IOError):
            session.install(joshbox_setup.STARTUP_ROBUST)
        self.assertNotIn("STARTUP", box.env)


# --- the CLI flow --------------------------------------------------------------------------------

def run_cli(argv, answers=()):
    replies = list(answers)
    out = io.StringIO()

    def fake_ask(prompt):
        out.write(prompt + "\n")
        if not replies:
            raise AssertionError(f"unexpected prompt: {prompt}")
        return replies.pop(0)
    with redirect_stdout(out), mock.patch.object(joshbox_setup, "ask", fake_ask), \
            mock.patch.object(fs.FactoryTerminal, "__init__",
                              side_effect=AssertionError("tried to connect")):
        rc = joshbox_setup.main(argv)
    return rc, out.getvalue()


class CliTest(unittest.TestCase):
    def test_default_startup_is_robust(self):
        self.assertEqual(joshbox_setup.STARTUP_ROBUST,
                         "waitusb -t=10 && batch -fatfs usbdisk0:joshbox/f00.txt || "
                         "batch -fatfs usbdisk1:joshbox/f00.txt || "
                         "batch -fatfs usbdisk2:joshbox/f00.txt")
        args = joshbox_setup.main.__globals__["argparse"].Namespace(only_joshbox=False)
        self.assertEqual(joshbox_setup.startup_for(args)[0], joshbox_setup.STARTUP_ROBUST)

    def test_wizard_has_no_only_joshbox(self):
        with self.assertRaises(SystemExit), redirect_stdout(io.StringIO()), \
                mock.patch("sys.stderr", io.StringIO()):
            joshbox_setup.main(["wizard", "--only-joshbox"])

    def test_wizard_dry_run_asks_nothing_and_touches_nothing(self):
        rc, out = run_cli(["wizard"])
        self.assertEqual(rc, 0)
        self.assertIn("sudo tcpdump", out)
        self.assertIn("sudo ip addr add", out)

    def test_install_and_check_dry_runs(self):
        for cmd in (["install"], ["check"]):
            rc, out = run_cli(cmd)
            self.assertEqual(rc, 0)
            self.assertIn("Dry run", out)

    def test_install_go_needs_a_factory_address(self):
        for argv in (["install", "--go"], ["install", "--go", "--address", "192.168.1.5"]):
            rc, out = run_cli(argv)
            self.assertEqual(rc, 2)
            self.assertIn("Nothing was touched", out)

    def test_install_go_without_alias_stops_before_connecting(self):
        with mock.patch.object(joshbox_setup, "pick_interface", return_value={"name": "eth0"}), \
                mock.patch.object(netsetup, "current_addresses", return_value=[]), \
                mock.patch.object(netsetup, "nm_manages", return_value=False), \
                mock.patch.object(netsetup, "alias_ready", return_value=False):
            rc, out = run_cli(["install", "--go", "--address", BOX_IP])
        self.assertEqual(rc, 2)
        self.assertIn("sudo ip addr add 10.129.144.178/24 dev eth0", out)

    def test_install_flow_checks_then_asks_then_writes(self):
        box = FakeBox()
        real = fs.FactorySession

        def factory(ip, **kw):
            kw.pop("source"), kw.pop("transcript")
            return real(ip, terminal=box, **kw)
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(joshbox_setup, "pick_interface", return_value={"name": "eth0"}), \
                mock.patch.object(netsetup, "current_addresses", return_value=[]), \
                mock.patch.object(netsetup, "nm_manages", return_value=False), \
                mock.patch.object(netsetup, "alias_ready", return_value=True), \
                mock.patch.object(fs, "FactorySession", side_effect=factory):
            rc, out = run_cli(["install", "--go", "--address", BOX_IP, "--log-dir", tmp],
                              answers=["no"])
            self.assertEqual(rc, 1)
            self.assertIn("All checks passed", out)
            self.assertNotIn("STARTUP", box.env)
            self.assertTrue((Path(tmp) / "original-device.json").exists())
            rc, out = run_cli(["install", "--go", "--address", BOX_IP, "--log-dir", tmp],
                              answers=["INSTALL"])
        self.assertEqual(rc, 0)
        self.assertEqual(box.env["STARTUP"][1], joshbox_setup.STARTUP_ROBUST)

    def test_network_command_prints_exact_sudo(self):
        with mock.patch.object(joshbox_setup, "pick_interface", return_value={"name": "eth0"}), \
                mock.patch.object(netsetup, "current_addresses", return_value=[]), \
                mock.patch.object(netsetup, "nm_manages", return_value=False):
            rc, out = run_cli(["network", "--address", BOX_IP])
        self.assertEqual(rc, 1)
        self.assertIn("sudo ip addr add 10.129.144.178/24 dev eth0", out)
        self.assertIn("sudo ip addr del 10.129.144.178/24 dev eth0", out)

    def test_find_reads_a_capture(self):
        frame = eth(BOX_MAC, b"\xff" * 6, 0x0806, arp_body(1, BOX_MAC, BOX_IP, bytes(6), "10.129.144.1"))
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "f.pcap")
            Path(path).write_bytes(discover.pcap_header() + discover.pcap_record(frame))
            rc, out = run_cli(["find", "--pcap", path, "--seconds", "0.5", "--interface", "eth0"])
        self.assertEqual(rc, 0)
        self.assertIn(BOX_IP, out)
        self.assertIn("matches seed 0", out)

    def test_wizard_go_walks_step_by_step(self):
        box = FakeBox()
        real = fs.FactorySession
        frame = eth(BOX_MAC, b"\xff" * 6, 0x0806, arp_body(1, BOX_MAC, BOX_IP, bytes(6), "10.129.144.1"))

        def factory(ip, **kw):
            kw.pop("source"), kw.pop("transcript")
            return real(ip, terminal=box, **kw)
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "factory.pcap").write_bytes(discover.pcap_header() + discover.pcap_record(frame))
            with mock.patch.object(joshbox_setup, "pick_interface",
                                   return_value={"name": "eth0", "wireless": False, "up": False}), \
                    mock.patch.object(netsetup, "list_interfaces", return_value=[]), \
                    mock.patch.object(netsetup, "current_addresses", return_value=[]), \
                mock.patch.object(netsetup, "nm_manages", return_value=False), \
                    mock.patch.object(netsetup, "alias_ready", return_value=True), \
                    mock.patch.object(fs, "FactorySession", side_effect=factory):
                rc, out = run_cli(["wizard", "--go", "--log-dir", tmp, "--listen-seconds", "1"],
                                  answers=["", "", "", "", "", "INSTALL"])
        self.assertEqual(rc, 0, out)
        for text in ("Now plug the stick into the box's REAR USB port", "sudo tcpdump -i eth0",
                     "Press Enter as soon as you've pressed Red", f"[{BOX_IP}]",
                     "sudo ip addr add 10.129.144.178/24 dev eth0", "All checks passed",
                     "sudo ip addr del 10.129.144.178/24 dev eth0"):
            self.assertIn(text, out)
        self.assertEqual(box.env["STARTUP"][1], joshbox_setup.STARTUP_ROBUST)

    def test_wizard_go_can_stop_at_the_first_prompt(self):
        with tempfile.TemporaryDirectory() as tmp:
            rc, out = run_cli(["wizard", "--go", "--log-dir", tmp], answers=["q"])
        self.assertEqual(rc, 1)

    def test_stick_ready(self):
        with tempfile.TemporaryDirectory() as tmp:
            stick = Path(tmp)
            self.assertIn("phoenix/usb-id.txt", joshbox_setup.stick_ready(stick))
            (stick / "phoenix").mkdir()
            (stick / "phoenix/usb-id.txt").write_text("PHOENIX_INSTALLER_USB_V2\n")
            (stick / "joshbox").mkdir()
            (stick / "joshbox/usb-id.txt").write_text("JOSHBOX_USB_V1\n")
            self.assertIn("joshbox/f00.txt", joshbox_setup.stick_ready(stick))
            for name in fs.STICK_BOOT_FILES + ("SHA256SUMS",):
                (stick / "joshbox" / name).write_text("x")
            (stick / "joshbox/usb-id.txt").write_text("JOSHBOX_USB_V1\n")
            self.assertIsNone(joshbox_setup.stick_ready(stick))


if __name__ == "__main__":
    unittest.main()
