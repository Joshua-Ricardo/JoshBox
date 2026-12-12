#!/usr/bin/env python3
"""JoshBox setup — one script to take a Fetch box from stock to JoshBox, no serial cable.

Run the whole thing with the wizard, which walks every step in order:

    joshbox_setup.py wizard                 # dry run: explains every step, touches nothing
    joshbox_setup.py wizard --go --stick /media/usb --address 10.1.2.3

or run any step on its own:
    1. prepare   build the USB payload (branded with --name) and copy it onto a FAT32 stick.
    2. factory   put the box into its factory mode with the remote sequence (on-screen guide).
    3. find      discover the box's factory address.
    4. install   over the box's factory login, set it to boot JoshBox from the stick.
    5. done      power-cycle; from here it is <name>.local and the TV.

Give the box a different name with --name (default JoshBox); it becomes both the on-screen
name and the <host>.local address, baked into the payload at build time (see tools/branding.py).

Anything that writes to a stick, probes the network or writes the box's NVRAM is gated: it
does nothing unless you pass --go, and `install --go` also needs the box's address and a typed
confirmation. By default every step prints exactly what it would do. The factory handoff
follows Phoenix step for step (docs/SETUP_WALKTHROUGH.md); because JoshBox boots from the
stick, it is a single verified NVRAM write — no RAM installer.
"""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

import discover
import factory_session

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
import branding  # noqa: E402

REMOTE_SEQUENCE = ["Up", "Down", "Left", "Right", "6", "9", "1", "5", "Red"]

# What BOLT's STARTUP is set to so the box boots JoshBox from the stick. The single-disk form
# only reaches usbdisk0, so an extra USB device at power-on can send the box to stock Fetch;
# the robust form tries usbdisk0/1/2. See docs/BOOT_ONLY_JOSHBOX.md. Kept identical to the
# values in tools/fetch_shell.py.
_TRY = " || ".join(f"batch -fatfs usbdisk{n}:joshbox/f00.txt" for n in (0, 1, 2))
STARTUP_SINGLE = "waitusb -t=10 && batch -fatfs usbdisk0:joshbox/f00.txt"
STARTUP_ROBUST = f"waitusb -t=10 && {_TRY}"
STARTUP_ONLY_JOSHBOX = f"{STARTUP_ROBUST} || reboot"


def resolved(args):
    """(display name, host) for this run, from --name (default JoshBox)."""
    return branding.resolve(getattr(args, "name", None))


# --- prepare: build the payload and put it on the stick --------------------------------------

def build_payload(name, out_dir) -> Path:
    """Build the branded joshbox/ payload into out_dir. Raises on missing build artifacts."""
    sys.path.insert(0, str(ROOT))
    from tools import build_usb_payload  # imported late: needs the build artifacts under build/
    build_usb_payload.build(out_dir, box_name=name)
    return out_dir


def copy_to_stick(payload_dir: Path, stick: Path) -> None:
    """Copy the payload into <stick>/joshbox/. The stick must already be FAT32 and carry the
    Phoenix base (its phoenix/ directory); this never formats or partitions anything."""
    if not stick.is_dir():
        raise SystemExit(f"stick path {stick} is not a mounted directory")
    if not (stick / "phoenix").is_dir():
        raise SystemExit(f"{stick} has no phoenix/ directory — format it and lay down the "
                         "Phoenix base first (see setup/README.md)")
    dest = stick / "joshbox"
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(payload_dir, dest)


def write_dev_flag(stick: Path) -> None:
    """Secret: drop the developer-mode flag onto the stick's state. The box copies it to the
    HDD on boot (devmode.py), unlocking restart/update/source control on the network page.
    Only for people who work on JoshBox; never ship a stick prepared with this."""
    state = stick / "joshbox-state"
    state.mkdir(exist_ok=True)
    (state / "devmode").write_text("setup\n")


