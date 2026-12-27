"""
Compaction of the data directory (4.12): rewrites the per-torrent files WITHOUT the deleted torrents (dead torrents
purged by store.purge_dead, admin deletions, blocklist purges, torrents written again), so their disk comes back.

  meta.log      only the latest record of every live torrent (copied byte for byte, no re-encoding)
  names.dat     their names
  state.bin     every column of the live torrents (documents renumbered 0..n-1 in the same order)
  health.bin    their 1 KiB slots (history + latest breakdown); health.strings is copied (the ids stay valid)
  index/        not copied: the service rebuilds it in the background at the next start (search fills up meanwhile)
  hidden.bin    what the hide rules match, with the new document numbers (rulescan.py)

Everything else (hashes, peers, stats, settings, secrets…) is keyed by infohash or not per torrent: kept as it is.

Safe by construction: the new files are written to DATA/.compact/, the old ones are moved to DATA/.precompact/, the
result is opened and checked, and only then is .precompact deleted (kept with keep=True); any failure puts the old files
back. Needs free disk for the live part of those files. Offline only (the service stopped):
  · python tools.py compact --data DIR      (install.sh offers it)
  · Admin → Overview → "Compact": writes DATA/compact.request and restarts; app.main runs it before opening the data.
  · 5.2, automatic (settings compact_auto_pct / compact_hour, under systemd): app._flusher asks auto_due() every ~10 min;
    when the deleted share reaches the threshold, at the configured local hour, ≥ AUTO_GAP 7 days after the last attempt
    (compact.last.json `at`, failures and "nothing to compact" included) and with enough free disk, it requests a
    compaction and restarts the service like the admin button.
"""
import json
import logging
import os
import shutil
import threading
import time

import numpy as np

log = logging.getLogger("compact")

REQUEST = "compact.request"
LAST = "compact.last.json"
WORK, OLD = ".compact", ".precompact"
REPLACED = ("meta.log", "names.dat", "state.bin", "health.bin", "health.strings", "hidden.bin")
MOVED_ONLY = ("state.bin.prev", "hidden.json", "index")          # moved aside, not rewritten
SLOTS_PER_READ = 1024                                              # health.bin read 1 MiB at a time
SPARE = 64 << 20
AUTO_GAP = 7 * 86400                                               # automatic: at most one attempt a week


def request(data_dir, by="admin"):
    """The admin panel's "Compact" (or the automatic one, by="auto"): done at the next start (app.main ->
    run_if_requested)."""
    with open(os.path.join(data_dir, REQUEST), "w") as f:
        json.dump({"at": int(time.time()), "by": by}, f)


def _requested_by(data_dir):
    try:
        with open(os.path.join(data_dir, REQUEST), encoding="utf-8") as f:
            v = json.load(f)
        return v.get("by", "admin") if isinstance(v, dict) else "admin"      # ≤ 5.1 wrote a bare timestamp
    except (OSError, ValueError):
        return "admin"


def requested(data_dir):
    return os.path.exists(os.path.join(data_dir, REQUEST))


def last_report(data_dir):
    try:
        with open(os.path.join(data_dir, LAST), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def space_needed(data_dir, live, documents):
    """Free disk a compaction needs: the live share of the rewritten files + SPARE."""
    return int(sum(_size(os.path.join(data_dir, x)) for x in REPLACED) * (live / max(documents, 1))) + SPARE


def auto_due(data_dir, est, pct, hour, now=None, free=None):
    """(True, why) when the automatic compaction should be requested now, else (False, why). est = Store.compact_estimate()."""
    now = time.time() if now is None else now
    n, deleted = int(est.get("documents") or 0), int(est.get("deleted") or 0)
    if not pct or pct <= 0:
        return False, "off"
    if requested(data_dir):
        return False, "already requested"
    if not n or deleted * 100 < pct * n:
        return False, f"{deleted:,} of {n:,} deleted: below {pct} %"
    if time.localtime(now).tm_hour != int(hour):
        return False, f"waiting for {int(hour):02d}:00"
    last = int((last_report(data_dir) or {}).get("at") or 0)
    if now - last < AUTO_GAP:
        return False, "less than 7 days since the last attempt"
    need = space_needed(data_dir, n - deleted, n)
    free = shutil.disk_usage(data_dir).free if free is None else free
    if free < need:
        return False, f"not enough free disk ({need >> 20} MB needed)"
    return True, f"{deleted:,} of {n:,} torrents deleted (≥ {pct} %)"


def next_window(data_dir, est, pct, hour, now=None):
    """Epoch from which an automatic compaction may start (for the admin panel), or None (off, or below the threshold)."""
    now = time.time() if now is None else now
    n, deleted = int(est.get("documents") or 0), int(est.get("deleted") or 0)
    if not pct or pct <= 0 or not n or deleted * 100 < pct * n:
        return None
    t = max(now, int((last_report(data_dir) or {}).get("at") or 0) + AUTO_GAP)
    for day in range(3):                                  # today's window if it has not passed, else the next day's
        lt = time.localtime(t + day * 86400)
        start = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, int(hour), 0, 0, 0, 0, -1))
        if t < start + 3600:
            return int(max(start, t))
    return None


