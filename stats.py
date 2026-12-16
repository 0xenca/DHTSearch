"""
PERSISTENT statistics (survive restarts and deployments).

  · cumulative counters             -> stats.json
  · lifetime totals                 -> stats.json  (uptime, sessions, cumulative traffic)
  · unique items seen (peers, nodes)-> stats.json  (HyperLogLog: ~0.8 % error, fixed size, unbounded)
  · uptime of the last 30 days      -> stats.json  (life.runs: [start, end] of every stretch the service was running)
  · the last 30 days (5.5)          -> stats.json  (days: the counters, sources and traffic at the start of each UTC day;
                                       hll_days: unique nodes/peers of each day) -> window_30d(): totals of the last 30 days
  · history in 2 resolutions        -> history_raw.jsonl (10 s · 24 h), history_m5.jsonl (5 min · 30 d)
    (4.5 retired history_h1.jsonl, 1 h · 2 years: analytics show 30 days at most; the file is deleted on start)

History points carry GAUGES (instantaneous values: averaged when aggregating) and cumulative COUNTERS
(the last value is taken). With cumulative counters the rate can be derived at any resolution.
"""
import base64
import hashlib
import json
import logging
import math
import os
import threading
import time
import zlib
from array import array
from collections import Counter

from jsonio import atomic_write, load_json, read_jsonl

GAUGES = ("rx_bps", "tx_bps", "dht_nodes", "peers", "connections", "probes", "pending", "overdue", "cpu", "cpu_cores",
          "loop_ms", "mem_mb", "rprobes", "workers", "dispatch_ms")
CUMULATIVE = ("torrents", "files", "hashes", "ok", "fail", "drop", "bq", "br", "rxb", "txb", "verified", "chk",
              "dpg",                                      # 5.7: kept at last (5.2 sent it, the packed tiers dropped it)
              "fu", "ft", "fi", "qo", "qi")              # 5.7: new connections (shards.flow_counts)
HISTORY_MAX = 30 * 86400         # the longest range the analytics show (and keep)
# name, step (s), retention (s)
TIERS = (("raw", 10, 24 * 3600), ("m5", 300, HISTORY_MAX))
UPTIME_WINDOW = 30 * 86400       # availability is measured over the last 30 days (long planned stops are forgotten)
RUN_GAP = 120                    # s without a tick = the process was stopped/suspended: a new run starts
RUNS_MAX = 5000
WINDOW = 30 * 86400              # 5.5: the analytics totals cover the last 30 days (not "since the first start")
WINDOW_DAYS = WINDOW // 86400
DAY_HLL_P = 12                   # unique nodes/peers of one UTC day: 4 KiB each (~1.6 %); the union of 30 days = the 30-day figure
log = logging.getLogger("stats")
_POW = [2.0 ** -i for i in range(80)]
FIELDS = ("t",) + GAUGES + CUMULATIVE + ("rxb", "txb")
_K = len(FIELDS)
_NAN = float("nan")


def _num(v):
    return int(v) if v.is_integer() and abs(v) < 2 ** 53 else v


def _hash64(item: str) -> int:
    return int.from_bytes(hashlib.blake2b(item.encode("utf-8", "ignore"), digest_size=8).digest(), "big")


