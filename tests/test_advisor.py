"""Configuration advice (advisor.py): sizing parity with install.sh, rules, forecast, scaling, auto-tune.
Run: python tests/test_advisor.py"""
import os, re, shutil, subprocess, sys, tempfile
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
import advisor as AD
import settings as SET

NOW = 1_800_000_000

# ---------------------------------------------------------------- sizing: the same formulas as install.sh
if shutil.which("bash"):
    src = open(os.path.join(ROOT, "install.sh")).read()
    block = re.search(r"# --- sizing \(begin.*?\n(.*?)# --- sizing \(end\)", src, re.S).group(1)
    grid = [(c, b, w) for c in (1, 2, 3, 4, 6, 8, 16) for b in (128, 256, 384, 512, 768, 1024, 1536, 2048, 4096) for w in (1, 2, 3, 8)]
    cmd = "\n".join(f"suggest_sizing {c} {b} {w}; auto_workers {c} {b}" for c, b, w in grid)
    out = subprocess.run(["bash", "-c", "set -euo pipefail\n" + block + "\n" + cmd], capture_output=True, text=True, check=True).stdout.split("\n")
    import shards
    for (c, b, w), line, aw in zip(grid, out[0::2], out[1::2]):
        p = AD.suggest_sizing(c, b, w)
        assert line.split() == [str(p["max_probes"]), str(p["connection_speed"]), str(p["connections_limit"])], (c, b, w, line, p)
        assert int(aw) == AD.auto_workers(c, b) == shards.auto_workers(c, b), (c, b, aw)
    print(f"sizing identical in Python and bash for {len(grid)} core/budget pairs: OK")
else:
    print("bash not available: sizing parity skipped")


# ---------------------------------------------------------------- snapshots
def hist(hours=2.0, step=300, scans_h=100.0, idx_h=50.0, cpu=50.0, loop=40.0, rprobes=30.0, mem=300.0, mem_day=0.0,
         torrents=10000, overdue=None):
    pts, n = [], int(hours * 3600 / step)
    for i in range(n + 1):
        t = NOW - (n - i) * step
        el = (t - (NOW - n * step)) / 3600
        pts.append({"t": t, "chk": 1000 + scans_h * el, "torrents": torrents + idx_h * el, "cpu": cpu, "loop_ms": loop,
                    "rprobes": rprobes, "mem_mb": mem + mem_day * el / 24, "overdue": overdue})
    return pts


def snap(**kw):
    s = {"now": NOW, "cores": 4, "mem_limit_mb": 4096, "uptime": 3600, "default_password": False, "trackers": [],
         "analytics": {"torrents": 10000, "checks": {"demand_per_h": 80, "rate_per_h": 90, "coverage": {"overdue": 100}}},
         "live": {"cpu_brake": 1.0, "refresh_share_now": 0.15, "incoming_connections": 5},
         "guard": {"budget_mb": 1024, "anon_mb": 300, "level": "normal", "event_at": 0},
         "settings": {"max_probes": 200, "connection_speed": 160, "connections_limit": 3072, "refresh_share": 0.15,
                      "refresh_share_max": 0.4, "batch_scrape_pps": 2.0, "nopeer_giveup": 30, "mem_budget": 1024},
         "disk": {"free": 50 << 30, "total": 100 << 30, "data": 1 << 30},
         "history": hist()}
    for k, v in kw.items():
        if isinstance(v, dict) and isinstance(s.get(k), dict):
            s[k] = {**s[k], **v}
        else:
            s[k] = v
    return s


def keys(sug):
    return {x["key"]: x for x in sug if x["key"]}


# ---------------------------------------------------------------- measures
m = AD.measures(snap())
assert abs(m["scans_1h"] - 100) < 1e-6 and abs(m["indexed_1h"] - 50) < 1e-6 and abs(m["cpu_pct"] - 12.5) < 1e-6, m
assert m["scans_h"] == m["scans_1h"] and abs(m["per_slot_h"] - 100 / 30) < 1e-6 and m["overdue_frac"] == 0.01
m0 = AD.measures(snap(history=[]))
assert m0["scans_1h"] is None and m0["scans_h"] == 90 and m0["per_slot_h"] == AD.SCAN_SLOT_DEFAULT and m0["mem_slope_day"] is None
print("measures from the history (rates, CPU per core, scans per slot): OK")

