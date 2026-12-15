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
# with worker processes the per-session caps (600 probes, 300 attempts/s, 6000 connections) multiply
assert sh("suggest_sizing 8 1536 1") == "600 300 4608" and sh("suggest_sizing 8 1536 3") == "1000 320 4608"
assert sh("suggest_sizing 16 4096 4") == "2000 640 12288" and sh("suggest_sizing 16 1024 4") == "1024 640 3072"
for cores, mem, w in ((1, 512, 1), (2, 1024, 1), (4, 1024, 3), (4, 300, 2), (8, 1024, 6), (16, 4096, 8), (9, 2000, 8)):
    assert sh(f"auto_workers {cores} {mem}") == str(min(max(min(cores - 1, 8), 1), max(mem // 150, 1))), (cores, mem)
print("suggested sizing for 1/2/4/8/16 cores, several budgets and worker processes; auto workers: OK")

# largest memory budget: 60 % of the machine/container (minus the AI model), same rule as settings.max_budget (4.10)
sys.path.insert(0, ROOT)
from settings import max_budget
for total in (100, 512, 1024, 2048, 3000, 8192):
    for ai in ("n", "y"):
        assert sh(f"max_budget {total} {ai}") == str(max_budget(total, ai == "y")), (total, ai)
assert sh("max_budget 2048") == "1228" and sh("max_budget 2048 y") == "768"
print("largest memory budget (60 %) identical in bash and Python: OK")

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

# --- admin panel settings read by the installer (tools.py settings show --shell -> parse_panel), precedence
panel = re.search(r"# --- panel \(begin.*?\n(.*?)# --- panel \(end\)", src, re.S).group(1)
helpers = re.search(r"^(valid_port\(\) \{[^\n]*\})$", src, re.M).group(1) + "\n" + \
          re.search(r"^(trim\(\) \{.*?^\})", src, re.S | re.M).group(1)


def psh(lines, cmd):
    script = "set -euo pipefail\n" + helpers + "\n" + block + "\n" + panel + "\nparse_panel <<'PANEL'\n" + lines + "\nPANEL\n" + cmd
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    assert r.returncode == 0, (cmd, r.stderr)
    return r.stdout.strip()


good = "TS_WORKERS=3\nTS_HOST=127.0.0.1\nTS_WEB_PORT=8081\nTS_DHT_PORT=6882\nTS_MAX_PROBES=300\nTS_CONNECTION_SPEED=90\n" \
       "TS_CONNECTIONS_LIMIT=4000\nTS_MEM_BUDGET=768\nTS_AI_PORT=8092\nTS_AI_THREADS=2\nTS_PANEL_PASSWORD=1"
out = psh(good, 'echo "$P_HOST $P_WEB_PORT $P_DHT_PORT $P_MAX_PROBES $P_CONN_SPEED $P_CONN_LIMIT $P_MEM_BUDGET $P_AI_PORT $P_AI_THREADS $P_PASSWORD"')
assert out == "127.0.0.1 8081 6882 300 90 4000 768 8092 2 1", out
assert psh("TS_ENGINE=mixed", 'echo "[${P_ENGINE:-}]"') == "[]", "5.0: no engine question"
assert psh("TS_PURGE_DEAD_DAYS=90", 'echo "$P_PURGE_DAYS"') == "90" and psh("TS_PURGE_DEAD_DAYS=0", 'echo "$P_PURGE_DAYS"') == "0"
assert psh("TS_PURGE_DEAD_DAYS=7\nTS_PURGE_DEAD_DAYS=x", 'echo "[$P_PURGE_DAYS]"') == "[]"
assert psh(good, 'echo "$P_WORKERS"') == "3" and psh("TS_WORKERS=17\nTS_WORKERS=x", 'echo "[$P_WORKERS]"') == "[]"
assert "WEB_PORT=8081" in psh(good, 'echo "$P_LIST"') and "PANEL_PASSWORD" not in psh(good, 'echo "$P_LIST"')
bad = "TS_HOST=$(touch /tmp/x)\nTS_WEB_PORT=70000\nTS_MAX_PROBES=0\nTS_MEM_BUDGET=0\nTS_CONNECTION_SPEED=9a\nTS_EVIL=1\n" \
      "TS_AI_THREADS=999\nTS_PANEL_PASSWORD=yes\nnot a line\nTS_DHT_PORT=6883\r"
out = psh(bad, 'echo "[$P_HOST][$P_WEB_PORT][$P_MAX_PROBES][$P_MEM_BUDGET][$P_CONN_SPEED][$P_AI_THREADS][$P_PASSWORD][$P_DHT_PORT]"')
assert out == "[][][][][][][0][6883]", out          # invalid values ignored, CR stripped, nothing executed
assert psh("", 'echo "[$P_LIST]"') == "[]"
# precedence for a default: TS_* > panel > installed unit > suggested (same expansion as in install.sh)
expr = 'DEF=${TS_MAX_PROBES:-${P_MAX_PROBES:-$UNIT}}; echo "${DEF:-$SUG}"'
assert psh(good, "TS_MAX_PROBES=999 UNIT=200 SUG=150; " + expr) == "999"
assert psh(good, "TS_MAX_PROBES= UNIT=200 SUG=150; " + expr) == "300"
assert psh("", "TS_MAX_PROBES= UNIT=200 SUG=150; " + expr) == "200"
assert psh("", "TS_MAX_PROBES= UNIT= SUG=150; " + expr) == "150"
for var in ("TS_HOST:-${P_HOST", "TS_WEB_PORT:-${P_WEB_PORT", "TS_DHT_PORT:-${P_DHT_PORT", "TS_MAX_PROBES:-${P_MAX_PROBES",
            "TS_CONNECTION_SPEED:-${P_CONN_SPEED", "TS_CONNECTIONS_LIMIT:-${P_CONN_LIMIT", "TS_MEM_BUDGET:-${P_MEM_BUDGET",
            "TS_AI_PORT:-${P_AI_PORT", "TS_AI_THREADS:-${P_AI_THREADS", "TS_WORKERS:-${P_WORKERS",
            "TS_PURGE_DEAD_DAYS:-${P_PURGE_DAYS"):
    assert "${" + var in src, var + " not used as a default in install.sh"

# the real tools.py output feeds parse_panel
sys.path.insert(0, ROOT)
import settings as SET
d = tempfile.mkdtemp()
SET.save(d, {"max_probes": 320, "web_port": 8085, "host": "::", "mem_budget": 0, "probe_timeout": 120, "autotune": True})
SET.set_password(d, "a-long-password")
shell = subprocess.run([sys.executable, "-B", os.path.join(ROOT, "tools.py"), "settings", "show", "--shell", "--data", d],
                       capture_output=True, text=True, check=True).stdout
out = psh(shell.strip(), 'echo "$P_MAX_PROBES $P_WEB_PORT $P_HOST [$P_MEM_BUDGET] $P_PASSWORD"')
assert out == "320 8085 :: [] 1", (shell, out)
# every installer variable has a panel setting
envs = {s["env"] for s in SET.SPEC.values() if s["env"]}
for env in ("TS_HOST", "TS_WEB_PORT", "TS_DHT_PORT", "TS_MAX_PROBES", "TS_CONNECTION_SPEED", "TS_CONNECTIONS_LIMIT",
            "TS_MEM_BUDGET", "TS_AI_PORT", "TS_AI_THREADS", "TS_WORKERS", "TS_PURGE_DEAD_DAYS"):
    assert env in envs, env + " missing from settings.SPEC"
print("admin panel settings in the installer (parse, validation, precedence, tools.py output): OK")
assert "TS_ENGINE" not in open(os.path.join(ROOT, "install.sh")).read() and "libtorrent" not in open(os.path.join(ROOT, "install.sh")).read()
print("5.0: no engine question, no libtorrent in the installer: OK")
print("ALL OK (install sizing)")
