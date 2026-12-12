#!/bin/sh
# Provision the isolated Pi test runtime without installing packages or units.
set -eu
cd "$(dirname "$0")/.."
out="$PWD/build/phase12-tv"
tvh=tvheadend=4.3-2471~g5fd594910~trixie
ffmpeg=ffmpeg=7:7.1.5-0+deb13u1
if [ "${1:-}" != --fixtures-only ]; then
    if [ "$(df --output=avail -B1 . | tail -n 1)" -lt 3000000000 ]; then
        echo "Need 3 GB available to keep at least 2 GB free after extraction" >&2
        exit 1
    fi
    mkdir -p "$out/packages"
    LC_ALL=C apt-get -s --no-install-recommends install "$tvh" "$ffmpeg" > "$out/apt-plan.txt"
    awk '/^Inst / {
        for (i = 3; i <= NF; i++)
            if ($i ~ /^\(/) {
                sub(/^\(/, "", $i)
                print $2 "=" $i
                break
            }
    }' "$out/apt-plan.txt" > "$out/dependencies.txt"
    (
        cd "$out/packages"
        apt-get download "$tvh" "$ffmpeg"
        xargs -r apt-get download < "$out/dependencies.txt"
    )
    cd "$out"
    for package in packages/*.deb; do
        dpkg-deb -x "$package" root
    done
    sha256sum packages/*.deb > package.SHA256SUMS
fi
cd "$out"
lib="$out/root/usr/lib/aarch64-linux-gnu"
export LD_LIBRARY_PATH="$lib:$lib/blas:$lib/lapack:$lib/pulseaudio"
root/usr/bin/ffmpeg -hide_banner -loglevel error -y \
    -f lavfi -i color=red:size=160x96:rate=25 \
    -f lavfi -i color=green:size=192x112:rate=25 \
    -map 0:v -map 1:v -t 90 -c:v mpeg2video -g 12 -b:v 120k \
    -program 'title=Fixture Red:program_num=101:st=0' \
    -program 'title=Fixture Green:program_num=102:st=1' \
    -mpegts_transport_stream_id 11 -muxrate 500k -f mpegts fixture-a.ts
root/usr/bin/ffmpeg -hide_banner -loglevel error -y \
    -f lavfi -i color=blue:size=224x128:rate=25 \
    -t 90 -c:v mpeg2video -g 12 -b:v 120k \
    -program 'title=Fixture Blue:program_num=201:st=0' \
    -mpegts_transport_stream_id 22 -muxrate 500k -f mpegts fixture-b.ts
