#!/bin/sh
# Download the pinned Debian ARMv7 cross toolchain and target sysroot and unpack them locally
# (no root, no system install). Run once on a Debian 13 (trixie) arm64 host, e.g. a Raspberry
# Pi, before the ARM build scripts:
#   build/toolchain/                 cross gcc/binutils + armhf libc (build-surface.sh,
#                                    build-fetch-pat.sh, remote/build.sh, build_ffmpeg.sh)
#   build/native-probe/sysroot/      armhf libc sysroot (build_tvh_lean.sh)
# Packages already present in build/toolchain-debs/ are reused; every package is checked
# against the SHA-256 pins below before it is unpacked.
set -eu
cd "$(dirname "$0")/.."
root=$PWD
[ "$(dpkg --print-architecture)" = arm64 ] || { echo "Needs a Debian arm64 host" >&2; exit 2; }
for program in apt-get dpkg-deb sha256sum; do
    command -v "$program" >/dev/null || { echo "Missing host command: $program" >&2; exit 1; }
done
debs=$root/build/toolchain-debs
mkdir -p "$debs" "$root/build/toolchain" "$root/build/native-probe/sysroot"
cd "$debs"

cat > SHA256SUMS <<'EOF'
897da82dc8d4aae272ea410ed14f718968e913fc5b9e549890d3bd4c779765f0  binutils-arm-linux-gnueabihf_2.44-3_arm64.deb
08859000d336225a5f6927360529b515230162253be11ad0bb7d4e9a18fd0e81  gcc-14-arm-linux-gnueabihf_14.2.0-19cross1_arm64.deb
2813d259e5bb38b641b8251944201a45dc8120d965638e7b01d5735d13c3dbac  cpp-14-arm-linux-gnueabihf_14.2.0-19cross1_arm64.deb
fa9bcf96a12d15a2e47396c31b3203e107a04baf25e324ecf008931c09320074  libc6-armhf-cross_2.41-11cross1_all.deb
9f0c3d473edb51883949fb4fd61929110aa3e5d6f4a88782aaa95c9ae65031e0  libc6-dev-armhf-cross_2.41-11cross1_all.deb
f55933295979b017f7e94755396b95cf9fd59042f8c630ced39183dbe6711eaf  libgcc-14-dev-armhf-cross_14.2.0-19cross1_all.deb
7cbb781db348bffeac4dbd94896ea933b6fad50aeb7744c660fee72b05f9f4b8  libgcc-s1-armhf-cross_14.2.0-19cross1_all.deb
bf6fa2d938e493a84c34086219b3e3e391aba885d4fb349022eda9fdafa36272  linux-libc-dev-armhf-cross_6.12.38-1cross1_all.deb
EOF

# apt-get download only the pinned packages not already cached.
missing=
while read -r hash file; do
    [ -f "$file" ] && continue
    rest=${file#*_}
    missing="$missing ${file%%_*}=${rest%_*}"
done < SHA256SUMS
if [ -n "$missing" ]; then
    # shellcheck disable=SC2086
    timeout 600 apt-get download $missing
fi
sha256sum -c --strict SHA256SUMS

while read -r hash package; do
    case "$package" in
        *_arm64.deb) dpkg-deb -x "$package" "$root/build/toolchain" ;;
        *) dpkg-deb -x "$package" "$root/build/toolchain"
           dpkg-deb -x "$package" "$root/build/native-probe/sysroot" ;;
    esac
done < SHA256SUMS
LD_LIBRARY_PATH="$root/build/toolchain/usr/lib/aarch64-linux-gnu" \
    "$root/build/toolchain/usr/bin/arm-linux-gnueabihf-gcc-14" --version | head -1
echo "toolchain ready: build/toolchain, build/native-probe/sysroot"
