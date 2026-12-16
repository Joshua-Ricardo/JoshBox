# Releasing JoshBox

Every release is a **GitHub Release** on this repository. Boxes download updates only from
there. The update server on the Pi (`tools/update_server.py`, `tools/deploy.py`) is only for
testing on a box in developer mode. A release is the USB payload (`build/usb/joshbox/`) plus a
manifest signed with **Ed25519**. Boxes hold only the public key, so nothing on a box can sign
a release.

Just want the steps? See [HOWTO.md](HOWTO.md). This file explains how it works.

## Keys

| Key | Where | What it does |
| --- | --- | --- |
| Release key, private half | Maintainer's machine only: `../FetchLinux/private/release-ed25519.key` (64 hex digits, mode 600). Never in this repo; back it up offline. | Signs `manifest.json` |
| Release key, public half | `pvr/release_keys.py`, committed, and built into every payload | The box checks releases with it |
| Control key (one per box) | Made by the box when it first starts: `<state>/control-key` (on the HDD at `/JoshBox/state/`, mode 600) | Authenticates `tools/deploy.py` to `/control/api` on that one box |
| Legacy HMAC key (transition only) | `../FetchLinux/private/update-key`, and the `"key"` in an old box's `update.json` | Only the updater from before Ed25519 uses it (see below) |

Make the release key once:

```bash
python3 tools/make_release.py keygen     # writes the private file; adds the public key to pvr/release_keys.py
git add pvr/release_keys.py && git commit -m "Add the release public key"
```

`keygen` won't overwrite an existing key. It prints only the public key. To rotate the key,
run `keygen --key <new file>`, which adds a second public key. Publish one release still signed
with the old key, so boxes learn the new one. Then sign with the new key (`--key`), and later
remove the old line.

### The control key, and why it's shown on the TV

`/control/api` (status, check, install, restart) needs an HMAC-SHA256 signature made with the
box's own 128-bit control key. Each box makes its key when it first starts and never sends it
over the network. Neither the web pages nor the API ever show it. In **developer mode** only,
the TV shows it on the **System** tab as `Control key  ab12 cd34 …`. Run
`python3 tools/deploy.py pair`, type it in, and it is checked against the box and saved in
`../FetchLinux/private/control-key-<host>` (mode 600). Without a TV you can read it once over
the serial console instead: `cat /tmp/fetch-tuner/media/hdd/JoshBox/state/control-key`.

Why this way: showing the key on the TV is the simplest secure option. Seeing it already needs
the remote and the screen, the same physical access that turns developer mode on. Nothing new is
exposed on the network. Showing it on `joshbox.local/control` would give it to every device on
the LAN, and to any website through DNS rebinding. A QR code or a serial step would add
hardware or steps for no gain. Each box has its own key, so one box's key is no use on another.

## Versioning

- A release version is `X.Y.Z` or `X.Y.Z-rc.N` (semver; tag `v<version>`). `make_release.py`
  refuses anything else and writes the version into the payload's `version.txt` and the
  manifest.
- **Downgrade and replay protection.** A normal box installs a release only if its version is
  **higher** (semver order: `0.1.0-rc.1 < 0.1.0-rc.2 < 0.1.0 < 0.1.1`) than the version on the
  stick and the one running. It refuses an older or equal signed release, which it reports as
  "All up to date" with the reason in `update-status.json`. It also refuses any version that
  isn't a release version. A box running a developer build (`2026-12-15 10:00 abc123`) takes
  any signed release. Developer mode allows reinstalling the same version but never an older
  one (2026-12-16): once a bad release is replaced, no box can be talked back onto it.
- **A bad release is fixed forward, never rolled back on the server.** Publish a higher
  version with the fix (rc.1 broken → rc.2), then delete the bad release from GitHub. A box
  that saved an offer of an older version forgets it and checks again.
- Boxes fetch `releases/latest/download/`. GitHub never resolves that to a **pre-release**, so
  a pre-release reaches only developer-mode boxes pointed at it. To reach normal boxes, publish
  without `--prerelease` (an `-rc.N` version may be a full release).
- Update `vendor-userspace/desktop/whats_new.txt` for each release. The box shows it once after
  updating.

## Why not CI

