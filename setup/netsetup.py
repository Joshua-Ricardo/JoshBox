"""Get a Linux PC (the Pi) onto a factory-mode Fetch box's 10.x network, without root.

A box in factory mode sits on a pseudo-random 10.a.b.c/24 address. A PC on a home network
(192.168.x.x) has no route there, so a Telnet connection would go to the default gateway and
time out. Phoenix fixes this with its TemporaryIPv4 class (EthernetTransport.cs, pinned
9b40ee1): it adds 10.a.b.(c^1)/24 to the chosen adapter, waits until it can bind to it, binds
the Telnet socket to that address, and removes it afterwards.

Adding an address needs root, and this tool never runs as root. So it does what Phoenix does,
split in two:

  * it works out the same temporary address (host_alias) and prints the exact
    `sudo ip addr add ...` / `sudo ip addr del ...` commands for the owner to run;
  * it checks, unprivileged, that the address is really there (alias_ready: Phoenix's
    "Bindable" test, a bind() that sends nothing) and that it cannot clash with an address
    the PC already uses (alias_conflict).

Nothing in this module changes the PC or sends a packet. Linux only (it reads /sys/class/net
and `ip -o -4 addr show`).
"""
from __future__ import annotations

import ipaddress
import socket
import subprocess
from pathlib import Path

import discover


def host_alias(box_ip: str) -> str:
    """Phoenix's temporary PC address for a box at `box_ip`: the same /24, last number
    flipped in its lowest bit (1 -> 2 and 254 -> 253, as Phoenix does)."""
    if not discover.is_factory_address(box_ip):
        raise ValueError(f"{box_ip} is not a factory-mode address (10.a.b.c)")
    parts = [int(p) for p in box_ip.split(".")]
    last = parts[3]
    last = 2 if last == 1 else 253 if last == 254 else last ^ 1
    if last in (0, 255):
        raise ValueError("cannot choose a temporary factory address")
    return ".".join(str(p) for p in parts[:3] + [last])


NM_PROFILE = "joshbox-factory"


def alias_commands(alias: str, interface: str, network_manager: bool = False) -> tuple[str, str]:
    """(add, remove): the exact commands the owner runs.

    Plain `ip addr` by default (gone on reboot). When NetworkManager manages the port (as on
    Raspberry Pi OS), it can flush a hand-added address when its own DHCP attempt on that
    port gives up, so use a temporary NetworkManager profile instead; `remove` deletes it."""
    if network_manager:
        return (f"sudo nmcli connection add type ethernet ifname {interface} con-name {NM_PROFILE} "
                f"autoconnect no ipv4.method manual ipv4.addresses {alias}/24 ipv6.method disabled"
                f" && sudo nmcli connection up {NM_PROFILE}",
                f"sudo nmcli connection delete {NM_PROFILE}")
    return (f"sudo ip addr add {alias}/24 dev {interface}",
            f"sudo ip addr del {alias}/24 dev {interface}")


def parse_nm_devices(text: str) -> dict[str, str]:
    """`nmcli -t -f DEVICE,STATE device` -> {device: state}."""
    out = {}
    for line in text.splitlines():
        if ":" in line:
            device, state = line.split(":", 1)
            out[device] = state
    return out


def nm_manages(interface: str, timeout: float = 5.0) -> bool:
    """True when NetworkManager is running and manages `interface` (read-only query)."""
    try:
        result = subprocess.run(["nmcli", "-t", "-f", "DEVICE,STATE", "device"],
                                capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    if result.returncode != 0:
        return False
    state = parse_nm_devices(result.stdout).get(interface)
    return state is not None and not state.startswith("unmanaged")


def list_interfaces(sys_net: str = "/sys/class/net") -> list[dict]:
    """The PC's network ports, cabled-and-up first (Phoenix's ordering): name, mac (bytes),
    up, wireless. Loopback and ports without a 6-byte MAC are left out. Read-only."""
    found = []
    for entry in sorted(Path(sys_net).iterdir()) if Path(sys_net).is_dir() else []:
        try:
            mac = discover.parse_mac((entry / "address").read_text())
        except (OSError, ValueError):
            continue
        if entry.name == "lo" or mac == b"\x00" * 6:
            continue
        try:
            state = (entry / "operstate").read_text().strip()
        except OSError:
            state = "unknown"
        found.append({"name": entry.name, "mac": mac, "up": state == "up",
                      "wireless": (entry / "wireless").exists()})
    order = []
    for up in (True, False):
        for wireless in (False, True):
            order += [i for i in found if i["up"] == up and i["wireless"] == wireless]
    return order


def choose_interface(interfaces: list[dict], wanted: str | None = None) -> dict:
    """The named port, or the first port that is up (a cable before Wi-Fi). Raises
    ValueError with a plain message otherwise."""
    if wanted:
        for item in interfaces:
            if item["name"] == wanted:
                return item
        raise ValueError(f"there is no network port called {wanted!r} on this computer")
    for item in interfaces:
        if item["up"]:
            return item
    raise ValueError("no network port is connected; plug the Ethernet cable in and retry")


def parse_ip_addr(text: str) -> list[tuple[str, ipaddress.IPv4Interface]]:
    """Parse `ip -o -4 addr show` into [(interface, 10.1.2.3/24), ...]."""
    out = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 4 and parts[2] == "inet":
            try:
                out.append((parts[1].rstrip(":"), ipaddress.IPv4Interface(parts[3])))
            except ValueError:
                continue
    return out


def current_addresses(timeout: float = 5.0) -> list[tuple[str, ipaddress.IPv4Interface]]:
    """The PC's IPv4 addresses, read with the unprivileged `ip -o -4 addr show`."""
    result = subprocess.run(["ip", "-o", "-4", "addr", "show"], capture_output=True, text=True,
                            timeout=timeout, check=False)
    return parse_ip_addr(result.stdout)


def alias_conflict(box_ip: str, alias: str, interface: str, addresses) -> str | None:
    """A plain reason the temporary address must not be added, or None when it is safe.

    Refuses (as Phoenix does) when the alias already exists in an incompatible way, and when
    the PC already has an address whose network overlaps the box's /24 (a home network that
    itself uses 10.x): adding the alias there could disturb the PC's other connections."""
    box_net = ipaddress.IPv4Interface(f"{box_ip}/24").network
    for name, iface in addresses:
        if str(iface.ip) == alias:
            if name == interface and iface.network == box_net:
                return None                          # already added, as wanted (reuse)
            return (f"{alias} is already used on {name} ({iface}); check the port and close "
                    "other setup sessions")
        if iface.network.overlaps(box_net):
            return (f"this computer's {name} is already on {iface.network}, which overlaps the "
                    f"box's network {box_net}. Connect the box straight to a spare Ethernet "
                    "port instead, or set it up from another computer.")
    return None


def alias_ready(alias: str) -> bool:
    """Phoenix's Bindable(): True when the PC can bind to `alias`, i.e. the address is
    present and usable. Binds a TCP socket to port 0 and closes it; sends nothing."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((alias, 0))
            return True
        except OSError:
            return False
