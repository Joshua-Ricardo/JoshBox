#!/usr/bin/env python3
"""JoshBox setup — one script to take a Fetch box from stock to JoshBox, no serial cable.

The wizard walks every step in order, stopping for you at each one ("Now plug the stick into
the box and press Enter"):

    joshbox_setup.py wizard                                   # dry run: explains, touches nothing
    joshbox_setup.py wizard --go --stick /media/$USER/STICK --payload build/usb/joshbox

or run any step on its own (Linux PC or Raspberry Pi; Python 3 standard library only):
    prepare   build the USB payload (branded with --name) and copy it onto a FAT32 stick.
    factory   show the remote sequence that puts the box into factory mode.
    find      find the box's factory address by reading a passive tcpdump capture.
    network   the temporary 10.x address this computer needs (prints the sudo command).
    check     read-only: identity, slot 0, memory layout, the stick in the box, stock files.
    install   check again, then set the box to boot JoshBox from the stick (types INSTALL).
    startup   show the BOLT STARTUP values and the serial rollback.

Give the box a different name with --name (default JoshBox); it becomes both the on-screen
name and the <host>.local address, baked into the payload at build time (see tools/branding.py).

This tool never runs as root. The two things that need root — capturing packets and adding the
temporary address — are printed as exact `sudo` commands for you to run. Anything that writes
to a stick or talks to the box needs --go; the NVRAM write also needs a typed INSTALL after
every read-only check has passed. The factory handoff follows Phoenix's EthernetTransport
(pinned 9b40ee1); because JoshBox boots from the stick it is one verified NVRAM write (RUNLEVEL
1 + the robust STARTUP), with no RAM installer.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import discover
import factory_session
import netsetup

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
    # Never leave a half-written joshbox/ (issue #17): copy to joshbox.new/, flush it, check
    # it against the payload's own SHA256SUMS (what stage1.sh checks at boot), then swap it in
    # with two renames, keeping the previous payload as joshbox.old/.
    dest, new, old = stick / "joshbox", stick / "joshbox.new", stick / "joshbox.old"
    if new.exists():
        shutil.rmtree(new)
    shutil.copytree(payload_dir, new)
    sync()
    problem = payload_problem(new)
    if problem:
        shutil.rmtree(new, ignore_errors=True)
        raise SystemExit(f"the copy on the stick is not right ({problem}); the stick is unchanged")
    if dest.exists():
        if old.exists():
            shutil.rmtree(old)
        dest.rename(old)
    new.rename(dest)
    sync()


def sync() -> None:
    """Flush the stick's writes (os.sync is Unix-only; on Windows, eject the stick)."""
    if hasattr(os, "sync"):
        os.sync()


def payload_problem(folder: Path):
    """None when every file SHA256SUMS lists is present and matches, else what is wrong."""
    import hashlib
    try:
        lines = (folder / "SHA256SUMS").read_text().splitlines()
    except OSError:
        return "no SHA256SUMS"
    if not lines:
        return "empty SHA256SUMS"
    for line in lines:
        digest, _, name = line.partition("  ")
        try:
            data = (folder / name).read_bytes()
        except OSError:
            return f"{name} is missing"
        if hashlib.sha256(data).hexdigest() != digest:
            return f"{name} does not match SHA256SUMS"
    return None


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


# --- shared helpers ----------------------------------------------------------------------------

def ask(prompt: str) -> str:
    """Prompt the person at the keyboard. Kept separate so the tests can answer for them."""
    try:
        return input(prompt)
    except EOFError:
        return ""


def default_log_dir() -> Path:
    return Path.home() / "joshbox-setup-logs" / time.strftime("%Y%m%d-%H%M%S")


def make_log_dir(path) -> Path:
    """A private folder for this session's evidence (capture, terminal transcript, review).
    It lives outside the repository; never commit or publish what is in it."""
    folder = Path(path) if path else default_log_dir()
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    return folder


def save_json(folder: Path, name: str, data) -> None:
    target = folder / name
    target.write_text(json.dumps(data, indent=2, default=sorted) + "\n")
    target.chmod(0o600)


