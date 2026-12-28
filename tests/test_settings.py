"""Admin panel settings (settings.py, admin API, tools.py settings, app port fallback). Run: python tests/test_settings.py"""
import argparse, json, os, socket, subprocess, sys, tempfile, threading, types
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
# the checks below run "outside systemd" (no restart from the panel); CI runners are systemd services themselves
os.environ.pop("INVOCATION_ID", None)
import settings as SET

# ---------------------------------------------------------------- SPEC and validation
assert all(s["apply"] in ("live", "restart", "installer") for s in SET.SPEC.values())
assert set(SET.LIVE) == {k for k, s in SET.SPEC.items() if s["apply"] == "live"}
for k, s in SET.SPEC.items():
    assert s["label"] and s["help"] and s["group"] in SET.GROUPS, k
    if s["type"] in (int, float):
        assert s["min"] <= s["max"], k
        assert SET.validate(k, s["min"]) == s["min"] or k == "mem_budget", k
        assert SET.validate(k, str(s["max"])) == s["max"], k
        for bad in (s["min"] - 1, s["max"] + 1, "x", "", None, True, float("nan")):
            try:
                SET.validate(k, bad); raise AssertionError((k, bad))
            except SET.SettingError:
                pass
# every installer option (TS_*) is a panel setting
for env in ("TS_HOST", "TS_WEB_PORT", "TS_DHT_PORT", "TS_MAX_PROBES", "TS_CONNECTION_SPEED", "TS_CONNECTIONS_LIMIT",
            "TS_MEM_BUDGET", "TS_AI_PORT", "TS_AI_THREADS"):
    assert any(s["env"] == env for s in SET.SPEC.values()), env
assert SET.validate("max_probes", "250") == 250 and SET.validate("refresh_share", "0.25") == 0.25
for bad in (2.5, "2.5"):
    try:
        SET.validate("max_probes", bad); raise AssertionError(bad)
    except SET.SettingError:
        pass
assert SET.validate("autotune", "on") is True and SET.validate("autotune", "0") is False
assert SET.validate("host", " :: ") == "::" and SET.validate("host", "127.0.0.1") == "127.0.0.1"
for bad in ("localhost", "0.0.0.0; rm -rf /", "$(id)", ""):
    try:
        SET.validate("host", bad); raise AssertionError(bad)
    except SET.SettingError:
        pass
assert SET.validate("mem_budget", 0) == 0 and SET.validate("mem_budget", 128) == 128
for bad in (64, 127):
    try:
        SET.validate("mem_budget", bad); raise AssertionError(bad)
    except SET.SettingError:
        pass
try:
    SET.validate("mem_budget", 2048, {"mem_budget": 1024}); raise AssertionError("limit")
except SET.SettingError as e:
    assert "1024" in str(e)
try:
    SET.validate("nope", 1); raise AssertionError("unknown")
except SET.SettingError:
    pass
for vals in ({"web_port": 8080, "dht_port": 8080}, {"web_port": 8080, "ai_port": 8080}, {"refresh_share": 0.3, "refresh_share_max": 0.2}):
    try:
        SET.check_consistency(vals); raise AssertionError(vals)
    except SET.SettingError:
        pass
SET.check_consistency({"web_port": 8080, "dht_port": 6881, "ai_port": 8091, "refresh_share": 0.1, "refresh_share_max": 0.4})
print("SPEC validation (types, ranges, host, memory limit, consistency): OK")

# ---------------------------------------------------------------- load/save, precedence over the command line
d = tempfile.mkdtemp()
assert SET.load(d) == {}
SET.save(d, {"max_probes": 300, "web_port": 8085})
raw = json.load(open(os.path.join(d, SET.FILE)))
assert raw["values"] == {"max_probes": 300, "web_port": 8085} and raw["saved_at"] > 0
json.dump({"values": {"max_probes": 300, "web_port": 99999, "bogus": 1}}, open(os.path.join(d, SET.FILE), "w"))
assert SET.load(d) == {"max_probes": 300}, "invalid or unknown entries are ignored"
open(os.path.join(d, SET.FILE), "w").write("{not json")
assert SET.load(d) == {}
args = argparse.Namespace(max_probes=150, port=8080, dht_port=6881, host="0.0.0.0", connection_speed=30, connections_limit=3000,
                          mem_budget=0, probe_timeout=90, nopeer_giveup=30, refresh_share=0.15, refresh_share_max=0.4,
                          batch_scrape_pps=2.0, sample_qps=10, bep51_buffer=2000, queue_max=5000)
