#!/usr/bin/env python3
"""Validate ARM zImage and FDT layout without making a bootability claim."""
import argparse
from pathlib import Path
import struct
import subprocess


def inspect(directory):
    kernel = (directory / "rescue.zImage").read_bytes()
    tree = (directory / "m616t.dtb").read_bytes()
    packaged = (directory / "rescue-appended.zimg").read_bytes()
    if len(kernel) < 48 or len(tree) < 40:
        raise ValueError("Truncated zImage or FDT")
    magic, start, end = struct.unpack_from("<III", kernel, 0x24)
    if magic != 0x016F2818 or end - start != len(kernel):
        raise ValueError("Invalid ARM zImage magic or length")
    magic, size = struct.unpack_from(">II", tree)
    if magic != 0xD00DFEED or size != len(tree):
        raise ValueError("Invalid FDT magic or length")
    if packaged != kernel + tree:
        raise ValueError("Unexpected appended image layout")
    with (directory / "rescue.cpio").open("rb") as archive:
        cpio_magic = archive.read(6)
    if cpio_magic != b"070701":
        raise ValueError("Initramfs is not a newc archive")
    print(f"ARM zImage {len(kernel)} bytes, appended FDT {len(tree)} bytes, package {len(packaged)} bytes")
    return len(packaged)


def check_placement(directory, package_bytes):
    # This checks physical-address assumptions only. BOLT documents a virtual
    # load address and its translation remains a hardware-review item.
    vmlinux = directory / "kernel" / "vmlinux"
    with vmlinux.open("rb") as elf:
        header = elf.read(20)
    if len(header) != 20 or header[:7] != b"\x7fELF\x01\x01\x01" or header[18:20] != b"\x28\x00":
        raise ValueError("Kernel ELF must be 32-bit little-endian ARM")
    symbols = subprocess.check_output(["readelf", "-sW", vmlinux], text=True, timeout=15)
    addresses = {}
    for line in symbols.splitlines():
        fields = line.split()
        if fields and fields[-1] in ("_text", "_end") and len(fields) == 8:
            addresses[fields[-1]] = int(fields[1], 16)
    if addresses.keys() != {"_text", "_end"}:
        raise ValueError("Kernel load boundary symbols unavailable")
    kernel_bytes = addresses["_end"] - addresses["_text"]
    output_base = 0x00008000
    load_base = 0x02000000
    bolt_base = 0x06FFC000
    if not 0 < kernel_bytes < load_base - output_base:
        raise ValueError("Kernel footprint does not fit below proposed compressed load")
    if not 0 < package_bytes <= 0x01000000 or load_base + package_bytes > bolt_base:
        raise ValueError("Compressed package exceeds the reviewed candidate window")
    print(f"Kernel footprint {kernel_bytes} bytes; proposed physical placement fits")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    try:
        check_placement(args.directory, inspect(args.directory))
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Image validation: {exc}\n")


if __name__ == "__main__":
    main()
