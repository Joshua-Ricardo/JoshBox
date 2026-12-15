"""Predict the IPv4 address a Fetch box gives itself in stock factory mode.

Factory mode (entered by a remote sequence; see docs/SETUP_TOOL.md) brings up Ethernet on a
pseudo-random 10.a.b.c address and a password-less root Telnet. The box chooses the address
with glibc's random() (TYPE_3: 31-word, degree 3, separation 3) seeded by srandom(seed),
taking random() % 254 three times (a, b, c; a|b != 0 and c != 0).

This module reproduces that generator so a setup tool can probe the few likely addresses
instead of scanning all ~16 million. Derived from PhoenixDVR's FactoryCandidates (GPL-3.0).

Nothing here is confirmed against real hardware yet: the seed the box actually uses is not
known. The ordering below tries small seeds first, on the hypothesis that the box seeds from
something small (its uptime in seconds) when it enters factory mode. One observation of a
real box (owner has approved a test) will confirm or replace this.
"""
from __future__ import annotations

MASK = 0xFFFFFFFF


class _Glibc:
    """glibc random_r TYPE_3 stream for a given seed."""

    def __init__(self, seed: int):
        word = seed if seed != 0 else 1
        state = [word & MASK]
        for _ in range(30):
            word = (16807 * word) % 2147483647
            state.append(word & MASK)
        self._state = state
        self._f, self._r = 3, 0
        for _ in range(310):
            self._next()

    def _next(self) -> int:
        state, f, r = self._state, self._f, self._r
        s = (state[f] + state[r]) & MASK
        state[f] = s
        self._f = (f + 1) % 31
        self._r = (r + 1) % 31
        return s >> 1


def address_for_seed(seed: int) -> str:
    """The 10.a.b.c address the box would pick if it seeded with `seed`."""
    gen = _Glibc(seed)
    while True:
        a, b, c = gen._next() % 254, gen._next() % 254, gen._next() % 254
        if (a | b) != 0 and c != 0:
            return f"10.{a}.{b}.{c}"


def likely_addresses(max_seed: int = 2000):
    """Addresses for seeds 0..max_seed-1, in order, de-duplicated. Small seeds first: if the
    box seeds from a small number, the real address is near the front and discovery is almost
    instant. A caller can widen max_seed, then fall back to all_candidates()."""
    seen = set()
    for seed in range(max_seed):
        address = address_for_seed(seed)
        if address not in seen:
            seen.add(address)
            yield address


def all_candidates(max_seed: int = 1_000_000):
    """Every distinct address reachable from seeds 0..max_seed-1 (about 970k at the default).
    The safe fallback when likely_addresses() misses, before a full 10.x sweep."""
    yield from likely_addresses(max_seed)


# Reference values (cross-checked against a C implementation of the same generator): a mismatch
# means the generator drifted from glibc's.
_REFERENCE = {0: "10.129.144.179", 1: "10.129.144.179", 2: "10.226.67.98",
              3: "10.134.107.90", 4: "10.195.249.32", 5: "10.155.39.232"}


def _self_test() -> None:
    for seed, expected in _REFERENCE.items():
        got = address_for_seed(seed)
        assert got == expected, f"seed {seed}: expected {expected}, got {got}"


if __name__ == "__main__":
    _self_test()
    print("factory_address self-test passed")
    print("first likely addresses:", ", ".join(list(likely_addresses(8))))
