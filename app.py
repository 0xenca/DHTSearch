#!/usr/bin/env python3
"""Torrent search engine on top of the DHT + analytics. See README.md."""
from memstat import process_memory, trim, tune_malloc
tune_malloc()                                       # before anything allocates much or starts threads (see memstat.py)

import argparse
import atexit
import logging
import os
import re
import signal
import sys
import threading
import time

from flask import Flask, abort, jsonify, request, send_from_directory

import admin
from version import VERSION_DATE, __version__, info as version_info

TORRENT_HISTORY_DAYS = 30                           # the torrent page shows at most this much health history
# 5.6 settings handed to the engines as they are (clamped to their settings.SPEC range) and the re-scan intervals (Store)
ENGINE_KEYS = ("fetch_lookups", "relookup_s", "fetch_idle_end_s", "bep51_nodes_max", "bep51_rotate",
               "tcp_after_s", "dht_full_nodes", "dht_in_qps",          # numbers passed to the engine as they are (clamped)
               "dht_bad_min", "dht_bad_max", "lookup_enough", "after_meta_conns")
CHOICE_KEYS = ("peer_transport", "encryption")                        # 5.7: one of settings.CHOICES (else the default)
SCAN_KEYS = ("scan_alive_h", "scan_weak_h", "scan_quiet_h", "scan_claimed_h", "scan_dead_h", "scan_backoff_max_h")
from store import Store

ROOT = os.path.dirname(os.path.abspath(__file__))
app = Flask(__name__, static_folder=os.path.join(ROOT, "static"), static_url_path="/static")
STATE = {"store": None, "crawler": None, "mode": "live", "started": time.time()}
_HASH_RE = re.compile(r"^[0-9a-fA-F]{40}$")


