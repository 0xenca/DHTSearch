"""
The crawler: N worker processes (N ≥ 1), each running the engine (pyengine.engine.OwnEngine: one asyncio loop with its own
DHT node on DHT_PORT + i) and the main process as the only writer of the Store.

    main process: Store · web · scraper · memguard · advisor · Coordinator thread
         │  multiprocessing Pipe (spawn), batches every FLUSH_S
         ├── worker 0: engine · DHT node on dht_port     · probes assigned by the coordinator
         └── worker i: engine · DHT node on dht_port + i · …

Worker → main ("b" batches): ordered events applied with the Store's usual methods, counter deltas, the probes that
ended, telemetry (every LIVE_S), tracker counters. Main → worker: probes to start ("jobs"), settings ("cfg"), memory
level ("mem"), length of the BEP 51 queue ("q", backpressure), "stop".

The engine runs unchanged inside the worker: it gets a store FACADE (RemoteStore) with the few Store methods it
uses, which turns every write into an event. An engine is any class built as Engine(store, cfg) with run(), stop(),
_start_job(ih, kind), jobs {ih: job with .kind}, live, tracker_stats, brake, apply_setting(), set_memory_pressure(),
and that calls self._tick(now) once per loop iteration (OwnEngine does; tests/fake_engine.py is a minimal one).

Also here: what the coordinator needs from the probes' rules (history_point, known_peers, is_global).
"""
import gc
import ipaddress
import logging
import math
import multiprocessing as mp
import os
import sys
import threading
import time
import zlib
from collections import Counter, OrderedDict, deque
from multiprocessing.connection import wait as mp_wait

from memstat import trim, tune_malloc

log = logging.getLogger("shards")

WORKERS_MAX = 16
WORKERS_AUTO_MAX = 8
MB_PER_WORKER = 150             # memory one worker process needs (interpreter + engine + its probes)
FLUSH_S = 0.2                   # worker → main batches
LIVE_S = 2.0                    # telemetry period
FILL_S = 0.1                    # how often the coordinator hands out probes
LRU_MAX = 200_000               # hashes ALL workers remember having sent (split /N; repeats beyond the 2nd are only counted)
LRU_MIN = 20_000
# Totals shared by the workers (each gets 1/N, at least the minimum): what a single process would keep, not N times it.
SHARED_CAPS = {"bep51_nodes_max": (30_000, 2_000),       # DHT nodes known for BEP 51 sampling (setting, 5.6)
               "good_peers_max": (60_000, 5_000),        # addresses that completed a handshake, tried first (5.15)
               "dht_max_torrents": (1000, 200)}          # torrents our DHT node stores peers for (others' announces)
RESTART_MIN, RESTART_MAX = 5, 300
STOP_WAIT = 60
# Memory safety net: a worker above its share of the budget is stopped in order (it saves its DHT state, its probes go back
# to the queue) and started again at once. Memory must not grow (tests/soak_memory.py): every recycle is reported as a
# leak to investigate, it only keeps the service up meanwhile.
RECYCLE_GAP = 60                # s between two recycles (never all workers at once)
RECYCLE_OVER = 2                # consecutive telemetry readings (LIVE_S apart) above the cap before acting
RECYCLE_STOP_WAIT = 30          # s a recycled worker gets to save and exit before it is killed
WORKER_CAP_MIN = 96             # MB: never a cap below this (interpreter + engine at rest)
BUDGET_SHARE = 0.85             # share of the memory budget the processes may use together (the rest: headroom)
DIAG_S = 600                    # memory diagnostics of each worker in the journal
TRIM_S = 60                     # every worker: gc + malloc_trim this often (4.10.1), measuring what it gave back
TREND_S = 60                    # coordinator: one (memory, finished probes) sample per worker this often…
TREND_N = 61                    # …kept for an hour: growth per hour (`mb_h`) and KB kept per finished probe
TREND_MIN_S = 600               # no growth figure before 10 min of samples (start-up fills caches)
SPLIT_KEYS = ("connection_speed", "connections_limit", "sample_qps", "max_probes", "dead_peers_max",
              "dht_in_qps", "dht_bad_max")         # totals divided among the workers
# 5.9: CPU balance. Every cpu_balance_min minutes the coordinator compares the workers' mean CPU and moves probes (and their
# connection budget) a step away from the busiest: the worker with the full DHT node does extra work answering other nodes
BALANCE_KEYS = ("max_probes", "connection_speed", "connections_limit")   # split by the workers' weights, not evenly
BALANCE_STEP = 0.10             # one step: a worker's weight ×0.9 or ×1.1…
BALANCE_TOL = 0.10              # …only when its CPU is more than 10 % above / below the mean
BALANCE_MIN, BALANCE_MAX = 0.25, 2.5    # weights stay in this range (1 = an even share)
BALANCE_MIN_CPU = 10.0          # % of a core: below it nothing is worth balancing
ENGINE = "pyengine.engine:OwnEngine"   # cfg "engine_class" ("module:Class") replaces it in tests (tests/fake_engine.py)
KNOWN_CONNECT_AGE = 86400       # a re-scan connects straight to announcers/seeders seen in the last 24 h…
KNOWN_CONNECT_MAX = 8           # …at most this many


