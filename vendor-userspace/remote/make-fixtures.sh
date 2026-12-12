#!/bin/sh
set -eu
cd "$(dirname "$0")/../.."
runtime=$PWD/build/phase12-tv/root
out=$PWD/build/remote-menu
mkdir -p "$out"
lib=$runtime/usr/lib/aarch64-linux-gnu
export LD_LIBRARY_PATH="$lib:$lib/blas:$lib/lapack:$lib/pulseaudio"
ffmpeg=$runtime/usr/bin/ffmpeg
font=$(find "$runtime/usr/share/fonts" -name DejaVuSans.ttf -print -quit)
test -f "$font"
banner="drawtext=fontfile=$font:fontcolor=white"
if [ "${1:-}" = --long ] && [ "$#" -eq 1 ]; then
    out="$out/long"
    mkdir -p "$out"
    clip="$out/synthetic-forty-second-check.ts"
    "$ffmpeg" -nostdin -v error -y -f lavfi -i 'testsrc2=s=640x360:r=25' \
        -f lavfi -i 'sine=frequency=550:sample_rate=48000' \
        -vf "$banner:text='SYNTHETIC TEST RECORDING':fontsize=28:x=32:y=32,$banner:text='%{pts}':fontsize=40:x=32:y=90" \
        -t 40 -c:v libx264 -threads 3 -preset fast -crf 25 -pix_fmt yuv420p -g 25 \
        -c:a mp2 -b:a 48k -f mpegts "$clip"
    "$ffmpeg" -nostdin -v error -xerror -i "$clip" -map 0:v -map 0:a -f null -
    "$runtime/usr/bin/ffprobe" -v error -show_entries format=duration -of csv=p=0 "$clip" |
        python3 -c 'import json, sys
duration_ms = round(float(sys.stdin.read()) * 1000)
if not 39000 <= duration_ms <= 41000:
    raise SystemExit("unexpected synthetic clip duration")
json.dump({"title": "Synthetic forty second check", "channel": "Test fixture",
           "duration_ms": duration_ms}, sys.stdout, indent=2)
print()' >"$clip.json"
    (cd "$out" && sha256sum ./*.ts ./*.ts.json >SHA256SUMS)
    exit 0
fi
if [ "$#" -ne 0 ]; then
    echo "Usage: $0 [--long]" >&2
    exit 1
fi
for selected in 1 2; do
    row_y=$((255 + (selected - 1) * 190))
    vf="drawbox=x=70:y=$row_y:w=1120:h=154:color=0x176c9b:t=fill"
    vf="$vf,$banner:text=Recordings:fontsize=78:x=84:y=100"
    vf="$vf,$banner:text=Fetch HDMI 1080p:fontsize=60:x=108:y=296"
    vf="$vf,$banner:text=Blue Countdown:fontsize=60:x=108:y=486"
    vf="$vf,$banner:text='Up / Down     OK Play     Back Return':fontsize=35:x=90:y=630"
    "$ffmpeg" -nostdin -v error -y -f lavfi -i 'color=c=0x101b28:s=1280x720:r=25' \
        -vf "$vf" -t 10 -c:v libx264 -threads 3 -preset fast -tune stillimage -crf 20 \
        -pix_fmt yuv420p -g 25 -an -f mpegts "$out/recording-menu-$selected.ts"
done
vf="$banner:text='BLUE COUNTDOWN':fontsize=76:x=110:y=120"
vf="$vf,$banner:text='%{pts}':fontsize=63:x=110:y=270"
vf="$vf,drawtext=fontfile=$font:text='●':fontcolor=cyan:fontsize=95:x='80+mod(t*153,1050)':y=460"
"$ffmpeg" -nostdin -v error -y -f lavfi -i 'color=c=0x0d3782:s=1280x720:r=25' \
    -f lavfi -i 'sine=frequency=440:sample_rate=48000' -vf "$vf" -t 7 \
    -c:v libx264 -threads 3 -preset fast -crf 23 -pix_fmt yuv420p -g 25 \
    -c:a mp2 -b:a 48k -f mpegts "$out/recording-2.ts"
for file in "$out"/*.ts; do
    "$ffmpeg" -nostdin -v error -xerror -i "$file" -map 0:v -map '0:a?' -f null -
done
(cd "$out" && sha256sum ./*.ts > SHA256SUMS)
