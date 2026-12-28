"""
Demo mode: generates SYNTHETIC activity (random infohashes and made-up names based on
free software / public-domain content) to try the web without a network.
It uses the same real Store, so search, JSON and analytics are genuinely exercised.
"""
import hashlib
import math
import os
import random
import threading
import time

from memstat import process_memory
from shards import flow_counts
from trackers import DHT_SCRAPE_URL


BASES = [
    ("Debian {v} amd64 netinst", ["debian-{v}-amd64-netinst.iso"], 650),
    ("Ubuntu {v} LTS Desktop", ["ubuntu-{v}-desktop-amd64.iso"], 5800),
    ("Fedora Workstation Live {v}", ["Fedora-Workstation-Live-{v}.iso"], 2200),
    ("Arch Linux {y}.{m}.01 x86_64", ["archlinux-{y}.{m}.01-x86_64.iso"], 1100),
    ("Big Buck Bunny 1080p", ["Big.Buck.Bunny.1080p.mkv", "subs/en.srt", "subs/es.srt"], 700),
    ("Sintel 4K Open Movie", ["Sintel.4K.mkv", "poster.jpg"], 3400),
    ("Tears of Steel {q}", ["Tears.of.Steel.{q}.mp4"], 900),
    ("Wikipedia dump {y}-{m}", ["enwiki-{y}{m}01-pages-articles.xml.bz2"], 21000),
    ("LibreOffice {v} Win x64", ["LibreOffice_{v}_Win_x86-64.msi"], 340),
    ("Blender {v} Linux x64", ["blender-{v}-linux-x64.tar.xz"], 280),
    ("OpenStreetMap planet extract {y}", ["planet-{y}.osm.pbf"], 68000),
    ("Linux Kernel Source {v}", ["linux-{v}.tar.xz"], 140),
]
# synthetic peers: ONLY documentation ranges (RFC 5737), never real IPs. A small group of "regulars"
# shows up in many torrents so that the panel's peer search has matches to show.
PEER_POOL = [f"{net}.{i}" for net in ("192.0.2", "198.51.100", "203.0.113") for i in range(1, 255)]
PEER_REGULARS = PEER_POOL[:25]
CLIENTS = ["qBittorrent 4.6.5", "Transmission 4.0.6", "Deluge 2.1.1", "libtorrent 2.0.10", "µTorrent 3.6", "BiglyBT 3.6"]
SHOWS = ["Open Source Stories", "Public Domain Theatre", "The Linux Chronicles", "Creative Commons Weekly", "Blender Foundation Shorts"]
ARTISTS = ["Free Music Archive Jazz Collection", "Public Domain Classical Piano", "Creative Commons Ambient Sessions"]


def _series(rng):
    show = rng.choice(SHOWS)
    s, eps = rng.randint(1, 8), rng.randint(6, 24)
    q = rng.choice(["720p", "1080p", "2160p"])
    name = f"{show} S{s:02d} {q} Complete"
    root = f"{show} S{s:02d}"
    files = []
    for e in range(1, eps + 1):
        files.append((f"{root}/Season {s}/{show.replace(' ', '.')}.S{s:02d}E{e:02d}.{q}.mkv", int(rng.uniform(0.6, 1.6) * {"720p": 700, "1080p": 1800, "2160p": 5200}[q] * 2 ** 20)))
        files.append((f"{root}/Subs/S{s:02d}E{e:02d}.en.srt", rng.randint(30_000, 90_000)))
    files.append((f"{root}/Extras/making-of.mkv", rng.randint(200, 900) * 2 ** 20))
    files.append((f"{root}/README.txt", 2_000))
    return name, files


def _album(rng):
    artist = rng.choice(ARTISTS)
    y = rng.randint(1998, 2025)
    name = f"{artist} {y} FLAC"
    files = []
    for cd in (1, 2) if rng.random() < 0.4 else (1,):
        for t in range(1, rng.randint(8, 16) + 1):
            files.append((f"{name}/CD{cd}/{t:02d} - Track {t}.flac", rng.randint(20, 45) * 2 ** 20))
    files += [(f"{name}/cover.jpg", 400_000), (f"{name}/{name}.cue", 3_000)]
    return name, files