unit = SET.unit_values(args)
assert unit["web_port"] == 8080 and unit["max_probes"] == 150 and "autotune" not in unit and "ai_port" not in unit
over = SET.apply_to_args(args, {"max_probes": 300, "web_port": 8080, "autotune": True})
assert args.max_probes == 300 and args.port == 8080 and over == {"max_probes": 150}, over
assert SET.shell_lines({"max_probes": 300, "host": "::", "probe_timeout": 60, "autotune": True}) == ["TS_HOST=::", "TS_MAX_PROBES=300"]
print("settings.json load/save, panel over the command line, shell lines: OK")

# ---------------------------------------------------------------- Manager: live apply on fakes
class FakeCr:
    def __init__(self): self.got = {}
    def apply_setting(self, k, v): self.got[k] = v
class FakeGuard:
    budget, auto = 512, False
cr, guard, store, pps = FakeCr(), FakeGuard(), types.SimpleNamespace(queue_max=5000), []
d = tempfile.mkdtemp()
unit = dict(SET.unit_values(argparse.Namespace(**{**vars(args), "max_probes": 150})), web_port=8080)
mgr = SET.Manager(d, unit, {"host": "0.0.0.0", "web_port": 8080, "dht_port": 6881},
                  {"crawler": lambda: cr, "store": lambda: store, "guard": lambda: guard, "scraper_pps": pps.append},
                  ai_unit={"ai_port": 8091})
assert mgr.effective("max_probes") == 150 and mgr.effective("autotune") is False and mgr.effective("ai_threads") == 1
res = mgr.update({"max_probes": "220", "queue_max": 8000, "batch_scrape_pps": 4, "mem_budget": 768, "web_port": 8090, "ai_port": 8092,
                  "autotune": True})
assert sorted(res["applied"]) == ["autotune", "batch_scrape_pps", "max_probes", "mem_budget", "queue_max"], res
assert res["restart"] == ["web_port"] and res["installer"] == ["ai_port"]
assert cr.got == {"max_probes": 220} and store.queue_max == 8000 and pps == [4.0] and guard.budget == 768 and not guard.auto
assert mgr.pending_restart() == ["web_port"]
assert SET.load(d) == {"max_probes": 220, "queue_max": 8000, "batch_scrape_pps": 4.0, "mem_budget": 768, "web_port": 8090,
                       "ai_port": 8092, "autotune": True}
rows = {r["key"]: r for r in mgr.describe()}
assert rows["max_probes"]["source"] == "panel" and rows["max_probes"]["unit_value"] == 150
assert rows["web_port"]["pending"] and rows["web_port"]["running"] == 8080
assert rows["probe_timeout"]["source"] == "unit" and rows["ai_threads"]["source"] == "default"
# nothing is saved when one value is wrong
before = SET.load(d)
for bad in ({"max_probes": 300, "dht_port": 8090}, {"max_probes": 300, "sample_qps": "lots"}, {"refresh_share": 0.6}):
    try:
        mgr.update(bad); raise AssertionError(bad)
    except SET.SettingError:
        pass
assert SET.load(d) == before and cr.got["max_probes"] == 220
# reset: back to the unit's value, applied live
assert mgr.reset(["max_probes", "mem_budget", "nope"]) == ["max_probes", "mem_budget"]
assert mgr.effective("max_probes") == 150 and cr.got["max_probes"] == 150 and guard.auto, "mem_budget 0 in the unit = automatic"
assert "max_probes" not in SET.load(d)
# a new Manager (restart) reads the saved values
mgr2 = SET.Manager(d, unit, {"web_port": 8090}, ai_unit={})
assert mgr2.effective("web_port") == 8090 and mgr2.pending_restart() == [] and mgr2.effective("autotune") is True
print("Manager: live apply, restart/installer keys, all-or-nothing validation, reset, reload: OK")

# ---------------------------------------------------------------- password hash, auto-tune log
assert SET.read_password_hash(d) is None and not SET.clear_password(d)
try:
    SET.set_password(d, "short"); raise AssertionError("short")
