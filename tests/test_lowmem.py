"""Low-memory engine (4.4): columns as a private mapping of the checkpoint (program memory does not grow with the
catalogue), sorted infohash index, adopting changes made while a checkpoint is written, 4.0-4.3 checkpoints, the memory
guard, packed history tiers, bounded summaries of huge file lists, DHT-only peers not kept.
Run: python tests/test_lowmem.py"""
import gc, hashlib, json, os, sys, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from memstat import process_memory, trim, tune_malloc
tune_malloc()
import numpy as np
import colstore
import store as S
from colstore import COLUMNS, F_DELETED, STATE_MAGIC, Columns

def H(i): return hashlib.sha1(str(i).encode()).hexdigest()
def B(i): return bytes.fromhex(H(i))
def anon(): return process_memory().get("rss_anon_mb")

# ---------------------------------------------------------------- lookup: random, sequential, deleted, re-added, merges
old_max = colstore.RECENT_MAX
colstore.RECENT_MAX = 500                                     # many merges of the recent dict into the sorted index
c = Columns()
seq = [("%040x" % i) for i in range(3000)]                    # synthetic infohashes (mostly zeros): must not collide
for i in range(3000):
    assert c.add(B(i)) == 2 * i
    assert c.add(bytes.fromhex(seq[i])) == 2 * i + 1
for i in range(0, 3000, 7):
    c.c["flags"][2 * i] |= F_DELETED
for i in range(0, 3000, 7):                                   # the same infohash written again: a new document
    assert c.find(B(i)) == -1
    d = c.add(B(i))
    assert c.find(B(i)) == d
assert all(c.find(B(i)) >= 0 for i in range(3000)) and all(c.find(bytes.fromhex(s)) == 2 * i + 1 for i, s in enumerate(seq))
assert c.find(B("missing")) == -1 and not c.mapped
colstore.RECENT_MAX = old_max
print("infohash lookup (sorted index + recent dict, merges, deletions, re-adds, sequential hashes): OK")

# ---------------------------------------------------------------- checkpoint -> private mapping, adopt concurrent changes
d = tempfile.mkdtemp()
p = os.path.join(d, "state.bin")
for k in ("seeders", "size", "created"):
    c.c[k][: c.n] = np.arange(c.n)
c.save(p, {"meta_size": 8})
assert os.stat(p).st_blocks * 512 < os.path.getsize(p), "the room for growth is a hole (no disk used)"
snap_n = c.n
c.c["seeders"][5] = 4242                                      # changed while the checkpoint was being written
c.c["flags"][9] |= F_DELETED
newd = c.add(B("late"))                                       # added meanwhile
m, hdr = Columns.load(p)
assert m.mapped and m.n == snap_n and hdr["meta_size"] == 8 and m.cap > snap_n
assert m.adopt(c) and m.n == c.n
assert m.c["seeders"][5] == 4242 and m.c["flags"][9] & F_DELETED and m.find(B("late")) == newd
assert all(m.find(B(i)) == c.find(B(i)) for i in range(3000)) and m.find(m.ih[9].tobytes()) == -1
assert np.array_equal(m.c["size"][: m.n], c.c["size"][: c.n]) and np.array_equal(m.ih[: m.n], c.ih[: c.n])
assert m.c["seeders"].flags.writeable, "copy-on-write: writable, but never written back to the file"
m.c["seeders"][0] = 77
m2, _ = Columns.load(p)
assert m2.c["seeders"][0] == 0, "the file is not modified by writes to the mapping"
for i in range(m.cap - m.n + 10):                             # outgrows the mapped room: back to RAM, nothing lost
    m.add(hashlib.sha1(b"g%d" % i).digest())
assert not m.mapped and m.wants_checkpoint() and m.c["seeders"][5] == 4242 and m.find(B("late")) == newd
m, _ = Columns.load(p)
assert m.adopt(c)
m.spill_dir, colstore.SPILL_MIN = d, 0                        # running store: outgrowing the room maps a bigger file
lock = m.lock
for i in range(m.cap - m.n + 10):
    m.add(hashlib.sha1(b"s%d" % i).digest())
assert m.mapped and m.lock is lock and m.c["seeders"][5] == 4242 and m.find(B("late")) == newd
assert m.find(hashlib.sha1(b"s5").digest()) >= 0 and not os.path.exists(os.path.join(d, ".state.spill"))
colstore.SPILL_MIN = 262_144
print("checkpoint mapped copy-on-write, changes made while saving adopted, growth beyond the room (RAM / spill file): OK")

