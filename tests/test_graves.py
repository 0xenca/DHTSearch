"""5.2: tombstones of purged dead torrents (graves.py): sorted segments, binary search through mmap, merge, long names.
No network. Run: python tests/test_graves.py"""
import hashlib, os, random, sys, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import graves as G

def H(i): return hashlib.sha1(f"g{i}".encode()).hexdigest()
def rec(i, **kw):
    r = {"ih": H(i), "name": f"torrent {i}", "indexed_at": 1_700_000_000 + i, "alive_at": 1_700_100_000 + i,
         "purged_at": 1_706_000_000, "checked_at": 1_705_900_000, "size": 10 ** 12 + i, "files": i, "peak_seeders": i % 70000,
         "cat": i % 8}
    r.update(kw)
    return r

assert G.REC.size == 160 and G.HEAD.size == 16
d = tempfile.mkdtemp()
g = G.Graves(d)
assert g.count() == 0 and g.get(H(1)) is None and not os.path.isdir(os.path.join(d, "graves")), "nothing written until needed"
assert g.add([]) == 0

# ---- one segment, unsorted input: sorted on disk, every record found by binary search
ids = list(range(500))
random.Random(1).shuffle(ids)
assert g.add([rec(i) for i in ids]) == 500
seg = g.segs[0]
keys = [seg.key(i) for i in range(seg.n)]
assert keys == sorted(keys), "sorted by infohash"
for i in (0, 1, 250, 499):
    x = g.get(H(i))
    assert x == {**rec(i), "peak_seeders": i % 70000}, (x, rec(i))
assert g.get(H(10_000)) is None and g.get("zz") is None and g.get(H(1)[:20]) is None
assert g.get(H(7).upper())["ih"] == H(7)
print("one segment: sorted, binary search, every field round-trips: OK")

# ---- names: cut to 108 bytes without breaking a character; values clamped
long = "ñ" * 200
x = rec(900, name=long, peak_seeders=10 ** 6, size=-5, files=2 ** 40)
g.add([x])
y = g.get(H(900))
assert y["name"] == "ñ" * 54 and len(y["name"].encode()) == 108, y["name"]
assert y["peak_seeders"] == 0xFFFF and y["size"] == 0 and y["files"] == 0xFFFFFFFF
g.add([rec(901, name="漢字" * 40)])
assert len(g.get(H(901))["name"].encode()) <= 108 and g.get(H(901))["name"].startswith("漢字")
print("long and multi-byte names cut at 108 bytes, values clamped: OK")

# ---- the newest record of an infohash wins (purged, indexed again, purged again)
g.add([rec(3, purged_at=1_800_000_000, name="again")])
assert g.get(H(3))["purged_at"] == 1_800_000_000 and g.get(H(3))["name"] == "again"
n_before = len(g.segs)

# ---- merge above MERGE_AT segments, streaming; newest still wins; old files removed
for k in range(G.MERGE_AT):
    g.add([rec(1000 + k * 3 + j) for j in range(3)])
assert len(g.segs) <= G.MERGE_AT, len(g.segs)
files = [f for f in os.listdir(g.dir) if f.endswith(".bin")]
assert len(files) == len(g.segs), files
assert g.get(H(3))["purged_at"] == 1_800_000_000, "the newest record survives the merge"
total = 500 + 2 + G.MERGE_AT * 3
assert g.count() == total, (g.count(), total)
for i in (0, 499, 900, 901, 1000, 1000 + G.MERGE_AT * 3 - 1):
    assert g.get(H(i)) is not None, i
assert set(vars(g)) == {"dir", "lock", "segs", "_seq"}, "no records kept in memory"
g.close()
print(f"merge after {G.MERGE_AT} segments ({n_before} before): newest wins, nothing lost, no RAM per record: OK")

# ---- reopen; an interrupted write (.tmp) is cleaned; a broken segment is refused
open(os.path.join(d, "graves", "seg-999.bin.tmp"), "wb").write(b"half")
g = G.Graves(d)
assert g.count() == total and g.get(H(3))["name"] == "again"
assert not [f for f in os.listdir(g.dir) if f.endswith(".tmp")]
g.close()
bad = os.path.join(d, "graves", "seg-zzzz.bin")
open(bad, "wb").write(G.HEAD.pack(b"DHTGRAV1", 10))            # claims 10 records, holds none
g = G.Graves(d)                                                 # set aside, the rest still served
assert g.count() == total and os.path.exists(bad + ".broken") and not os.path.exists(bad)
g.close()
print("reopen, .tmp cleaned, truncated segment set aside: OK")
print("ALL OK")