@app.get("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.get("/torrent/<ih>")
def torrent_page(ih):
    """Dedicated page for a torrent (the page itself fetches its data from /api/torrent/<ih>)."""
    if not _HASH_RE.match(ih):
        abort(404)
    return send_from_directory(app.static_folder, "torrent.html")


@app.get("/api/search")
def api_search():
    return jsonify(STATE["store"].search(request.args.to_dict()))


@app.get("/api/suggest")
def api_suggest():
    return jsonify(STATE["store"].suggest(request.args.get("q", "")))


@app.get("/api/torrent/<ih>")
def api_torrent(ih):
    if not _HASH_RE.match(ih):
        return jsonify({"error": "invalid infohash"}), 400
    st = STATE["store"]
    rec = st.get(ih)
    if not rec:
        g = st.grave(ih)                            # purged as dead (5.2): 410 with its tombstone instead of 404
        if g:
            return jsonify({"gone": True, **g}), 410
        return jsonify({"error": "not found"}), 404
    g = st.graves.get(rec["ih"]) if st.graves.segs else None
    if g:                                           # purged once and indexed again
        rec["revived"] = {"purged_at": g["purged_at"], "first_indexed_at": g["indexed_at"], "alive_at": g["alive_at"]}
    hidden_by = rec.pop("hidden_by", [])
    cutoff = time.time() - TORRENT_HISTORY_DAYS * 86400
    rec["hh"] = [e for e in rec.get("hh") or [] if e[0] >= cutoff]
    if admin.is_admin():                            # the administrator also sees why it is hidden, and its peers
        rec["hidden_by"] = hidden_by
        rec["peers_known"] = st.peers.peers_of(rec["ih"], limit=300)
    elif hidden_by:                                 # hidden by the panel: for the public it does not exist
        return jsonify({"error": "not found"}), 404
    return jsonify(rec)


@app.get("/api/torrent/<ih>/related")
def api_related(ih):
    if not _HASH_RE.match(ih):
        return jsonify([]), 400
    if STATE["store"].is_hidden(ih) and not admin.is_admin():
        return jsonify([])                          # the same answer as for a torrent nobody has indexed
    return jsonify(STATE["store"].related(ih))


# 5.16: CPU and memory of the service and of each worker are for the administrator (Admin -> System), not for the public
_LOAD_LIVE = {"cpu", "cpu_pct", "cpu_cores", "cpu_brake", "cpu_balance", "loop_ms", "dispatch_ms", "mem_mb", "memory_level", "diag",
              "workers_mb_h", "kb_per_probe", "trim_freed_mb", "worker_cap_mb"}
_LOAD_WORKER = {"cpu", "cpu_brake", "loop_ms", "mem_mb", "cap_mb", "mb_h", "recycles", "finished", "diag", "pid"}
_LOAD_HISTORY = ("cpu", "cpu_cores", "loop_ms", "dispatch_ms", "mem_mb")


def _live():
    c = STATE["crawler"]
    return c.snapshot() if c else {}


@app.get("/api/stats")
def api_stats():
    lv = {k: v for k, v in _live().items() if k not in _LOAD_LIVE}
    lv["workers"] = [{k: v for k, v in w.items() if k not in _LOAD_WORKER} for w in lv.get("workers") or []]
    return jsonify({
        "version": __version__,
        "mode": STATE["mode"],
        "uptime": int(time.time() - STATE["started"]),
        "live": lv,
        "analytics": STATE["store"].public_analytics(),
    })


@admin.bp.get("/system")                            # /api/admin/system: only with a session (admin._guard)
def api_admin_system():
    hist = STATE["store"].get_history(_seconds())
    return jsonify({
        "live": _live(),
        "memory": dict(process_memory(), guard=STATE["guard"].info() if STATE.get("guard") else None,
                       workers_mb=_workers_mb(), **_workers_trend()),
        "history": [{k: p[k] for k in ("t", *_LOAD_HISTORY) if k in p} for p in hist],
    })


@app.get("/api/version")
def api_version():
    return jsonify(version_info())


def _workers_mb():
    cr = STATE.get("crawler")
    try:
        return cr.child_mem_mb() if cr is not None and hasattr(cr, "child_mem_mb") else None
    except Exception:
        return None


def _workers_trend():
    """Growth of the worker processes over the last hour (shards._mem_trend): MB/h, KB kept per finished probe, and what the
    periodic malloc trims gave back. Flat memory = 0 / 0."""
    lv = getattr(STATE.get("crawler"), "live", None) or {}
    return {k: lv.get(k) for k in ("workers_mb_h", "kb_per_probe", "trim_freed_mb")}


def _seconds():
    try:
        return int(request.args.get("seconds", 3600))
    except ValueError:
        return 3600


@app.get("/api/history")
def api_history():
    return jsonify([{k: v for k, v in p.items() if k not in _LOAD_HISTORY} for p in STATE["store"].public_history(_seconds())])


@app.get("/api/categories")
def api_categories():
    from textutil import ALL_CATEGORIES
    return jsonify(ALL_CATEGORIES)


@app.errorhandler(404)
def not_found(e):
    if request.path.startswith("/api/"):
        return jsonify({"error": "not found"}), 404
    return e


def _rss_mb():
    try:
        with open("/proc/self/status") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) // 1024
    except OSError:
        pass
    return 0


def trim_memory():
    """Returns free heap memory to the system (glibc does not do it by itself after peaks such as loading the journal
    or a compaction). Does not touch disk or data."""
    trim()


