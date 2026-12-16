# JoshBox

Turn a Fetch-brand set-top box (Broadcom BCM7252, the "second-generation" Fetch Mighty)
into a modern, self-contained TV recorder: live TV with pause/rewind, a programme guide,
scheduled recordings, playback with resume, HDMI-CEC TV power, uploads from a browser, and
over-the-air updates. It runs entirely on the box from a USB stick, writes recordings to the
box's own hard drive, and falls back to the stock software when the stick is removed.

> Status: pre-release, working on the author's box. There's no downloadable release yet, and
> the network install hasn't been proven on a second box. The gaps are listed at the top of
> [`setup/README.md`](setup/README.md).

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

## Get started

You need a Fetch Mighty, a 4–32 GB USB stick, an Ethernet cable, the Fetch remote and a
computer with Python 3. No serial cable and no opening the box. Step by step, in plain language:
**[`setup/README.md`](setup/README.md)**: format the stick, add the Phoenix base, copy JoshBox
onto it, put the box into factory mode with the remote, run the installer. Pull the stick out
and the box starts the normal Fetch software again.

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

## Developing and releasing

- [`HOWTO.md`](HOWTO.md): **start here.** Short checklists: make a release, test on your box,
  fix a bad release, set up a new box, recover a stuck box.
- [`dev/README.md`](dev/README.md): repo map, how the box boots and runs, build, test, UI
  preview, deploy to a box, developer mode.
- [`RELEASING.md`](RELEASING.md): versioning, building and signing a release, the update
  contract, rollback, known gaps.
- [`CONTRIBUTING.md`](CONTRIBUTING.md): bug reports (GitHub Issues), ground rules.

## Credits and licence

JoshBox is licensed under the **GNU GPL v3.0** (`LICENSE`). Its USB boot shim and the
factory-mode setup approach are derived from **[PhoenixDVR](https://github.com/smd81734/PhoenixDVR)**
(GPL-3.0); thanks to that project. Bundled fonts are Inter (SIL Open Font License,
`vendor-userspace/desktop/fonts/OFL.txt`). FFmpeg, built from source for uploads, is
LGPL-2.1-or-later. No proprietary Fetch/Broadcom firmware or keys are included in this
repository.
