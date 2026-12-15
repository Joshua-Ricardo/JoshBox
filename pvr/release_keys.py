"""Ed25519 public keys that sign JoshBox releases (owner decision 2026-12-15).

Built into every payload: a box installs a GitHub release only if its manifest.json carries
a valid signature (manifest.json.ed25519) by one of these keys. No box holds anything that
can sign. The private half stays on the maintainer's machine, outside this repository.

`python3 tools/make_release.py keygen` creates a key pair and adds the public key here; commit
that change. To rotate: add the new key, publish a release signed with the OLD key (boxes
learn the new key from it), then sign with the new key and remove the old one later.
"""

RELEASE_PUBLIC_KEYS = (
    # 64 hex digits per key, newest last (tools/make_release.py keygen adds them here)
    "025d5e09415f6b3585e44cf1161b1f6c0f4fdc9eab72a07585cb4d16afeef188",  # added 2026-12-15
)