# ---------------------------------------------------------------- rules
s = AD.suggest(snap())
assert not keys(s), "a healthy, sized machine gets no setting suggestion: " + str(s)
assert not [x for x in s if x["severity"] == "bad"]
# overdue work and room -> more probes (×1.5, capped by the sizing)
k = keys(AD.suggest(snap(analytics={"torrents": 10000, "checks": {"demand_per_h": 80, "rate_per_h": 90, "coverage": {"overdue": 1500}}})))
assert k["max_probes"]["value"] == 300 and k["max_probes"]["safe"] and k["max_probes"]["current"] == 200, k
k = keys(AD.suggest(snap(settings={"max_probes": 400}, history=hist(scans_h=50))))       # scans below demand
assert k["max_probes"]["value"] == 500, "capped at the sizing for 4 cores"
assert "max_probes" not in keys(AD.suggest(snap(settings={"max_probes": 500}, history=hist(scans_h=50))))
assert "max_probes" not in keys(AD.suggest(snap(history=hist(scans_h=50, cpu=300)))), "CPU 75 % per core: no room"
assert "max_probes" not in keys(AD.suggest(snap(history=hist(scans_h=50, loop=250)))), "slow crawler loop: no room"
assert "max_probes" not in keys(AD.suggest(snap(history=hist(scans_h=50), guard={"anon_mb": 800}))), "memory at 78 %"
# busy -> fewer probes, and nothing is raised
for busy in (dict(live={"cpu_brake": 0.5}), dict(history=hist(cpu=360)), dict(guard={"level": "high"})):
    sg = AD.suggest(snap(settings={"connection_speed": 30}, **busy))
    k = keys(sg)
    assert k["max_probes"]["value"] == 150 and k["max_probes"]["severity"] == "bad" and k["max_probes"]["safe"], busy
    assert "connection_speed" not in k, busy
# sizing of connections
k = keys(AD.suggest(snap(settings={"connection_speed": 30, "connections_limit": 3000})))
assert k["connection_speed"]["value"] == 60 and k["connections_limit"]["value"] == 3072, "attempts ×2 per step, limit straight to the sizing"
# re-scan share: over 20 % overdue for 24 h, share at its max, scans below demand
h24 = hist(hours=24, scans_h=50, overdue=3000)
k = keys(AD.suggest(snap(history=h24, live={"refresh_share_now": 0.4}, settings={"max_probes": 500})))
assert k["refresh_share_max"]["value"] == 0.5, k
assert "refresh_share_max" not in keys(AD.suggest(snap(history=h24, live={"refresh_share_now": 0.3}, settings={"max_probes": 500})))
assert "refresh_share_max" not in keys(AD.suggest(snap(history=hist(hours=24, scans_h=50, overdue=1000), live={"refresh_share_now": 0.4})))
assert "refresh_share_max" not in keys(AD.suggest(snap(history=h24, live={"refresh_share_now": 0.6}, settings={"refresh_share_max": 0.6})))
# switches left off
k = keys(AD.suggest(snap(settings={"batch_scrape_pps": 0, "nopeer_giveup": 0})))
assert k["batch_scrape_pps"]["value"] == 2.0 and k["nopeer_giveup"]["value"] == 30
# memory budget: guard tripped in 24 h, the container allows more -> suggested but never automatic
k = keys(AD.suggest(snap(guard={"event_at": NOW - 3600})))
assert k["mem_budget"]["value"] == 1280 and not k["mem_budget"]["safe"]
assert "mem_budget" not in keys(AD.suggest(snap(guard={"event_at": NOW - 3600}, mem_limit_mb=2048))), "1280 > half of 2048"
assert "mem_budget" not in keys(AD.suggest(snap(guard={"event_at": NOW - 3 * 86400})))
print("suggestions: more/fewer probes, connections, re-scan share, switches, memory budget: OK")

# ---------------------------------------------------------------- advice (no setting)
titles = lambda sg: " | ".join(x["title"] for x in sg if not x["key"])
t = titles(AD.suggest(snap(default_password=True, live={"incoming_connections": 0},
                           trackers=[{"url": "udp://a", "configured": True, "scrape_ok": 2, "scrape_fail": 98, "scrape_rate": 0.02},
                                     {"url": "udp://b", "configured": True, "scrape_ok": 90, "scrape_fail": 10, "scrape_rate": 0.9},
                                     {"url": "udp://c", "configured": True, "scrape_ok": 1, "scrape_fail": 9, "scrape_rate": 0.1}])))
