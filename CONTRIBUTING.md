# Contributing to JoshBox

- Set up a box: [`setup/README.md`](setup/README.md)
- Develop (repo map, boot chain, build, test, deploy, developer mode): [`dev/README.md`](dev/README.md)
- Release: [`RELEASING.md`](RELEASING.md)

## Bugs and requests

Use GitHub Issues: https://github.com/Joshua-Ricardo/JoshBox/issues

- **Labels:** `bug`, `security`, `enhancement`, `docs`.
- **Priority:** `P1` means a box won't boot, record or update, or there's a security hole. `P2`
  means a feature is broken but there's a workaround. `P3` is minor.
- **Include:** the version (the "Installed" row at `http://<box>.local/control`), what you did,
  what you expected, and what happened. Attach logs from `http://<box>.local/logs/`, or
  `joshbox-state/logs/boot.log` from the stick if the box didn't start. Remove personal details
  first.
- **Security:** for anything that lets a device on the network control a box or forge an
  update, open a `security` issue that describes the impact but not a working exploit, and ask
  for a private channel.

## Changes

1. Open an issue first for anything larger than a fix.
2. Keep commits small, one topic each.
3. Before pushing, run what CI runs:
   ```
   python3 tools/build_font_atlas.py build/desktop/jbfont.bin
   python3 -m unittest discover -s tests -v
   ```
4. If you changed the UI, run `python3 tools/make_snapshots.py` and commit the PNGs.
5. If you changed boot or update code, also test on a real box (`tools/deploy.py push`) and say
   so in the PR.

## Ground rules

- Never put proprietary Fetch/Broadcom firmware, vendor binaries, keys, `private/`, `build/`,
  logs with personal data, or firmware dumps in the repo or any external service.
- Don't weaken the safety gates. The box keeps the original signed boot chain, both firmware
  slots and device-specific data intact. It writes the HDD only under `/JoshBox/`, never writes
  the eMMC, and never ships `config.bin` or `secure_factory.bin`. No DRM circumvention.
- A shipped box takes updates only from this repo's signed releases, and `/control` is
  read-only unless developer mode is on. Keep it that way.

## Licence

GPL-3.0 (`LICENSE`). Contributions are accepted under it.
