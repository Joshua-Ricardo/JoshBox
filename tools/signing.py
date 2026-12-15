"""Ed25519 release signing on the maintainer's machine (tools/make_release.py, update_server.py).

The private key file holds the 32-byte Ed25519 seed as 64 hex digits on one line, mode 600,
outside the repository (default ../FetchLinux/private/release-ed25519.key). Only its public
half goes into the repo (pvr/release_keys.py) and onto boxes.

Signing uses the `cryptography` package when it is installed (OpenSSL, constant time) and
otherwise the pure-Python code the box verifies with (pvr/ed25519.py). Ed25519 is
deterministic, so both give the same signature.
"""
import os
from pathlib import Path
import re
import secrets
import stat
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from pvr import ed25519  # noqa: E402

RELEASE_KEYS = ROOT / "pvr/release_keys.py"


def load_private(path):
    """The 32-byte seed from a key file. Refuses a file others can read."""
    path = Path(path)
    mode = path.stat().st_mode
    if mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise ValueError(f"{path} is readable by others: chmod 600 it")
    seed = bytes.fromhex(path.read_text().strip())
    if len(seed) != 32:
        raise ValueError("an Ed25519 key file holds 64 hex digits")
    return seed


def public_key(seed):
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    except ImportError:
        return ed25519.public_key(seed)
    return Ed25519PrivateKey.from_private_bytes(seed).public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)


def sign(seed, data):
    """64-byte signature; checked with the box's own verifier before it is returned."""
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        signature = Ed25519PrivateKey.from_private_bytes(seed).sign(data)
    except ImportError:
        signature = ed25519.sign(seed, data)
    if not ed25519.verify(public_key(seed), data, signature):
        raise RuntimeError("signature does not verify with pvr/ed25519.py")
    return signature


def keygen(path):
    """Make a new key file (never overwrites one). Returns the public key."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    seed = secrets.token_bytes(32)
    with os.fdopen(descriptor, "w") as out:
        out.write(seed.hex() + "\n")
        out.flush()
        os.fsync(out.fileno())
    return public_key(seed)


def built_in_keys(path=None):
    """The public keys pvr/release_keys.py lists (as read from the file being built)."""
    return re.findall(r'^\s*"([0-9a-f]{64})"', Path(path or RELEASE_KEYS).read_text(), re.M)


def add_built_in_key(public, path=None, today=None):
    """Add a public key to pvr/release_keys.py (just before the tuple closes)."""
    path = Path(path or RELEASE_KEYS)
    text = path.read_text()
    if public.hex() in built_in_keys(path):
        return False
    marker = "RELEASE_PUBLIC_KEYS = ("
    start = text.index(marker)
    close = text.index("\n)", start)
    line = f'\n    "{public.hex()}",  # added {today or time.strftime("%Y-%m-%d")}'
    path.write_text(text[:close] + line + text[close:])
    return True
