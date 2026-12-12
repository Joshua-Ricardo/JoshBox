#!/usr/bin/env python3
"""Inspect ELF metadata for an offline Fetch runtime comparison."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess


def inspect(path):
    if not path.is_file():
        raise ValueError(f"Expected a regular file: {path}")
    result = subprocess.run(
        ["readelf", "-W", "-h", "-l", "-d", "-A", "-V", "-n", "--", str(path)],
        check=True, capture_output=True, text=True, timeout=15,
        env={**os.environ, "LC_ALL": "C"},
    ).stdout
    header = dict(re.findall(r"^\s*(Class|Data|Machine|Type|Flags):\s*(.+)$", result, re.M))
    if len(header) != 5:
        raise ValueError(f"Incomplete ELF header: {path}")
    interp = re.search(r"Requesting program interpreter:\s*([^\]]+)\]", result)
    linux_abi = re.search(r"OS:\s*Linux, ABI:\s*([0-9.]+)", result)
    version_needs = result.partition("Version needs section")[2]
    return {
        "file": str(path),
        "elf_class": header["Class"],
        "byte_order": header["Data"],
        "machine": header["Machine"],
        "type": header["Type"],
        "flags": header["Flags"],
        "cpu_arch": attribute(result, "CPU_arch"),
        "vfp_args": attribute(result, "ABI_VFP_args"),
        "interpreter": interp.group(1) if interp else None,
        "gnu_linux_abi_note": linux_abi.group(1) if linux_abi else None,
        "needed": re.findall(r"\(NEEDED\).*?\[([^\]]+)\]", result),
        "symbol_versions_needed": sorted(set(re.findall(r"\bName:\s+(\S+)", version_needs))),
    }


def attribute(result, name):
    match = re.search(rf"^\s*Tag_{name}:\s*(.+)$", result, re.M)
    return match.group(1) if match else None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="+", type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps([inspect(path) for path in args.files], indent=2))
    except subprocess.CalledProcessError as exc:
        parser.exit(1, f"ELF inspection failed: {exc.stderr.strip()}\n")
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"ELF inspection failed: {exc}\n")


if __name__ == "__main__":
    main()
