# JoshBox

Turn a Fetch-brand set-top box (Broadcom BCM7252, the "second-generation" Fetch Mighty)
into a modern, self-contained TV recorder: live TV with pause/rewind, a programme guide,
scheduled recordings, playback with resume, HDMI-CEC TV power, uploads from a browser, and
over-the-air updates. It runs entirely on the box from a USB stick, writes recordings to the
box's own hard drive, and falls back to the stock software when the stick is removed.

> Status: working on the author's box; pre-release. The setup tool (`setup/`) is new and not
> yet proven end to end — see `setup/README.md`.

## Screens

The interface, rendered from the real on-screen drawing code (sample data only):

| Home | TV Guide | Recordings |
| --- | --- | --- |
| ![Home](screenshots/home.png) | ![TV Guide](screenshots/guide.png) | ![Recordings](screenshots/recordings.png) |
| **Live TV** | **Playback** | **Settings** |
| ![Live TV](screenshots/live-channels.png) | ![Playback](screenshots/playback.png) | ![Settings](screenshots/settings.png) |

**Home** is the dashboard — what's recording, live TV, storage and how to reach the box on
your network. **TV Guide** is a seven-day grid; press Record on any programme to schedule it.
**Recordings** groups what you've recorded into series folders, with resume. Live TV pauses
and rewinds to the hard drive. The full gallery (17 screens) is in
[`screenshots/`](screenshots/README.md); regenerate it with `python3 tools/make_snapshots.py`.

## What's here

- `vendor-userspace/` — the on-box system: the TV interface and renderer (`desktop/`), the
  boot/supervisor glue (`runtime/`, `usb/`).
- `pvr/` — recorder, settings, EPG and the over-the-air update client.
- `tools/` — build the USB payload and RAM bundle, and deploy/update a box over the network.
- `setup/` — the cross-platform tool that prepares a stick and installs JoshBox onto a box
  without a serial cable.
- `tests/` — the test suite (`python3 -m unittest discover -s tests`).

## Setting up a box

See `setup/README.md`. In short: prepare a USB stick, connect the box to your network, put
the box into its factory mode with a remote sequence, and the tool does the rest. After that,
updates and restarts happen over the network and the rest is on the TV.

## On your network: web access and media server

Once the box is on your home network, everything is reachable from any device on it — no app,
no account, no cloud. Two ways in:

- **Open it in a browser** at `http://joshbox.local/` (or `http://<your-name>.local/` if you
  renamed the box). From there you can:
  - **Browse and watch recordings** — the home page lists everything, grouped into series.
  - **Upload videos** (`/upload`) — drag-and-drop mp4/mkv/mov/avi/ts from your phone or
    computer. They're repackaged on the box (not re-encoded) and show up in **Recordings** on
    the TV. (Uploads are open on the home network for now — no sign-in.)
  - **Control** (`/control`) — read-only on a normal box; developer mode unlocks restart,
    update checks and the update source.
  - **Logs** (`/logs/`) and `status.json` for a quick health check.

- **It's a media server too (DLNA / UPnP).** The box advertises itself on the network, so
  **smart TVs, VLC and Kodi usually find it on their own** — look under *Media Server*, *DLNA*
  or *UPnP* and JoshBox is already there, no setup. For players that want a URL, open
  `http://joshbox.local/playlist.m3u` in VLC or Kodi.

mDNS (`<name>.local`) and the media-server advertisement are built in, which is why a smart TV
on the same network picks it up straight away.

## Building and deploying

- Build the USB payload: `tools/build_usb_payload.py`. Build the in-RAM bundle:
  `tools/build_ram_bundle.py`. These need build artifacts under `build/` (not in this repo;
  see [Building the ARM pieces](dev/README.md#building-the-arm-pieces)).
- Deploy to a box on the same network: `tools/deploy.py push --restart`.

## Contributing

See [`CONTRIBUTING.md`](CONTRIBUTING.md) and the [developer guide](dev/README.md): build and
test, deploy to a box, cut a release, and enable **developer mode**. On a shipped box the web
control page is read-only and updates come only from this project's GitHub releases; developer
mode (enabled only with real access to the box) unlocks restart, update checks and the update
source.

## Credits and licence

JoshBox is licensed under the **GNU GPL v3.0** (`LICENSE`). Its USB boot shim and the
factory-mode setup approach are derived from **[PhoenixDVR](https://github.com/smd81734/PhoenixDVR)**
(GPL-3.0); thanks to that project. Bundled fonts are Inter (SIL Open Font License,
`vendor-userspace/desktop/fonts/OFL.txt`). FFmpeg, built from source for uploads, is
LGPL-2.1-or-later. No proprietary Fetch/Broadcom firmware or keys are included in this
repository.
