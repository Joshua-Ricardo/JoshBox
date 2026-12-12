#!/bin/sh
# Invoke explicitly as an argument to the bundled static BusyBox shell.
# This script reads the running system's existing procfs/sysfs views.
set -eu
bb=${1:?pass the bundled BusyBox path}
case "$bb" in
    /*) ;;
    *) echo "Pass an absolute BusyBox path" >&2; exit 2 ;;
esac
"$bb" uname -srm
for file in /proc/version /proc/cpuinfo /proc/meminfo /proc/modules /proc/filesystems /proc/partitions /proc/mounts; do
    if [ -r "$file" ]; then
        printf '\n--- %s ---\n' "$file"
        "$bb" cat "$file"
    fi
done
for dir in /sys/class/block /sys/class/net /sys/class/dvb /sys/module; do
    if [ -d "$dir" ]; then
        printf '\n--- %s ---\n' "$dir"
        "$bb" ls "$dir"
    fi
done
