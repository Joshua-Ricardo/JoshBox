#!/usr/bin/env python3
"""Execute the native test suite in the network-free generic ARM smoke VM."""
import os
from pathlib import Path
import select
import subprocess
import time


def main():
    root = Path(__file__).resolve().parents[2]
    out = root / "build" / "native-probe"
    host = root / "build/kernel-smoke/host"
    kernel = root / "build/kernel-smoke/guest/boot/vmlinuz-6.12.118+deb13-armmp"
    cpio_tool = root / "build/rescue/kernel/usr/gen_init_cpio"
    rescue = root / "build/rescue/rescue.cpio"
    initrd = out / "vm-initramfs.cpio"
    archive_list = out / "vm-overlay.list"
    files = ("hello-arm", "compat-static", "compat-dynamic", "libfetchprobe.so")
    lines = ["dir /native 0755 0 0", *(f"file /native/{name} {out/name} 0755 0 0" for name in files)]
    # The rescue initramfs already supplies Debian ARM glibc and its interpreter.
    archive_list.write_text("\n".join(lines) + "\n")
    overlay = subprocess.check_output([str(cpio_tool), "-t", "1764547200", str(archive_list)],
                                      timeout=10)
    initrd.write_bytes(rescue.read_bytes() + overlay)
    command = [
        str(host / "usr/bin/qemu-system-arm"), "-L", str(host / "usr/share/qemu"),
        "-M", "virt", "-cpu", "cortex-a15", "-smp", "2", "-m", "512", "-accel", "tcg",
        "-nodefaults", "-display", "none", "-serial", "stdio", "-monitor", "none",
        "-nic", "none", "-no-reboot", "-kernel", str(kernel), "-initrd", str(initrd),
        "-append", "console=ttyAMA0 earlycon rdinit=/init",
    ]
    env = dict(os.environ, LD_LIBRARY_PATH=str(host / "usr/lib/aarch64-linux-gnu"))
    deadline = time.monotonic() + 60
    observed = bytearray()
    sent = False
    with (out / "vm-serial.log").open("wb") as log, subprocess.Popen(
            command, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT) as vm:
        try:
            while time.monotonic() < deadline:
                if not select.select([vm.stdout], [], [], 1)[0]:
                    continue
                data = os.read(vm.stdout.fileno(), 65536)
                if not data:
                    break
                observed.extend(data)
                log.write(data)
                if not sent and b"JoshBox rescue." in observed and observed.rstrip().endswith(b"#"):
                    vm.stdin.write(
                        b"/native/hello-arm && /native/compat-static /tmp && "
                        b"/native/compat-dynamic /tmp /native/libfetchprobe.so && "
                        b"printf 'NATIVE_VM_%s\\n' OK\n")
                    vm.stdin.flush()
                    sent = True
                if b"\nNATIVE_VM_OK\r" in observed:
                    break
            if (b"\nNATIVE_VM_OK\r" not in observed or
                    observed.count(b"\nJOSHBOX_COMPAT_OK\r") != 2 or
                    b"\nJOSHBOX_NATIVE_OK\r" not in observed):
                raise RuntimeError(f"Native tests failed; inspect {out / 'vm-serial.log'}")
        finally:
            if vm.poll() is None:
                vm.terminate()
            vm.wait(timeout=5)
    print("ARM native hello, static suite and dynamic suite passed in the isolated VM")


if __name__ == "__main__":
    main()