assert "Default admin password" in t and "No incoming connections" in t and "1 tracker(s)" in t, t
assert "No incoming" not in titles(AD.suggest(snap(uptime=60, live={"incoming_connections": 0})))
assert not titles(AD.suggest(snap()))
assert "Disk almost full" in titles(AD.suggest(snap(disk={"free": 1 << 30, "data": 10 << 30}, history=hist(hours=24, idx_h=500))))
assert "Memory growing" in titles(AD.suggest(snap(history=hist(hours=24, mem=300, mem_day=50))))
print("advice: default password, no incoming connections, dead trackers, disk, memory trend: OK")

# ---------------------------------------------------------------- forecast
f = AD.forecast(snap(analytics={"torrents": 10000, "checks": {"demand_per_h": 80, "coverage": {"overdue": 400}}}))
assert f["scans"]["done_h"] == 100 and f["scans"]["needed_h"] == 80 and abs(f["scans"]["catch_up_h"] - 20) < 1e-6, f["scans"]
assert f["scans"]["growing_h"] == 0
f = AD.forecast(snap(history=hist(scans_h=60)))
assert f["scans"]["catch_up_h"] is None and f["scans"]["growing_h"] == 20
f = AD.forecast(snap(history=hist(hours=24, idx_h=100)))
assert abs(f["indexing"]["per_day"] - 2400) < 1e-6 and f["indexing"]["in_30d"] == 10000 + 72000
bpt = (1 << 30) / 10000
assert f["disk"]["bytes_per_torrent"] == int(bpt) and abs(f["disk"]["days_left"] - (50 << 30) / (bpt * 2400)) < 1e-6
f = AD.forecast(snap(history=hist(hours=24, mem=300, mem_day=100)))
assert abs(f["memory"]["slope_mb_day"] - 100) < 1 and abs(f["memory"]["days_to_budget"] - (768 - 300) / f["memory"]["slope_mb_day"]) < 1e-6
assert AD.forecast(snap(history=[]))["disk"]["days_left"] is None
print("forecast: catch-up time, growing backlog, indexing pace, disk days, memory trend: OK")

# ---------------------------------------------------------------- scaling
sc = AD.scaling(snap(analytics={"torrents": 10000, "checks": {"demand_per_h": 80, "coverage": {"overdue": 400}}}))
rows = {r["label"]: r for r in sc["rows"]}
assert list(rows) == ["now", "2 cores", "4 cores (this machine)", "8 cores"], list(rows)
assert rows["now"]["max_probes"] == 200 and rows["now"]["rescan_slots"] == 30 and rows["now"]["scans_h"] == 100
assert rows["8 cores"]["workers"] == 6 and rows["8 cores"]["max_probes"] == 1000, rows["8 cores"]
assert rows["8 cores"]["scans_h"] == int(1000 * 0.15 * 100 / 30) and rows["now"]["workers"] == 1 and rows["2 cores"]["workers"] == 1
assert rows["2 cores"]["catch_up_h"] is not None and rows["8 cores"]["catch_up_h"] < rows["2 cores"]["catch_up_h"]
assert [r["label"] for r in AD.scaling(snap(cores=1))["rows"]][1] == "1 core (this machine)"
print("scaling table (current, 2/4/8 cores, projected scans and catch-up): OK")

# ---------------------------------------------------------------- worker processes
wl = lambda **kw: [dict({"i": i, "port": 6881 + i, "alive": True, "cpu": 40, "cpu_brake": 1.0, "incoming": 3, "uptime": 3600}, **kw)
                   for i in range(3)]
k = keys(AD.suggest(snap(cores=8, settings={"workers": 3}, live={"workers_total": 3, "workers": wl(cpu=95)})))
assert k["workers"]["value"] == 4 and not k["workers"]["safe"], k.get("workers")
assert "workers" not in keys(AD.suggest(snap(cores=8, settings={"workers": 3}, live={"workers_total": 3, "workers": wl()})))
assert "workers" not in keys(AD.suggest(snap(cores=4, settings={"workers": 3}, live={"workers_total": 3, "workers": wl(cpu=95)}))), \
    "already at auto for 4 cores"
