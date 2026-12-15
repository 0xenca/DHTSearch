"""4.12: compaction (compact.py): the data rewritten without the deleted torrents keeps everything of the live ones;
failures leave the data as it was; the admin panel's request is run at the start. No network."""
import hashlib, os, sys, tempfile, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import compact
import store as S
import tools
from store import Store

def H(i): return hashlib.sha1(f"c{i}".encode()).hexdigest()
now = int(time.time())
N = 60


def build(d):
    st = Store(d, index_background=False)
    for i in range(N):
        files = [(f"dir/movie {i}.mkv", 10_000 + i), (f"dir/subs {i}.srt", 100)]
        st.save_torrent(H(i), {"name": f"compact test {i} {'alpha' if i % 2 else 'beta'}", "size": 10_100 + i, "files": files,
                               "piece_length": 16384, "trackers": ["udp://t.example:1/announce"], "comment": f"c{i}"})
        for k in range(i % 4):
            det = {"at": now - 1000 + k, "tr": [{"u": "udp://t.example:1/announce", "s": i, "l": k}], "cs": k, "cp": 1, "ci": k + 1,
                   "dht": 2, "md": 0}
            st.update_health(H(i), i, k, "scrape", 1, detail=det, at=now - 1000 + k)
    st.update_light({H(5): (7, 3, 2)}, at=now - 10)
    for i in range(0, N, 3):                                 # a third deleted
        assert st.delete(H(i))
    st.wait_index(30)
    st.close()


def snapshot(d):
    st = Store(d, indexing=False, session=False)
    out = {}
    for i in range(N):
        r = st.get(H(i))
        if r is not None:
            r.pop("next_check_at", None)
            out[H(i)] = r
    st.close()
    return out


def files(d):
    return {n: os.path.getsize(os.path.join(d, n)) for n in compact.REPLACED if os.path.exists(os.path.join(d, n))}


d = tempfile.mkdtemp()
build(d)
before = snapshot(d)
assert len(before) == N - len(range(0, N, 3)) and before[H(1)]["name"] == "compact test 1 alpha"
sizes0 = files(d)

# ---- not enough disk: nothing changes
real_du = compact.shutil.disk_usage
compact.shutil.disk_usage = lambda p: real_du(p)._replace(free=0)
try:
    compact.compact(d)
    raise AssertionError("should have refused")
except OSError as e:
    assert "free disk" in str(e)
finally:
    compact.shutil.disk_usage = real_du
assert files(d) == sizes0 and not os.path.exists(os.path.join(d, compact.WORK)) and snapshot(d) == before

# ---- the result does not check out: the previous files are put back
real_store = S.Store
calls = [0]
class BadCheck(real_store):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        calls[0] += 1
        if calls[0] == 2:                                    # the store opened to check the result
            self.live_count += 1
S.Store = BadCheck
try:
    compact.compact(d)
    raise AssertionError("should have failed")
except ValueError as e:
    assert "instead of" in str(e)
finally:
    S.Store = real_store
assert not os.path.exists(os.path.join(d, compact.OLD)) and not os.path.exists(os.path.join(d, compact.WORK))
assert snapshot(d) == before, "data restored"
print("refuses without disk; a bad result puts the previous files back: OK")

# ---- the real thing
rep = tools.main(["compact", "--data", d, "--force"])
assert rep["result"] == "ok" and rep["live"] == len(before) and rep["deleted"] == 20, rep
after = snapshot(d)
assert after.keys() == before.keys()
for ih in before:
    assert after[ih] == before[ih], (ih, {k: (before[ih][k], after[ih].get(k)) for k in before[ih] if before[ih][k] != after[ih].get(k)})