def _ebooks(rng):
    n = rng.choice([50, 100, 250, 500])
    name = f"Project Gutenberg Top {n} ebooks"
    files = [(f"{name}/{['Fiction', 'Science', 'History', 'Poetry'][i % 4]}/ebook_{i + 1:04d}.epub", rng.randint(200_000, 3_000_000)) for i in range(n)]
    return name, files


def _photos(rng):
    n = rng.choice([40, 120, 300])
    name = f"Creative Commons Photo Pack {n}"
    files = [(f"{name}/{['Nature', 'Cities', 'People'][i % 3]}/img_{i + 1:04d}.jpg", rng.randint(500_000, 6_000_000)) for i in range(n)]
    return name, files


def _fake(rng):
    r = rng.random()
    if r < 0.18:
        return _series(rng)
    if r < 0.30:
        return _album(rng)
    if r < 0.38:
        return _ebooks(rng)
    if r < 0.44:
        return _photos(rng)
    tpl, files, mb = rng.choice(BASES)
    ctx = {"v": f"{rng.randint(1, 24)}.{rng.randint(0, 12)}", "y": rng.randint(2019, 2026), "m": f"{rng.randint(1, 12):02d}",
           "q": rng.choice(["720p", "1080p", "4K"])}
    name = tpl.format(**ctx)
    total = int(mb * 1024 * 1024 * rng.uniform(0.7, 1.3))
    out = []
    for j, f in enumerate(files):
        path = f.format(**ctx)
        out.append((path if len(files) == 1 else f"{name}/{path}", total if j == 0 else rng.randint(5_000, 400_000)))
    return name, out


