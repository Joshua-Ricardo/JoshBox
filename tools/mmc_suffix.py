"""Pack and verify an eMMC suffix as a sparse, checksum-verified image."""

import argparse
import base64
import gzip
import hashlib
import json
import os
import stat
import zlib
from pathlib import Path


DEVICE = Path("/dev/mmcblk0")
SECTORS = 7733248
START = 0x80000000
CHUNK = 4 * 1024 * 1024
SUBBLOCK = 64 * 1024
MAX_PAYLOAD = 8 * 1024 * 1024


def digest(data):
    return hashlib.sha256(data).hexdigest()


def pack(handle, start, total, limit=MAX_PAYLOAD):
    """Read every aligned extent; omit bytes only after checking they are zero."""
    zero = bytes(CHUNK)
    chunks = []
    payload = 0
    handle.seek(start)
    for offset in range(start, total, CHUNK):
        count = min(CHUNK, total - offset)
        data = handle.read(count)
        if len(data) != count:
            raise OSError(f"Short source read at {offset}")
        row = {"offset": offset, "size": count, "sha256": digest(data)}
        if data != zero[:count]:
            compressed = gzip.compress(data, mtime=0)
            payload += len(compressed)
            if payload > limit:
                raise ValueError(f"Compressed data exceeds the {limit}-byte cap at {offset}")
            row["gzip"] = base64.b64encode(compressed).decode("ascii")
        chunks.append(row)
    return {"start": start, "total": total, "chunk_size": CHUNK, "chunks": chunks}


def reconstruct(package, handle, start, total):
    if (package["start"], package["total"], package["chunk_size"]) != (start, total, CHUNK):
        raise ValueError("Backup geometry mismatch")
    offsets = range(start, total, CHUNK)
    if len(package["chunks"]) != len(offsets):
        raise ValueError("Wrong extent count")
    image_hash = hashlib.sha256()
    zero = bytes(CHUNK)
    for offset, row in zip(offsets, package["chunks"]):
        count = min(CHUNK, total - offset)
        if (row["offset"], row["size"]) != (offset, count):
            raise ValueError(f"Wrong extent geometry at {offset}")
        if "gzip" in row:
            compressed = base64.b64decode(row["gzip"], validate=True)
            reader = zlib.decompressobj(16 + zlib.MAX_WBITS)
            data = reader.decompress(compressed, count + 1)
            if not reader.eof or reader.unused_data:
                raise ValueError(f"Invalid compressed extent at {offset}")
        else:
            data = zero[:count]
        if len(data) != count or digest(data) != row["sha256"]:
            raise ValueError(f"Corrupt extent at {offset}")
        image_hash.update(data)
        if "gzip" in row:
            handle.write(data)
        else:
            handle.seek(count, os.SEEK_CUR)
    handle.truncate(total - start)
    handle.flush()
    os.fsync(handle.fileno())
    handle.seek(0)
    readback = hashlib.file_digest(handle, "sha256").hexdigest()
    if readback != image_hash.hexdigest():
        raise OSError("Output read-back hash mismatch")
    return readback


def open_device():
    sysfs = Path("/sys/class/block/mmcblk0")
    identity = (sysfs / "dev").read_text().strip()
    expected = tuple(map(int, identity.split(":")))
    if (int((sysfs / "size").read_text()) != SECTORS or
            (sysfs / "device/type").read_text().strip() != "MMC"):
        raise ValueError("Unexpected eMMC geometry or type")
    if any(line.split()[0].startswith(str(DEVICE)) for line in
           Path("/proc/mounts").read_text().splitlines()):
        raise ValueError("An eMMC partition is mounted")
    fd = os.open(DEVICE, os.O_RDONLY | os.O_NOFOLLOW)
    info = os.fstat(fd)
    if not stat.S_ISBLK(info.st_mode) or (os.major(info.st_rdev), os.minor(info.st_rdev)) != expected:
        os.close(fd)
        raise ValueError("Unexpected eMMC device node")
    return os.fdopen(fd, "rb")


