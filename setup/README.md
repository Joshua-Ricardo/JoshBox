# Set up a JoshBox

This guide turns a Fetch Mighty box into a JoshBox. You don't need to open the box or use a
serial cable. Allow about an hour. Nothing on the box is erased: if you take the USB stick out,
the original Fetch software starts again.

> **Before you start: what doesn't work yet (December 2026).**
> - **No download yet.** You need a ready-made JoshBox folder (`joshbox/`) from someone who
>   builds JoshBox. There is no public release to download yet.
> - **The network install (step 5) hasn't been proven on a real box yet.** It has passed
>   offline tests only; see [First hardware test](#first-hardware-test-owner-december-2026).
>   It needs a Linux computer or a Raspberry Pi, and `sudo` for two commands it prints.
> - **Updates** come from this project's GitHub Releases and need no setup, but there is no
>   signed release yet.
> - **Recording to the box's hard drive** has only been switched on for the author's own disk.
>   On other boxes the drive is read-only for now, and recordings are kept in memory.

## 1. What you need

- A **Fetch Mighty** (second generation, Broadcom BCM7252). The installer checks the model and
  stops if the box is a different one.
- A **USB stick of 4 to 32 GB**. Formatting it in step 2 erases everything on it.
- An **Ethernet cable** to your router, an **HDMI cable** to the TV, and the **Fetch remote**.
- A **computer** with **Python 3**. Preparing the stick works on Windows, Mac or Linux; the
  network install (step 5) needs **Linux or a Raspberry Pi**, ideally with a spare Ethernet
  port for a direct cable to the box.
- This `setup/` folder, and the `joshbox/` folder from step 0 above.

In the commands below, type `python3` on a Mac or Linux and `py` on Windows. Run them from
inside the `setup/` folder.

## 2. Format the USB stick (FAT32)

- **Windows:** in File Explorer, right-click the stick › **Format…** › File system **FAT32** ›
  **Start**. Windows only offers FAT32 for sticks up to 32 GB.
- **Mac:** open Disk Utility › View › **Show All Devices**. Select the stick (the top-level
  entry) › **Erase**. Choose Format **MS-DOS (FAT)** and Scheme **Master Boot Record**.
- **Linux:** check the device name with `lsblk` first, then run
  `sudo parted /dev/sdX --script mklabel msdos mkpart primary fat32 1MiB 100%` and
  `sudo mkfs.vfat -F 32 /dev/sdX1`. Replace `sdX` with your stick's name. Get it right: this
  erases the disk.

## 3. Add the Phoenix base

JoshBox starts with the help of the free PhoenixDVR project (GPL-3.0).

1. Download `phoenix-dvr-2026-12-05-build36.zip` from
   https://github.com/smd81734/PhoenixDVR/releases/tag/36. Its SHA-256 should be
   `6add0f9acb6cfb61c93a07bb5be3d6f0b80f77d10b97cff3bf87c47611f5e19e`.
2. Open the zip. Copy the **`phoenix`** folder from inside `usb-payload/` to the **top level** of
   the stick. The stick should now have a `phoenix/` folder (about 65 MB). You don't need to run
   `PhoenixSetup.exe`.

## 4. Copy JoshBox onto the stick

```
python3 joshbox_setup.py prepare --payload path/to/joshbox --stick /Volumes/STICK --go
```

For `--stick`, use where the stick appears on your computer: `E:\` on Windows,
`/Volumes/<name>` on a Mac, `/media/<you>/<name>` on Linux. To give the box your own name (for
example on screen and at `bob-box.local`), add `--name "Bob-box"` before `prepare`. That only
works if you build JoshBox yourself; a ready-made folder keeps the name it was built with.

Eject the stick safely.

## 5. Put the box into factory mode, find it and install

This part runs on a **Linux computer or a Raspberry Pi** (it reads Linux network settings). The
easiest way is the wizard, which stops at every step and tells you what to do next:

```
python3 joshbox_setup.py wizard --go --interface eth0
```

It asks you, one step at a time, to:

1. confirm the stick is prepared and ejected (or add `--stick <mount> --payload <joshbox-dir>`
   and it copies the payload first);
2. **plug the stick into the box's rear USB port**, connect HDMI, and connect the box's
   Ethernet to this computer's `eth0` (a direct cable is the most reliable; the same router
   also works);
3. start a **passive capture** in a second terminal. It needs `sudo`, so the wizard prints the
   exact command for you to run; it only listens:
   `sudo tcpdump -i eth0 -n -U -s 256 -Z pi -w <log-folder>/factory.pcap 'arp or (ip and src net 10.0.0.0/8)'`;
4. turn the box on and, **within 14 seconds**, press **Up, Down, Left, Right, 6, 9, 1, 5, Red**
   on the Fetch remote. The TV may stay blank; that's normal;
5. wait while it watches the capture for the box's `10.x.x.x` address (about 2 minutes), then
   confirm the address (or type it);
6. give this computer a temporary address on the box's network. Again it prints the exact
   `sudo` command (`sudo ip addr add 10.a.b.X/24 dev eth0`, or a temporary `nmcli` profile
   when NetworkManager runs that port, as on Raspberry Pi OS) and waits until it is there;
7. **check the box, read-only**: model, factory mode, both copies of its boot settings, slot 0,
   memory layout, the stock settings tool, the stick in the box (read back), and the stock
   files JoshBox needs. Any mismatch stops here with a plain message, and nothing is changed;
8. show you exactly what it will write and wait for you to type **INSTALL**. It then sets one
   boot setting (the robust `STARTUP`) and turns factory mode off, checks both copies, and
   restarts the box.

The tool never runs as root and never runs `sudo` itself. Every step can also be run on its
own: `factory`, `find`, `network`, `check`, `install` (add `--help` to any of them).

## 6. If the box can't be found

The box may stay quiet in factory mode. Phoenix's own method then works: an active ARP search
on the same cable (it sends ARP requests on that port only):

```
cd setup && sudo python3 discover.py probe --interface eth0 --go
```

It prints `FOUND the box at 10.x.x.x`. Type that address into the wizard, or rerun it with
`--address 10.x.x.x` (that skips the capture).

## 7. What the installer changes

Only two NVRAM boot settings: `RUNLEVEL 1` (leave factory mode) and `STARTUP`. `STARTUP` is
always the robust form, which tries the stick in usbdisk0, 1 and 2 and otherwise boots the
Fetch software as normal. It doesn't touch the hard drive, recordings, firmware or anything
else. To see the whole flow without changing anything, run `python3 joshbox_setup.py wizard`.

## 8. What you'll see

After the restart the TV shows the JoshBox **start-up animation** and then the **Home** screen,
usually within about 2 minutes. On your computer, open `http://joshbox.local/` to see the
box's web page.

## If it starts the normal Fetch software instead

- **Check the stick.** Turn the box off, then put the stick in your computer. It needs both
  `phoenix/` and `joshbox/` at the top level. If either is missing, redo step 3 or 4.
- **Check the ports.** Use the rear USB port, and remove other USB drives, DVD drives and hubs.
- **Check the format.** The stick must be FAT32 with a single partition (step 2).
- If all of that is right and the box still starts Fetch, the boot setting probably wasn't
  saved. Do steps 5 to 7 again.
- To report a problem, use https://github.com/Joshua-Ricardo/JoshBox/issues. If the stick has a
  `joshbox-state/logs/boot.log` file, include it.

## Going back to the Fetch software

- **Take the stick out** and turn the box off and on. The Fetch software starts and is
  unchanged.
- **Removing the JoshBox boot setting completely** currently needs a serial cable
  (`unsetenv STARTUP` at the boot prompt). `python3 joshbox_setup.py startup` shows the
  details.

## First hardware test (owner, December 2026)

The network install has passed offline tests only. This is the checklist for its first run:
a fresh stock box, the owner present, the Raspberry Pi as the computer. Stop at the first
surprise; don't improvise a fix on the box.

**Approval.** Steps 1–8 only read from the box. Step 9 (typing INSTALL) writes the box's NVRAM
(`RUNLEVEL`, `STARTUP`) and needs the owner's explicit approval at that moment.

### Before you start

- Stick: FAT32, MBR, one partition, on a stick that is removable (`lsblk -o NAME,RM,SIZE,MODEL`
  shows `RM 1`). `phoenix/` from the pinned build36 zip (section 3) and a fresh `joshbox/`
  payload copied with `prepare --payload … --stick … --go`. Note the payload folder; the check
  compares the stick in the box with it (`--payload`).
- Box: unplugged. No USB devices other than the stick. HDMI to the TV.
- Pi: on the home network by Wi-Fi; one Ethernet cable from the Pi's `eth0` straight to the box.
- Have two terminals open on the Pi, in `~/Development/joshbox`.
- Optional evidence: before entering factory mode, a phone photo of the stock software version
  (Settings, About). JoshBox needs Fetch firmware 3.7.12261 on slot 0; the check also
  confirms this from the files themselves.

### The run

1. Terminal 1:
   `python3 setup/joshbox_setup.py wizard --go --interface eth0 --payload <joshbox-payload-dir>`.
   Note the log folder it prints (`~/joshbox-setup-logs/<time>/`).
2. Answer the stick prompt (already prepared), then plug the stick into the box's **rear** USB
   port and connect the cable; press Enter.
3. Terminal 2: run the `sudo tcpdump …` line the wizard printed. Wait for `listening on eth0`;
   press Enter in terminal 1.
4. Plug the box in. Within 14 seconds press Up Down Left Right 6 9 1 5 Red. Press Enter in
   terminal 1. Note the time and what the TV shows.
5. Wait up to 4 minutes. If an address is shown, note it and press Enter to accept it.
   If nothing is heard: in terminal 2 stop the capture (Ctrl-C) and run
   `cd setup && sudo python3 discover.py probe --interface eth0 --go`, then type the address it
   finds into terminal 1. If that finds nothing either, stop here (q) and record it.
6. Terminal 2: run the `sudo nmcli …` (or `sudo ip addr add …`) line the wizard printed. Press
   Enter in terminal 1 until it says the address is ready.
7. The read-only check runs. If it stops, copy its message; nothing was changed. Go to
   "Abort and recover".
8. If it passes, read the summary: model, `KERNEL=0 ROOTFS=0`, the current STARTUP (expected
   `(not set)` on a stock box), the stick device, `runtime: ok (18 files)`.
9. With the owner's approval, type **INSTALL**. The box restarts. Within about 2 minutes the TV
   should show the JoshBox start-up animation, then Home.
10. Terminal 2: run the remove line the wizard printed at the end (`sudo nmcli connection delete
    joshbox-factory`, or `sudo ip addr del …`).
11. Move the box's cable to the router. Check `http://joshbox.local/` (or the name you built).

### Evidence to keep (private: never commit it or post it publicly)

- The log folder: `factory.pcap` (what the box sent), `discovery.json`,
  `factory-terminal.log` (the whole factory session), `original-device.json` (review +
  pre-flight result; the eMMC identity only as a hash).
- The address found, how (capture or probe), the seed hint shown ("matches seed N" or none),
  and the time from pressing Red to the first packet.
- The TV in factory mode, and the first JoshBox boot (photos or notes, with times).
- After the first boot, `joshbox-state/logs/boot.log` from the stick.
- Record the results in FetchLinux `docs/PROGRESS.md`; still-open questions in
  `docs/USER_ACTIONS.md`.

### Abort and recover

- **Before INSTALL** nothing on the box has changed. Press q (or Ctrl-C), unplug the box and
  plug it back in: it starts the stock Fetch software. Remove the temporary address.
- **After INSTALL, black screen or stuck:** pull the stick and power-cycle. The robust STARTUP
  can't find the stick, so the stock Fetch software starts. Then put the stick in the Pi and
  look at `joshbox-state/logs/boot.log`, if there is one.
- **The box keeps going to factory mode** (blank screen, answers on 10.x): the RUNLEVEL write
  didn't stick. Run the wizard again with `--address`; its check shows the settings.
- **Last resort, serial cable:** at the BOLT prompt, `unsetenv STARTUP` (`tools/fetch_shell.py`
  command `bolt-unset-startup`), then reset. That restores the stock boot completely. Only with
  the owner's approval, as for any serial action.
- If the check says the stock files can't be read (`… is not mounted in factory mode`), stop and
  record the message and `original-device.json`. Going on anyway needs
  `--allow-unverified-runtime` and a decision by the owner: a box with different firmware
  would show a black screen until the stick is pulled.

## For developers

`joshbox_setup.py` steps: `prepare`, `factory`, `find`, `network`, `check`, `install`,
`startup` and `wizard`. Anything that writes to a stick or talks to the box needs `--go`; the
NVRAM write also needs a typed INSTALL after every read-only check passed. `install` always
writes the robust `STARTUP` (`usbdisk0/1/2`); a hidden `--only-joshbox` (never boots stock
Fetch; not for gift boxes) and `--no-reboot` exist for development. Modules: `discover.py`
(passive pcap reading, Phoenix's ARP probe), `netsetup.py` (the temporary PC address,
Phoenix's TemporaryIPv4), `factory_session.py` (factory Telnet, NVRAM, pre-flight, install).
Tests: `tests/test_factory_session.py` and `tests/test_network_setup.py` (a fake factory shell).
The address predictor is in `factory_address.py`,
which tests itself when you run `python3 factory_address.py`. `prepare` without `--payload`
builds the payload and needs the build inputs in [`dev/README.md`](../dev/README.md). The
hidden `prepare --dev` flag turns on developer mode.
