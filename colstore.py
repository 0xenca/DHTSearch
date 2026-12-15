"""
Hot fields of every torrent as COLUMNS (numpy arrays indexed by document id), ~100 B per torrent instead of a Python
object per torrent (~900 B). Search, filters, sorting, facets, analytics and the refresh schedule work on whole columns
(vectorized), which is also much faster than looping over objects.

  ih            20 bytes (binary infohash); lookup by a sorted index of the first 8 bytes (12 B per torrent, on disk)
  numbers       size, file_count, seeders/peers claimed by trackers, confirmed seeders/peers, dates, metadata-log offset…
  small codes   category, health source, flags (private, deleted, "dead confirmed"), backoff counter
  name          in data/names.dat (append-only, read with pread / mmap; not in RAM)

Persistence: a CHECKPOINT (data/state.bin) with every column, written atomically (tmp + fsync + rename) once a day and
on shutdown; whatever happened after it is replayed from the metadata log and the health WAL at startup.

Memory: while running, the columns ARE a private (copy-on-write) mapping of state.bin, not a copy in RAM: what is only
read stays reclaimable file cache, and only the pages changed since the last checkpoint are program memory (each
checkpoint gives them back). A year of catalogue does not have to fit in RAM.
"""
import json
import mmap
import os
import threading

import numpy as np


# name, dtype
COLUMNS = (
    ("size", np.uint64), ("on", np.int64), ("name_off", np.uint64),
    ("file_count", np.uint32), ("seeders", np.uint32), ("peers", np.uint32), ("health_at", np.uint32),
    ("checked_at", np.uint32), ("seed_ok_at", np.uint32), ("last_seen", np.uint32), ("indexed_at", np.uint32),
    ("exts", np.uint32), ("created", np.int64),
    ("name_len", np.uint16), ("cat", np.uint8), ("src", np.uint8), ("flags", np.uint8), ("unk", np.uint8),
    ("ai_score", np.uint8), ("ai_cats", np.uint8), ("ai_flags", np.uint8),     # AI moderation (aimod.py): 3 B
    # 4.5: what the crawler REACHED by connecting in the latest probe (seeders with the complete torrent, leechers) and
    # when. A checkpoint without them loads them as zeros; tools.py upgrade / Store fill them from health.bin.
    ("cseeds", np.uint16), ("cpeers", np.uint16), ("conf_at", np.uint32),
    # 4.6: consecutive scans that reached nobody (back-off of claimed/quiet re-scans) and the last announce_peer seen for
    # this torrent in the DHT (someone is in its swarm right now: re-scanned sooner). Older checkpoints load zeros.
    ("miss", np.uint8), ("ann_at", np.uint32),
    # 4.12: last sign of life of any kind (a peer reached, DHT addresses, a tracker claiming a swarm, a DHT sighting of
    # the infohash). Torrents without one for `purge_dead_days` are deleted (store.purge_dead). Older checkpoints load
    # zeros and are backfilled (store.backfill_alive).
    ("alive_at", np.uint32),
)
F_PRIVATE, F_DELETED = 1, 2                             # flags bits; 4 = "dead" of ≤ 5.1 (no longer written or read)
AI_DONE, AI_ALLOW, AI_HIDE, AI_ERR = 1, 2, 4, 8        # analysed · shown by the admin · hidden by the admin · model error

# Extensions as a BITMASK (the "exts" column): one bit per common extension, so the extension facet costs 4 B per torrent
# and never grows (a table of extension combinations reached hundreds of bytes per torrent with millions of torrents).
# Search by ANY extension uses the index (e-keys); the exact list of a torrent is in its metadata record.
EXT_BITS = ("mkv", "mp4", "avi", "mov", "wmv", "m4v", "ts", "webm", "srt", "sub", "ass", "mp3", "flac", "m4a", "wav", "ogg",
            "aac", "jpg", "png", "gif", "pdf", "epub", "mobi", "cbz", "cbr", "txt", "nfo", "iso", "exe", "zip", "rar", "7z")
EXT_BIT = {e: 1 << i for i, e in enumerate(EXT_BITS)}


def ext_mask(exts):
    m = 0
    for e in exts:
        m |= EXT_BIT.get(e, 0)
    return m


def mask_exts(m):
    return [e for i, e in enumerate(EXT_BITS) if m >> i & 1]


CATEGORY_LIST = ["Video", "Audio", "Images", "Documents", "Software", "Archives", "Data", "Other"]
SRC_LIST = ["none", "scrape", "swarm", "legacy"]
STATE_MAGIC = b"DHTSTATE1\n"


