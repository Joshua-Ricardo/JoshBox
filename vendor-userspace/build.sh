#!/bin/sh
# Assemble a private diagnostic payload. It has no boot or startup hooks.
set -eu
cd "$(dirname "$0")/.."
umask 077
archive=build/sources/busybox-armhf.deb
printf '%s  %s\n' 8b35210e08d559ecc0ddb660dd96f6f9694f69eb27f1dc608f5eeda56d94509e "$archive" |
    sha256sum -c
out=build/vendor-userspace
mkdir -p "$out"
dpkg-deb -x "$archive" "$out/package"
install -m 0700 "$out/package/usr/bin/busybox" "$out/busybox"
install -m 0600 vendor-userspace/inventory.sh "$out/inventory.sh"
python3 tools/vendor_abi.py "$out/busybox" > "$out/abi.json"
(cd "$out" && sha256sum busybox inventory.sh > SHA256SUMS)
