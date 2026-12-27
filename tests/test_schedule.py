"""Offline tests of the 4.6 re-scan schedule: backoff of unanswered torrents, relative-lateness priority, DHT announce
boost, scan demand and the adaptive share; 5.3 re-scan supply (running re-scans left out of the next pass, batch and
gap as live settings). Run: python tests/test_schedule.py"""
import os, sys, tempfile, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import numpy as np
import records as R
import settings as SET
import store as S
from store import Store

H6, D = 6 * 3600, 86400

# --- pure rules
assert [R.state_interval("claimed", m) for m in (0, 1, 2, 3, 4, 9, 255)] == [12 * 3600, 12 * 3600, D, 2 * D, 3 * D, 3 * D, 3 * D]
assert [R.state_interval("quiet", m) for m in (0, 1, 2, 3, 4, 9)] == [H6, H6, 2 * H6, 4 * H6, 8 * H6, 8 * H6]
assert R.state_interval("alive", 50) == H6 and R.state_interval("weak", 50) == 12 * 3600 and R.state_interval("dead", 9) == 3 * D
assert R.next_miss(0, {"cs": 0, "cp": 0}) == 1 and R.next_miss(4, {"cs": 0, "cp": 1}) == 0 and R.next_miss(255, {}) == 255
assert R.adaptive_share(0.15, 0.40, 20, 1000) == 0.15, "2 %: base"
assert abs(R.adaptive_share(0.15, 0.40, 110, 1000) - 0.275) < 1e-9, "11 %: half way"
assert R.adaptive_share(0.15, 0.40, 770, 1000) == 0.40 and R.adaptive_share(0.15, 0.40, 5, 0) == 0.15
assert R.adaptive_share(0.15, 0.15, 900, 1000) == 0.15, "max = base: fixed share"
assert R.scan_base({"checked_at": 5, "health_at": 9}) == 5 and R.scan_base({"health_at": 9}) == 9
print("rules: backoff 12 h -> 3 d, miss counter, adaptive share: OK")

# --- store: miss counter, vectorized due() = records.refresh_due_at, priorities
st = st1 = Store(tempfile.mkdtemp())                  # st1: the 5.6 intervals check below reuses its torrents
now = int(time.time())
H = lambda i: "%040x" % (0xd00000 + i)
def det(at, cs=0, cp=0):
    return {"at": int(at), "tr": [], "cs": cs, "cp": cp, "ci": cs + cp, "dht": 0, "md": 0}
def mk(i, scans):
    """scans = [(seconds ago, seeders claimed, cs, cp)] oldest first"""
    ih = H(i)
    st.save_torrent(ih, {"name": f"t{i}", "size": 1, "files": [("a.mkv", 1)]})
    for ago, s, cs, cp in scans:
        st.update_health(ih, s, 1 if s else 0, "scrape", 1, at=now - ago, detail=det(now - ago, cs, cp))
    return ih
alive_late = mk(1, [(2 * H6, 9, 3, 0)])                          # alive, 6 h late (interval 6 h): lateness 1.0
claimed_late = mk(2, [(18 * 3600, 50, 0, 0)])                     # claimed miss 1 (12 h), 6 h late: lateness 0.5
claimed_3 = mk(3, [(3 * D, 50, 0, 0), (2 * D, 50, 0, 0), (D, 50, 0, 0)])    # miss 3: every 2 d, scanned 1 d ago: not due
claimed_back = mk(4, [(D, 50, 0, 0), (2 * 3600, 50, 2, 0)])       # reached someone: miss back to 0 (alive now)
quiet_2 = mk(5, [(D, 0, 0, 0), (13 * 3600, 0, 0, 0)])             # quiet miss 2: 12 h, scanned 13 h ago: due
weak_ok = mk(6, [(3600, 4, 0, 2)])
recs = {ih: st.torrents[ih] for ih in (alive_late, claimed_late, claimed_3, claimed_back, quiet_2, weak_ok)}
assert recs[claimed_3]["miss"] == 3 and recs[claimed_back]["miss"] == 0 and recs[quiet_2]["miss"] == 2 and recs[weak_ok]["miss"] == 0
assert R.health_state(recs[claimed_back]) == "alive" and R.health_state(recs[claimed_3]) == "claimed"
docs = np.array([st.doc(ih) for ih in recs])
due = st.due(docs)
for ih, d in zip(recs, due.tolist()):
    assert d == R.refresh_due_at(recs[ih]), (ih, d, R.refresh_due_at(recs[ih]))
assert int(st.due(np.array([st.doc(claimed_3)]))[0]) == now - D + 2 * D
print("miss counter and due() = records.refresh_due_at (with backoff): OK")

