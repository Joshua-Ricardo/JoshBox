# JoshBox setup tool

Install JoshBox onto a Fetch box without a serial cable, the way PhoenixDVR does it: put the
box into its stock **factory mode** with a remote sequence, find it on the network, and tell
it to boot JoshBox from the USB stick. After that, everything is over the network and on the
TV. Runs anywhere Python does — best on the Raspberry Pi already on your network (no Windows,
no Npcap needed, unlike Phoenix).

Formatting a fresh stick (one-off, on the Pi): partition it GPT/MBR with one FAT32 partition,
then lay down the Phoenix base so a `phoenix/` directory exists on it. After that, `prepare`
copies the JoshBox payload into `joshbox/` for you.

## One command

`joshbox_setup.py wizard` runs the whole flow — prepare the stick, enter factory mode, find
the box, install the boot hook — in order, as a dry run by default:

```
python3 joshbox_setup.py wizard                               # dry run, explains every step
python3 joshbox_setup.py --name "Bob-box" wizard              # same, named "Bob-box"
python3 joshbox_setup.py --name "Bob-box" wizard --go \
        --stick /media/usb --address 10.1.2.3                 # do it for real
```

`--name` (default `JoshBox`) sets both the on-screen name and the `<host>.local` address; it
is baked into the payload at build time (`tools/branding.py`), so there is no runtime cost and
a normal build is unchanged. Each hardware/stick step still needs `--go` (and `install` a typed
confirmation), so the wizard is safe to run and read first.

## Status (2026-12-12)

Pre-release. What works today:
- `factory_address.py` — predicts the box's factory-mode address (glibc `random()`),
  self-tested against a C reference. Smallest-seed-first, so the likely address is found fast.
- `joshbox_setup.py wizard` — the end-to-end flow above (dry run by default).
- `joshbox_setup.py prepare` — build the branded payload (`--name`) and copy it onto a mounted
  FAT32 stick's `joshbox/` (reusing the Phoenix base; never formats or partitions). Building
  needs the dev build artifacts; otherwise pass `--payload <prebuilt-dir>`.
- `joshbox_setup.py factory` — on-screen guide for the remote sequence.
- `joshbox_setup.py find` — **dry run**: shows the addresses it would probe.
- `joshbox_setup.py startup` — print the BOLT `STARTUP` values (single / robust /
  only-JoshBox) and the rollback. The robust form tries `usbdisk0/1/2` so an extra USB device
  (e.g. a second USB drive) at power-on can't knock the box into stock Fetch.
- `joshbox_setup.py install` — **dry run by default**: prints the exact factory-mode handoff
  (the verification, the `yuxing-utility.elf -env` writes, the rollback). The handoff itself —
  login, identity checks, the single `STARTUP` + `RUNLEVEL 1` NVRAM write, two-copy verify,
  reboot — is implemented in `factory_session.py`, faithful to Phoenix and gated behind
  `--go --address <ip>` plus a typed confirmation. The pure logic (NVRAM parse/verify, the
  commands, quoting) is covered by `tests/test_factory_session.py`.

Not finished, and gated off until proven on a real box (the owner has approved one test):
- Active network discovery (`discover.probe()`, ARP) — written and gated; the box test will
  settle whether it reaches the `10.x` factory address over a router or only on a direct cable.
  Until then, read the factory IP from your router and pass it to `install --address`.
- `prepare` builds and copies the payload, but formatting a fresh stick is still manual (see
  the note above); `prepare` only copies onto an already-FAT32 stick that carries the Phoenix
  base.

## Use (preview)

```
python3 joshbox_setup.py factory      # how to enter factory mode
python3 joshbox_setup.py find         # dry run: the addresses it would look at
python3 factory_address.py            # self-test the address predictor
```

## Safety

This tool only ever sets the box's boot hook to start JoshBox from the stick, and prints how
to undo it. It never formats a disk, never writes `config.bin`/`secure_factory.bin`, and
removing the stick restores the stock software. No vendor firmware or keys are in this repo.
