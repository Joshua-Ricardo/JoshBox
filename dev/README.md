# JoshBox developer guide

Everything you need to work on JoshBox: the layout, how to build and test, how to run against
a real box, how to enable **developer mode**, and how releases and updates work.

## Repository layout

| Path | What it is |
| --- | --- |
| `vendor-userspace/desktop/` | the on-screen TV interface and renderer, the web/control server |
| `vendor-userspace/runtime/`, `vendor-userspace/usb/` | boot/supervisor glue and the USB `init.sh` |
| `pvr/` | recorder, settings, EPG, and the over-the-air update client |
| `tools/` | build the USB payload / RAM bundle, deploy over the network, render screenshots |
| `setup/` | prepare a stick and install JoshBox onto a box without a serial cable |
| `tests/` | the test suite (`python3 -m unittest discover -s tests`) |
| `screenshots/` | rendered gallery (regenerate with `tools/make_snapshots.py`) |

## Build and test

```
python3 -m unittest discover -s tests          # offline tests
python3 tools/build_usb_payload.py             # build the stick payload into build/usb/joshbox
python3 tools/make_snapshots.py                # regenerate the screen gallery
```

The payload build needs some artifacts under `build/` (the ARM renderer, the tuner manager and
NAV indexer). Tests that need those are skipped/fail cleanly without them.

### Building the ARM pieces

On a Debian 13 arm64 host (e.g. a Raspberry Pi), nothing installed system-wide:

```
sh tools/fetch_toolchain.sh                    # pinned cross gcc + armhf sysroot into build/
sh vendor-userspace/desktop/build-surface.sh   # renderer + CEC helper -> build/desktop/surface/
sh vendor-userspace/desktop/build-fetch-pat.sh # -> build/desktop/fetch-pat/
sh vendor-userspace/remote/build.sh            # remote input -> build/remote-demo/nx-remote
python3 tools/build_font_atlas.py build/desktop/jbfont.bin
sh tools/build_ffmpeg.sh                       # upload repackager (needs the FFmpeg tarball)
sh tools/build_tvh_lean.sh build/tvh-lean      # lean Tvheadend (directory must be new)
```

The vendor runtime inputs (`build/remote-menu/transfer/`: `phoenix-player`, `debugfs.tar`,
`runtime.SHA256SUMS` and the test clips `tools/build_launch_payload.py` copies; `private/`: the
Phoenix tuner manager and NAV indexer) are not in this repository; see `RELEASING.md`.

### Renaming the box

The box name (on-screen name and `<host>.local`) is a build-time define, not a runtime
variable — see `tools/branding.py`. Default is **JoshBox** / `joshbox`:

```
python3 tools/build_usb_payload.py --name "Bob-box"     # -> bob-box.local, branded screens
```

Only the branding anchors are rewritten (the on-screen name and the hostname); log markers and
module names are left alone, and a default build is byte-identical to no branding at all.

## Running against a box

The box is on your home network as `joshbox.local` (or your chosen `<name>.local`).

```
python3 tools/deploy.py push --restart        # deploy and restart (signed with the update key)
```

`deploy.py` uses the key-signed control API, which is strong authentication and works whether
or not developer mode is on.

## Developer mode

A shipped box is locked down on purpose:

- The web control page (`http://<host>.local/control`) is **read-only**. Its buttons would
  otherwise let any device on the home network restart the box, trigger updates, or repoint the
  update source — the page token is handed to anyone who loads the page, so it is not real
  authentication.
- The update source is **hardcoded** to this project's GitHub releases
  (`https://github.com/Joshua-Ricardo/JoshBox`, `pvr/update.py` `RELEASE_REPO`). The box ignores
  any `url`/`github` override in `update.json`, so it cannot be repointed.

**Developer mode** turns these back on for people who actually work on JoshBox. It is enabled
only by someone with real access to the box, and the state is kept on the HDD (mode 700), so it
survives reboots and is never exposed on the network (`vendor-userspace/desktop/devmode.py`).

### Enable it

Prepare a stick with the secret flag, then boot the box with it once:

```
python3 setup/joshbox_setup.py --name joshbox prepare --dev --stick /media/usb --go
```

`--dev` writes `joshbox-state/devmode` onto the stick; on boot the box copies it to the HDD
(`JOSHBOX_DEVMODE_FROM_STICK` in the log) and developer mode stays on. You can then remove the
flag from the stick — the HDD keeps it.

Or, on a box that is already running (no re-flash needed), use the hidden remote shortcut:

> On the TV, go to the **System** tab and press **OK five times**. An on-screen notice confirms
> developer mode is on. Pressing OK five times again turns it back off.

With developer mode on, the control page shows the Check / Install / Restart buttons and the
update-source field again, and `update.json`'s `url`/`github` override is honored (point a box
at your Pi for testing).

### Turn it off

On the control page, press **Turn off developer mode** (or delete `devmode` from the box's
state directory). A normal box should never ship with developer mode on.

## Releases and updates

Updates are verified downloads of the stick payload:

1. Build the payload (`tools/build_usb_payload.py`) and generate `manifest.json` with
   `tools/update_server.py`.
2. Each `manifest.json` is signed (HMAC-SHA256) with the update key; the box refuses anything
   unsigned or signed with the wrong key, so a changed URL alone can install nothing.
3. A shipped box fetches from `RELEASE_REPO`'s latest GitHub release. To change where releases
   come from, edit `RELEASE_REPO` in `pvr/update.py` (this is the one place it is defined).

`config.bin` / `secure_factory.bin` are never shipped (the boot loader would flash them), and
the installer swaps the payload atomically with a kept `joshbox.old` for rollback.