class Names:
    """Torrent names, appended to data/names.dat (UTF-8). Read with pread (one) or through an mmap (many)."""

    def __init__(self, path):
        self.path = path
        self.f = open(path, "ab")
        self.size = os.fstat(self.f.fileno()).st_size
        self.fd = os.open(path, os.O_RDONLY | getattr(os, "O_CLOEXEC", 0))
        self._mm, self._mm_size = None, 0
        self.lock = threading.Lock()

    def append(self, name):
        b = name.encode("utf-8", "replace")[:65535]
        with self.lock:
            off = self.size
            self.f.write(b)
            self.f.flush()
            self.size += len(b)
            return off, len(b)

    def get(self, off, n):
        return os.pread(self.fd, n, off).decode("utf-8", "replace") if n else ""

    def view(self):
        """mmap covering the whole file as it is now (re-created when the file has grown)."""
        with self.lock:
            if self._mm is None or self._mm_size < self.size:
                if self.size == 0:
                    return b""
                self._mm = mmap.mmap(self.fd, 0, access=mmap.ACCESS_READ)
                self._mm_size = len(self._mm)
            return self._mm

    def truncate(self, size):
        with self.lock:
            self.f.flush()
            os.truncate(self.path, size)
            self.size = size
            self._mm, self._mm_size = None, 0

    def sync(self):
        with self.lock:
            self.f.flush()
            os.fsync(self.f.fileno())

    def close(self):
        self.sync()
        self.f.close()


PAGE = 4096
_GOLD_I = 0x9E3779B97F4A7C15
_GOLD = np.uint64(_GOLD_I)
_M64 = (1 << 64) - 1
CHUNK = 1 << 20                  # rows per step in whole-column passes (bounded temporary memory)
HEADROOM = 131_072               # room for new documents in a checkpoint (at least; 1/8 of the catalogue when bigger)
RECENT_MAX = 262_144             # documents added since the sorted infohash index above which they are merged into it
SPILL_MIN = 262_144              # columns smaller than this simply grow in RAM
RECENT_SOFT = 65_536             # ... above which the next maintenance writes a checkpoint (which maps a new index)


def _page(x):
    return (x + PAGE - 1) // PAGE * PAGE


