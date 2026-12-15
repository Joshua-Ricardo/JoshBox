"""pvr/ed25519.py against RFC 8032 section 7.1, plus the checks a verifier must make."""
import hashlib
import os
from pathlib import Path
import sys
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from pvr import ed25519  # noqa: E402

# RFC 8032 7.1: TEST 1, TEST 2, TEST 3 and TEST SHA(abc) (secret, public, message, signature).
VECTORS = [
    ("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60",
     "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a", "",
     "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"),
    ("4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb",
     "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c", "72",
     "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00"),
    ("c5aa8df43f9f837bedb7442f31dcb7b166d38535076f094b85ce3a2e0b4458f7",
     "fc51cd8e6218a1a38da47ed00230f0580816ed13ba3303ac5deb911548908025", "af82",
     "6291d657deec24024827e69c3abe01a30ce548a284743a445e3680d7db5ac3ac18ff9b538d16f290ae67f760984dc6594a7c15e9716ed28dc027beceea1ec40a"),
    ("833fe62409237b9d62ec77587520911e9a759cec1d19755b7da901b96dca3d42",
     "ec172b93ad5e563bf4932c70e1245034c35467ef2efd4d64ebf819683467e2bf",
     "ddaf35a193617abacc417349ae20413112e6fa4e89a97ea20a9eeee64b55d39a"
     "2192992a274fc1a836ba3c23a3feebbd454d4423643ce80e2a9ac94fa54ca49f",
     "dc2a4459e7369633a52b1bf277839a00201009a3efbf3ecb69bea2186c26b58909351fc9ac90b3ecfdfbc7c66431e0303dca179c138ac17ad9bef1177331a704"),
]


def vectors():
    for secret, public, message, signature in VECTORS:
        yield tuple(bytes.fromhex(v) for v in (secret, public, message, signature))


class Rfc8032Test(unittest.TestCase):
    def test_vectors(self):
        for secret, public, message, signature in vectors():
            with self.subTest(public=public.hex()[:8]):
                self.assertEqual(ed25519.public_key(secret), public)
                self.assertEqual(ed25519.sign(secret, message), signature)
                self.assertTrue(ed25519.verify(public, message, signature))

    def test_sha_abc_message_is_the_digest(self):
        self.assertEqual(bytes.fromhex(VECTORS[3][2]), hashlib.sha512(b"abc").digest())

    def test_round_trip_and_tampering(self):
        seed = bytes(range(32))
        public = ed25519.public_key(seed)
        message = b'{"version":"1.0.0"}'
        signature = ed25519.sign(seed, message)
        self.assertTrue(ed25519.verify(public, message, signature))
        for index in range(0, 64, 7):
            bad = bytearray(signature)
            bad[index] ^= 0x01
            self.assertFalse(ed25519.verify(public, message, bytes(bad)), index)
        self.assertFalse(ed25519.verify(public, message + b" ", signature))
        self.assertFalse(ed25519.verify(public, message[:-1], signature))
        other = ed25519.public_key(bytes(31) + b"\x01")
        self.assertFalse(ed25519.verify(other, message, signature))  # wrong key

    def test_malformed_input_is_refused_not_raised(self):
        secret, public, message, signature = next(vectors())
        self.assertFalse(ed25519.verify(public[:31], message, signature))
        self.assertFalse(ed25519.verify(public, message, signature[:63]))
        self.assertFalse(ed25519.verify(public, message, b""))
        self.assertFalse(ed25519.verify(None, message, signature))
        self.assertFalse(ed25519.verify(public, message, "not bytes"))
        # S + L is the same point maths but a non-canonical S (malleability): refused.
        s = int.from_bytes(signature[32:], "little") + ed25519.L
        self.assertFalse(ed25519.verify(public, message, signature[:32] + s.to_bytes(32, "little")))
        # A public key whose y is not reduced (y >= p) is not a canonical encoding.
        y = (ed25519.P + 1).to_bytes(32, "little")
        self.assertFalse(ed25519.verify(y, message, signature))
        # A y with no x on the curve.
        for candidate in range(2, 50):
            point = candidate.to_bytes(32, "little")
            if ed25519._decode(point) is None:
                self.assertFalse(ed25519.verify(point, message, signature))
                break
        else:
            self.fail("no off-curve y found")

    def test_matches_openssl_when_available(self):
        try:
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
            from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
        except ImportError:
            self.skipTest("cryptography not installed")
        for length in (0, 1, 33, 200, 4096):
            seed, message = os.urandom(32), os.urandom(length)
            key = Ed25519PrivateKey.from_private_bytes(seed)
            public = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
            self.assertEqual(ed25519.public_key(seed), public)
            self.assertEqual(ed25519.sign(seed, message), key.sign(message))
            self.assertTrue(ed25519.verify(public, message, key.sign(message)))

    def test_verify_is_fast_enough(self):
        secret, public, message, signature = next(vectors())
        start = time.perf_counter()
        for _ in range(5):
            self.assertTrue(ed25519.verify(public, message, signature))
        each = (time.perf_counter() - start) / 5
        print(f"\nED25519_VERIFY_MS {each * 1000:.1f}", file=sys.stderr)
        self.assertLess(each, 2.0)  # ~8 ms on a Raspberry Pi 4; a manifest is checked once


if __name__ == "__main__":
    unittest.main()
