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
    rec = STATE["store"].get(ih)
    if not rec:
        return jsonify({"error": "not found"}), 404
    hidden_by = rec.pop("hidden_by", [])
    cutoff = time.time() - TORRENT_HISTORY_DAYS * 86400
    rec["hh"] = [e for e in rec.get("hh") or [] if e[0] >= cutoff]
    if admin.is_admin():                            # the administrator also sees why it is hidden, and its peers
        rec["hidden_by"] = hidden_by
        rec["peers_known"] = STATE["store"].peers.peers_of(rec["ih"], limit=300)
    elif hidden_by:                                 # hidden by the panel: for the public it does not exist
        return jsonify({"error": "not found"}), 404
    return jsonify(rec)


@app.get("/api/torrent/<ih>/related")
def api_related(ih):
    if not _HASH_RE.match(ih):
        return jsonify([]), 400
    if STATE["store"].is_hidden(ih) and not admin.is_admin():
        return jsonify([]), 404
    return jsonify(STATE["store"].related(ih))


@app.get("/api/stats")
def api_stats():
    c = STATE["crawler"]
    return jsonify({
        "version": __version__,
        "mode": STATE["mode"],
        "uptime": int(time.time() - STATE["started"]),
        "live": c.snapshot() if c else {},
        "analytics": STATE["store"].analytics(),
        "memory": dict(process_memory(), guard=STATE["guard"].info() if STATE.get("guard") else None,
                       workers_mb=_workers_mb(), **_workers_trend()),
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


@app.get("/api/history")
def api_history():
    try:
        secs = int(request.args.get("seconds", 3600))
    except ValueError:
        secs = 3600
    return jsonify(STATE["store"].get_history(secs))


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


def _flusher(store, stop):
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
            if ticks % 5760 == 0:                   # every ~24 h
                store.stats.compact_tiers()
        except Exception:
            logging.exception("error saving data")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--host", default="127.0.0.1", help="local only by default; 0.0.0.0 to expose it on the network")
    p.add_argument("--port", type=int, default=8080, help="web port")
    p.add_argument("--dht-port", type=int, default=6881, help="libtorrent listen port (TCP/UDP)")
    p.add_argument("--data-dir", default=None)
    p.add_argument("--max-probes", type=int, default=150, help="simultaneous metadata downloads (the bottleneck)")
    p.add_argument("--probe-timeout", type=int, default=90, help="MAX seconds waiting for metadata before giving up (the effective timeout adapts to how long recent successes took, ≥ 30 s)")
    p.add_argument("--connection-speed", type=int, default=30, help="peer connection attempts per second, in total (30 = libtorrent; higher = more success and more connections)")
    p.add_argument("--nopeer-giveup", type=int, default=30, help="give up after N s on a probe with no candidate peer at all (0 = never): frees the slot for another hash")
    p.add_argument("--dht-announce", action="store_true", help="announce ourselves in the DHT when probing (old behaviour: causes hundreds of ghost incoming connections per second)")
    p.add_argument("--bep51-buffer", type=int, default=2000, help="stop requesting BEP 51 samples while at least N sampled hashes are waiting (0 = always request)")
    p.add_argument("--sample-qps", type=float, default=5, help="BEP 51 queries per second (discovery)")
    p.add_argument("--queue-max", type=int, default=5000, help="max pending hashes per queue (4 queues); when full the oldest are dropped")
    p.add_argument("--refresh-share", type=float, default=0.15, help="share of probes reserved for health re-scans of what is already indexed (the base: it grows up to --refresh-share-max while re-scans are overdue)")
    p.add_argument("--refresh-share-max", type=float, default=0.40, help="largest share of probes for health re-scans when many are overdue (= --refresh-share disables the adaptive share)")
    p.add_argument("--batch-scrape-pps", type=float, default=2, help="batch scrape (70 hashes per UDP packet): packets per second to each tracker, used to pre-select pending hashes and refresh tracker figures of dead/quiet/unanswered torrents (0 = off)")
    p.add_argument("--tracker", action="append", metavar="URL", help="tracker for the seeders/peers scrape (repeatable; replaces trackers.py and data/trackers.txt). More trackers = more reliable health verdict")
    p.add_argument("--no-trackers", action="store_true", help="do not contact trackers (DHT only)")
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
    p.add_argument("--connections-limit", type=int, default=3000, help="libtorrent peer connections at once (each costs memory)")
    p.add_argument("--workers", type=int, default=int(os.environ.get("TS_WORKERS") or 0),
                   help="crawler worker processes, each with its own libtorrent session (one core each) and DHT port "
                        "(--dht-port + i). 0 = auto: cores - 1 (1-8, ~150 MB each from the memory budget); 1 = everything "
                        "in one process. Also TS_WORKERS")
    p.add_argument("--engine", choices=("libtorrent", "own", "mixed"), default=os.environ.get("TS_ENGINE") or "libtorrent",
                   help="crawler engine of the worker processes: libtorrent, own (pure Python, pyengine/: no libtorrent "
                        "needed) or mixed (alternating per worker, at least 2, to compare them). Also TS_ENGINE")
    p.add_argument("--demo", action="store_true", help="synthetic data, no network and no libtorrent")
    p.add_argument("--selftest", action="store_true", help="checks the libtorrent API and exits")
    args = p.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    logging.getLogger("werkzeug").setLevel(logging.WARNING)

    if args.selftest:
        from crawler import lt, selftest
        from pyengine.selftest import run as own_selftest
        own = own_selftest()                     # the own engine on 127.0.0.1 (no libtorrent, no Internet)
        if lt is None and args.engine == "own":
            raise SystemExit(own)
        raise SystemExit(selftest() or own)

    data_dir = args.data_dir or os.path.join(ROOT, "data-demo" if args.demo else "data")
    os.makedirs(data_dir, exist_ok=True)
    import settings as SET
    unit = SET.unit_values(args)                       # the options of the systemd unit / command line…
    panel = SET.load(data_dir)                         # …and what was saved in the admin panel, which wins
    over = SET.apply_to_args(args, panel)
    if over:
        logging.info("admin panel settings over the unit's: %s", ", ".join(f"{k}={panel[k]} (unit {v})" for k, v in over.items()))
    import compact
    compact.run_if_requested(data_dir)                 # "Compact" in the admin panel: done here, before anything opens the data
    t0 = time.time()
    store = Store(data_dir, {"enabled": not args.no_peers, "ttl_days": args.peer_ttl_days, "max_entries": args.peer_max,
                             "persist_dht": args.persist_dht_peers, "keep_dht": args.keep_dht_peers})
    store.queue_max = args.queue_max
    store.purge_dead_days = args.purge_dead_days if args.purge_dead_days <= 0 else max(args.purge_dead_days, 14)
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
        crawler = DemoCrawler(store, {k: getattr(args, k) for k in ("max_probes", "connection_speed", "connections_limit",
                                                                     "probe_timeout", "nopeer_giveup", "refresh_share",
                                                                     "refresh_share_max", "sample_qps", "bep51_buffer", "workers",
                                                                     "engine")})
        STATE["mode"] = "demo"
    else:
        from crawler import Crawler, lt
        from trackers import load_trackers_file
        if lt is None and args.engine != "own":
            raise SystemExit("libtorrent is missing:  pip install libtorrent   (or --engine own, or --demo to try the web)")
        ccfg = {"port": args.dht_port, "max_probes": args.max_probes,
                "probe_timeout": args.probe_timeout,
                "connection_speed": args.connection_speed, "nopeer_giveup": args.nopeer_giveup, "dht_announce": args.dht_announce, "bep51_buffer": args.bep51_buffer, "sample_qps": args.sample_qps,
                "refresh_share": args.refresh_share, "refresh_share_max": args.refresh_share_max, "trackers": args.tracker or load_trackers_file(os.path.join(data_dir, "trackers.txt")),
                "use_trackers": not args.no_trackers, "refresh": not args.no_refresh,
                "connections_limit": args.connections_limit, "engine": args.engine}
        from memguard import auto_budget_mb
        from shards import ShardedCrawler, resolve_workers
        from sysload import available_cores
        n_workers = resolve_workers(args.workers, available_cores(), args.mem_budget or auto_budget_mb(), args.engine)
        if n_workers > 1 or args.engine != "libtorrent":       # the own engine only runs inside worker processes
            crawler = ShardedCrawler(store, ccfg, n_workers)
            logging.info("crawler: %d worker process(es), engine %s, DHT ports %d-%d (%s)", n_workers, args.engine,
                         args.dht_port, args.dht_port + n_workers - 1, "auto" if args.workers <= 0 else "--workers")
        else:
            crawler = Crawler(store, ccfg)
            logging.info("crawler: one process (DHT port %d)", args.dht_port)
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
                                                     "workers": args.workers, "engine": args.engine},
                                         {"crawler": lambda: STATE.get("crawler"), "store": lambda: STATE.get("store"),
                                          "guard": lambda: STATE.get("guard"), "scraper_pps": scraper_pps})
    if port != args.port:
        mgr.notes.append(f"The web port {args.port} saved in the panel was busy: listening on {port} (the unit's).")
    from advisor import Advisor
    STATE["advisor"] = guard.advisor = Advisor({    # suggestions + forecast (admin panel); auto-tune in the guard's thread
        "store": lambda: STATE.get("store"), "crawler": lambda: STATE.get("crawler"), "guard": lambda: STATE.get("guard"),
        "settings": lambda: STATE.get("settings"), "data_dir": data_dir, "default_password": admin.default_password,
        "uptime": lambda: time.time() - STATE["started"]})

    stop = threading.Event()
    threading.Thread(target=_flusher, args=(store, stop), daemon=True).start()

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
