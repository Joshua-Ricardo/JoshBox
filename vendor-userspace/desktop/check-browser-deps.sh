#!/bin/sh
set -eu
d=/tmp/recording-stage/debug
r=/tmp/fetch-tuner
out=$r/opt/desktop-libs
test "$(stat -f -c %T "$r")" = tmpfs
! grep -Eq '^/dev/(mmcblk|sd)' /proc/mounts
test "$(cat /sys/class/block/mmcblk0p9/start)" = 335906
test "$(cat /sys/class/block/mmcblk0p9/size)" = 786432
mkdir -p "$out"
copy() {
    /lib/ld-musl-armhf.so.1 --library-path "$d/usr/lib:/lib:/usr/lib" "$d/usr/sbin/debugfs" \
        -R "dump $1/$2 $out/$3" /dev/mmcblk0p9
    test -s "$out/$3"
}
for pair in libxml2.so.2:libxml2.so.2.9.3 libnxpl.so:libnxpl.so libv3ddriver.so:libv3ddriver.so libudev.so.0:libudev.so.0.13.0; do
    copy /local/lib "${pair#*:}" "${pair%:*}"
done
for pair in libstream.so:lib_stream_7252_1.0.6222_browser.so libdbus-1.so.3:libdbus-1.so.3.8.3 libxslt.so.1:libxslt.so.1.1.28; do
    copy /hybroad/chrome/lib "${pair#*:}" "${pair%:*}"
done
for f in libnss3.so libnssutil3.so libsmime3.so libsoftokn3.so libplds4.so libplc4.so libnspr4.so; do
    copy /hybroad/chrome/lib "$f" "$f"
done
timeout 8 chroot "$r" /lib/ld-linux-armhf.so.3 --library-path /opt/desktop-libs:/lib:/opt/tuner-libs:/opt/stock-extra --list /tmp/desktop-browser.elf
