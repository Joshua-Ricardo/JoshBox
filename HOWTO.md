# JoshBox how-to

Short checklists for the jobs that come up. The *why* is in [RELEASING.md](RELEASING.md),
[setup/README.md](setup/README.md) and [dev/README.md](dev/README.md).

Commands run on the maintainer's Pi, from `~/Development/joshbox`, unless a step says
otherwise. `$P` means `~/Development/FetchLinux/private`, where the keys live; that folder
never goes into this repo.

---

## 1. Make a release

1. **Commit and test.**
   ```
   python3 -m unittest discover -s tests        # must say OK
   git status                                   # must be clean
   ```
2. **Pick the version.** It must be higher than every release before it, because boxes
   never install an older one. Use `0.1.1` for a fix, `0.2.0` for new features and
   `0.2.0-rc.1` for a test build. Check the last release:
   `gh release list --repo Joshua-Ricardo/JoshBox`.
3. **Test it on your own box first** (see [section 2](#2-test-a-build-on-your-box-before-releasing)).
4. **Push the code.** `git push origin main`. The repo is public, so check `git log -p
   origin/main..main` first: no addresses, MACs, serial numbers, keys or logs.
5. **Build and sign.**
   ```
   python3 tools/make_release.py 0.1.1 --key $P/release-ed25519.key --legacy-hmac-key $P/update-key
   ```
   The files go to `build/release/0.1.1/`. The tool prints the exact `gh release create ...`
   command. Drop `--legacy-hmac-key` once every box is on 0.1.0 or later.
6. **Publish.** Run the printed `gh release create ...` command, or re-run step 5 with `--publish`.
7. **Check what boxes will see.**
   ```
   curl -sL https://github.com/Joshua-Ricardo/JoshBox/releases/latest/download/version.txt
   ```
   It should print the new version. Boxes check about every 6 hours while idle; to check now,
   use **Settings › Software update** on the TV.
8. **Keep a copy:** `cp -a build/release/0.1.1 ~/Development/FetchLinux/build/joshbox-releases/`.

## 2. Test a build on your box before releasing

1. Turn on **developer mode**: TV › **System** tab › press **OK five times**.
2. Build a test version and serve it from the Pi:
   ```
   python3 tools/make_release.py 0.1.1-rc.1 --local --key $P/release-ed25519.key --legacy-hmac-key $P/update-key
   python3 tools/update_server.py serve --release build/release/0.1.1-rc.1
   ```
3. On a computer, open `http://joshbox.local/control` and set **Update source** to
   `http://<pi-address>:8765/`.
4. On the TV: **Settings › Software update** › OK to install › restart when asked.
5. Check the box: `http://joshbox.local/report` should show the new version and no
   "Service restarts".
6. Turn developer mode **off** again (OK five times). That also erases the Pi's address, so
   the box goes back to GitHub releases.

## 3. A release turned out bad

Fix forward. You can't roll a box back with an update, by design.

1. Fix it, add a test, and make the next version (`0.1.1` broken → `0.1.2`) using section 1.
2. Delete the bad one: `gh release delete v0.1.1 --repo Joshua-Ricardo/JoshBox --cleanup-tag`.
3. If a box is too broken to update itself (screen stuck, remote dead), use section 6.

## 4. Set up a new box (gift box)

You need: a Fetch Mighty, a 4–32 GB USB stick, Ethernet, HDMI, the Fetch remote, and the Pi.

1. **Format** the stick as FAT32 (on the Pi: `lsblk` first, then `sudo mkfs.vfat -F 32 -n JOSHBOX /dev/sdX1`).
2. **Phoenix base:** from [PhoenixDVR release 36](https://github.com/smd81734/PhoenixDVR/releases/tag/36),
   copy `usb-payload/phoenix/` to the top level of the stick.
3. **JoshBox:** download the latest release's files into a folder called `joshbox`:
   ```
   gh release download --repo Joshua-Ricardo/JoshBox --pattern '*' --dir joshbox
   python3 setup/joshbox_setup.py prepare --payload joshbox --stick /mnt/<stick> --go
   ```
4. **Install:** run `python3 setup/joshbox_setup.py wizard --go --interface eth0` and do
   what it says. You'll put the box into factory mode with the remote within 14 s of power-on
   (**Up Down Left Right 6 9 1 5 Red**), then type **INSTALL** when asked. That changes only
   two boot settings, and it never touches the hard drive or the box's firmware. If it can't
   find the box: [setup/README.md §6](setup/README.md#6-if-the-box-cant-be-found).
5. **Check:** the TV shows the JoshBox animation, then Home. Then tune channels and set the
   guide region in **Settings**. Recordings already on the drive are kept, and JoshBox only
   writes under `/JoshBox/` on it.
6. Leave developer mode **off** on boxes you give away.

The network install hasn't been tried on a gift box yet (ISSUES #24). Until it has, budget
time for the serial fallback.

## 5. Day to day

| Task | How |
|---|---|
| Box's web page | `http://joshbox.local/` |
| Something's wrong | `http://joshbox.local/report` (or TV › Settings › Report a problem); it shows errors and restart counts, with personal details removed |
| Restart the box | TV › Settings › Restart, or the web page (developer mode only) |
| Developer mode on/off | TV › System tab › OK ×5 |
| Push a build without the TV (developer mode, paired box) | `python3 tools/deploy.py pair --host joshbox.local` once, then `deploy.py push --host joshbox.local --release build/release/<v> --restart` |
| Run tests | `python3 tools/build_font_atlas.py build/desktop/jbfont.bin` once, then `python3 -m unittest discover -s tests` |

## 6. Recover a stuck box by hand (the stick)

Use this when the box can't update itself: the screen keeps going black, or the remote does nothing.

1. Read the reason first if you can. `http://joshbox.local/report` often still answers.
2. Unplug the box's **power**, then take out the stick and put it in the Pi:
   ```
   sudo mount -o uid=1000,gid=1000,fmask=0077,dmask=0077 /dev/sda1 /mnt/fetchusb
   ```
3. Either write a fixed build (`R` = a release folder):
   ```
   S=/mnt/fetchusb; rm -rf $S/joshbox.new; mkdir $S/joshbox.new
   cp $R/* $S/joshbox.new/ && rm $S/joshbox.new/manifest.json*
   (cd $S/joshbox.new && sha256sum -c --quiet SHA256SUMS) && rm -rf $S/joshbox && mv $S/joshbox.new $S/joshbox
   cat $S/joshbox/version.txt > $S/joshbox.staged; sync
   ```
   or go back one version: rename `joshbox` to `joshbox.bad`, then `joshbox.old` to `joshbox`.
   The box will offer the bad version again while it's still the latest release, so do
   section 3 as well.
4. `sudo umount /mnt/fetchusb`, put the stick back in the box, and power it on.
5. **No stick at all = the normal Fetch software.** Pull the stick any time to get the stock box back.
