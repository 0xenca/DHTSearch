"""Health rules shared by the store (vectorized over columns) and by code that handles one torrent as a dict
(admin views, tests): states, refresh frequency, and how a measurement is applied."""
import time

from packing import hh_append, hh_reversed

HH_MAX = 40                      # health-history entries kept per torrent (health.bin, API, chart)
SRC_CODE = {"scrape": "s", "swarm": "w", "legacy": "l", "none": "n"}      # "scrape" and "swarm" share a first letter: never use src[:1]!


# Health states (see health_state) and how often a torrent in each state is re-checked.
# NEW STATES GO AT THE END: the position is the numeric code used by the store (columns, bincounts).
STATES = ("alive", "weak", "quiet", "dead", "unknown", "claimed")
REFRESH_INTERVAL = {"alive": 6 * 3600, "weak": 12 * 3600, "quiet": 6 * 3600, "dead": 3 * 86400, "claimed": 12 * 3600}
UNKNOWN_BASE, UNKNOWN_MAX = 1800, 3 * 86400        # "not measured": 30 min, doubled on each failed attempt, max 3 days
DEAD_AFTER = 7 * 86400                             # 5.2: no sign of life for this long…
DEAD_MISS = 3                                      # …and the last 3 scans since then reached nobody: "dead"
CONF_KEEP = 24 * 3600                              # a probe that reached NOBODY does not erase confirmed figures younger than this
CONF_MAX = 0xFFFF                                  # confirmed counts are stored as uint16
# Back-off of scans that reach NOBODY: "claimed" (trackers claim a swarm) and "quiet" (0/0) torrents whose last scans
# connected to no one are spaced out x2 per consecutive miss (12 h -> 24 h -> 2 d -> 3 d for claimed), up to BACKOFF_MAX.
# Reaching anyone resets it. Without it 2/3 of the catalogue took most of the scan capacity for nothing.
BACKOFF_STATES = ("claimed", "quiet")
BACKOFF_MAX = 3 * 86400
MISS_MAX = 255
# Share of the probe slots reserved for re-scans: grows from `base` to `top` while many torrents are overdue.
SHARE_LOW, SHARE_HIGH = 0.02, 0.20                 # overdue fraction where the share starts / reaches the top


# 5.6: the intervals are settings (Admin → Re-scan intervals: scan_<state>_h, scan_backoff_max_h). set_intervals changes
# REFRESH_INTERVAL in place and BACKOFF_MAX: read them as records.X when used (store.due), never copied at import.
INTERVAL_KEYS = {"scan_alive_h": "alive", "scan_weak_h": "weak", "scan_quiet_h": "quiet", "scan_claimed_h": "claimed",
                 "scan_dead_h": "dead"}