def pick_interface(args):
    """The PC port facing the box (--interface, else the first port that is up)."""
    return netsetup.choose_interface(netsetup.list_interfaces(), getattr(args, "interface", None))


def stick_ready(stick: Path) -> str | None:
    """A plain reason the mounted stick is not ready for the box, or None."""
    for rel, marker in factory_session.STICK_MARKERS.items():
        try:
            if (stick / rel).read_text().strip() != marker:
                return f"{rel} on the stick does not say {marker}"
        except OSError:
            return f"the stick has no {rel}"
    for name in factory_session.STICK_BOOT_FILES + ("SHA256SUMS",):
        if not (stick / "joshbox" / name).is_file():
            return f"the stick has no joshbox/{name}"
    return None


def describe_sightings(found) -> None:
    for entry in found:
        seed = discover.seed_for(entry["ip"])
        hint = f"; matches seed {seed}" if seed is not None else ""
        print(f"  {entry['ip']:<16} MAC {entry['mac']}  ({'/'.join(sorted(entry['kinds']))}, "
              f"{entry['count']} packets{hint})")


def payload_sums(args) -> str | None:
    """The host payload's SHA256SUMS, if --payload names one (the stick must match it)."""
    payload = getattr(args, "payload", None)
    if payload and (Path(payload) / "SHA256SUMS").is_file():
        return (Path(payload) / "SHA256SUMS").read_text()
    return None


# --- factory / startup ---------------------------------------------------------------------------

def guide_factory_mode(host="joshbox") -> None:
    print("\nPut the box into factory mode:")
    print("  - Box OFF, HDMI to the TV, Ethernet to this computer (or the same router), the")
    print("    JoshBox stick in the box's REAR USB port, no other USB devices.")
    print("  - Turn the box ON, then within 14 seconds press on the Fetch remote:")
    print("      " + "  ".join(REMOTE_SEQUENCE))
    print("  - The box restarts into factory mode. The TV may stay blank; that's normal.")
    print("  - It takes about 2 minutes before the box answers on the network.\n")


def cmd_factory(args) -> int:
    guide_factory_mode(resolved(args)[1])
    return 0


def cmd_startup(args) -> int:
    print("BOLT STARTUP values that boot JoshBox from the stick (see docs/BOOT_ONLY_JOSHBOX.md):\n")
    print("  robust   (what `install` writes: tries usbdisk0/1/2; falls back to stock Fetch if the")
    print("            stick is not found — pull the stick and power-cycle to get stock back):")
    print(f'    setenv -p STARTUP "{STARTUP_ROBUST}"\n')
    print("  single   (original; reaches usbdisk0 only — an extra USB device can boot stock Fetch):")
    print(f'    setenv -p STARTUP "{STARTUP_SINGLE}"\n')
    print("  only-joshbox   (never boots stock; retries instead. NOT for gift boxes: pulling the")
    print("                  stick no longer recovers it, only serial does):")
    print(f'    setenv -p STARTUP "{STARTUP_ONLY_JOSHBOX}"\n')
    print("  rollback (serial BOLT prompt):")
    print('    unsetenv STARTUP\n')
    print("tools/fetch_shell.py has these as approved serial commands:")
    print("  bolt-show-usb, bolt-set-startup, bolt-set-startup-robust,")
    print("  bolt-set-startup-only-joshbox, bolt-unset-startup")
    return 0


# --- find: passive discovery -----------------------------------------------------------------

def print_capture_help(interface: str, pcap: str) -> None:
    print("Start this capture in a second terminal and leave it running (it needs sudo; it only")
    print("listens, nothing is sent, and it writes to that one file):")
    print(f"    {discover.tcpdump_command(interface, pcap)}")


def print_probe_fallback(interface: str) -> None:
    print("If the capture stays silent, the box may not announce itself. Phoenix's own method")
    print("is an active ARP search (it sends ARP requests on that port only; needs sudo):")
    print(f"    cd {Path(__file__).resolve().parent} && sudo python3 discover.py probe "
          f"--interface {interface} --go")


