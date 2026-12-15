"""
Tombstones of the torrents deleted by the dead-torrent purge (5.2): data/graves/seg-<time>-<n>.bin.

The purge (Store.purge_dead) deletes torrents without any sign of life for `purge_dead_days` to make room for new ones.
Their page would answer 404 and every trace would be lost; a tombstone keeps what a visitor needs to understand what
happened: name, size, files, category, when it was indexed, last seen alive, last scanned, purged, and the most seeders
ever reached by connecting.

Format: immutable segments, each sorted by infohash, of fixed 160-byte records after a 16-byte header
("DHTGRAV1" + record count, little endian):

    ih 20 · indexed_at, alive_at, purged_at, checked_at 4×uint32 · size uint64 · files uint32 · peak seeders uint16 ·
    category uint8 (index of colstore.CATEGORY_LIST) · name length uint8 · name (UTF-8, cut to ≤ 108 bytes)

≈ 160 MB per million tombstones. A lookup is a binary search in each segment through mmap (newest first): no RAM per
record, only the page cache. Every purge pass writes one segment; above MERGE_AT segments they are merged into one
(streaming k-way merge, the newest record of an infohash wins), written next to them and swapped with os.replace.
Compaction (compact.py) does not touch this directory.
"""
import heapq
import logging
import mmap
import os
import struct
import threading
import time

log = logging.getLogger("graves")

DIR = "graves"
MAGIC = b"DHTGRAV1"
HEAD = struct.Struct("<8sQ")
REC = struct.Struct("<20sIIIIQIHBB108s")
NAME_MAX = 108
MERGE_AT = 16
assert REC.size == 160 and HEAD.size == 16


def _cut(name):
    """UTF-8 bytes of the name, at most NAME_MAX, without splitting a character."""
    b = (name or "").encode("utf-8", "replace")[:NAME_MAX]
    return b.decode("utf-8", "ignore").encode("utf-8")


def pack(g):
    """One record (dict: ih hex, indexed_at, alive_at, purged_at, checked_at, size, files, peak_seeders, cat, name)."""
    nb = _cut(g.get("name"))
    u32 = lambda k: min(max(int(g.get(k) or 0), 0), 0xFFFFFFFF)
    return REC.pack(bytes.fromhex(g["ih"]), u32("indexed_at"), u32("alive_at"), u32("purged_at"), u32("checked_at"),
                    min(max(int(g.get("size") or 0), 0), 2 ** 64 - 1), u32("files"),
                    min(max(int(g.get("peak_seeders") or 0), 0), 0xFFFF), min(max(int(g.get("cat") or 0), 0), 255),
                    len(nb), nb)


def unpack(raw):
    ih, ia, aa, pa, ca, size, files, peak, cat, nl, name = REC.unpack(raw)
    return {"ih": ih.hex(), "indexed_at": ia, "alive_at": aa, "purged_at": pa, "checked_at": ca, "size": size,
            "files": files, "peak_seeders": peak, "cat": cat, "name": name[:nl].decode("utf-8", "replace")}


class _Seg:
    __slots__ = ("path", "f", "mm", "n")

    def __init__(self, path):
        self.path = path
        self.f = open(path, "rb")
        try:
            size = os.fstat(self.f.fileno()).st_size
            self.mm = mmap.mmap(self.f.fileno(), 0, access=mmap.ACCESS_READ) if size else None
            magic, n = HEAD.unpack(self.mm[:HEAD.size]) if size >= HEAD.size else (b"", 0)
            if magic != MAGIC or HEAD.size + n * REC.size > size:
                raise ValueError(f"{os.path.basename(path)}: not a tombstone segment")
            self.n = n
        except Exception:
            self.close()
            raise

    def key(self, i):
        o = HEAD.size + i * REC.size
        return self.mm[o:o + 20]

    def raw(self, i):
        o = HEAD.size + i * REC.size
        return self.mm[o:o + REC.size]

    def find(self, ihb):
        lo, hi = 0, self.n
        while lo < hi:
            mid = (lo + hi) // 2
            if self.key(mid) < ihb:
                lo = mid + 1
            else:
                hi = mid
        return lo if lo < self.n and self.key(lo) == ihb else -1

    def close(self):
        if getattr(self, "mm", None) is not None:
            self.mm.close()
            self.mm = None
        self.f.close()


