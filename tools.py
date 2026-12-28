"""
Maintenance tools for the data directory (stop the service first for anything that writes).

  python tools.py info       [--data DIR]                 what is on disk and how big (read only)
  python tools.py upgrade    [--data DIR]                 converts the data to the running version (install.sh runs it with
                                                          the service stopped); idempotent: a second run changes nothing
  python tools.py export-v3  [--data DIR] [--apply]       ROLL BACK to 3.x: writes torrents.jsonl (3.x format) and moves the
                                                          4.x files to DIR/v4-moved-<date>/ (nothing is deleted)
  python tools.py export-v3 --legacy-categories --apply   the same for 2.x (Spanish category names)
  python tools.py compact    [--data DIR] [--keep]         rewrites the data without the deleted torrents (dead ones purged
                                                          after purge_dead_days, admin deletions…): their disk comes back;
                                                          the search index is rebuilt at the next start. --keep: the old
                                                          files stay in DIR/.precompact/
  python tools.py settings show [--shell] [--data DIR]    settings saved in the admin panel (data/settings.json);
                                                          --shell: TS_*=value lines for install.sh (validated)
  python tools.py settings set KEY=VALUE… [--data DIR]    writes settings (install.sh, with the final answers)
  python tools.py settings reset KEY… [--data DIR]        forgets panel values (install.sh: the unit now carries them)
  python tools.py settings clear-password [--data DIR]    forgets the admin password changed in the panel

Starting 4.x again on the rolled-back directory converts torrents.jsonl again (whatever 3.x indexed meanwhile is kept).
"""
import argparse
import json
import os
import shutil
import sys
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

V4_FILES = ("meta.log", "names.dat", "state.bin", "state.bin.prev", "health.bin", "health.strings", "hashes.jsonl", "hidden.bin", "hidden.json", "index")


def holders_of(paths):
    """PIDs of other processes that have any of these files open (Linux /proc). Best effort."""
    targets = {os.path.realpath(p) for p in paths if os.path.exists(p)}
    pids = set()
    if not targets or not os.path.isdir("/proc"):
        return pids
    for pid in os.listdir("/proc"):
        if not pid.isdigit() or int(pid) == os.getpid():
            continue
        fd_dir = f"/proc/{pid}/fd"
        try:
            for fd in os.listdir(fd_dir):
                try:
                    if os.readlink(os.path.join(fd_dir, fd)) in targets:
                        pids.add(int(pid))
                        break
                except OSError:
                    pass
        except OSError:                       # other users' processes when not root
            pass
    return pids


def data_in_use(dst):
    return holders_of([os.path.join(dst, n) for n in ("meta.log", "names.dat", "torrents.jsonl", "peers.jsonl", "hashes.jsonl")])


def refuse_if_running(dst):
    pids = data_in_use(dst)
    if pids:
        raise SystemExit(f"{dst} is in use by PID {', '.join(map(str, sorted(pids)))}: stop the service first "
                         f"(systemctl stop torrent-search).")


def v4_paths(dst):
    import glob
    out = [os.path.join(dst, n) for n in V4_FILES if os.path.exists(os.path.join(dst, n))]
    return out + sorted(glob.glob(os.path.join(dst, "health-*.wal")))


def du(path):
    if os.path.isfile(path):
        return os.path.getsize(path)
    total = 0
    for base, _, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(base, f))
            except OSError:
                pass
    return total