The payload contains vendor and Phoenix binaries (`phoenix-player`, `debugfs.tar`,
`tuner-manager`, `mkindex`; see the input table in [`dev/README.md`](dev/README.md#dev-machine)).
It is signed with a private key. Neither can be in a public repo, so CI only runs the tests and
releases are built on the maintainer's machine.

## Cutting a release

Prerequisites: a clean, committed and pushed `main` with CI green; the inputs checkout (default
`../FetchLinux`, holding `build/` and `private/`); the release key, with its public half
committed; and, for `--publish`, the `gh` CLI with `gh auth login` done.

```bash
python3 tools/make_release.py 0.1.0                      # dry run: build + sign into build/release/0.1.0/
python3 tools/make_release.py 0.1.0 --publish            # publish (owner's go-ahead only)
python3 tools/make_release.py 0.1.0-rc.1 --local         # developer-mode release for the Pi's server
python3 tools/update_server.py serve --release build/release/0.1.0-rc.1
```

What `tools/make_release.py` does:

1. Refuses a version that isn't a release version, a missing or group-readable key, or a key
   whose public half isn't in `pvr/release_keys.py` (boxes updated to the release couldn't
   check the next one). It does all of this before building anything.
2. Warns about uncommitted changes. With `--tag` or `--publish` it refuses them.
3. Symlinks `build/` and `private/` to `--artifacts` if they **don't exist** in the repo.
4. Runs `build_usb_payload.build(version=…)` and checks that `pvr/update.REQUIRED` is present.
5. Copies every payload file to `--out` (default `build/release/<version>/`). Writes
   `manifest.json` (compact, sorted `{"version", "files": {name: {"sha256", "bytes"}}}`; the
   payload's `version.txt` must equal the version) and `manifest.json.ed25519` (128 hex
   digits). The signature is checked with the box's own verifier before it is written. With
   `--legacy-hmac-key FILE` it also writes `manifest.json.sig` (HMAC-SHA256 hex) for old
   updaters.
6. `--local`: stops there and prints the `update_server.py serve --release` command. It never
   tags or publishes.
7. `--tag`: `git tag -a v<version>` **and `git push origin v<version>`**.
8. `--publish`: `gh release create v<version> --target <commit> --latest` (or
   `--prerelease`) with every asset. Without it, the tool prints that command.

Don't use `--tag` or `--publish` without the owner's go-ahead.

## The update contract (`pvr/update.py`)

A normal box needs **no configuration**. The source is hardcoded to
`https://github.com/Joshua-Ricardo/JoshBox/releases/latest/download/` (`RELEASE_REPO`), and
the box trusts only `RELEASE_PUBLIC_KEYS`. A build with no release key has updates off. In
developer mode the optional `<state>/update.json` may set `url` (a local server) or
`{"source": "github", "github": "owner/repo"}`. It may add `public_key` (one hex key or a list)
and, for the transition, a legacy HMAC `key`. A normal box ignores all of these.

The box checks, in order:

1. **Signature**, on the raw bytes before parsing. The manifest is at most 64 KiB. The Ed25519
   signature comes from the `X-JoshBox-Ed25519` header or from `manifest.json.ed25519`, and
   must verify against one of the trusted keys. This is pure-Python RFC 8032 (`pvr/ed25519.py`,
   stdlib only; checked against the RFC 8032 test vectors and against OpenSSL). It rejects a
   non-canonical S or key, and points off the curve. One check takes about 8 ms on a
   Raspberry Pi 4. That hasn't been measured on the box itself; at an estimated 5-10x slower
   it would still be well under a second, once per check. In developer mode only, a legacy
   HMAC-SHA256 from `X-JoshBox-Signature` or `manifest.json.sig` is also accepted.
2. **Manifest.** `version` is a non-empty string. Each file name is plain, and none is
   `config.bin` or `secure_factory.bin` (BOLT would flash them) or ends in `.sig`, `.ed25519`
   or `.part`. Each entry has a sha256 and a byte count. Each file is at most 64 MiB and the
   total at most 128 MiB. `stage1.sh`, `init.sh`, `usb-id.txt`, `SHA256SUMS`, `f00.txt` and
   `fetch-ram.tar.gz` must be listed.
3. **Version** (see Versioning). It only checks, unless an install was requested: the owner
   pressing OK on the TV, or `/control` or `deploy.py` in developer mode. The box checks when
   idle, every 6 hours.
4. **Download.** Files go to `/JoshBox/updates/<version>/` on the HDD, or straight into
   `joshbox.new/` without one. Every file is checked against the manifest, `SHA256SUMS` must
   agree, `usb-id.txt` must be `JOSHBOX_USB_V1`, and `version.txt` must equal the manifest
   version.
5. **Swap.** Copy to `joshbox.new/` on the stick and verify again. Then
   `joshbox → joshbox.old` and `joshbox.new → joshbox`, with SIGTERM ignored between the two
   renames, and write `joshbox.staged`. The new version runs from the next restart.
   `stage1.sh` checks `SHA256SUMS` again at boot.

Status is in `<state>/update-status.json` (including `"signed": "ed25519"` or `"hmac"`). It is
shown on the TV and at `/control`.

## Moving a box to Ed25519 (the owner's box, 7b528aa)

The owner's box runs build `7b528aa`. Its updater knows only HMAC. It reads the key from
`/JoshBox/state/update.json` (the old Pi key, `../FetchLinux/private/update-key`) and chooses
its source like this:

- **Developer mode off:** always GitHub `releases/latest`. The `url` in `update.json` is
  ignored.
- **Developer mode on:** the `url` in `update.json` (the Pi).

So the first Ed25519 releases are also signed with the old key (`--legacy-hmac-key`). The old
updater checks `manifest.json.sig` and ignores the rest. Once installed, the new code checks
only Ed25519 (plus HMAC in developer mode). The owner's box therefore moves over the air, with
no re-flash.

Trade-offs:

- While releases carry `manifest.json.sig`, anyone holding the old shared key could sign a
  release that **old** updaters accept. Today that is only the owner's box and the Pi, and they
  already trust that key. New code never accepts HMAC on a normal box. Stop passing
  `--legacy-hmac-key` once the owner's box runs 0.1.0 or later.
- The legacy `key` stays accepted in developer mode, so the Pi's existing setup keeps working.
  Remove it from the box's `update.json` (or delete `update.json`) when no longer needed. It
  will be dropped from the code in a later release.
- The other way, re-flashing the stick with `setup/joshbox_setup.py prepare`, works too. It
  needs the stick out of the box.

The procedure (two releases from the same commit) is in [`dev/README.md`](dev/README.md#first-ed25519-releases-on-the-owners-box).

## Rollback

- **Automatic:** if an install is cut short and `joshbox/` is missing, the next run renames
  `joshbox.old` back.
- **Manual:** only one previous version is kept. Put the stick in a computer and rename
  `joshbox` to `joshbox.bad`, then `joshbox.old` to `joshbox`. The box will offer the bad
  version again while it is the latest release, so publish a fixed, higher version (and
  delete the bad one) before or straight after a manual roll-back.
- **Stock:** remove the stick and the stock Fetch software boots.

## First install

New boxes are set up with `setup/joshbox_setup.py` ([`setup/README.md`](setup/README.md)).
`prepare` now copies to `joshbox.new/`, checks it against `SHA256SUMS`, then swaps it in and
keeps `joshbox.old/`. A freshly set-up box needs nothing else for updates: the release public
key is in its payload. Boxes running a build from before the JoshBox rename (different boot
folder and USB marker) need a re-flash.

## Known gaps

| # | Problem | Effect |
| --- | --- | --- |
| 1 | `make_release.py` links `build/` only if it doesn't exist. Running the tests or `make_snapshots.py` first creates a real `build/`. | The build fails on missing `build/remote-menu/transfer/…`. Delete or symlink `build/` first. |
| 2 | No release key exists until the owner runs `keygen`; `pvr/release_keys.py` is empty. | Until then a normal box built from this tree has updates **off**, and `make_release.py` refuses to build. |
| 3 | A "freeze" attack (a network attacker withholding new releases) is not detected; the box has no expiry or timestamp check. GitHub's TLS is the protection. | A box could be kept on an old version, but never moved to an older one. |
| 4 | Verify time on the box's own CPU hasn't been measured (about 8 ms on a Raspberry Pi 4). | Expected to be well under a second. |
| 5 | The legacy HMAC path (developer mode, and `manifest.json.sig` assets) is transitional. | Remove it after the owner's box is on 0.1.0. |