class Tier:
    """History points of one resolution, PACKED: one flat array of doubles (8 B per field, NaN = absent) instead of a
    dict per point (~1.3 KB each: a 2-year hourly tier alone was ~25 MB). Behaves like the deque of dicts it replaces
    (append / popleft / iteration / [i] give dicts)."""
    __slots__ = ("a", "head")

    def __init__(self, pts=()):
        self.a = array("d")
        self.head = 0
        for p in pts:
            self.append(p)

    def append(self, p):
        g = p.get
        self.a.extend(_NAN if g(k) is None else float(g(k)) for k in FIELDS)

    def extend(self, pts):
        for p in pts:
            self.append(p)

    def __len__(self):
        return len(self.a) // _K - self.head

    def t(self, i):
        """Timestamp of point i (without building the dict)."""
        return self.a[(self.head + i) * _K]

    def _get(self, i):
        o = (self.head + i) * _K
        return {k: _num(v) for k, v in zip(FIELDS, self.a[o:o + _K]) if v == v}

    def __getitem__(self, i):
        n = len(self)
        if i < 0:
            i += n
        if not 0 <= i < n:
            raise IndexError(i)
        return self._get(i)

    def __iter__(self):
        for i in range(len(self)):
            yield self._get(i)

    def since(self, cutoff):
        """Index of the first point with t >= cutoff (binary search: points are in time order)."""
        lo, hi = 0, len(self)
        while lo < hi:
            mid = (lo + hi) // 2
            if self.t(mid) < cutoff:
                lo = mid + 1
            else:
                hi = mid
        return lo

    def popleft(self):
        p = self[0]
        self.head += 1
        if self.head >= 4096 and self.head * 2 >= len(self.a) // _K:
            del self.a[: self.head * _K]
            self.head = 0
        return p

    def drop_before(self, cutoff):
        k = self.since(cutoff)
        if k:
            del self.a[self.head * _K: (self.head + k) * _K]

    def clear(self):
        self.a = array("d")
        self.head = 0


class HLL:
    """HyperLogLog (p=14 -> 16 KiB of registers, typical error ~0.8 %)."""

    def __init__(self, p=14):
        self.p = p
        self.m = 1 << p
        self.reg = bytearray(self.m)
        self._cache = (0.0, 0)

    def add(self, item: str):
        self.add_hash(_hash64(item))

    def add_hash(self, h: int):
        idx = h >> (64 - self.p)
        w = h & ((1 << (64 - self.p)) - 1)
        rank = (64 - self.p) - w.bit_length() + 1
        if rank > self.reg[idx]:
            self.reg[idx] = rank

    def count(self) -> int:
        now = time.time()
        if now - self._cache[0] < 5:
            return self._cache[1]
        m = self.m
        alpha = 0.7213 / (1 + 1.079 / m)
        est = alpha * m * m / sum(_POW[r] for r in self.reg)
        zeros = self.reg.count(0)
        if est <= 2.5 * m and zeros:                  # small-range correction (linear counting)
            est = m * math.log(m / zeros)
        self._cache = (now, int(round(est)))
        return self._cache[1]

    @classmethod
    def union(cls, hlls, p):
        """One HLL counting every item of `hlls` (same p): the register-wise maximum."""
        u = cls(p)
        for x in hlls:
            if x.p == p:
                u.reg = bytearray(map(max, u.reg, x.reg))
        return u

    def to_b64(self) -> str:
        return base64.b64encode(zlib.compress(bytes(self.reg), 6)).decode("ascii")

    @classmethod
    def from_b64(cls, s, p=14):
        h = cls(p)
        try:
            raw = zlib.decompress(base64.b64decode(s))
            if len(raw) == h.m:
                h.reg = bytearray(raw)
        except Exception:
            pass
        return h