except SET.SettingError:
    pass
ph = SET.set_password(d, "correct horse battery")
assert ph.startswith("pbkdf2_sha256$") and SET.check_hash(ph, "correct horse battery") and not SET.check_hash(ph, "nope")
assert oct(os.stat(os.path.join(d, SET.PWD_FILE)).st_mode & 0o777) == "0o600"
assert not SET.check_hash("garbage", "x")
for i in range(5):
    SET.log_autotune(d, {"at": i, "key": "max_probes"}, keep=3)
assert [e["at"] for e in SET.read_autotune(d)] == [2, 3, 4]
aiu = os.path.join(d, "ai.service")
open(aiu, "w").write("[Service]\nExecStart=/opt/llama/llama-server -m m.gguf --host 127.0.0.1 --port 8093 -t 3 -c 2048\n")
assert SET.ai_unit_values(aiu) == {"ai_port": 8093, "ai_threads": 3} and SET.ai_unit_values(aiu + ".x") == {}
print("panel password hash (0600), auto-tune log, AI unit values: OK")

# ---------------------------------------------------------------- tools.py settings
d3 = tempfile.mkdtemp()
def tools(*a, ok=True):
    r = subprocess.run([sys.executable, "-B", os.path.join(ROOT, "tools.py"), "settings", *a, "--data", d3], capture_output=True, text=True)
    assert (r.returncode == 0) == ok, (a, r.stdout, r.stderr)
    return r.stdout
assert tools("show", "--shell").strip() == ""
tools("set", "max_probes=400", "host=::", "web_port=8081", "probe_timeout=120")
tools("set", "web_port=0", ok=False)
tools("set", "web_port=6881", "dht_port=6881", ok=False)
tools("set", "host=$(id)", ok=False)
tools("set", "max_probes", ok=False)
assert tools("show", "--shell").split() == ["TS_HOST=::", "TS_MAX_PROBES=400", "TS_WEB_PORT=8081"]
SET.set_password(d3, "a-long-password")
assert "TS_PANEL_PASSWORD=1" in tools("show", "--shell")
assert json.loads(tools("show"))["panel_password"] is True
tools("reset", "max_probes", "host")
tools("reset", "bogus", ok=False)
assert SET.load(d3) == {"web_port": 8081, "probe_timeout": 120}
tools("clear-password")
assert SET.read_password_hash(d3) is None
print("tools.py settings show/set/reset/clear-password: OK")

# ---------------------------------------------------------------- admin API (Flask test client)
import app as A
from store import Store
d4 = tempfile.mkdtemp()
A.STATE["store"] = st = Store(d4)
cr4, pps4 = FakeCr(), []
A.STATE["settings"] = mgr4 = SET.Manager(d4, dict(unit), {"host": "0.0.0.0", "web_port": 8080, "dht_port": 6881},
                                         {"crawler": lambda: cr4, "store": lambda: st, "scraper_pps": pps4.append}, ai_unit={})
A.admin.init(A.app, lambda: A.STATE["store"], "the-unit-password", d4, get_settings=lambda: A.STATE.get("settings"),
             get_advisor=lambda: None)