assert "workers" not in keys(AD.suggest(snap(cores=8, settings={"workers": 0}, live={"workers_total": 3, "workers": wl(cpu=95)}))), \
    "auto decides by itself"
k = keys(AD.suggest(snap(cores=8, settings={"workers": 3}, live={"workers_total": 3, "workers": wl()}, guard={"level": "high"})))
assert k["workers"]["value"] == 2
k = keys(AD.suggest(snap(cores=4, settings={"workers": 1}, history=hist(cpu=95))))
assert k["workers"]["value"] == 2, "one process using a whole core with cores to spare"
ws = wl(); ws[1].update(incoming=0); ws[2].update(alive=False, error="boom")
t = titles(AD.suggest(snap(live={"workers_total": 3, "workers": ws, "dispatch_ms": 400})))
assert "No incoming connections on port 6882" in t and "1 worker process(es) down" in t and "bottleneck" in t, t
assert AD.suggest_sizing(8, 1024, 6)["max_probes"] == 1000 and AD.suggest_sizing(8, 1024)["max_probes"] == 600
print("worker processes: more/fewer workers, closed ports per worker, workers down, store bottleneck: OK")


# ---------------------------------------------------------------- auto-tune
class FakeMgr:
    def __init__(self, values): self.values = dict(values); self.calls = []
    def effective(self, k): return self.values.get(k)
    def all_effective(self): return dict(self.values)
    def update(self, ch, who=""): self.calls.append((who, ch)); self.values.update(ch)


class Brake: factor = 1.0
class Cr: brake = Brake()
class Guard: level = 0


d = tempfile.mkdtemp()
mgr = FakeMgr({**snap()["settings"], "autotune": False, "connection_speed": 30, "batch_scrape_pps": 0})
cr, guard = Cr(), Guard()
adv = AD.Advisor({"settings": lambda: mgr, "crawler": lambda: cr, "guard": lambda: guard, "data_dir": d})
over = {"analytics": {"torrents": 10000, "checks": {"demand_per_h": 80, "coverage": {"overdue": 1500}}}}
adv.snapshot = lambda: snap(settings=mgr.all_effective(), **over)
assert adv.tick(NOW) is None and not mgr.calls, "off by default"
mgr.values["autotune"] = True
e = adv.tick(NOW)
assert e["key"] == "max_probes" and e["to"] == 300 and e["up"] and mgr.calls == [("auto-tune", {"max_probes": 300})], e
assert adv.tick(NOW + 60) is None and adv.tick(NOW + AD.AUTOTUNE_GAP - 1) is None, "one step every 30 min"
e = adv.tick(NOW + AD.AUTOTUNE_GAP)
assert e["key"] == "max_probes" and e["to"] == 450
# the CPU brake trips after an increase -> undone, and that knob is not raised again for a while
cr.brake.factor = 0.5
e = adv.tick(NOW + AD.AUTOTUNE_GAP + 120)
assert e["undo"] and e["key"] == "max_probes" and e["to"] == 300 and mgr.values["max_probes"] == 300 and e["reason"] == "CPU brake"
cr.brake.factor = 1.0
e = adv.tick(NOW + 2 * AD.AUTOTUNE_GAP + 200)
assert e["key"] != "max_probes" and e["key"] in ("connection_speed", "batch_scrape_pps"), e
e = adv.tick(NOW + 3 * AD.AUTOTUNE_GAP + 300)
assert e["key"] != "max_probes", "still cooling off"
# step downs are never blocked and come first
cr.brake.factor = 1.0
adv.snapshot = lambda: snap(settings=mgr.all_effective(), live={"cpu_brake": 0.5}, **over)
adv.state["last"] = None
e = adv.tick(NOW + 4 * AD.AUTOTUNE_GAP + 400)
assert e["key"] == "max_probes" and e["to"] < e["from"] and not e["up"], e
# unsafe suggestions (memory budget) are never applied
adv.snapshot = lambda: snap(settings={**mgr.all_effective(), "connection_speed": 160, "connections_limit": 3072,
                                       "batch_scrape_pps": 2, "max_probes": 500}, guard={"event_at": NOW})
