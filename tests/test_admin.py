"""Admin panel tests: hide rules, peers and API. Run: python tests/test_admin.py"""
import hashlib, ipaddress, os, sys, tempfile, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from store import Store
from hiderules import Matcher, RuleError, validate

MB, GB = 1 << 20, 1 << 30
def H(i): return hashlib.sha1(str(i).encode()).hexdigest()
def mk(st, i, name, files, seeds=10):
    assert st.save_torrent(H(i), {"name": name, "size": sum(s for _, s in files), "files": files, "piece_length": 262144},
                           seeders=seeds, peers=seeds // 2, src="scrape")

d = tempfile.mkdtemp()
st = Store(d)
mk(st, 1, "Ubuntu 24.04 Desktop", [("ubuntu-24.04-desktop-amd64.iso", 6 * GB)], 500)
mk(st, 2, "Holiday Photos", [("Holiday/IMG_0001.jpg", MB), ("Holiday/SecretStuff/notes.txt", 1000)], 3)
mk(st, 3, "Foobar Collection", [("foobar.mkv", GB)], 40)
mk(st, 4, "Foo Bar Live", [("Foo.Bar.Live.2024.mkv", GB)], 30)
mk(st, 5, "Big pack", [(f"part{j:03d}.bin", MB) for j in range(250)] + [("zz/secretstuff-final.bin", MB)], 7)   # match beyond the first 200 files
mk(st, 6, "Café Olé", [("cafe.flac", 30 * MB)], 5)
def ids(q, **kw): p = {"q": q}; p.update(kw); return {x["ih"] for x in st.search(p)["results"]}

# ---------------------------------------------------------------- validation
for bad in [("", "all", "word"), ("x", "nope", "word"), ("x", "all", "nope"), ("(", "all", "regex"), (".*", "all", "regex"), ("!!", "all", "word")]:
    try:
        validate(*bad); raise AssertionError(f"should fail: {bad}")
    except RuleError:
        pass
print("rule validation: OK")

# ---------------------------------------------------------------- modes and scopes
def prev(term, scope="all", mode="word"):
    return {x["ih"] for x in st.hidden.preview(Matcher({"id": "p", "term": term, "scope": scope, "mode": mode}), 50)["sample"]}
assert prev("foo") == {H(4)}, prev("foo")                                  # whole word: not "foobar"
assert prev("foo", mode="substring") == {H(3), H(4)}
assert prev("foo bar") == {H(4)}                                           # word sequence
assert prev("secretstuff") == {H(2), H(5)}, prev("secretstuff")           # in files, even > 200 files
assert prev("secretstuff", scope="name") == set()
assert prev("holiday", scope="files") == {H(2)} and prev("holiday", scope="name") == {H(2)}
assert prev("cafe ole") == {H(6)} and prev("CAFÉ", mode="substring") == {H(6)}   # accent- and case-insensitive
assert prev(r"part0\d\d\.bin", mode="regex") == {H(5)}
print("word / substring / regex modes and scopes: OK")

# ---------------------------------------------------------------- hide from search
assert H(2) in ids("holiday")
r = st.rules.add("secretstuff", "files", "word"); st.hidden.sync(); st.hidden.run_now()
assert set(st.hidden) == {H(2), H(5)}
assert H(2) not in ids("holiday") and not ids("secretstuff") and H(5) not in ids("pack")
assert H(2) not in ids("") and H(5) not in ids("")                         # not on the front page either
assert st.search({"q": ""})["total"] == 4
assert not any(s["text"].endswith("holiday") for s in st.suggest("holi")), st.suggest("holi")
assert all(x["ih"] not in st.hidden for x in st.related(H(3)))
assert "hidden" not in st.analytics() and all(t["ih"] not in st.hidden for t in st.analytics()["top_seeded"])
assert H(2) in st.torrents                                                 # NOT deleted
# new torrent matching the rule: hidden when indexed
mk(st, 7, "Another", [("x/SecretStuff.doc", 100)])
assert H(7) in st.hidden and H(7) not in ids("another")
# pause the rule -> visible again; re-enable -> hidden
st.rules.update(r["id"], enabled=False); st.hidden.sync()
assert not st.hidden and H(2) in ids("holiday")
st.rules.update(r["id"], enabled=True); st.hidden.sync()
assert set(st.hidden) == {H(2), H(5), H(7)}, "pausing and enabling apply at once, without a pass"
det = st.match_details(H(2))
assert det and det[0]["in_name"] is False and det[0]["files"][0]["path"] == "Holiday/SecretStuff/notes.txt"
a, b = det[0]["files"][0]["spans"][0]
assert "Holiday/SecretStuff/notes.txt"[a:b] == "SecretStuff"
print("hide without deleting, front page, autocomplete, related, new torrents, pause: OK")

# ---------------------------------------------------------------- peers
ps = st.peers
ps.note(H(2), "203.0.113.7", 6881, -1, "", "d")
assert ps.entry(H(2), "203.0.113.7") is None, "DHT-only peers are not kept by default (memory)"
ps.keep_dht = True                                                      # --keep-dht-peers
ps.note(H(2), "203.0.113.5", 51413, 1, "qBittorrent 4.6", "c")
ps.note(H(2), "203.0.113.6", 6881, -1, "", "d")
ps.note(H(2), "203.0.113.6", 6882, 0, "Transmission", "c")             # a real connection sets port and role
ps.note(H(1), "203.0.113.5", 51413, 0, "qBittorrent 4.6", "c")          # the same peer in a NON-hidden torrent
ps.note(H(3), "198.51.100.9", 1, 1, "", "c")
ps.note(H(5), "198.51.100.9", 1, 1, "", "c")
R = lambda ps_, ih, ip: ps_.entry(ih, ip)                         # unpacked entry
e = R(ps, H(2), "203.0.113.6")
assert e["port"] == 6882 and e["role"] == 0 and e["src"] == "cd" and e["client"] == "Transmission", e
ps.note(H(2), "203.0.113.6", 6882, -1, "", "a")                          # unknown role does not downgrade
assert R(ps, H(2), "203.0.113.6")["role"] == 0
agg = {x["ip"]: x for x in ps.aggregate(list(st.hidden), hidden=set(st.hidden))}
assert agg["203.0.113.5"]["role"] == 1 and agg["203.0.113.5"]["elsewhere"] == 1
assert agg["198.51.100.9"]["elsewhere"] == 1 and agg["203.0.113.6"]["elsewhere"] == 0
found = ps.find([ipaddress.ip_network("203.0.113.0/24")])
assert set(found) == {H(1), H(2)}
assert set(ps.find([ipaddress.ip_address("198.51.100.9")], only_seeds=True)) == {H(3), H(5)}
# per-torrent cap
ps.per_torrent = 3
for i in range(10):
    ps.note(H(6), f"192.0.2.{i + 1}", 1000 + i, now=time.time() + i)
assert ps.count(H(6)) == 3 and "192.0.2.10" in ps.ips_of(H(6))
ps.per_torrent = 300
print("peers: role, ports, sources, aggregate, IP/CIDR search, cap: OK")

# ---------------------------------------------------------------- persistence
st.close()
st2 = Store(d)
st2.peers.keep_dht = True
assert set(st2.hidden) == {H(2), H(5), H(7)}, st2.hidden
assert R(st2.peers, H(2), "203.0.113.6")["port"] == 6882 and R(st2.peers, H(2), "203.0.113.6")["client"] == "Transmission" and st2.peers.n == ps.n
print("persistence of rules, hidden torrents and peers: OK")

# ---------------------------------------------------------------- crawler: forced refresh first
import shards as SH
cr = SH.ShardedCrawler(st2, {"max_probes": 3, "refresh": True}, 1)      # not started: no worker process
cr.workers[0].alive = True
sent = []
cr._send = lambda w, msg: sent.append(msg) or True
assert st2.request_refresh([H(2), H(5), "0" * 40, H(2)]) == 2
cr._fill()
jobs = sent[0][1]
assert sent[0][0] == "jobs" and [(ih, k) for ih, k, *_ in jobs[:2]] == [(H(2), "refresh"), (H(5), "refresh")], sent
assert jobs[0][3] == st2.num_pieces(H(2)), "re-scans carry the number of pieces (seeders told by their bitfield)"
print("crawler: forced refresh handed out first, with its number of pieces: OK")

# ---------------------------------------------------------------- API
import app as A
A.STATE["store"] = st2
A.admin.init(A.app, lambda: A.STATE["store"], "admin", d)
c = A.app.test_client()
from version import __version__
v = c.get("/api/version").json
assert v == {"version": __version__}, "only the number is published (no version history)"
sj = c.get("/api/stats").json
assert "hidden" not in str(sj), "the public must not know that there are hidden torrents (progress of the rules included)"
assert sj["analytics"]["torrents"] == st2.search({"q": ""})["total"] < st2.live_count, "Stats counts what the search shows"
assert sj["version"] == __version__ and "changelog" not in sj and "version_date" not in sj
_cl = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "CHANGELOG.md"), encoding="utf-8").read()
assert _cl.split("\n## ", 1)[1].startswith(__version__ + " "), "CHANGELOG.md: the first entry must be the current version"
assert not os.path.exists(os.path.join(A.app.static_folder, "CHANGELOG.md"))
lf = sj["analytics"]["life"]
assert {"availability_30d", "uptime_30d", "window_30d", "downtimes_30d"} <= set(lf) and 0 <= lf["availability_30d"] <= 100, lf
print("version in /api/version and /api/stats (number only):", __version__, "OK")
# 5.16: CPU and memory (of the service and of each worker) are for the administrator only
LOAD = {"cpu": 50, "mem_mb": 100, "loop_ms": 3, "cpu_brake": 1}
A.STATE["crawler"] = type("Fake", (), {"snapshot": lambda self: {"dht_nodes": 7, **LOAD, "workers": [{"port": 1, **LOAD, "diag": {"x": 1}}]}})()
st2.record_point({"t": int(time.time()), "torrents": 1, "cpu": 50, "mem_mb": 100, "loop_ms": 3})
lv = c.get("/api/stats").json
assert lv["live"] == {"dht_nodes": 7, "workers": [{"port": 1}]} and "memory" not in lv, lv["live"]
pts = c.get("/api/history").json
assert pts and not {"cpu", "mem_mb", "loop_ms", "cpu_cores", "dispatch_ms"} & {k for p in pts for k in p}, pts
assert c.get("/api/admin/system").status_code == 401
print("CPU and memory only in /api/admin/system, with a session: OK")
# the torrent page shows 30 days of health history at most
_pub = next(ih for ih in st2.torrents.keys() if not st2.is_hidden(ih))
_now = int(time.time())
for _k, _age in enumerate((60, 45, 20, 2)):
    st2.update_health(_pub, 3, 1, "scrape", 2, at=_now - _age * 86400)