c = A.app.test_client()
assert c.get("/api/admin/config").status_code == 401
assert c.post("/api/admin/config", json={"changes": {"max_probes": 200}}).status_code == 401
assert c.post("/api/admin/login", json={"password": "the-unit-password"}).status_code == 200
cfg = c.get("/api/admin/config").json
assert {r["key"] for r in cfg["settings"]} == set(SET.SPEC) and cfg["groups"] == list(SET.GROUPS)
assert cfg["systemd"] is False and cfg["panel_password"] is False and cfg["pending_restart"] == []
assert cfg["info"]["data_dir"] == os.path.abspath(d4)
assert c.post("/api/admin/config", data="changes=1").status_code == 415
assert c.post("/api/admin/config", json={"changes": {}}).status_code == 400
r = c.post("/api/admin/config", json={"changes": {"max_probes": 210, "web_port": "not a port"}})
assert r.status_code == 400 and "web_port" in r.json["error"] and SET.load(d4) == {} and "max_probes" not in cr4.got
r = c.post("/api/admin/config", json={"changes": {"dht_port": 8080}})                   # same as the web port
assert r.status_code == 400 and "different ports" in r.json["error"] and SET.load(d4) == {}, r.json
# validation problems are values (check / problem / password_problem), the exceptions are built from them
assert SET.check("max_probes", "x") == (None, "max_probes: expected a whole number") and SET.check("max_probes", "50") == (50, None)
assert mgr4.problem({"web_port": 0}).startswith("web_port: between") and mgr4.problem({"max_probes": 120}) is None
assert SET.password_problem("short") and SET.password_problem("a long enough password") is None
r = c.post("/api/admin/config", json={"changes": {"max_probes": 210, "dht_port": 6882, "batch_scrape_pps": 0}}).json
assert r["ok"] and sorted(r["applied"]) == ["batch_scrape_pps", "max_probes"] and r["restart"] == ["dht_port"] and pps4 == [0.0]
assert r["pending_restart"] == ["dht_port"] and cr4.got["max_probes"] == 210
assert c.post("/api/admin/config/reset", json={"keys": ["bogus"]}).status_code == 400
r = c.post("/api/admin/config/reset", json={"keys": ["dht_port"]}).json
assert r["reset"] == ["dht_port"] and r["pending_restart"] == [] and SET.load(d4) == {"max_probes": 210, "batch_scrape_pps": 0.0}
assert c.post("/api/admin/restart", json={}).status_code == 409, "outside systemd the panel cannot restart the service"
# password: other sessions end, this one stays; the new one wins over the unit's
c2 = A.app.test_client()
assert c2.post("/api/admin/login", json={"password": "the-unit-password"}).status_code == 200
assert c.post("/api/admin/password", json={"current": "wrong", "new": "a brand new password"}).status_code == 403
r = c.post("/api/admin/password", json={"current": "the-unit-password", "new": "short"})
assert r.status_code == 400 and "at least" in r.json["error"], r.json
assert c.post("/api/admin/password", json={"current": "the-unit-password", "new": "a brand new password"}).json == {"ok": True}
assert c.get("/api/admin/config").status_code == 200, "the session that changed it stays signed in"
assert c2.get("/api/admin/config").status_code == 401, "every other session ends"
c3 = A.app.test_client()
assert c3.post("/api/admin/login", json={"password": "the-unit-password"}).status_code == 403
assert c3.post("/api/admin/login", json={"password": "a brand new password"}).status_code == 200
assert c.get("/api/admin/config").json["panel_password"] is True and not A.admin.default_password()
# the hash survives a restart (init again)
A.admin._set_password_state(None)
A.admin._CFG["phash"] = None
A.admin._set_password_state(SET.read_password_hash(d4))
assert A.admin._password_ok("a brand new password") and not A.admin._password_ok("the-unit-password")
print("admin API: auth, all-or-nothing changes, live apply, reset, restart 409, password change: OK")

# ---------------------------------------------------------------- web port fallback
s = socket.socket(); s.bind(("127.0.0.1", 0)); s.listen(1)
busy = s.getsockname()[1]
assert not A._can_listen("127.0.0.1", busy) and not A._can_listen("127.0.0.1", None)
s2 = socket.socket(); s2.bind(("127.0.0.1", 0)); free = s2.getsockname()[1]; s2.close()
assert A._can_listen("127.0.0.1", free)
s.close()
print("web port busy -> fallback check: OK")

# ---------------------------------------------------------------- 5.2: the tracker list (setting "trackers", Admin -> Trackers)
import trackers as TR
from textutil import _MAGNET_POOL
U1, U2 = "udp://a.example:1337/announce", "http://b.example/announce"
assert SET.SPEC["trackers"]["apply"] == "live" and SET.SPEC["trackers"]["env"] is None and SET.SPEC["trackers"]["dest"] == "tracker"
assert SET.check("trackers", [U1, U2]) == ([U1, U2], None)
assert SET.check("trackers", f" {U1}, {U2}\n") == ([U1, U2], None), "one string (tools.py settings set trackers=…)"
for bad in ([], "", [U1, U1], ["ftp://x.example/announce"], ["udp://nohost.example/announce"], [1], {"a": 1},
            ["udp://user:pw@a.example:1/announce"], ["udp://a.example:1/" + "x" * 300], ["udp://a.example:1/ann ounce"],
            [f"udp://t{i}.example:1/announce" for i in range(TR.TRACKERS_MAX + 1)]):
    v, err = SET.check("trackers", bad)
    assert v is None and err.startswith("trackers:"), (bad, err)
