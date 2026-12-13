"""Installer sizing (install.sh: detect_cores, suggest_sizing, in_range), run in bash. Run: python tests/test_install_sizing.py"""
import os, re, shutil, subprocess, sys, tempfile
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
src = open(os.path.join(ROOT, "install.sh")).read()
block = re.search(r"# --- sizing \(begin.*?\n(.*?)# --- sizing \(end\)", src, re.S).group(1)
if not shutil.which("bash"):
    print("bash not available: skipped"); sys.exit(0)


def sh(cmd):
    r = subprocess.run(["bash", "-c", "set -euo pipefail\n" + block + "\n" + cmd], capture_output=True, text=True)
    assert r.returncode == 0, (cmd, r.stderr)
    return r.stdout.strip()


# suggestions: probes 125×cores (150-600, ≤ budget MB), attempts 40×cores (30-300), connections 3×budget (3000-6000)
assert sh("suggest_sizing 1 512") == "150 40 3000"
assert sh("suggest_sizing 2 614") == "250 80 3000"
assert sh("suggest_sizing 8 614") == "600 300 3000"
assert sh("suggest_sizing 8 1536") == "600 300 4608"
assert sh("suggest_sizing 16 4096") == "600 300 6000"
assert sh("suggest_sizing 4 256") == "256 160 3000", "probes capped by a small memory budget"
assert sh("suggest_sizing 4 128") == "150 160 3000", "…but never below 150"
print("suggested sizing for 1/2/4/8/16 cores and several budgets: OK")

# cores: nproc limited by the cgroup quota (v2 cpu.max, v1 cfs), never below 1
n = int(subprocess.run(["nproc"], capture_output=True, text=True).stdout.strip() or 1)
def cg(files):
    d = tempfile.mkdtemp()
    for rel, txt in files.items():
        p = os.path.join(d, rel); os.makedirs(os.path.dirname(p), exist_ok=True); open(p, "w").write(txt)
    return d
assert sh(f"detect_cores {cg({})}") == str(n)
assert sh(f"detect_cores {cg({'cpu.max': 'max 100000'})}") == str(n)
assert sh(f"detect_cores {cg({'cpu.max': '100000 100000'})}") == "1"
assert sh(f"detect_cores {cg({'cpu.max': '50000 100000'})}") == "1", "half a core -> 1"
assert sh(f"detect_cores {cg({'cpu.max': '800000 100000'})}") == str(min(8, n))
assert sh(f"detect_cores {cg({'cpu/cpu.cfs_quota_us': '100000', 'cpu/cpu.cfs_period_us': '100000'})}") == "1"
assert sh(f"detect_cores {cg({'cpu/cpu.cfs_quota_us': '-1', 'cpu/cpu.cfs_period_us': '100000'})}") == str(n)
assert sh(f"detect_cores {cg({'cpu.max': 'garbage'})}") == str(n)
print("cores from nproc and the cgroup quota: OK")

# validation of the answers
for v, ok in (("250", True), ("1", True), ("5000", True), ("0", False), ("5001", False), ("", False), ("2a", False),
              ("-3", False), (" 9", False)):
    assert (sh(f"in_range '{v}' 1 5000 && echo y || echo n") == "y") == ok, v
print("answer validation: OK")
print("ALL OK (install sizing)")