# 5.2: "dead" comes from alive_at (no tracker streak): records.health_state(rec, now) = store.states(docs, now), due() too
dd = mk(7, [(5 * 3600, 0, 0, 0), (4 * 3600, 0, 0, 0), (3 * 3600, 0, 0, 0)])           # 3 empty scans (miss 3)
q2 = mk(8, [(4 * 3600, 0, 0, 0), (3 * 3600, 0, 0, 0)])                                # 2 empty scans (miss 2)
for ih in (dd, q2):
    st.torrents[ih]["alive_at"] = now - 8 * D
both = {ih: st.torrents[ih] for ih in (dd, q2, alive_late, claimed_3)}
bdocs = np.array([st.doc(ih) for ih in both])
for t in (now, now - D, now - 8 * D + R.DEAD_AFTER - 1, now + 30 * D):
    got = [R.STATES[c] for c in st.states(bdocs, t).tolist()]
    assert got == [R.health_state(both[ih], t) for ih in both], (t, got)
    assert st.due(bdocs, now=t).tolist() == [R.refresh_due_at(both[ih], t) for ih in both], t
assert R.health_state(both[dd], now) == "dead" and R.health_state(both[q2], now) == "quiet"
assert R.health_state(both[dd], now - 8 * D + R.DEAD_AFTER - 1) == "quiet", "less than 7 days without life"
print("dead = 7 days without life + 3 empty scans; store.states = records.health_state at any time: OK")

key = dict(zip(recs, st.scan_priority(docs, now).tolist()))
assert abs(key[alive_late] - 1.0) < 0.01 and abs(key[claimed_late] - 0.5) < 0.01, key
assert key[claimed_3] < 0 and key[weak_ok] < 0 and key[quiet_2] >= 0
order = []
while True:
    ih = st.next_refresh()
    if ih is None: break
    order.append(ih); st.cols.c["checked_at"][st.doc(ih)] = now          # (as if scanned)
assert order[0] == alive_late and order.index(alive_late) < order.index(claimed_late), order
assert claimed_3 not in order and weak_ok not in order
print("relative lateness: alive 6 h late before unconfirmed 6 h late; not-due ones wait: OK")

# --- a torrent announced in the DHT after its last scan (≥ 1 h ago) jumps ahead; alive/weak and fresh scans do not
st2 = Store(tempfile.mkdtemp())
st, now = st2, int(time.time())
a = mk(10, [(3 * 3600, 50, 0, 0)])                                # claimed miss 1, scanned 3 h ago: due in 9 h
b = mk(11, [(3 * 3600, 50, 0, 0)])
c = mk(12, [(1800, 50, 0, 0)])                                    # scanned 30 min ago
w = mk(13, [(3 * 3600, 4, 0, 1)])                                 # weak
assert st2.next_refresh() is None
for ih in (a, c, w):
    st2.add_hash(ih, "announce", prio=True)
st2.add_hash(b, "get_peers")                                      # searching for it is not being in the swarm
k = dict(zip((a, b, c, w), st2.scan_priority(np.array([st2.doc(x) for x in (a, b, c, w)]), time.time()).tolist()))
assert k[a] > 0 and k[b] < 0 and k[c] < 0 and k[w] < 0, k
st2._due_next = 0
assert st2.next_refresh() == a and st2.next_refresh() is None
assert st2.full(st2.doc(a))["ann_at"] >= now
print("DHT announce boost (only after ≥ 1 h, not for alive/weak, not for get_peers): OK")

# --- scan demand in the analytics: Σ 3600 / interval
an = st2.analytics()["checks"]
exp = 3600 / (12 * 3600) * 3 + 3600 / (12 * 3600)               # 3 claimed miss 1 + 1 weak
assert an["demand_per_h"] == int(round(exp)), (an["demand_per_h"], exp)
assert "rate_per_h" in an and "light_scans" in an
st3 = Store(tempfile.mkdtemp()); st, now = st3, int(time.time())
for i in range(60):
    mk(100 + i, [(3600, 9, 2, 0)])                                # 60 alive: 10 scans/h
for i in range(48):
    mk(200 + i, [(3600, 0, 0, 0), (1800, 0, 0, 0), (900, 0, 0, 0), (300, 0, 0, 0), (60, 0, 0, 0)])   # quiet miss 5: 48 h
an = st3.analytics()["checks"]
assert an["demand_per_h"] == 11, an["demand_per_h"]
print("scan demand per hour (with backoff): OK")

