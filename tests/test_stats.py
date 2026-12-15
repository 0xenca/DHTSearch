"""Tests for stats.py: HyperLogLog, multi-resolution aggregation, persistence and migration."""
import json, os, sys, tempfile, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import stats as S
from stats import HLL, Stats

# --- HyperLogLog: accuracy and persistence
h = HLL()
for i in range(200_000): h.add(f"10.{i >> 16}.{(i >> 8) & 255}.{i & 255}:{6881 + i % 7}")
est = h.count(); err = abs(est - 200_000) / 200_000
assert err < 0.03, (est, err)
before = h.count(); h._cache = (0, 0)
for i in range(1000): h.add(f"10.0.0.{i % 200}:{6881 + (i % 200) % 7}")   # the SAME strings: must not inflate
assert h.count() == before
est = h.count()
h2 = HLL.from_b64(h.to_b64()); h2._cache = (0, 0)
assert h2.count() == est or abs(h2.count() - est) <= 1
small = HLL()
for i in range(500): small.add(f"x{i}")
assert abs(small.count() - 500) <= 15, small.count()
print(f"HLL: 200,000 unique -> estimated {est} ({err:.2%} error) | 500 -> {small.count()} | serialized size {len(h.to_b64())//1024} KiB: OK")

# --- multi-resolution history + persistence across 'restarts'
d = tempfile.mkdtemp()
t0 = int(time.time()) - 3 * 86400 - 1500
st = Stats(d)
for i in range(3 * 8640):                                            # 3 days of points every 10 s
    t = t0 + i * 10
    st.tiers["raw"].append({"t": t})                                 # (trimmed to 24 h in _trim_raw)
    p = {"t": t, "rx_bps": 1000 + (i % 100), "tx_bps": 500, "torrents": i // 10, "hashes": i * 3, "ok": i // 20, "fail": i // 5}
    for name, step, keep in S.TIERS[1:]:
        out = st._agg[name].add(p)
        if out:
            st.tiers[name].append(out); st._append_file(name, out)
st.tiers["raw"].clear()
now = int(time.time())
for i in range(100):                                                 # and the last 1000 s in raw via the public API
    st.record_point({"t": now - 1000 + i * 10, "rx_bps": 2000, "torrents": 5000 + i, "peers": 3})
st.add_traffic(10_000_000, 4_000_000)
for i in range(1000): st.note_peer(f"1.2.{i // 250}.{i % 250}")
st.counters["hashes_new"] = 12345
st.close()
files = sorted(os.listdir(d)); print("files:", files)
assert {"stats.json", "history_raw.jsonl", "history_m5.jsonl"} <= set(files) and "history_h1.jsonl" not in files
open(os.path.join(d, "history_h1.jsonl"), "w").write('{"t": 1}\n')          # a 4.4 install: retired on the next start

st2 = Stats(d)                                                       # 'restart'
snap = st2.snapshot()
assert st2.counters["hashes_new"] == 12345
assert snap["rx_bytes"] == 10_000_000 and snap["tx_bytes"] == 4_000_000, snap
assert snap["sessions"] == 2 and snap["first_start"] == st.life["first_start"]
assert abs(snap["peers_unique"] - 1000) <= 30, snap["peers_unique"]
assert snap["uptime_total"] >= 0
cov = snap["coverage"]; print("coverage after restart:", {k: v["points"] for k, v in cov.items()})
assert cov["raw"]["points"] >= 100 and cov["m5"]["points"] > 500 and "h1" not in cov
assert not os.path.exists(os.path.join(d, "history_h1.jsonl")), "the 1 h · 2 years history is retired"
# ranges: 1 h -> raw, 7 d -> m5; anything longer is capped at 30 days; never more than ~600 points
for secs, tier in ((3600, "raw"), (7 * 86400, "m5"), (90 * 86400, "m5")):
    pts = st2.get_history(secs)
    assert st2.tier_for(secs) == tier and 0 < len(pts) <= 620, (secs, len(pts))
    assert all(pts[i]["t"] <= pts[i + 1]["t"] for i in range(len(pts) - 1))
m5 = st2.get_history(3 * 86400)
assert all("ok" in p and "rx_bps" in p for p in m5[:50])
print("ranges and tiers: OK")

# --- aggregation: gauges = mean, cumulative = last value
a = S._Agg(300)
outs = [a.add({"t": 600 + i, "rx_bps": 100 * (k % 2), "torrents": i}) for k, i in enumerate(range(0, 300, 10))]
out = a.add({"t": 900, "rx_bps": 1, "torrents": 999})
assert out and out["rx_bps"] == 50.0 and out["torrents"] == 290 and out["t"] == 750, out
print("aggregation (mean/last): OK")

# --- clock going backwards: history stays monotonic
d3 = tempfile.mkdtemp(); c = Stats(d3); base = int(time.time())
c.record_point({"t": base, "peers": 1}); c.record_point({"t": base + 10, "peers": 1}); c.record_point({"t": base - 500, "peers": 1})
ts = [p["t"] for p in c.tiers["raw"]]
assert ts == sorted(ts), ts
print("clock going backwards: OK")

# --- downsample does not join points across a gap
pts = [{"t": 1000 + i * 10, "rx_bps": 1} for i in range(100)] + [{"t": 5000 + i * 10, "rx_bps": 9} for i in range(100)]
ds = S.downsample(pts, 20, 10)
assert len(ds) <= 30
assert all(p["rx_bps"] in (1.0, 9.0) for p in ds), [p["rx_bps"] for p in ds]      # no mixed 1↔9 average
print("downsample respects gaps: OK")

# --- migration: OLD stats.json (history + counters + first_start inside)
d2 = tempfile.mkdtemp()
old_hist = [{"t": now - 5000 + i * 10, "rx_bps": 7, "torrents": i, "hashes": i * 2} for i in range(400)]
json.dump({"history": old_hist, "counters": {"hashes_new": 999, "metadata_ok": 50}, "sources": {"bep51": 10}, "first_start": now - 86400}, open(d2 + "/stats.json", "w"))
m = Stats(d2)
assert m.counters["hashes_new"] == 999 and m.life["first_start"] == now - 86400
assert len(m.tiers["raw"]) == 400 and len(m.tiers["m5"]) >= 10, (len(m.tiers["raw"]), len(m.tiers["m5"]))   # backfill from raw
print(f"old stats.json migration: raw={len(m.tiers['raw'])} m5(backfill)={len(m.tiers['m5'])}: OK")
# --- long range right after upgrading (m5/h1 empty): completed with the finer tier, not empty
d4 = tempfile.mkdtemp(); f = Stats(d4)
b = int(time.time()) - 2000
for i in range(200): f.record_point({"t": b + i * 10, "torrents": i, "peers": 1})
f.tiers["m5"].clear()
assert len(f.get_history(7 * 86400)) > 100 and len(f.get_history(90 * 86400)) > 100
# tier mix: m5 up to 1000 s ago + recent raw -> no duplicate of the same instant
f.tiers["m5"].extend({"t": b - 5000 + i * 300, "peers": 2, "torrents": 0} for i in range(20))
h = f.get_history(7 * 86400, max_points=10_000); ts = [p["t"] for p in h]
assert ts == sorted(ts) and len(ts) == len(set(ts)) and h[0]["t"] < b, (ts[:3], len(ts))
print("long ranges with incomplete tiers: OK")
# --- repair: ALREADY migrated stats.json with only 8 min of life but a 10 s history of almost 18 h
d5 = tempfile.mkdtemp(); nowr = int(time.time())
json.dump({"counters": {}, "sources": {}, "first_start": nowr - 18 * 3600, "life": {"first_start": nowr - 18 * 3600, "uptime_s": 480.0, "sessions": 1,
           "rx_bytes": 284_000_000, "tx_bytes": 62_000_000}}, open(d5 + "/stats.json", "w"))
json.dump([{"t": nowr - 64000 + i * 10, "rx_bps": 20000, "tx_bps": 5000} for i in range(6400)], open(d5 + "/history_raw.json", "w"))
r = Stats(d5); r.close()
assert 60000 < r.life["uptime_s"] < 66000, r.life["uptime_s"]
assert 1.2e9 < r.life["rx_bytes"] < 1.3e9 and r.life["tx_bytes"] > 3e8, (r.life["rx_bytes"], r.life["tx_bytes"])
up1 = r.life["uptime_s"]; r2 = Stats(d5); assert r2.life["repaired"] and abs(r2.life["uptime_s"] - up1) < 5     # once only
# fresh install: untouched
d6 = tempfile.mkdtemp(); n = Stats(d6); assert n.life["uptime_s"] == 0
print("uptime/traffic repair after migration: OK")

# --- 4.5: availability over the last 30 days (runs), not since the first start
D = 86400
up, span, down = S.uptime_window([[0, 10 * D], [12 * D, 40 * D]], 0, 0, 40 * D)
assert span == 30 * D and up == 28 * D and down == [[10 * D, 12 * D, 2 * D]], (up, span, down)
up, span, down = S.uptime_window([[0, 5 * D], [40 * D, 70 * D]], 0, 0, 70 * D)
assert up == span == 30 * D and down == [], "a long planned stop older than 30 days is forgotten"
up, span, down = S.uptime_window([[100, 200]], 100, 100, 500)
assert span == 400 and up == 100 and down == [[200, 500, 300]]
assert S.uptime_window([], 0, 50 * D, 50 * D + 3600)[1] == 3600, "before the runs are known nothing is counted"
assert S.merge_runs([[5, 9], [0, 4], [8, 20]], gap=1) == [[0, 20]]
assert S.runs_from_points([1000, 1300, 1600, 5000, 5300], 300, 600) == [[850, 1750], [4850, 5450]]
# upgrade from 4.4: runs rebuilt from the 5-min history (a stop = a gap of > 10 min)
d7 = tempfile.mkdtemp(); now7 = int(time.time())
pts = [now7 - 20 * D + i * 300 for i in range(int(5 * D / 300))] + [now7 - 10 * D + i * 300 for i in range(int(10 * D / 300) - 2)]
with open(d7 + "/history_m5.jsonl", "w") as fh:
    for t in pts: fh.write(json.dumps({"t": t, "peers": 1}) + "\n")
json.dump({"counters": {}, "sources": {}, "first_start": now7 - 60 * D,
           "life": {"first_start": now7 - 60 * D, "uptime_s": 50 * D, "sessions": 3, "repaired": True}}, open(d7 + "/stats.json", "w"))
u = Stats(d7); sn = u.snapshot()
assert u.life["runs_since"] == now7 - 20 * D, "known since the oldest 5-min point"
assert abs(sn["window_30d"] - 20 * D) < 60 and abs(sn["uptime_30d"] - 15 * D) < 3600, sn
assert sn["outages_30d"] == 2 and abs(max(x[2] for x in sn["downtimes_30d"]) - 5 * D) < 3600, sn["downtimes_30d"]   # + the upgrade restart
assert 70 < sn["availability_30d"] < 80, sn["availability_30d"]
u.close(); u2 = Stats(d7, session=False)
assert u2.life["sessions"] == 4 and u2.life["runs"] == json.load(open(d7 + "/stats.json"))["life"]["runs"], "offline tools add nothing"
# a running session extends its run; a suspension (> 120 s without a tick) starts a new one
d8 = tempfile.mkdtemp(); w = Stats(d8); r0 = list(w.life["runs"][-1])
w._last_tick -= 30; w.tick(); assert len(w.life["runs"]) == 1 and w.life["runs"][-1][1] >= r0[1]
w._last_tick -= 600; w.tick(); assert len(w.life["runs"]) == 2
w.close(); assert json.load(open(d8 + "/stats.json"))["life"]["runs"], "persisted in stats.json"
print("availability over 30 days, downtimes, rebuild from the 5-min history, sessions/suspensions: OK")

# --- 5.5: totals of the last 30 days (daily marks of the counters + daily HLLs), not since the first start
d9 = tempfile.mkdtemp(); w9 = Stats(d9); now9 = time.time()
assert len(w9.days) == 1 and abs(w9.days[0]["t"] - now9) < 5, "first start of 5.5: the window starts now"
w9.counters["metadata_ok"] += 7; w9.sources["bep51"] += 3; w9.add_traffic(1000, 500)
w9.note_node("192.0.2.1:6881"); w9.note_node("192.0.2.2:6881"); w9.note_node("192.0.2.1:6881"); w9.note_peer("198.51.100.7")
win9 = w9.window_30d()
assert win9["counters"] == {"metadata_ok": 7} and win9["sources"] == {"bep51": 3} and win9["days"] < 0.01, win9
assert (win9["rx_bytes"], win9["tx_bytes"], win9["nodes_unique"], win9["peers_unique"]) == (1000, 500, 2, 1), win9
w9.counters["metadata_ok"] += 1
assert w9.window_30d()["counters"]["metadata_ok"] == 7, "cached for 30 s"
w9.close()
w9b = Stats(d9); w9b._win_cache = (0.0, None)
assert len(w9b.days) == 1 and w9b.window_30d()["counters"] == {"metadata_ok": 8} and w9b.window_30d()["nodes_unique"] == 2, \
    "marks and daily HLLs survive a restart (stats.json keys days / hll_days)"
w9b.close()
# marks older than the window are dropped; the oldest mark inside it is the base; daily HLLs are united
D9 = 86400; t9 = int(time.time()); day9 = t9 // D9
h_old, h_a, h_b = HLL(S.DAY_HLL_P), HLL(S.DAY_HLL_P), HLL(S.DAY_HLL_P)
h_old.add("203.0.113.9:1"); h_a.add("203.0.113.1:1"); h_b.add("203.0.113.2:1"); h_b.add("203.0.113.1:1")
e = HLL(S.DAY_HLL_P).to_b64()
json.dump({"counters": {"x": 60, "y": 5}, "sources": {"get_peers": 9}, "first_start": t9 - 90 * D9,
           "life": {"first_start": t9 - 90 * D9, "uptime_s": 80 * D9, "rx_bytes": 900, "tx_bytes": 90, "repaired": True},
           "days": [{"t": t9 - 40 * D9, "c": {"x": 1}, "s": {}, "rx": 0, "tx": 0},
                    {"t": t9 - 29 * D9, "c": {"x": 10, "y": 9}, "s": {"get_peers": 4}, "rx": 100, "tx": 10},
                    {"t": t9 - D9, "c": {"x": 50}, "s": {}, "rx": 800, "tx": 80}],
           "hll_days": {str(day9 - 40): [h_old.to_b64(), e], str(day9 - 3): [h_a.to_b64(), e], str(day9 - 1): [h_b.to_b64(), e]}},
          open(d9 + "/stats.json", "w"))
w10 = Stats(d9); wn = w10.window_30d()
assert [int(m["t"]) for m in w10.days][:2] == [t9 - 29 * D9, t9 - D9] and len(w10.days) == 3, "the 40-day-old mark is gone; today's added"
assert wn["counters"] == {"x": 50} and wn["sources"] == {"get_peers": 5} and 28.9 < wn["days"] < 29.1, wn
assert (wn["rx_bytes"], wn["tx_bytes"]) == (800, 80) and wn["nodes_unique"] == 2, ("union of the daily HLLs inside the window", wn)
assert day9 - 40 not in w10.day_hll and day9 in w10.day_hll, "daily HLLs older than 30 days are dropped"
w10.close()
# offline tools (session=False) keep the marks and add none
w11 = Stats(d9, session=False); assert len(w11.days) == 3 and w11.window_30d()["counters"] == {"x": 50}; w11.close()
assert len(json.load(open(d9 + "/stats.json"))["days"]) == 3
u = HLL.union([h_a, h_b], S.DAY_HLL_P); assert u.count() == 2 and HLL.union([], 14).count() == 0
print("last 30 days: marks, window, daily unique nodes/peers, persistence: OK")
print("ALL OK (stats)")
