"""
Configuration advice for the admin panel: suggestions, forecast, scaling table and the optional auto-tune.

Everything is computed from a SNAPSHOT dict (pure functions, easy to test):
  analytics   store.analytics()  (checks: demand_per_h, rate_per_h, coverage…; counters; torrents)
  live        crawler.snapshot() (cpu_pct, loop_ms, cpu_brake, refresh_target, refresh_share_now, incoming_connections…)
  guard       MemGuard.info()    (budget_mb, level, anon_mb, event_at)
  history     history points of the last 24 h (stats.py: t, torrents, chk, overdue, cpu, cpu_cores, mem_mb, rprobes…)
  settings    effective settings (settings.Manager.all_effective())
  cores, mem_limit_mb (machine / container memory, without the service's own limit), disk {free, total, data}, trackers (trackers.report() rows: in_use, answering, silent…), default_password, uptime, now

Sizing uses the SAME formulas as install.sh (suggest_sizing; tests/test_advisor.py checks they agree).
A suggestion is `safe` when auto-tune may apply it: one bounded step on a knob the guards can undo.
"""
import logging
import os
import shutil
import time

log = logging.getLogger("advisor")

AUTOTUNE_GAP = 1800          # s between two auto-tune steps
UNDO_WINDOW = 1800           # an increase is undone if the CPU brake or the memory guard trips within this time…
UNDO_COOLOFF = 6 * 3600      # …and that knob is not raised again by auto-tune for 6 h
SCAN_SLOT_DEFAULT = 3600 / 25.0     # health scans per refresh slot and hour before there is a measurement (~20 s + overhead)
CORE_STEPS = (2, 4, 8)


def clamp(v, lo, hi):
    return max(lo, min(hi, v))


def suggest_sizing(cores, budget_mb, workers=1):
    """= install.sh suggest_sizing: probes 125×cores (150-600×workers, ≤ budget MB), attempts/s 40×cores (30-300×workers),
    connections 3×budget (3000-6000×workers). One engine process handles ~600 probes: the caps grow per worker."""
    cores, budget_mb, w = max(int(cores), 1), int(budget_mb), max(int(workers or 1), 1)
    probes = clamp(125 * cores, 150, 600 * w)
    if probes > budget_mb:
        probes = clamp(budget_mb, 150, 600 * w)
    return {"max_probes": probes, "connection_speed": clamp(40 * cores, 30, 300 * w),
            "connections_limit": clamp(3 * budget_mb, 3000, 6000 * w)}


