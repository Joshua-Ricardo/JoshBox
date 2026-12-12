#!/usr/bin/env python3
"""Configure the direct Fetch link using a dedicated NetworkManager profile."""
import argparse
import ipaddress
import json
from pathlib import Path
import subprocess
import sys

PROFILE = "JoshBox-direct"
SUBNET = ipaddress.ip_network("192.168.77.0/24")
PI = "192.168.77.1"
FETCH = "192.168.77.2"


def run(*args):
    return subprocess.check_output(args, text=True, timeout=25).strip()


def ip(*args):
    return json.loads(run("ip", "-j", *args))


def flag(path):
    return Path("/proc/sys/net", path).read_text().strip()


def preflight(interface, uplink):
    if interface == uplink:
        raise ValueError("Development link and Wi-Fi must be separate interfaces")
    link, = ip("link", "show", "dev", interface)
    if link.get("master") or link.get("link_type") != "ether":
        raise ValueError("Development link must be a standalone Ethernet interface")
    if run("nmcli", "-g", "GENERAL.TYPE", "device", "show", uplink) != "wifi":
        raise ValueError("Uplink must be a Wi-Fi interface")
    if run("nmcli", "-g", "GENERAL.TYPE", "device", "show", interface) != "ethernet":
        raise ValueError("Development interface must be managed as Ethernet")
    active = run("nmcli", "-g", "GENERAL.CONNECTION", "device", "show", interface)
    profile_active = active == PROFILE
    for route in ip("-4", "route", "show", "table", "all"):
        dest = route.get("dst", "default")
        if dest == "default" or not ipaddress.ip_network(dest, strict=False).overlaps(SUBNET):
            continue
        if profile_active and route.get("dev") == interface:
            continue
        raise ValueError(f"Development subnet overlaps an existing route on {route.get('dev')}")
    if flag("ipv4/ip_forward") != "0" or flag(f"ipv4/conf/{interface}/forwarding") != "0":
        raise ValueError("IPv4 forwarding must be disabled on the host and the development link")
    if flag("ipv6/conf/all/forwarding") != "0" or flag(f"ipv6/conf/{interface}/forwarding") != "0":
        raise ValueError("IPv6 forwarding must be disabled on the host and the development link")
    defaults = ip("-4", "route", "show", "default")
    if not defaults or any(route.get("dev") != uplink for route in defaults):
        raise ValueError("The IPv4 default route must use Wi-Fi")


def verify(interface, uplink):
    preflight(interface, uplink)
    routes = ip("-4", "route", "get", FETCH)
    addresses = [entry for link in ip("-4", "addr", "show", "dev", interface)
                 for entry in link.get("addr_info", ())]
    if {(entry["local"], entry["prefixlen"]) for entry in addresses} != {(PI, 24)}:
        raise ValueError("Expected exactly the designated development IPv4 address")
    if routes[0].get("dev") != interface or routes[0].get("prefsrc") != PI:
        raise ValueError("Unexpected path to Fetch address")
    if flag(f"ipv6/conf/{interface}/disable_ipv6") != "1":
        raise ValueError("IPv6 must be disabled on the development interface")
    if any(link.get("addr_info") for link in ip("-6", "addr", "show", "dev", interface)):
        raise ValueError("Development interface still has an IPv6 address")
    if ip("-6", "route", "show", "table", "all", "dev", interface):
        raise ValueError("Development interface still has an IPv6 route")
    for field in ("IP4.GATEWAY", "IP4.DNS"):
        if run("nmcli", "-g", field, "device", "show", interface) not in ("", "--"):
            raise ValueError(f"Ethernet must have no {field}")
    print(f"{interface}: {PI}/24, no IPv6, no kernel forwarding. Wi-Fi default route via {uplink}.")


def setup(interface, uplink):
    preflight(interface, uplink)
    profiles = run("nmcli", "-g", "NAME", "connection", "show").splitlines()
    created = PROFILE not in profiles
    if created:
        run("nmcli", "connection", "add", "type", "ethernet", "ifname", interface,
            "con-name", PROFILE, "connection.autoconnect", "no", "ipv4.method", "manual",
            "ipv4.addresses", f"{PI}/24", "ipv4.never-default", "yes",
            "ipv6.method", "disabled")
    else:
        for prop, expected in (("connection.interface-name", interface), ("ipv4.method", "manual"),
                               ("ipv4.addresses", f"{PI}/24"), ("ipv6.method", "disabled")):
            if run("nmcli", "-g", prop, "connection", "show", "id", PROFILE) != expected:
                raise ValueError(f"Existing profile has unexpected {prop}")
    try:
        run("nmcli", "--wait", "15", "connection", "up", "id", PROFILE, "ifname", interface)
        verify(interface, uplink)
    except (OSError, ValueError, subprocess.SubprocessError):
        if created:
            run("nmcli", "connection", "delete", "id", PROFILE)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("preflight", "setup", "verify", "rollback"))
    parser.add_argument("--interface", default="eth0")
    parser.add_argument("--uplink", default="wlan0")
    args = parser.parse_args()
    try:
        if args.action == "rollback":
            run("nmcli", "connection", "delete", "id", PROFILE)
        else:
            {"preflight": preflight, "setup": setup, "verify": verify}[args.action](
                args.interface, args.uplink)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        print(f"Development network: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