sizes1 = files(d)
assert sizes1["meta.log"] < sizes0["meta.log"] and sizes1["names.dat"] < sizes0["names.dat"], (sizes0, sizes1)
assert not os.path.exists(os.path.join(d, compact.OLD)) and compact.last_report(d)["result"] == "ok"
st = Store(d, index_background=False)                       # the index is rebuilt from scratch
st.wait_index(30)
assert st.cols.n == len(before) and st.live_count == len(before)
res = st.search({"q": "alpha", "per_page": 50})
names = {r["name"] for r in res["results"]}
assert names and all("alpha" in n for n in names), names
assert st.get(H(0)) is None and st.get(H(3)) is None
st.close()
rep2 = compact.compact(d)
assert rep2["result"].startswith("nothing to compact"), rep2
print("compaction keeps every field, history and breakdown, frees disk, index rebuilt, idempotent: OK")

# ---- requested from the admin panel: run at the start, request removed
st = Store(d, indexing=False, session=False)
st.delete(H(2))
st.close()
compact.request(d)
assert compact.requested(d)
rep3 = compact.run_if_requested(d)
assert rep3["result"] == "ok" and rep3["deleted"] == 1 and not compact.requested(d)
assert compact.run_if_requested(d) is None
assert rep3["by"] == "admin" and compact.last_report(d)["by"] == "admin"
print("compact.request -> run at the start: OK")

# ---- 5.2: tombstones (data/graves/) are not touched by a compaction
st = Store(d, indexing=False, session=False)
st.graves.add([{"ih": H(1000), "name": "gone", "purged_at": now, "cat": 0}])
st.delete(H(4))
st.close()
rep4 = compact.compact(d)
assert rep4["result"] == "ok", rep4
st = Store(d, indexing=False, session=False)
assert st.grave(H(1000))["name"] == "gone" and st.graves.count() == 1
st.close()
print("tombstones survive a compaction: OK")

# ---- 5.2: automatic compaction: threshold, hour, 7 days since the last attempt (failures too), free disk
H4 = time.mktime(time.localtime(now)[:3] + (4, 10, 0, 0, 0, -1))           # today 04:10 local time
est = {"documents": 1000, "deleted": 150}
os.remove(os.path.join(d, compact.LAST))
assert compact.auto_due(d, est, 10, 4, now=H4, free=10 ** 12)[0], "15 % ≥ 10 %, at 04:xx, never compacted"
assert not compact.auto_due(d, est, 0, 4, now=H4, free=10 ** 12)[0], "0 = off"
assert not compact.auto_due(d, est, 20, 4, now=H4, free=10 ** 12)[0], "below the threshold"
assert not compact.auto_due(d, est, 10, 5, now=H4, free=10 ** 12)[0], "not the hour"
assert not compact.auto_due(d, est, 10, 4, now=H4, free=1)[0], "not enough disk"
assert not compact.auto_due(d, {"documents": 0, "deleted": 0}, 10, 4, now=H4, free=10 ** 12)[0]
compact._save_last(d, {"result": "failed", "error": "OSError", "at": int(H4 - 3 * 86400)})
assert not compact.auto_due(d, est, 10, 4, now=H4, free=10 ** 12)[0], "a failure 3 days ago: wait a week"
assert compact.auto_due(d, est, 10, 4, now=H4 + 4 * 86400, free=10 ** 12)[0], "7 days after the failed attempt"
compact.request(d, by="auto")
assert not compact.auto_due(d, est, 10, 4, now=H4 + 4 * 86400, free=10 ** 12)[0], "already requested"
st = Store(d, indexing=False, session=False)
st.delete(H(5))
st.close()
rep5 = compact.run_if_requested(d)
assert rep5["by"] == "auto" and compact.last_report(d)["by"] == "auto" and compact.last_report(d)["at"] >= now
w = compact.next_window(d, est, 10, 4, now=H4 + 30 * 86400)
assert w is not None and time.localtime(w).tm_hour == 4, w
assert compact.next_window(d, est, 0, 4) is None and compact.next_window(d, est, 50, 4) is None
w2 = compact.next_window(d, est, 10, 4, now=now)
assert w2 >= compact.last_report(d)["at"] + compact.AUTO_GAP and time.localtime(w2).tm_hour == 4
print("automatic compaction: threshold, hour, a week between attempts, disk, next window: OK")
print("ALL OK")
