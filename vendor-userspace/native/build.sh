#!/bin/sh
set -eu
cd "$(dirname "$0")/../.."
root=$PWD
out=$root/build/native-probe
compiler=$root/build/toolchain/usr
sysroot=$out/sysroot
arm_lib=$sysroot/usr/arm-linux-gnueabihf/lib
gcc_lib=$sysroot/usr/lib/gcc-cross/arm-linux-gnueabihf/14
export LD_LIBRARY_PATH="$compiler/lib/aarch64-linux-gnu${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
cc="$compiler/bin/arm-linux-gnueabihf-gcc-14"
mkdir -p "$sysroot"
(cd "$out/packages" && sha256sum -c "$root/vendor-userspace/native/sysroot.SHA256SUMS")
while read -r hash package; do
    dpkg-deb -x "$out/packages/$package" "$sysroot"
done < vendor-userspace/native/sysroot.SHA256SUMS
native_cc() {
    "$cc" --sysroot="$sysroot" -B"$arm_lib/" -B"$gcc_lib/" \
        -isystem "$sysroot/usr/arm-linux-gnueabihf/include" \
        -march=armv7-a -marm -mfpu=vfpv3-d16 -mfloat-abi=hard "$@"
}
native_cc -nostdlib -static -Wl,--build-id=none vendor-userspace/native/hello.S -o "$out/hello-arm"
native_cc -O2 -Wall -Wextra -Werror -static -pthread vendor-userspace/native/compat.c -o "$out/compat-static"
native_cc -O2 -Wall -Wextra -Werror -DLOAD_PLUGIN -pthread vendor-userspace/native/compat.c -ldl -o "$out/compat-dynamic"
native_cc -O2 -Wall -Wextra -Werror -shared -fPIC vendor-userspace/native/plugin.c -o "$out/libfetchprobe.so"
python3 tools/vendor_abi.py "$out/hello-arm" "$out/compat-static" "$out/compat-dynamic" > "$out/abi.json"
(cd "$out" && sha256sum hello-arm compat-static compat-dynamic libfetchprobe.so > SHA256SUMS)
