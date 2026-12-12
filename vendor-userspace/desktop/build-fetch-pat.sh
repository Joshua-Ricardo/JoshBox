#!/bin/sh
# Build fetch-pat.so against symbol-only placeholders (no ARM libc headers needed).
set -eu
cd "$(dirname "$0")/../.."
root=$PWD
out=$root/build/desktop/fetch-pat
gcc=$root/build/toolchain/usr/bin/arm-linux-gnueabihf-gcc-14
export LD_LIBRARY_PATH="$root/build/toolchain/usr/lib/aarch64-linux-gnu${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
mkdir -p "$out"
cd "$out"
symbols() {
    soname=$1
    shift
    for symbol do
        printf '.global %s\n.type %s, %%function\n%s: bx lr\n' "$symbol" "$symbol" "$symbol"
    done | "$gcc" -x assembler - -shared -nostdlib -Wl,-soname,"$soname" -o "$soname"
}
symbols libc.so.6 getenv strcmp
symbols libdl.so.2 dlsym
"$gcc" -Os -Wall -Wextra -Werror -shared -fPIC -nostdlib -fno-builtin -fno-stack-protector \
    -march=armv7-a -marm -mfpu=vfpv3-d16 -mfloat-abi=hard -Wl,-soname,fetch-pat.so \
    -Wl,-z,defs -Wl,--no-as-needed -Wl,-s "$root/vendor-userspace/desktop/fetch-pat.c" \
    ./libc.so.6 ./libdl.so.2 -o fetch-pat.so
