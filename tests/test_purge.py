"""4.12: last sign of life (alive_at), the dead-torrent purge and its backfill. No network."""
import hashlib, os, sys, tempfile, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import settings as SET
import tools
from store import DEAD_MISS, Store

def H(i): return hashlib.sha1(f"p{i}".encode()).hexdigest()
now = int(time.time())
D = 86400
Z = {"cs": 0, "cp": 0, "ci": 0, "dht": 0, "md": 0, "tr": []}

d = tempfile.mkdtemp()
st = Store(d, indexing=False, session=False)
for i in range(12):
    st.save_torrent(H(i), {"name": f"purge test {i}", "size": 1000 + i, "files": [(f"f{i}.bin", 1000 + i)]})
C = st.cols.c
doc = {i: st.doc(H(i)) for i in range(12)}
assert all(C["alive_at"][doc[i]] >= now - 5 for i in range(12)), "indexing is a sign of life"

# ---- what counts as a sign of life
x = doc[0]
C["alive_at"][x] = 1
st.update_health(H(0), 0, 0, "scrape", 1, detail=dict(Z, at=now - 50), at=now - 50)
assert C["alive_at"][x] == 1, "a probe that reached nobody and found nothing is not life"
st.update_health(H(0), 0, 0, "scrape", 1, detail=dict(Z, at=now - 40, dht=3), at=now - 40)
assert C["alive_at"][x] == now - 40, "DHT addresses are life"
st.update_health(H(0), 0, 0, "scrape", 1, detail=dict(Z, at=now - 30, ci=1, cp=1), at=now - 30)
assert C["alive_at"][x] == now - 30, "a peer reached is life"
st.update_health(H(0), 4, 0, "scrape", 1, detail=dict(Z, at=now - 20), at=now - 20)
assert C["alive_at"][x] == now - 20, "a tracker claiming a swarm is life"
st.update_light({H(0): (0, 2, 1)}, at=now - 10)
assert C["alive_at"][x] == now - 10, "a batch scrape claiming peers is life"
st.update_light({H(0): (0, 0, 1)}, at=now - 5)
assert C["alive_at"][x] == now - 10
C["alive_at"][x] = 1
st.add_hash(H(0), "sample")
assert C["alive_at"][x] >= now, "a DHT sighting of the infohash is life"
assert st.get(H(0))["alive_at"] >= now

# ---- dead candidates: every condition matters
def dead_like(i, **kw):
    v = dict(alive_at=now - 90 * D, indexed_at=now - 120 * D, checked_at=now - 1 * D, miss=DEAD_MISS)
    v.update(kw)
    for k, val in v.items():
        C[k][doc[i]] = val
for i in range(12):
    dead_like(i, alive_at=now)                                  # alive: never a candidate
dead_like(1)                                                     # dead
dead_like(2)                                                     # dead
dead_like(3, alive_at=now - 30 * D)                              # alive 30 days ago: kept
dead_like(4, indexed_at=now - 10 * D, alive_at=now - 90 * D)     # indexed 10 days ago: kept
dead_like(5, checked_at=now - 100 * D)                           # not scanned since its last sign of life: kept
dead_like(6, miss=DEAD_MISS - 1)                                 # the last scans reached someone: kept
dead_like(7, alive_at=now - 61 * D)                              # 61 days: dead
got = sorted(int(x) for x in st.dead_candidates(60, now))
assert got == sorted([doc[1], doc[2], doc[7]]), got
assert sorted(int(x) for x in st.dead_candidates(100, now)) == [], "100 days: nobody is that dead here"
assert st.purge_dead(0) == 0, "0 days = off"

live0 = st.live_count
st.rules.add("purge test 2", "name", "word"); st.hidden.sync(); st.hidden.run_now()   # hidden by a rule: deleted, but no tombstone
assert st.purge_dead(60, now) == 3
assert st.live_count == live0 - 3 and st.counters["dead_purged"] == 2, "public counter: the hidden one is not in it"
assert st.get(H(1)) is None and st.get(H(7)) is None and st.get(H(3)) is not None
assert st.purge_dead(60, now) == 0, "idempotent"

