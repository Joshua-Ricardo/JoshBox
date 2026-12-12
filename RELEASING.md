# Releasing JoshBox

JoshBox updates itself over the air from this repository's **GitHub Releases**. A box pinned to
the project (every non-developer box) only ever installs a release whose manifest is signed with
the project's private key, so cutting a release means *building the payload and signing it*.

## How an update reaches a box

1. The box polls `https://github.com/Joshua-Ricardo/JoshBox/releases/latest/download/manifest.json`.
2. `manifest.json` lists the version and every payload file with its SHA-256 and size. Its
   HMAC-SHA256 signature is in `manifest.json.sig`, made with a key the box already holds.
3. If the signature matches and the version differs, the box downloads every listed file, checks
   each against the manifest **and** the payload's own `SHA256SUMS`, writes them to the USB stick
   (keeping the previous payload as `joshbox.old`), and restarts when idle.

Anything unsigned or mismatched is refused, so a tampered mirror or a wrong key installs nothing.
(See `pvr/update.py` for the exact contract.)

## Why releases are built locally, not in CI

The bootable payload contains the signed kernel and the runtime blobs (`phoenix-player`,
`nx-remote`, the tuner manager, the Tvheadend root). Those are **not in this public repo** and
never will be, so GitHub Actions cannot build a flashable release. CI therefore runs the **test
suite only** (`.github/workflows/ci.yml`); releases are built and signed on the maintainer's
machine, which has the blobs and the private signing key.

## Prerequisites (maintainer machine)

- A checkout that holds the build inputs: `build/launch/` (kernel + runtime) and `private/`
  (tuner-manager, mkindex). On the project Pi these live in the sibling `../FetchLinux` checkout.
- The signing key, e.g. `../FetchLinux/private/update-key`. **Keep it private — never commit it.**
  It must be the same key the boxes carry in their `update.json`.
- [GitHub CLI](https://cli.github.com) authenticated (`gh auth login`) to publish.

## Cutting a release

One command builds the payload from the current source, pins the version, signs the manifest, and
assembles every asset under `build/release/`:

```bash
# Dry run: build + sign locally, upload nothing, print the publish command.
python3 tools/make_release.py 0.1.0-rc.1

# Tag and publish a pre-release in one go (needs gh authenticated):
python3 tools/make_release.py 0.1.0-rc.1 --tag --publish --prerelease

# A normal release:
python3 tools/make_release.py 0.1.0 --tag --publish
```

Useful flags: `--artifacts <dir>` (checkout with the blobs, default `../FetchLinux`),
`--key <path>`, `--name <BoxName>` (rebrand), `--notes <file>` (release notes). The tool refuses
to run without the signing key and warns if the working tree is dirty (a release should come from
a committed state, so the embedded commit is meaningful).

Nothing is tagged, pushed, or published unless you pass `--tag` / `--publish`.

## Versioning

Tags are `v<version>` (e.g. `v0.1.0-rc.1`, `v0.1.0`). The version string goes into the manifest
and into the payload's `version.txt`, which is what the box compares to decide an update is
available. Release candidates are published as GitHub **pre-releases** (`--prerelease`); the box's
"latest" source only ever resolves to a full (non-pre-release) release.

## Getting the very first build onto a box

A box already running an older build **cannot take the first JoshBox release over the air**: the
rebrand renamed the on-stick boot directory and USB marker, which the old updater rejects. That
one transition needs a USB re-flash with `setup/joshbox_setup.py`. Every release after that flows
over the air as above.
