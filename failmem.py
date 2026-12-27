"""Failed infohashes remembered compactly (5.10): which hashes gave no metadata in the last `ttl` seconds.

The Store keeps the full state of at most FAILED_MAX failed hashes; with thousands failing per minute that is a few
minutes, far less than the time a failed hash should rest. This keeps only "it failed lately": one Bloom filter per slice
of ttl / SLICES seconds, so the memory is fixed (≤ (SLICES + 1) × 1 MiB) whatever the number of hashes. A hash is
remembered between ttl × (1 - 1/SLICES) and ttl. A false positive (a hash that never failed taken for a failed one) is
< 0.3 % per slice when it is full, and practically none at a few hundred thousand per slice. Memory only: empty after a
restart. Not thread-safe: the Store calls it under its lock.
"""
from collections import deque

SLICES = 6
BITS = 1 << 23                   # per slice: 1 MiB
SLICE_MAX = 500_000              # hashes in one slice; past it a new one starts early (the oldest is dropped: shorter memory)


def _bits(ih):
    """4 bit positions of a 40-digit hex infohash (a SHA-1: its own bytes are the hash)."""
    v = int(ih[8:32], 16)
    return [(v >> s) & (BITS - 1) for s in (0, 24, 48, 72)]


class FailedMemory:
    def __init__(self, ttl):
        self.ttl = float(ttl)
        self.slices = deque()                    # [start, count, bits], oldest first

    def set_ttl(self, ttl):
        """Seconds a failed hash is remembered; 0 = off (and forgets everything)."""
        self.ttl = float(ttl)
        if self.ttl <= 0:
            self.clear()

    def clear(self):
        self.slices.clear()

    def _expire(self, now):
        s = self.slices
        while s and (now - s[0][0] >= self.ttl or len(s) > SLICES + 1):
            s.popleft()

    def add(self, ih, now):
        if self.ttl <= 0:
            return
        s = self.slices
        if not s or now - s[-1][0] >= self.ttl / SLICES or s[-1][1] >= SLICE_MAX:
            s.append([now, 0, bytearray(BITS >> 3)])
            self._expire(now)
        cur = s[-1]
        cur[1] += 1
        for b in _bits(ih):
            cur[2][b >> 3] |= 1 << (b & 7)

    def has(self, ih, now):
        self._expire(now)
        if not self.slices:
            return False
        bits = _bits(ih)
        return any(all(f[b >> 3] & (1 << (b & 7)) for b in bits) for _t, _n, f in self.slices)

    def __len__(self):
        return sum(x[1] for x in self.slices)