# --- 5.3: the re-scan supply. Re-scans handed out stay overdue until their result: the next passes leave them out
st4 = Store(tempfile.mkdtemp()); st, now = st4, int(time.time())
late = [mk(300 + i, [(2 * H6, 9, 3, 0)]) for i in range(10)]     # 10 alive torrents 6 h late: all due
st4.set_rescan(rescan_batch=4, rescan_refill_s=30)
got = [st4.next_refresh() for _ in range(4)]
assert None not in got and len(set(got)) == 4, got
assert st4.next_refresh() is None, "a pass lines up 4; the next pass waits rescan_refill_s"
s4 = st4.rescan_stats()
assert (s4["rescan_out"], s4["rescan_lined_up"], s4["rescan_batch"], s4["rescan_refill_s"], s4["rescan_pass_picked"]) == \
    (4, 0, 4, 30, 4), s4
st4._due_next = 0                                                  # 30 s later: the 4 running ones are left out
nxt = [st4.next_refresh() for _ in range(4)]
assert None not in nxt and not set(nxt) & set(got), (got, nxt)
assert st4.overdue_n == 10, "running re-scans still count as overdue (adaptive share)"
st4.update_health(got[0], 9, 0, "scrape", 1, detail=det(time.time(), 3, 0))   # its result: no longer running
st4.defer_refresh(got[1])                                                       # could not start: no longer running
assert st4.rescan_stats()["rescan_out"] == 6
st4._due_next = 0
rest = [st4.next_refresh() for _ in range(3)]
assert sorted(rest[:2]) == sorted(set(late) - set(got) - set(nxt)) and rest[2] is None, rest
for d in list(st4._due_out):                                       # results that never came (a worker died)
    st4._due_out[d] -= S.RESCAN_OUT_TTL + 1
st4.set_rescan(rescan_batch=50)                                    # live: the next pass is at once and uses it
again = {st4.next_refresh() for _ in range(10)} - {None}
assert again == set(got[2:]) | set(nxt) | set(rest[:2]), again
assert st4.rescan_stats()["rescan_out"] == 8 and st4.rescan_stats()["rescan_batch"] == 50
print("re-scan supply: running ones left out until result / defer / TTL; batch and gap applied live: OK")

# the settings (Admin → Settings → Health scans): validated, live, reach the Store
for k, lo, hi in (("rescan_batch", 256, 50000), ("rescan_refill_s", 1, 60)):
    sp = SET.SPEC[k]
    assert (sp["apply"], sp["env"], sp["group"], sp["min"], sp["max"]) == ("live", None, "Health scans", lo, hi), sp
    assert SET.check(k, lo)[1] is None and SET.check(k, hi + 1)[1]
mgr = SET.Manager(tempfile.mkdtemp(), {}, {}, hooks={"store": lambda: st4}, ai_unit={})
mgr.update({"rescan_batch": 3000, "rescan_refill_s": 2})
assert (st4.rescan_batch, st4.rescan_refill_s) == (3000, 2)
assert st4._due_next == 0.0, "a changed setting starts the next pass at once"
print("settings rescan_batch / rescan_refill_s (live, Store.set_rescan): OK")

# 5.6: re-scan intervals are settings (Admin → Re-scan intervals); due() still = records.refresh_due_at
for k in R.INTERVAL_KEYS:
    sp = SET.SPEC[k]
    assert (sp["apply"], sp["env"], sp["group"]) == ("live", None, "Re-scan intervals") and R.DEFAULT_HOURS[k] == {
        "scan_alive_h": 6, "scan_weak_h": 12, "scan_quiet_h": 6, "scan_claimed_h": 12, "scan_dead_h": 72}[k], sp
assert R.DEFAULT_HOURS["scan_backoff_max_h"] == 72 and SET.check("scan_alive_h", 0)[1] and SET.check("scan_dead_h", 11)[1]
st = st1                                               # (st was reassigned to st3/st4 above)
mgr5 = SET.Manager(tempfile.mkdtemp(), {}, {}, hooks={"store": lambda: st}, ai_unit={})
st._due_next = 99.0
mgr5.update({"scan_alive_h": 12, "scan_claimed_h": 3, "scan_quiet_h": 2, "scan_backoff_max_h": 10})
assert R.REFRESH_INTERVAL["alive"] == 12 * 3600 and R.BACKOFF_MAX == 10 * 3600 and st._due_next == 0.0
assert [R.state_interval("claimed", m) for m in (1, 2, 3, 4)] == [3 * 3600, 6 * 3600, 10 * 3600, 10 * 3600]
for ih, d in zip(recs, st.due(docs).tolist()):
    assert d == R.refresh_due_at(recs[ih]), (ih, d, R.refresh_due_at(recs[ih]))