def pack_device(output):
    with open_device() as handle:
        backup = pack(handle, START, SECTORS * 512)
    with output.open("x", encoding="utf-8") as package:
        json.dump(backup, package, separators=(",", ":"))
    print(f"EXTENTS={len(backup['chunks'])} STORED={sum('gzip' in row for row in backup['chunks'])}")


def prefix_delta(handle, manifest, start=START, limit=MAX_PAYLOAD):
    """Compare the live prefix with its preserved snapshots and store differences."""
    rows, used = [], 0
    for offset in range(0, start, CHUNK):
        name = f"flash0-{offset:08x}.bin"
        old = manifest["chunks"][name]
        if (old["offset"], old["bytes"], old["file"]) != (offset, CHUNK, name):
            raise ValueError(f"Wrong prefix geometry at {offset}")
        data = handle.read(CHUNK)
        if len(data) != CHUNK:
            raise OSError(f"Short source read at {offset}")
        actual = digest(data)
        if actual != old["sha256"]:
            row = {"offset": offset, "size": CHUNK, "sha256": actual}
            compressed = gzip.compress(data, mtime=0)
            if used + len(compressed) <= limit:
                row["gzip"] = base64.b64encode(compressed).decode()
                used += len(compressed)
            rows.append(row)
    return rows


def subblock_delta(handle, hashes, limit=MAX_PAYLOAD):
    rows, used, total = [], 0, 0
    for offset, old in sorted((int(key), value) for key, value in hashes.items()):
        if offset not in range(0, START, SUBBLOCK):
            raise ValueError(f"Invalid prefix subblock at {offset}")
        handle.seek(offset)
        data = handle.read(SUBBLOCK)
        if len(data) != SUBBLOCK:
            raise OSError(f"Short source subblock at {offset}")
        actual = digest(data)
        if actual != old:
            compressed = gzip.compress(data, mtime=0)
            total += len(compressed)
            row = {"offset": offset, "size": SUBBLOCK, "old": old, "sha256": actual}
            if used + len(compressed) <= limit:
                row["gzip"] = base64.b64encode(compressed).decode()
                used += len(compressed)
            rows.append(row)
    return rows, total


