"""tools.py upgrade (run by install.sh with the service stopped): a 4.4 data directory becomes 4.5, idempotently.
Also the background backfill the service does by itself when it starts on 4.4 data without the tool."""
import hashlib, json, os, sys, tempfile, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import numpy as np
import tools
from store import Store

def H(i): return hashlib.sha1(f"u{i}".encode()).hexdigest()
now = int(time.time())
D = 86400


def make_44(d, n=300):
    """A store as 4.4 left it: breakdowns in health.bin, but no confirmed columns, no uptime runs, an h1 history."""
    st = Store(d)
    for i in range(n):
        st.save_torrent(H(i), {"name": f"upgrade test {i}", "size": 1000 + i, "files": [(f"f{i}.bin", 1000 + i)]})
        if i % 10:                                             # every 10th: never probed
            det = {"at": now - i, "tr": [{"u": "udp://t:1/announce", "s": 500, "l": 100}], "cs": i % 4, "cp": i % 3,
                   "ci": (i % 4) + (i % 3), "dht": 0, "md": 1}
            st.update_health(H(i), 500, 100, "scrape", 2, detail=det, at=now - i)
    C = st.cols.c
    C["cseeds"][: st.cols.n] = 0; C["cpeers"][: st.cols.n] = 0; C["conf_at"][: st.cols.n] = 0
    st.conf_backfilled = False
    st.close()                                                 # checkpoint header: conf_backfill = 0
    sj = json.load(open(os.path.join(d, "stats.json")))
    sj["life"].pop("runs", None); sj["life"].pop("runs_since", None)
    sj["life"]["first_start"] = now - 90 * D
    json.dump(sj, open(os.path.join(d, "stats.json"), "w"))
    with open(os.path.join(d, "history_m5.jsonl"), "w") as f:  # 12 days of 5-min points with a 2-day stop in the middle
        for t in list(range(now - 12 * D, now - 7 * D, 300)) + list(range(now - 5 * D, now - 300, 300)):
            f.write(json.dumps({"t": t, "peers": 1}) + "\n")
    with open(os.path.join(d, "history_h1.jsonl"), "w") as f:
        f.write(json.dumps({"t": now - 300 * D, "peers": 1}) + "\n")


d = tempfile.mkdtemp()
make_44(d)
rep = tools.main(["upgrade", "--data", d, "--force"])
assert rep["result"] == "ok" and rep["torrents"] == 300 and not rep["confirmed_already_filled"], rep
assert rep["confirmed_filled"] == 270 and rep["h1_history_removed"], rep
assert not os.path.exists(os.path.join(d, "history_h1.jsonl"))
assert 55 < rep["availability_30d"] < 90 and rep["outages_30d"] >= 1, rep
st = Store(d, indexing=False, session=False)
assert st.conf_backfilled and st.get(H(7))["seeders"] == 3 and st.get(H(7))["peers"] == 1 and st.get(H(7))["claimed_seeders"] == 500
assert st.get(H(4))["state"] == "weak" and st.get(H(12))["state"] == "claimed", "trackers claim 500, nobody was reached"
assert st.get(H(10))["state"] == "unknown" and st.get(H(10))["conf_at"] == 0
life = st.stats.life; runs = [list(r) for r in life["runs"]]; sessions = life["sessions"]
assert abs(life["runs_since"] - (now - 12 * D)) < 3600, life["runs_since"]
st.close()
print("tools.py upgrade: confirmed figures from health.bin, 30-day uptime from the 5-min history, h1 removed: OK")

rep2 = tools.main(["upgrade", "--data", d, "--force"])        # idempotent
assert rep2["confirmed_already_filled"] and rep2["confirmed_filled"] == 0 and not rep2["h1_history_removed"], rep2
sj = json.load(open(os.path.join(d, "stats.json")))
assert sj["life"]["runs"] == runs and sj["life"]["sessions"] == sessions, "a second run changes nothing"
assert tools.main(["upgrade", "--data", tempfile.mkdtemp(), "--force"])["result"].startswith("nothing")
print("tools.py upgrade twice / on an empty directory: nothing changes: OK")

# the service started on 4.4 data WITHOUT the tool: the backfill runs in the background
d2 = tempfile.mkdtemp(); make_44(d2, n=120)
st = Store(d2)
for _ in range(200):
    if st.conf_backfilled:
        break
    time.sleep(0.05)
assert st.conf_backfilled and st.get(H(7))["seeders"] == 3 and st.get(H(11))["seeders"] == 3, st.get(H(7))
assert st.analytics()["checks"]["backfilled"]
st.close()
st = Store(d2, indexing=False, session=False); assert st.conf_backfilled, "the flag is saved in the checkpoint"; st.close()
print("background backfill when the service starts on 4.4 data: OK")
print("ALL OK (upgrade)")