assert SET.check("probe_trackers", "on") == (True, None) and SET.SPEC["probe_trackers"]["apply"] == "live"
# 5.5: unreachable peers (live; the memory is a total split among the workers)
assert SET.check("dead_peer_min", 0) == (0, None) and SET.check("dead_peer_min", 1441)[1] and SET.check("dead_peers_max", 999)[1]
assert SET.SPEC["dead_peer_min"]["apply"] == SET.SPEC["dead_peers_max"]["apply"] == "live" and SET.SPEC["dead_peers_max"]["env"] is None
import shards as SH
assert "dead_peers_max" in SH.SPLIT_KEYS and "dead_peer_min" not in SH.SPLIT_KEYS
# 5.6: every improvement in its own section (group) of Admin → Settings; all live, none an installer question
SECTIONS = {"Probe endings": {"probe_timeout", "nopeer_giveup", "fetch_lookups", "relookup_s", "fetch_idle_end_s"},
            "Unreachable peers": {"dead_peer_min", "dead_peers_max"},
            "Re-scan intervals": {"scan_alive_h", "scan_weak_h", "scan_quiet_h", "scan_claimed_h", "scan_dead_h", "scan_backoff_max_h"},
            "BEP 51 sampling": {"sample_qps", "bep51_buffer", "bep51_nodes_max", "bep51_rotate"},
            "get_peers hashes": {"getpeers_share"},
            "Peer connections": {"peer_transport", "tcp_after_s", "encryption"},                  # 5.7
            "DHT node": {"dht_full_nodes", "dht_in_qps"},
            "Unresponsive DHT nodes": {"dht_bad_min", "dht_bad_max"},                             # 5.8
            "DHT lookups": {"lookup_enough", "lookup_resume"}, "After the metadata": {"after_meta_conns"},      # 5.15
            "Worker balance": {"cpu_balance", "cpu_balance_min"},                               # 5.9
            "Sampled hashes": {"ask_origin"}, "Failed hashes": {"failed_retry_h"},              # 5.10
            "Hide rules": {"rules_scan_rate"}}                                                  # 5.12
for g, keys in SECTIONS.items():
    assert g in SET.GROUPS and {k for k, s in SET.SPEC.items() if s["group"] == g} == keys, g
    assert all(SET.SPEC[k]["apply"] == "live" and SET.SPEC[k]["env"] is None and SET.SPEC[k]["dest"] == k for k in keys), g
