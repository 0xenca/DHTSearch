"""
Memory guard: keeps the program's own memory (anonymous RSS: Python objects, numpy, libtorrent) under a BUDGET, acting
BEFORE the container runs out instead of after.

Every 10 s it reads the process memory and compares it with the budget (--mem-budget MB; by default 30 % of the memory
the container / service may use, between 256 MB and 1 GB):

  normal   < 75 %      nothing (free heap memory is still given back to the system every minute)
  high     >= 75 %     half the simultaneous probes and peer connections, the index delta is written to disk, pending
                       queues cut to a quarter, peers capped to half, caches dropped, heap trimmed
  critical >= 90 %     NO new probes (the running ones finish), a quarter of the connections, queues cut to 200,
                       peers to a quarter, a checkpoint (gives back the column pages changed since the last one)

It goes back one level only when memory is clearly lower (65 % / 80 %), so it does not flap. File cache (state.bin,
the index, meta.log) is not counted: the kernel reclaims it by itself whenever memory is needed.
"""
import gc
import logging
from collections import deque
import os
import threading
import time

from memstat import process_memory, trim

log = logging.getLogger("memguard")

HIGH, CRITICAL = 0.75, 0.90              # share of the budget that raises the level
LIMIT_SHARE = 0.85                       # effective budget: at most this share of the service's hard limit (MemoryMax), which
                                         # also counts the file cache: a budget next to the limit acts too late (4.10)
HIGH_OFF, CRITICAL_OFF = 0.65, 0.80      # ... and that lowers it again
LEVELS = ("normal", "high", "critical")


def _read(path):
    try:
        with open(path) as f:
            v = f.read().strip()
        return None if v in ("", "max") else int(v)
    except (OSError, ValueError):
        return None


def memory_limit_mb(skip_own=False):
    """The memory this process may use: the lowest limit of its cgroup and every parent (systemd MemoryMax/High of the
    service, the LXC / Docker container) and the RAM the system reports (LXC with lxcfs shows the container's).
    skip_own: leave out this process' own cgroup (the service's MemoryMax, which install.sh derives from the budget):
    the memory of the machine / container itself."""
    lims = []
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    lims.append(int(line.split()[1]) * 1024)
                    break
    except (OSError, ValueError):
        pass
    try:
        with open("/proc/self/cgroup") as f:
            lines = f.read().splitlines()
    except OSError:
        lines = []
    for line in lines:
        h, _, rest = line.partition(":")
        ctrl, _, path = rest.partition(":")
        if h == "0" and ctrl == "":                                       # cgroup v2
            d = "/sys/fs/cgroup" + path.rstrip("/")
            if skip_own and d != "/sys/fs/cgroup":
                d = os.path.dirname(d)
            while d.startswith("/sys/fs/cgroup"):
                for name in ("memory.max", "memory.high"):
                    v = _read(os.path.join(d, name))
                    if v:
                        lims.append(v)
                if d == "/sys/fs/cgroup":
                    break
                d = os.path.dirname(d)
        elif "memory" in ctrl.split(","):                                 # cgroup v1
            own = "/sys/fs/cgroup/memory" + path
            for d in ((os.path.dirname(own.rstrip("/")),) if skip_own else (own,)) + ("/sys/fs/cgroup/memory",):
                v = _read(os.path.join(d, "memory.limit_in_bytes"))
                if v and v < (1 << 60):
                    lims.append(v)
    return min(lims) // (1 << 20) if lims else None


def auto_budget_mb():
    lim = memory_limit_mb()
    if not lim:
        return 768
    return int(min(max(lim * 0.30, 256), 1024))


