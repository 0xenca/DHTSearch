"""Multi-core crawler (shards.py): real worker processes with a fake engine, the Store in this process.
Run: python tests/test_shards.py"""
import hashlib, os, signal, sys, tempfile, time
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)                          # fake_engine (the spawned workers get the same sys.path)


def H(i):
    return hashlib.sha1(f"t{i}".encode()).hexdigest()


def wait(cond, secs=20, step=0.05):
    end = time.time() + secs
    while time.time() < end:
        if cond():
            return True
        time.sleep(step)
    return False


def main():
    import shards as S
    from store import Store

    # ------------------------------------------------------------ helpers
    assert S.auto_workers(1) == 1 and S.auto_workers(2) == 1 and S.auto_workers(4) == 3 and S.auto_workers(16) == 8
    assert S.auto_workers(8, 400) == 2, "~150 MB per worker from the memory budget"
    assert S.resolve_workers(0, 4, 1024) == 3 and S.resolve_workers(5, 2) == 5 and S.resolve_workers(99, 2) == S.WORKERS_MAX
    assert S.resolve_workers(1, 4) == 1 and S.resolve_workers(0, 1) == 1
    assert [S.split(10, 3, i) for i in range(3)] == [4, 3, 3] and sum(S.split(601, 4, i) for i in range(4)) == 601
    c = S.worker_cfg({"port": 6881, "data_dir": "/d", "connection_speed": 90, "connections_limit": 3000, "sample_qps": 6.0,
                      "max_probes": 10, "probe_timeout": 90}, 2, 3)
    assert c["port"] == 6883 and c["state_file"] == "/d/dht_state-2.bin" and c["connection_speed"] == 30
    assert S.worker_cfg({"port": 6881, "data_dir": "/d"}, 0, 3)["state_file"] == "/d/dht_state.bin", "worker 0 keeps the old file"
    assert S.worker_cfg({"port": 6881, "data_dir": "/d", "dead_peers_max": 60000}, 5, 6)["dead_peers_max"] == 10000, \
        "5.5: the unreachable-peer memory is a total split among the workers"
    assert c["connections_limit"] == 1000 and c["sample_qps"] == 2.0 and c["max_probes"] == 3 and c["probe_timeout"] == 90
    shard = [S.node_shard(f"10.0.{i // 250}.{i % 250}:6881", 4) for i in range(4000)]
    assert all(700 < shard.count(k) < 1300 for k in range(4)), "BEP 51 nodes split evenly"

    # memory trend (4.10.1): growth per hour and KB kept per finished probe, only after TREND_MIN_S of samples
    from types import SimpleNamespace
    fake = SimpleNamespace(workers=[S.Worker(0), S.Worker(1)], live={})
    for w in fake.workers:
        w.alive = True
    t0 = 1_000_000.0
    for k in range(12):                                       # 11 min: worker 0 +1 MB/min, worker 1 flat; 100 probes/min each
        for w, mem in zip(fake.workers, (40 + k, 40)):
            w.live = {"mem_mb": mem, "diag": {"trim_freed_mb": 0.5}}
            w.finished = 100 * k
        S.ShardedCrawler._mem_trend(fake, t0 + 60 * k)
        if k == 5:
            assert fake.workers[0].mb_h is None and fake.live["kb_per_probe"] is None, "no figure before 10 min"
    assert fake.workers[0].mb_h == 60.0 and fake.workers[1].mb_h == 0.0, [w.mb_h for w in fake.workers]
    assert fake.live["workers_mb_h"] == 60.0 and fake.live["kb_per_probe"] == round(11 * 1024 / 2200, 2), fake.live
    assert fake.live["trim_freed_mb"] == 1.0
    assert S._public_diag({"jobs": 3, "lt_dht_peers": 7, "x": "1.2.3.4", "ok": True, "f": 0.5}) == {"jobs": 3, "lt_dht_peers": 7, "f": 0.5}
    assert S._public_diag(None) is None
    # the periodic trim measures what malloc gave back
    link = S.Link(None, 0, S.RemoteStore("/nonexistent"), SimpleNamespace(jobs={}))
    link.periodic_trim()
    assert link.gc_objects > 0 and link.trim_freed_kb >= link.trim_last_kb >= 0
    print("memory trend per worker, KB per probe, public diagnostics (numbers only), periodic trim: OK")
    # long-lived structures are TOTALS shared by the workers, not one full copy per worker (4.10)
    c7 = [S.worker_cfg({"port": 6881, "data_dir": "/d"}, i, 7) for i in range(7)]
    assert sum(x["bep51_nodes_max"] for x in c7) <= 30_000 and c7[0]["bep51_nodes_max"] == 30_000 // 7
    assert c7[0]["lru_max"] == S.LRU_MAX // 7 and c7[0]["dht_max_torrents"] == 200
    assert S.worker_cfg({"port": 1, "data_dir": "/d"}, 0, 1)["bep51_nodes_max"] == 30_000
    assert S.worker_cfg({"port": 1, "data_dir": "/d"}, 0, 16)["lru_max"] == S.LRU_MIN
    assert S.worker_cfg({"port": 1, "data_dir": "/d", "bep51_nodes_max": 120_000}, 0, 6)["bep51_nodes_max"] == 20_000
    sent_cfg = []                                   # 5.6: the live setting gets the same share as worker_cfg
    fake6 = SimpleNamespace(cfg={}, n=6, workers=[SimpleNamespace(i=i) for i in range(6)],
                            _send=lambda w, m: sent_cfg.append((w.i, m)) or True)
    S.ShardedCrawler.apply_setting(fake6, "bep51_nodes_max", 6000)
    assert [m[1]["bep51_nodes_max"] for _i, m in sent_cfg] == [2000] * 6, sent_cfg
    print("BEP 51 node pool shared by the workers (start and live): OK")
    lru = S._LRU(3)
    assert [lru.hit("ab" * 20), lru.hit("AB" * 20 if False else "ab" * 20)] == [1, 2] and bytes.fromhex("ab" * 20) in lru.d
    for k in ("01" * 20, "02" * 20, "03" * 20):
        lru.hit(k)
    assert len(lru.d) == 3 and bytes.fromhex("ab" * 20) not in lru.d, "capped, oldest out"
    rs = S.RemoteStore("/d")
    sent = [rs.add_hash("AB" * 20, "get_peers") for _ in range(5)]
    assert sent == [True, True, False, False, False] and rs.counters["hash_events"] == 3, "1st and 2nd sighting travel"
    assert rs.add_hash("ab" * 20, "announce", prio=True, peer=("1.2.3.4", 5)), "announces always travel"
    assert [e[0] for e in rs.ev] == ["h", "h", "h"] and rs.ev[0][1] == "ab" * 20
    rs.add_hash("cd" * 20, "bep51", node=("1.2.3.4", 6881))
    assert rs.ev[-1][5] == ("1.2.3.4", 6881) and rs.ev[0][5] is None, "5.10: the sampling node travels with the hash"
    rs.nd["cd" * 20] = ("1.2.3.4", 6881)
    assert rs.hash_node("cd" * 20) == ("1.2.3.4", 6881) and rs.hash_node("cd" * 20) is None, "taken once"
    del rs.ev[-1]
    assert "x" in rs.torrents and rs.next_pending() is None
    rs.peers.note("ab" * 20, "1.2.3.4", 1, -1, "", "d")
    assert rs.ev[-1][0] == "h", "DHT-only peers are not sent unless kept"
    print("helpers: auto workers, splits, worker ports/state files, node sharding, remote store events: OK")

    # 5.9: CPU balance (settings cpu_balance, cpu_balance_min): weights move one small step towards the idle workers
    assert S.weighted_split(10, [1, 1, 1], 0) == S.split(10, 3, 0) == 4 and S.weighted_split(9.0, [1, 1, 1], 2) == 3.0
    assert S.weighted_split(100, [0.6, 1.2, 1.2], 0) == 20 and S.weighted_split(100, [0.6, 1.2, 1.2], 1) == 40
    wb = S.balance_weights([1.0, 1.0, 1.0], [90.0, 50.0, 50.0])
    assert wb[0] < 1 < wb[1] == wb[2] and abs(sum(wb) - 3) < 1e-3, wb
    assert S.balance_weights([1.0, 1.0], [50.0, 52.0]) == [1.0, 1.0], "within the tolerance: no move"
    wb = [1.0, 1.0, 1.0]
    for _ in range(60):
        wb = S.balance_weights(wb, [100.0, 10.0, 10.0])
    assert min(wb) >= S.BALANCE_MIN and max(wb) <= S.BALANCE_MAX, wb

    class FakeStore:
        def __init__(self):
            from collections import Counter
            self.dir, self.counters = tempfile.mkdtemp(), Counter()
    sent = {0: [], 1: [], 2: []}

    class Conn:
        def __init__(self, i):
            self.i = i

        def send(self, m):
            sent[self.i].append(m)
    cb = S.ShardedCrawler(FakeStore(), {"max_probes": 300, "connection_speed": 90, "connections_limit": 3000,
                                        "cpu_balance": True, "cpu_balance_min": 5}, 3)
    for w in cb.workers:
        w.alive, w.conn, w.live = True, Conn(w.i), {"cpu": 90.0 if w.i == 0 else 50.0}
    t0 = 1000.0
    cb._balance_t = t0
    cb._balance(t0 + 2)                                  # a reading: too early for a step
    assert all(w.weight == 1.0 for w in cb.workers) and cb.live["cpu_balance"]
    cb._balance(t0 + 301)
    assert cb.workers[0].weight < 1 < cb.workers[1].weight and cb.store.counters["cpu_balance_steps"] == 1
    c0, c1 = sent[0][-1][1], sent[1][-1][1]
    assert c0["max_probes"] < 100 < c1["max_probes"] and c0["connection_speed"] < 30 < c1["connection_speed"], (c0, c1)
    assert c0["connections_limit"] < 1000 < c1["connections_limit"]
    rows = cb.workers_report()
    assert rows[0]["share"] < rows[1]["share"] and abs(sum(r["share"] for r in rows) - 1) < 0.01, rows
    cb.apply_setting("max_probes", 600)                  # a live total: split by the weights
    assert sent[0][-1] == ("cfg", {"max_probes": S.weighted_split(600, [w.weight for w in cb.workers], 0)}), sent[0][-1]
    n0 = len(sent[0])
    cb.apply_setting("cpu_balance", False)               # coordinator only: nothing sent…
    assert len(sent[0]) == n0
    cb._balance(t0 + 302)                                # …until the next check: even shares again
    assert all(w.weight == 1.0 for w in cb.workers) and sent[0][-1][1]["max_probes"] == S.split(600, 3, 0)
    assert not cb.live["cpu_balance"]
    print("CPU balance: weights, one step per period, shares of the probes and connection budget, off = even: OK")

    # known peers of a re-scan: announcers / seeders seen < 24 h, global addresses only, ≤ KNOWN_CONNECT_MAX
    now = time.time()
    rows = [{"ip": "8.8.8.8", "port": 1, "src": "a", "role": -1, "last": now}, {"ip": "10.0.0.1", "port": 2, "src": "a", "role": 1, "last": now},
            {"ip": "9.9.9.9", "port": 3, "src": "d", "role": 1, "last": now}, {"ip": "1.1.1.1", "port": 4, "src": "c", "role": 0, "last": now},
            {"ip": "4.4.4.4", "port": 5, "src": "a", "role": 1, "last": now - 2 * 86400}]
    fake_store = SimpleNamespace(peers=SimpleNamespace(enabled=True, peers_of=lambda ih, n: rows))
    assert S.known_peers(fake_store, "ab" * 20, now) == [("8.8.8.8", 1), ("9.9.9.9", 3)]
    assert S.is_global("8.8.8.8") and not S.is_global("192.168.1.1") and not S.is_global("x")
    print("known peers for re-scans: OK")

    # ------------------------------------------------------------ 3 real worker processes
    S.RESTART_MIN = 0.5
    d = tempfile.mkdtemp()
    st = Store(d)
    st.sched = "fixed"
    for i in range(60):
        st.add_hash(H(i), "bep51")
    for i in range(3):
        st.add_hash("ff" + H(100 + i)[2:], "bep51")           # these fail (no metadata)
    cr = S.ShardedCrawler(st, {"engine_class": "fake_engine:FakeEngine", "max_probes": 12, "port": 7000, "job_s": 0.15,
                                "connection_speed": 90, "refresh": True, "refresh_share": 0.25}, 3)
    cr.start()
    assert wait(lambda: all(w.alive for w in cr.workers) and all(w.live for w in cr.workers)), "workers report"
    assert wait(lambda: all(H(i) in st.torrents for i in range(60)), 30), len(st.torrents)
    # + the hash every worker sees 10 times and the one each worker discovers by itself: probed too
    assert wait(lambda: st.counters.get("metadata_ok", 0) >= 64)
    time.sleep(0.5)
    assert st.counters["metadata_ok"] == 64 and len(st.torrents) == 64, (st.counters["metadata_ok"], len(st.torrents))
    assert wait(lambda: all(st.hashes.get("ff" + H(100 + i)[2:], {}).get("status") != "pending" for i in range(3)))
    ports = sorted(w.live["port"] for w in cr.workers)
    assert ports == [7000, 7001, 7002], ports
    started = lambda: [w.live.get("started", 0) for w in cr.workers]          # telemetry arrives every 2 s
    assert wait(lambda: all(n > 0 for n in started()) and sum(started()) >= 67, 10), started()
    started = started()
    # discovery: the hash every worker saw 10 times arrived, promoted, counted 30 times
    h = st.hashes.get("aa" * 20) or {}
    assert "aa" * 20 in st.torrents or h.get("hits", 0) >= 2, h
    own = [hashlib.sha1(f"own-{p}".encode()).hexdigest() for p in (7000, 7001, 7002)]
    assert wait(lambda: all(x in st.hashes or x in st.torrents for x in own))
    assert st.counters["hash_events"] >= 30 + 3
    print("3 workers: every hash probed once, metadata and health in the Store, failures marked, discovery: OK", started)
    assert all((w.live.get("diag") or {}).get("heavy") == 0 for w in cr.workers), [w.live.get("diag") for w in cr.workers]
    assert all((w.live.get("diag") or {}).get("hp") == 0 and (w.live.get("diag") or {}).get("known") == 0 for w in cr.workers)
    rep = cr.workers_report()
    assert all(isinstance(r["diag"], dict) and r["diag"].get("heavy") == 0 and "mb_h" in r for r in rep), rep
    assert sum(r["finished"] for r in rep) >= 64, [r["finished"] for r in rep]
    print("workers do not load the web/Store/numpy (main script not re-run); no peer lists left behind: OK")

    # re-scans requested from the panel go out as forced refreshes
    before = st.counters.get("health_checks", 0)
    assert st.request_refresh([H(1), H(2), H(3)]) == 3
    assert wait(lambda: st.counters.get("health_checks", 0) >= before + 3), (before, st.counters.get("health_checks"))
    assert wait(lambda: all(st.get(H(i))["seeders"] == 4 for i in (1, 2, 3))), [st.get(H(i))["seeders"] for i in (1, 2, 3)]
    print("forced re-scans through the workers: OK")

    # settings: totals divided among the workers; memory level propagated
    cr.apply_setting("connection_speed", 120)
    cr.set_memory_pressure(1)
    assert wait(lambda: all(w.live.get("cfg_connection_speed") == 40 and w.live.get("memory_level") == 1 for w in cr.workers))
    cr.apply_setting("probe_timeout", 77)
    assert wait(lambda: all(w.live.get("cfg_probe_timeout") == 77 for w in cr.workers))
    assert cr.max_probes_now() == 6, "memory guard halves the probes handed out"
    cr.set_memory_pressure(0)
    trk = ["udp://127.0.0.1:1/announce", "http://127.0.0.1:2/announce"]
    cr.apply_setting("trackers", trk)                   # 5.2: the tracker list edited in Admin -> Trackers (not split)
    cr.apply_setting("probe_trackers", True)
    assert wait(lambda: all(w.live.get("cfg_trackers") == trk and w.live.get("cfg_probe_trackers") is True
                            for w in cr.workers)), [w.live.get("cfg_trackers") for w in cr.workers]
    assert S.worker_cfg(cr.cfg, 1, 3)["trackers"] == trk, "a restarted worker starts with the new list"
    cr.apply_setting("probe_trackers", False)
    print("live settings split per worker, tracker list to every worker, memory pressure propagated: OK")

    # telemetry: sums, tracker counters, history point
    cr._record_point(time.time())
    lv = cr.snapshot()
    assert lv["rx_bps"] == 300 and lv["dht_nodes"] == 30 and lv["workers_alive"] == 3 and len(lv["workers"]) == 3, lv
    assert lv["incoming_connections"] == 3 and lv["cpu"] >= 15 and lv["probe_timeout_now"] == 60
    tr = cr.tracker_report()
    assert tr and tr[0]["scrape_ok"] == 6 and tr[0]["scrape_fail"] == 3, tr
    pt = st.get_history(600)[-1]
    assert pt.get("workers") == 3 and "dispatch_ms" in pt, pt
    print("telemetry aggregated (rx, DHT nodes, incoming, CPU, trackers), history point with workers: OK")

    # a worker dies with probes in flight: they go back to the queue, it is restarted
    for i in range(200, 230):
        st.add_hash(H(i), "bep51")
    cr.apply_setting("job_s", 3.0)
    victim = cr.workers[1]
    assert wait(lambda: len(victim.inflight) > 0, 10)
    lost = [ih for ih, k in victim.inflight.items() if k == "fetch"]
    pid = victim.proc.pid
    os.kill(pid, signal.SIGKILL)
    assert wait(lambda: victim.restarts == 1 and victim.alive and victim.proc.pid != pid, 20), (victim.restarts, victim.alive)
    cr.apply_setting("job_s", 0.1)
    assert wait(lambda: all(H(i) in st.torrents for i in range(200, 230)), 40), [H(i) in st.torrents for i in range(200, 230)]
    assert all(ih in st.torrents for ih in lost) and st.counters["worker_restarts"] == 1
    print(f"worker killed with {len(lost)} probes in flight: restarted, probes requeued and indexed: OK")

    # memory safety net: a worker above its cap is stopped in order and started again at once (not a failure)
    S.WORKER_CAP_MIN, S.RECYCLE_GAP = 1, 0.5
    for i in range(300, 330):
        st.add_hash(H(i), "bep51")
    restarts = [w.restarts for w in cr.workers]
    cr.set_memory_budget(1)                                   # cap 1 MB: every worker is "over"
    assert wait(lambda: st.counters.get("worker_recycles", 0) >= 2, 30), st.counters.get("worker_recycles")
    cr.set_memory_budget(0)                                   # no budget known: no caps
    assert wait(lambda: all(w.alive for w in cr.workers), 20)
    assert [w.restarts for w in cr.workers] == restarts, "a recycle is not counted as a crash"
    assert sum(w.recycles for w in cr.workers) == st.counters["worker_recycles"]
    assert wait(lambda: all(H(i) in st.torrents for i in range(300, 330)), 40), "probes cut by a recycle are requeued"
    rep = cr.workers_report()
    assert all("recycles" in r and "cap_mb" in r for r in rep)
    print(f"memory cap: {st.counters['worker_recycles']} worker(s) recycled, restarted at once, probes requeued: OK")

    # clean stop: every worker saves its DHT state
    t0 = time.time()
    cr.stop()
    assert time.time() - t0 < 30 and not any(w.proc.is_alive() for w in cr.workers)
    for i in range(3):
        assert os.path.exists(os.path.join(d, "dht_state.bin" if i == 0 else f"dht_state-{i}.bin")), i
    st.close()
    print("clean stop: DHT state of every worker saved: OK")
    print("ALL OK (shards)")


if __name__ == "__main__":
    main()