def cmd_find(args) -> int:
    try:
        iface = pick_interface(args)["name"]
    except ValueError as exc:
        iface = args.interface or "eth0"
        print(f"({exc}; showing commands for {iface})")
    if not args.pcap:
        pcap = str(default_log_dir() / "factory.pcap")
        print("Find the box's factory-mode address by listening for it (passive).\n")
        print(f"1. mkdir -p {Path(pcap).parent}")
        print("2. " + discover.tcpdump_command(iface, pcap))
        print("3. Put the box into factory mode (`joshbox_setup.py factory`).")
        print(f"4. joshbox_setup.py find --pcap {pcap}\n")
        print_probe_fallback(iface)
        plan = discover.dry_run(args.max_seed)
        print(f"\nThe address is predicted to be one of {len(plan)} likely ones (smallest seed "
              "first; unproven):")
        print("  " + ", ".join(plan[:8]) + ", ...")
        return 0
    ignore = [i["mac"] for i in netsetup.list_interfaces()]
    print(f"Watching {args.pcap} for up to {args.seconds:.0f} s for a factory-mode 10.x address...")
    found = discover.watch_pcap(args.pcap, args.seconds, ignore_macs=ignore, first=False)
    if not found:
        print("Nothing seen from a 10.x address.")
        print_probe_fallback(iface)
        return 1
    print("Seen:")
    describe_sightings(found)
    print(f"\nNext:  joshbox_setup.py network --address {found[0]['ip']}")
    return 0


# --- network: the temporary PC address (Phoenix TemporaryIPv4) -------------------------------

def plan_alias(address: str, iface: str):
    """(alias, add, remove, conflict) for a box at `address` reached through `iface`."""
    alias = netsetup.host_alias(address)
    add, remove = netsetup.alias_commands(alias, iface, netsetup.nm_manages(iface))
    try:
        conflict = netsetup.alias_conflict(address, alias, iface, netsetup.current_addresses())
    except (OSError, subprocess.SubprocessError):
        conflict = None
    return alias, add, remove, conflict


def cmd_network(args) -> int:
    if not args.address or not discover.is_factory_address(args.address):
        print("Give the box's factory address: --address 10.a.b.c (from `find`).")
        return 2
    try:
        iface = pick_interface(args)["name"]
    except ValueError as exc:
        print(f"{exc}.")
        return 2
    alias, add, remove, conflict = plan_alias(args.address, iface)
    if conflict:
        print(f"Don't add the address: {conflict}")
        return 2
    print(f"To reach the box at {args.address}, this computer needs the temporary address "
          f"{alias}/24 on {iface}")
    print("(what Phoenix does; it only affects the box's 10.x network on that port).\n")
    print(f"  add:     {add}")
    print(f"  remove:  {remove}    (when you have finished)\n")
    ready = netsetup.alias_ready(alias)
    print(f"Status: {alias} is {'present — ready' if ready else 'not present yet'}.")
    return 0 if ready else 1


# --- check / install: over the factory login ------------------------------------------------

def print_review(review: dict, report: dict | None) -> None:
    print(f"  box:        {review['identity']}")
    print(f"  slots:      KERNEL={review['kernel']} ROOTFS={review['rootfs']}  "
          f"MEMCONFIG ok  RUNLEVEL={review['runlevel']}")
    print(f"  STARTUP:    {'(not set)' if review['startup_absent'] else repr(review['startup'])}")
    if report:
        print(f"  stick:      {report['stick']['device']} at {report['stick']['mount']} "
              "(markers + boot files read back ok)")
        print(f"  runtime:    {report['runtime']}"
              + (f" from {report['runtime_root']}" if report.get("runtime_root") else ""))
        print("  env tool:   SHA-256 matches the pinned Phoenix value")


