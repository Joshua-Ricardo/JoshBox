#!/usr/bin/env python3
"""Derive a private rescue DTB from a complete BOLT dt show capture."""
import argparse
from pathlib import Path
import re
import subprocess
import tempfile

DTS = re.compile(rb"(?m)^/dts-v1/;\n.*?^};\n(?=\*\*\* command status = 0$)", re.S)
UART = "/rdb/serial@f040a900"
ETHERNET = "/rdb/ethernet@f0b00000"


def tool(*args):
    return subprocess.check_output(args, text=True, timeout=15).strip()


def derive(capture, output):
    match = DTS.search(capture.read_bytes().replace(b"\r\n", b"\n"))
    if not match:
        raise ValueError("No complete successful BOLT dt show found")
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        dts = Path(temp, "source.dts")
        dtb = Path(temp, "rescue.dtb")
        dts.write_bytes(match.group())
        tool("dtc", "-I", "dts", "-O", "dtb", "-o", dtb, dts)
        if tool("fdtget", dtb, "/", "compatible") != "brcm,bcm7439b0 brcm,brcmstb":
            raise ValueError("Unexpected Broadcom board compatible")
        if tool("fdtget", "-t", "x", dtb, UART, "reg") != "f040a900 20":
            raise ValueError("Unexpected console address")
        if tool("fdtget", "-t", "x", dtb, "/memory", "reg") != "0 0 0 40000000":
            raise ValueError("Unexpected memory map")
        for cpu in (2, 3):
            tool("fdtput", "-t", "s", dtb, f"/cpus/cpu@{cpu}", "status", "disabled")
        tool("fdtput", "-t", "s", dtb, "/chosen", "stdout-path", "serial0:115200n8")
        tool("fdtput", "-c", dtb, "/reserved-memory/bolt@6ffc000")
        tool("fdtput", "-t", "x", dtb, "/reserved-memory/bolt@6ffc000", "reg",
             "0", "06ffc000", "0", "02204000")
        tool("fdtput", dtb, "/reserved-memory/bolt@6ffc000", "no-map")
        if tool("fdtget", dtb, ETHERNET, "compatible") != "brcm,genet-v4":
            raise ValueError("Unexpected GENET binding")
        # BOLT inventory independently reports ETH0_PHY INT and ETH0_PHYADDR 1.
        if re.search(rb"\bphandle\s*=\s*<0x0*10000>", match.group()):
            raise ValueError("Rescue PHY phandle already in use")
        phy = f"{ETHERNET}/mdio@e14/ethernet-phy@1"
        tool("fdtput", "-c", dtb, phy)
        tool("fdtput", "-t", "x", dtb, phy, "reg", "1")
        tool("fdtput", "-t", "x", dtb, phy, "phandle", "10000")
        tool("fdtput", "-t", "x", dtb, ETHERNET, "phy-handle", "10000")
        tool("fdtput", "-t", "s", dtb, ETHERNET, "phy-mode", "internal")
        for address in ("f0b20000", "f0b40000"):
            tool("fdtput", "-t", "s", dtb, f"/rdb/ethernet@{address}", "status", "disabled")
        if tool("fdtget", dtb, "/aliases", "serial0") != UART:
            raise ValueError("Unexpected serial alias")
        dtb.replace(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        derive(args.capture, args.output)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Device tree: {exc}\n")


if __name__ == "__main__":
    main()
