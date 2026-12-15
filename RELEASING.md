# Releasing JoshBox

A release is the USB payload (`build/usb/joshbox/`) published as GitHub release assets with a
signed manifest. Boxes install it over the air. **Read "Known gaps" first: today a release made
with `make_release.py` would be rejected by every box.**

## Versioning

- Version `X.Y.Z` or `X.Y.Z-rc.N`; tag `v<version>`. It is written to the payload's
  `version.txt` and the manifest.
- The box treats **any version different** from the installed one as an update. It does not
  compare order, so publishing an older build as "latest" downgrades boxes.
- Release candidates go out as GitHub **pre-releases** (`--prerelease`). Boxes fetch
  `releases/latest`, which never resolves to a pre-release, so RCs reach only developer-mode
  boxes pointed at them.
- Update `vendor-userspace/desktop/whats_new.txt` for each release. The box shows it once after
  updating (`desktop_news.py`: first line is the title, `## ` lines are headings, 11 rows at
  most).

## Why not CI

The payload contains vendor and Phoenix binaries (`phoenix-player`, `debugfs.tar`,
`tuner-manager`, `mkindex`; see the input table in [`dev/README.md`](dev/README.md#dev-machine))
and is signed with a private key. Neither can be in a public repo, so CI only runs the tests and
releases are built on the maintainer's machine.

## Cutting a release

Prerequisites: a clean, committed `main` with CI green; the inputs checkout (default
`../FetchLinux`, holding `build/` and `private/`); the key `<artifacts>/private/update-key`; and
the `gh` CLI with `gh auth login` done, for `--publish`.

```bash
python3 tools/make_release.py 0.1.0-rc.1                                   # dry run: build + sign only
python3 tools/make_release.py 0.1.0-rc.1 --tag --publish --prerelease      # RC
python3 tools/make_release.py 0.1.0 --tag --publish                        # release
```

What it does (`tools/make_release.py`):

1. Exits if there's no key. Warns if tracked files are modified.
2. Symlinks `build/` and `private/` to `--artifacts` if they **don't exist** in the repo.
3. Runs `build_usb_payload.build(version=…)` and checks that `pvr/update.REQUIRED` is present.
4. Copies every payload file to `--out` (default `build/release/`), writes `manifest.json`
   (compact, sorted `{"version", "files": {name: {"sha256", "bytes"}}}`) and
   `manifest.json.sig` (HMAC-SHA256 hex).
5. `--tag`: `git tag -a v<version>` **and `git push origin v<version>`**.
6. `--publish`: `gh release create v<version> --repo Joshua-Ricardo/JoshBox …` with every asset
   (`--notes <file>` or `--generate-notes`). Without it, the tool prints that command.

Other flags: `--name` (brand), `--key`, `--out`, `--repo`. Don't use `--tag` or `--publish`
without the owner's go-ahead.

## The update contract (`pvr/update.py`)

The source is `https://github.com/Joshua-Ricardo/JoshBox/releases/latest/download/`
(`RELEASE_REPO`). In developer mode the `url` or `github` from `update.json` is used instead.
The key is `bytes.fromhex(update.json["key"])`, at least 16 bytes. Without a valid
`update.json`, updates are off.

The box checks, in order:

1. **Signature.** The manifest is at most 64 KiB. Its signature comes from the
   `X-JoshBox-Signature` header or from `manifest.json.sig`, and must equal the HMAC-SHA256 hex
   of the exact manifest bytes.
2. **Manifest.** `version` is a non-empty string. Each file name is plain, and none is
   `config.bin` or `secure_factory.bin` (BOLT would flash them) or ends in `.sig` or `.part`.
   Each entry has a sha256 and a byte count. Each file is at most 64 MiB and the total at most
   128 MiB. `stage1.sh`, `init.sh`, `usb-id.txt`, `SHA256SUMS`, `f00.txt` and
   `fetch-ram.tar.gz` must be listed.
3. **Version.** It checks only, unless an install was requested (owner OK on the TV, or
   `/control` / `deploy.py` in developer mode). The box checks when idle, every 6 hours.
4. **Download.** Files go to `/JoshBox/updates/<version>/` on the HDD, or straight into
   `joshbox.new/` without one. Every file is checked against the manifest, `SHA256SUMS` must
   agree, and `usb-id.txt` must be `JOSHBOX_USB_V1`.
5. **Swap.** Copy to `joshbox.new/` on the stick and verify again. Then
   `joshbox → joshbox.old` and `joshbox.new → joshbox`, with SIGTERM ignored between the two
   renames, and write `joshbox.staged`. The new version runs from the next restart.
   `stage1.sh` checks `SHA256SUMS` again at boot.

Status is in `<state>/update-status.json`, shown on the TV and at `/control`.

## Rollback

- **Automatic:** if an install is cut short and `joshbox/` is missing, the next run renames
  `joshbox.old` back.
- **Manual:** only one previous version is kept. Put the stick in a computer and rename
  `joshbox` to `joshbox.bad`, then `joshbox.old` to `joshbox`.
- **Stock:** remove the stick and the stock Fetch software boots.

## First install

New boxes are set up with `setup/joshbox_setup.py` ([`setup/README.md`](setup/README.md)).
Boxes running a build from before the JoshBox rename (different boot folder and USB marker) also
need a re-flash with it, because they can't take the first release over the air.

## Known gaps

| # | Problem | Effect |
| --- | --- | --- |
| 1 | `make_release.py` signs with `key_path.read_bytes().strip()`, the **hex text** of the key. The box, `deploy.py` and `update_server.py` use `bytes.fromhex(...)`. | Every box rejects the release as "wrong key". Fix pending; until then don't publish. |
| 2 | Signing is **symmetric HMAC**. Every box holds the key in `update.json`, which is readable on its stick or HDD. | Anyone with one box's key can sign a release every box accepts. Plan: Ed25519, with only the public key on the box. |
| 3 | `setup/joshbox_setup.py` doesn't write `update.json`. | Freshly set-up boxes have updates **off**, and `/control/api` answers 404. |
| 4 | `make_release.py` links `build/` only if it doesn't exist. Running the tests or `make_snapshots.py` first creates a real `build/`. | The build fails on missing `build/remote-menu/transfer/…`. Delete or symlink `build/` first. |
| 5 | The version check is equality, not ordering. | A mistaken "latest" downgrades boxes. |