# ---------------------------------------------------------------- a 4.0-4.3 checkpoint (version 2) is still read
def save_v2(cols, path, extra):
    n = cols.n
    hdr = {"version": 2, "n": n, "cols": [], **extra}
    parts, off = [], 0
    for name, dt in COLUMNS:
        b = np.ascontiguousarray(cols.c[name][:n]).tobytes()
        hdr["cols"].append([name, np.dtype(dt).str, off, len(b)]); parts.append(b); off += len(b)
    b = np.ascontiguousarray(cols.ih[:n]).tobytes()
    hdr["cols"].append(["ih", "|u1", off, len(b)]); parts.append(b)
    head = json.dumps(hdr).encode()
    with open(path, "wb") as f:
        f.write(STATE_MAGIC + len(head).to_bytes(8, "little") + head + b"".join(parts))
d2 = tempfile.mkdtemp()
st = S.Store(d2)
for i in range(200):
    st.save_torrent(H(i), {"name": f"old torrent {i}", "size": i, "files": [(f"f{i}.mkv", i)]})
    st.update_health(H(i), i, 1, "scrape")
st.close()
sp = os.path.join(d2, "state.bin")
v4, hdr = Columns.load(sp, mapped=False)
extra = {k: v for k, v in hdr.items() if k not in ("version", "n", "cap", "cols", "ih", "index")}
save_v2(v4, sp, extra)
st = S.Store(d2)
assert st.load_info["how"].startswith("checkpoint (200 torrents)") and st.cols.mapped, "read, then mapped by a checkpoint"
assert len(st.torrents) == 200 and st.get(H(7))["claimed_seeders"] == 7 and st.search({"q": "torrent"})["total"] == 200
assert Columns.load(sp)[1]["version"] == 3
print("4.0-4.3 checkpoint (version 2) read and converted: OK")

# ---------------------------------------------------------------- the Store: mapped after start and after each checkpoint
for i in range(200, 260):
    st.save_torrent(H(i), {"name": f"new torrent {i}", "size": i, "files": [(f"g{i}.mkv", i)]})
st.update_health(H(3), 333, 2, "scrape")
old_cols = st.cols
st.checkpoint()
assert st.cols is not old_cols and st.cols.mapped and len(st.torrents) == 260 and st.get(H(3))["claimed_seeders"] == 333
assert st.get(H(250))["name"] == "new torrent 250" and st.search({"q": "torrent"})["total"] == 260
st.close()
st = S.Store(d2)
assert len(st.torrents) == 260 and st.get(H(3))["claimed_seeders"] == 333 and st.cols.mapped
st.close()
print("store: columns mapped at start and after every checkpoint, nothing lost: OK")

# ---------------------------------------------------------------- program memory does not grow with the catalogue
N = 600_000
big = Columns(cap=N + 10)
rng = np.random.default_rng(3)
ihs = rng.integers(0, 256, (N, 20), dtype=np.uint8)
big.ih[:N] = ihs
big.n = N
for k in ("seeders", "size", "indexed_at"):
    big.c[k][:N] = rng.integers(0, 1000, N)
big._index_range(0, N)
d3 = tempfile.mkdtemp()
big.save(os.path.join(d3, "state.bin"), {})
sample = [(i, ihs[i].tobytes()) for i in range(0, N, 997)]
del big, ihs, c, m, m2, v4
gc.collect()
trim()
a0 = anon()
m, _ = Columns.load(os.path.join(d3, "state.bin"))
assert all(m.find(b) == i for i, b in sample)
tot = int(m.c["seeders"][m.live()].sum())                    # a whole-column pass: file cache, not program memory
gc.collect()
trim()
grew = anon() - a0
file_mb = os.path.getsize(os.path.join(d3, "state.bin")) >> 20
assert grew < 8, (grew, file_mb)
print(f"{N:,} torrents: {file_mb} MB checkpoint mapped, program memory +{grew} MB after lookups and a full scan: OK")

# ---------------------------------------------------------------- memory guard
from memguard import MemGuard
d4 = tempfile.mkdtemp()
st = S.Store(d4)
st.queue_max = 5000
for i in range(3000):
    st.add_hash(H(f"q{i}"), "bep51")
for i in range(50):
    st.save_torrent(H(f"t{i}"), {"name": f"guard {i}", "size": 1, "files": [("a.bin", 1)]})
st.wait_index(30)

class FakeCrawler:
    level = 0
    def set_memory_pressure(self, lvl): self.level = lvl
