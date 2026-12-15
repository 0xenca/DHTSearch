"""
CPU telemetry and the crawler's CPU brake.

- CpuMeter: CPU used by this process (all threads) between two samples, as % of ONE core and as % of the cores this
  process may really use (CPU affinity and the cgroup quota, `cpu.max` v2 or `cpu.cfs_quota_us` v1).
- LoopBrake: the crawler's main loop (each worker's event loop) does all the protocol work in Python; when one iteration takes more than
  SLOW_MS for a whole minute (CPU saturated, or the GIL held by the web), the probes are cut by 25 % (like the memory guard
  does) so a configuration sized for 8 cores does not choke a 2-core machine. Below FAST_MS for a minute they come back.

Pure Python, no dependency: the clocks and files are injectable for the tests.
"""
import os
import time

SLOW_MS, FAST_MS = 500.0, 200.0      # loop work per iteration that triggers / releases the brake
BRAKE_AFTER = 60.0                   # s the loop must stay slow (or fast) before the factor changes
BRAKE_STEP, BRAKE_MIN = 0.75, 0.25   # each step keeps 75 % of the probes; never below 25 %


def _read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return None


def cgroup_quota(root="/sys/fs/cgroup"):
    """Cores allowed by the cgroup CPU quota (None = no quota)."""
    v2 = _read(os.path.join(root, "cpu.max"))                       # "max 100000" or "200000 100000"
    if v2:
        parts = v2.split()
        if len(parts) == 2 and parts[0] != "max":
            try:
                q, p = int(parts[0]), int(parts[1])
                if q > 0 and p > 0:
                    return q / p
            except ValueError:
                pass
        return None
    q, p = _read(os.path.join(root, "cpu", "cpu.cfs_quota_us")), _read(os.path.join(root, "cpu", "cpu.cfs_period_us"))
    if q is None:
        q, p = _read(os.path.join(root, "cpu.cfs_quota_us")), _read(os.path.join(root, "cpu.cfs_period_us"))
    try:
        q, p = int(q), int(p)
        return q / p if q > 0 and p > 0 else None
    except (TypeError, ValueError):
        return None


def available_cores(root="/sys/fs/cgroup"):
    """Cores this process may use: the lowest of CPU affinity, cgroup quota and os.cpu_count() (≥ 0.1)."""
    try:
        n = float(len(os.sched_getaffinity(0)))
    except (AttributeError, OSError):
        n = float(os.cpu_count() or 1)
    q = cgroup_quota(root)
    if q:
        n = min(n, q)
    return max(round(n, 2), 0.1)


def _proc_cpu_s():
    t = os.times()
    return t.user + t.system


class CpuMeter:
    def __init__(self, cpu_s=_proc_cpu_s, clock=time.monotonic, cores=None):
        self._cpu_s, self._clock = cpu_s, clock
        self.cores = cores if cores is not None else available_cores()
        self._prev = None

    def sample(self):
        """(% of one core, % of the available cores) since the previous call; None on the first call."""
        now, cpu = self._clock(), self._cpu_s()
        prev, self._prev = self._prev, (now, cpu)
        if prev is None or now <= prev[0]:
            return None
        one = max(cpu - prev[1], 0.0) / (now - prev[0]) * 100.0
        return round(one, 1), round(min(one / self.cores, 100.0), 1)


class LoopBrake:
    """Tracks how long each crawler loop iteration works (ms) and derives the probe factor (1.0 … BRAKE_MIN)."""

    def __init__(self, clock=time.monotonic, slow_ms=SLOW_MS, fast_ms=FAST_MS, after=BRAKE_AFTER):
        self._clock = clock
        self.slow_ms, self.fast_ms, self.after = slow_ms, fast_ms, after
        self.factor = 1.0
        self._sum = self._n = 0.0
        self._max = 0.0
        self._slow_since = self._fast_since = None
        self.brakes = 0                      # times the brake stepped down (for the panel/log)

    def note(self, ms):
        self._sum += ms
        self._n += 1
        self._max = max(self._max, ms)
        now = self._clock()
        if ms > self.slow_ms:
            self._fast_since = None
            if self._slow_since is None:
                self._slow_since = now
            elif now - self._slow_since >= self.after and self.factor > BRAKE_MIN:
                self.factor = max(round(self.factor * BRAKE_STEP, 4), BRAKE_MIN)
                self.brakes += 1
                self._slow_since = now
        elif ms < self.fast_ms:
            self._slow_since = None
            if self._fast_since is None:
                self._fast_since = now
            elif now - self._fast_since >= self.after and self.factor < 1.0:
                self.factor = min(round(self.factor / BRAKE_STEP, 4), 1.0)
                self._fast_since = now
        else:                                 # in between: hold the current factor
            self._slow_since = self._fast_since = None
        return self.factor

    def window(self):
        """(mean ms, max ms) since the previous call (for the 10 s history points)."""
        out = (round(self._sum / self._n, 1) if self._n else 0.0, round(self._max, 1))
        self._sum = self._n = 0.0
        self._max = 0.0
        return out
