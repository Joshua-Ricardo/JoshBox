#!/bin/sh
# Link against symbol-only placeholders. Deploy only surface.
set -eu
cd "$(dirname "$0")/../.."
root=$PWD
out=$root/build/desktop/surface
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
symbols libnexus.so NEXUS_Platform_GetClientConfiguration \
    NEXUS_SurfaceClient_Acquire NEXUS_SurfaceClient_Release NEXUS_SurfaceClient_SetSurface \
    NEXUS_SurfaceClient_UpdateSurface NEXUS_Surface_GetDefaultCreateSettings \
    NEXUS_Surface_Create NEXUS_Surface_GetMemory NEXUS_Surface_Lock \
    NEXUS_Surface_Unlock NEXUS_Surface_Flush NEXUS_Surface_Destroy \
    NEXUS_Cec_GetDefaultSettings NEXUS_Cec_GetSettings NEXUS_Cec_SetSettings NEXUS_Cec_ReceiveMessage NEXUS_Cec_Open NEXUS_Cec_GetStatus NEXUS_Cec_TransmitMessage \
    NEXUS_Cec_Close
symbols libc.so.6 read write open close sscanf snprintf memset usleep _exit
"$gcc" -Os -Wall -Wextra -Werror -nostdlib -fno-builtin -fno-stack-protector -fno-pie -no-pie -march=armv7-a \
    -marm -mfpu=vfpv3-d16 -mfloat-abi=hard -Wl,--dynamic-linker=/lib/ld-linux-armhf.so.3 \
    -Wl,--no-as-needed -Wl,-s "$root/vendor-userspace/desktop/surface.c" \
    ./libnxclient.so ./libnexus.so ./libc.so.6 -o surface
# jb-cec: one HDMI-CEC command per run (vendor-userspace/desktop/cec.c).
"$gcc" -Os -Wall -Wextra -Werror -nostdlib -fno-builtin -fno-stack-protector -fno-pie -no-pie -march=armv7-a \
    -marm -mfpu=vfpv3-d16 -mfloat-abi=hard -Wl,--dynamic-linker=/lib/ld-linux-armhf.so.3 \
    -Wl,--no-as-needed -Wl,-s "$root/vendor-userspace/desktop/cec.c" \
    ./libnxclient.so ./libnexus.so ./libc.so.6 -o jb-cec
