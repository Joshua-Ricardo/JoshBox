#!/bin/sh
# Download pinned inputs and extract host tools locally on Debian arm64.
set -eu
cd "$(dirname "$0")/.."
root=$PWD
[ "$(dpkg --print-architecture)" = arm64 ]
for program in apt-get curl dpkg-deb sha256sum make gcc readelf dtc fdtget fdtput cpio xz gzip flock; do
    command -v "$program" >/dev/null || { echo "Missing host command: $program" >&2; exit 1; }
done
mkdir -p build/sources/ssh build/sources/packages build/host build/toolchain
cd build/sources/packages
apt-get download \
    binutils-arm-linux-gnueabihf=2.44-3 \
    gcc-14-arm-linux-gnueabihf=14.2.0-19cross1 \
    cpp-14-arm-linux-gnueabihf=14.2.0-19cross1 \
    bc=1.07.1-4+b1 bison=2:3.8.2+dfsg-1+b2 flex=2.6.4-8.2+b4 m4=1.4.19-8 atftpd=0.8.0-8 \
    busybox-static:armhf=1:1.37.0-6+b9 \
    dropbear-bin:armhf=2025.89-1~deb13u1 libc6:armhf=2.41-12+rpt1+deb13u5 \
    libcrypt1:armhf=1:4.4.38-1 libgcc-s1:armhf=14.2.0-19 libgmp10:armhf=2:6.3.0+dfsg-3 \
    libtomcrypt1:armhf=1.18.2+dfsg-7+b2 libtommath1:armhf=1.3.0-1 \
    zlib1g:armhf=1:1.3.dfsg+really1.3.1-1+deb13u1
sha256sum -c "$root/rescue/host.SHA256SUMS"
for package in binutils-arm-linux-gnueabihf_2.44-3_arm64.deb \
    gcc-14-arm-linux-gnueabihf_14.2.0-19cross1_arm64.deb cpp-14-arm-linux-gnueabihf_14.2.0-19cross1_arm64.deb; do
    dpkg-deb -x "$package" "$root/build/toolchain"
done
for package in bc_1.07.1-4+b1_arm64.deb bison_2%3a3.8.2+dfsg-1+b2_arm64.deb \
    flex_2.6.4-8.2+b4_arm64.deb m4_1.4.19-8_arm64.deb atftpd_0.8.0-8_arm64.deb; do
    dpkg-deb -x "$package" "$root/build/host"
done
cp busybox-static_1%3a1.37.0-6+b9_armhf.deb "$root/build/sources/busybox-armhf.deb"
sha256sum -c "$root/rescue/ssh.SHA256SUMS"
while read -r hash file; do cp "$file" "$root/build/sources/ssh/"; done < "$root/rescue/ssh.SHA256SUMS"
cd "$root/build/sources"
if [ ! -f linux-6.12.62.tar.xz ]; then
    curl -fLS --max-time 600 https://cdn.kernel.org/pub/linux/kernel/v6.x/linux-6.12.62.tar.xz \
        -o linux-6.12.62.tar.xz.part
    printf '%s  %s\n' 13e2c685ac8fab5dd992dd105732554dae514aef350c2a8c7418e7b74eb62c13 \
        linux-6.12.62.tar.xz.part | sha256sum -c
    mv linux-6.12.62.tar.xz.part linux-6.12.62.tar.xz
fi