class Columns:
    """Columns of every document. Two modes:

    * MAPPED (normal running): the arrays are views of a PRIVATE (copy-on-write) mapping of the checkpoint file. A page
      that is only read is file cache: the kernel drops it whenever it needs the memory and reads it again later. Only
      the pages CHANGED since the checkpoint become program memory, and the next checkpoint (written to a new file and
      mapped again) gives them back. So program memory does not grow with the catalogue.
    * IN RAM (while loading old formats / rebuilding, offline tools, or after outgrowing the mapped capacity): plain
      arrays, until the next checkpoint maps them.

    Infohash -> document: a SORTED index (first 8 bytes of the infohash -> doc) stored in the checkpoint and mapped the
    same way, plus a small dict for the documents added after it (merged in when it gets big)."""

    def __init__(self, cap=1024):
        self.n = 0
        self.cap = 0
        self.c = {}
        self.ih = np.zeros((0, 20), np.uint8)
        self._mm = None                          # the private mapping the arrays live in (None = in RAM)
        self.base_n = 0                          # documents below this were considered by the sorted index
        self._bkeys = np.zeros(0, np.uint64)     # sorted keys (infohash[:8] as little-endian u64) of the live documents
        self._bdocs = np.zeros(0, np.uint32)     # ... and their document ids
        self.recent = {}                         # infohash (20 bytes) -> doc, for documents added after the index
        self.spill_dir = None                    # set: outgrowing the room maps a bigger scratch file instead of RAM
        self._grow(cap)
        self.lock = threading.RLock()

    @property
    def mapped(self):
        return self._mm is not None

    # ------------------------------------------------------------ storage
    def _grow(self, cap):
        """New, bigger arrays IN RAM (np.zeros: pages that are never written are never allocated)."""
        cap = max(cap, 16)
        for name, dt in COLUMNS:
            old = self.c.get(name)
            a = np.zeros(cap, dt)
            if old is not None:
                a[: self.n] = old[: self.n]
            self.c[name] = a
        ih = np.zeros((cap, 20), np.uint8)
        ih[: self.n] = self.ih[: self.n]
        self.ih = ih
        self.cap = cap
        if self._mm is not None:                 # everything is in RAM now: the index too
            self._bkeys, self._bdocs = self._bkeys.copy(), self._bdocs.copy()
            self._mm = None                      # unmapped when the last view (a search in progress) goes away

    def __getattr__(self, name):              # cols.seeders -> the array (only for column names)
        c = self.__dict__.get("c")
        if c is not None and name in c:
            return c[name]
        raise AttributeError(name)

    # ------------------------------------------------------------ infohash -> document id
    @staticmethod
    def _keys(ih_rows):
        """Sort keys: two 8-byte words of the infohash mixed (Fibonacci hashing). Real infohashes are random, but
        sequential / synthetic ones must not all share one key."""
        w0 = np.ascontiguousarray(ih_rows[:, :8]).view("<u8").ravel()
        w1 = np.ascontiguousarray(ih_rows[:, 12:20]).view("<u8").ravel()
        with np.errstate(over="ignore"):
            return w0 ^ (w1 * _GOLD)

    @staticmethod
    def _key(ihb):
        return (int.from_bytes(ihb[:8], "little") ^ (int.from_bytes(ihb[12:20], "little") * _GOLD_I)) & _M64

    def _merge_recent(self):
        """Moves the recent documents into the sorted index (in RAM until the next checkpoint maps it again)."""
        if not self.recent:
            return
        docs = np.fromiter((d for d in self.recent.values() if not self.c["flags"][d] & F_DELETED), np.int64)
        keys = self._keys(self.ih[docs]) if len(docs) else np.zeros(0, np.uint64)
        order = np.argsort(keys, kind="stable")
        keys, docs = keys[order], docs[order].astype(np.uint32)
        pos = np.searchsorted(self._bkeys, keys)
        self._bkeys = np.insert(self._bkeys, pos, keys)
        self._bdocs = np.insert(self._bdocs, pos, docs)
        self.base_n = self.n
        self.recent = {}

    def _find_base(self, ihb):
        keys = self._bkeys
        k = self._key(ihb)
        i = int(np.searchsorted(keys, np.uint64(k)))
        while i < len(keys) and int(keys[i]) == k:
            d = int(self._bdocs[i])
            if self.ih[d].tobytes() == ihb:
                return d
            i += 1
        return -1

    def find(self, ihb):
        """Document id of a 20-byte infohash, or -1."""
        d = self.recent.get(ihb)
        if d is None:
            d = self._find_base(ihb)
            if d < 0:
                return -1
        return -1 if self.c["flags"][d] & F_DELETED else d

    def add(self, ihb):
        """New document id for an infohash (columns zeroed)."""
        d = self.n
        if d >= self.cap:
            if not (self.spill_dir and self.cap >= SPILL_MIN and self._spill()):
                self._grow(self.cap + max(self.cap // 2, 1024))
        self.ih[d] = np.frombuffer(ihb, np.uint8)
        self.n = d + 1
        self.recent[bytes(ihb)] = d
        if len(self.recent) >= RECENT_MAX:
            self._merge_recent()
        return d

    def _spill(self):
        """Out of room: instead of bigger arrays in RAM, the columns are written to a scratch file (with room) that is
        mapped and deleted at once (the mapping keeps it until the next checkpoint replaces it). Keeps a rebuild or an
        import of millions of torrents, or a burst between checkpoints, out of program memory."""
        path = os.path.join(self.spill_dir, ".state.spill")
        try:
            self.save(path, {"spill": True}, rotate=False)
            new, _ = Columns.load(path)
            os.remove(path)
        except (OSError, ValueError) as e:
            import logging
            logging.getLogger("store").warning("columns: could not spill to %s (%s): kept in memory", path, e)
            return False
        if not new.adopt(self):
            return False
        lock, spill = self.lock, self.spill_dir
        self.__dict__.update(new.__dict__)
        self.lock, self.spill_dir = lock, spill
        return True

    def wants_checkpoint(self):
        """True when a checkpoint (which maps the columns again) would give memory back or is needed to keep room."""
        return (self._mm is None and self.n > 0) or len(self.recent) >= RECENT_SOFT or self.cap - self.n < HEADROOM // 4

    def ih_hex(self, d):
        return self.ih[d].tobytes().hex()

    def live(self, n=None):
        """Document ids that are not deleted (sorted)."""
        n = self.n if n is None else n
        return np.flatnonzero((self.c["flags"][:n] & F_DELETED) == 0).astype(np.int64)

    # ------------------------------------------------------------ checkpoint
    def save(self, path, extra, n=None, rotate=True):
        """Writes every column (rows < n) and the sorted infohash index to `path` atomically (tmp + fsync + rename; the
        previous one is kept as .prev). Each column has room for growth (a sparse hole on disk: no space used) so the
        file can be mapped and new documents fit in it. Runs WITHOUT the store lock: rows changed meanwhile are fixed by
        adopt() (running process) or by replaying the WAL started before it (next start). Bounded memory: the index is
        sorted in 16 buckets."""
        n = self.n if n is None else n
        c, ih = self.c, self.ih                      # the arrays as they are now (a resize creates new ones)
        cap = n + max(n // 8, HEADROOM)
        live = np.zeros(16, np.int64)
        for s in range(0, n, CHUNK):                 # live documents per bucket (top 4 bits of the key)
            e = min(n, s + CHUNK)
            top = (self._keys(ih[s:e]) >> np.uint64(60)).astype(np.int64)
            live += np.bincount(top[(c["flags"][s:e] & F_DELETED) == 0], minlength=16)[:16]
            del top
        m = int(live.sum())
        hdr = {"version": 3, "n": n, "cap": cap, "cols": [], **extra}
        off, regions = 0, []
        for name, dt in COLUMNS:
            ln = cap * np.dtype(dt).itemsize
            hdr["cols"].append([name, np.dtype(dt).str, off, ln])
            regions.append((off, c[name], np.dtype(dt).itemsize))
            off = _page(off + ln)
        hdr["ih"] = [off, cap * 20]
        ih_off = off
        off = _page(off + cap * 20)
        hdr["index"] = [off, _page(off + 8 * m), m]
        k_off, d_off = off, _page(off + 8 * m)
        total = _page(d_off + 4 * m)
        head = json.dumps(hdr, separators=(",", ":")).encode()
        base = _page(len(STATE_MAGIC) + 8 + len(head))
        tmp = path + ".tmp"
        with open(tmp, "wb") as f:
            f.write(STATE_MAGIC)
            f.write(len(head).to_bytes(8, "little"))
            f.write(head)
            for roff, arr, isz in regions:
                f.seek(base + roff)
                for s in range(0, n, CHUNK):
                    f.write(memoryview(np.ascontiguousarray(arr[s:min(n, s + CHUNK)])).cast("B"))
            f.seek(base + ih_off)
            for s in range(0, n, CHUNK):
                f.write(memoryview(np.ascontiguousarray(ih[s:min(n, s + CHUNK)]).reshape(-1)).cast("B"))
            kp, dp = base + k_off, base + d_off
            for b in range(16):                      # the sorted index, bucket by bucket (keys are random: ~m/16 each)
                if not live[b]:
                    continue
                parts = []
                for s in range(0, n, CHUNK):
                    e = min(n, s + CHUNK)
                    sel = np.flatnonzero(((self._keys(ih[s:e]) >> np.uint64(60)) == b) & ((c["flags"][s:e] & F_DELETED) == 0))
                    if len(sel):
                        parts.append(sel + s)
                docs = np.concatenate(parts) if parts else np.zeros(0, np.int64)
                docs = docs[: int(live[b])]          # (a row deleted meanwhile: never more than counted)
                keys = self._keys(ih[docs])
                order = np.argsort(keys, kind="stable")
                kb = keys[order].tobytes()
                db = docs[order].astype(np.uint32).tobytes()
                f.seek(kp)
                f.write(kb)
                f.seek(dp)
                f.write(db)
                kp += len(kb)
                dp += len(db)
                del parts, docs, keys, order, kb, db
            if (kp - base - k_off) // 8 != m:        # rows deleted while saving: fewer entries than announced
                hdr["index"][2] = (kp - base - k_off) // 8
                head2 = json.dumps(hdr, separators=(",", ":")).encode()
                if len(head2) <= len(head):          # same length field: padded with spaces (valid JSON)
                    f.seek(len(STATE_MAGIC) + 8)
                    f.write(head2.ljust(len(head)))
            f.truncate(base + total)                 # the room for growth is a hole: no disk used
            f.flush()
            os.fsync(f.fileno())
        if rotate and os.path.exists(path):
            os.replace(path, path + ".prev")
        os.replace(tmp, path)
        return base + total

    @classmethod
    def load(cls, path, mapped=True):
        """Columns from a checkpoint -> (Columns, extra header fields). Raises ValueError if the file is not valid.
        mapped=True: the arrays are a private mapping of the file (see the class); version-2 files are read into RAM."""
        with open(path, "rb") as f:
            if f.read(len(STATE_MAGIC)) != STATE_MAGIC:
                raise ValueError("not a state file")
            hl = int.from_bytes(f.read(8), "little")
            if not 0 < hl < (64 << 20):
                raise ValueError("bad state header")
            hdr = json.loads(f.read(hl))
            if hdr.get("version") == 2:
                return cls._load_v2(f, hdr), hdr
            if hdr.get("version") != 3:
                raise ValueError("checkpoint of an older 4.0 pre-release: rebuilt from meta.log")
            base = _page(len(STATE_MAGIC) + 8 + hl)
            size = os.fstat(f.fileno()).st_size
            n, cap = int(hdr["n"]), int(hdr["cap"])
            k_off, d_off, m = hdr["index"]
            if not 0 <= n <= cap or base + d_off + 4 * m > size or base + hdr["ih"][0] + cap * 20 > size:
                raise ValueError("truncated state file")
            self = cls.__new__(cls)
            self.lock = threading.RLock()
            self.n, self.cap, self.base_n, self.recent, self.spill_dir = n, cap, n, {}, None
            if mapped:
                mm = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_COPY)
                self._mm = mm

                def arr(dt, off, count):
                    return np.frombuffer(mm, dt, count=count, offset=base + off)
            else:
                self._mm = None

                def arr(dt, off, count):
                    f.seek(base + off)
                    raw = f.read(count * np.dtype(dt).itemsize)
                    if len(raw) != count * np.dtype(dt).itemsize:
                        raise ValueError("truncated state file")
                    return np.frombuffer(raw, dt).copy()
            self.c = {}
            have = {x[0]: x for x in hdr["cols"]}
            for name, dt in COLUMNS:
                x = have.get(name)
                if x is not None and np.dtype(x[1]) == np.dtype(dt) and base + x[2] + cap * np.dtype(dt).itemsize <= size:
                    self.c[name] = arr(dt, x[2], cap)
                else:                                # a column this file does not have (newer version): zeros
                    self.c[name] = np.zeros(cap, dt)
            self.ih = arr(np.uint8, hdr["ih"][0], cap * 20).reshape(cap, 20)
            self._bkeys = arr(np.uint64, k_off, m)
            self._bdocs = arr(np.uint32, d_off, m)
        return self, hdr

    @classmethod
    def _load_v2(cls, f, hdr):
        """Checkpoint of 4.0-4.3 (columns back to back, no room, no index): read into RAM (mapped at the next checkpoint)."""
        base = f.tell()
        n = hdr["n"]
        self = cls(cap=max(n + n // 4, 1024))
        for name, dt, off, ln in hdr["cols"]:
            f.seek(base + off)
            raw = f.read(ln)
            if len(raw) != ln:
                raise ValueError("truncated state file")
            a = np.frombuffer(raw, np.dtype(dt))
            if name == "ih":
                self.ih[:n] = a.reshape(n, 20)
            elif name in self.c:
                self.c[name][:n] = a
            del raw, a
        self.n = n
        self.base_n = 0
        self.recent = {}
        for s in range(0, n, CHUNK):                 # index of the live documents, built in RAM
            self._index_range(s, min(n, s + CHUNK))
        self.base_n = n
        return self

    def _index_range(self, s, e):
        sel = np.flatnonzero((self.c["flags"][s:e] & F_DELETED) == 0) + s
        keys = self._keys(self.ih[sel])
        order = np.argsort(keys, kind="stable")
        keys, docs = keys[order], sel[order].astype(np.uint32)
        pos = np.searchsorted(self._bkeys, keys)
        self._bkeys = np.insert(self._bkeys, pos, keys)
        self._bdocs = np.insert(self._bdocs, pos, docs)

    def adopt(self, old):
        """`self` was just loaded (mapped) from the checkpoint written from `old` (the columns in use). Copies into it
        every row that changed in `old` since (comparing chunk by chunk: only the rows that differ are written, so only
        their pages stop being file cache) and the documents added since. Call with the store lock held; then use
        `self` instead of `old`. Returns False if it cannot (more documents than room: keep using `old`)."""
        n = old.n
        if n > self.cap:
            return False
        snap = self.n
        for name, a in self.c.items():
            o = old.c.get(name)
            if o is None:
                continue
            for s in range(0, n, CHUNK):
                e = min(n, s + CHUNK)
                diff = np.flatnonzero(a[s:e] != o[s:e])
                if len(diff):
                    a[diff + s] = o[diff + s]
        if n > snap:
            self.ih[snap:n] = old.ih[snap:n]
        self.n = n
        self.recent = {}
        fl = self.c["flags"]
        for d in range(snap, n):                     # added while the checkpoint was being written
            if not fl[d] & F_DELETED:
                self.recent[self.ih[d].tobytes()] = d
        return True

    def release(self):
        """Stops using the mapping (the last view that goes away unmaps it)."""
        self._mm = None