assert SET.check("fetch_idle_end_s", 0) == (0, None) and SET.check("relookup_s", 4)[1] and SET.check("fetch_lookups", 5)[1]
assert SET.check("getpeers_share", "0.3") == (0.3, None) and SET.check("getpeers_share", 1.1)[1]
assert SET.check("dead_peers_max", 2_000_000) == (2_000_000, None) and "bep51_nodes_max" in SH.SHARED_CAPS
crN = FakeCr()
mgrN = SET.Manager(tempfile.mkdtemp(), {}, {}, {"crawler": lambda: crN}, ai_unit={})
mgrN.update({"fetch_idle_end_s": 8, "relookup_s": 15, "bep51_nodes_max": 90000, "bep51_rotate": 0})
assert crN.got == {"fetch_idle_end_s": 8, "relookup_s": 15, "bep51_nodes_max": 90000, "bep51_rotate": 0}, crN.got
assert set(A.ENGINE_KEYS) <= set(SET.SPEC) and set(A.SCAN_KEYS) == SECTIONS["Re-scan intervals"]
print("5.6 settings: one section per improvement, live, reach the crawler: OK")
# 5.7: peer transport and the DHT node (choices are a <select> in the panel; dht_in_qps is a total split among the workers)
assert set(A.CHOICE_KEYS) == set(SET.CHOICES) == {"peer_transport", "encryption"} and SET.CHOICES["peer_transport"][0] == "both"
assert SET.check("peer_transport", " utp ") == ("utp", None) and SET.check("peer_transport", "udp")[1].startswith("peer_transport: one of")
assert SET.check("encryption", "plain") == ("plain", None) and SET.check("encryption", "")[1]
assert SET.check("tcp_after_s", "3") == (3.0, None) and SET.check("tcp_after_s", 5.1)[1] and SET.check("dht_full_nodes", 17)[1]
assert SET.check("dht_in_qps", 49)[1] and "dht_in_qps" in SH.SPLIT_KEYS and "dht_full_nodes" not in SH.SPLIT_KEYS
desc = {r["key"]: r for r in mgrN.describe()}
assert desc["peer_transport"]["choices"] == ["both", "utp", "tcp"] and desc["encryption"]["choices"] == ["prefer", "plain", "require"]
crN.got.clear()
mgrN.update({"peer_transport": "utp", "tcp_after_s": 3, "encryption": "plain", "dht_full_nodes": 1, "dht_in_qps": 1200})
assert crN.got == {"peer_transport": "utp", "tcp_after_s": 3.0, "encryption": "plain", "dht_full_nodes": 1, "dht_in_qps": 1200}, crN.got
print("5.7 settings: Peer connections and DHT node sections, choices, live to the crawler: OK")
# 5.8: silent DHT nodes (the memory is a total split among the workers) and the early end of a metadata search
assert SET.check("dht_bad_min", 0) == (0, None) and SET.check("dht_bad_min", 241)[1] and SET.check("dht_bad_max", 999)[1]
assert SET.check("lookup_enough", 0) == (0, None) and SET.check("lookup_enough", 9)[1]
assert "dht_bad_max" in SH.SPLIT_KEYS and "dht_bad_min" not in SH.SPLIT_KEYS and "lookup_enough" not in SH.SPLIT_KEYS
assert {"dht_bad_min", "dht_bad_max", "lookup_enough"} <= set(A.ENGINE_KEYS)
crN.got.clear()
mgrN.update({"dht_bad_min": 30, "dht_bad_max": 50000, "lookup_enough": 0})
assert crN.got == {"dht_bad_min": 30, "dht_bad_max": 50000, "lookup_enough": 0}, crN.got
print("5.8 settings: Unresponsive DHT nodes and DHT lookups sections, live to the crawler: OK")
# 5.9: CPU balance between the workers (decided by the coordinator: not split, not an engine key)
assert SET.check("cpu_balance", "off") == (False, None) and SET.check("cpu_balance_min", 0)[1] and SET.check("cpu_balance_min", 61)[1]
assert "cpu_balance_min" not in SH.SPLIT_KEYS and "cpu_balance_min" not in A.ENGINE_KEYS and "max_probes" in SH.BALANCE_KEYS
crN.got.clear()
mgrN.update({"cpu_balance": False, "cpu_balance_min": 10})
assert crN.got == {"cpu_balance": False, "cpu_balance_min": 10}, crN.got
print("5.9 settings: Worker balance section, live to the crawler: OK")
# 5.10: ask_origin goes to the crawler, failed_retry_h to the Store
class FakeFailed:
    def set_failed_retry(self, h): self.hours = h
crO, stO = FakeCr(), FakeFailed()
mgrO = SET.Manager(tempfile.mkdtemp(), {}, {}, {"crawler": lambda: crO, "store": lambda: stO}, ai_unit={})
mgrO.update({"ask_origin": False, "failed_retry_h": 12})
assert crO.got == {"ask_origin": False} and stO.hours == 12 and SET.check("failed_retry_h", 25)[1], crO.got
print("5.10 settings: Sampled hashes and Failed hashes sections, live: OK")
assert SET.check("compact_auto_pct", 10) == (10, None) and SET.check("compact_hour", 24)[1]
assert TR.tracker_problem(U1) is None and TR.tracker_problem("dht:bep33")
# precedence: panel > --tracker > data/trackers.txt > built-in (app.main resolves the unit's list before the panel)
ns = argparse.Namespace(tracker=[U1])
assert SET.unit_values(ns) == {"trackers": [U1]}
assert SET.apply_to_args(ns, {"trackers": [U2]}) == {"trackers": [U1]} and ns.tracker == [U2]
dT = tempfile.mkdtemp()
open(os.path.join(dT, "trackers.txt"), "w").write(f"# comment\n{U2}\n{U2}\nftp://bad/announce\n")
assert TR.load_trackers_file(os.path.join(dT, "trackers.txt")) == [U2] and TR.load_trackers_file(os.path.join(dT, "no.txt")) is None
# live: crawler, batch scrape and magnet links get the new list; reset goes back to the unit's
class FakeScraper:
    refreshed = 0
    def refresh_trackers(self): self.refreshed += 1
