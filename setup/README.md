# Set up a JoshBox

This guide turns a Fetch Mighty box into a JoshBox. You don't need to open the box or use a
serial cable. Allow about an hour. Nothing on the box is erased: if you take the USB stick out,
the original Fetch software starts again.

> **Before you start: what doesn't work yet (December 2026).**
> - **No download yet.** You need a ready-made JoshBox folder (`joshbox/`) from someone who
>   builds JoshBox. There is no public release to download yet.
> - **Step 7 hasn't been proven on a real box yet.** That's the step that tells the box to start
>   from the stick. It has passed tests but hasn't been tried on hardware.
> - **Finding the box (step 6) is manual.** You read its address from your router's device list.
> - **Updates are off on a new box.** The setup doesn't install the update settings yet.
> - **Recording to the box's hard drive** has only been switched on for the author's own disk.
>   On other boxes the drive is read-only for now, and recordings are kept in memory.

## 1. What you need

- A **Fetch Mighty** (second generation, Broadcom BCM7252). The installer checks the model and
  stops if the box is a different one.
- A **USB stick of 4 to 32 GB**. Formatting it in step 2 erases everything on it.
- An **Ethernet cable** to your router, an **HDMI cable** to the TV, and the **Fetch remote**.
- A **computer** (Windows, Mac or Linux) on the same network, with **Python 3** installed. On
  Windows, get it from https://www.python.org/downloads/ and tick "Add python.exe to PATH".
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

## 5. Put the box into factory mode

1. Turn the box **off**. Connect HDMI to the TV and Ethernet to your router. Put the stick in
   the box's **rear** USB port. Remove any other USB devices.
2. Turn the box on. **Within 14 seconds**, press these buttons on the Fetch remote:
   **Up, Down, Left, Right, 6, 9, 1, 5, Red**.
3. The box restarts into factory mode. **The TV may stay blank**, which is normal. Wait about
   2 minutes.

To see these steps on screen, run `python3 joshbox_setup.py factory`.

## 6. Find the box's address

Open your router's list of connected devices and find the Fetch box. In factory mode its
address usually starts with **10.** (for example `10.129.144.179`).

If it isn't there, run `python3 joshbox_setup.py find`. That lists the addresses the box is
most likely to use, but it doesn't search the network yet. Depending on your router, you may
need to connect the box straight to the computer with the Ethernet cable instead.

## 7. Install

```
python3 joshbox_setup.py install                              # first, see what it will do
python3 joshbox_setup.py install --go --address 10.x.x.x      # then do it
```

Type `INSTALL` when asked. The installer:

1. checks that this is the right box and that it is in factory mode;
2. changes one boot setting so the box starts JoshBox from the stick, and turns factory mode off;
3. restarts the box.

It doesn't touch the hard drive, recordings, firmware or anything else. If an extra USB device
gets in the way, the box falls back to the Fetch software instead of failing. To see the
whole flow without changing anything, run `python3 joshbox_setup.py wizard`.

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

## For developers

`joshbox_setup.py` steps: `prepare`, `factory`, `find`, `startup`, `install` and `wizard`. Each
one is a dry run unless you add `--go`. `install` writes the robust `STARTUP` value
(`usbdisk0/1/2`); `--only-joshbox` writes one that never boots the Fetch software, and
`--no-reboot` skips the restart. The factory-mode handoff is in `factory_session.py`, which is
tested in `tests/test_factory_session.py`. The address predictor is in `factory_address.py`,
which tests itself when you run `python3 factory_address.py`. `prepare` without `--payload`
builds the payload and needs the build inputs in [`dev/README.md`](../dev/README.md). The
hidden `prepare --dev` flag turns on developer mode.
