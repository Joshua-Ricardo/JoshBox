#!/usr/bin/env python3
"""Decode manually transcribed ARMv7 short-descriptor first-level words."""

import argparse


def decode(virtual, word):
    if not 0 <= virtual < 2**32 or not 0 <= word < 2**32:
        raise ValueError("Expected 32-bit values")
    if not word & 2:
        raise ValueError("Word is not a section descriptor")
    if word & (1 << 18):
        # Supersections can use extended physical addresses.
        base = word & 0xFF000000
        base |= (word & 0x00F00000) << 12
        base |= (word & 0x000001E0) << 31
        return base | (virtual & 0xFFFFFF)
    return (word & 0xFFF00000) | (virtual & 0xFFFFF)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("start", type=lambda value: int(value, 16),
                        help="virtual address of first 1 MiB section (hex)")
    parser.add_argument("words", nargs="+", type=lambda value: int(value, 16),
                        help="consecutive 32-bit descriptor words (hex)")
    args = parser.parse_args()
    if args.start & 0xFFFFF:
        parser.error("Start must be 1 MiB aligned")
    for index, word in enumerate(args.words):
        virtual = args.start + index * 0x100000
        try:
            physical = decode(virtual, word)
        except ValueError as exc:
            parser.exit(1, f"VA {virtual:#010x}: {exc}\n")
        print(f"VA {virtual:#010x} -> PA {physical:#010x} (word {word:#010x})")


if __name__ == "__main__":
    main()
