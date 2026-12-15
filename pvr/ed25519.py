"""Ed25519 signatures (RFC 8032) in pure Python, standard library only.

The box checks release manifests with verify() and the public key built into the payload
(pvr/release_keys.py). Its Python has no `cryptography` package, so this is the whole of
the maths: twisted Edwards curve edwards25519 in extended coordinates, SHA-512 from hashlib.

Verification uses only public data, so plain Python big-integer arithmetic (not constant
time) is fine there. sign() and public_key() are here for tests and as a fallback for
tools/make_release.py; the maintainer's machine prefers the `cryptography` package when it
is installed. Checked against the RFC 8032 section 7.1 test vectors (tests/test_ed25519.py).

verify() follows RFC 8032 5.1.7 with the cofactorless equation [S]B = R + [k]A, compared as
encodings (the same check OpenSSL makes): it rejects S >= L, a non-canonical A or R, and
points that are not on the curve.
"""
import hashlib

P = 2 ** 255 - 19
L = 2 ** 252 + 27742317777372353535851937790883648493  # order of the base point
D = -121665 * pow(121666, P - 2, P) % P
D2 = 2 * D % P
SQRT_M1 = pow(2, (P - 1) // 4, P)

# Base point B: y = 4/5, x even.
_BY = 4 * pow(5, P - 2, P) % P


def _recover_x(y, sign):
    """x from y and the sign bit (RFC 8032 5.1.3), or None when there is none."""
    if y >= P:
        return None
    x2 = (y * y - 1) * pow(D * y * y + 1, P - 2, P) % P
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (P + 3) // 8, P)
    if (x * x - x2) % P:
        x = x * SQRT_M1 % P
    if (x * x - x2) % P:
        return None
    if (x & 1) != sign:
        x = P - x
    return x


_BX = _recover_x(_BY, 0)
BASE = (_BX, _BY, 1, _BX * _BY % P)
IDENTITY = (0, 1, 1, 0)


def _add(p, q):
    x1, y1, z1, t1 = p
    x2, y2, z2, t2 = q
    a = (y1 - x1) * (y2 - x2) % P
    b = (y1 + x1) * (y2 + x2) % P
    c = t1 * D2 * t2 % P
    d = 2 * z1 * z2 % P
    e, f, g, h = b - a, d - c, d + c, b + a
    return (e * f % P, g * h % P, f * g % P, e * h % P)


def _double(p):
    x1, y1, z1, _ = p
    a = x1 * x1 % P
    b = y1 * y1 % P
    c = 2 * z1 * z1 % P
    h = a + b
    e = h - (x1 + y1) * (x1 + y1)
    g = a - b
    f = c + g
    return (e * f % P, g * h % P, f * g % P, e * h % P)


def _negate(p):
    x, y, z, t = p
    return ((P - x) % P, y, z, (P - t) % P)


def _multiply(scalar, point):
    result = IDENTITY
    for bit in reversed(range(scalar.bit_length())):
        result = _double(result)
        if (scalar >> bit) & 1:
            result = _add(result, point)
    return result


def _double_multiply(a, p, b, q):
    """[a]p + [b]q in one pass (Straus/Shamir): about 253 doublings for both."""
    both = _add(p, q)
    table = (None, p, q, both)
    result = IDENTITY
    for bit in reversed(range(max(a.bit_length(), b.bit_length()))):
        result = _double(result)
        index = ((a >> bit) & 1) | (((b >> bit) & 1) << 1)
        if index:
            result = _add(result, table[index])
    return result


def _encode(point):
    x, y, z, _ = point
    inverse = pow(z, P - 2, P)
    x, y = x * inverse % P, y * inverse % P
    return (y | ((x & 1) << 255)).to_bytes(32, "little")


def _decode(data):
    if len(data) != 32:
        return None
    value = int.from_bytes(data, "little")
    y, sign = value & ((1 << 255) - 1), value >> 255
    x = _recover_x(y, sign)
    if x is None:
        return None
    return (x, y, 1, x * y % P)


def _hash_int(*parts):
    digest = hashlib.sha512()
    for part in parts:
        digest.update(part)
    return int.from_bytes(digest.digest(), "little")


def verify(public, message, signature):
    """True only when `signature` (64 bytes) is a valid Ed25519 signature of `message`
    (bytes) by `public` (32 bytes). Never raises for bad input; it just answers False."""
    try:
        public, message, signature = bytes(public), bytes(message), bytes(signature)
    except (TypeError, ValueError):
        return False
    if len(public) != 32 or len(signature) != 64:
        return False
    a = _decode(public)
    if a is None or _decode(signature[:32]) is None:
        return False
    s = int.from_bytes(signature[32:], "little")
    if s >= L:
        return False
    k = _hash_int(signature[:32], public, message) % L
    # [S]B - [k]A must encode to exactly R.
    return _encode(_double_multiply(s, BASE, k, _negate(a))) == signature[:32]


def _expand(seed):
    if len(seed) != 32:
        raise ValueError("an Ed25519 private key (seed) is 32 bytes")
    digest = hashlib.sha512(seed).digest()
    scalar = int.from_bytes(digest[:32], "little")
    scalar &= (1 << 254) - 8
    scalar |= 1 << 254
    return scalar, digest[32:]


def public_key(seed):
    """The 32-byte public key for a 32-byte seed (RFC 8032 5.1.5)."""
    return _encode(_multiply(_expand(bytes(seed))[0], BASE))


def sign(seed, message):
    """64-byte signature of `message` with the 32-byte seed (RFC 8032 5.1.6). Not constant
    time: for tests, and for signing on the maintainer's own machine only."""
    scalar, prefix = _expand(bytes(seed))
    public = _encode(_multiply(scalar, BASE))
    r = _hash_int(prefix, message) % L
    encoded_r = _encode(_multiply(r, BASE))
    k = _hash_int(encoded_r, public, message) % L
    return encoded_r + ((r + k * scalar) % L).to_bytes(32, "little")