def run_if_requested(data_dir):
    """At the service start, before the Store opens: runs a requested compaction. Never raises (the service must start
    with whatever data is there); the request is removed either way, the outcome goes to compact.last.json."""
    if not requested(data_dir):
        return None
    by = _requested_by(data_dir)
    try:
        os.remove(os.path.join(data_dir, REQUEST))
    except OSError:
        pass
    log.info("compaction requested (%s): starting (the web answers when it is done)",
             "automatic" if by == "auto" else "admin panel")
    try:
        rep = compact(data_dir)
    except Exception as e:                                  # the data is back as it was (see compact)
        log.exception("compaction failed")
        rep = {"result": "failed", "error": type(e).__name__, "at": int(time.time())}
    rep["by"] = by
    _save_last(data_dir, rep)
    return rep


def _save_last(data_dir, rep):
    try:
        with open(os.path.join(data_dir, LAST), "w", encoding="utf-8") as f:
            json.dump(rep, f)
    except OSError:
        pass


def _size(p):
    if os.path.isdir(p):
        return sum(_size(os.path.join(p, x)) for x in os.listdir(p))
    try:
        return os.stat(p).st_blocks * 512
    except OSError:
        return 0


def _wal_files(d):
    return [x for x in os.listdir(d) if x.startswith("health-") and x.endswith(".wal")]


def _restore(data_dir):
    """Puts back what was moved to .precompact (a crash in the middle of a swap included)."""
    old = os.path.join(data_dir, OLD)
    if not os.path.isdir(old):
        return False
    for name in os.listdir(old):
        dst = os.path.join(data_dir, name)
        if os.path.isdir(dst) and not os.path.islink(dst):
            shutil.rmtree(dst)
        elif os.path.exists(dst):
            os.remove(dst)
        os.replace(os.path.join(old, name), dst)
    os.rmdir(old)
    return True


