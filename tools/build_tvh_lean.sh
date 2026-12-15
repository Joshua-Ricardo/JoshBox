#!/bin/sh
# Cross-build an ARMv7 transport and DVR service without multimedia transcoders.
set -eu
if [ "$#" -ne 1 ]; then
    echo "Usage: $0 OUTPUT_DIRECTORY (must be new)" >&2
    exit 2
fi
project=$(CDPATH= cd "$(dirname "$0")/.." && pwd)
out=$(realpath -m "$1")
compiler=$project/build/toolchain/usr
sysroot=$project/build/native-probe/sysroot
target_lib=$sysroot/usr/arm-linux-gnueabihf/lib
target_gcc=$sysroot/usr/lib/gcc-cross/arm-linux-gnueabihf/14
export SOURCE_DATE_EPOCH=1768345751
source_hash=e3027870ffa63466734e56a7f9f4c94364aba911fddd3d13db081097c07ccc67
if [ ! -x "$compiler/bin/arm-linux-gnueabihf-gcc-14" ] || [ ! -f "$target_lib/crt1.o" ]; then
    echo "Prepare the cross toolchain and sysroot first: sh tools/fetch_toolchain.sh" >&2
    exit 2
fi
if [ "$(df --output=avail -B1 "$(dirname "$out")" | tail -n 1)" -lt 3000000000 ]; then
    echo "Need 3 GB available before the build" >&2
    exit 1
fi

umask 077
mkdir "$out"
cd "$out"
mkdir packages host target
curl -fsSL --max-time 90 https://codeload.github.com/tvheadend/tvheadend/tar.gz/5abbcda4d -o tvheadend-5abbcda4d.tar.gz
printf '%s  %s\n' "$source_hash" tvheadend-5abbcda4d.tar.gz | sha256sum -c
tar -xzf tvheadend-5abbcda4d.tar.gz
src="$out/tvheadend-5abbcda4d"
(
    cd packages
    timeout 300 apt-get download gettext:arm64=0.23.1-2 \
        libssl-dev:armhf=3.5.10-1~deb13u1 libssl3t64:armhf=3.5.10-1~deb13u1 \
        libzstd1:armhf=1.5.7+dfsg-1 \
        zlib1g-dev:armhf=1:1.3.dfsg+really1.3.1-1+deb13u1 \
        zlib1g:armhf=1:1.3.dfsg+really1.3.1-1+deb13u1
    sha256sum -c --strict "$project/pvr/tvh-lean.SHA256SUMS"
    for package in *_armhf.deb; do dpkg-deb -x "$package" ../target; done
    dpkg-deb -x gettext_0.23.1-2_arm64.deb ../host
)
export TVH_CC="$compiler/bin/arm-linux-gnueabihf-gcc-14"
export TVH_SYSROOT="$sysroot" TVH_TARGET_LIB="$target_lib" TVH_TARGET_GCC="$target_gcc"
export TVH_PACKAGE_ROOT="$out/target" TVH_BUILD_ROOT="$out"
cat >arm-linux-gnueabihf-gcc <<'EOF'
#!/bin/sh
exec "$TVH_CC" --sysroot="$TVH_SYSROOT" -B"$TVH_TARGET_LIB/" -B"$TVH_TARGET_GCC/" \
    -isystem "$TVH_SYSROOT/usr/arm-linux-gnueabihf/include" \
    -isystem "$TVH_PACKAGE_ROOT/usr/include/arm-linux-gnueabihf" \
    -isystem "$TVH_PACKAGE_ROOT/usr/include" -march=armv7-a -marm -mfpu=vfpv3-d16 -mfloat-abi=hard \
    -ffile-prefix-map="$TVH_BUILD_ROOT=/build/joshbox-tvh" \
    -L"$TVH_PACKAGE_ROOT/usr/lib/arm-linux-gnueabihf" \
    -Wl,-rpath-link,"$TVH_PACKAGE_ROOT/usr/lib/arm-linux-gnueabihf" "$@"
EOF
chmod 700 arm-linux-gnueabihf-gcc
export PATH="$out:$out/host/usr/bin:$compiler/bin:$PATH"
export LD_LIBRARY_PATH="$out/host/usr/lib/aarch64-linux-gnu:$compiler/lib/aarch64-linux-gnu"
export PKG_CONFIG_LIBDIR="$out/target/usr/lib/arm-linux-gnueabihf/pkgconfig"
export PKG_CONFIG_SYSROOT_DIR="$out/target"
cd "$src"
printf '%s\n' '4.3~5abbcda4d-joshbox' > rpm/version
./configure --cc=arm-linux-gnueabihf-gcc --arch=arm --python=python3 --nowerror \
    --disable-ffmpeg_static --disable-libav --disable-linuxdvb --disable-avahi \
    --disable-dbus_1 --disable-dvbscan --disable-satip_server --disable-satip_client \
    --disable-hdhomerun_server --disable-hdhomerun_static --disable-cardclient \
    --disable-cwc --disable-cccam --disable-capmt --disable-constcw --disable-tvhcsa \
    --disable-pcloud_cache >"$out/configure.log" 2>&1 || { tail -60 "$out/configure.log"; exit 1; }
make -j2 >"$out/make.log" 2>&1 || { tail -60 "$out/make.log"; exit 1; }

runtime=$out/root
profiles=$runtime/usr/share/tvheadend/data/conf
mkdir -p "$profiles/epggrab" "$runtime/usr/bin" "$runtime/lib"
cp data/conf/profiles "$profiles/"
cp -R data/conf/epggrab/eit "$profiles/epggrab/"
cp build.linux/tvheadend "$runtime/usr/bin/"
"$compiler/bin/arm-linux-gnueabihf-strip" --strip-debug "$runtime/usr/bin/tvheadend"
for name in ld-linux-armhf.so.3 libc.so.6 libm.so.6 libgcc_s.so.1; do
    cp -L "$target_lib/$name" "$runtime/lib/"
done
for name in libssl.so.3 libcrypto.so.3 libz.so.1 libzstd.so.1; do
    cp -L "$out/target/usr/lib/arm-linux-gnueabihf/$name" "$runtime/lib/"
done
readelf -W -l -d -A "$runtime/usr/bin/tvheadend" >"$out/binary-description.txt"
(
    cd "$runtime"
    find lib usr -type f -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS
)
tar --sort=name --mtime="@$SOURCE_DATE_EPOCH" --owner=0 --group=0 --numeric-owner     -C "$runtime" -I 'gzip -n' -cf "$out/tvh-lean-root.tar.gz" .
du -sh "$runtime" "$out/tvh-lean-root.tar.gz"