DEFAULT_HOURS = {**{k: REFRESH_INTERVAL[st] // 3600 for k, st in INTERVAL_KEYS.items()}, "scan_backoff_max_h": BACKOFF_MAX // 3600}


def set_intervals(hours):
    """Applies {scan_<state>_h | scan_backoff_max_h: hours} (other keys are ignored); returns the intervals in force,
    in hours by state (+ "backoff_max")."""
    global BACKOFF_MAX
    for k, v in (hours or {}).items():
        if v is None:
            continue
        if k in INTERVAL_KEYS:
            REFRESH_INTERVAL[INTERVAL_KEYS[k]] = max(int(float(v) * 3600), 60)
        elif k == "scan_backoff_max_h":
            BACKOFF_MAX = max(int(float(v) * 3600), 60)
    return intervals_h()


def intervals_h():
    """The re-scan intervals in force, in hours: {state: h, "backoff_max": h} (analytics, UI texts)."""
    return {**{st: round(iv / 3600, 2) for st, iv in REFRESH_INTERVAL.items()}, "backoff_max": round(BACKOFF_MAX / 3600, 2)}


def health_state(rec, now=None):
    """Verdict from the available evidence (5.2: the DHT first, trackers only if they are asked). Only what the crawler
    REACHED by connecting counts as real:
      alive    a seeder was confirmed by connecting (complete bitfield) in the latest probe
      weak     no confirmed seeder, but leechers were connected
      claimed  nobody could be reached, yet the DHT (BEP 33 estimate) or trackers report seeders/peers
      dead     no sign of life (alive_at: anyone reached, a DHT address or sighting, a claimed swarm) for DEAD_AFTER
               7 days, scanned after that, and the last DEAD_MISS 3 scans reached nobody
      quiet    scanned, nobody reached, nothing claimed, and not dead (yet)
      unknown  never measured
    A swarm the trackers do not know can still be alive in the DHT, and a tracker can claim a swarm that is not there:
    hence "alive" needs a connection and "dead" needs days without any sign of life (the purge after 60 days follows it)."""
    if rec.get("health_src") in (None, "none") and not rec.get("conf_at"):
        return "unknown"
    if rec.get("cseeds", 0) > 0:
        return "alive"
    if rec.get("cpeers", 0) > 0:
        return "weak"
    if rec.get("seeders", 0) > 0 or rec.get("peers", 0) > 0:
        return "claimed"
    now = time.time() if now is None else now
    alive_at, ck = int(rec.get("alive_at", 0) or 0), int(rec.get("checked_at", 0) or 0)
    if now - alive_at >= DEAD_AFTER and ck > alive_at and int(rec.get("miss", 0) or 0) >= DEAD_MISS:
        return "dead"
    return "quiet"


def state_interval(state, miss=0):
    """Seconds between scans for a state; claimed/quiet are backed off by the consecutive scans that reached nobody."""
    iv = REFRESH_INTERVAL[state]
    if state in BACKOFF_STATES and miss > 1:
        iv = min(iv * 2 ** min(miss - 1, 3), BACKOFF_MAX)
    return iv


def next_miss(miss, detail):
    """Consecutive scans that reached nobody (no seeder and no leecher connected), after this probe."""
    if int(detail.get("cs", 0) or 0) + int(detail.get("cp", 0) or 0) > 0:
        return 0
    return min(int(miss or 0) + 1, MISS_MAX)


def scan_base(rec):
    """Time of the last scan WITH connection (checked_at); older data without it: when the figures were measured.
    (The batch scrape only refreshes tracker figures and health_at: it must not postpone the connection scans.)"""
    return rec.get("checked_at", 0) or rec.get("health_at", 0)


def refresh_due_at(rec, now=None):
    """Time (epoch) from which this torrent should be measured again."""
    st = health_state(rec, now)
    if st == "unknown":
        k = 0
        for e in hh_reversed(rec.get("hh")):
            if e[3] == "s":
                break
            k += 1
        iv = min(UNKNOWN_BASE * (2 ** min(k, 8)), UNKNOWN_MAX)
    else:
        iv = state_interval(st, rec.get("miss", 0))
    return scan_base(rec) + iv


def adaptive_share(base, top, overdue, total):
    """Share of the probe slots for re-scans: `base` while at most 2 % of the catalogue is overdue, `top` from 20 %,
    linear in between (more re-scans while there is a backlog, back to `base` once caught up)."""
    if total <= 0 or top <= base:
        return base
    f = overdue / total
    if f <= SHARE_LOW:
        return base
    if f >= SHARE_HIGH:
        return top
    return base + (top - base) * (f - SHARE_LOW) / (SHARE_HIGH - SHARE_LOW)


def apply_health(rec, seeders, peers, at, src, nrep=1, detail=None):
    """(Reference for one torrent as a dict: used by tests as the oracle of store._apply.) Applies a health measurement (nrep = number of trackers that answered the scrape; detail = per-source breakdown).
    A measurement WITHOUT scrape that is worse than a recent verified one does not overwrite the figures, but:
      - health_at stays WHEN those figures were measured (it used to be set to "now", so days-old data looked fresh)
      - checked_at = last attempt (used by the refresh queue)
      - the breakdown (stored by the caller: its journal offset) IS updated: it is the most recent evidence, and the web shows both."""
    seeders, peers = max(int(seeders), 0), max(int(peers), 0)
    keep = (src != "scrape" and rec.get("health_src") == "scrape" and at - rec.get("health_at", 0) < 14 * 86400
            and seeders < rec.get("seeders", 0))   # keep the verified value (with its real date)
    if detail and detail.get("cs"):
        rec["seed_ok_at"] = at                       # last time we actually CONNECTED to a real seeder
    if detail:
        apply_confirmed(rec, detail, at)
        rec["miss"] = next_miss(rec.get("miss", 0), detail)
    rec["checked_at"] = at
    if (seeders or peers or (detail and any(detail.get(k) for k in ("cs", "cp", "ci", "dht")))) and at > rec.get("alive_at", 0):
        rec["alive_at"] = at                         # a sign of life (dead after DEAD_AFTER without one; purge)
    if keep:
        return
    rec["seeders"], rec["peers"], rec["health_at"], rec["health_src"] = seeders, peers, at, src
    entry = [at, seeders, peers, SRC_CODE.get(src, "w"), int(nrep)]
    if detail:
        entry.append(int(detail.get("cs", 0)))      # 6th field: seeders confirmed by connecting
    # same timestamp (e.g. when replaying the journal): the last one wins; the last HH_MAX are kept
    rec["hh"] = hh_append(rec.get("hh"), entry, HH_MAX)


def confirmed_update(cur_at, detail, at):
    """(confirmed seeders, confirmed peers, date) to store after a probe, or None to keep the current ones: a probe that
    reached nobody at all (no connection: our network, a slot limit…) does not erase figures confirmed < 24 h ago."""
    cs, cp, ci = int(detail.get("cs", 0) or 0), int(detail.get("cp", 0) or 0), int(detail.get("ci", 0) or 0)
    if not (cs or cp or ci) and cur_at and at - cur_at < CONF_KEEP:
        return None
    return min(max(cs, 0), CONF_MAX), min(max(cp, 0), CONF_MAX), int(at)


def apply_confirmed(rec, detail, at):
    u = confirmed_update(rec.get("conf_at", 0), detail, at)
    if u is not None:
        rec["cseeds"], rec["cpeers"], rec["conf_at"] = u


def confirmed_view(rec):
    """Record for the web/API: "seeders"/"peers" are what the crawler REACHED (confirmed); what trackers claim moves to
    claimed_seeders/claimed_peers. (On disk and in exports, seeders/peers stay the trackers' figures.)"""
    rec["claimed_seeders"], rec["claimed_peers"] = int(rec.get("seeders", 0) or 0), int(rec.get("peers", 0) or 0)
    rec["seeders"], rec["peers"] = int(rec.pop("cseeds", 0) or 0), int(rec.pop("cpeers", 0) or 0)
    rec.setdefault("conf_at", 0)
    return rec