crT, scT = FakeCr(), FakeScraper()
mgrT = SET.Manager(dT, {"trackers": [U1]}, {}, {"crawler": lambda: crT, "scraper": lambda: scT}, ai_unit={})
assert mgrT.update({"trackers": [U2, U1]})["applied"] == ["trackers"]
assert crT.got["trackers"] == [U2, U1] and scT.refreshed == 1 and _MAGNET_POOL["configured"] == [U2, U1]
assert SET.load(dT) == {"trackers": [U2, U1]} and {r["key"]: r for r in mgrT.describe()}["trackers"]["type"] == "list"
mgrT.reset(["trackers"])
assert crT.got["trackers"] == [U1] and scT.refreshed == 2 and mgrT.effective("trackers") == [U1]
print("tracker list: validation, precedence, live apply (crawler, batch scrape, magnets), reset: OK")

# report: in use first; "silent" = asked for a day (or ≥ 20 failed probe scrapes) without an answer
NOW = 10_000_000
rows = TR.report([U1, U2], probe=[{"url": "udp://own.example:1/announce", "scrape_ok": 3, "scrape_fail": 0, "last_ok": NOW - 60}],
                 batch=[{"url": U1, "ok": 0, "err": 40, "ok_at": 0, "since": NOW - 90000, "last_error": "no answer"},
                        {"url": U2, "ok": 5, "err": 1, "ok_at": NOW - 100, "since": NOW - 90000}], now=NOW)
by = {r["url"]: r for r in rows}
assert [r["url"] for r in rows] == [U2, U1, "udp://own.example:1/announce"], rows
assert by[U1]["silent"] and not by[U1]["answering"] and by[U1]["last_error"] == "no answer"
assert by[U2]["answering"] and not by[U2]["silent"] and not by["udp://own.example:1/announce"]["in_use"]
young = TR.report([U1], batch=[{"url": U1, "ok": 0, "err": 3, "ok_at": 0, "since": NOW - 600}], now=NOW)[0]
assert not young["silent"], "added 10 minutes ago: not judged yet"
print("tracker report (answering, silent, in use first): OK")

# admin API: the list through /api/admin/config, /api/admin/trackers, and the Test button against a fake UDP tracker
class OneTracker(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); self.sock.bind(("127.0.0.1", 0)); self.sock.settimeout(0.2)
        self.url = "udp://127.0.0.1:%d/announce" % self.sock.getsockname()[1]
        self.stop = False; self.start()
    def run(self):
        import struct
        while not self.stop:
            try:
                data, addr = self.sock.recvfrom(2048)
            except (socket.timeout, OSError):
                continue
            _cid, action, tx = struct.unpack(">QII", data[:16])
            self.sock.sendto(struct.pack(">IIQ", 0, tx, 77) if action == 0 else struct.pack(">IIIII", 2, tx, 9, 1, 4), addr)
ft = OneTracker()
r = c.post("/api/admin/config", json={"changes": {"trackers": [ft.url, U2]}}).json
assert r["ok"] and r["applied"] == ["trackers"] and cr4.got["trackers"] == [ft.url, U2]
assert c.post("/api/admin/config", json={"changes": {"trackers": [U1, U1]}}).status_code == 400
tj = c.get("/api/admin/trackers").json
assert tj["in_use"] == [ft.url, U2] and tj["source"] == "panel" and tj["max"] == TR.TRACKERS_MAX and tj["rows"][0]["in_use"]
r = c.post("/api/admin/trackers/test", json={"url": ft.url}).json
assert r["ok"] and r["seeders"] == 9 and r["leechers"] == 4, r
assert c.post("/api/admin/trackers/test", json={"url": "ftp://x/announce"}).status_code == 400
assert A.app.test_client().get("/api/admin/trackers").status_code == 401
ft.stop = True
print("admin API: tracker list saved and validated, report, Test: OK")
print("ALL OK (settings)")
