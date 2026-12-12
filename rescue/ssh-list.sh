#!/bin/sh
# Emit the selected Dropbear files for the kernel initramfs manifest.
set -eu
root=$1
out=$2
source_dir=$root/build/sources/ssh
tree=$out/ssh-packages
mkdir -p "$tree"
(cd "$source_dir" && sha256sum -c "$root/rescue/ssh.SHA256SUMS") >&2
while read -r hash file; do
    dpkg-deb -x "$source_dir/$file" "$tree"
done < "$root/rescue/ssh.SHA256SUMS"
cat <<LIST
dir /etc 0755 0 0
dir /lib 0755 0 0
dir /root 0700 0 0
dir /root/.ssh 0700 0 0
file /etc/passwd $root/rescue/passwd 0644 0 0
file /etc/group $root/rescue/group 0644 0 0
file /etc/shadow $root/rescue/shadow 0600 0 0
file /bin/ssh-start $root/rescue/ssh-start 0755 0 0
file /bin/dropbear $tree/usr/sbin/dropbear 0755 0 0
file /bin/dropbearkey $tree/usr/bin/dropbearkey 0755 0 0
LIST
libraries=$tree/usr/lib/arm-linux-gnueabihf
for name in ld-linux-armhf.so.3 libc.so.6 libcrypt.so.1 libtomcrypt.so.1 libtommath.so.1 libz.so.1 libgmp.so.10 libgcc_s.so.1; do
    file=$(realpath -e "$libraries/$name")
    test -f "$file"
    printf 'file /lib/%s %s 0755 0 0\n' "$name" "$file"
done