class Graves:
    """The tombstones of a data directory. add() from the purge, get() from the web; thread-safe."""

    def __init__(self, data_dir):
        self.dir = os.path.join(data_dir, DIR)
        self.lock = threading.Lock()
        self.segs = []                                   # oldest first
        self._seq = 0
        for name in sorted(os.listdir(self.dir)) if os.path.isdir(self.dir) else ():
            p = os.path.join(self.dir, name)
            if name.endswith(".tmp"):
                os.remove(p)                             # an interrupted write or merge
            elif name.startswith("seg-") and name.endswith(".bin"):
                try:
                    self.segs.append(_Seg(p))
                except (OSError, ValueError) as e:       # never stop the service for a tombstone: set it aside
                    log.error("tombstones: %s set aside as .broken (%s)", name, e)
                    os.replace(p, p + ".broken")

    def _new_path(self):
        self._seq += 1
        return os.path.join(self.dir, f"seg-{int(time.time() * 1000):015d}-{os.getpid()}-{self._seq:04d}.bin")

    def _write(self, raws):
        """Writes a segment from an iterator of sorted raw records and returns it opened (streaming: the count goes into
        the header at the end)."""
        os.makedirs(self.dir, exist_ok=True)
        path = self._new_path()
        tmp = path + ".tmp"
        with open(tmp, "wb") as f:
            f.write(HEAD.pack(MAGIC, 0))
            n = 0
            for r in raws:
                f.write(r)
                n += 1
            f.seek(0)
            f.write(HEAD.pack(MAGIC, n))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        return _Seg(path)

    def add(self, records):
        """Writes one segment with these tombstones (dicts, see pack). Raises OSError if it cannot be written: the caller
        then deletes nothing. Returns how many were written."""
        by_ih = {}
        for g in records:
            by_ih[g["ih"]] = pack(g)                     # the same infohash twice: the last one wins
        if not by_ih:
            return 0
        raws = [by_ih[k] for k in sorted(by_ih)]          # hex order = byte order
        seg = self._write(raws)
        with self.lock:
            self.segs.append(seg)
        if len(self.segs) > MERGE_AT:
            self.merge()
        return len(raws)

    def merge(self):
        """All segments into one (newest record of an infohash wins). Streaming: O(segments) memory."""
        with self.lock:
            old = list(self.segs)
        if len(old) < 2:
            return False

        def it(si, s):
            for i in range(s.n):
                yield s.key(i), -si, i

        def newest():
            last = None
            for k, nsi, i in heapq.merge(*(it(si, s) for si, s in enumerate(old))):
                if k != last:                            # first of a key = the newest segment (highest si)
                    last = k
                    yield old[-nsi].raw(i)

        new = self._write(newest())
        with self.lock:
            self.segs = [new] + [s for s in self.segs if s not in old]
        for s in old:
            s.close()
            try:
                os.remove(s.path)
            except OSError:
                pass
        return True

    def get(self, ih):
        """The tombstone of this infohash (hex) as a dict, or None."""
        try:
            ihb = bytes.fromhex(ih)
        except (TypeError, ValueError):
            return None
        if len(ihb) != 20:
            return None
        with self.lock:
            for s in reversed(self.segs):
                i = s.find(ihb)
                if i >= 0:
                    return unpack(s.raw(i))
        return None

    def count(self):
        """Tombstones on disk (an infohash purged twice counts twice until the next merge)."""
        with self.lock:
            return sum(s.n for s in self.segs)

    def disk_bytes(self):
        with self.lock:
            return sum(HEAD.size + s.n * REC.size for s in self.segs)

    def close(self):
        with self.lock:
            for s in self.segs:
                s.close()
            self.segs = []