def info(dst):
    out = {"dir": dst, "format": "4.x" if os.path.exists(os.path.join(dst, "meta.log")) else
           "3.x" if os.path.exists(os.path.join(dst, "torrents.jsonl")) else "2.x" if os.path.exists(os.path.join(dst, "torrents.json"))
           else "empty", "files_mb": {}}
    for name in sorted(os.listdir(dst)) if os.path.isdir(dst) else ():
        out["files_mb"][name] = round(du(os.path.join(dst, name)) / 1e6, 1)
    sp = os.path.join(dst, "state.bin")
    if os.path.exists(sp):
        with open(sp, "rb") as f:
            f.read(10)
            hl = int.from_bytes(f.read(8), "little")
            hdr = json.loads(f.read(hl))
        out["checkpoint"] = {"documents": hdr["n"], "live": int((hdr.get("index") or [0, 0, hdr["n"]])[2]), "saved_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(hdr.get("saved_at", 0)))}
    if os.path.isdir(os.path.join(dst, "graves")):
        from graves import Graves
        g = Graves(dst)
        try:
            out["tombstones"] = {"count": g.count(), "segments": len(g.segs), "mb": round(g.disk_bytes() / 1e6, 1)}
        finally:
            g.close()
    return out


def export_v3(dst, apply, legacy_categories=False):
    """Rollback: 3.x journal from the 4.x data, then the 4.x files are moved aside (so a later 4.x start converts the
    3.x journal again instead of ignoring it)."""
    if not os.path.exists(os.path.join(dst, "meta.log")):
        raise SystemExit(f"{dst} has no 4.x data (meta.log)")
    rep = {"dir": dst, "applied": apply, "legacy_categories": legacy_categories, "move": [os.path.basename(p) for p in v4_paths(dst)]}
    jl = os.path.join(dst, "torrents.jsonl")
    if os.path.exists(jl):
        rep["existing_torrents_jsonl"] = "renamed to torrents.jsonl.before-export"
    if not apply:
        return rep
    from store import BLOCKLIST_HEADER, LEGACY_BLOCKLIST_HEADER, Store
    if os.path.exists(jl):
        os.replace(jl, jl + ".before-export")
    v3 = jl + ".v3"                                         # left by the 3.x -> 4.x conversion: not needed any more
    if os.path.exists(v3):
        os.replace(v3, v3 + ".old")
    st = Store(dst, index_background=False, indexing=False)
    try:
        rep["torrents"] = st.export_v3(jl, legacy_categories=legacy_categories)
    finally:
        st.close()                                          # hashes.json is written complete (pending ones too)
    bdir = os.path.join(dst, "v4-moved-" + time.strftime("%Y%m%d-%H%M%S"))
    os.makedirs(bdir)
    for p in v4_paths(dst):
        shutil.move(p, os.path.join(bdir, os.path.basename(p)))
    rep["moved_to"] = bdir
    bl = os.path.join(dst, "blocklist.txt")
    if legacy_categories and os.path.exists(bl):
        txt = open(bl, encoding="utf-8").read()
        if BLOCKLIST_HEADER in txt:
            with open(bl + ".tmp", "w", encoding="utf-8") as f:
                f.write(txt.replace(BLOCKLIST_HEADER, LEGACY_BLOCKLIST_HEADER))
            os.replace(bl + ".tmp", bl)
    match_owner([jl, bl, bdir], dst)
    return rep


def upgrade(dst, quiet=False):
    """Brings a data directory up to this version, offline (service stopped). Everything is idempotent:
      · <= 3.x journal -> 4.x files (as on the first start)
      · 5.2: data/graves/ (tombstones of purged dead torrents) created
      · 5.0: libtorrent's DHT state files (dht_state.bin, dht_state-<i>.bin) removed: the engine keeps dht_own[-<i>].bin
      · 4.12: last sign of life of every torrent (alive_at, for the dead-torrent purge; header alive_backfill = 1)
      · 4.5: confirmed seeders/peers of every torrent from its latest breakdown in health.bin (state.bin header gets
        conf_backfill = 1); uptime runs of the last 30 days rebuilt from the 5-min history; history_h1.jsonl removed."""
    rep = {"dir": dst, "format_before": info(dst)["format"] if os.path.isdir(dst) else "empty"}
    if rep["format_before"] == "empty":
        rep["result"] = "nothing to convert (no data yet)"
        return rep
    rep["h1_history_removed"] = os.path.exists(os.path.join(dst, "history_h1.jsonl"))
    old_lt = [n for n in os.listdir(dst) if n == "dht_state.bin" or (n.startswith("dht_state-") and n.endswith(".bin"))]
    for n in old_lt:
        os.remove(os.path.join(dst, n))
    rep["libtorrent_state_removed"] = len(old_lt)
    gdir = os.path.join(dst, "graves")
    rep["graves_dir_created"] = not os.path.isdir(gdir)
    os.makedirs(gdir, exist_ok=True)
    from store import Store
    t0 = time.time()
    st = Store(dst, index_background=False, indexing=False, session=False)
    try:
        rep["torrents"] = len(st.torrents)
        rep["loaded"] = st.load_info.get("how")
        rep["confirmed_already_filled"] = bool(st.conf_backfilled)
        last = [0.0]

        def progress(done, total, filled):
            if not quiet and (time.time() - last[0] >= 2 or done >= total):
                last[0] = time.time()
                print(f"  confirmed figures: {done:,}/{total:,} torrents read, {filled:,} filled", file=sys.stderr, flush=True)
        rep["confirmed_filled"] = st.backfill_confirmed(progress=progress)

        def progress2(done, total, filled):
            if not quiet and (time.time() - last[0] >= 2 or done >= total):
                last[0] = time.time()
                print(f"  last sign of life: {done:,}/{total:,} torrents read, {filled:,} updated", file=sys.stderr, flush=True)
        rep["alive_filled"] = st.backfill_alive(progress=progress2)
        up = st.stats.uptime_30d()
        rep["uptime_runs"] = len(st.stats.life["runs"])
        rep["availability_30d"] = up["availability_30d"]
        rep["outages_30d"] = up["outages_30d"]
    finally:
        st.close()                                          # checkpoint (with conf_backfill) + stats.json (runs)
    match_owner([os.path.join(dst, n) for n in os.listdir(dst)], dst)
    rep["seconds"] = round(time.time() - t0, 1)
    rep["result"] = "ok"
    return rep


def match_owner(paths, ref_dir):
    """Run as root, new files would belong to root and the service (its own user) could not rewrite them."""
    if not hasattr(os, "geteuid") or os.geteuid() != 0:
        return
    st = os.stat(ref_dir)
    for p in paths:
        if not os.path.exists(p):
            continue
        for base, dirs, files in os.walk(p) if os.path.isdir(p) else [(os.path.dirname(p), [], [os.path.basename(p)])]:
            for x in [base] * os.path.isdir(p) + [os.path.join(base, n) for n in dirs + files]:
                try:
                    os.chown(x, st.st_uid, st.st_gid)
                except OSError:
                    pass


def settings_cmd(dst, args, shell=False):
    import settings as SET
    sub = args[0] if args else "show"
    if sub == "show":
        vals = SET.load(dst) if os.path.isdir(dst) else {}
        has_pw = bool(SET.read_password_hash(dst)) if os.path.isdir(dst) else False
        if shell:
            for line in SET.shell_lines(vals):
                print(line)
            if has_pw:
                print("TS_PANEL_PASSWORD=1")
        else:
            print(json.dumps({"values": vals, "panel_password": has_pw}, indent=2))
        return vals
    if sub == "set":
        vals = SET.load(dst)
        for kv in args[1:]:
            k, sep, v = kv.partition("=")
            if not sep:
                raise SystemExit(f"settings set: KEY=VALUE expected, got {kv!r}")
            try:
                vals[k] = SET.validate(k, v)
            except SET.SettingError as e:
                raise SystemExit(f"settings set: {e}")
        try:
            SET.check_consistency(vals)
        except SET.SettingError as e:
            raise SystemExit(f"settings set: {e}")
        SET.save(dst, vals)
        match_owner([os.path.join(dst, SET.FILE)], dst)
        print(json.dumps({"values": vals}, indent=2))
        return vals
    if sub == "reset":
        vals = SET.load(dst)
        for k in args[1:]:
            if k not in SET.SPEC:
                raise SystemExit(f"settings reset: unknown setting {k!r}")
            vals.pop(k, None)
        SET.save(dst, vals)
        match_owner([os.path.join(dst, SET.FILE)], dst)
        print(json.dumps({"values": vals}, indent=2))
        return vals
    if sub == "clear-password":
        print("panel password removed" if SET.clear_password(dst) else "no panel password")
        return {}
    raise SystemExit(f"settings: unknown subcommand {sub!r} (show | set | reset | clear-password)")


def main(argv=None):
    ap = argparse.ArgumentParser(description="DHT Search data tools", formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog=__doc__)
    ap.add_argument("command", choices=["info", "export-v3", "upgrade", "settings", "compact"])
    ap.add_argument("args", nargs="*", help="settings: show | set KEY=VALUE… | reset KEY… | clear-password")
    ap.add_argument("--shell", action="store_true", help="settings show: TS_*=value lines")
    ap.add_argument("--data", default=os.path.join(ROOT, "data"))
    ap.add_argument("--apply", action="store_true", help="write (without it: dry run)")
    ap.add_argument("--legacy-categories", action="store_true", help="Spanish category names (for 2.x)")
    ap.add_argument("--force", action="store_true", help="skip the 'service is running' check")
    ap.add_argument("--keep", action="store_true", help="compact: keep the previous files in DIR/.precompact/")
    a = ap.parse_args(argv)
    dst = os.path.abspath(a.data)
    if a.command == "settings":
        return settings_cmd(dst, a.args, a.shell)
    if a.command == "info":
        rep = info(dst)
    elif a.command == "upgrade":
        if not a.force:
            refuse_if_running(dst)
        rep = upgrade(dst)
    elif a.command == "compact":
        if not a.force:
            refuse_if_running(dst)
        import compact
        rep = compact.compact(dst, keep=a.keep, progress=lambda m: print("  " + m, file=sys.stderr, flush=True))
        match_owner([os.path.join(dst, n) for n in os.listdir(dst)], dst)
    else:
        if a.apply and not a.force:
            refuse_if_running(dst)
        rep = export_v3(dst, a.apply, a.legacy_categories)
        if not a.apply:
            print("DRY RUN: nothing was written. Stop the service and run again with --apply.")
    print(json.dumps(rep, indent=2, ensure_ascii=False))
    return rep


if __name__ == "__main__":
    main()
