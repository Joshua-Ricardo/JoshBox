#!/bin/sh
# Copy reviewed boot artifacts to an existing directory (including a mounted USB).
set -eu
cd "$(dirname "$0")/.."
out=$PWD/build/rescue
destination=${1:?Usage: rescue/stage.sh EXISTING_DIRECTORY}
[ -d "$destination" ] || { echo "Destination must already be a directory" >&2; exit 1; }
destination=$(realpath "$destination")
(
    cd "$out"
    sha256sum -c SHA256SUMS
)
for file in rescue.zim m616t.dtb SHA256SUMS; do
    [ ! -e "$destination/$file" ] && [ ! -L "$destination/$file" ] ||
        { echo "Destination already contains $file" >&2; exit 1; }
done
# Copy only the proposed boot payload. Its checksum is written independently.
(
    cd "$destination"
    set -C
    cat "$out/rescue-appended.zimg" > rescue.zim
    cat "$out/m616t.dtb" > m616t.dtb
    awk '$2 == "rescue-appended.zimg" { print $1 "  rescue.zim" }
         $2 == "m616t.dtb" { print $0 }' "$out/SHA256SUMS" > SHA256SUMS
    sha256sum -c SHA256SUMS
)