def open_session(args, address: str, log_dir: Path):
    """Connect (gated by the caller) and run the read-only checks. Returns (session, review,
    report), or raises UnsupportedBox / OSError."""
    alias = netsetup.host_alias(address)
    session = factory_session.FactorySession(address, allow_hardware=True, source=alias,
                                             transcript=str(log_dir / "factory-terminal.log"))
    review = session.inspect()
    print("Box identity and settings ok. Checking the stick and the stock files "
          "(this can take a minute)...")
    report = session.preflight(expected_stick_sums=payload_sums(args),
                               allow_unverified_runtime=getattr(args, "allow_unverified_runtime", False))
    save_json(log_dir, "original-device.json",
              {"factory_ip": address, "review": review, "preflight": report})
    return session, review, report


def connection_ready(address: str, iface: str) -> bool:
    alias, add, _remove, conflict = plan_alias(address, iface)
    if conflict:
        print(f"Refused: {conflict}")
        return False
    if not netsetup.alias_ready(alias):
        print(f"This computer can't reach {address} yet. First run:\n    {add}")
        print("(`joshbox_setup.py network --address ...` explains it.) Nothing on the box was touched.")
        return False
    return True


def cmd_check(args) -> int:
    print("Read-only check of a box in factory mode: identity, slot, memory layout, the stick")
    print("in the box, and the stock files JoshBox needs. Nothing is written.\n")
    if not args.go:
        print("Dry run — nothing was contacted. To run the check:")
        print("    joshbox_setup.py check --go --address <box-factory-ip>")
        return 0
    if not args.address or not discover.is_factory_address(args.address):
        print("--go needs --address 10.a.b.c (from `find`). Nothing was touched.")
        return 2
    try:
        iface = pick_interface(args)["name"]
    except ValueError as exc:
        print(f"{exc}.")
        return 2
    if not connection_ready(args.address, iface):
        return 2
    log_dir = make_log_dir(args.log_dir)
    session = None
    try:
        session, review, report = open_session(args, args.address, log_dir)
        print("\nAll checks passed:")
        print_review(review, report)
        print(f"\nEvidence saved in {log_dir}")
        return 0
    except factory_session.UnsupportedBox as exc:
        print(f"\nStopped: {exc}")
        print(f"Evidence saved in {log_dir}")
        return 2
    except (OSError, TimeoutError, EOFError, ValueError) as exc:
        print(f"\nCould not talk to the box: {exc.__class__.__name__}: {exc}. Nothing was changed.")
        return 2
    finally:
        if session:
            session.close()


def startup_for(args):
    if getattr(args, "only_joshbox", False):
        return STARTUP_ONLY_JOSHBOX, "only-joshbox"
    return STARTUP_ROBUST, "robust"


def print_install_plan(args) -> None:
    startup, label = startup_for(args)
    print(f"Boot hook it will write — STARTUP ({label}):")
    print(f"    {startup}\n")
    if label == "only-joshbox":
        print("WARNING: only-joshbox never falls back to stock Fetch. Pulling the stick will NOT")
        print("recover this box; only a serial cable will. Don't use it on a gift box.\n")
    print("Over the box's factory-mode root Telnet it will:")
    print(f"  1. check (read-only): model {factory_session.SUPPORTED_MODEL} in factory mode, eMMC")
    print("     identity, both NVRAM copies agree, KERNEL=0 ROOTFS=0, MEMCONFIG as Phoenix expects,")
    print("     the stock env tool's pinned SHA-256, the JoshBox stick in the box (read back), and")
    print("     the slot-0 vendor files against the stick's runtime.SHA256SUMS;")
    print("  2. show you the result and ask you to type INSTALL;")
    print("  3. run, re-reading and verifying both NVRAM copies after each write:")
    for command in factory_session.FactorySession.write_commands(startup):
        print(f"       {command}")
    print("  4. reboot — BOLT then boots JoshBox from the stick.\n")
    print("It never touches config.bin / secure_factory.bin, the internal HDD or eMMC data.")
    print("Rollback (stock boot files are left intact):")
    print("  - pull the stick and power-cycle — stock Fetch boots; or")
    print("  - over serial:  unsetenv STARTUP   (see docs/BOOT_ONLY_JOSHBOX.md).\n")