assert st.analytics()["checks"]["intervals_h"]["alive"] == 12 and st.analytics()["checks"]["intervals_h"]["backoff_max"] == 10
R.set_intervals(R.DEFAULT_HOURS)
assert R.REFRESH_INTERVAL["alive"] == H6 and R.BACKOFF_MAX == 3 * D
print("re-scan intervals as settings (live), due() = records.refresh_due_at with them: OK")

# 5.6: getpeers_share caps the share of metadata probes taken from the get_peers queue
st6 = Store(tempfile.mkdtemp())
st6.sched = "fixed"                                   # peer, prio, getpeers, other
for i in range(40):
    st6.add_hash("%040x" % (0xe00000 + i), "get_peers")
    st6.add_hash("%040x" % (0xf00000 + i), "bep51")
take = lambda n: [st6.hashes[ih]["qk"] for ih in (st6.next_pending() for _ in range(n)) if ih]
assert take(4) == ["getpeers"] * 4, "1 = no limit (as before 5.6)"
mgr6 = SET.Manager(tempfile.mkdtemp(), {}, {}, hooks={"store": lambda: st6}, ai_unit={})
mgr6.update({"getpeers_share": 0.5})
assert st6.getpeers_share == 0.5 and SET.SPEC["getpeers_share"]["group"] == "get_peers hashes"
got = take(8)                                          # 4 of 4 were get_peers: the others until it is back to half
assert got == ["other"] * 5 + ["getpeers", "other", "getpeers"] and st6.counters["getpeers_held"] == 6, got
assert sum(st6._starts) == st6._starts_gp == 6 and len(st6._starts) == 12
mgr6.update({"getpeers_share": 0})
assert take(34) == ["other"] * 34 and len(st6.queues["getpeers"]) == 34
assert st6.next_pending() is None, "nothing else waits: the get_peers queue is held (the slots go to re-scans)"
print("getpeers_share: get_peers probes capped to their share, held otherwise: OK")

# 5.10: failed hashes stay remembered (compactly) after their full state is forgotten; the sampling node travels with a hash
import hashlib
import failmem as FM
fm = FM.FailedMemory(6 * 3600)
hx = lambda i: hashlib.sha1(b"fm%d" % i).hexdigest()
for i in range(3000):
    fm.add(hx(i), 1000.0 + i * 7)                     # spread over ~5.8 h: several slices
assert all(fm.has(hx(i), 1000.0 + 3000 * 7) for i in range(3000)) and len(fm.slices) <= FM.SLICES + 1
assert sum(fm.has(hx(i), 22000.0) for i in range(3000, 6000)) <= 2, "false positives"
assert not fm.has(hx(0), 1000.0 + 6 * 3600) and fm.has(hx(2999), 1000.0 + 6 * 3600), "the oldest slice expires first"
fm.set_ttl(0); fm.add(hx(1), 30000.0)
assert not fm.has(hx(1), 30000.0) and not fm.slices, "0 = off"
SLICE_MAX, FM.SLICE_MAX = FM.SLICE_MAX, 10
fm.set_ttl(3600)
for i in range(500):
    fm.add(hx(i), 5.0)
assert len(fm.slices) == FM.SLICES + 1 and len(fm) == 70, "memory capped whatever arrives"
FM.SLICE_MAX = SLICE_MAX
st7 = Store(tempfile.mkdtemp())
f1, f2 = hx(1), hx(2)
nd1, nd2 = ("1.2.3.4", 6881), ("5.6.7.8", 6881)
assert st7.add_hash(f1, "bep51", node=nd1) and st7.hash_node(f1) == nd1
st7.add_hash(f1, "bep51", node=nd2)
assert st7.hash_node(f1) == nd2 and st7.hash_node(f2) is None, "the latest sample wins"
st7.add_hash(f2, "bep51")
for ih in (f1, f2):
    st7.hashes[ih]["hits"] = 1
    st7.mark_failed(ih)
    assert st7.hashes[ih]["status"] == "failed"
st7._purge_failed(0, time.time())
assert f1 not in st7.hashes and st7.add_hash(f1, "bep51") is False and f1 not in st7.hashes
assert st7.counters["failed_skipped"] == 1
assert st7.add_hash(f1, "announce", prio=True, peer=("1.2.3.4", 5)) and f1 in st7.hashes, "an announce is always taken"
st7.set_failed_retry(0)
assert st7.add_hash(f2, "bep51") and st7.counters["failed_skipped"] == 1, "0 = off, as before 5.10"
print("failed hashes remembered compactly, announces taken, sampling node kept: OK")
print("ALL OK (schedule)")