# ------------------------------------------------------------------ sizing helpers (also used by advisor/app)
def auto_workers(cores, budget_mb=0):
    """Workers when the setting is 0 (auto): one per core but one (the Store and the web), 1-8, and enough memory."""
    n = max(1, min(int(cores) - 1, WORKERS_AUTO_MAX))
    if budget_mb:
        n = max(1, min(n, int(budget_mb) // MB_PER_WORKER))
    return n


def resolve_workers(setting, cores, budget_mb=0):
    s = int(setting or 0)
    return auto_workers(cores, budget_mb) if s <= 0 else min(s, WORKERS_MAX)


def split(total, n, i):
    """Share i of n of an integer total (the first ones get the remainder)."""
    total, n = int(total), max(int(n), 1)
    return total // n + (1 if i < total % n else 0)


def weighted_split(total, weights, i):
    """Share i of a total split by weights (5.9). Equal weights = split(): the same numbers as before 5.9."""
    n = len(weights)
    if n == 0:
        return 0
    if all(w == weights[0] for w in weights):
        return split(total, n, i) if isinstance(total, int) else round(float(total) / n, 3)
    tot = sum(weights)
    v = float(total) * weights[i] / tot if tot > 0 else float(total) / n
    return int(round(v)) if isinstance(total, int) else round(v, 3)


def balance_weights(weights, cpu, step=BALANCE_STEP, tol=BALANCE_TOL, lo=BALANCE_MIN, hi=BALANCE_MAX):
    """One CPU balancing step (5.9): a worker whose mean CPU is more than `tol` above the mean of all gets a weight
    ×(1 − step), one more than `tol` below it ×(1 + step); then the weights are scaled to average 1 and kept in [lo, hi]."""
    m = sum(cpu) / len(cpu) if cpu else 0.0
    if m <= 0:
        return list(weights)
    out = []
    for w, c in zip(weights, cpu):
        if c > m * (1 + tol):
            w *= 1 - step
        elif c < m * (1 - tol):
            w *= 1 + step
        out.append(min(max(w, lo), hi))
    k = len(out) / sum(out)
    return [round(min(max(w * k, lo), hi), 4) for w in out]


def node_shard(addr, n):
    return zlib.crc32(addr.encode()) % max(n, 1)


def worker_cfg(cfg, i, n):
    """The engine settings of worker i: own port, own DHT state, its share of the totals."""
    c = dict(cfg)
    c["port"] = int(cfg.get("port", 6881)) + i
    # worker 0 keeps the single-process file: an upgrade starts with the routing table it already had
    c["state_file"] = os.path.join(cfg["data_dir"], "dht_state.bin" if i == 0 else f"dht_state-{i}.bin")
    for k in SPLIT_KEYS:
        if cfg.get(k) is not None:
            v = cfg[k]
            c[k] = max(split(v, n, i), 1) if isinstance(v, int) else round(float(v) / n, 3)
    for k, (total, low) in SHARED_CAPS.items():
        c[k] = max(int(cfg.get(k) or total) // max(n, 1), low)
    c["lru_max"] = max(LRU_MAX // max(n, 1), LRU_MIN)
    return c


# ------------------------------------------------------------------ worker side
class _LRU:
    def __init__(self, cap):
        self.cap, self.d = cap, OrderedDict()

    def hit(self, key):
        """Times key was seen (1 = first time). A hex infohash is stored as its 20 bytes (~100 B less per entry)."""
        if isinstance(key, str) and len(key) == 40:
            try:
                key = bytes.fromhex(key)
            except ValueError:
                pass
        n = self.d.pop(key, 0) + 1
        self.d[key] = n
        if len(self.d) > self.cap:
            self.d.popitem(last=False)
        return n


class _Anything:
    """`ih in store.torrents` inside a worker: unknown here, so the event is sent and the main process decides."""
    def __contains__(self, _k):
        return True

    def __len__(self):
        return 0


class _QLen:
    def __init__(self):
        self.n = 0

    def __len__(self):
        return self.n


class _RemotePeers:
    def __init__(self, rs, enabled, keep_dht):
        self.rs, self.enabled, self.keep_dht = rs, enabled, keep_dht
        self.known = {}                          # ih -> [(ip, port)] handed over with a re-scan

    def note(self, ih, ip, port=0, role=-1, client="", src="c", now=None):
        if not self.enabled or (src in ("d", "x") and not self.keep_dht):
            return
        self.rs.ev.append(("P", ih, ip, int(port or 0), role, client, src))

    def peers_of(self, ih, n=64):
        now = int(time.time())
        return [{"ip": ip, "port": port, "last": now, "src": "a", "role": -1} for ip, port in self.known.pop(ih, [])][:n]


class _RemoteStats:
    def __init__(self):
        self.rx = self.tx = 0

    def add_traffic(self, rx, tx):
        self.rx += rx
        self.tx += tx


class RemoteStore:
    """The Store as seen by an engine inside a worker: writes become events for the main process."""

    def __init__(self, data_dir, seed_nodes=(), peers_enabled=True, keep_dht=False, lru_max=LRU_MAX):
        self.dir = data_dir
        self.counters = Counter()                # deltas since the last batch (the engine also reads a few)
        self.ev = []
        self.nodes = list(seed_nodes)
        self.queues = {"other": _QLen()}
        self.torrents = _Anything()
        self.hashes = {}
        self.overdue_n = self.live_count = 0
        self.peers = _RemotePeers(self, peers_enabled, keep_dht)
        self.stats = _RemoteStats()
        self.seen = _LRU(int(lru_max))
        self.hp = {}                             # ih -> peers that announced it (fetch probes)
        self.np = {}                             # ih -> number of pieces (re-scans: seeders told by their bitfield)
        self.nd = {}                             # ih -> DHT node whose BEP 51 sample brought it (fetch probes, 5.10)
        self.sent_counters = Counter()           # running totals already sent (snapshot figures)

    def add_hash(self, ih, src, prio=False, peer=None, node=None):
        ih = ih.lower()
        if peer is None and not prio and self.seen.hit(ih) > 2:     # 1st and 2nd sighting matter (2 = promoted)
            self.counters["hash_events"] += 1
            return False
        self.ev.append(("h", ih, src, bool(prio), tuple(peer) if peer else None, tuple(node) if node else None))
        return True

    def save_torrent(self, ih, info, seeders=0, peers=0, src="none"):
        self.ev.append(("m", ih, info))
        return True

    def update_health(self, ih, seeders, peers, src="swarm", nrep=1, detail=None, at=None):
        self.ev.append(("u", ih, int(seeders), int(peers), src, int(nrep), detail))

    def mark_failed(self, ih):
        self.ev.append(("f", ih))

    def defer_refresh(self, ih):
        self.ev.append(("d", ih))

    def note_node(self, addr):
        self.ev.append(("n", addr))

    def note_peer(self, ip):
        self.ev.append(("p", ip))

    def hash_peers(self, ih):
        return self.hp.pop(ih, [])

    def num_pieces(self, ih):
        return self.np.pop(ih, 0)

    def hash_node(self, ih):
        return self.nd.pop(ih, None)

    # the engine's own _fill_probes is replaced by the coordinator's assignments
    def next_forced(self):
        return None

    def next_pending(self):
        return None

    def next_refresh(self):
        return None

    def refresh_due(self):
        return False

    def record_point(self, _pt):
        pass


class Link:
    """Worker end of the pipe: called from the engine's loop (engine._tick)."""

    def __init__(self, conn, index, store, engine):
        self.conn, self.i, self.store, self.eng = conn, index, store, engine
        self.queue = deque()                     # (ih, kind) to start
        self.assigned = set()
        self.t_flush = self.t_live = 0.0
        self.t_diag = time.time()
        self.t_trim = time.time()
        self.trim_freed_kb = 0                   # what the periodic trims gave back in total (malloc's free memory)
        self.trim_last_kb = 0
        self.gc_objects = 0
        self.stopping = False
        self._ended = []

    def tick(self, now):
        eng, st = self.eng, self.store
        try:
            while self.conn.poll(0):
                self._handle(self.conn.recv())
        except (EOFError, OSError):
            self.stopping = True                 # main process gone: stop
            eng.stop()
            return
        while self.queue:
            ih, kind = self.queue.popleft()
            if ih not in eng.jobs:
                eng._start_job(ih, kind)
            st.hp.pop(ih, None)                  # the engine took them at the start (or the probe did not start):
            st.peers.known.pop(ih, None)         # never kept beyond that
            st.np.pop(ih, None)
            st.nd.pop(ih, None)
            if ih not in eng.jobs:               # could not start: the engine already reported failed/deferred
                self.assigned.discard(ih)
                self._ended.append(ih)
        if now - self.t_flush >= FLUSH_S or self.stopping:
            self.flush(now)

    def _handle(self, msg):
        k = msg[0]
        eng = self.eng
        if k == "jobs":
            for job in msg[1]:
                ih, kind, peers = job[:3]
                self.assigned.add(ih)
                if kind == "fetch":
                    self.store.hp[ih] = [tuple(p) for p in peers]
                    if len(job) > 4 and job[4]:
                        self.store.nd[ih] = tuple(job[4])
                else:
                    self.store.peers.known[ih] = [tuple(p) for p in peers]
                    if len(job) > 3 and job[3]:
                        self.store.np[ih] = int(job[3])
                self.queue.append((ih, kind))
        elif k == "cfg":
            for key, v in msg[1].items():
                eng.apply_setting(key, v)
        elif k == "mem":
            eng.set_memory_pressure(msg[1])
            if msg[1]:                           # high/critical: hand the free heap back, as the main process does
                gc.collect()
                trim()
        elif k == "q":
            self.store.queues["other"].n = int(msg[1])
        elif k == "stop":
            self.stopping = True
            eng.stop()

    def periodic_trim(self):
        """gc + malloc_trim every TRIM_S: free heap goes back to the system at once instead of only under pressure. What it
        frees tells malloc's share apart from memory really kept (diag `trim_freed_mb`, `trim_last_kb`)."""
        before = _own_anon_kb()
        gc.collect()
        trim()
        after = _own_anon_kb()
        self.gc_objects = len(gc.get_objects())
        if before is not None and after is not None:
            self.trim_last_kb = max(0, before - after)
            self.trim_freed_kb += self.trim_last_kb

    def flush(self, now, final=False):
        st, eng = self.store, self.eng
        ended = self._ended
        self._ended = []
        gone = [ih for ih in self.assigned if ih not in eng.jobs and ih not in {q[0] for q in self.queue}]
        for ih in gone:
            self.assigned.discard(ih)
        ended.extend(gone)
        aborted = []
        if final:                                # stopping: whatever is still running did not finish
            aborted = list(self.assigned) + [q[0] for q in self.queue if q[0] not in self.assigned]
            self.assigned.clear()
            self.queue.clear()
        b = {"ev": st.ev, "cnt": dict(st.counters), "ended": ended, "aborted": aborted, "traffic": (st.stats.rx, st.stats.tx)}
        st.sent_counters.update(st.counters)
        st.ev, st.stats.rx, st.stats.tx = [], 0, 0
        st.counters.clear()
        if now - self.t_live >= LIVE_S or final:
            self.t_live = now
            lv = eng.snapshot()
            lv["probes_by_kind"] = dict(Counter(getattr(j, "kind", "fetch") for j in eng.jobs.values()))
            if now - self.t_trim >= TRIM_S:
                self.t_trim = now
                self.periodic_trim()
            lv["mem_mb"] = _own_mem_mb()
            lv["diag"] = mem_diag(eng, st, self)
            if now - self.t_diag >= DIAG_S:
                self.t_diag = now
                log.info("memory: %s MB anon, %s", lv["mem_mb"], " ".join(f"{k}={v}" for k, v in lv["diag"].items()))
            lv["bep51_queries"] = st.sent_counters.get("bep51_queries", 0)
            lv["bep51_replies"] = st.sent_counters.get("bep51_replies", 0)
            b["live"] = lv
            b["trk"] = {u: dict(s) for u, s in eng.tracker_stats.items()}
        self.t_flush = now
        try:
            self.conn.send(("b", b))
        except (OSError, ValueError, BrokenPipeError):
            self.stopping = True
            eng.stop()


def _n(x):
    try:
        return len(x)
    except TypeError:
        return 0


def mem_diag(eng, store, link=None):
    """Sizes of every long-lived structure of a worker (journal every DIAG_S and the soak test): what grows when memory grows."""
    d = {"jobs": _n(getattr(eng, "jobs", ())), "nodes": _n(getattr(eng, "known_nodes", ())),
         "heap": _n(getattr(eng, "node_heap", ())), "trk": _n(getattr(eng, "tracker_stats", ())),
         "seen": _n(store.seen.d), "hp": _n(store.hp), "known": _n(store.peers.known), "ev": _n(store.ev),
         "py_blocks": sys.getallocatedblocks(),
         "heavy": sum(1 for m in ("numpy", "flask", "store") if m in sys.modules)}    # must be 0: see _start_process
    if link is not None:
        d["assigned"], d["queue"] = _n(link.assigned), _n(link.queue)
        d["gc_objects"], d["trim_last_kb"] = link.gc_objects, link.trim_last_kb
        d["trim_freed_mb"] = round(link.trim_freed_kb / 1024, 1)
    extra = getattr(eng, "mem_diag", None)
    if callable(extra):
        try:
            d.update(extra())
        except Exception:
            pass
    return d


def _public_diag(d):
    """What of a worker's diagnostics goes to /api/stats: mem_diag (and every engine's mem_diag) holds counts only (sizes of
    structures, never addresses or hashes); anything that is not a plain number is dropped all the same."""
    if not isinstance(d, dict):
        return None
    return {k: v for k, v in d.items() if isinstance(v, (int, float)) and not isinstance(v, bool)}


def _start_process(p):
    """Starts a spawned worker WITHOUT re-running the main script in it. spawn re-executes `__main__` by path in every child
    (app.py: Flask, the Store, numpy… tens of MB per worker that never use them). The preparation data is computed inside
    start(), so hiding `__main__.__file__` just for that call is enough; the target (shards.worker_main) is imported by name."""
    main = sys.modules.get("__main__")
    path = getattr(main, "__file__", None)
    if main is None or path is None or getattr(main, "__spec__", None) is not None:
        p.start()
        return
    del main.__file__
    try:
        p.start()
    finally:
        main.__file__ = path


def _own_anon_kb():
    try:
        with open("/proc/self/status") as f:
            for line in f:
                if line.startswith("RssAnon:"):
                    return int(line.split()[1])
    except OSError:
        pass
    return None


def _own_mem_mb():
    kb = _own_anon_kb()
    return None if kb is None else kb // 1024


def _load(spec):
    mod, _, name = spec.partition(":")
    m = __import__(mod, fromlist=[name])
    return getattr(m, name)


def worker_main(index, conn, cfg):
    """Entry point of a worker process (spawned)."""
    logging.basicConfig(level=logging.INFO, format=f"%(asctime)s w{index} %(name)s %(levelname)s %(message)s")
    tune_malloc()                                # app.py is not run here (see _start_process): same malloc settings
    try:
        os.nice(1)                               # the Store and the web (main process) answer first
    except OSError:
        pass
    store = RemoteStore(cfg["data_dir"], cfg.get("seed_nodes", ()), cfg.get("peers_enabled", True), cfg.get("keep_dht", False),
                        cfg.get("lru_max", LRU_MAX))
    cls = _load(cfg.get("engine_class") or ENGINE)
    eng = cls(store, cfg)
    link = Link(conn, index, store, eng)
    eng._tick = link.tick
    eng.worker_index, eng.worker_count = index, int(cfg.get("workers", 1))
    try:
        eng.run()
    finally:
        try:
            link.flush(time.time(), final=True)
            conn.send(("bye", {"error": getattr(eng, "error", None)}))
        except Exception:
            pass


# ------------------------------------------------------------------ main process side
class _Brake:
    """Exposes .factor like sysload.LoopBrake (advisor/auto-tune read crawler.brake.factor)."""
    def __init__(self, owner):
        self.owner = owner

    @property
    def factor(self):
        return self.owner.brake_factor()


class Worker:
    def __init__(self, i):
        self.i = i
        self.proc = self.conn = None
        self.inflight = {}                       # ih -> kind (assigned, not ended)
        self.live = {}
        self.trk = {}
        self.restarts = 0
        self.next_start = 0.0
        self.started_at = 0.0
        self.error = None
        self.alive = False
        self.recycles = 0
        self.recycling = 0.0                     # when it was asked to stop for memory (0 = not being recycled)
        self.over = 0                            # consecutive readings above the cap
        self.finished = 0                        # probes that ended in this process (since it started)
        self.trend = deque(maxlen=TREND_N)       # (t, mem_mb, finished) every TREND_S: growth per hour / per probe
        self.mb_h = None
        self.weight = 1.0                        # 5.9: share of the probes (1 = even), moved by the CPU balance
        self.cpu_sum, self.cpu_n = 0.0, 0        # CPU readings since the last balancing step


class ShardedCrawler(threading.Thread):
    """The crawler for the rest of the app (app, admin, advisor, memguard), backed by N worker processes."""

    def __init__(self, store, cfg, n):
        super().__init__(daemon=True, name="coordinator")
        from trackers import DEFAULT_TRACKERS
        from sysload import CpuMeter, LoopBrake
        c = {"max_probes": 60, "refresh_share": 0.15, "refresh_share_max": 0.40, "refresh": True, "bep51_buffer": 2000,
             "connection_speed": 30, "connections_limit": 3000, "sample_qps": 10, "probe_timeout": 90, "port": 6881}
        c.update(cfg or {})
        c["trackers"] = list(c.get("trackers") or DEFAULT_TRACKERS)
        c["data_dir"] = store.dir
        self.cfg, self.store, self.n = c, store, max(int(n), 1)
        self.workers = [Worker(i) for i in range(self.n)]
        self.live = {}
        self.tracker_stats = {}
        self.stop_evt = threading.Event()
        self.error = None
        self.mem_level, self.mem_factor = 0, 1.0
        self.cpu = CpuMeter()
        self.dispatch = LoopBrake()              # the Store applying batches: too slow -> fewer probes handed out
        self.brake = _Brake(self)
        self._ctx = mp.get_context("spawn")
        self.probe_timeout_now = int(c["probe_timeout"])
        self._dispatch_ms = deque(maxlen=200)
        self._stopped = threading.Event()
        self.budget_mb = 0                       # the memory guard's (effective) budget: set_memory_budget
        self._last_recycle = 0.0
        self._balance_t = time.time()            # 5.9: last CPU balancing step

    # ---------------------------------------------------------------- the interface Crawler offers
    @property
    def jobs(self):
        out = {}
        for w in self.workers:
            out.update(w.inflight)
        return out

    def brake_factor(self):
        fs = [float(w.live.get("cpu_brake", 1.0) or 1.0) for w in self.workers if w.alive]
        return min([self.dispatch.factor] + fs)

    def max_probes_now(self):
        return int(self.cfg["max_probes"] * self.mem_factor * self.dispatch.factor)

    def refresh_share_now(self):
        from records import adaptive_share
        base = float(self.cfg["refresh_share"])
        top = max(float(self.cfg.get("refresh_share_max") or base), base)
        return adaptive_share(base, top, getattr(self.store, "overdue_n", 0), getattr(self.store, "live_count", 0))

    def set_memory_pressure(self, level):
        level = max(0, min(int(level), 2))
        if level == self.mem_level:
            return
        self.mem_level, self.mem_factor = level, (1.0, 0.5, 0.0)[level]
        self.live["memory_level"] = level
        self._broadcast(("mem", level))

    def apply_setting(self, key, value):
        self.cfg[key] = value
        if key in ("refresh_share", "refresh_share_max", "cpu_balance", "cpu_balance_min"):
            return                               # decided here (the coordinator hands out the probes)
        for w in self.workers:
            v = value
            if key in BALANCE_KEYS:
                v = self._share(key, value, w)
            elif key in SPLIT_KEYS:
                v = max(split(value, self.n, w.i), 1) if isinstance(value, int) else round(float(value) / self.n, 3)
            elif key in SHARED_CAPS:                     # same share as worker_cfg: total // N, at least the minimum
                v = max(int(value) // max(self.n, 1), SHARED_CAPS[key][1])
            self._send(w, ("cfg", {key: v}))

    def _share(self, key, value, w):
        """Worker w's part of a BALANCE_KEYS total, by the CPU weights (5.9)."""
        v = weighted_split(value, [x.weight for x in self.workers], w.i)
        return max(v, 1) if isinstance(v, int) else v

    def _set_weights(self, weights):
        """New CPU weights: every running worker gets its share of the BALANCE_KEYS totals."""
        for w, x in zip(self.workers, weights):
            w.weight = float(x)
        for w in self.workers:
            if w.alive:
                self._send(w, ("cfg", {k: self._share(k, self.cfg[k], w) for k in BALANCE_KEYS if self.cfg.get(k) is not None}))

    def _balance(self, now):
        """5.9 (setting cpu_balance): every cpu_balance_min minutes, one step of balance_weights over the workers' mean
        CPU since the last step. Off (or one worker): even shares again."""
        if not self.cfg.get("cpu_balance", True) or self.n < 2:
            if any(w.weight != 1.0 for w in self.workers):
                self._set_weights([1.0] * self.n)
            self._balance_t = now
            self.live["cpu_balance"] = False
            return
        self.live["cpu_balance"] = True
        for w in self.workers:
            c = w.live.get("cpu") if w.alive and not w.recycling else None
            if c is not None:
                w.cpu_sum += float(c)
                w.cpu_n += 1
        if now - self._balance_t < max(int(self.cfg.get("cpu_balance_min") or 5), 1) * 60:
            return
        self._balance_t = now
        cpu = [w.cpu_sum / w.cpu_n if w.cpu_n else None for w in self.workers]
        for w in self.workers:
            w.cpu_sum, w.cpu_n = 0.0, 0
        if None in cpu or max(cpu) < BALANCE_MIN_CPU:
            return                               # a worker was down the whole time, or nothing to balance
        old = [w.weight for w in self.workers]
        new = balance_weights(old, cpu)
        if new != old:
            self._set_weights(new)
            self.store.counters["cpu_balance_steps"] += 1
            log.info("CPU balance: worker CPU %s %% -> probe shares %s", " ".join(f"{c:.0f}" for c in cpu),
                     " ".join(f"{x / sum(new):.0%}" for x in new))

    def child_mem_mb(self):
        return sum(int(w.live.get("mem_mb") or 0) for w in self.workers if w.alive)

    def tracker_report(self):
        out = []
        for url, s in list(self.tracker_stats.items()):
            n = s["scrape_ok"] + s["scrape_fail"]
            out.append({"url": url, **s, "scrape_rate": round(s["scrape_ok"] / n, 3) if n else None,
                        "configured": url in self.cfg["trackers"]})
        out.sort(key=lambda x: (not x["configured"], -(x["scrape_ok"] + x["scrape_fail"])))
        return out

    def snapshot(self):
        lv = dict(self.live)
        jobs = self.jobs
        lv["active_probes"] = len(jobs)
        lv["refresh_probes"] = sum(1 for k in jobs.values() if k == "refresh")
        q = self.store.queues.get("other") if hasattr(self.store, "queues") else None
        lv["bep51_buffer"] = [len(q) if q is not None else 0, int(self.cfg.get("bep51_buffer") or 0)]
        lv["bep51_queries"] = self.store.counters.get("bep51_queries", 0)
        lv["bep51_replies"] = self.store.counters.get("bep51_replies", 0)
        lv["workers"] = self.workers_report()
        lv["error"] = self.error
        for k, d in (("peer_transport", "both"), ("tcp_after_s", 1.0), ("encryption", "prefer")):
            lv[k] = self.cfg.get(k, d)                    # 5.7: shown by Analytics → Connections
        return lv

    def workers_report(self):
        now = time.time()
        out = []
        for w in self.workers:
            lv = w.live
            out.append({"i": w.i, "port": int(self.cfg["port"]) + w.i,
                        "alive": w.alive, "restarts": w.restarts, "pid": w.proc.pid if w.proc else None,
                        "uptime": int(now - w.started_at) if w.alive else 0,
                        "dht_nodes": lv.get("dht_nodes", lv.get("dht_nodes_metric", 0)), "probes": len(w.inflight),
                        "loop_ms": lv.get("loop_ms"), "cpu": lv.get("cpu"), "cpu_brake": lv.get("cpu_brake", 1.0),
                        "rx_bps": lv.get("rx_bps", 0), "tx_bps": lv.get("tx_bps", 0), "mem_mb": lv.get("mem_mb"),
                        "incoming": lv.get("incoming_connections", 0), "peers": lv.get("peers_connected", 0),
                        "dht_ro": bool(lv.get("dht_read_only")),
                        "share": round(w.weight / (sum(x.weight for x in self.workers) or 1), 3),
                        "recycles": w.recycles, "cap_mb": self.live.get("worker_cap_mb", 0),
                        "mb_h": w.mb_h, "finished": w.finished, "diag": _public_diag(lv.get("diag")),
                        "error": w.error or lv.get("error")})
        return out

    def stop(self):
        """Blocks until the workers saved their DHT state (≤ STOP_WAIT s) and the last batches are applied."""
        if self.stop_evt.is_set():
            return
        self.stop_evt.set()
        self._broadcast(("stop",))
        end = time.time() + STOP_WAIT
        for w in self.workers:
            if w.proc is not None:
                w.proc.join(max(end - time.time(), 0.1))
                if w.proc.is_alive():
                    log.warning("worker %d did not stop in time: killed", w.i)
                    w.proc.kill()
        self._stopped.wait(5)

    # ---------------------------------------------------------------- processes
    def _spawn(self, w):
        parent, child = self._ctx.Pipe(duplex=True)
        cfg = worker_cfg(self.cfg, w.i, self.n)
        cfg["workers"] = self.n
        nodes = list(getattr(self.store, "nodes", ()))
        cfg["seed_nodes"] = [a for a in nodes if node_shard(a, self.n) == w.i][:20000]
        cfg["peers_enabled"] = bool(getattr(getattr(self.store, "peers", None), "enabled", True))
        cfg["keep_dht"] = bool(getattr(getattr(self.store, "peers", None), "keep_dht", False))
        p = self._ctx.Process(target=worker_main, args=(w.i, child, cfg), name=f"dhtsearch-w{w.i}", daemon=True)
        _start_process(p)
        child.close()
        w.proc, w.conn, w.alive, w.error = p, parent, True, None
        w.started_at = time.time()
        w.finished = 0
        w.trend.clear()                          # a new process: its growth is measured from scratch
        w.mb_h = None
        if self.mem_level:
            self._send(w, ("mem", self.mem_level))
        if any(x.weight != 1.0 for x in self.workers):    # 5.9: worker_cfg splits evenly; the CPU balance says otherwise
            self._send(w, ("cfg", {k: self._share(k, self.cfg[k], w) for k in BALANCE_KEYS if self.cfg.get(k) is not None}))
        log.info("worker %d started (pid %d, DHT port %d)", w.i, p.pid, cfg["port"])

    def _send(self, w, msg):
        if w.conn is None or not w.alive:
            return False
        try:
            w.conn.send(msg)
            return True
        except (OSError, ValueError, BrokenPipeError):
            return False

    def _broadcast(self, msg):
        for w in self.workers:
            self._send(w, msg)

    def _lost(self, w, why):
        """A worker died: its fetch probes go back to the front of the queue, re-scans fall due again."""
        if not w.alive:
            return
        w.alive = False
        w.error = why
        code = w.proc.exitcode if w.proc is not None else None
        try:
            w.conn.close()
        except Exception:
            pass
        n = 0
        for ih, kind in list(w.inflight.items()):
            if kind == "fetch" and self.store.requeue_probe(ih):
                n += 1
        w.inflight.clear()
        if self.stop_evt.is_set():
            return
        if w.recycling:                          # stopped by us for memory: straight back, it is not a failure
            w.recycling, w.over = 0.0, 0
            w.next_start = time.time()
            log.warning("worker %d recycled (memory): %d probes back to the queue", w.i, n)
            return
        w.restarts += 1
        delay = min(RESTART_MIN * 2 ** min(w.restarts - 1, 6), RESTART_MAX)
        w.next_start = time.time() + delay
        self.store.counters["worker_restarts"] += 1
        log.error("worker %d lost (%s, exit code %s): %d probes back to the queue, restarting in %d s", w.i, why, code, n, delay)

    # ---------------------------------------------------------------- the coordinator loop
    def run(self):
        try:
            for w in self.workers:
                self._spawn(w)
        except Exception as e:
            self.error = f"could not start the worker processes: {e}"
            log.exception(self.error)
            return
        t_fill = t_q = t_pt = 0.0
        try:
            while True:
                stopping = self.stop_evt.is_set()
                conns = {w.conn: w for w in self.workers if w.alive and w.conn is not None}
                if stopping and not conns:
                    break
                ready = mp_wait(list(conns), timeout=FILL_S) if conns else (time.sleep(FILL_S) or [])
                t0 = time.monotonic()
                for c in ready:
                    w = conns[c]
                    try:
                        while c.poll(0):
                            self._apply(w, c.recv())
                    except (EOFError, OSError):
                        self._lost(w, "pipe closed")
                if ready:
                    ms = (time.monotonic() - t0) * 1000.0
                    self._dispatch_ms.append(ms)
                    self.dispatch.note(ms)
                now = time.time()
                for w in self.workers:
                    if w.alive and w.recycling and now - w.recycling > RECYCLE_STOP_WAIT and w.proc is not None:
                        w.proc.kill()                # did not save and exit in time
                    if w.alive and w.proc is not None and not w.proc.is_alive():
                        self._lost(w, "process exited")
                    elif not w.alive and not stopping and w.next_start and now >= w.next_start:
                        w.next_start = 0
                        try:
                            self._spawn(w)
                        except Exception as e:
                            log.error("worker %d could not be restarted: %s", w.i, e)
                            w.next_start = now + RESTART_MAX
                if stopping:
                    continue
                if now - t_fill >= FILL_S:
                    t_fill = now
                    self._fill()
                if now - t_q >= LIVE_S:
                    t_q = now
                    q = self.store.queues.get("other") if hasattr(self.store, "queues") else None
                    self._broadcast(("q", len(q) if q is not None else 0))
                    self._aggregate()
                    self._check_memory(now)
                    self._mem_trend(now)
                    self._balance(now)
                if now - t_pt >= 10:
                    t_pt = now
                    self._record_point(now)
        except Exception:
            log.exception("error in the coordinator loop")
        finally:
            self._stopped.set()

    def _apply(self, w, msg):
        kind, b = msg
        if kind == "bye":
            if b.get("error"):
                w.error = b["error"]
            return
        st = self.store
        inflight = w.inflight
        peers = getattr(st, "peers", None)
        for e in b.get("ev", ()):
            t = e[0]
            try:
                if t == "h":
                    st.add_hash(e[1], e[2], prio=e[3], peer=e[4], node=e[5] if len(e) > 5 else None)
                elif t == "m":
                    st.save_torrent(e[1], e[2])
                elif t == "u":
                    st.update_health(e[1], e[2], e[3], e[4], e[5], detail=e[6])
                    d = e[6] or {}
                    c = st.counters              # since 5.0 (the Store's health_checks* also count ≤ 4.12)
                    c["scans"] += 1
                    if d.get("ci", 0) or d.get("cs", 0) or d.get("cp", 0):
                        c["scans_reached"] += 1
                    if d.get("cs", 0):
                        c["scans_seeded"] += 1
                        c["seeds_reached"] += int(d["cs"])
                elif t == "f":
                    st.mark_failed(e[1])
                elif t == "d":
                    st.defer_refresh(e[1])
                elif t == "n":
                    st.note_node(e[1])
                elif t == "p":
                    st.note_peer(e[1])
                elif t == "P" and peers is not None:
                    ih, src = e[1], e[6]
                    if src in ("a", "d") and ih not in inflight and ih not in st.torrents:
                        continue                 # announced/DHT peers are only kept for what is indexed or probed
                    peers.note(ih, e[2], e[3], e[4], e[5], src)
            except Exception:
                log.exception("applying %s from worker %d", t, w.i)
        for k, v in (b.get("cnt") or {}).items():
            st.counters[k] += v
        rx, tx = b.get("traffic") or (0, 0)
        if (rx or tx) and hasattr(st, "stats"):
            st.stats.add_traffic(rx, tx)
        for ih in b.get("ended", ()):
            if inflight.pop(ih, None) is not None:
                w.finished += 1
        for ih in b.get("aborted", ()):          # cut short (worker stopping or failing): fetches go back to the queue
            if inflight.pop(ih, None) == "fetch":
                st.requeue_probe(ih)
        if b.get("live") is not None:
            w.live = b["live"]
        if b.get("trk") is not None:
            w.trk = b["trk"]

    def _fill(self):
        """Probes for all the workers: forced first, the adaptive re-scan quota, pending hashes."""
        st = self.store
        alive = [w for w in self.workers if w.alive]
        if not alive:
            return
        maxp = self.max_probes_now()
        share = self.refresh_share_now() if self.cfg.get("refresh", True) else 0.0
        target = int(round(maxp * share))
        self.live["refresh_share_now"], self.live["refresh_target"], self.live["max_probes_now"] = round(share, 3), target, maxp
        self.live.update(st.rescan_stats())             # 5.3: the re-scan supply (lined up, running, last pass)
        caps = {}
        weights = [w.weight for w in alive]                # 5.9: CPU balance (all 1 = even shares)
        for w in alive:
            f = float(w.live.get("cpu_brake", 1.0) or 1.0)
            caps[w.i] = int(math.floor(weighted_split(maxp, weights, alive.index(w)) * f))
        busy = set()
        for w in self.workers:
            busy.update(w.inflight)
        n_ref = sum(1 for w in self.workers for k in w.inflight.values() if k == "refresh")
        out = {w.i: [] for w in alive}

        def free(w):
            return caps[w.i] - len(w.inflight)
        while True:
            w = max(alive, key=free)
            if free(w) <= 0:
                break
            ih, kind = st.next_forced(), "refresh"
            if ih is None:
                ih, kind = None, "fetch"
                if n_ref < target and st.refresh_due():
                    ih, kind = st.next_refresh(), "refresh"
                if ih is None:
                    ih, kind = st.next_pending(), "fetch"
                if ih is None and self.cfg.get("refresh", True):
                    ih, kind = st.next_refresh(), "refresh"
                if ih is None:
                    break
            if ih in busy:
                if kind == "fetch":
                    break
                continue
            np_, node = 0, None
            if kind == "fetch":
                node = st.hash_node(ih)
                peers = [p for p in st.hash_peers(ih) if is_global(p[0])]
            else:
                peers = known_peers(st, ih)
                np_ = st.num_pieces(ih)
                n_ref += 1
            busy.add(ih)
            w.inflight[ih] = kind
            out[w.i].append((ih, kind, peers, np_, node))
        for w in alive:
            if out[w.i] and not self._send(w, ("jobs", out[w.i])):
                self._lost(w, "send failed")

    def set_memory_budget(self, mb):
        """The memory guard's budget (memguard.MemGuard.check): the workers share what the main process leaves."""
        self.budget_mb = int(mb or 0)

    def worker_cap_mb(self, main_mb=None):
        if not self.budget_mb:
            return 0
        main_mb = _own_mem_mb() if main_mb is None else main_mb
        return max(WORKER_CAP_MIN, int((self.budget_mb * BUDGET_SHARE - (main_mb or 0)) / max(self.n, 1)))

    def _check_memory(self, now):
        """The safety net: recycle a worker above its cap (or the biggest one when the guard is critical)."""
        cap = self.worker_cap_mb()
        self.live["worker_cap_mb"] = cap
        if not cap:
            return
        alive = [w for w in self.workers if w.alive and not w.recycling]
        for w in alive:
            w.over = w.over + 1 if int(w.live.get("mem_mb") or 0) > cap else 0
        if not alive or now - self._last_recycle < RECYCLE_GAP:
            return
        over = [w for w in alive if w.over >= RECYCLE_OVER]
        if not over and self.mem_level >= 2:
            big = max(alive, key=lambda w: int(w.live.get("mem_mb") or 0))
            over = [big] if int(big.live.get("mem_mb") or 0) > cap * 0.6 else []
        if over:
            self._recycle(max(over, key=lambda w: int(w.live.get("mem_mb") or 0)), cap, now)

    def _mem_trend(self, now):
        """Growth of every worker over the last hour (≥ TREND_MIN_S of samples): MB per hour and KB kept per finished probe.
        Flat memory = 0 for both; a steady positive value is a leak (the recycling net hides it, this shows it)."""
        grow_kb = probes = 0
        for w in self.workers:
            if not w.alive or w.recycling:
                continue
            mem = w.live.get("mem_mb")
            if mem is None:
                continue
            if not w.trend or now - w.trend[-1][0] >= TREND_S:
                w.trend.append((now, int(mem), w.finished))
            t0, m0, f0 = w.trend[0]
            t1, m1, f1 = w.trend[-1]
            if t1 - t0 >= TREND_MIN_S:
                w.mb_h = round((m1 - m0) * 3600 / (t1 - t0), 1)
                grow_kb += (m1 - m0) * 1024
                probes += f1 - f0
            else:
                w.mb_h = None
        lv = self.live
        rates = [w.mb_h for w in self.workers if w.alive and w.mb_h is not None]
        lv["workers_mb_h"] = round(sum(rates), 1) if rates else None
        lv["kb_per_probe"] = round(grow_kb / probes, 2) if probes >= 100 else None
        lv["trim_freed_mb"] = round(sum(float((w.live.get("diag") or {}).get("trim_freed_mb") or 0) for w in self.workers), 1)

    def _recycle(self, w, cap, now):
        self._last_recycle = now
        w.recycling = now
        w.recycles += 1
        self.store.counters["worker_recycles"] += 1
        log.warning("worker %d uses %s MB (cap %d MB): recycling it (memory should not grow: worker diagnostics %s)",
                    w.i, w.live.get("mem_mb"), cap, w.live.get("diag"))
        if not self._send(w, ("stop",)):
            w.proc.kill()

    def _aggregate(self):
        """The live figures of the whole crawler: sums over the workers (+ this process' CPU)."""
        lv = self.live
        alive = [w for w in self.workers if w.alive]
        sums = ("rx_bps", "tx_bps", "rx_total", "tx_total", "dht_rx_total", "dht_tx_total", "peers_connected", "peers_half_open",
                "dht_torrents", "incoming_connections", "connection_attempts", "connect_timeouts", "dht_nodes", "dht_nodes_metric",
                "dht_replacements", "dht_active_requests", "nodes_known_to_crawl", "bep51_nodes_answering", "bep51_nodes_new",
                "bep51_nodes_due", "bep51_nodes_stale", "dead_peers", "dht_bad")
        for k in sums:
            lv[k] = sum(w.live.get(k, 0) or 0 for w in alive)
        own = self.cpu.sample()
        cpu = (own[0] if own else 0.0) + sum(float(w.live.get("cpu") or 0) for w in alive)
        lv["cpu"], lv["cpu_cores"] = round(cpu, 1), self.cpu.cores
        lv["cpu_pct"] = round(min(cpu / max(self.cpu.cores, 0.1), 100.0), 1)
        loops = [float(w.live.get("loop_ms") or 0) for w in alive]
        lv["loop_ms"] = round(max(loops), 1) if loops else 0.0
        lv["dispatch_ms"] = round(sum(self._dispatch_ms) / len(self._dispatch_ms), 1) if self._dispatch_ms else 0.0
        lv["cpu_brake"] = self.brake_factor()
        tos = [w.live.get("probe_timeout_now") for w in alive if w.live.get("probe_timeout_now")]
        if tos:
            self.probe_timeout_now = lv["probe_timeout_now"] = int(sum(tos) / len(tos))
        lv["sampling"] = any(w.live.get("sampling") for w in alive)
        lv["bep51_paused"] = any(w.live.get("bep51_paused") for w in alive)
        lv["dht_read_only_nodes"] = sum(1 for w in alive if w.live.get("dht_read_only"))     # 5.7: BEP 43 workers
        lv["workers_alive"], lv["workers_total"] = len(alive), self.n
        own_mem = _own_mem_mb()
        lv["mem_mb"] = (own_mem or 0) + self.child_mem_mb() if own_mem is not None else None
        errs = [f"worker {w.i}: {w.error or w.live.get('error')}" for w in self.workers if w.error or w.live.get("error")]
        lv["workers_error"] = errs[0] if errs else None
        trk = {}
        for w in self.workers:
            for url, s in w.trk.items():
                t = trk.setdefault(url, {"scrape_ok": 0, "scrape_fail": 0, "announce_ok": 0, "announce_fail": 0,
                                         "last_ok": 0, "last_fail": 0, "last_error": ""})
                for k in ("scrape_ok", "scrape_fail", "announce_ok", "announce_fail"):
                    t[k] += s.get(k, 0)
                if s.get("last_ok", 0) > t["last_ok"]:
                    t["last_ok"] = s["last_ok"]
                if s.get("last_fail", 0) > t["last_fail"]:
                    t["last_fail"], t["last_error"] = s["last_fail"], s.get("last_error", "")
        self.tracker_stats.clear()
        self.tracker_stats.update(trk)

    def _record_point(self, now):
        self._aggregate()
        jobs = self.jobs
        try:
            self.store.record_point(history_point(self.store, self.live, now, len(jobs),
                                                  sum(1 for k in jobs.values() if k == "refresh")))
        except Exception:
            log.exception("history point")


def is_global(ip):
    try:
        return ipaddress.ip_address(ip).is_global
    except ValueError:
        return False


def known_peers(store, ih, now=None):
    """Who a re-scan connects to first: announcers / seeders seen in the last 24 h (≤ KNOWN_CONNECT_MAX)."""
    ps = getattr(store, "peers", None)
    if ps is None or not getattr(ps, "enabled", False):
        return []
    cut = (now or time.time()) - KNOWN_CONNECT_AGE
    out = []
    for r in ps.peers_of(ih, 64):
        if r["last"] >= cut and r["port"] and ("a" in r["src"] or r["role"] == 1) and is_global(r["ip"]):
            out.append((r["ip"], r["port"]))
            if len(out) >= KNOWN_CONNECT_MAX:
                break
    return out


def flow_counts(c):
    """5.7: cumulative counts of what opens a new entry in a router's connection table, for the history (the web derives
    per-second rates): fu uTP connection attempts, ft TCP connects, fi peers connecting to us (TCP + uTP), qo DHT queries
    sent, qi DHT queries received."""
    g = c.get
    return {"fu": g("conn_utp_ok", 0) + g("conn_utp_fail", 0), "ft": g("conn_tcp_ok", 0) + g("conn_tcp_fail", 0),
            "fi": g("incoming_tcp", 0) + g("incoming_utp", 0),
            "qo": sum(v for k, v in c.items() if k.startswith("dht_q_out_")),
            "qi": sum(v for k, v in c.items() if k.startswith("dht_q_in_") and k not in ("dht_q_in_dropped", "dht_q_in_ignored"))
                  + g("dht_q_in_dropped", 0)}


def history_point(store, lv, now, probes, rprobes):
    """The 10 s history point: store analytics + the crawler's live figures (the sum of the workers)."""
    a = store.analytics()
    c, al = a["counters"], a["all"]                         # hidden torrents included: see Store.public_history
    return {
        "t": int(now),
        "rx_bps": round(lv.get("rx_bps", 0)), "tx_bps": round(lv.get("tx_bps", 0)),
        "dht_nodes": lv.get("dht_nodes", lv.get("dht_nodes_metric", 0)),
        "peers": lv.get("peers_connected", 0),
        "connections": lv.get("peers_connected", 0) + lv.get("peers_half_open", 0),
        "probes": probes,
        "torrents": al["torrents"], "files": al["files"],
        "hashes": a["hashes_discovered"], "pending": a["hashes_pending"],
        # cumulative counters: allow deriving rates (per min/h) and success rates on the web
        "ok": c.get("metadata_ok", 0), "fail": c.get("probe_timeouts", 0),
        "drop": c.get("stale_dropped", 0),
        "bq": c.get("bep51_queries", 0), "br": c.get("bep51_replies", 0),
        "verified": al["verified"],
        "chk": c.get("health_checks", 0), "overdue": al["overdue"],
        "dpg": c.get("dead_purged", 0),                     # 5.2: dead torrents removed (cumulative)
        **flow_counts(c),                                   # 5.7: new network flows (cumulative)
        "cpu": lv.get("cpu", 0), "cpu_cores": lv.get("cpu_cores", 0), "loop_ms": lv.get("loop_ms", 0),
        "mem_mb": lv["mem_mb"] if lv.get("mem_mb") is not None else (_own_mem_mb() or 0), "rprobes": rprobes,
        "workers": lv.get("workers_alive", 1), "dispatch_ms": lv.get("dispatch_ms", 0),
    }