def cmd_prepare(args) -> int:
    name, host = resolved(args)
    out = Path(args.payload) if args.payload else ROOT / "build/usb/joshbox"
    print(f"Prepare a JoshBox stick (name {name!r}, address {host}.local).\n")
    print("It will:")
    if not args.payload:
        print(f"  1. build the branded USB payload with tools/build_usb_payload.py --name {name!r}")
        print(f"     into {out}")
    else:
        print(f"  1. use the prebuilt payload at {out}")
    if args.stick:
        print(f"  2. copy that payload into {args.stick}/joshbox/ (the stick keeps its")
        print("     existing phoenix/ base; nothing is formatted or partitioned).")
    else:
        print("  2. (no --stick given) stop after building; copy it onto the stick yourself.")
    if getattr(args, "dev", False) and args.stick:
        print("  +  developer mode: the stick will carry the secret dev flag (box unlocks "
              "restart/update/source control).")
    if not args.go:
        print("\nDry run — nothing was built or written. To do it for real add --go")
        print("(and --stick <mounted-FAT32-path> to write the stick). Format a fresh stick")
        print("first (see setup/README.md).")
        return 0
    if not args.payload:
        try:
            build_payload(name, out)
        except Exception as exc:  # noqa: BLE001 — surface the cause, don't half-finish
            print(f"\nCould not build the payload: {exc.__class__.__name__}: {exc}")
            print("Build it on the dev machine (which has the artifacts under build/), then")
            print("re-run:  joshbox_setup.py prepare --payload <joshbox-dir> --stick <path> --go")
            return 2
        print(f"Built payload at {out}")
    if args.stick:
        copy_to_stick(out, Path(args.stick))
        print(f"Copied payload to {args.stick}/joshbox/. Eject the stick and put it in the box.")
        if getattr(args, "dev", False):
            write_dev_flag(Path(args.stick))
            print("Wrote the developer-mode flag to the stick (joshbox-state/devmode).")
    return 0


# --- factory / startup / find / install ------------------------------------------------------

def guide_factory_mode(host="joshbox") -> None:
    print("\nPut the box into factory mode:")
    print("  • Box OFF, HDMI to the TV, Ethernet to your router, JoshBox stick in the REAR USB.")
    print("  • Turn the box ON, then within 14 seconds press on the Fetch remote:")
    print("      " + "  ".join(REMOTE_SEQUENCE))
    print("  • The box restarts into factory mode (the screen may stay blank — that's normal).")
    print("  • Wait about 2 minutes, then run:  joshbox_setup.py find\n")


def cmd_factory(args) -> int:
    guide_factory_mode(resolved(args)[1])
    return 0


def cmd_startup(args) -> int:
    print("BOLT STARTUP values that boot JoshBox from the stick (see docs/BOOT_ONLY_JOSHBOX.md):\n")
    print("  single   (original; reaches usbdisk0 only — an extra USB device can boot stock Fetch):")
    print(f'    setenv -p STARTUP "{STARTUP_SINGLE}"\n')
    print("  robust   (tries usbdisk0/1/2; falls back to stock if the stick is not found):")
    print(f'    setenv -p STARTUP "{STARTUP_ROBUST}"\n')
    print("  only-joshbox   (never boots stock; retries instead — keep the stock files as a")
    print("                  serial-only recovery; do NOT delete them):")
    print(f'    setenv -p STARTUP "{STARTUP_ONLY_JOSHBOX}"\n')
    print("  rollback:")
    print('    unsetenv STARTUP\n')
    print("Confirm `show usb` numbering and that BOLT honours `||` on your box before using the")
    print("robust/only-joshbox forms. tools/fetch_shell.py has these as approved serial commands:")
    print("  bolt-show-usb, bolt-set-startup, bolt-set-startup-robust,")
    print("  bolt-set-startup-only-joshbox, bolt-unset-startup")
    return 0


def cmd_find(args) -> int:
    plan = discover.dry_run(args.max_seed)
    print(f"Would look for the box at {len(plan)} likely addresses, smallest-seed first:")
    print("  " + ", ".join(plan[:10]) + ", …")
    if not args.go:
        print("\nThis is a dry run. The network steps are not finished yet (they need a real")
        print("box to confirm the address behaviour). Re-run with --go once that is proven.")
        return 0
    print("\n--go is reserved until the hardware path is proven; refusing for safety.")
    return 2


