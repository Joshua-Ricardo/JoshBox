#!/bin/sh
# Build the repackage-only ffmpeg/ffprobe for JoshBox uploads (upload_convert.py).
# Source: https://ffmpeg.org/releases/ffmpeg-7.1.1.tar.xz, LGPL-2.1-or-later.
#   sha256 733984395e0dbbe5c046abda2dc49a5544e7e0e1e2366bba849222ae9e3a03b1
#   signed by the FFmpeg release key FCF986EA15E6E293A5644F10B4322F04D67658D8 (verified
#   with gpg on 2026-12-10). No codecs: demuxers, the MPEG-TS/ADTS muxers, parsers and
#   bitstream filters only. Static against Debian's libc6-dev-armhf-cross 2.41-11cross1
#   (unpacked into build/toolchain like the compiler by tools/fetch_toolchain.sh).
# Output: build/ffmpeg/ffmpeg-tools.tar.gz (ffmpeg + ffprobe, about 2 MB).
set -eu
root=$(cd "$(dirname "$0")/.." && pwd)
t=$root/build/toolchain/usr/bin/arm-linux-gnueabihf
export LD_LIBRARY_PATH=$root/build/toolchain/usr/lib/aarch64-linux-gnu
src=$root/build/ffmpeg-src
echo "733984395e0dbbe5c046abda2dc49a5544e7e0e1e2366bba849222ae9e3a03b1  $src/ffmpeg-7.1.1.tar.xz" | sha256sum -c --quiet
rm -rf "$src/ffmpeg-7.1.1" && tar -xJf "$src/ffmpeg-7.1.1.tar.xz" -C "$src"
cd "$src/ffmpeg-7.1.1"
./configure --enable-cross-compile --arch=arm --cpu=cortex-a15 --target-os=linux \
  --cc="$t-gcc-14" --ar="$t-gcc-ar-14" --ranlib="$t-gcc-ranlib-14" --nm="$t-gcc-nm-14" \
  --strip="$t-strip" --pkg-config=false \
  --enable-static --disable-shared --extra-ldflags=-static --enable-small \
  --disable-everything --disable-autodetect --disable-network --disable-doc --disable-ffplay \
  --disable-swscale --disable-avdevice --disable-postproc --disable-debug \
  --enable-protocol=file,pipe \
  --enable-demuxer=mov,matroska,mpegts,avi,flv,mpegps,h264,hevc,aac,ac3,mp3 \
  --enable-muxer=mpegts,adts \
  --enable-parser=h264,hevc,mpegvideo,mpeg4video,aac,ac3,mpegaudio,dca \
  --enable-bsf=h264_mp4toannexb,hevc_mp4toannexb,aac_adtstoasc,extract_extradata,null \
  --enable-filter=null,anull,copy,acopy >/dev/null
make -j4 ffmpeg ffprobe >/dev/null
mkdir -p "$root/build/ffmpeg"
cp ffmpeg ffprobe "$root/build/ffmpeg/"
tar -C "$root/build/ffmpeg" --owner=0 --group=0 --mtime=@0 -czf "$root/build/ffmpeg/ffmpeg-tools.tar.gz" ffmpeg ffprobe
ls -l "$root/build/ffmpeg/ffmpeg-tools.tar.gz"
