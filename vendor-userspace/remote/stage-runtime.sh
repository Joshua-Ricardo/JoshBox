#!/bin/sh
# Run in the verified slot 0 signed-kernel Phoenix diagnostic.
# All extracted files and device nodes live on the RAM root.
set -eu
s=/tmp/recording-stage
i=/var/lib/phoenix/initramfs
t=/tmp/fetch-tuner
block=/dev/mmcblk0p9
test "$(uname -r)" = 4.1.20-1.9
test "$(stat -f -c %T /tmp)" = tmpfs
test "$(cat /sys/class/block/mmcblk0p9/start)" = 335906
test "$(cat /sys/class/block/mmcblk0p9/size)" = 786432
if grep -Eq '^/dev/(mmcblk|sd)' /proc/mounts; then exit 3; fi
umask 077
mkdir -p "$s/debug" "$t/lib" "$t/dev" "$t/tmp" "$t/usr/local/bin" "$t/opt/tuner-libs" "$t/opt/stock-extra" "$t/home/hybroad/share"
tar -xf "$s/debugfs.tar" -C "$s/debug"
# Stock ext4 stays unmounted. debugfs opens it read-only without -w.
debugfs() {
    /lib/ld-musl-armhf.so.1 --library-path "$s/debug/usr/lib:/lib:/usr/lib" "$s/debug/usr/sbin/debugfs" "$@" "$block"
}
cp -a "$i/lib/." "$t/lib/"
cp -a "$i/home/hybroad/lib/." "$t/opt/stock-extra/"
cp -L "$i/home/hybroad/share/.DTV_frontend_config.cfg" "$t/home/hybroad/share/"
debugfs -R "rdump /local/bin/nxserver $t/usr/local/bin/"
for f in libnexus.so libnxclient.so libjsonrpccpp-client.so; do
    debugfs -R "dump /local/lib/$f $t/lib/$f"
    test -s "$t/lib/$f"
done
for pair in libfreetype.so.6:libfreetype.so.6.13.0 libpng16.so.16:libpng16.so.16.23.0 libz.so.1:libz.so.1.2.8 libsrai.so:libsrai.so libsqlite3.so.0:libsqlite3.so.0.8.6; do
    debugfs -R "dump /local/lib/${pair#*:} $t/opt/tuner-libs/${pair%:*}"
    test -s "$t/opt/tuner-libs/${pair%:*}"
done
for f in libzebra.so libadpcm.so libpolar_scbt.so libpopt.so.0 libasound.so.2 libjson.so.0; do
    cp -L "$i/home/hybroad/lib/$f" "$t/opt/tuner-libs/"
done
debugfs -R "dump /local/lib/modules/nexus.ko $t/tmp/nexus.ko"
cd "$t"
sha256sum -c "$s/runtime.SHA256SUMS"
test ! -d /sys/module/nexus
insmod tmp/nexus.ko config=B_REFSW_BOXMODE=2
grep -Eq "^ *33 +nexus$" /proc/devices
mknod dev/nexus c 33 0
mknod dev/null c 1 3
mknod dev/urandom c 1 9
for f in usr/local/bin/nxserver/sage_*.bin usr/local/bin/nxserver/SDL_TA_verimatrix_ultra.bin; do
    ln -s "$f" "${f##*/}"
done
cp "$s"/phoenix-player "$s"/nx-remote tmp/
if grep -Eq '^/dev/(mmcblk|sd)' /proc/mounts; then exit 3; fi
echo RECORDING_RUNTIME_STAGED