def auto_workers(cores, budget_mb=0):
    """= shards.auto_workers / install.sh auto_workers: cores - 1 (1-8), ~150 MB each."""
    n = clamp(int(cores) - 1, 1, 8)
    if budget_mb:
        n = max(1, min(n, int(budget_mb) // 150))
    return n


def workers_now(snap):
    """Worker processes running (1 = the crawler in the main process)."""
    lv = snap.get("live") or {}
    if lv.get("workers_total"):
        return int(lv["workers_total"])
    s = int((snap.get("settings") or {}).get("workers") or 0)
    return s if s > 0 else 1


# ------------------------------------------------------------------ measurements from the history
def _window(hist, secs, now):
    return [p for p in hist if p.get("t", 0) >= now - secs]


def _rate(pts, key):
    """Per-hour increase of a cumulative counter across these points (None if < 10 min covered)."""
    pts = [p for p in pts if p.get(key) is not None]
    if len(pts) < 2 or pts[-1]["t"] - pts[0]["t"] < 600:
        return None
    return max(0.0, (pts[-1][key] - pts[0][key]) / (pts[-1]["t"] - pts[0]["t"]) * 3600)


def _avg(pts, key):
    xs = [p[key] for p in pts if p.get(key) is not None]
    return sum(xs) / len(xs) if xs else None


def _slope_per_day(pts, key):
    """Least-squares slope of a gauge (units per day); None with less than 6 h of points."""
    xs = [(p["t"], p[key]) for p in pts if p.get(key) is not None]
    if len(xs) < 3 or xs[-1][0] - xs[0][0] < 6 * 3600:
        return None
    n = len(xs)
    mt = sum(t for t, _ in xs) / n
    mv = sum(v for _, v in xs) / n
    den = sum((t - mt) ** 2 for t, _ in xs)
    return sum((t - mt) * (v - mv) for t, v in xs) / den * 86400 if den else None


def measures(snap):
    now = snap.get("now") or time.time()
    hist = snap.get("history") or []
    h1, h24 = _window(hist, 3600, now), _window(hist, 86400, now)
    a, lv = snap.get("analytics") or {}, snap.get("live") or {}
    ck = a.get("checks") or {}
    al = a.get("all") or {}                                 # hidden torrents included: they are scanned like the others
    cores = snap.get("cores") or 1
    cpu1 = _avg(h1, "cpu")
    m = {
        "torrents": al.get("torrents", a.get("torrents", 0)),
        "overdue": al.get("overdue", (ck.get("coverage") or {}).get("overdue", 0)),
        "demand_h": al.get("demand_per_h", ck.get("demand_per_h")) or 0,
        "scans_1h": _rate(h1, "chk"),
        "scans_24h": al["scans_24h"] / 24 if "scans_24h" in al else ck.get("rate_per_h"),
        "indexed_1h": _rate(h1, "torrents"),
        "indexed_24h": _rate(h24, "torrents"),
        "cpu_pct": (cpu1 / cores) if cpu1 is not None else lv.get("cpu_pct"),
        "loop_ms": _avg(h1, "loop_ms") if _avg(h1, "loop_ms") is not None else lv.get("loop_ms"),
        "rprobes": _avg(h1, "rprobes"),
        "mem_slope_day": _slope_per_day(h24, "mem_mb"),
        "mem_slope_8h": _slope_per_day(_window(hist, 8 * 3600, now), "mem_mb"),
        "overdue_min_24h": None,
    }
    if h24 and h24[-1]["t"] - h24[0]["t"] >= 20 * 3600:
        fr = [p["overdue"] / max(p.get("torrents") or 1, 1) for p in h24 if p.get("overdue") is not None]
        m["overdue_min_24h"] = min(fr) if fr else None
    m["overdue_frac"] = m["overdue"] / max(m["torrents"], 1)
    m["scans_h"] = m["scans_1h"] if m["scans_1h"] is not None else (m["scans_24h"] or 0)
    m["per_slot_h"] = (m["scans_1h"] / m["rprobes"]) if m["scans_1h"] and m["rprobes"] else SCAN_SLOT_DEFAULT
    return m


# ------------------------------------------------------------------ suggestions
def _sug(key, cur, val, sev, title, reason, safe):
    return {"key": key, "current": cur, "value": val, "severity": sev, "title": title, "reason": reason, "safe": safe}


def suggest(snap, m=None):
    m = m or measures(snap)
    s, lv, g = snap.get("settings") or {}, snap.get("live") or {}, snap.get("guard") or {}
    cores = snap.get("cores") or 1
    budget = g.get("budget_mb") or s.get("mem_budget") or 512
    w_now = workers_now(snap)
    sz = suggest_sizing(cores, budget, w_now)
    anon = g.get("anon_mb")
    mem_frac = anon / budget if anon and budget else 0.0
    level = g.get("level", "normal")
    brake = lv.get("cpu_brake", 1.0) or 1.0
    cpu = m.get("cpu_pct")
    loop = m.get("loop_ms")
    out = []

    cur = int(s.get("max_probes") or 0)
    busy = brake < 1 or (cpu is not None and cpu > 85) or level != "normal"
    roomy = (cpu is None or cpu < 60) and (loop is None or loop < 200) and mem_frac < 0.7 and level == "normal" and brake >= 1
    if cur and busy:
        why = ("the CPU brake is on" if brake < 1 else f"CPU at {cpu:.0f} %" if cpu is not None and cpu > 85
               else f"memory guard: {level}")
        out.append(_sug("max_probes", cur, max(10, int(cur * 0.75)), "bad", "Fewer simultaneous probes",
                        f"{why}: the machine cannot keep up with {cur} probes.", True))
    elif cur and cur < sz["max_probes"] and roomy and (m["overdue_frac"] > 0.05 or m["scans_h"] < m["demand_h"]):
        out.append(_sug("max_probes", cur, min(sz["max_probes"], int(cur * 1.5)), "warn", "More simultaneous probes",
                        f"{m['overdue_frac'] * 100:.0f} % of the catalogue is overdue and there is room "
                        f"(CPU {cpu or 0:.0f} %, memory {mem_frac * 100:.0f} % of the budget); suggested for {cores} core(s): "
                        f"{sz['max_probes']}.", True))
    for key, label in (("connection_speed", "connection attempts per second"), ("connections_limit", "connections at once")):
        c = int(s.get(key) or 0)
        if c and c < sz[key] and not busy:
            val = min(sz[key], c * 2) if key == "connection_speed" else sz[key]
            out.append(_sug(key, c, val, "info", f"More {label}",
                            f"Suggested for {cores} core(s) and a {budget} MB budget: {sz[key]}. "
                            + ("More attempts = more peers tried per probe = more metadata and confirmed seeders."
                               if key == "connection_speed" else "Room for the probes' peers."), True))
    smax, share_now = float(s.get("refresh_share_max") or 0), float(lv.get("refresh_share_now") or 0)
    if (m["overdue_min_24h"] is not None and m["overdue_min_24h"] >= 0.2 and smax < 0.6 and share_now >= smax - 0.001
            and m["scans_h"] < m["demand_h"]):
        out.append(_sug("refresh_share_max", smax, round(min(0.6, smax + 0.1), 2), "warn", "Larger re-scan share",
                        f"Over 20 % overdue for 24 h with the re-scan share already at its maximum: {m['scans_h']:.0f} scans/h "
                        f"done, {m['demand_h']:.0f}/h needed. Costs some indexing of new torrents.", True))
    # 5.3: re-scans below their target although many are overdue, and every pass lines up a full batch that is used up
    # before the next one: the supply of overdue torrents is the limit, not the probe slots
    batch, picked = int(s.get("rescan_batch") or lv.get("rescan_batch") or 0), int(lv.get("rescan_pass_picked") or 0)
    tgt, running = int(lv.get("refresh_target") or 0), int(lv.get("refresh_probes") or 0)
    if (batch and batch < 50000 and picked >= batch and not lv.get("rescan_lined_up") and tgt and running < 0.8 * tgt
            and (m["overdue_min_24h"] or 0) >= 0.02):
        new = min(batch * 2, 50000)
        out.append(_sug("rescan_batch", batch, new, "warn", "More overdue re-scans per pass",
                        f"{running} re-scans running for a target of {tgt}: each pass over the catalogue lines up {batch} "
                        f"and they are all handed out before the next pass. Last pass: {lv.get('rescan_pass_ms', 0)} ms.",
                        int(lv.get("rescan_pass_ms") or 0) < 500))
    if float(s.get("batch_scrape_pps") or 0) == 0:
        out.append(_sug("batch_scrape_pps", 0, 2.0, "info", "Turn the batch scrape on",
                        "One UDP packet asks 70 torrents: pre-selects pending hashes and refreshes dead/quiet ones cheaply.", True))
    if int(s.get("nopeer_giveup") or 0) == 0:
        out.append(_sug("nopeer_giveup", 0, 30, "info", "Give up probes without peers",
                        "A probe with no candidate peer after 30 s almost never succeeds: frees the slot.", True))
    # worker processes (restart needed: never applied by auto-tune)
    w_auto = auto_workers(cores, budget)
    wl = [w for w in (lv.get("workers") or []) if isinstance(w, dict) and w.get("alive")]
    hot = [w for w in wl if (w.get("cpu") or 0) > 85 or (w.get("cpu_brake") or 1) < 1]
    single_hot = not wl and ((cpu or 0) * cores > 85 or brake < 1)       # one process using a whole core
    if w_now < w_auto and level == "normal" and (hot or single_hot) and int(s.get("workers") or 0) != 0:
        out.append(_sug("workers", w_now, w_now + 1, "warn", "More worker processes",
                        f"{'Worker ' + ', '.join(str(w['i']) for w in hot) if hot else 'The crawler'} uses a whole core and "
                        f"{cores} core(s) are available (auto would use {w_auto}). Needs a restart and the DHT port range "
                        "forwarded on the router.", False))
    if w_now > 1 and level != "normal":
        out.append(_sug("workers", w_now, w_now - 1, "warn", "Fewer worker processes",
                        f"The memory guard is active and every worker needs ~{WORKER_MB_TYPICAL} MB under load: {w_now - 1} would leave more room.", False))
    lim = snap.get("mem_limit_mb")
    verdict = memory_verdict(snap, m)
    if (level != "normal" or (g.get("event_at") or 0) > (snap.get("now") or time.time()) - 86400) and lim \
            and verdict["kind"] != "leak":                   # more budget never fixes a leak
        new, top = int(budget * 1.25), _max_budget(lim)
        if new <= top:
            out.append(_sug("mem_budget", budget, new, "warn", "Larger memory budget",
                            f"The memory guard slowed the crawler in the last 24 h; the machine allows up to {top} MB "
                            "(60 % of its memory).", False))
    out.extend(advice(snap, m))
    return out


WORKER_MB_TYPICAL = 100        # MB a worker needs under high load once its caches are full (4.10: caps split by N)
MAIN_MB_TYPICAL = 160          # MB of the main process (Store, web, index delta) with millions of torrents
LEAK_MB_H = 0.03               # sustained growth above this share of the budget per hour (8 h) = a leak, not load
HIGH_SHARE_RAM = 0.10          # guard at high/critical more than this share of 24 h, without a leak = not enough RAM
TREND_UPTIME_H = 2             # a worker's hourly growth only counts once it has run this long (start-up fills caches)


def _max_budget(container_mb):
    from settings import max_budget
    return max_budget(container_mb)


def memory_verdict(snap, m=None):
    """Is the memory a BUG (something grows: worker recycles, sustained growth at a steady load) or does the configuration
    NEED MORE RAM (the guard keeps slowing the crawler and nothing leaks)? {"kind": ok|leak|ram, "title", "text", "need_mb"}.
    Nothing in this program should grow with time: the catalogue lives in files (mmap, page cache the kernel frees) and
    every in-memory structure is capped, so steady growth is a leak."""
    m = m or measures(snap)
    lv, g = snap.get("live") or {}, snap.get("guard") or {}
    budget = int(g.get("effective_mb") or g.get("budget_mb") or 0)
    wl = [w for w in (lv.get("workers") or []) if isinstance(w, dict)]
    n = max(len(wl), 1)
    recycles = sum(int(w.get("recycles") or 0) for w in wl)
    up_h = max((snap.get("uptime") or 0) / 3600.0, 1 / 60)
    need = int((MAIN_MB_TYPICAL + n * WORKER_MB_TYPICAL) / 0.85) + 1
    lim = snap.get("mem_limit_mb")
    ram_for = int(need / 0.6) + 1                               # the budget is at most 60 % of the machine
    slope_h = (m.get("mem_slope_8h") or 0) / 24.0
    kbp = lv.get("kb_per_probe")
    per_probe = f" About {kbp:g} KB stay behind per finished probe." if kbp is not None else ""
    grown = [w for w in wl if w.get("mb_h") is not None and (w.get("uptime") or 0) >= TREND_UPTIME_H * 3600]
    grow_h = sum(float(w["mb_h"]) for w in grown)
    if recycles:
        worst = max(wl, key=lambda w: int(w.get("recycles") or 0))
        return {"kind": "leak", "need_mb": need, "title": "Memory leak in the crawler (bug)",
                "text": f"{recycles} worker recycle(s) in {up_h:.1f} h (most: worker {worst.get('i')}, {worst.get('recycles')}): "
                        f"a worker grew past its cap of {worst.get('cap_mb') or '?'} MB and was restarted to protect the "
                        f"service.{per_probe} Memory should stay flat: the per-worker diagnostics (Admin → System → Crawler "
                        "processes) or `journalctl -u torrent-search | grep \"memory:\"` show what grows."}
    if budget and grown and grow_h > budget * LEAK_MB_H:
        return {"kind": "leak", "need_mb": need, "title": "Workers keep growing (probable bug)",
                "text": f"+{grow_h:.0f} MB/h over the last hour in {len(grown)} worker(s) running ≥ {TREND_UPTIME_H} h.{per_probe} "
                        "Nothing should grow with time: the per-worker diagnostics (Admin → System → Crawler processes) show what grows."}
    if budget and slope_h > budget * LEAK_MB_H and abs(m.get("rprobes") or 0) > 0:
        return {"kind": "leak", "need_mb": need, "title": "Memory keeps growing (probable bug)",
                "text": f"+{slope_h:.0f} MB/h for 8 h at a steady load. Nothing should grow with time: send the "
                        "worker diagnostics (`journalctl -u torrent-search | grep \"memory:\"`)."}
    cap = int(lv.get("worker_cap_mb") or 0)
    short = (g.get("checks_24h") or 0) >= 360 and (g.get("high_share_24h") or 0) > HIGH_SHARE_RAM
    if short or (cap and cap < WORKER_MB_TYPICAL and len(wl) > 1):
        why = (f"the memory guard slowed the crawler {100 * (g.get('high_share_24h') or 0):.0f} % of the last 24 h"
               if short else f"each worker only gets {cap} MB")
        more = f" (this machine has {lim} MB)" if lim else ""
        return {"kind": "ram", "need_mb": need, "title": "Not enough memory for this configuration",
                "text": f"No leak, but {why}. {n} worker(s) need ~{need} MB of budget: give the machine ~{ram_for} MB of RAM"
                        f"{more}, or use {max(n - 1, 1)} worker(s)."}
    return {"kind": "ok", "need_mb": need, "title": "", "text": ""}


def advice(snap, m):
    """Warnings without a setting to change."""
    out, lv = [], snap.get("live") or {}
    if snap.get("default_password"):
        out.append(_sug(None, None, None, "bad", "Default admin password", "Anyone reaching the site can sign in: change it in Settings.", False))
    wl = [w for w in (lv.get("workers") or []) if isinstance(w, dict) and w.get("alive")]
    if (snap.get("uptime") or 0) > 600 and wl:
        closed = [w for w in wl if not w.get("incoming") and (w.get("uptime") or 0) > 600]
        if closed:
            out.append(_sug(None, None, None, "warn", "No incoming connections on " +
                            ", ".join(f"port {w['port']}" for w in closed[:8]),
                            "These workers' DHT ports do not seem reachable from the Internet: forward the whole range "
                            "(UDP and TCP) on the router / host and open it in the firewall (install.sh does).", False))
    elif (snap.get("uptime") or 0) > 600 and "incoming_connections" in lv and not lv.get("incoming_connections"):
        out.append(_sug(None, None, None, "warn", "No incoming connections",
                        "The DHT port does not seem to be reachable from the Internet: forward it on the router / host.", False))
    dead = [w for w in (lv.get("workers") or []) if isinstance(w, dict) and not w.get("alive")]
    if dead:
        out.append(_sug(None, None, None, "bad", f"{len(dead)} worker process(es) down",
                        "Restarting with a growing wait; last error: " + str(dead[0].get("error") or "unknown"), False))
    if (lv.get("dispatch_ms") or 0) > 150:
        out.append(_sug(None, None, None, "warn", "The data store is the bottleneck",
                        f"Applying the workers' results takes {lv['dispatch_ms']:.0f} ms per round: more workers will not help; "
                        "probes handed out are slowed down automatically.", False))
    cn = (snap.get("analytics") or {}).get("counters") or {}
    if (snap.get("uptime") or 0) > 3600 and (m.get("scans_1h") or 0) >= 100 and not cn.get("bep33_replies"):
        out.append(_sug(None, None, None, "warn", "The DHT scrape (BEP 33) never answered",
                        "Health scans ask the DHT nodes for a seeders estimate and none has answered: check that the DHT UDP "
                        "port(s) can send and receive (firewall, router). Without it only the peers reached count.", False))
    bad = [t["url"] for t in (snap.get("trackers") or []) if t.get("silent")]
    if bad:
        out.append(_sug(None, None, None, "info", f"{len(bad)} tracker(s) did not answer in a day",
                        "Admin → Trackers → “Remove the silent ones”: " + ", ".join(bad[:5]), False))
    f = forecast(snap, m)
    if f["disk"]["days_left"] is not None and f["disk"]["days_left"] < 30:
        out.append(_sug(None, None, None, "bad", "Disk almost full",
                        f"At the current pace the data disk fills in about {f['disk']['days_left']:.0f} days.", False))
    v = memory_verdict(snap, m)
    if v["kind"] != "ok":
        out.append(_sug(None, None, None, "bad" if v["kind"] == "leak" else "warn", v["title"], v["text"], False))
    elif f["memory"]["days_to_budget"] is not None and f["memory"]["days_to_budget"] < 30:
        out.append(_sug(None, None, None, "warn", "Memory growing",
                        f"Program memory reaches the budget in about {f['memory']['days_to_budget']:.0f} days at the 24 h trend.", False))
    return out


# ------------------------------------------------------------------ forecast and scaling
def _catch_up(overdue, rate, demand):
    if rate is None:
        return None
    if overdue <= 0:
        return 0.0
    return overdue / (rate - demand) if rate > demand else None


def forecast(snap, m=None):
    m = m or measures(snap)
    s, d, g = snap.get("settings") or {}, snap.get("disk") or {}, snap.get("guard") or {}
    per_day = (m["indexed_24h"] if m["indexed_24h"] is not None else m["indexed_1h"] or 0) * 24
    bpt = (d.get("data") or 0) / max(m["torrents"], 1)
    days_left = None
    if d.get("free") is not None and per_day > 0 and bpt > 0:
        days_left = d["free"] / (bpt * per_day)
    mem_days = None
    if m["mem_slope_day"] and m["mem_slope_day"] > 0 and g.get("anon_mb") and g.get("budget_mb"):
        mem_days = max(0.0, (g["budget_mb"] * 0.75 - g["anon_mb"]) / m["mem_slope_day"])
    return {
        "scans": {"needed_h": m["demand_h"], "done_h": m["scans_h"], "overdue": m["overdue"],
                  "overdue_pct": round(m["overdue_frac"] * 100, 1),
                  "catch_up_h": _catch_up(m["overdue"], m["scans_h"], m["demand_h"]),
                  "growing_h": (m["demand_h"] - m["scans_h"]) if m["scans_h"] < m["demand_h"] else 0,
                  "per_slot_h": round(m["per_slot_h"], 1)},
        "indexing": {"per_h": m["indexed_1h"], "per_day": per_day, "in_30d": int(m["torrents"] + per_day * 30)},
        "disk": {"free": d.get("free"), "total": d.get("total"), "data": d.get("data"), "bytes_per_torrent": int(bpt),
                 "days_left": days_left},
        "memory": {"anon_mb": g.get("anon_mb"), "budget_mb": g.get("budget_mb"), "slope_mb_day": m["mem_slope_day"],
                   "days_to_budget": mem_days},
        "cpu": {"pct": m["cpu_pct"], "loop_ms": m["loop_ms"], "cores": snap.get("cores")},
        "settings_probes": s.get("max_probes"),
    }


def scaling(snap, m=None):
    """What the current machine and 2/4/8 cores would do: suggested sizing and projected re-scan capacity (measured
    scans per refresh slot and hour × the slots the re-scan share gives)."""
    m = m or measures(snap)
    s, lv, g = snap.get("settings") or {}, snap.get("live") or {}, snap.get("guard") or {}
    budget = g.get("budget_mb") or s.get("mem_budget") or 512
    cur_cores = int(snap.get("cores") or 1)
    share = float(lv.get("refresh_share_now") or s.get("refresh_share") or 0.15)
    rows = [{"label": "now", "cores": cur_cores, "workers": workers_now(snap), "max_probes": int(s.get("max_probes") or 0),
             "connection_speed": int(s.get("connection_speed") or 0), "connections_limit": int(s.get("connections_limit") or 0)}]
    for c in sorted({cur_cores, *CORE_STEPS}):
        w = auto_workers(c, budget)
        rows.append({"label": f"{c} core{'s' if c > 1 else ''}" + (" (this machine)" if c == cur_cores else ""),
                     "cores": c, "workers": w, **suggest_sizing(c, budget, w)})
    for r in rows:
        slots = r["max_probes"] * share
        r["rescan_slots"] = int(round(slots))
        r["scans_h"] = int(slots * m["per_slot_h"])
        r["catch_up_h"] = _catch_up(m["overdue"], r["scans_h"], m["demand_h"])
    return {"rows": rows, "share": share, "budget_mb": budget, "per_slot_h": round(m["per_slot_h"], 1)}


# ------------------------------------------------------------------ the service side (snapshot, report, auto-tune)
def dir_bytes(path):
    n = 0
    for base, _dirs, files in os.walk(path):
        for f in files:
            try:
                n += os.stat(os.path.join(base, f)).st_blocks * 512
            except OSError:
                pass
    return n


class Advisor:
    """ctx: callables store(), crawler(), guard(), settings() and values data_dir, default_password()."""

    def __init__(self, ctx, clock=time.time):
        self.ctx, self.clock = ctx, clock
        self.state = {"at": 0.0, "last": None, "block": {}}
        self._disk = (0.0, None)

    def _get(self, k):
        fn = self.ctx.get(k)
        try:
            return fn() if callable(fn) else fn
        except Exception:
            return None

    def disk(self):
        at, d = self._disk
        if d is None or self.clock() - at > 600:                  # walking the data directory: at most every 10 min
            path = self.ctx.get("data_dir") or "."
            try:
                du = shutil.disk_usage(path)
                d = {"free": du.free, "total": du.total, "data": dir_bytes(path)}
            except OSError:
                d = {"free": None, "total": None, "data": None}
            self._disk = (self.clock(), d)
        return d

    def snapshot(self):
        from sysload import available_cores
        from memguard import memory_limit_mb
        st, cr, g, mgr = self._get("store"), self._get("crawler"), self._get("guard"), self._get("settings")
        now = self.clock()
        live = cr.snapshot() if cr is not None and hasattr(cr, "snapshot") else {}
        trk = []
        if cr is not None and hasattr(cr, "tracker_report"):
            from trackers import report
            try:
                trk = report((mgr.effective("trackers") if mgr is not None else None) or cr.cfg.get("trackers") or [],
                             cr.tracker_report(), (live.get("batch_scrape") or {}).get("trackers") or [], now)
            except Exception:
                trk = []
        return {"now": now, "analytics": st.analytics() if st is not None else {}, "live": live,
                "guard": g.info() if g is not None else {}, "history": st.get_history(86400) if st is not None else [],
                "settings": mgr.all_effective() if mgr is not None else {}, "cores": available_cores(),
                "mem_limit_mb": memory_limit_mb(skip_own=True), "disk": self.disk(), "trackers": trk,
                "default_password": bool(self._get("default_password")), "uptime": self._get("uptime") or 0}

    def report(self):
        snap = self.snapshot()
        m = measures(snap)
        return {"suggestions": suggest(snap, m), "forecast": forecast(snap, m), "scaling": scaling(snap, m),
                "system": {"cores": snap["cores"], "mem_limit_mb": snap["mem_limit_mb"], "disk": snap["disk"]},
                "autotune": {"next_at": int(self.state["at"] + AUTOTUNE_GAP) if self.state["at"] else None,
                             "last": self.state["last"]}}

    def tick(self, now):
        """Called every ~10 s by the memory guard. Cheap unless a step is due (every AUTOTUNE_GAP)."""
        mgr = self._get("settings")
        if mgr is None or not mgr.effective("autotune"):
            return None
        last = self.state["last"]
        if last and last.get("up") and now - last["at"] < UNDO_WINDOW:
            cr, g = self._get("crawler"), self._get("guard")
            brake = getattr(getattr(cr, "brake", None), "factor", 1.0) if cr is not None else 1.0
            level = getattr(g, "level", 0) if g is not None else 0
            if brake < 1.0 or level > 0:
                mgr.update({last["key"]: last["from"]}, who="auto-tune undo")
                e = {"at": int(now), "key": last["key"], "from": last["to"], "to": last["from"], "undo": True,
                     "reason": "CPU brake" if brake < 1.0 else "memory guard"}
                self._log(e)
                self.state.update(at=now, last=None)
                self.state["block"][last["key"]] = now + UNDO_COOLOFF
                return e
        if now - self.state["at"] < AUTOTUNE_GAP:
            return None
        self.state["at"] = now
        blocked = {k for k, until in self.state["block"].items() if until > now}
        sug = [x for x in suggest(self.snapshot()) if x["safe"] and x["key"]
               and not (x["key"] in blocked and x["value"] > x["current"])]
        if not sug:
            return None
        sug.sort(key=lambda x: (x["severity"] != "bad", x["key"] != "max_probes"))     # step downs first
        x = sug[0]
        try:
            mgr.update({x["key"]: x["value"]}, who="auto-tune")
        except Exception as e:
            log.warning("auto-tune: %s", e)
            return None
        up = isinstance(x["value"], (int, float)) and isinstance(x["current"], (int, float)) and x["value"] > x["current"]
        e = {"at": int(now), "key": x["key"], "from": x["current"], "to": x["value"], "reason": x["title"], "up": up}
        self._log(e)
        self.state["last"] = e
        return e

    def _log(self, e):
        log.info("auto-tune: %s %s -> %s (%s)", e["key"], e["from"], e["to"], e["reason"])
        dd = self.ctx.get("data_dir")
        if dd:
            try:
                from settings import log_autotune
                log_autotune(dd, e)
            except OSError as err:
                log.warning("auto-tune log: %s", err)
