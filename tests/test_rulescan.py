"""5.12: hide rules applied in the background (rulescan.py): new torrents at once, past ones little by little; pausing and
enabling without a pass; what is saved survives a restart, a crash, a compaction and the upgrade from hidden.json. No network."""
import hashlib, json, os, sys, tempfile, threading, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import compact
import rulescan
from hiderules import Matcher, _prep, evaluate
from store import Store


def H(i): return hashlib.sha1(f"rs{i}".encode()).hexdigest()


def add(st, i):
    name = f"item {i}" + (" alpha" if i % 7 == 0 else "") + (" Bétamax" if i % 11 == 0 else "")
    assert st.save_torrent(H(i), {"name": name, "size": 1 + i, "piece_length": 16384,
                                  "files": [(f"d{i}/{'secretfile' if i % 9 == 0 else 'x'}{i}.txt", 1), (f"d{i}/gamma delta.nfo" if i % 5 == 0 else "a.nfo", 1)]})


def want(n, *preds, gone=()): return {H(i) for i in range(n) if any(p(i) for p in preds) and i not in gone}


def rule(st, term, scope="all", mode="word"):
    r = st.rules.add(term, scope, mode)
    st.hidden.sync()
    return r["id"]


alpha, beta, secret, gamma = (lambda i: i % 7 == 0), (lambda i: i % 11 == 0), (lambda i: i % 9 == 0), (lambda i: i % 5 == 0)
N = 3000
d = tempfile.mkdtemp()
st = Store(d, indexing=False)                                  # no background thread: the steps are run by hand
for i in range(N):
    add(st, i)

# ---- a pass in steps, newest first; two rules, one after the other; new torrents meanwhile
a = rule(st, "secretfile", "files", "substring")
assert len(st.hidden) == 0 and st.hidden.pending() == N
assert st.hidden._step(500) == 500 and st.hidden.rules[0].left == N - 500
assert set(st.hidden) == {H(i) for i in range(N - 500, N) if secret(i)}, "newest first"
b = rule(st, "betamax", "name", "substring")
rows, scan = st.hidden.status()
assert (rows[a]["state"], rows[b]["state"], scan["pending"]) == ("running", "waiting", N - 500 + N), (rows, scan)
add(st, N)                                                       # indexed during the pass: checked at once, not by the pass
add(st, N + 6)                                                  # 3006 = 9 * 334: hidden by a
assert H(N + 6) in st.hidden and st.hidden.rules[1].left == N
reads, read = [], st.hidden._read
st.hidden._read = lambda docs, names: reads.append((len(docs), names)) or read(docs, names)
st.hidden.run_now()
assert [names for _, names in reads] == [False] * 5 + [True] * 6, ("one rule at a time, in order; the one on names reads only names", reads)
assert sum(n for n, _ in reads) == N - 500 + N, reads
assert set(st.hidden) == want(N, secret, beta) | {H(N + 6)}
assert st.hidden.pending() == 0 and st.hidden._step(500) is None
c = st.cols.find(bytes.fromhex(H(99)))                           # 99 = 9 * 11: both rules
assert st.hidden.get(H(99)) == (a, b) and c in st.hidden.docs(a) and c in st.hidden.docs(b)

# ---- pause / enable / delete: no reads
reads.clear()
st.rules.update(a, enabled=False); st.hidden.sync()
assert set(st.hidden) == want(N, beta) and st.hidden.get(H(9)) == () and len(st.hidden.docs(a)) == 0
add(st, N + 15)                                                  # 3015 = 9 * 335, indexed while its rule is paused
assert H(N + 15) not in st.hidden
rows, scan = st.hidden.status()
assert rows[a]["count"] == 0 and rows[a]["matches"] == len(want(N, secret)) + 2 and scan["pending"] == 0, rows
st.rules.update(a, enabled=True); st.hidden.sync()
assert set(st.hidden) == want(N, secret, beta) | {H(N + 6), H(N + 15)} and not reads
st.rules.delete(b); st.hidden.sync()
assert set(st.hidden) == want(N, secret) | {H(N + 6), H(N + 15)} and not reads
print("steps newest first, one rule at a time, new torrents at once; pause, enable and delete without a pass: OK")

