#!/bin/sh
set -eu
export LC_ALL=C TZ=UTC SOURCE_DATE_EPOCH=1764547200
cd "$(dirname "$0")/.."
root=$PWD
sources=$root/build/sources
out=$root/build/rescue
linux=$root/build/linux-6.12.62
archive=$sources/linux-6.12.62.tar.xz
busybox=$sources/busybox-armhf.deb
mkdir -p "$out" "$out/userspace" "$out/kernel"
exec 9>"$out/.build.lock"
flock -n 9 || { echo "Rescue build already running" >&2; exit 1; }
printf '%s  %s\n' \
    13e2c685ac8fab5dd992dd105732554dae514aef350c2a8c7418e7b74eb62c13 "$archive" \
    8b35210e08d559ecc0ddb660dd96f6f9694f69eb27f1dc608f5eeda56d94509e "$busybox" |
    sha256sum -c
if [ ! -f "$linux/virt/Makefile" ]; then
    tar -xJf "$archive" -C "$root/build"
fi
dpkg-deb -x "$busybox" "$out/userspace"
bb=$out/userspace/usr/bin/busybox
readelf -h "$bb" | grep -E 'Machine:.*ARM$'
readelf -h "$bb" | grep -F 'hard-float ABI'
if readelf -l "$bb" | grep -q INTERP; then
    echo "BusyBox must be statically linked" >&2
    exit 1
fi
cat > "$out/initramfs.list" <<LIST
dir /bin 0755 0 0
dir /dev 0755 0 0
dir /proc 0555 0 0
dir /sys 0555 0 0
dir /run 0755 0 0
dir /tmp 1777 0 0
nod /dev/console 0600 0 0 c 5 1
file /bin/busybox $bb 0755 0 0
file /init $root/rescue/init 0755 0 0
file /bin/rescue-storage $root/rescue/storage 0755 0 0
file /bin/rescue-reboot $root/rescue/reboot 0755 0 0
LIST
sh "$root/rescue/ssh-list.sh" "$root" "$out" >> "$out/initramfs.list"
local_tools=$root/build/toolchain/usr
if [ -x "$local_tools/bin/arm-linux-gnueabihf-gcc-14" ]; then
    export PATH="$root/build/host/usr/bin:$local_tools/bin:$PATH"
    export LD_LIBRARY_PATH="$local_tools/lib/aarch64-linux-gnu${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
    export M4="$root/build/host/usr/bin/m4"
    export BISON_PKGDATADIR="$root/build/host/usr/share/bison"
    CROSS_COMPILE=${CROSS_COMPILE:-arm-linux-gnueabihf-}
    TARGET_CC=${TARGET_CC:-arm-linux-gnueabihf-gcc-14}
else
    CROSS_COMPILE=${CROSS_COMPILE:-arm-linux-gnueabihf-}
    TARGET_CC=${TARGET_CC:-${CROSS_COMPILE}gcc}
fi
export KBUILD_BUILD_USER=joshbox KBUILD_BUILD_HOST=build KBUILD_BUILD_VERSION=1
KBUILD_BUILD_TIMESTAMP=$(date -u -d "@$SOURCE_DATE_EPOCH")
export KBUILD_BUILD_TIMESTAMP
kmake() {
    make -C "$linux" O="$out/kernel" ARCH=arm CROSS_COMPILE="$CROSS_COMPILE" CC="$TARGET_CC" "$@"
}
KCONFIG_ALLCONFIG="$root/rescue/kernel.config" kmake allnoconfig
"$linux/scripts/config" --file "$out/kernel/.config" --set-str INITRAMFS_SOURCE "$out/initramfs.list"
kmake olddefconfig
for item in ARCH_BRCMSTB VFP SERIAL_8250_CONSOLE DEVTMPFS BCMGENET AHCI_BRCM MMC_SDHCI_BRCMSTB USB_STORAGE POWER_RESET_BRCMSTB ARM_APPENDED_DTB; do
    grep -qx "CONFIG_$item=y" "$out/kernel/.config" || { echo "Missing CONFIG_$item" >&2; exit 1; }
done
kmake -j "${JOBS:-$(nproc)}" zImage
install -m 0644 "$out/kernel/arch/arm/boot/zImage" "$out/rescue.zImage"
install -m 0644 "$out/kernel/usr/initramfs_data.cpio" "$out/rescue.cpio"
python3 "$root/rescue/dtb.py" "${1:-$root/bootlogs/uart-log-20261205-104459.log}" "$out/m616t.dtb"
cat "$out/rescue.zImage" "$out/m616t.dtb" > "$out/rescue-appended.zimg"
python3 "$root/rescue/check_image.py" "$out"
(
    cd "$out"
    sha256sum rescue.zImage rescue.cpio m616t.dtb rescue-appended.zimg > SHA256SUMS
    sha256sum -c SHA256SUMS
)
