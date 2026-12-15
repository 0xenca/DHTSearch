"""Offline tests of the 4.6 re-scan schedule: backoff of unanswered torrents, relative-lateness priority, DHT announce
boost, scan demand and the adaptive share. Run: python tests/test_schedule.py"""
import os, sys, tempfile, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import numpy as np
import records as R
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
st = Store(tempfile.mkdtemp())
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
print("ALL OK (schedule)")