def _flusher(store, stop, every_10min=None):
    ticks = 0
    while not stop.wait(15):
        ticks += 1
        try:
            store.flush()
            if ticks % 40 == 0:                     # every ~10 min
                res = store.maintenance()
                if (res["failed_purged"] or res.get("checkpoint") or res.get("peers_expired") or res.get("peers_capped")
                        or res.get("dead_purged")):
                    trim_memory()
                    m = process_memory()
                    logging.info("maintenance: %s (RSS %s MB: program %s MB; cgroup %s MB of which page cache %s MB)", res,
                                 m.get("rss_mb"), m.get("rss_anon_mb"), (m.get("cgroup") or {}).get("total_mb"),
                                 (m.get("cgroup") or {}).get("page_cache_mb"))
                if every_10min:
                    every_10min()
            if ticks % 5760 == 0:                   # every ~24 h
                store.stats.compact_tiers()
        except Exception:
            logging.exception("error saving data")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--host", default="127.0.0.1", help="local only by default; 0.0.0.0 to expose it on the network")
    p.add_argument("--port", type=int, default=8080, help="web port")
    p.add_argument("--dht-port", type=int, default=6881, help="DHT and peer port of worker 0 (UDP: DHT + uTP, TCP: peers); worker i uses --dht-port + i")
    p.add_argument("--data-dir", default=None)
    p.add_argument("--max-probes", type=int, default=150, help="simultaneous metadata downloads (the bottleneck)")
    p.add_argument("--probe-timeout", type=int, default=90, help="MAX seconds waiting for metadata before giving up (the effective timeout adapts to how long recent successes took, ≥ 30 s)")
    p.add_argument("--connection-speed", type=int, default=30, help="peer connection attempts per second, in total (higher = more success and more connections)")
    p.add_argument("--nopeer-giveup", type=int, default=30, help="give up after N s on a probe with no candidate peer at all (0 = never): frees the slot for another hash")
    p.add_argument("--dead-peer-min", type=int, default=30, help="minutes an address that did not connect is skipped by every probe (0 = off)")
    p.add_argument("--dead-peers-max", type=int, default=200000, help="unreachable addresses remembered, in total (split among the workers; ~120 B each)")
    p.add_argument("--fetch-lookups", type=int, default=2, help="DHT lookups per metadata probe (1-4): the next one when every peer found was tried")
    p.add_argument("--relookup-s", type=int, default=20, help="seconds from the start of a metadata probe before it may search the DHT again (5-120)")
    p.add_argument("--fetch-idle-end-s", type=int, default=5, help="end a metadata probe N s after nothing is left to try (lookups done, peers tried); 0 = wait for the timeout")
    p.add_argument("--bep51-nodes-max", type=int, default=30000, help="DHT nodes kept for BEP 51 sampling, in total (split among the workers)")
    p.add_argument("--bep51-rotate", type=int, default=3, help="a node whose last N BEP 51 answers brought nothing new may be replaced when the pool is full (0 = never)")
    p.add_argument("--peer-transport", default="both", help="both (uTP first, TCP after --tcp-after-s), utp (uTP only) or tcp (TCP only)")
    p.add_argument("--tcp-after-s", type=float, default=1.0, help="seconds uTP has alone before TCP joins (0-5; ≥ 3 = TCP only once uTP got no answer)")
    p.add_argument("--encryption", default="prefer", help="peer handshake: prefer (MSE, plain once more if refused), plain or require")
    p.add_argument("--dht-full-nodes", type=int, default=16, help="workers whose DHT node answers others; the rest are read-only (BEP 43)")
    p.add_argument("--dht-in-qps", type=int, default=6000, help="incoming DHT queries answered per second, in total (split among the workers)")
    p.add_argument("--dht-bad-min", type=int, default=15, help="minutes a DHT node that did not answer is skipped by lookups (0 = off)")
    p.add_argument("--dht-bad-max", type=int, default=200000, help="silent DHT nodes remembered, in total (split among the workers; ~120 B each)")
    p.add_argument("--lookup-enough", type=int, default=3, help="a metadata probe's DHT search ends once this many nodes gave peers (0 = off)")
    p.add_argument("--no-lookup-resume", dest="lookup_resume", action="store_false",
                   help="a DHT search stopped by --lookup-enough does not go on when none of its peers gave the metadata")
    p.add_argument("--after-meta-conns", type=int, default=5, help="new connections a metadata probe may open once it has the metadata (0-100; 100 = no limit)")
    p.add_argument("--no-ask-origin", dest="ask_origin", action="store_false",
                   help="do not ask the DHT node whose BEP 51 sample brought a hash first in its metadata probe")
    p.add_argument("--failed-retry-h", type=int, default=6, help="hours a hash that gave no metadata is not probed again (0-24; 0 = only the last 20,000 failed hashes wait)")
    p.add_argument("--rules-scan-rate", type=int, default=1000, metavar="N", help="torrents already indexed that a new hide rule checks per second, in the background (50-20000)")
    p.add_argument("--getpeers-share", type=float, default=1.0, help="most of the metadata probes that may take hashes seen only in get_peers queries (0-1; 1 = no limit)")
    p.add_argument("--scan-alive-h", type=int, default=6, help="re-scan interval of alive torrents (hours)")
    p.add_argument("--scan-weak-h", type=int, default=12, help="re-scan interval of torrents with leechers only (hours)")
    p.add_argument("--scan-quiet-h", type=int, default=6, help="re-scan interval of quiet torrents (hours, backed off while nobody answers)")
    p.add_argument("--scan-claimed-h", type=int, default=12, help="re-scan interval of unconfirmed torrents (hours, backed off while nobody answers)")
    p.add_argument("--scan-dead-h", type=int, default=72, help="re-scan interval of dead torrents (hours)")
    p.add_argument("--scan-backoff-max-h", type=int, default=72, help="longest back-off of quiet/unconfirmed torrents (hours)")
    p.add_argument("--dht-announce", action="store_true", help=argparse.SUPPRESS)  # ≤ 4.12 (libtorrent): accepted, no effect
    p.add_argument("--bep51-buffer", type=int, default=2000, help="stop requesting BEP 51 samples while at least N sampled hashes are waiting (0 = always request)")
    p.add_argument("--sample-qps", type=float, default=5, help="BEP 51 queries per second (discovery)")
    p.add_argument("--queue-max", type=int, default=5000, help="max pending hashes per queue (4 queues); when full the oldest are dropped")
    p.add_argument("--refresh-share", type=float, default=0.15, help="share of probes reserved for health re-scans of what is already indexed (the base: it grows up to --refresh-share-max while re-scans are overdue)")
    p.add_argument("--rescan-batch", type=int, default=2048, metavar="N", help="most overdue torrents lined up for re-scanning per pass over the catalogue (256-50000; running re-scans are left out)")
    p.add_argument("--rescan-refill-s", type=int, default=5, metavar="S", help="shortest time between two passes over the catalogue looking for overdue torrents (1-60 s)")
    p.add_argument("--refresh-share-max", type=float, default=0.40, help="largest share of probes for health re-scans when many are overdue (= --refresh-share disables the adaptive share)")
    p.add_argument("--batch-scrape-pps", type=float, default=2, help="batch scrape (70 hashes per UDP packet): packets per second to each tracker, used to pre-select pending hashes and refresh tracker figures of dead/quiet/unanswered torrents (0 = off)")
    p.add_argument("--tracker", action="append", metavar="URL", help="tracker for the batch scrape and magnet links (repeatable; replaces data/trackers.txt and the built-in list). The list saved in Admin -> Trackers wins")
    p.add_argument("--no-trackers", action="store_true", help="do not contact trackers at all (no batch scrape either: DHT only)")
    p.add_argument("--probe-trackers", action="store_true", help="every health scan also scrapes and announces to the trackers (by default scans ask the DHT, BEP 33)")
    p.add_argument("--no-refresh", action="store_true", help="do not refresh seeders/peers of already indexed torrents")
    p.add_argument("--admin-password", default=os.environ.get("TS_ADMIN_PASSWORD", "admin"),
                   help="admin panel password (Ctrl+Alt+A on the web). Also TS_ADMIN_PASSWORD. Default \"admin\": change it")
    p.add_argument("--no-peers", action="store_true", help="do not store the peers (IPs) of each torrent")
    p.add_argument("--peer-ttl-days", type=int, default=30, help="days a peer is kept without being seen again")
    p.add_argument("--persist-dht-peers", action="store_true",
                   help="also write to disk the peers only known from DHT replies (unknown role): hundreds per second of writes")
    p.add_argument("--peer-max", type=int, default=200_000, help="max torrent-peer entries in memory (≈ 40-100 B each)")
    p.add_argument("--keep-dht-peers", action="store_true",
                   help="also keep in memory the peers only known from DHT replies (unknown role, hundreds per second; "
                        "by default they are not kept)")
    p.add_argument("--mem-budget", type=int, default=int(os.environ.get("TS_MEM_BUDGET") or 0), metavar="MB",
                   help="memory the program may use (MB); above 75 %% / 90 %% of it the memory guard slows the crawler and "
                        "releases memory. 0 = auto: 30 %% of the container/service limit, 256-1024 MB. Also TS_MEM_BUDGET")
    p.add_argument("--purge-dead-days", type=int, default=int(os.environ.get("TS_PURGE_DEAD_DAYS") or 60), metavar="DAYS",
                   help="delete torrents with no sign of life for this many days (once a day; 0 = never; at least 14). "
                        "Also TS_PURGE_DEAD_DAYS")
    p.add_argument("--connections-limit", type=int, default=3000, help="peer connections at once, in total (each costs memory)")
    p.add_argument("--workers", type=int, default=int(os.environ.get("TS_WORKERS") or 0),
                   help="crawler worker processes, each with its own engine (one core each) and DHT port "
                        "(--dht-port + i). 0 = auto: cores - 1 (1-8, ~150 MB each from the memory budget). Also TS_WORKERS")
    p.add_argument("--no-cpu-balance", dest="cpu_balance", action="store_false",
                   help="even probe shares for every worker (by default they move towards the workers with less CPU)")
    p.add_argument("--cpu-balance-min", type=int, default=5, help="minutes between two CPU balancing steps (1-60)")
    p.add_argument("--engine", default=None, help=argparse.SUPPRESS)    # ≤ 4.12 units: accepted and ignored (5.0: one engine)
    p.add_argument("--demo", action="store_true", help="synthetic data, no network")
    p.add_argument("--selftest", action="store_true", help="checks the crawler engine on 127.0.0.1 and exits")
    args = p.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    logging.getLogger("werkzeug").setLevel(logging.WARNING)

    if args.engine:
        logging.warning("--engine %s is ignored: since 5.0 the crawler has one engine (pyengine); remove it from the unit",
                        args.engine)
    if args.selftest:
        from pyengine.selftest import run as selftest
        raise SystemExit(selftest())             # on 127.0.0.1: no Internet

    data_dir = args.data_dir or os.path.join(ROOT, "data-demo" if args.demo else "data")
    os.makedirs(data_dir, exist_ok=True)
    import settings as SET
    from trackers import DEFAULT_TRACKERS, load_trackers_file
    args.tracker = (args.tracker or load_trackers_file(os.path.join(data_dir, "trackers.txt"))   # the unit's list: --tracker,
                    or list(DEFAULT_TRACKERS))                                                   # trackers.txt, built-in
    unit = SET.unit_values(args)                       # the options of the systemd unit / command line…
    panel = SET.load(data_dir)                         # …and what was saved in the admin panel, which wins
    over = SET.apply_to_args(args, panel)
    from textutil import set_magnet_trackers
    set_magnet_trackers(configured=args.tracker)       # magnet links: answering trackers first, else the list in use
    if over:
        logging.info("admin panel settings over the unit's: %s", ", ".join(f"{k}={panel[k]} (unit {v})" for k, v in over.items()))
    import compact
    compact.run_if_requested(data_dir)                 # "Compact" in the admin panel: done here, before anything opens the data
    t0 = time.time()
    store = Store(data_dir, {"enabled": not args.no_peers, "ttl_days": args.peer_ttl_days, "max_entries": args.peer_max,
                             "persist_dht": args.persist_dht_peers, "keep_dht": args.keep_dht_peers})
    store.queue_max = args.queue_max
    store.purge_dead_days = args.purge_dead_days if args.purge_dead_days <= 0 else max(args.purge_dead_days, 14)
    store.set_rescan(min(max(args.rescan_batch, 256), 50000), min(max(args.rescan_refill_s, 1), 60))
    store.set_failed_retry(min(max(args.failed_retry_h, 0), 24))
    store.hidden.rate = min(max(args.rules_scan_rate, 50), 20000)
    store.getpeers_share = min(max(args.getpeers_share, 0.0), 1.0)
    store.set_intervals({k: min(max(getattr(args, k), SET.SPEC[k]["min"]), SET.SPEC[k]["max"]) for k in SCAN_KEYS})
    STATE["store"] = store
    from aimod import AIModerator
    ai = STATE["ai"] = AIModerator(store, data_dir)
    admin.init(app, lambda: STATE["store"], args.admin_password, data_dir, lambda: STATE.get("crawler"), lambda: STATE.get("ai"),
               lambda: STATE.get("settings"), lambda: STATE.get("advisor"))
    if args.admin_password == "admin" and not SET.read_password_hash(data_dir):
        logging.warning("admin panel with the DEFAULT password (\"admin\"). Change it with --admin-password "
                        "or TS_ADMIN_PASSWORD%s", " — and you are listening on " + args.host + "!" if args.host not in ("127.0.0.1", "localhost", "::1") else "")
    trim_memory()
    logging.info("store loaded (RSS %d MB): %d torrents, %d pending/failed hashes in %.1fs (session #%d, total uptime %s)",
                 _rss_mb(), len(store.torrents), len(store.hashes), time.time() - t0, store.stats.life["sessions"],
                 time.strftime("%H:%M:%S", time.gmtime(store.stats.life["uptime_s"])) + f" (+{int(store.stats.life['uptime_s'] // 86400)} d)")

    if args.demo:
        from demo import DemoCrawler
        dcfg = {k: getattr(args, k) for k in ("max_probes", "connection_speed", "connections_limit", "probe_timeout",
                                              "nopeer_giveup", "refresh_share", "refresh_share_max", "sample_qps",
                                              "bep51_buffer", "workers", "dead_peer_min", "dead_peers_max", "ask_origin", "lookup_resume") + ENGINE_KEYS + CHOICE_KEYS}
        crawler = DemoCrawler(store, dict(dcfg, trackers=list(args.tracker)))
        STATE["mode"] = "demo"
    else:
        ccfg = {"port": args.dht_port, "max_probes": args.max_probes,
                "probe_timeout": args.probe_timeout,
                "connection_speed": args.connection_speed, "nopeer_giveup": args.nopeer_giveup, "bep51_buffer": args.bep51_buffer, "sample_qps": args.sample_qps,
                "refresh_share": args.refresh_share, "refresh_share_max": args.refresh_share_max, "trackers": list(args.tracker),
                "use_trackers": not args.no_trackers, "probe_trackers": args.probe_trackers, "refresh": not args.no_refresh,
                "connections_limit": args.connections_limit, "ask_origin": bool(args.ask_origin),
                "lookup_resume": bool(args.lookup_resume),
                "cpu_balance": bool(args.cpu_balance), "cpu_balance_min": min(max(args.cpu_balance_min, 1), 60),
                "dead_peer_min": min(max(args.dead_peer_min, 0), 1440), "dead_peers_max": min(max(args.dead_peers_max, 1000), 2000000),
                **{k: min(max(getattr(args, k), SET.SPEC[k]["min"]), SET.SPEC[k]["max"]) for k in ENGINE_KEYS},
                **{k: getattr(args, k) if getattr(args, k) in SET.CHOICES[k] else SET.CHOICES[k][0] for k in CHOICE_KEYS}}
        from memguard import auto_budget_mb
        from shards import ShardedCrawler, resolve_workers
        from sysload import available_cores
        n_workers = resolve_workers(args.workers, available_cores(), args.mem_budget or auto_budget_mb())
        crawler = ShardedCrawler(store, ccfg, n_workers)
        store.hidden.load = lambda: crawler.dispatch.factor      # hide rules: slower while the Store is busy
        logging.info("crawler: %d worker process(es), DHT ports %d-%d (%s)", n_workers,
                     args.dht_port, args.dht_port + n_workers - 1, "auto" if args.workers <= 0 else "--workers")
        STATE["workers"] = n_workers
    STATE["crawler"] = crawler
    crawler.start()
    def scraper_pps(pps):
        """Starts the batch scrape, or changes its rate (0 = paused): at startup and from the admin panel."""
        sc = STATE.get("scraper")
        if sc is not None:
            sc.pps = float(pps)
        elif pps > 0 and not args.demo and not args.no_trackers:
            from scraper import BatchScraper, udp_trackers
            sc = STATE["scraper"] = BatchScraper(store, lambda: udp_trackers(crawler.cfg["trackers"], crawler.tracker_stats),
                                                 pps, live=crawler.live)
            sc.start()
    scraper_pps(args.batch_scrape_pps)
    from memguard import MemGuard
    guard = STATE["guard"] = MemGuard(store, lambda: STATE.get("crawler"), args.mem_budget)
    guard.start()
    logging.info("memory guard: budget %d MB%s (program now %s MB)", guard.budget, " (auto)" if guard.auto else "",
                 process_memory().get("rss_anon_mb"))
    ai.start()                                     # does nothing until it is enabled in the admin panel
    port = args.port
    if not _can_listen(args.host, port) and port != unit.get("web_port") and _can_listen(args.host, unit.get("web_port")):
        logging.error("web port %s (admin panel) is busy: listening on the unit's port %s instead", port, unit.get("web_port"))
        port = unit.get("web_port")
    mgr = STATE["settings"] = SET.Manager(data_dir, unit, {"host": args.host, "web_port": port, "dht_port": args.dht_port,
                                                     "workers": args.workers},
                                         {"crawler": lambda: STATE.get("crawler"), "store": lambda: STATE.get("store"),
                                          "guard": lambda: STATE.get("guard"), "scraper_pps": scraper_pps,
                                          "scraper": lambda: STATE.get("scraper")})
    if port != args.port:
        mgr.notes.append(f"The web port {args.port} saved in the panel was busy: listening on {port} (the unit's).")
    from advisor import Advisor
    STATE["advisor"] = guard.advisor = Advisor({    # suggestions + forecast (admin panel); auto-tune in the guard's thread
        "store": lambda: STATE.get("store"), "crawler": lambda: STATE.get("crawler"), "guard": lambda: STATE.get("guard"),
        "settings": lambda: STATE.get("settings"), "data_dir": data_dir, "default_password": admin.default_password,
        "uptime": lambda: time.time() - STATE["started"]})

    stop = threading.Event()
    def auto_compact():
        """5.2: compaction by itself (settings compact_auto_pct / compact_hour), under systemd only (it restarts)."""
        if not os.environ.get("INVOCATION_ID") or args.demo:
            return
        ok, why = compact.auto_due(data_dir, store.compact_estimate(), int(mgr.effective("compact_auto_pct") or 0),
                                   int(mgr.effective("compact_hour") or 0))
        if ok:
            logging.warning("automatic compaction: %s; restarting to compact (search answers again when it is done)", why)
            compact.request(data_dir, by="auto")
            admin.restart_soon()
    threading.Thread(target=_flusher, args=(store, stop, auto_compact), daemon=True).start()

    def shutdown():
        stop.set()
        guard.stop()
        ai.stop()
        crawler.stop()                             # worker processes: waits until they saved their DHT state
        if STATE.get("scraper") is not None:
            STATE["scraper"].stop()
        time.sleep(0.5)
        store.close()
    atexit.register(shutdown)
    # systemctl stop sends SIGTERM: turn it into a normal exit so atexit flushes everything
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    # restart from the admin panel: flush (atexit) and exit with a code systemd's Restart=on-failure restarts
    if hasattr(signal, "SIGUSR1"):
        signal.signal(signal.SIGUSR1, lambda *_: sys.exit(75))

    logging.info("DHT Search %s (%s) · web on http://%s:%s   (data in %s, mode %s)", __version__, VERSION_DATE,
                 args.host, port, data_dir, STATE["mode"])
    app.run(host=args.host, port=port, threaded=True, debug=False)


def _can_listen(host, port):
    """Can the web server bind host:port? (A port saved in the panel may be taken: fall back instead of crash-looping.)"""
    import socket
    if not port:
        return False
    try:
        fam = socket.AF_INET6 if ":" in str(host) else socket.AF_INET
        with socket.socket(fam, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind((host, int(port)))
        return True
    except OSError:
        return False


if __name__ == "__main__":
    main()
