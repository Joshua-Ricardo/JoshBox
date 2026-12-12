#!/bin/sh
# Link against symbol-only placeholders. Deploy only nx-remote.
set -eu
cd "$(dirname "$0")/../.."
root=$PWD
out=$root/build/remote-demo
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
symbols libnxclient.so NxClient_GetDefaultJoinSettings NxClient_Join NxClient_Uninit \
    NxClient_GetDefaultAllocSettings NxClient_Alloc NxClient_Free
symbols libnexus.so NEXUS_InputClient_Acquire NEXUS_InputClient_Release NEXUS_InputClient_GetCodes
symbols libc.so.6 write usleep _exit clock_gettime
"$gcc" -Os -nostdlib -fno-builtin -fno-stack-protector -fno-pie -no-pie -march=armv7-a \
    -marm -mfpu=vfpv3-d16 -mfloat-abi=hard -Wl,--dynamic-linker=/lib/ld-linux-armhf.so.3 \
    -Wl,--no-as-needed -Wl,-s "$root/vendor-userspace/remote/nx-remote.c" \
    ./libnxclient.so ./libnexus.so ./libc.so.6 -o nx-remote