def compact(data_dir, keep=False, progress=None):
    """Rewrites the data without the deleted torrents (see the module). Returns a report; raises on failure after
    putting the old files back."""
    from colstore import COLUMNS, CHUNK, Columns, Names
    from metalog import MetaLog
    from slots import SLOT
    from store import Store

    t0 = time.time()
    say = progress or (lambda msg: log.info("compaction: %s", msg))
    if os.path.isdir(os.path.join(data_dir, OLD)):          # an earlier run died in the middle of the swap
        say("restoring the files of an interrupted compaction")
        _restore(data_dir)
    shutil.rmtree(os.path.join(data_dir, WORK), ignore_errors=True)
    if not os.path.exists(os.path.join(data_dir, "meta.log")):
        return {"result": "nothing to compact (no data)"}

    st = Store(data_dir, index_background=False, indexing=False, session=False)
    try:
        st.checkpoint(remap=False)                          # the WAL is applied: the columns hold everything
        C, n_old = st.cols.c, st.cols.n
        live = st.cols.live()
        m = len(live)
        rep = {"documents_before": n_old, "live": m, "deleted": n_old - m,
               "bytes_before": sum(_size(os.path.join(data_dir, x)) for x in REPLACED + ("index",))}
        if m == n_old:
            st.close()
            st = None
            rep.update(result="nothing to compact (no deleted torrents)", at=int(time.time()))
            _save_last(data_dir, rep)
            return rep
        need = space_needed(data_dir, m, n_old)
        free = shutil.disk_usage(data_dir).free
        if free < need:
            raise OSError(f"not enough free disk: {need >> 20} MB needed, {free >> 20} MB free")
        work = os.path.join(data_dir, WORK)
        os.makedirs(work)

        # ---- meta.log: one sequential pass, the record of each live document copied as it is
        offs = C["on"][live].astype(np.int64)
        if len(offs) > 1 and not (np.diff(offs) > 0).all():           # (documents are appended in log order)
            raise ValueError("meta.log offsets out of order")
        new_on = np.zeros(m, np.int64)
        nm = MetaLog(os.path.join(work, "meta.log"))
        i = 0
        for off, raw in st.meta.iterate(decode=False):
            if i < m and off == offs[i]:
                new_on[i] = nm.append_raw(raw)
                i += 1
                if i % 200_000 == 0:
                    say(f"metadata {i:,}/{m:,}")
        if i != m:
            raise ValueError(f"meta.log: {m - i} live records not found")
        nm.close()

        # ---- names.dat
        nn = Names(os.path.join(work, "names.dat"))
        name_off = np.zeros(m, np.uint64)
        name_len = np.zeros(m, np.uint16)
        for j, d in enumerate(live.tolist()):
            name_off[j], name_len[j] = nn.append(st.names.get(int(C["name_off"][d]), int(C["name_len"][d])))
        nn.close()

        # ---- health.bin (1 KiB slots, holes stay holes) + health.strings as it is
        shutil.copyfile(os.path.join(data_dir, "health.strings"), os.path.join(work, "health.strings")) \
            if os.path.exists(os.path.join(data_dir, "health.strings")) else open(os.path.join(work, "health.strings"), "w").close()
        src = st.health.fd
        dst = os.open(os.path.join(work, "health.bin"), os.O_RDWR | os.O_CREAT, 0o644)
        try:
            j = 0
            for b0 in range(0, n_old, SLOTS_PER_READ):
                sel = live[(live >= b0) & (live < b0 + SLOTS_PER_READ)]
                if not len(sel):
                    continue
                buf = os.pread(src, SLOTS_PER_READ * SLOT, b0 * SLOT)
                for d in sel.tolist():
                    k = (d - b0) * SLOT
                    slot = buf[k:k + SLOT]
                    if slot.strip(b"\0"):
                        os.pwrite(dst, slot, j * SLOT)
                    j += 1
            os.ftruncate(dst, m * SLOT)
            os.fsync(dst)
        finally:
            os.close(dst)

        # ---- state.bin: every column of the live documents (disk-backed scratch arrays: bounded memory)
        cols = Columns.__new__(Columns)
        cols.lock = threading.RLock()
        cols.n, cols.cap, cols.base_n, cols.recent, cols.spill_dir, cols._mm = m, m, 0, {}, None, None
        cols._bkeys, cols._bdocs = np.zeros(0, np.uint64), np.zeros(0, np.uint32)
        scratch = []

        def scratch_array(name, dt, shape):
            p = os.path.join(work, ".col-" + name)
            scratch.append(p)
            return np.memmap(p, dtype=dt, mode="w+", shape=shape)
        cols.c = {}
        for name, dt in COLUMNS:
            a = scratch_array(name, dt, (max(m, 1),))
            for s0 in range(0, m, CHUNK):
                a[s0:s0 + CHUNK] = C[name][live[s0:s0 + CHUNK]]
            cols.c[name] = a
        ih = scratch_array("ih", np.uint8, (max(m, 1), 20))
        for s0 in range(0, m, CHUNK):
            ih[s0:s0 + CHUNK] = st.cols.ih[live[s0:s0 + CHUNK]]
        cols.ih = ih
        cols.c["on"][:m] = new_on
        cols.c["name_off"][:m] = name_off
        cols.c["name_len"][:m] = name_len
        extra = {"meta_size": os.path.getsize(os.path.join(work, "meta.log")), "names_size": os.path.getsize(os.path.join(work, "names.dat")),
                 "wal_gen": 1, "ext_counter": dict(st.ext_counter), "blocklist": st.blocklist_seen or "",
                 "saved_at": int(time.time()), "conf_backfill": int(st.conf_backfilled), "alive_backfill": int(st.alive_backfilled)}
        cols.save(os.path.join(work, "state.bin"), extra, n=m, rotate=False)
        st.hidden.save(m, path=os.path.join(work, "hidden.bin"), live=live)
        del cols, ih
        for p in scratch:
            os.remove(p)
        say(f"{m:,} torrents written ({n_old - m:,} deleted ones left out)")
    except BaseException:
        if st is not None:
            st.close()
        shutil.rmtree(os.path.join(data_dir, WORK), ignore_errors=True)
        raise
    st.close()

    # ---- swap: old files -> .precompact, new ones in place; checked by opening the result
    old = os.path.join(data_dir, OLD)
    os.makedirs(old)
    try:
        for name in REPLACED + MOVED_ONLY + tuple(_wal_files(data_dir)):
            p = os.path.join(data_dir, name)
            if os.path.exists(p):
                os.replace(p, os.path.join(old, name))
        for name in REPLACED:
            os.replace(os.path.join(work, name), os.path.join(data_dir, name))
        os.rmdir(work)
        chk = Store(data_dir, index_background=False, indexing=False, session=False)
        try:
            got = chk.live_count
        finally:
            chk.close()
        if got != m:
            raise ValueError(f"the compacted data has {got} torrents instead of {m}")
    except BaseException:
        log.error("compaction: the result could not be used: the previous files are put back")
        for name in REPLACED + MOVED_ONLY:
            p = os.path.join(data_dir, name)
            if os.path.isdir(p):
                shutil.rmtree(p)
            elif os.path.exists(p):
                os.remove(p)
        for name in _wal_files(data_dir):
            os.remove(os.path.join(data_dir, name))
        _restore(data_dir)
        shutil.rmtree(os.path.join(data_dir, WORK), ignore_errors=True)
        raise
    if not keep:
        shutil.rmtree(old, ignore_errors=True)
    rep["bytes_after"] = sum(_size(os.path.join(data_dir, x)) for x in REPLACED)
    rep["freed_mb"] = round((rep["bytes_before"] - rep["bytes_after"]) / 1e6, 1)
    rep.update(result="ok", seconds=round(time.time() - t0, 1), at=int(time.time()), kept_old=bool(keep))
    _save_last(data_dir, rep)
    log.info("compaction: %d torrents kept, %d deleted ones removed, %.1f MB freed in %.0f s (the search index is rebuilt "
             "in the background)", m, n_old - m, rep["freed_mb"], rep["seconds"])
    return rep