# ---- 5.2: tombstones (graves.py) are written before deleting
g = st.grave(H(1))
assert g and g["name"] == "purge test 1" and g["size"] == 1001 and g["files"] == 1 and g["purged_at"] == now, g
assert g["alive_at"] == now - 90 * D and g["indexed_at"] == now - 120 * D and g["category"] in ("Other", "Data", "Software"), g
assert st.grave(H(7)) and st.grave(H(2)) is None, "hidden by a rule: 404 like before"
assert st.grave(H(3)) is None, "alive: no tombstone"
assert st.graves.count() == 2 and st.analytics()["tombstones"] == 2
assert sum(v for k, v in st.counters.items() if k.startswith("dead_n_")) == 2
life = sum(v for k, v in st.counters.items() if k.startswith("dead_life_s_"))
assert life == 30 * D + 59 * D, life                             # alive_at - indexed_at of the 2 that count
dead_like(10)                                                    # tombstones cannot be written: nothing deleted
def broken(_recs): raise OSError("disk full")
st.graves.add = broken
assert st.purge_dead(60, now) == 0 and st.get(H(10)) is not None and st.live_count == live0 - 3
del st.graves.add
dead_like(10, alive_at=now)
print("tombstones before deleting (none for hidden ones; nothing deleted if they cannot be written): OK")
est = st.compact_estimate()
assert est["deleted"] == 3 and est["live"] == live0 - 3 and est["reclaim_bytes"] > 0, est
st.close()

st = Store(d, indexing=False, session=False)                     # the deletions are in meta.log: they survive a restart
assert st.get(H(1)) is None and st.get(H(2)) is None and st.live_count == live0 - 3
assert st.alive_backfilled

# ---- backfill (4.11 data): alive_at missing -> columns + the latest breakdown in health.bin; no purge until done
C = st.cols.c
y, z = st.doc(H(8)), st.doc(H(9))
st.update_health(H(9), 0, 0, "scrape", 1, detail=dict(Z, at=now - 3 * D, dht=5), at=now - 3 * D)
C["alive_at"][: st.cols.n] = 0
C["last_seen"][y] = now - 70 * D; C["indexed_at"][y] = now - 80 * D; C["seed_ok_at"][y] = 0; C["ann_at"][y] = 0
C["seeders"][y] = 0; C["peers"][y] = 0; C["cseeds"][y] = 0; C["cpeers"][y] = 0
C["last_seen"][z] = now - 70 * D; C["indexed_at"][z] = now - 80 * D; C["seed_ok_at"][z] = 0; C["ann_at"][z] = 0
C["seeders"][z] = 0; C["peers"][z] = 0; C["cseeds"][z] = 0; C["cpeers"][z] = 0
st.alive_backfilled = False
st.close()
st = Store(d, indexing=False, session=False)
C = st.cols.c
y, z = st.doc(H(8)), st.doc(H(9))
assert not st.alive_backfilled
assert C["alive_at"][y] == now - 70 * D, "columns part: the latest of last_seen / indexed_at…"
assert C["alive_at"][z] == now - 70 * D, "the health.bin part is not done yet"
C["checked_at"][z] = now; C["miss"][z] = DEAD_MISS; C["checked_at"][y] = now; C["miss"][y] = DEAD_MISS
assert st.purge_dead(60, now) == 0, "nothing is purged before the backfill is complete"
st.close()
rep = tools.main(["upgrade", "--data", d, "--force"])
assert rep["result"] == "ok" and rep["alive_filled"] >= 1, rep
st = Store(d, indexing=False, session=False)
C = st.cols.c
y, z = st.doc(H(8)), st.doc(H(9))
assert st.alive_backfilled and C["alive_at"][z] == now - 3 * D, "DHT addresses of the latest probe (health.bin)"
C["checked_at"][z] = now; C["miss"][z] = DEAD_MISS; C["checked_at"][y] = now; C["miss"][y] = DEAD_MISS
assert sorted(int(x) for x in st.dead_candidates(60, now)) == [y]
st.close()
print("alive_at: probes, DHT, trackers, batch scrape, sightings; dead candidates; purge survives restart; backfill: OK")

# ---- setting
assert SET.check("purge_dead_days", 60) == (60, None) and SET.check("purge_dead_days", 0) == (0, None)
assert SET.check("purge_dead_days", 5)[1] and SET.check("purge_dead_days", 4000)[1]
assert SET.SPEC["purge_dead_days"]["apply"] == "live" and SET.SPEC["purge_dead_days"]["env"] == "TS_PURGE_DEAD_DAYS"
mgr = SET.Manager(d, {}, {}, hooks={"store": lambda: st})
mgr.apply_live("purge_dead_days", 30)
assert st.purge_dead_days == 30
print("setting purge_dead_days (0 = off, ≥ 14, live): OK")

# ---- 5.2: a purged torrent indexed again: "revived", its tombstone stays (the page says it came back)
st = Store(d, indexing=False, session=False)                     # tombstones survive a restart
rev0 = st.counters.get("revived", 0)
assert st.grave(H(1))
st.save_torrent(H(1), {"name": "purge test 1", "size": 1001, "files": [("f1.bin", 1001)]})
assert st.counters["revived"] == rev0 + 1 and st.get(H(1)) is not None
assert st.grave(H(1)) is None and st.graves.get(H(1))["purged_at"] == now, "indexed again: no 410, the tombstone stays"
st.close()
print("revived: OK")
print("ALL OK")