_hh = c.get("/api/torrent/" + _pub).json["hh"]
assert _hh and all(e[0] >= _now - 30 * 86400 for e in _hh) and len(st2.hist.get(st2.doc(_pub))) >= 4, _hh
print("torrent health history limited to 30 days in the API: OK")
assert c.get("/api/admin/me").json == {"admin": False}
assert c.get("/api/admin/rules").status_code == 401
assert c.get(f"/api/torrent/{H(2)}").status_code == 404                       # hidden: public 404
_un = "ab" * 20                                                               # not indexed: hidden ones must answer exactly the same
for _u in ("/api/torrent/%s", "/api/torrent/%s/related"):
    _a, _b = c.get(_u % H(2)), c.get(_u % _un)
    assert (_a.status_code, _a.json) == (_b.status_code, _b.json), _u
assert c.get(f"/api/torrent/{H(1)}").status_code == 200 and "hidden_by" not in c.get(f"/api/torrent/{H(1)}").json
assert c.post("/api/admin/login", json={"password": "nope"}).status_code == 403
assert c.post("/api/admin/login", data={"password": "admin"}).status_code == 415   # form post: rejected (CSRF)
assert c.post("/api/admin/login", json={"password": "admin"}).status_code == 200
assert c.get("/api/admin/me").json == {"admin": True}
t = c.get(f"/api/torrent/{H(2)}").json
assert t["hidden_by"] and t["peers_known"]
rl = c.get("/api/admin/rules").json
assert rl["rules"][0]["count"] == 3
pv = c.post("/api/admin/rules/preview", json={"term": "foo", "scope": "all", "mode": "substring"}).json
assert pv["count"] == 2
assert c.post("/api/admin/rules", json={"term": "(", "mode": "regex"}).status_code == 400
nr = c.post("/api/admin/rules", json={"term": "ubuntu", "scope": "name", "mode": "word"}).json
assert nr["rule"]["count"] == 1 and H(1) in st2.hidden
assert H(1) not in {x["ih"] for x in c.get("/api/search?q=ubuntu").json["results"]}
hl = c.get("/api/admin/hidden?rule=" + nr["rule"]["id"]).json
assert hl["total"] == 1 and hl["results"][0]["matches"][0]["in_name"]
sy = c.get("/api/admin/system").json
assert sy["live"]["cpu"] == 50 and sy["live"]["workers"][0]["mem_mb"] == 100 and sy["memory"]["rss_mb"] > 0 and sy["history"][-1]["cpu"] == 50, sy
pr = c.get("/api/admin/peers").json
ips = {x["ip"]: x for x in pr["results"]}
assert "203.0.113.5" in ips and ips["203.0.113.5"]["elsewhere"] == 0        # H(1) is now hidden too
s1 = c.post("/api/admin/peer-search", json={"ips": "198.51.100.9, garbage"}).json
assert {x["ih"] for x in s1["results"]} == {H(3)} and s1["invalid"] == ["garbage"]
s2 = c.post("/api/admin/peer-search", json={"ips": "198.51.100.9", "include_hidden": True}).json
assert {x["ih"] for x in s2["results"]} == {H(3), H(5)}
s3 = c.post("/api/admin/peer-search", json={"from_rule": ""}).json
assert H(3) in {x["ih"] for x in s3["results"]}                             # peers of hidden torrents that are in visible ones
assert c.post("/api/admin/refresh", json={"rule": ""}).json["queued"] >= 1
assert c.delete("/api/admin/rules/" + nr["rule"]["id"], json={}).json["ok"] and H(1) not in st2.hidden
assert c.post("/api/admin/logout", json={}).status_code == 200 and c.get("/api/admin/rules").status_code == 401
# changing the password invalidates the session
c.post("/api/admin/login", json={"password": "admin"})
A.admin._CFG["pwd"], A.admin._CFG["pwd_tag"] = "other", "new-tag"
assert c.get("/api/admin/rules").status_code == 401
# attempt limit
A.admin._FAILS.clear()
codes = [c.post("/api/admin/login", json={"password": "wrong"}).status_code for _ in range(6)]
assert codes[:5] == [403] * 5 and codes[5] == 429, codes
print("API: server-side login, JSON required, public 404 for hidden, rules, peers, peer search, attempt limit: OK")
st2.close()
print("ALL OK")