# ---- a new torrent that a rule hides is never visible: not even to a search that runs while it is being stored
seen, ingest = {}, st._ingest
def slow_ingest(rec, off):
    d = ingest(rec, off)                                         # the document exists; save_torrent has not finished
    def look():
        seen["search"] = {x["ih"] for x in st.search({"q": "", "sort": "date", "per_page": 100})["results"]}
        seen["hidden"] = st.is_hidden(H(N + 33))
        seen["analytics"] = st.analytics()["torrents"]
    seen["t"] = threading.Thread(target=look)
    seen["t"].start()
    seen["t"].join(0.3)
    return d
st._ingest = slow_ingest
visible = st.live_count - len(st.hidden)
add(st, N + 33)                                                  # 3033 = 9 * 337
st._ingest = ingest
seen["t"].join(10)
assert H(N + 33) not in seen["search"] and H(N + 15) not in seen["search"] and seen["hidden"], seen["hidden"]
assert seen["analytics"] == visible == st.search({"q": ""})["total"], (seen["analytics"], visible)
print("a hidden torrent is never visible while it is stored: OK")

# ---- the public figures are those of the visible torrents, whatever the rules do
st.record_point({"t": int(time.time()), "torrents": st.live_count, "files": 2 * st.live_count, "verified": 0, "overdue": 0, "ok": st.live_count})
pub = st.public_analytics()
assert pub["torrents"] == visible and pub["files"] == 2 * visible and "all" not in pub and st.analytics()["all"]["torrents"] == st.live_count
f = st.search({"q": ""})["facets"]
assert {x["name"]: x["count"] for x in pub["extensions"]} == {x["name"]: x["count"] for x in f["extensions"]}, "same figures as the search"
assert {x["name"]: x["count"] for x in pub["categories"]} == {x["name"]: x["count"] for x in f["categories"]}
assert sum(sum(row) for row in pub["checks"]["matrix"]) == sum(x["count"] for x in pub["size_buckets"]) == visible
assert abs(pub["counters"]["torrents_indexed"] - visible) <= 1, "activity counters in proportion: they add up with the torrents shown"
pt = st.public_history(60)[-1]
assert (pt["torrents"], pt["files"], pt["ok"]) == (visible, 2 * visible, visible), pt
print("public figures: visible torrents only: OK")

# ---- 5.16: the web may show figures of up to 60 s ago when a torrent was only added, never once something is hidden or deleted
before = st.public_analytics()
add(st, N + 40)
assert st.public_analytics()["torrents"] == before["torrents"] == visible, "a new torrent does not count everything again"
assert st.analytics()["torrents"] == st.search({"q": ""})["total"] > visible
st.delete(H(N + 40))
assert st.public_analytics()["torrents"] == st.search({"q": ""})["total"] == visible, "a change of what is visible does"
print("figures of the web kept for new torrents, dropped when something disappears: OK")

# ---- half way: paused, restarted, compacted, crashed
g = rule(st, r"gamma\s+delta", "files", "regex")
st.hidden._step(700)
left = st.hidden.rules[1].left
st.rules.update(g, enabled=False); st.hidden.sync()
assert st.hidden._step(700) is None, "a paused rule does not go on"
st.rules.update(g, enabled=True); st.hidden.sync()
assert st.hidden.rules[1].left == left, "goes on from where it was"
half = set(st.hidden)
dead = [i for i in range(0, N, 50)]
for i in dead:
    assert st.delete(H(i))
half -= {H(i) for i in dead}
assert set(st.hidden) == half and len(st.hidden) == len(half), "deleted torrents do not count"
st.close()
assert os.path.exists(os.path.join(d, "hidden.bin")) and not os.path.exists(os.path.join(d, "hidden.json"))
rep = compact.compact(d)
assert rep["result"] == "ok" and rep["deleted"] == len(dead) + 1, rep         # and the one of 5.16 above
st = Store(d, indexing=False)
assert set(st.hidden) == half and 0 < st.hidden.rules[1].left < left and st.hidden.checked == 0, "document numbers translated"
add(st, N + 24)                                                  # 3024 = 9 * 336; never saved in hidden.bin (crash)
st.flush()
st = Store(d, indexing=False)
assert st.hidden.checked == 1 and H(N + 24) in st.hidden
st.hidden.run_now()
full = want(N, secret, gamma, gone=dead) | {H(N), H(N + 6), H(N + 15), H(N + 24), H(N + 33)}
assert set(st.hidden) == full, len(set(st.hidden) ^ full)
st = Store(d, indexing=False)                                    # power cut right after the pass: no close, no checkpoint
assert set(st.hidden) == full and st.hidden.pending() == 0 and st.hidden.checked == 0, "a pass that ended is not repeated"
st.close()
print("a pass half way survives pause, restart, compaction and crash: OK")