cr = FakeCrawler()
g = MemGuard(st, lambda: cr, budget_mb=1000)
assert g.check(500) == 0 and cr.level == 0
assert g.check(760) == 1 and cr.level == 1 and len(st.queue) <= 1250, len(st.queue)
assert st.index.delta_n == 0, "the in-RAM index delta was written to disk"
assert g.check(700) == 1, "hysteresis: stays high until clearly lower"
assert g.check(950) == 2 and cr.level == 2 and len(st.queue) <= 200
assert g.check(850) == 2 and g.check(790) == 1 and g.check(600) == 0 and cr.level == 0
assert g.info()["events"] == {"high": 1, "critical": 1} and g.info()["budget_mb"] == 1000
assert st.search({"q": "guard"})["total"] == 50, "nothing indexed was lost"
st.close()
from memguard import auto_budget_mb, memory_limit_mb
assert 256 <= auto_budget_mb() <= 1024 and (memory_limit_mb() or 1) > 0
assert (memory_limit_mb(skip_own=True) or 1) >= (memory_limit_mb() or 1), "the container is never smaller than the service"
# effective budget: never next to the service's hard limit (which also counts the file cache); the workers get it
g2 = MemGuard(None, lambda: cr, budget_mb=1536)
assert g2.effective_mb(1740) == int(1740 * 0.85) and g2.effective_mb(4000) == 1536 and g2.effective_mb(None) == 1536
class FakeSharded(FakeCrawler):
    budget = None
    def set_memory_budget(self, mb): self.budget = mb
cr2 = FakeSharded()
class NoStore:
    def release_memory(self, lvl): return {}
    def checkpoint(self): pass
g3 = MemGuard(NoStore(), lambda: cr2, budget_mb=1000)
g3.last["limit_mb"] = 1000
assert g3.check(500) == 0 and cr2.budget == 850, cr2.budget
assert g3.check(700) == 1, "levels are measured against the effective budget (700 > 75 % of 850)"
assert g3.info()["effective_mb"] == 850 and g3.info()["checks_24h"] == 2 and g3.info()["high_share_24h"] == 0.5
from settings import max_budget
assert max_budget(2048) == 1228 and max_budget(2048, ai=True) == 768 and max_budget(100) == 128
print("memory guard: levels with hysteresis, queues cut, index delta flushed, crawler slowed and restored: OK")

# ---------------------------------------------------------------- packed history tiers
from stats import FIELDS, Tier
pts = [{"t": 1_700_000_000 + 10 * i, "rx_bps": i * 1.5, "peers": i, "torrents": 10 * i, "rxb": 2 ** 40 + i} for i in range(5000)]
tr = Tier(pts)
assert len(tr) == 5000 and tr[0] == pts[0] and tr[-1] == pts[-1] and list(tr)[1234] == pts[1234]
assert tr.since(pts[2500]["t"]) == 2500
tr.drop_before(pts[4000]["t"])
assert len(tr) == 1000 and tr[0] == pts[4000]
assert len(set(FIELDS)) == len(FIELDS), "no field is stored twice"
assert len(tr.a) * tr.a.itemsize / len(tr) == 8 * len(FIELDS) < 300, "8 B per field (~270 B per point) instead of ~1.3 KB per dict"
print("history tiers packed (dicts in, dicts out): OK")

# ---------------------------------------------------------------- huge file lists are summarized, not held
from textutil import category_of, summarize_files, top_exts
files = [(f"Set/{i}.{['flac', 'jpg', 'nfo'][i % 3]}", 1000 + i % 3 * 10) for i in range(20000)]
kept, n, cat, exts = summarize_files(iter(files), "Set", 100)
assert len(kept) == 100 and n == 20000 and cat == category_of(files, "Set") and exts == top_exts(files)
d5 = tempfile.mkdtemp(); st = S.Store(d5)
st.save_torrent(H("huge"), {"name": "Huge", "size": 1, "files": files})
r = st.get(H("huge"))
assert r["file_count"] == 20000 and len(r["files"]) == S.MAX_FILES_STORED and r["category"] == cat and r["files_truncated"]
st.close()
print("huge file lists: one pass, only the stored ones kept: OK")
# ---------------------------------------------------------------- whole-catalogue passes over meta.log (rules, export)
d6 = tempfile.mkdtemp(); st = S.Store(d6)
for i in range(4500):
    st.save_torrent(H(f"r{i}"), {"name": f"item {i}", "size": 1, "files": [(f"dir/{'secretfile' if i % 9 == 0 else 'x'}{i}.txt", 1)]})
for i in range(0, 4500, 50):
    st.delete(H(f"r{i}"))
st.rules.add("secretfile", "files", "substring")
want = sum(1 for i in range(4500) if i % 9 == 0 and i % 50)
st.hidden.sync(); st.hidden.run_now()
assert len(st.hidden) == want
got = [d for d, _ in st.iter_cold(np.arange(st.cols.n)[::-1])]
assert got == sorted(got) and len(got) == st.cols.n, "every document once, in order, from one pass"
assert st.export_v3(os.path.join(d6, "x.jsonl")) == 4500 - 90
st.close()
print("hide rules / export over the whole catalogue in bounded chunks: OK")
print("ALL OK (lowmem)")
