#!/bin/sh
# Extract the verified Alpine package closure without installing or starting a service.
set -eu
if [ "$#" -ne 3 ]; then
    echo "Usage: $0 APK_STATIC TRUSTED_ARMV7_KEYS OUTPUT_DIRECTORY" >&2
    exit 2
fi
apk=$(realpath "$1")
keys=$(realpath "$2")
output=$(realpath -m "$3")
project=$(CDPATH= cd "$(dirname "$0")/.." && pwd)
if [ ! -x "$apk" ] || [ ! -d "$keys" ]; then
    echo "A native apk executable and independently trusted Alpine ARMv7 keys are required" >&2
    exit 2
fi
if [ "$(df --output=avail -B1 "$(dirname "$output")" | tail -n 1)" -lt 3000000000 ]; then
    echo "Need 3 GB available before provisioning to leave space for the bench" >&2
    exit 1
fi
umask 077
mkdir "$output"
cd "$output"
mkdir packages cache root
printf '%s\n' https://dl-cdn.alpinelinux.org/alpine/v3.24/main \
    https://dl-cdn.alpinelinux.org/alpine/v3.24/community > repositories
timeout 300 "$apk" --arch armv7 --keys-dir "$keys" --repositories-file "$output/repositories" \
    --cache-dir "$output/cache" fetch --recursive --output "$output/packages" \
    'tvheadend=4.3_git20260214-r1'
sha256sum -c --strict "$project/pvr/tvh-armv7.SHA256SUMS" > checksums.log
"$apk" --keys-dir "$keys" verify "$output"/packages/*.apk > signatures.log
while read -r hash package; do
    tar --no-same-owner --no-same-permissions --warning=no-unknown-keyword \
        --exclude=.PKGINFO --exclude='.SIGN.*' --exclude='./.*' -xzf "$package" -C root
done < "$project/pvr/tvh-armv7.SHA256SUMS"
du -sh root packages