# ---- hidden.json of <= 5.11: complete for the same rules; kept while the pass runs again for others
def old_file(ids, **kw):
    s = Store(d, indexing=False)
    act = [r for r in s.hidden.rules if r.enabled]
    h = {"sig": rulescan._old_sig([r.matcher for r in act]), "n": s.cols.n, "hidden": {ih: list(s.hidden.get(ih)) for ih in ids}}
    s.close()
    os.remove(os.path.join(d, "hidden.bin"))
    json.dump({**h, **kw}, open(os.path.join(d, "hidden.json"), "w"))
old_file(full)
st = Store(d, indexing=False)
assert set(st.hidden) == full and st.hidden.pending() == 0 and st.hidden.checked == 0
st.close()
assert not os.path.exists(os.path.join(d, "hidden.json")) and os.path.exists(os.path.join(d, "hidden.bin"))
some = set(sorted(full)[:20])
old_file(some, sig="other")
st = Store(d, indexing=False)
assert set(st.hidden) == some and st.hidden.pending() == 2 * st.cols.n, "still hidden while the pass runs again"
st.close()
print("hidden.json of 5.11 read once: OK")

# ---- the service: word rules read only what the index has; the thread keeps the pace and gives way; preview is short
rulescan.START_NOW, rulescan.BURST = 0, 0
st = Store(d)
assert st.wait_index(30)
st.hidden.rate = 20000
assert st.hidden.settle(30) and set(st.hidden) == full
k0 = st.hidden.checked
w = rule(st, "alpha", "name", "word")
alphas = want(N, alpha, gone=dead) | {H(N + 24)}                 # 3024 = 7 * 432
assert st.hidden.settle(10) and st.hidden.checked - k0 == len(alphas), st.hidden.checked - k0
assert {st.cols.ih_hex(x) for x in st.hidden.docs(w)} == alphas
st.hidden.rate, st.hidden.load = 1000, lambda: 0.1
assert st.hidden._allowed() == 500, "half at most, however busy"
k0, t0 = st.hidden.checked, time.monotonic()
s = rule(st, "x1", "files", "substring")
time.sleep(1.0)
k = st.hidden.checked - k0
assert 100 <= k <= 700 * (time.monotonic() - t0) + 100, k
rows, scan = st.hidden.status()
assert 0 < rows[s]["progress"] < 1 and 1 <= scan["eta_s"] <= 30, (rows[s], scan)
st.rules.delete(s); st.hidden.sync()
m = Matcher({"id": "p", "term": "secretfile", "scope": "files", "mode": "substring"})
p = st.hidden.preview(m)
assert not p["partial"] and p["count"] == p["already_hidden"] == len(want(N, secret, gone=dead)) + 4 and len(p["sample"]) == 20, p
rulescan.PREVIEW_S = 0.01
p = st.hidden.preview(m)
assert p["partial"] and p["scanned"] < p["total"] == st.live_count and p["estimate"] > p["count"], p
st.close()
print("index candidates, pace, busy Store, progress, preview: OK")

# ---- the quick check of all the paths at once gives the same as path by path
P = ["Foo/BAR baz.mkv", "Straße/Ünï.txt", "x/foo", "bar/y"]
for mode, term, hit in (("substring", "bar b", True), ("substring", "foo bar", False), ("word", "foo bar", True), ("word", "foo y", False),
                        ("word", "uni txt", True), ("regex", "^bar", True), ("substring", "zz", False)):
    m = Matcher({"id": "q", "term": term, "scope": "files", "mode": mode})
    assert bool(evaluate([m], "", P)) == hit == any(m.test(*_prep(x)) for x in P), (mode, term)
print("ALL OK (rulescan)")