def confirm_and_install(session, args, name, host) -> int:
    startup, _label = startup_for(args)
    if ask("Type INSTALL to write the boot settings, anything else to stop: ").strip() != "INSTALL":
        print("Stopped. Nothing on the box was changed.")
        return 1
    result = session.install(startup, reboot=not args.no_reboot)
    print("Wrote RUNLEVEL 1 and STARTUP; both NVRAM copies verified.")
    print(f"The box is restarting into {name} ({host}.local)." if result["rebooted"]
          else "Not restarted (--no-reboot). Power-cycle the box to start JoshBox.")
    return 0


def cmd_install(args) -> int:
    name, host = resolved(args)
    print(f"{name} network install — replicates Phoenix's factory-mode handoff.\n")
    print_install_plan(args)
    if not args.go:
        print("Dry run — nothing on the box was touched. To do the install for real:")
        print("    joshbox_setup.py install --go --address <box-factory-ip>")
        print("Find the factory IP with `find`, then add the PC address with `network`.")
        return 0
    if not args.address or not discover.is_factory_address(args.address):
        print("--go needs --address 10.a.b.c (from `find`); refusing to guess. Nothing was touched.")
        return 2
    try:
        iface = pick_interface(args)["name"]
    except ValueError as exc:
        print(f"{exc}.")
        return 2
    if not connection_ready(args.address, iface):
        return 2
    log_dir = make_log_dir(args.log_dir)
    session = None
    try:
        session, review, report = open_session(args, args.address, log_dir)
        print("\nAll checks passed:")
        print_review(review, report)
        print()
        return confirm_and_install(session, args, name, host)
    except factory_session.UnsupportedBox as exc:
        print(f"\nStopped: {exc}")
        return 2
    except (OSError, TimeoutError, EOFError, ValueError) as exc:
        print(f"\nCould not finish talking to the box: {exc.__class__.__name__}: {exc}.")
        print("If this happened after you typed INSTALL, keep the box powered on and check the")
        print(f"log in {log_dir} before doing anything else.")
        return 2
    finally:
        if session:
            session.close()
        print(f"Evidence saved in {log_dir}")


# --- wizard: the whole flow, one step at a time ---------------------------------------------

WIZARD_STEPS = (
    "Prepare the stick on this computer",
    "Move the stick to the box and connect the cable",
    "Start listening for the box",
    "Put the box into factory mode",
    "Find the box's address",
    "Give this computer an address on the box's network",
    "Check the box (read-only)",
    "Install the boot setting",
)


def step(number: int) -> None:
    print(f"\n[{number}/{len(WIZARD_STEPS)}] {WIZARD_STEPS[number - 1]}")
    print("-" * 72)


def wait_enter(text: str) -> bool:
    """Ask to press Enter; typing q stops. Returns False to stop."""
    return ask(f"{text} (Enter to continue, q to stop) ").strip().lower() != "q"


def wizard_dry_run(args, name, host) -> int:
    print("Dry run: this only explains the steps. Run it with --go to be walked through them;")
    print("it stops before every step and asks before anything is written.\n")
    for number, title in enumerate(WIZARD_STEPS, 1):
        print(f"  {number}. {title}")
    print("\nWhat needs sudo (you type these yourself; the tool never runs as root):")
    print("  - a passive capture:  " + discover.tcpdump_command("eth0", "<log-folder>/factory.pcap"))
    print("  - the temporary address:  sudo ip addr add 10.a.b.X/24 dev eth0   (and `del` after;")
    print("    with NetworkManager, a temporary `nmcli` profile instead — the tool prints which)")
    print("\nThe install always writes the robust STARTUP (falls back to stock Fetch without the")
    print("stick). Nothing is written to the box before you type INSTALL.\n")
    rc = cmd_prepare(args)
    return rc