class DemoCrawler(threading.Thread):
    def __init__(self, store, cfg=None):
        super().__init__(daemon=True, name="demo-crawler")
        self.store = store
        self.stop_evt = threading.Event()
        self.rng = random.Random()
        self.live = {}
        self.pending = []  # (ready_at, ih)
        self.rx_total = self.tx_total = 0
        self.error = None
        self.t0 = time.time()
        self.cfg = {"max_probes": 150, "connection_speed": 30, "connections_limit": 3000, "probe_timeout": 90,
                    "nopeer_giveup": 30, "refresh_share": 0.15, "refresh_share_max": 0.40, "sample_qps": 5,
                    "bep51_buffer": 2000, "trackers": list(self.DEMO_TRACKERS)}
        self.cfg.update(cfg or {})
        from sysload import CpuMeter
        self.cpu = CpuMeter()                   # the real CPU of this process (the demo is cheap: low figures)

    def stop(self):
        self.stop_evt.set()

    def apply_setting(self, key, value):              # the admin panel works in the demo too (nothing to tune)
        self.cfg[key] = value

    from trackers import DEFAULT_TRACKERS as DEMO_TRACKERS
    DEMO_TRACKERS = DEMO_TRACKERS[:8]

    def _seed_graves(self, now):
        """5.2: synthetic tombstones (dead torrents removed) for the "gone" torrent page and the Dead torrents card."""
        st, rng = self.store, self.rng
        if st.graves.count():
            return
        from colstore import CATEGORY_LIST
        from textutil import summarize_files
        graves = []
        for _ in range(40):
            name, files = _fake(rng)
            _f, n_files, cat, _e = summarize_files(files, name, 10)
            idx = int(now - rng.uniform(90, 700) * 86400)
            alive = idx + int(rng.uniform(1, 80) * 86400)
            purged = min(alive + int(rng.uniform(61, 75) * 86400), int(now) - 3600)
            graves.append({"ih": hashlib.sha1(os.urandom(20)).hexdigest(), "name": name, "indexed_at": idx, "alive_at": alive,
                           "purged_at": purged, "checked_at": purged - rng.randint(3600, 86400 * 2),
                           "size": sum(sz for _, sz in files), "files": n_files, "peak_seeders": int(rng.lognormvariate(1.5, 1.2)),
                           "cat": CATEGORY_LIST.index(cat) if cat in CATEGORY_LIST else len(CATEGORY_LIST) - 1})
            st.counters["dead_purged"] += 1
            st.counters["dead_life_s_" + cat] += alive - idx
            st.counters["dead_n_" + cat] += 1
        st.graves.add(graves)
        st.counters["revived"] += 2
        print(f"[demo] tombstone example: /torrent/{graves[0]['ih']}")

    def _detail(self, seeds, peers, src, now, fake=False):
        """Synthetic per-tracker breakdown: one usually sees almost everything, others a part, some fail; few are connected."""
        rng, tr = self.rng, []
        for i, u in enumerate(self.DEMO_TRACKERS):
            if src != "scrape" or rng.random() < (0.15 if i else 0.03):
                tr.append({"u": u, "e": rng.choice(["timed out", "host not found", "connection refused"])})
                continue
            f = 1.0 if i == 0 else rng.uniform(0, 0.8)
            tr.append({"u": u, "s": int(seeds * f), "l": int(peers * f), "r": min(int((seeds + peers) * f), 200)})
        if src == "scrape" and not any("s" in t and t["s"] == seeds for t in tr):
            tr[0] = {"u": tr[0]["u"], "s": seeds, "l": peers, "r": min(seeds + peers, 200)}
        if seeds + peers and rng.random() < 0.7:          # 5.2: the DHT's own estimate (BEP 33), next to the trackers
            tr.insert(0, {"u": DHT_SCRAPE_URL, "s": int(seeds * rng.uniform(0.6, 1.1)), "l": int(peers * rng.uniform(0.6, 1.1))})
        cs = 0 if not seeds else min(seeds, int(rng.choice([0, 0, 1, 2, 3, 5]) * (1 + seeds / 200)))
        cp = min(peers, rng.randint(0, 6))
        if fake:                                 # a swarm only the trackers believe in: nobody answers
            cs = cp = 0
        return {"at": int(now), "tr": tr, "cs": cs, "cp": cp, "ci": 0 if fake else cs + cp + rng.randint(0, 2),
                "dht": rng.randint(0, 80) if seeds + peers else rng.randint(0, 3), "md": int(rng.random() < 0.9)}

    def tracker_report(self):
        now, out = int(time.time()), []
        for i, u in enumerate(self.cfg.get("trackers") or self.DEMO_TRACKERS):
            ok, fail = max(900 - i * 150, 0), 10 + i * 90
            out.append({"url": u, "configured": True, "scrape_ok": ok, "scrape_fail": fail, "announce_ok": max(880 - i * 150, 0),
                        "announce_fail": 15 + i * 80, "last_ok": now - 5 - i * 3600 * 5 if ok else 0, "last_fail": now - 60,
                        "last_error": "timed out" if i else "", "scrape_rate": round(ok / (ok + fail), 3)})
        return out

    def _add_torrent(self, ih, now):
        rng, st = self.rng, self.store
        name, files = _fake(rng)
        seeds = int(rng.lognormvariate(2.5, 1.5))
        peers = int(seeds * rng.uniform(0.3, 3))
        dead = rng.random() < 0.08                              # some of the torrents have had no activity for days
        if dead:
            seeds = peers = 0
        fake = not dead and rng.random() < 0.12                 # inflated figures: trackers claim it, nobody is reachable
        if fake:
            seeds, peers = seeds * 20 + rng.randint(50, 900), peers * 10 + rng.randint(20, 400)
        st.save_torrent(ih, {
            "name": name, "size": sum(s for _, s in files), "files": files,
            "piece_length": 262144 * rng.choice([1, 2, 4, 8]),
            "created": int(now - rng.randint(0, 86400 * 900)),
            "comment": "synthetic torrent (demo mode)", "created_by": "demo",
            "trackers": ["udp://tracker.opentrackr.org:1337/announce", "udp://open.tracker.cl:1337/announce"],
        })
        if ih in st.torrents:
            n = 6 if dead else rng.choice([0, 0, 1, 3, 6, 10])   # earlier measurements (for the health chart)
            nrep = 3 if dead else rng.choice([1, 2, 3, 4])
            for k in range(n):
                ts = int(now - (n - k) * 21600 - rng.randint(0, 900))
                s_k = 0 if dead else max(0, int(seeds * rng.uniform(0.5, 1.5)))
                st.update_health(ih, s_k, int(s_k * 0.6), "scrape", nrep, at=ts,
                                 detail=self._detail(s_k, int(s_k * 0.6), "scrape", ts, fake))
            src = "scrape" if (dead or fake or rng.random() < 0.8) else "swarm"
            # when it was last scanned: most just now, some hours or days ago (the scan coverage in Analytics)
            last = int(now - rng.choice([0, 0, 0, 0, rng.uniform(6, 20) * 3600, rng.uniform(1, 9) * 86400]))
            d = self._detail(seeds, peers, src, last, fake)
            if src != "scrape":                  # without a tracker, all there is is what was connected
                seeds, peers = d["cs"], d["cp"]
            st.update_health(ih, max(seeds, d["cs"]), peers, src, nrep if src == "scrape" else 0, detail=d, at=last)
            if not dead:
                self._add_peers(ih, now, seeds, peers)
        st.counters["metadata_ok"] += 1

    def _add_peers(self, ih, now, seeds, peers):
        rng = self.rng
        n = min(40, max(1, (seeds + peers) // 3))
        ips = rng.sample(PEER_POOL, n)
        if rng.random() < 0.35:
            ips += rng.sample(PEER_REGULARS, rng.randint(1, 4))
        for ip in set(ips):
            role = rng.choice([1, 1, 0, -1]) if seeds else rng.choice([0, -1])
            self.store.peers.note(ih, ip, rng.randint(1025, 65000) if rng.random() < 0.8 else 6881, role,
                                  rng.choice(CLIENTS) if role != -1 else "", "c" if role != -1 else rng.choice("da"),
                                  now=now - rng.randint(0, 3600))

    def run(self):
        last_pt = 0.0
        self._seed_graves(time.time())
        stt = self.store.stats                      # 5.5: a mark 30 days back, so the demo shows a full "last 30 days" window
        with stt.lock:
            if len(stt.days) <= 1 and (not stt.days or stt.days[0]["t"] > time.time() - 86400):
                stt.days.insert(0, {"t": int(time.time() - 30 * 86400 + 3600), "c": {}, "s": {}, "rx": 0, "tx": 0})
                stt._win_cache = (0.0, None)
        while not self.stop_evt.is_set():
            now = time.time()
            wave = 0.6 + 0.4 * math.sin((now - self.t0) / 40)
            for _ in range(self.rng.randint(0, int(4 * wave) + 1)):
                ih = hashlib.sha1(os.urandom(20)).hexdigest()
                src = self.rng.choice(["announce", "get_peers", "bep51", "bep51"])
                if self.store.add_hash(ih, src, prio=src != "bep51"):
                    self.pending.append((now + self.rng.uniform(2, 20), ih))
            for _ in range(20):                                     # "Probe peers now" from the panel
                fih = self.store.next_forced()
                if not fih:
                    break
                r = self.store.torrents.get(fih)
                if r:
                    self._add_peers(fih, now, max(r["seeders"], 1), r["peers"])
                    self.store.update_health(fih, r["seeders"], r["peers"], "scrape", 2,
                                             detail=self._detail(r["seeders"], r["peers"], "scrape", now))
            due = [p for p in self.pending if p[0] <= now]
            self.pending = [p for p in self.pending if p[0] > now]
            for _, ih in due:
                hs = self.store.hashes.get(ih)
                if hs is not None:                                  # which queue it came from (Success by queue card)
                    qk = self.rng.choice(["peer", "prio", "prio", "getpeers", "getpeers", "getpeers", "other"])
                    hs["qk"] = qk
                    self.store.counters["probes_" + qk] += 1
                    if qk == "prio" and self.rng.random() < 0.3:     # promoted by the tracker pre-scrape
                        hs["ps"] = 2
                        self.store.counters["probes_prescraped"] += 1
                cn = self.store.counters                             # Connections card (transport, PEX, seeders reached)
                seeded = self.rng.randint(0, 1)
                cn["scans"] += 2
                cn["bep33_probes"] += self.rng.randint(1, 2)
                cn["bep33_replies"] += self.rng.randint(2, 9)
                cn["scans_reached"] += 1 + seeded
                cn["scans_seeded"] += seeded
                cn["seeds_reached"] += seeded * self.rng.randint(1, 6)
                for k, lo, hi in (("conn_utp_ok", 1, 6), ("conn_utp_fail", 0, 5), ("conn_tcp_ok", 0, 4), ("conn_tcp_fail", 0, 6),
                                  ("pex_msgs", 0, 3), ("pex_peers", 0, 20), ("pex_connects", 0, 4), ("incoming_utp", 0, 1),
                                  # 5.7: Analytics → Connections (session endings, handshakes, TCP joining uTP)
                                  ("conn_fail_timeout", 2, 9), ("conn_fail_refused", 0, 3), ("conn_fail_unreach", 0, 1),
                                  ("conn_fail_other", 0, 1), ("conn_hs_fail", 0, 2), ("conn_cancelled", 0, 2),
                                  ("hs_out_mse", 0, 3), ("hs_out_plain", 0, 3), ("hs_in_mse", 0, 1), ("hs_in_plain", 0, 1),
                                  ("conn_tcp_joined", 0, 6), ("conn_mse_retry", 0, 2), ("incoming_tcp", 0, 1)):
                    cn[k] += self.rng.randint(lo, hi)
                if self.rng.random() < 0.25:
                    why = self.rng.choice(["fail_nopeers"] * 5 + ["fail_noconnect"] * 3 + ["fail_nometa"] * 2)
                    self.store.counters[why] += 1
                    if self.rng.random() < 0.6:
                        self.store.counters["probe_idle_end"] += 1       # 5.6: ended once nothing was left to try
                    self.store.mark_failed(ih)
                    continue
                b = self.rng.choice(["lt10", "lt10", "lt10", "lt20", "lt20", "lt30", "lt45", "lt60", "lt90"])
                self.store.counters["meta_t_" + b] += 1
                self._add_torrent(ih, now)
            for _ in range(self.rng.randint(0, 6)):
                self.store.note_node(f"10.{self.rng.randint(0, 255)}.{self.rng.randint(0, 255)}.{self.rng.randint(1, 254)}:{self.rng.randint(1025, 65000)}")
                self.store.note_peer(f"192.0.2.{self.rng.randint(1, 254)}.{self.rng.randint(0, 99999)}")
            rx = 80_000 * wave * self.rng.uniform(0.6, 1.4)
            tx = 35_000 * wave * self.rng.uniform(0.6, 1.4)
            q = self.rng.randint(0, 8)
            self.store.counters["bep51_queries"] += q
            self.store.counters["bep51_replies"] += int(q * 0.6)
            self.store.counters["dead_peers_marked"] += self.rng.randint(0, 6)
            self.store.counters["dead_peer_skips"] += self.rng.randint(0, 9)
            self.store.counters["bep51_nodes_rotated"] += int(self.rng.random() < 0.3)
            for k, lo, hi in (("dht_q_out_get_peers", 20, 60), ("dht_q_out_find_node", 5, 20), ("dht_q_out_sample_infohashes", 0, 8),
                              ("dht_q_out_ping", 0, 4), ("dht_q_in_get_peers", 5, 30), ("dht_q_in_find_node", 5, 25),
                              ("dht_q_in_ping", 2, 10), ("dht_q_in_announce_peer", 0, 3), ("dht_q_in_sample_infohashes", 0, 2),
                              ("dht_q_in_other", 0, 1), ("dht_q_in_ignored", 0, 12), ("dht_q_in_dropped", 0, 1), ("dht_q_timeouts", 8, 30),
                              ("dht_q_skipped_bad", 4, 15), ("dht_bad_marked", 6, 20), ("dht_lookups_early", 0, 2),
                              ("dht_q_cancelled", 0, 4), ("origin_asked", 8, 12), ("origin_gave", 3, 8), ("origin_only", 0, 3),
                              ("metadata_ok_origin", 0, 1), ("dht_lookups_resumed", 0, 1),
                              ("metadata_ok_resumed", 0, 1), ("conn_try_fetch", 10, 30), ("conn_try_refresh", 8, 25),
                              ("conn_try_after_meta", 0, 4), ("conn_try_good", 0, 5), ("conn_hs_closed", 0, 2), ("conn_hs_timeout", 0, 1), ("failed_skipped", 0, 9)):
                self.store.counters[k] += self.rng.randint(lo, hi)        # 5.7: the DHT node's queries
            self.store.stats.add_traffic(rx, tx)
            self.rx_total += rx
            self.tx_total += tx
            self.live.update({
                "rx_bps": rx, "tx_bps": tx, "rx_total": int(self.rx_total), "tx_total": int(self.tx_total),
                "dht_nodes": int(600 + 200 * wave + self.rng.randint(-20, 20)),
                "peers_connected": int(30 * wave + self.rng.randint(0, 10)),
                "peers_half_open": self.rng.randint(0, 8),
                "active_probes": len(self.pending), "sampling": True,
                "bep51_nodes_answering": int(900 + 300 * wave), "bep51_nodes_new": self.rng.randint(2000, 4000),
                "bep51_nodes_stale": self.rng.randint(0, 40),
                "dead_peers": int(4000 + 1500 * wave),
            })
            if now - last_pt >= 10 or not last_pt:
                last_pt = now
                light = self.store.light_candidates(20, now, min_age=600)     # the batch scrape's light scan (scraper.py)
                if light:
                    self.store.update_light({ih: (self.rng.choice([0, 0, 0, 2, 9]), self.rng.choice([0, 1, 4]), 3) for ih in light}, now)
                    self.store.counters["batch_scrapes"] += 1
                    self.store.counters["prescrape_asked"] += 35
                    self.store.counters["prescrape_hits"] += self.rng.randint(0, 6)
                from records import adaptive_share
                cpu = self.cpu.sample() or (0.0, 0.0)
                share = adaptive_share(0.15, 0.40, getattr(self.store, "overdue_n", 0), getattr(self.store, "live_count", 0))
                self.live.update({"cpu": cpu[0], "cpu_pct": cpu[1], "cpu_cores": self.cpu.cores,
                                  "loop_ms": round(self.rng.uniform(5, 60), 1), "cpu_brake": 1.0,
                                  "refresh_share_now": round(share, 3), "refresh_target": int(round(150 * share)),
                                  "max_probes_now": 150, "probe_timeout_now": 60})
                self.live.update(self.store.rescan_stats())
                a = self.store.analytics()
                lv = self.live
                self.store.record_point({
                    "t": int(now), "rx_bps": round(lv["rx_bps"]), "tx_bps": round(lv["tx_bps"]),
                    "dht_nodes": lv["dht_nodes"], "peers": lv["peers_connected"],
                    "connections": lv["peers_connected"] + lv["peers_half_open"],
                    "probes": lv["active_probes"], "torrents": a["all"]["torrents"], "files": a["all"]["files"],
                    "hashes": a["hashes_discovered"], "pending": a["hashes_pending"],
                    "ok": a["counters"].get("metadata_ok", 0), "fail": a["counters"].get("probe_timeouts", 0),
                    "drop": a["counters"].get("stale_dropped", 0),
                    "bq": a["counters"].get("bep51_queries", 0), "br": a["counters"].get("bep51_replies", 0),
                    "verified": a["all"]["verified"],
                    "chk": a["counters"].get("health_checks", 0), "overdue": a["all"]["overdue"],
                    "dpg": a["counters"].get("dead_purged", 0), **flow_counts(a["counters"]),
                    "cpu": lv["cpu"], "cpu_cores": lv["cpu_cores"], "loop_ms": lv["loop_ms"],
                    "mem_mb": (process_memory().get("rss_anon_mb") or 0), "rprobes": self.rng.randint(15, 30),
                })
            time.sleep(1)

    def snapshot(self):
        lv = dict(self.live)
        n = int(self.cfg.get("workers") or 0) or 3  # the Crawler processes card (--demo --workers N)
        now = time.time()
        lv["workers"] = [{"i": i, "port": 6881 + i, "alive": True, "restarts": int(i == 1),
                          "uptime": int(now - self.t0), "dht_nodes": 180 + 37 * i, "probes": int(lv.get("active_probes", 40) / n),
                          "loop_ms": round(8 + 6 * i + self.rng.random() * 4, 1), "cpu": round(25 + 20 * i + self.rng.random() * 10, 1),
                          "cpu_brake": 1.0, "rx_bps": 120000 + 9000 * i, "tx_bps": 60000 + 4000 * i, "mem_mb": 95 + 7 * i,
                          "incoming": 0 if i == n - 1 else 40 + i, "peers": 300 + 20 * i, "dht_ro": i > 0,
                          "share": round((0.7 if i == 0 else 1.0) / (0.7 + (n - 1)), 3), "error": None} for i in range(n)]
        lv.update(workers_alive=n, workers_total=n, dispatch_ms=round(4 + self.rng.random() * 3, 1), dht_read_only_nodes=n - 1, cpu_balance=n > 1, dht_bad=40000 + int(self.rng.random() * 5000),
                  peer_transport=self.cfg.get("peer_transport", "both"), tcp_after_s=self.cfg.get("tcp_after_s", 1.0),
                  encryption=self.cfg.get("encryption", "prefer"))
        return lv
