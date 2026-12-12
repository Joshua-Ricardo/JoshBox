#!/bin/sh
# Stage only a harmless TFTP read probe for the first hardware transfer.
set -eu
cd "$(dirname "$0")/.."
mkdir -p build
mkdir build/tftp-wire
(
    set -C
    printf 'JoshBox TFTP connectivity probe\n' > build/tftp-wire/probe.txt
)
chmod a-w build/tftp-wire/probe.txt build/tftp-wire
sha256sum build/tftp-wire/probe.txt