def cmd_wizard(args) -> int:
    name, host = resolved(args)
    print("=" * 72)
    print(f"  {name} setup wizard{'' if args.go else '  (dry run)'}")
    print(f"  on-screen name {name!r}; network address {host}.local")
    print("=" * 72)
    if not args.go:
        return wizard_dry_run(args, name, host)
    log_dir = make_log_dir(args.log_dir)
    print(f"Evidence for this session goes in {log_dir} (keep it private).")

    # 1. stick
    step(1)
    if args.stick:
        rc = cmd_prepare(args)
        if rc:
            return rc
        problem = stick_ready(Path(args.stick))
        if problem:
            print(f"The stick isn't ready: {problem}. Fix it (setup/README.md steps 2-4) and rerun.")
            return 2
        print("The stick has phoenix/ and joshbox/. Now eject it safely (file manager > Eject, or")
        print(f"`sync; udisksctl unmount -b <device>`).")
    else:
        print("Prepare the stick first (FAT32 + phoenix/ + joshbox/; setup/README.md steps 2-4),")
        print("or rerun with --stick <mount> --payload <joshbox-dir> to copy it now.")
    if not wait_enter("Is the stick prepared and ejected?"):
        return 1

    # 2. stick into the box, cable
    step(2)
    print("  - Make sure the box is OFF (unplugged).")
    print("  - Now plug the stick into the box's REAR USB port. Remove any other USB devices.")
    print("  - HDMI from the box to the TV.")
    print("  - Ethernet from the box to this computer's spare Ethernet port (most reliable), or")
    print("    to the same router/switch this computer is cabled to.")
    if not wait_enter("Done?"):
        return 1
    while True:
        try:
            iface = pick_interface(args)
            break
        except ValueError as exc:
            print(f"{exc}.")
            if not wait_enter("Check the cable (the box can stay off for now)."):
                return 1
    print(f"Using {iface['name']} ({'Wi-Fi' if iface['wireless'] else 'cable'}).")
    if iface["wireless"]:
        print("Wi-Fi only works if the router passes it through to the box's cable; a direct")
        print("cable is more reliable (rerun with --interface eth0).")
    if not iface["up"]:
        print(f"{iface['name']} has no link yet; that's expected while the box is off.")

    # 3. capture
    step(3)
    pcap = str(log_dir / "factory.pcap")
    if args.address:
        print(f"Skipping: you gave the address {args.address}.")
    else:
        print_capture_help(iface["name"], pcap)
        if not wait_enter("Is it running (it prints 'listening on ...')?"):
            return 1

    # 4. factory mode
    step(4)
    guide_factory_mode(host)
    if not wait_enter("Press Enter as soon as you've pressed Red."):
        return 1

    # 5. find
    step(5)
    address = args.address
    if not address:
        print(f"Listening for up to {args.listen_seconds:.0f} s (the box needs about 2 minutes)...")
        found = discover.watch_pcap(pcap, args.listen_seconds,
                                    ignore_macs=[i["mac"] for i in netsetup.list_interfaces()])
        if found:
            print("Seen:")
            describe_sightings(found)
            address = found[0]["ip"]
        else:
            print("Nothing heard from a 10.x address.")
            print_probe_fallback(iface["name"])
        typed = ask(f"Box address{f' [{address}]' if address else ''} (blank to "
                    f"{'accept' if address else 'stop'}): ").strip()
        address = typed or address
        save_json(log_dir, "discovery.json", {"seen": [dict(e, kinds=sorted(e["kinds"]))
                                                       for e in found], "used": address})
    if not address or not discover.is_factory_address(address):
        print("No valid factory address (10.a.b.c). Stopped; nothing on the box was changed.")
        print("Turn the box off and on to leave factory mode.")
        return 1
    print(f"The box is at {address}.")

    # 6. temporary address
    step(6)
    alias, add, remove, conflict = plan_alias(address, iface["name"])
    if conflict:
        print(f"Stopped: {conflict}")
        return 2
    print("Run this in the second terminal (stop the capture first with Ctrl-C, or use a third):")
    print(f"    {add}")
    while not netsetup.alias_ready(alias):
        if not wait_enter(f"Waiting for {alias} to appear on this computer."):
            print(f"Stopped. If you added it, remove it with:  {remove}")
            return 1
    print(f"{alias} is ready.")

    # 7. check
    step(7)
    session = None
    try:
        try:
            session, review, report = open_session(args, address, log_dir)
        except factory_session.UnsupportedBox as exc:
            print(f"\nStopped: {exc}")
            return 2
        print("\nAll checks passed:")
        print_review(review, report)

        # 8. install
        step(8)
        print_install_plan(args)
        return confirm_and_install(session, args, name, host)
    except (OSError, TimeoutError, EOFError, ValueError) as exc:
        print(f"\nCould not finish talking to the box: {exc.__class__.__name__}: {exc}.")
        print(f"Keep the box powered on and check {log_dir} before doing anything else.")
        return 2
    finally:
        if session:
            session.close()
        print("\nAfterwards:")
        print(f"  - remove the temporary address:  {remove}")
        print("  - stop the capture with Ctrl-C (if still running)")
        print(f"  - evidence is in {log_dir}")
        print(f"  - for {host}.local, move the box's cable to your router (JoshBox uses DHCP).")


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

    def add_link(p):
        p.add_argument("--interface", help="this computer's port facing the box (default: first up)")

    def add_box(p):
        add_link(p)
        p.add_argument("--address", help="the box's factory-mode IP (10.x.x.x)")
        p.add_argument("--log-dir", help="where to keep this session's evidence "
                                         "(default ~/joshbox-setup-logs/<time>)")
        p.add_argument("--allow-unverified-runtime", action="store_true",
                       help="go on if the box's stock files can't be read (only after the first "
                            "hardware test shows why; a mismatch still stops)")

    prep = sub.add_parser("prepare", help="build the payload and write the USB stick")
    add_prepare(prep)
    prep.set_defaults(fn=cmd_prepare)

    sub.add_parser("factory", help="show the remote sequence for factory mode").set_defaults(fn=cmd_factory)
    sub.add_parser("startup", help="show the BOLT STARTUP values and rollback").set_defaults(fn=cmd_startup)

    find = sub.add_parser("find", help="find the box's factory address (passive capture)")
    add_link(find)
    find.add_argument("--pcap", help="read this tcpdump capture file (or - for stdin)")
    find.add_argument("--seconds", type=float, default=180.0, help="how long to watch the capture")
    find.add_argument("--max-seed", type=int, default=300, help="how many likely addresses to list")
    find.set_defaults(fn=cmd_find)

    net = sub.add_parser("network", help="show/check the temporary PC address for the box's network")
    add_link(net)
    net.add_argument("--address", help="the box's factory-mode IP (10.x.x.x)")
    net.set_defaults(fn=cmd_network)

    check = sub.add_parser("check", help="read-only check of a box in factory mode")
    add_box(check)
    check.add_argument("--payload", help="the joshbox/ payload the stick should match")
    check.add_argument("--go", action="store_true", help="actually connect to the box (read-only)")
    check.set_defaults(fn=cmd_check)

    inst = sub.add_parser("install", help="over factory mode, set the box to boot JoshBox from the stick")
    add_box(inst)
    inst.add_argument("--payload", help="the joshbox/ payload the stick should match")
    inst.add_argument("--only-joshbox", action="store_true", help=argparse.SUPPRESS)
    inst.add_argument("--no-reboot", action="store_true", help="write NVRAM but do not reboot the box")
    inst.add_argument("--go", action="store_true",
                      help="perform the install for real (needs --address and a typed confirmation)")
    inst.set_defaults(fn=cmd_install)

    wiz = sub.add_parser("wizard", help="the whole flow, step by step, with prompts")
    add_prepare(wiz)          # adds --go (shared by the whole wizard)
    add_box(wiz)
    wiz.add_argument("--listen-seconds", type=float, default=240.0, help=argparse.SUPPRESS)
    wiz.add_argument("--no-reboot", action="store_true", help=argparse.SUPPRESS)
    wiz.set_defaults(fn=cmd_wizard)

    args = parser.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