class MemGuard(threading.Thread):
    def __init__(self, store, get_crawler=lambda: None, budget_mb=None, interval=10):
        super().__init__(daemon=True, name="memguard")
        self.store = store
        self.get_crawler = get_crawler
        self.auto = not budget_mb
        self.budget = int(budget_mb) if budget_mb else auto_budget_mb()
        self.interval = interval
        self.level = 0
        self.stop_evt = threading.Event()
        self.events = {"high": 0, "critical": 0}
        self.last = {"anon_mb": None, "at": 0, "changed_at": 0, "event_at": 0}
        self.advisor = None                                # advisor.Advisor: auto-tune runs in this thread (app.py)
        self._last_trim = 0.0
        self._last_ckpt = 0.0
        self._last_release, self._release_lvl = 0.0, 0
        self.levels = deque(maxlen=8640)                  # the level at every check (10 s): last 24 h, for the advisor

    def stop(self):
        self.stop_evt.set()

    def info(self):
        lv = list(self.levels)
        high = round(sum(1 for x in lv if x) / len(lv), 3) if lv else 0.0
        return {"budget_mb": self.budget, "effective_mb": self.effective_mb(), "auto": self.auto, "level": LEVELS[self.level],
                **self.last, "events": dict(self.events), "high_share_24h": high, "checks_24h": len(lv)}

    def effective_mb(self, limit_mb=None):
        """The budget actually enforced: never closer to the service's hard limit than LIMIT_SHARE."""
        if limit_mb is None:
            limit_mb = self.last.get("limit_mb")
        if limit_mb:
            return max(64, min(self.budget, int(limit_mb * LIMIT_SHARE)))
        return self.budget

    def run(self):
        while not self.stop_evt.wait(self.interval):
            try:
                self.check()
            except Exception:
                log.exception("memory guard")
            if self.advisor is not None:
                try:
                    self.advisor.tick(time.time())
                except Exception:
                    log.exception("auto-tune")

    def check(self, anon_mb=None):
        """One evaluation (also called by the tests with a made-up figure). Returns the level."""
        now = time.time()
        if anon_mb is None:
            pm = process_memory()
            anon_mb = pm.get("rss_anon_mb")
            cr = self.get_crawler()
            if anon_mb is not None and cr is not None and hasattr(cr, "child_mem_mb"):
                anon_mb += cr.child_mem_mb()                # worker processes (shards.py): the budget covers them all
            cg = pm.get("cgroup") or {}
            if os.environ.get("INVOCATION_ID"):             # a systemd service: its cgroup holds only this service
                if anon_mb is not None and cg.get("anon_mb"):
                    anon_mb = max(anon_mb, int(cg["anon_mb"]))  # what the kernel counts (incl. memory RssAnon misses)
                self.last["limit_mb"] = cg.get("limit_mb")
        if anon_mb is None:                                 # not Linux: only the periodic trim
            if now - self._last_trim >= 60:
                trim()
                self._last_trim = now
            return self.level
        budget = self.effective_mb()
        cr = self.get_crawler()
        if cr is not None and hasattr(cr, "set_memory_budget"):
            cr.set_memory_budget(budget)                    # the workers' caps (shards: recycling)
        frac = anon_mb / max(budget, 1)
        if frac >= CRITICAL:
            lvl = 2
        elif frac >= HIGH:
            lvl = 2 if self.level == 2 and frac >= CRITICAL_OFF else 1
        elif self.level and frac >= HIGH_OFF:
            lvl = 1
        else:
            lvl = 0
        if lvl != self.level:
            log.warning("memory %s: program %d MB of a %d MB budget (%.0f %%)%s", LEVELS[lvl], anon_mb, budget,
                        frac * 100, " -> releasing memory and slowing the crawler" if lvl > self.level else "")
            if lvl > self.level:
                self.events[LEVELS[lvl]] += 1
                self.last["event_at"] = int(now)
            self.level = lvl
            self.last["changed_at"] = int(now)
        cr = self.get_crawler()
        if cr is not None and hasattr(cr, "set_memory_pressure"):
            cr.set_memory_pressure(lvl)
        if lvl:
            self.release(lvl, now)
        else:
            self._release_lvl = 0
        if not lvl and now - self._last_trim >= 60:
            trim()
            self._last_trim = now
        self.last.update(anon_mb=int(anon_mb), at=int(now))
        self.levels.append(lvl)
        return lvl

    def release(self, lvl, now):
        st = self.store
        res = None
        if now - self._last_release >= 60 or lvl > self._release_lvl:    # the heavier part: at most once a minute
            self._last_release, self._release_lvl = now, lvl
            res = st.release_memory(lvl)
            log.info("memory guard (%s): released %s", LEVELS[lvl], res)
        if lvl >= 2 and now - self._last_ckpt >= 1800:
            self._last_ckpt = now
            try:
                st.checkpoint()                             # changed column pages back to file cache
            except Exception as e:
                log.warning("memory guard: checkpoint failed: %s", e)
        gc.collect()
        trim()
        self._last_trim = now
        return res
