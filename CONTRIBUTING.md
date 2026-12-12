# Contributing to JoshBox

Thanks for your interest! JoshBox turns a Fetch-brand set-top box into a self-contained TV
recorder. It runs on the box from a USB stick and writes to the box's own hard drive.

- **Developer guide:** [`dev/README.md`](dev/README.md) — build, test, deploy to a box, cut a
  release, and enable **developer mode** on a box.
- **Setup a box:** [`setup/README.md`](setup/README.md).
- **Screens:** [`screenshots/`](screenshots/README.md) (regenerate with
  `python3 tools/make_snapshots.py`).

## Quick start

```
python3 -m unittest discover -s tests      # run the test suite
python3 tools/make_snapshots.py            # regenerate the screen gallery
```

Some tests need build artifacts under `build/` (the renderer and font atlas) and are expected
to be skipped/fail without them.

## Ground rules

- Keep changes small and reviewed; discuss larger changes in an issue first.
- No proprietary Fetch/Broadcom firmware, keys or personal data in the repo or in any external
  service.
- Don't weaken the safety gates: the box keeps the original signed boot chain, both firmware
  slots and device-specific data intact, and never circumvents DRM.
- Updates on a shipped box come only from this project's GitHub releases, and the network
  control page is read-only unless **developer mode** is on (see the developer guide). Please
  keep it that way — it's what stops a device on someone's home network from rebooting their box
  or repointing its updates.

## Licence

GPL-3.0 (`LICENSE`). By contributing you agree your contribution is licensed under it.
