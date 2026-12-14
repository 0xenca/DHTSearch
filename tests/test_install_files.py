"""Installer: list of required files (pre-check before any change) and the roll-back on a failed update, run in bash.
Run: python tests/test_install_files.py"""
import glob, os, re, shutil, subprocess, sys, tempfile
ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
src = open(os.path.join(ROOT, "install.sh")).read()
block = re.search(r"# --- files \(begin.*?\n(.*?)# --- files \(end\)", src, re.S).group(1)
if not shutil.which("bash"):
    print("bash not available: skipped"); sys.exit(0)


def sh(script, cwd=None):
    r = subprocess.run(["bash", "-c", "set -euo pipefail\n" + script], capture_output=True, text=True, cwd=cwd)
    return r.returncode, r.stdout.strip(), r.stderr.strip()


# the list is exactly what the service runs: every top-level module, the pyengine package, the web files
listed = set(sh(block + '\nprintf "%s\\n" "${REQUIRED_FILES[@]}"')[1].split())
actual = {"requirements.txt"}
for pat in ("*.py", "pyengine/*.py", "static/*"):
    actual |= {os.path.relpath(p, ROOT) for p in glob.glob(os.path.join(ROOT, pat)) if os.path.isfile(p)}
assert listed == actual, ("add to / remove from REQUIRED_FILES in install.sh",
                          sorted(actual - listed), sorted(listed - actual))
rc, out, _ = sh(block + f'\nmissing_files "{ROOT}"')
assert rc == 0 and out == "", out
print(f"REQUIRED_FILES matches the repository ({len(listed)} files): OK")

# an incomplete copy (no pyengine/, one page missing) is reported file by file
tmp = tempfile.mkdtemp()
try:
    copy = os.path.join(tmp, "deploy")
    shutil.copytree(ROOT, copy, ignore=shutil.ignore_patterns(".git", "__pycache__", "data*", "tests"))
    shutil.rmtree(os.path.join(copy, "pyengine"))
    os.remove(os.path.join(copy, "static", "torrent.html"))
    rc, out, _ = sh(block + f'\nmissing_files "{copy}"')
    miss = out.split()
    assert rc == 0 and "static/torrent.html" in miss and "pyengine/engine.py" in miss, miss
    assert len(miss) == len(glob.glob(os.path.join(ROOT, "pyengine", "*.py"))) + 1, miss
    print("incomplete copy detected (missing pyengine/ and a page): OK")

    # roll-back: on_exit by STAGE, with systemctl stubbed
    on_exit = re.search(r"^(on_exit\(\) \{.*?^\})", src, re.S | re.M).group(1)
    rsync_ex = re.search(r"^(RSYNC_EX=\(.*?\))$", src, re.S | re.M).group(1)
    has_rsync = bool(shutil.which("rsync"))

    def run(stage, was_active=1):
        d = os.path.join(tmp, "opt"); prev = d + ".prev"; log = os.path.join(tmp, "systemctl.log")
        for p in (d, prev):
            shutil.rmtree(p, ignore_errors=True)
        os.makedirs(os.path.join(d, "data")); os.makedirs(prev)
        open(os.path.join(d, "app.py"), "w").write("new\n"); open(os.path.join(d, "only_new.py"), "w").write("x\n")
        open(os.path.join(d, "data", "state.bin"), "w").write("data\n")
        open(os.path.join(prev, "app.py"), "w").write("old\n")
        if os.path.exists(log):
            os.remove(log)
        script = f"""
ok() {{ echo "ok $*"; }}; warn() {{ echo "warn $*"; }}
systemctl() {{ echo "$*" >> "{log}"; }}
SERVICE=torrent-search; VERSION=9.9.9; OLD_VERSION=9.9.8; WAS_ACTIVE={was_active}
DIR="{d}"; PREV="{prev}"; KEEP=(); STAGE={stage}
{rsync_ex}
{on_exit}
trap on_exit EXIT
exit 3
"""
        rc, out, err = sh(script)
        calls = open(log).read().split("\n") if os.path.exists(log) else []
        return rc, out, open(os.path.join(d, "app.py")).read().strip(), os.path.exists(os.path.join(d, "only_new.py")), \
            os.path.exists(os.path.join(d, "data", "state.bin")), os.path.exists(prev), [c for c in calls if c]

    rc, out, app, extra, data, prev_left, calls = run("done")
    assert rc == 3 and app == "new" and calls == [] and prev_left, (rc, out, calls)
    rc, out, app, extra, data, prev_left, calls = run("converting")
    assert rc == 3 and app == "new" and calls == [], "a failed conversion leaves the service stopped"
    rc, out, app, extra, data, prev_left, calls = run("stopped")
    assert rc == 3 and app == "new" and calls == ["start torrent-search"], calls
    rc, out, app, extra, data, prev_left, calls = run("converted")
    assert rc == 3 and app == "new" and calls == ["start torrent-search"] and "already converted" in out, out
    rc, out, app, extra, data, prev_left, calls = run("stopped", was_active=0)
    assert calls == [], "a service that was not running is not started"
    if has_rsync:
        rc, out, app, extra, data, prev_left, calls = run("copied")
        assert rc == 3 and app == "old" and not extra and data and not prev_left, (out, app, extra, data, prev_left)
        assert calls == ["start torrent-search"], calls
        print("roll-back by stage (restore the previous code, keep the data, start the service again): OK")
    else:
        print("roll-back by stage: OK (rsync not available: code restore not checked)")
finally:
    shutil.rmtree(tmp, ignore_errors=True)
