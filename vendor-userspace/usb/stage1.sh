#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# JoshBox USB stage 1: stock signed kernel -> Alpine RAM root -> JoshBox.
# Adapted from PhoenixDVR installer/bootstrap/stage1.sh at
# 9b40ee1e908e852b91e9f9304180a6da75d6502a (GPL-3.0), https://github.com/smd81734/PhoenixDVR
# Runs as PID 1 from the stock initramfs. Writes only to tmpfs. Never mounts
# internal storage; the USB stick is mounted read-only and released.
export PATH=/bin:/sbin:/usr/bin:/usr/sbin HOME=/root TERM=vt100
unset LD_PRELOAD LD_LIBRARY_PATH ENV BASH_ENV
BB=/bin/busybox
USB=/mnt/fl-usb
ROOT=/mnt/fl-ram
shopt -s execfail
fail() { echo "JOSHBOX_STAGE1_STOPPED: $*"; echo 'Stopped in RAM. Boot settings and storage are unchanged.'; exec /bin/bash -i; }
[ "$$" = 1 ] || exit 1
echo JOSHBOX_STAGE1_BEGIN
"$BB" grep -q ' /proc ' /proc/mounts 2>/dev/null || "$BB" mount -t proc proc /proc || fail proc
"$BB" grep -q ' /sys ' /proc/mounts || "$BB" mount -t sysfs sysfs /sys || fail sysfs
[ -c /dev/null ] || "$BB" mount -t devtmpfs devtmpfs /dev || fail devtmpfs
[ "$("$BB" cat "$USB/joshbox/usb-id.txt")" = JOSHBOX_USB_V1 ] || fail marker
[ "$("$BB" cat "$USB/phoenix/usb-id.txt")" = PHOENIX_INSTALLER_USB_V2 ] || fail phoenix-marker
[ "$("$BB" uname -r)" = 4.1.20-1.9 ] || fail kernel
if "$BB" grep -E -q '^/dev/(mmcblk|sd[a-z]+)[0-9]* ' /proc/mounts; then
 "$BB" grep -E '^/dev/(mmcblk|sd)' /proc/mounts | "$BB" grep -v " $USB " && fail unexpected-mount
fi
# The stock BusyBox lacks SHA-256; use the verifier shipped with Phoenix.
CHECK=/fl-check
"$BB" mkdir -p "$CHECK" || fail verifier-directory
"$BB" cp "$USB/phoenix/check-busybox" "$CHECK/busybox" || fail verifier-copy
"$BB" cp "$USB/phoenix/check-ld-musl-armhf.so.1" "$CHECK/ld-musl-armhf.so.1" || fail verifier-copy
"$BB" chmod 755 "$CHECK/ld-musl-armhf.so.1" "$CHECK/busybox" || fail verifier-mode
"$BB" ln -sf ld-musl-armhf.so.1 "$CHECK/libc.musl-armv7.so.1" || fail verifier-link
sha() { "$CHECK/ld-musl-armhf.so.1" --library-path "$CHECK" "$CHECK/busybox" sha256sum "$@"; }
"$BB" grep -E '  phoenix/(base-rootfs\.tar\.gz|check-busybox|check-ld-musl-armhf\.so\.1)$' "$USB/phoenix/SHA256SUMS" > "$CHECK/phoenix-sums" || fail phoenix-sums
[ "$("$BB" wc -l < "$CHECK/phoenix-sums")" = 3 ] || fail phoenix-sums-count
(cd "$USB" && sha -c "$CHECK/phoenix-sums") || fail phoenix-checksums
(cd "$USB/joshbox" && sha -c SHA256SUMS) || fail joshbox-checksums
"$BB" mkdir -p "$ROOT"
"$BB" mount -t tmpfs -o size=512m,mode=0755 tmpfs "$ROOT" || fail tmpfs
(cd "$ROOT" && "$BB" tar -xzf "$USB/phoenix/base-rootfs.tar.gz") || fail rootfs
"$BB" mkdir -p "$ROOT/var/lib/phoenix/initramfs" "$ROOT/var/lib/joshbox" "$ROOT/proc" "$ROOT/sys" "$ROOT/dev/pts"
for dir in lib usr/lib home/hybroad/lib home/hybroad/share; do
 [ -d "/$dir" ] || continue
 "$BB" mkdir -p "$ROOT/var/lib/phoenix/initramfs/$dir"
 "$BB" cp -a "/$dir/." "$ROOT/var/lib/phoenix/initramfs/$dir/" || fail vendor-libraries
done
"$BB" mkdir -m 700 "$ROOT/tmp/recording-stage" || fail stage
while read -r digest name; do
 "$BB" cp "$USB/joshbox/$name" "$ROOT/tmp/recording-stage/$name" || fail "payload $name"
done < "$USB/joshbox/SHA256SUMS"
"$BB" cp "$USB/joshbox/SHA256SUMS" "$ROOT/tmp/recording-stage/" || fail payload-sums
"$BB" cp "$USB/joshbox/init.sh" "$ROOT/var/lib/joshbox/init.sh" || fail init
"$BB" cat > "$ROOT/etc/inittab" <<'INIT'
::sysinit:/bin/mount -t devpts devpts /dev/pts
ttyS0::wait:/bin/sh /var/lib/joshbox/init.sh
ttyS0::respawn:/bin/sh -i
::ctrlaltdel:/sbin/reboot
INIT
"$BB" umount "$USB" || fail usb-unmount
"$BB" mount -o move /sys "$ROOT/sys" || fail sys
"$BB" mount -o move /proc "$ROOT/proc" || fail proc
"$BB" mount -o move /dev "$ROOT/dev" || fail dev
"$BB" mkdir -p "$ROOT/dev/pts" || fail devpts-directory
cd / || fail cwd
exec "$ROOT/lib/ld-musl-armhf.so.1" --library-path "$ROOT/lib" "$ROOT/bin/busybox" switch_root -c /dev/console "$ROOT" /sbin/init
fail switch-root