adv.state["last"] = None
assert adv.tick(NOW + 6 * AD.AUTOTUNE_GAP) is None
log = SET.read_autotune(d)
assert len(log) == 6 and log[2]["undo"] and all("reason" in x for x in log), log
# the memory guard also undoes an increase
mgr2 = FakeMgr({**snap()["settings"], "autotune": True})
g2 = Guard()
adv2 = AD.Advisor({"settings": lambda: mgr2, "crawler": lambda: Cr(), "guard": lambda: g2})
adv2.snapshot = lambda: snap(settings=mgr2.all_effective(), **over)
assert adv2.tick(NOW)["to"] == 300
g2.level = 1
e = adv2.tick(NOW + 60)
assert e["undo"] and e["reason"] == "memory guard" and mgr2.values["max_probes"] == 200
g2.level = 0
assert adv2.tick(NOW + AD.UNDO_WINDOW + 60) is None or adv2.state["last"]["key"] != "max_probes"
print("auto-tune: off by default, safe steps only, 30-min gap, undo on CPU brake / memory guard, cool-off, log: OK")
c = {"eng_lt_metadata_ok": 300, "eng_lt_fail_nometa": 300, "eng_own_metadata_ok": 200, "eng_own_fail_nopeers": 400}
t = AD.engine_comparison(c)
assert t and "libtorrent engine" in t[0] and "libtorrent 50 % · own 33 %" in t[1], t
assert AD.engine_comparison({**c, "eng_own_metadata_ok": 270, "eng_own_fail_nopeers": 330}) is None, "< 10 points apart"
assert AD.engine_comparison({"eng_lt_metadata_ok": 900, "eng_own_metadata_ok": 10}) is None, "too few probes of one engine"
assert any("engine finds more" in x["title"] for x in AD.advice({"analytics": {"counters": c}}, {}))
print("engine comparison (mixed): OK")

# memory: a bug (leak) or not enough RAM?
W = lambda n, rec=0, cap=150: [{"i": i, "alive": True, "recycles": rec if i == 1 else 0, "cap_mb": cap, "mem_mb": 90} for i in range(n)]  # noqa: E731
ok = AD.memory_verdict(snap(live={"workers": W(7), "worker_cap_mb": 120}))
assert ok["kind"] == "ok", ok
v = AD.memory_verdict(snap(live={"workers": W(7, rec=3), "worker_cap_mb": 120}))
assert v["kind"] == "leak" and "3 worker recycle" in v["text"] and "worker 1" in v["text"], v
grow = [dict(w, mb_h=12.0, uptime=3 * 3600) for w in W(7)]                 # 84 MB/h > 3 % of the budget per hour
v = AD.memory_verdict(snap(live={"workers": grow, "worker_cap_mb": 120, "kb_per_probe": 2.5}))
assert v["kind"] == "leak" and "+84 MB/h" in v["text"] and "2.5 KB" in v["text"], v
young = [dict(w, mb_h=12.0, uptime=1800) for w in W(7)]                    # warming up: not judged yet
assert AD.memory_verdict(snap(live={"workers": young, "worker_cap_mb": 120}))["kind"] == "ok"
v = AD.memory_verdict(snap(history=hist(hours=10, mem_day=24 * 60)))          # +60 MB/h for 10 h, steady load
assert v["kind"] == "leak" and "MB/h" in v["text"], v
assert AD.memory_verdict(snap(history=hist(hours=10, mem_day=24 * 5)))["kind"] == "ok", "+5 MB/h: noise, not a leak"
v = AD.memory_verdict(snap(guard={"checks_24h": 8000, "high_share_24h": 0.3}, live={"workers": W(7), "worker_cap_mb": 120}))
assert v["kind"] == "ram" and "30 %" in v["text"] and v["need_mb"] == int((160 + 700) / 0.85) + 1, v
assert "6 worker(s)" in v["text"] and "RAM" in v["text"], v
v = AD.memory_verdict(snap(live={"workers": W(7), "worker_cap_mb": 80}))
assert v["kind"] == "ram" and "only gets 80 MB" in v["text"], v
leak = snap(live={"workers": W(3, rec=2), "worker_cap_mb": 120}, guard={"event_at": NOW - 600, "level": "high"})
sug = AD.suggest(leak)
assert "mem_budget" not in keys(sug), "a leak is never answered with a bigger budget"
assert any(x["title"].startswith("Memory leak") and x["severity"] == "bad" for x in sug)
print("memory verdict: leak (recycles, sustained growth) vs not enough RAM (guard busy, small caps): OK")
print("ALL OK (advisor)")