class _Agg:
    """Aggregates 10 s points into `step`-second buckets (gauges: mean; cumulative: last value)."""

    def __init__(self, step):
        self.step = step
        self.start = None
        self.n = 0
        self.sums = Counter()
        self.last = {}

    def add(self, p):
        b = p["t"] // self.step * self.step
        if self.start is not None and b < self.start:      # clock going backwards: stay in the current bucket
            b = self.start
        out = None
        if self.start is not None and b != self.start:
            out = self.finish()
        if self.start is None or out is not None:
            self.start = b
        self.n += 1
        for g in GAUGES:
            if g in p and p[g] is not None:
                self.sums[g] += p[g]
        for c in CUMULATIVE:
            if c in p:
                self.last[c] = p[c]
        return out

    def finish(self):
        if not self.n:
            return None
        pt = {"t": self.start + self.step // 2}
        for g in GAUGES:
            if g in self.sums:
                pt[g] = round(self.sums[g] / self.n, 1)
        pt.update(self.last)
        self.n = 0
        self.sums = Counter()
        self.last = {}
        return pt


def merge_runs(runs, gap=0):
    """Sorted, merged [start, end] intervals (those closer than `gap` seconds become one)."""
    out = []
    for a, b in sorted([int(a), int(b)] for a, b in runs if b >= a):
        if out and a <= out[-1][1] + gap:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def runs_from_points(ts, step, gap):
    """Running intervals from history timestamps (a point exists only while the service runs): consecutive points
    closer than `gap` belong to the same run; each point covers +-step/2."""
    runs = []
    for t in ts:
        a, b = t - step / 2, t + step / 2
        if runs and a <= runs[-1][1] + gap - step:
            runs[-1][1] = b
        else:
            runs.append([a, b])
    return [[int(a), int(b)] for a, b in runs]


def uptime_window(runs, first_start, runs_since, now, window=UPTIME_WINDOW):
    """Uptime over the last `window` seconds: (seconds running, seconds of the window, downtimes [[from, to, s], …]
    newest first). The window starts at the latest of: now - window, the first start, and the moment since which the
    runs are known (an upgrade rebuilds them from the 30-day history: before that nothing is known, not "down")."""
    start = max(now - window, first_start or 0, runs_since or 0)
    span = max(now - start, 0)
    up, down, prev = 0, [], start
    for a, b in merge_runs(runs):
        if b <= start:
            continue
        a, b = max(a, start), min(b, now)
        if a > prev + RUN_GAP:
            down.append([int(prev), int(a), int(a - prev)])
        if b > a:
            up += b - a
        prev = max(prev, b)
    if now > prev + RUN_GAP:
        down.append([int(prev), int(now), int(now - prev)])
    return min(up, span), span, down[::-1]


def downsample(pts, max_points, base_step):
    """Reduces to at most ~max_points by grouping consecutive points, without grouping across gaps
    (restarts), so that charts can keep breaking the line there."""
    if len(pts) <= max_points:
        return pts
    g = math.ceil(len(pts) / max_points)
    gap = max(base_step * 4, 60)
    out, grp = [], []

    def flush():
        if not grp:
            return
        agg = {"t": grp[-1]["t"]}
        for k in GAUGES:
            vals = [p[k] for p in grp if k in p and p[k] is not None]
            if vals:
                agg[k] = round(sum(vals) / len(vals), 1)
        for k in CUMULATIVE:
            for p in reversed(grp):
                if k in p:
                    agg[k] = p[k]
                    break
        out.append(agg)
        grp.clear()

    prev_t = None
    for p in pts:
        if grp and (len(grp) >= g or (prev_t is not None and p["t"] - prev_t > gap)):
            flush()
        grp.append(p)
        prev_t = p["t"]
    flush()
    return out


class Stats:
    def __init__(self, data_dir, session=True):
        """session=False: offline tools (tools.py upgrade): no session is counted and no running time is recorded."""
        self.dir = data_dir
        self.lock = threading.RLock()
        st = load_json(os.path.join(data_dir, "stats.json"), {})
        self.counters = Counter(st.get("counters", {}))
        self.sources = Counter(st.get("sources", {}))
        life = st.get("life", {})
        self.life = {"first_start": st.get("first_start") or int(time.time()), "uptime_s": 0.0, "sessions": 0,
                     "rx_bytes": 0, "tx_bytes": 0}
        self.life.update(life)
        self.session = session
        if session:
            self.life["sessions"] += 1
        self.session_start = time.time()
        self._last_tick = self.session_start
        self.hll_peers = HLL.from_b64(st["hll_peers"]) if st.get("hll_peers") else HLL()
        self.hll_nodes = HLL.from_b64(st["hll_nodes"]) if st.get("hll_nodes") else HLL()
        # 5.5: the last 30 days. days = [{"t", "c": counters, "s": sources, "rx", "tx"}] at the start of each UTC day (first
        # one: the first start of 5.5); hll_days = {day number: [nodes, peers]}. Older versions ignore both keys.
        self.days = [m for m in st.get("days") or () if isinstance(m, dict) and isinstance(m.get("t"), (int, float))]
        self.day_hll = {}
        for k, v in (st.get("hll_days") or {}).items():
            if str(k).isdigit() and isinstance(v, list) and len(v) == 2:
                self.day_hll[int(k)] = [HLL.from_b64(v[0], DAY_HLL_P), HLL.from_b64(v[1], DAY_HLL_P)]
        self._today = None                                 # (day number, nodes HLL, peers HLL) of the current UTC day
        self._win_cache = (0.0, None)

        # history. raw (10 s, 24 h) is APPENDED to history_raw.jsonl (it used to be rewritten whole every minute:
        # ~3 GB/day of writes); older formats: history_raw.json, or stats.json["history"]
        self._paths = {"raw": os.path.join(data_dir, "history_raw.jsonl"), "m5": os.path.join(data_dir, "history_m5.jsonl"),
                       "h1": os.path.join(data_dir, "history_h1.jsonl")}
        if os.path.exists(self._paths["raw"]):
            raw = self._load_tier("raw", TIERS[0][2])
        else:
            raw = load_json(os.path.join(data_dir, "history_raw.json"), None)
            if raw is None:
                raw = st.get("history", [])
            with open(self._paths["raw"], "w", encoding="utf-8") as f:
                for pt in raw:
                    f.write(json.dumps(pt, separators=(",", ":")) + "\n")
        self.tiers = {"raw": Tier(raw)}
        del raw
        for name, step, keep in TIERS[1:]:
            self.tiers[name] = Tier(self._load_tier(name, keep))
        self._agg = {name: _Agg(step) for name, step, _ in TIERS[1:]}
        self._files = {}
        self._raw_dirty = False
        self._last_flush = {"meta": 0.0, "raw": 0.0}
        self._trim_raw()
        self._repair_life()
        for name, step, keep in TIERS[1:]:                # first start after the upgrade: backfill from raw
            if not self.tiers[name] and self.tiers["raw"]:
                self._backfill(name)
        retired = os.path.join(data_dir, "history_h1.jsonl")
        if os.path.exists(retired):                       # 4.5: the 1 h · 2 years tier is gone (30 days at most)
            try:
                os.remove(retired)
                log.info("history_h1.jsonl removed: history is kept for 30 days")
            except OSError as e:
                log.warning("could not remove %s: %s", retired, e)
        self._init_runs()
        if session:
            self.life["runs"].append([int(self.session_start), int(self.session_start)])
            self._roll_day(self.session_start)

    def _init_runs(self):
        """life.runs: when the service was running in the last 30 days. Missing (upgrade from <= 4.4): rebuilt from
        the 5-min history (30 days; a gap of > 10 min = stopped) and the 10 s history (24 h)."""
        runs = self.life.get("runs")
        if isinstance(runs, list) and "runs_since" in self.life:
            self.life["runs"] = merge_runs(runs)
            return
        m5, raw = self.tiers["m5"], self.tiers["raw"]
        rebuilt = runs_from_points([m5.t(i) for i in range(len(m5))], 300, 600) + \
            runs_from_points([raw.t(i) for i in range(len(raw))], 10, 60)
        firsts = [x.t(0) for x in (m5, raw) if len(x)]
        self.life["runs"] = merge_runs(rebuilt, gap=RUN_GAP)
        self.life["runs_since"] = int(min(firsts)) if firsts else int(time.time())

    def _prune_runs(self, now):
        runs = self.life["runs"]
        cut = now - UPTIME_WINDOW - 86400
        if runs and (runs[0][1] < cut or len(runs) > RUNS_MAX):
            runs = [r for r in runs if r[1] >= cut]
            if len(runs) > RUNS_MAX:
                runs = merge_runs(runs, gap=3600)[-RUNS_MAX:]
            self.life["runs"] = runs

    def _repair_life(self):
        """Once only: if the 10 s history covers MORE time than was recorded as uptime (typical when migrating from a
        version without lifetime totals), uptime and traffic are rebuilt from it. That way "availability" and the
        averages are not absurd right after upgrading. (Anything older than the last 24 h cannot be recovered.)"""
        if self.life.get("repaired"):
            return
        self.life["repaired"] = True
        pts = self.tiers["raw"]
        up = rx = tx = 0.0
        for i in range(1, len(pts)):
            a, b = pts[i - 1], pts[i]
            dt = b.get("t", 0) - a.get("t", 0)
            if 0 < dt <= 60:
                up += dt
                rx += (b.get("rx_bps") or 0) * dt
                tx += (b.get("tx_bps") or 0) * dt
        if up > self.life["uptime_s"] * 1.5:
            self.life["uptime_s"] = up
            self.life["rx_bytes"] = max(self.life["rx_bytes"], int(rx))
            self.life["tx_bytes"] = max(self.life["tx_bytes"], int(tx))

    # ------------------------------------------------------------- history
    def _load_tier(self, name, keep):
        cutoff = time.time() - keep
        return (p for p in read_jsonl(self._paths[name]) if isinstance(p, dict) and p.get("t", 0) >= cutoff)

    def _backfill(self, name):
        agg = _Agg(dict((n, s) for n, s, _ in TIERS)[name])
        for p in self.tiers["raw"]:
            out = agg.add(p)
            if out:
                self.tiers[name].append(out)
                self._append_file(name, out)

    def _append_file(self, name, pt):
        f = self._files.get(name)
        if f is None:
            f = self._files[name] = open(self._paths[name], "a", encoding="utf-8")
        f.write(json.dumps(pt, separators=(",", ":")) + "\n")        # buffered: written in 8 KB blocks, flushed every 5 min

    def _trim_raw(self):
        cutoff = time.time() - TIERS[0][2]
        self.tiers["raw"].drop_before(cutoff)

    def record_point(self, p: dict):
        """Adds a 10 s point and aggregates it into the coarser resolutions."""
        with self.lock:
            self.tick()
            p = dict(p)
            raw = self.tiers["raw"]
            if raw and p["t"] < raw.t(len(raw) - 1):         # history is always monotonic even if the clock goes back
                p["t"] = _num(raw.t(len(raw) - 1))
            p["rxb"], p["txb"] = self.life["rx_bytes"], self.life["tx_bytes"]
            self.tiers["raw"].append(p)
            self._trim_raw()
            self._append_file("raw", p)
            for name, step, keep in TIERS[1:]:
                out = self._agg[name].add(p)
                if out:
                    self.tiers[name].append(out)
                    self._append_file(name, out)
                    self.tiers[name].drop_before(time.time() - keep)

    def tier_for(self, seconds):
        return "raw" if seconds <= 24 * 3600 else "m5"

    def get_history(self, seconds=3600, max_points=600):
        """Points of the requested range. The tier suited to the range is used and, if the coarse tier does not reach the
        present yet (e.g. right after upgrading), it is completed with the finer tiers so the chart is not empty."""
        seconds = max(60, min(int(seconds), HISTORY_MAX))
        order = [n for n, _, _ in TIERS]                       # raw, m5, h1
        steps = {n: st for n, st, _ in TIERS}
        name = self.tier_for(seconds)
        cutoff = time.time() - seconds
        pts, last = [], cutoff
        with self.lock:
            for tier in reversed(order[: order.index(name) + 1]):     # from coarsest to finest
                tr = self.tiers[tier]
                add = [tr[i] for i in range(tr.since(max(cutoff, last)), len(tr)) if tr.t(i) > last]
                if add:
                    pts += add
                    last = add[-1]["t"] + steps[tier] / 2         # later points come from the finer tier
        return downsample(pts, max_points, steps[name])

    def coverage(self):
        """How much history there really is in each resolution (so the web knows which ranges to offer)."""
        with self.lock:
            out = {}
            for name, _, _ in TIERS:
                d = self.tiers[name]
                out[name] = {"points": len(d), "from": _num(d.t(0)) if len(d) else None, "to": _num(d.t(len(d) - 1)) if len(d) else None}
            return out

    # ---------------------------------------------------------- the last 30 days (5.5)
    def _roll_day(self, now):
        """At the first tick of each UTC day: a mark of the counters (the 30-day totals subtract the oldest mark of the
        window) and a new pair of daily HLLs; marks and HLLs older than the window are dropped."""
        day = int(now // 86400)
        if self._today is None or self._today[0] != day:
            pair = self.day_hll.get(day)
            if pair is None:
                pair = self.day_hll[day] = [HLL(DAY_HLL_P), HLL(DAY_HLL_P)]
            for k in [k for k in self.day_hll if k <= day - WINDOW_DAYS or k > day]:
                del self.day_hll[k]
            self._today = (day, pair[0], pair[1])
        if not self.days or int(self.days[-1]["t"] // 86400) != day:
            self.days.append({"t": int(now), "c": dict(self.counters), "s": dict(self.sources),
                              "rx": int(self.life["rx_bytes"]), "tx": int(self.life["tx_bytes"])})
            self.days = [m for m in self.days if m["t"] >= now - WINDOW - 86400][-(WINDOW_DAYS + 2):]
            self._win_cache = (0.0, None)

    def window_30d(self, now=None):
        """Totals of the last 30 days: counters and sources (current − the oldest daily mark inside the window), traffic,
        unique nodes and peers (union of the daily HLLs). `from` = where the window starts: later than 30 days ago until
        5.5 has run that long (the web then says "since <date>")."""
        now = now or time.time()
        with self.lock:
            at, cached = self._win_cache
            if cached is not None and now - at < 30:
                return cached
            base = next((m for m in self.days if m["t"] >= now - WINDOW), self.days[-1] if self.days else None)
            if base is None:                               # offline tools: no marks, the window is empty
                base = {"t": int(now), "c": dict(self.counters), "s": dict(self.sources),
                        "rx": self.life["rx_bytes"], "tx": self.life["tx_bytes"]}

            def diff(cur, old):
                out = {}
                for k, v in cur.items():
                    d = v - (old.get(k) or 0)
                    if d > 0:
                        out[k] = d
                return out
            day = int(now // 86400)
            days = [v for k, v in self.day_hll.items() if day - WINDOW_DAYS < k <= day]
            out = {"from": int(base["t"]), "days": round(max(now - base["t"], 0) / 86400, 2),
                   "counters": diff(self.counters, base.get("c") or {}), "sources": diff(self.sources, base.get("s") or {}),
                   "rx_bytes": max(int(self.life["rx_bytes"]) - int(base.get("rx") or 0), 0),
                   "tx_bytes": max(int(self.life["tx_bytes"]) - int(base.get("tx") or 0), 0),
                   "nodes_unique": HLL.union((x[0] for x in days), DAY_HLL_P).count() if days else 0,
                   "peers_unique": HLL.union((x[1] for x in days), DAY_HLL_P).count() if days else 0}
            self._win_cache = (now, out)
            return out

    # ---------------------------------------------------------- lifetime totals
    def tick(self):
        now = time.time()
        dt = now - self._last_tick
        self._last_tick = now
        if not self.session:
            return
        self._roll_day(now)
        runs = self.life["runs"]
        if 0 < dt < RUN_GAP:                              # if the process was stopped, that gap is not counted
            self.life["uptime_s"] += dt
            if runs:
                runs[-1][1] = max(runs[-1][1], int(now))
        elif dt >= RUN_GAP:                               # suspended / clock jump: a new run
            runs.append([int(now), int(now)])
        self._prune_runs(now)

    def add_traffic(self, rx, tx):
        if rx > 0 or tx > 0:
            self.life["rx_bytes"] += max(int(rx), 0)
            self.life["tx_bytes"] += max(int(tx), 0)

    def note_peer(self, ip: str):
        if ip:
            h = _hash64(ip)
            self.hll_peers.add_hash(h)
            t = self._today
            if t is not None:
                t[2].add_hash(h)

    def note_node(self, addr: str):
        h = _hash64(addr)
        self.hll_nodes.add_hash(h)
        t = self._today
        if t is not None:
            t[1].add_hash(h)

    def snapshot(self):
        with self.lock:
            self.tick()
            now = time.time()
            return {
                "first_start": self.life["first_start"],
                "uptime_total": int(self.life["uptime_s"]),
                "session_uptime": int(now - self.session_start),
                "sessions": self.life["sessions"],
                "rx_bytes": self.life["rx_bytes"],
                "tx_bytes": self.life["tx_bytes"],
                "peers_unique": self.hll_peers.count(),
                **self.uptime_30d(now),
                "nodes_unique": self.hll_nodes.count(),
                "coverage": self.coverage(),
            }

    def uptime_30d(self, now=None):
        now = now or time.time()
        runs = self.life["runs"]
        if self.session and runs and runs[-1][1] >= self._last_tick - 1:
            # this process is running right now: its run reaches "now", not the last 10 s tick
            runs = runs[:-1] + [[runs[-1][0], max(runs[-1][1], int(now))]]
        up, span, down = uptime_window(runs, self.life["first_start"], self.life.get("runs_since"), now)
        return {"uptime_30d": int(up), "window_30d": int(span),
                "availability_30d": round(up / span * 100, 3) if span else 100.0,
                "downtime_30d": int(max(span - up, 0)), "downtimes_30d": down[:20], "outages_30d": len(down)}

    # ------------------------------------------------------------ persistence
    def flush(self, force=False):
        now = time.time()
        with self.lock:
            self.tick()
            do_meta = force or now - self._last_flush["meta"] >= 300          # counters: every 5 min (and on shutdown)
            meta = None
            if do_meta:
                life = dict(self.life, runs=[list(r) for r in self.life["runs"]])
                meta = {"counters": dict(self.counters), "sources": dict(self.sources), "life": life,
                        "first_start": self.life["first_start"], "hll_peers": self.hll_peers.to_b64(),
                        "hll_nodes": self.hll_nodes.to_b64(), "days": [dict(m) for m in self.days],
                        "hll_days": {str(k): [v[0].to_b64(), v[1].to_b64()] for k, v in self.day_hll.items()}}
                self._last_flush["meta"] = now
                for f in self._files.values():
                    f.flush()
        if meta is not None:                               # disk write happens OUTSIDE the lock
            atomic_write(os.path.join(self.dir, "stats.json"), meta)

    def compact_tiers(self):
        """Rewrites the history .jsonl files without already-expired points (maintenance, once a day)."""
        with self.lock:
            self._trim_raw()
            for name, _, keep in TIERS:
                f = self._files.pop(name, None)
                if f:
                    f.close()
                tmp = self._paths[name] + ".new"
                with open(tmp, "w", encoding="utf-8") as out:
                    for p in self.tiers[name]:
                        out.write(json.dumps(p, separators=(",", ":")) + "\n")
                os.replace(tmp, self._paths[name])

    def close(self):
        self.flush(force=True)
        with self.lock:
            for f in self._files.values():
                f.close()
            self._files.clear()