def cmd_install(args) -> int:
    name, host = resolved(args)
    startup = STARTUP_ONLY_JOSHBOX if args.only_joshbox else STARTUP_ROBUST
    label = "only-joshbox" if args.only_joshbox else "robust"
    print(f"{name} network install — replicates Phoenix's factory-mode handoff.\n")
    print(f"Boot hook it will write — STARTUP ({label}):")
    print(f"    {startup}\n")
    print("Over the box's factory-mode root Telnet it will:")
    print(f"  1. verify the box: model contains {factory_session.SUPPORTED_MODEL}, /proc/cmdline")
    print("     has runlevel=4, eMMC CID is 32 hex, both NVRAM copies agree and RUNLEVEL=4;")
    print("  2. confirm the stock env tool's SHA-256 matches the pinned value;")
    print("  3. run, re-reading and verifying both NVRAM copies after each write:")
    for command in factory_session.FactorySession.write_commands(startup):
        print(f"       {command}")
    print("  4. reboot — BOLT then boots JoshBox from the stick.\n")
    print("It never touches config.bin / secure_factory.bin, the internal HDD or eMMC data.")
    print("Rollback (stock boot files are left intact):")
    print("  • pull the stick and power-cycle — stock Fetch boots; or")
    print("  • over serial:  unsetenv STARTUP   (see docs/BOOT_ONLY_JOSHBOX.md).\n")
    if not args.go:
        print("Dry run — nothing on the box was touched. To do the install for real:")
        print("    joshbox_setup.py install --go --address <box-factory-ip>")
        print("Find the factory IP with `find`, your router's device list, or the box test.")
        return 0
    if not args.address:
        print("--go needs --address <box-factory-ip>; refusing to guess. Nothing was touched.")
        return 2
    print(f"About to install to the box at {args.address} (it must be in factory mode).")
    if input("Type INSTALL to proceed, anything else to cancel: ").strip() != "INSTALL":
        print("Cancelled. Nothing on the box was touched.")
        return 1
    session = factory_session.FactorySession(args.address, allow_hardware=True)
    try:
        review = session.inspect()
        print(f"Verified {review['identity']} (current STARTUP: {review['startup']!r}).")
        session.install(startup, reboot=not args.no_reboot)
        print("Wrote STARTUP + RUNLEVEL 1; both NVRAM copies verified.")
        print(f"The box is rebooting into {name} ({host}.local)." if not args.no_reboot
              else "NVRAM written; not rebooted (--no-reboot). Power-cycle to boot JoshBox.")
        return 0
    except factory_session.UnsupportedBox as exc:
        print(f"Refused: {exc}")
        return 2
    finally:
        session.close()


# --- wizard: the whole flow ------------------------------------------------------------------

def cmd_wizard(args) -> int:
    name, host = resolved(args)
    go = "" if args.go else "  (dry run)"
    print("=" * 72)
    print(f"  {name} setup wizard{go}")
    print(f"  on-screen name {name!r}; network address {host}.local")
    print("=" * 72)

    print("\n[1/4] Prepare the stick")
    rc = cmd_prepare(args)
    if rc:
        return rc

    print("\n[2/4] Factory mode")
    guide_factory_mode(host)
    if args.go and not args.address:
        try:
            input("Press Enter once the box is in factory mode (about 2 minutes)… ")
        except EOFError:
            pass

    print("[3/4] Find the box")
    rc = cmd_find(args)
    # find is not proven on hardware yet; it never blocks the wizard.

    print("\n[4/4] Install the boot hook")
    rc = cmd_install(args)
    if rc:
        return rc

    print("\nDone." if args.go else "\nThat is the whole flow. Re-run with --go to perform it.")
    print(f"After the box reboots it is {name} at http://{host}.local/ and on the TV.")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--name", help="box name: on-screen name and <host>.local (default JoshBox)")
    sub = parser.add_subparsers(dest="command", required=True)

    def add_prepare(p, with_go=True):
        p.add_argument("--payload", help="use a prebuilt joshbox/ dir instead of building")
        p.add_argument("--stick", help="mounted FAT32 stick path to copy the payload onto")
        p.add_argument("--dev", action="store_true", help=argparse.SUPPRESS)  # secret: dev mode
        if with_go:
            p.add_argument("--go", action="store_true", help="actually build and/or write the stick")

    prep = sub.add_parser("prepare", help="build the payload and write the USB stick")
    add_prepare(prep)
    prep.set_defaults(fn=cmd_prepare)

    sub.add_parser("factory", help="show the remote sequence for factory mode").set_defaults(fn=cmd_factory)
    sub.add_parser("startup", help="show the BOLT STARTUP values and rollback").set_defaults(fn=cmd_startup)

    find = sub.add_parser("find", help="discover the box in factory mode")
    find.add_argument("--max-seed", type=int, default=300, help="how many likely addresses to plan")
    find.add_argument("--go", action="store_true", help="(reserved) actually probe the network")
    find.set_defaults(fn=cmd_find)

    def add_install(p, with_go=True):
        p.add_argument("--address", help="the box's factory-mode IP (10.x.x.x)")
        p.add_argument("--only-joshbox", action="store_true",
                       help="write the only-JoshBox STARTUP (never boots stock; keep stock files for recovery)")
        p.add_argument("--no-reboot", action="store_true", help="write NVRAM but do not reboot the box")
        if with_go:
            p.add_argument("--go", action="store_true",
                           help="perform the install for real (needs --address and a typed confirmation)")

    inst = sub.add_parser("install", help="over factory mode, set the box to boot JoshBox from the stick")
    add_install(inst)
    inst.set_defaults(fn=cmd_install)

    wiz = sub.add_parser("wizard", help="run the whole flow: prepare → factory → find → install")
    add_prepare(wiz)          # adds --go (shared by the whole wizard)
    add_install(wiz, with_go=False)
    wiz.add_argument("--max-seed", type=int, default=300, help=argparse.SUPPRESS)
    wiz.set_defaults(fn=cmd_wizard)

    args = parser.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
