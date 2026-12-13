"""A crawler engine without network for tests/test_shards.py: runs inside real worker processes (shards.worker_main)."""
import hashlib
import os
import threading
import time

from sysload import LoopBrake


class Job:
    def __init__(self, ih, kind, at):
        self.ih, self.kind, self.done_at = ih, kind, at


class FakeEngine:
    def __init__(self, store, cfg):
        self.store, self.cfg = store, dict(cfg)
        self.jobs = {}
        self.live = {"port": cfg["port"]}
        self.tracker_stats = {"udp://t.example:1/announce": {"scrape_ok": 2, "scrape_fail": 1, "announce_ok": 0,
                                                              "announce_fail": 0, "last_ok": 1, "last_fail": 2, "last_error": "x"}}
        self.brake = LoopBrake()
        self.stop_evt = threading.Event()
        self.error = None
        self.mem_level = 0
        self.started = []                       # every ih this worker was asked to probe

    def _tick(self, now):                       # replaced by shards.Link.tick
        pass

    def stop(self):
        self.stop_evt.set()

    def apply_setting(self, key, value):
        self.cfg[key] = value
        self.live["cfg_" + key] = value

    def set_memory_pressure(self, level):
        self.mem_level = level
        self.live["memory_level"] = level

    def _start_job(self, ih, kind):
        if ih.startswith("ee"):                 # cannot be started: reported like libtorrent's add_torrent failure
            self.store.mark_failed(ih) if kind == "fetch" else self.store.defer_refresh(ih)
            return
        self.started.append((ih, kind))
        self.live["started"] = len(self.started)
        self.jobs[ih] = Job(ih, kind, time.time() + float(self.cfg.get("job_s", 0.2)))

    def snapshot(self):
        lv = dict(self.live)
        lv.update(rx_bps=100, tx_bps=50, dht_nodes=10, incoming_connections=1, cpu=5.0, loop_ms=3.0,
                  probe_timeout_now=60, active_probes=len(self.jobs))
        return lv

    def run(self):
        st, me = self.store, self.cfg.get("worker_tag", str(self.cfg["port"]))
        # discovery: the same hash many times (only 2 sightings travel) and one hash of its own
        for _ in range(10):
            st.add_hash("aa" * 20, "get_peers")
        st.add_hash(hashlib.sha1(f"own-{me}".encode()).hexdigest(), "bep51")
        st.note_node(f"1.2.3.{self.cfg['port'] % 250}:6881")
        while not self.stop_evt.is_set():
            now = time.time()
            for ih, j in list(self.jobs.items()):
                if now >= j.done_at:
                    if j.kind == "fetch":
                        if ih.startswith("ff"):
                            st.counters["fail_nometa"] += 1
                            st.mark_failed(ih)
                        else:
                            st.save_torrent(ih, {"name": f"fake {ih[:8]}", "size": 1000, "files": [("a.bin", 1000)],
                                                 "piece_length": 16384})
                            st.counters["metadata_ok"] += 1
                            st.update_health(ih, 3, 1, "scrape", 1, detail={"at": int(now), "tr": [], "cs": 2, "cp": 1, "ci": 3, "dht": 0, "md": 1})
                    else:
                        st.update_health(ih, 5, 2, "scrape", 1, detail={"at": int(now), "tr": [], "cs": 4, "cp": 1, "ci": 5, "dht": 0, "md": 0})
                    st.stats.add_traffic(1000, 500)
                    del self.jobs[ih]
            self._tick(now)
            time.sleep(0.02)
        with open(self.cfg["state_file"], "w") as f:      # what libtorrent's _save_state does on stop
            f.write(f"state of worker port {self.cfg['port']} pid {os.getpid()}")
