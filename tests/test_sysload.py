"""Offline tests of sysload.py (CPU meter, cgroup quota, loop brake). Run: python tests/test_sysload.py"""
import os, sys, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import sysload as L


def cg(files):
    d = tempfile.mkdtemp()
    for rel, txt in files.items():
        p = os.path.join(d, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write(txt)
    return d


# --- cgroup quota: v2 cpu.max, v1 cfs files, none
assert L.cgroup_quota(cg({"cpu.max": "200000 100000\n"})) == 2.0
assert L.cgroup_quota(cg({"cpu.max": "max 100000\n"})) is None
assert L.cgroup_quota(cg({"cpu/cpu.cfs_quota_us": "150000", "cpu/cpu.cfs_period_us": "100000"})) == 1.5
assert L.cgroup_quota(cg({"cpu.cfs_quota_us": "-1", "cpu.cfs_period_us": "100000"})) is None
assert L.cgroup_quota(cg({})) is None
assert L.cgroup_quota(cg({"cpu.max": "garbage"})) is None
n_aff = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count()
assert L.available_cores(cg({"cpu.max": "50000 100000"})) == min(0.5, n_aff)
assert L.available_cores(cg({})) == n_aff
print("available cores (affinity + cgroup v1/v2 quota): OK")

# --- CPU meter: % of one core and of the available cores, from injected clocks
t, cpu = [100.0], [10.0]
m = L.CpuMeter(cpu_s=lambda: cpu[0], clock=lambda: t[0], cores=2)
assert m.sample() is None, "the first sample only sets the baseline"
t[0] += 10; cpu[0] += 15                                 # 15 CPU-seconds in 10 s = 150 % of one core = 75 % of 2
assert m.sample() == (150.0, 75.0)
t[0] += 10; cpu[0] += 40                                 # more than the cores allow (quota measured wrong): capped at 100 %
assert m.sample() == (400.0, 100.0)
assert m.sample() is None, "no time elapsed: nothing to say"
real = L.CpuMeter()
real.sample(); sum(i * i for i in range(200000)); r = real.sample()
assert r is not None and r[0] >= 0 and real.cores >= 0.1
print("CPU meter: OK")

# --- loop brake: slow for 1 min -> ×0.75 (min 0.25), fast for 1 min -> back up; in between holds
clk = [0.0]
b = L.LoopBrake(clock=lambda: clk[0])
def run(ms, secs):
    for _ in range(int(secs)):
        b.note(ms); clk[0] += 1
run(800, 30); assert b.factor == 1.0, "30 s slow is not enough"
run(300, 5); run(800, 40); assert b.factor == 1.0, "an in-between iteration restarts the count"
run(800, 61); assert b.factor == 0.75 and b.brakes == 1
run(800, 61 * 6); assert b.factor == L.BRAKE_MIN, b.factor
run(50, 61); assert b.factor == round(0.25 / 0.75, 4)
b.window()
run(50, 61 * 6); assert b.factor == 1.0
mean, mx = b.window(); assert mx == 50 and mean == 50
assert b.window() == (0.0, 0.0), "the window restarts after each read"
print("loop brake: OK")
print("ALL OK (sysload)")