def assemble(prefix, manifest, suffix, output, delta=(), subdelta=()):
    """Combine verified prefix chunks with a separately validated suffix image."""
    if len(manifest["chunks"]) != START // CHUNK:
        raise ValueError("Wrong prefix chunk count")
    offsets = {row["offset"]: row for row in delta}
    if len(offsets) != len(delta) or any(offset not in range(0, START, CHUNK) for offset in offsets):
        raise ValueError("Invalid prefix delta offsets")
    subblocks = {}
    for row in subdelta:
        position = row["offset"]
        chunk = position // CHUNK * CHUNK
        if position not in range(0, START, SUBBLOCK) or chunk in offsets:
            raise ValueError("Invalid or overlapping prefix subblock")
        group = subblocks.setdefault(chunk, {})
        if position in group:
            raise ValueError("Duplicate prefix subblock")
        group[position] = row
    full = hashlib.sha256()
    with output.open("xb") as image:
        try:
            for offset in range(0, START, CHUNK):
                name = f"flash0-{offset:08x}.bin"
                row = manifest["chunks"][name]
                if (row["offset"], row["bytes"], row["file"]) != (offset, CHUNK, name):
                    raise ValueError(f"Wrong prefix geometry at {offset}")
                with os.fdopen(os.open(prefix / name, os.O_RDONLY | os.O_NOFOLLOW), "rb") as src:
                    data = src.read(CHUNK + 1)
                if len(data) != CHUNK or digest(data) != row["sha256"]:
                    raise ValueError(f"Corrupt prefix chunk at {offset}")
                if offset in offsets:
                    item = offsets[offset]
                    compressed = base64.b64decode(item["gzip"], validate=True)
                    reader = zlib.decompressobj(16 + zlib.MAX_WBITS)
                    data = reader.decompress(compressed, CHUNK + 1)
                    if (len(data) != CHUNK or item["size"] != CHUNK or
                            digest(data) != item["sha256"] or not reader.eof or reader.unused_data):
                        raise ValueError(f"Corrupt prefix delta at {offset}")
                if offset in subblocks:
                    data = bytearray(data)
                    for position, item in subblocks[offset].items():
                        index = position - offset
                        compressed = base64.b64decode(item["gzip"], validate=True)
                        reader = zlib.decompressobj(16 + zlib.MAX_WBITS)
                        replacement = reader.decompress(compressed, SUBBLOCK + 1)
                        if (item["size"] != SUBBLOCK or len(replacement) != SUBBLOCK or
                                digest(data[index:index + SUBBLOCK]) != item["old"] or
                                digest(replacement) != item["sha256"] or
                                not reader.eof or reader.unused_data):
                            raise ValueError(f"Corrupt prefix subblock at {position}")
                        data[index:index + SUBBLOCK] = replacement
                image.write(data)
                full.update(data)
            zero = bytes(CHUNK)
            with suffix.open("rb") as tail:
                for offset in range(START, SECTORS * 512, CHUNK):
                    count = min(CHUNK, SECTORS * 512 - offset)
                    data = tail.read(count)
                    if len(data) != count:
                        raise ValueError(f"Short suffix read at {offset}")
                    full.update(data)
                    if data == zero[:count]:
                        image.seek(count, os.SEEK_CUR)
                    else:
                        image.write(data)
                if tail.read(1):
                    raise ValueError("Suffix exceeds expected size")
            image.truncate(SECTORS * 512)
            image.flush()
            os.fsync(image.fileno())
        except BaseException:
            output.unlink()
            raise
    with output.open("rb") as image:
        if hashlib.file_digest(image, "sha256").hexdigest() != full.hexdigest():
            raise OSError("Complete image read-back hash mismatch")
    return full.hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    collect = actions.add_parser("pack-device")
    collect.add_argument("package", type=Path)
    extract = actions.add_parser("restore")
    extract.add_argument("package", type=Path)
    extract.add_argument("image", type=Path)
    combine = actions.add_parser("assemble")
    combine.add_argument("prefix", type=Path)
    combine.add_argument("prefix_manifest", type=Path)
    combine.add_argument("suffix", type=Path)
    combine.add_argument("image", type=Path)
    combine.add_argument("--delta", type=Path)
    combine.add_argument("--subdelta", type=Path)
    compare = actions.add_parser("compare-prefix")
    compare.add_argument("manifest", type=Path)
    compare.add_argument("delta", type=Path)
    compare_small = actions.add_parser("compare-subblocks")
    compare_small.add_argument("hashes", type=Path)
    compare_small.add_argument("delta", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    if args.action == "pack-device":
        pack_device(args.package)
        return
    if args.action == "assemble":
        manifest = json.loads(args.prefix_manifest.read_text())
        delta = json.loads(args.delta.read_text()) if args.delta else ()
        subdelta = json.loads(args.subdelta.read_text()) if args.subdelta else ()
        checksum = assemble(args.prefix, manifest, args.suffix, args.image, delta, subdelta)
        print(f"{checksum}  {args.image}")
        return
    if args.action == "compare-prefix":
        manifest = json.loads(args.manifest.read_text())
        with open_device() as source:
            delta = prefix_delta(source, manifest)
        with args.delta.open("x") as output:
            json.dump(delta, output, separators=(",", ":"))
        print(f"CHANGED={len(delta)} STORED={sum('gzip' in row for row in delta)}")
        return
    if args.action == "compare-subblocks":
        hashes = json.loads(args.hashes.read_text())
        with open_device() as source:
            delta, total = subblock_delta(source, hashes)
        with args.delta.open("x") as output:
            json.dump(delta, output, separators=(",", ":"))
        print(f"CHANGED={len(delta)} STORED={sum('gzip' in row for row in delta)} GZIP_BYTES={total}")
        return
    package = json.loads(args.package.read_text())
    with args.image.open("x+b") as output:
        try:
            checksum = reconstruct(package, output, START, SECTORS * 512)
        except BaseException:
            args.image.unlink()
            raise
    print(f"{checksum}  {args.image}")


if __name__ == "__main__":
    main()
