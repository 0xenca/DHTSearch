"""
Settings editable from the admin panel (data/settings.json).

EVERY option of install.sh has an entry in SPEC (CLAUDE.md rule): the panel shows them all, the service applies
data/settings.json over the command-line options of its systemd unit when it starts, and install.sh reads it (as the
default of each question, after an explicit TS_* variable) and writes the final answers back, so unit and panel agree.

When a setting takes effect (`apply`):
  live       at once (crawler, batch scrape, memory guard, store) and at every start
  restart    when the service restarts (listening address and ports: the web port falls back to the unit's if busy)
  installer  the next time install.sh runs (local AI model server: its own systemd unit, written as root)

The admin password changed in the panel is stored as a salted PBKDF2 hash in data/admin_password.hash (0600) and wins
over --admin-password / TS_ADMIN_PASSWORD until install.sh is given a new one.
"""
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import time

from jsonio import atomic_write, load_json

log = logging.getLogger("settings")

FILE, PWD_FILE, AUTOTUNE_LOG = "settings.json", "admin_password.hash", "autotune.jsonl"
PWD_MIN = 10
PBKDF2_ITER = 200_000

PE, UP, RI, B5, GP = "Probe endings", "Unreachable peers", "Re-scan intervals", "BEP 51 sampling", "get_peers hashes"
PC, DN = "Peer connections", "DHT node"          # 5.7
BN, LK = "Unresponsive DHT nodes", "DHT lookups"   # 5.8
WB = "Worker balance"                                # 5.9
SO, FH = "Sampled hashes", "Failed hashes"         # 5.10
AM = "After the metadata"                          # 5.15
HR = "Hide rules"                                    # 5.12
# key, type, min, max, group, apply, installer variable, argparse dest (None = not a service option), label, help
_S = [
    ("max_probes", int, 1, 5000, "Crawler", "live", "TS_MAX_PROBES", "max_probes", "Simultaneous probes",
     "Metadata downloads + health scans at once. The main capacity knob: network load, little CPU/RAM."),
    ("connection_speed", int, 1, 1000, "Crawler", "live", "TS_CONNECTION_SPEED", "connection_speed", "Connection attempts / s",
     "Peer connection attempts per second for all probes together."),
    ("connections_limit", int, 100, 100000, "Crawler", "live", "TS_CONNECTIONS_LIMIT", "connections_limit", "Connections at once",
     "Peer connections open at once (each costs some memory; the memory guard lowers it under pressure)."),
    ("workers", int, 0, 16, "Crawler", "restart", "TS_WORKERS", "workers", "Worker processes",
     "Crawler processes, one engine (one core) and one DHT port each (DHT port + i: forward the whole range, UDP and TCP). "
     "0 = auto (cores - 1, up to 8, ~150 MB each)."),
    ("probe_timeout", int, 20, 600, "Probe endings", "live", None, "probe_timeout", "Max metadata wait (s)",
     "Longest wait for metadata; the effective timeout adapts to recent successes (≥ 30 s)."),
    ("nopeer_giveup", int, 0, 600, "Probe endings", "live", None, "nopeer_giveup", "Give up without peers (s)",
     "Abandon a probe that has no candidate peer at all after this many seconds (0 = never)."),
    ("fetch_lookups", int, 1, 4, PE, "live", None, "fetch_lookups", "DHT lookups per metadata probe",
     "How many times a metadata probe searches the DHT for peers: the first at the start, the others when every peer found "
     "so far has been tried (after “Search the DHT again after”). In production a second search brought ~19 % of the metadata."),
    ("relookup_s", int, 5, 120, PE, "live", None, "relookup_s", "Search the DHT again after (s)",
     "Seconds from the start of a metadata probe before it may search the DHT again, once nothing is left to try "
     "(was 30 s fixed before 5.6). Lower = the metadata of late swarms comes sooner and the slot is freed sooner."),
    ("fetch_idle_end_s", int, 0, 60, PE, "live", None, "fetch_idle_end_s", "End when nothing is left to try (s)",
     "A metadata probe ends this many seconds after its DHT searches are done and every peer it found was tried, closed or "
     "refused, instead of waiting for “Max metadata wait”: the slot goes to another hash or a re-scan. Anything new (a PEX "
     "list, an announce, an incoming peer) starts the wait again. 0 = wait for the timeout (as before 5.6)."),
    ("dead_peer_min", int, 0, 1440, "Unreachable peers", "live", None, "dead_peer_min", "Skip unreachable peers for (min)",
     "An address that did not connect (no answer in time, refused, no route) is skipped by every probe for this many "
     "minutes: connection attempts go to peers that may answer. 0 = off (every probe tries every address)."),
    ("dead_peers_max", int, 1000, 2000000, "Unreachable peers", "live", None, "dead_peers_max", "Unreachable peers remembered",
     "How many unreachable addresses are remembered in total (split among the workers; the oldest are forgotten first). "
     "About 120 bytes each (5.6): 200 000 ≈ 24 MB. Kept in memory only."),
    ("peer_transport", str, None, None, PC, "live", None, "peer_transport", "Transport to peers",
     "both: uTP first (over the DHT UDP port), TCP joins after “TCP joins uTP after” (at once when uTP fails); utp: uTP "
     "only; tcp: TCP only. Every TCP that joins a uTP attempt is one more entry in the router's connection table: "
     "Analytics → Connections counts them and shows how each transport answers."),
    ("tcp_after_s", float, 0.0, 5.0, PC, "live", None, "tcp_after_s", "TCP joins uTP after (s)",
     "With “both”: seconds uTP has alone before TCP is also tried for the same peer (1 s before 5.7). 0 = both at once; "
     "3 or more = TCP only once uTP got no answer (uTP gives up after 3 s): fewer connections, slower to reach "
     "TCP-only peers."),
    ("encryption", str, None, None, PC, "live", None, "encryption", "Handshake encryption",
     "prefer: encrypted (MSE) first and plain once more when the peer refuses it (a second connection to that peer); "
     "plain: never encrypted (one connection, some peers refuse it); require: encrypted only."),
    ("dht_full_nodes", int, 0, 16, DN, "live", None, "dht_full_nodes", "Workers with a full DHT node",
     "Each worker runs a DHT node on its own port. These first ones answer other nodes as usual; the rest are read-only "
     "(BEP 43): they search and sample like the others, but other nodes do not keep them in their tables and they answer "
     "nobody, so far fewer packets and router table entries come in. Fewer full nodes = fewer get_peers and "
     "announce_peer hashes (those queries come to full nodes). 16 = all full (as before 5.7); 0 = all read-only."),
    ("dht_in_qps", int, 50, 100000, DN, "live", None, "dht_in_qps", "DHT queries answered / s",
     "Incoming DHT queries answered per second in total (split among the workers); above it they are dropped unanswered. "
     "Analytics → Connections shows how many arrive and how many are dropped."),
    ("dht_bad_min", int, 0, 240, BN, "live", None, "dht_bad_min", "Skip silent DHT nodes for (min)",
     "A DHT node that let a query time out is not asked again by any lookup for this many minutes: the lookup treats it as "
     "failed without sending anything (in production ~70 % of the get_peers sent got no answer, and the same dead nodes "
     "keep coming back in other nodes' answers). Fewer packets and router table entries, and lookups do not wait 4 s for "
     "them. A node that answers anything is forgotten at once. 0 = off (as before 5.8)."),
    ("dht_bad_max", int, 1000, 2000000, BN, "live", None, "dht_bad_max", "Silent DHT nodes remembered",
     "How many silent nodes are remembered in total (split among the workers; the oldest are forgotten first). About "
     "120 bytes each: 200 000 ≈ 24 MB. Kept in memory only."),
    ("lookup_enough", int, 0, 8, LK, "live", None, "lookup_enough", "Stop a metadata search after nodes with peers",
     "A metadata probe's DHT search ends once this many nodes answered with peers, instead of asking every one of the 8 "
     "closest nodes: those store the same announcements, so the rest mostly repeat the same peers. The probe is already "
     "connecting to them, and a second search still comes when every peer was tried (“DHT lookups per metadata probe”). "
     "Health re-scans always ask every close node (their DHT figures are a measurement). 0 = off (as before 5.8)."),
    ("lookup_resume", bool, None, None, LK, "live", None, "lookup_resume", "Go on with the search when no peer was of use",
     "On: a search that stopped early (setting above) waits, and goes on with the remaining close nodes only when none of "
     "the peers found gave the metadata. A few more DHT queries for those probes, and connections to the new peers they "
     "bring. Off: the search ends there (as before 5.15)."),
    ("after_meta_conns", int, 0, 100, AM, "live", None, "after_meta_conns", "New connections once the metadata is in",
     "A metadata probe that already has the metadata may open this many more connections: they only count the new torrent's "
     "seeders, which its first re-scan does in full. Those already opening go on. Lower = fewer connections, and lower "
     "first seeder figures. 100 = no limit (as before 5.15)."),
    ("ask_origin", bool, None, None, SO, "live", None, "ask_origin", "Ask the node that gave the hash first",
     "A DHT node that lists a hash in a BEP 51 sample stores peers for it. On: the DHT search of a metadata probe asks that "
     "node first, along with the closest nodes known. One more query per sampled hash; more peers found = more connections. "
     "Off: the node is not asked (as before 5.10). Analytics → Connections → DHT node shows how often it gives peers."),
    ("failed_retry_h", int, 0, 24, FH, "live", None, "failed_retry_h", "Do not probe a failed hash again for (h)",
     "A hash that gave no metadata and shows up again is ignored for this many hours, unless someone announces it. Fixed "
     "memory, at most 7 MB; emptied by a restart, and shorter than asked past ~500 000 failures per sixth of this time. "
     "0 = off: only the last 20 000 failed hashes wait (as before 5.10), a few minutes on a busy crawler."),
    ("cpu_balance", bool, None, None, WB, "live", None, "cpu_balance", "Balance probes by CPU",
     "The workers do not cost the same: the one with a full DHT node also answers other nodes. On: every “Rebalance every” "
     "minutes the probes (with their share of “Connection attempts / s” and “Connections at once”) move one small step "
     "(10 %) from the workers whose mean CPU is more than 10 % above the average to those below it, until they are even. "
     "Off: even shares (as before 5.9). Analytics → System → Crawler processes shows each worker's share."),
    ("cpu_balance_min", int, 1, 60, WB, "live", None, "cpu_balance_min", "Rebalance every (min)",
     "Minutes of CPU readings behind each balancing step (one step at a time: small moves, no swinging)."),
    ("refresh_share", float, 0.0, 0.9, "Health scans", "live", None, "refresh_share", "Re-scan share (base)",
     "Share of probe slots for health re-scans while almost nothing is overdue."),
    ("refresh_share_max", float, 0.0, 0.9, "Health scans", "live", None, "refresh_share_max", "Re-scan share (max)",
     "Share reached when ≥ 20 % of the catalogue is overdue (linear in between)."),
    ("rescan_batch", int, 256, 50000, "Health scans", "live", None, "rescan_batch", "Overdue re-scans picked per pass",
     "How many of the most overdue torrents each pass over the catalogue lines up for re-scanning (scans already running are "
     "left out). With many overdue torrents, re-scans can start at most this many per pass: raise it if “Re-scans running” "
     "stays below its target (Analytics → Health scans shows the re-scans running, lined up and the last pass). Bigger = a "
     "longer pass over the catalogue."),
    ("rescan_refill_s", int, 1, 60, "Health scans", "live", None, "rescan_refill_s", "Seconds between passes",
     "Shortest time between two passes over the catalogue looking for overdue torrents (each pass reads every torrent's "
     "schedule). Lower = re-scans line up faster, more CPU in the main process."),
    ("batch_scrape_pps", float, 0.0, 20.0, "Health scans", "live", None, "batch_scrape_pps", "Batch scrape packets / s",
     "UDP scrape packets (70 torrents each) per second to each tracker; 0 = off."),
    ("probe_trackers", bool, None, None, "Health scans", "live", None, "probe_trackers", "Ask trackers in every scan",
     "Off (default): scans ask the DHT (BEP 33 estimate + the peers it gives) and end when the DHT search ends. On: each "
     "scan also scrapes and announces to the trackers in use (slower scans, more traffic)."),
    ("scan_alive_h", int, 1, 168, RI, "live", None, "scan_alive_h", "Alive: re-scan every (h)",
     "Torrents with a seeder reached by connecting. They are most of the scan demand: a longer interval frees the most slots."),
    ("scan_weak_h", int, 1, 168, RI, "live", None, "scan_weak_h", "Leechers only: re-scan every (h)",
     "Torrents where only leechers were reached."),
    ("scan_quiet_h", int, 1, 168, RI, "live", None, "scan_quiet_h", "Quiet: re-scan every (h)",
     "Scanned, nobody reached, nothing claimed (doubled per scan that reaches nobody, up to the back-off limit)."),
    ("scan_claimed_h", int, 1, 168, RI, "live", None, "scan_claimed_h", "Unconfirmed: re-scan every (h)",
     "Nobody reached, but the DHT estimate or trackers claim a swarm (doubled per scan that reaches nobody, up to the limit)."),
    ("scan_dead_h", int, 12, 720, RI, "live", None, "scan_dead_h", "Dead: re-scan every (h)",
     "No sign of life for 7 days and the last 3 scans reached nobody."),
    ("scan_backoff_max_h", int, 6, 720, RI, "live", None, "scan_backoff_max_h", "Back-off limit (h)",
     "Longest interval of quiet and unconfirmed torrents after scans that reached nobody."),
    ("trackers", list, None, None, "Trackers", "live", None, "tracker", "Trackers in use",
     "Used by the batch scrape and in magnet links (and in scans with “Ask trackers in every scan”). Edit them in "
     "Admin → Trackers. Without a panel list: --tracker, then data/trackers.txt, then the built-in list."),
    ("sample_qps", float, 0.0, 100.0, "BEP 51 sampling", "live", None, "sample_qps", "BEP 51 queries / s",
     "DHT sampling queries per second (discovery of new infohashes)."),
    ("bep51_buffer", int, 0, 100000, "BEP 51 sampling", "live", None, "bep51_buffer", "BEP 51 buffer",
     "Stop sampling while this many sampled hashes wait (0 = always sample)."),
    ("bep51_nodes_max", int, 2000, 500000, B5, "live", None, "bep51_nodes_max", "DHT nodes kept for sampling",
     "Nodes remembered for BEP 51 sampling in total (split among the workers). When full, no new node is tried unless "
     "rotation makes room. About 300 bytes each: 100 000 ≈ 30 MB. Lowering it forgets nobody (new ones wait)."),
    ("bep51_rotate", int, 0, 20, B5, "live", None, "bep51_rotate", "Replace nodes after (answers without news)",
     "A node whose last N answers brought no hash new to its worker may be replaced by a new node when the pool is full: "
     "the pool keeps the nodes that still bring hashes. 0 = never replace answering nodes."),
    ("getpeers_share", float, 0.0, 1.0, GP, "live", None, "getpeers_share", "Most of the metadata probes",
     "Hashes someone searched for in the DHT (get_peers) are the least productive source (~2 % get metadata, against ~8 % "
     "for BEP 51 samples). At most this share of the last 1000 metadata probes takes them; the slots left go to the other "
     "queues, or to re-scans when no other hash waits. 1 = no limit (as before 5.6), 0 = never probe them (the batch "
     "scrape still promotes those the trackers know)."),
    ("queue_max", int, 100, 100000, "Discovery", "live", None, "queue_max", "Queue size (each)",
     "Pending infohashes kept per queue (4 queues); the oldest are dropped when full."),
    ("rules_scan_rate", int, 50, 20000, HR, "live", None, "rules_scan_rate", "Past torrents checked per second",
     "A new or enabled hide rule applies at once to every torrent indexed from then on; those indexed before are checked in "
     "the background, newest first, at most this many per second, and down to half of it while the storage is busy. "
     "1 000 = a million torrents in 17-33 minutes. Higher = sooner, more CPU and disk reads in the main process."),
    ("mem_budget", int, 0, 65536, "Memory", "live", "TS_MEM_BUDGET", "mem_budget", "Memory budget (MB)",
     "Program memory the service may use; the memory guard slows the crawler above 75 %. 0 = automatic."),
    ("purge_dead_days", int, 0, 3650, "Maintenance", "live", "TS_PURGE_DEAD_DAYS", "purge_dead_days", "Delete dead torrents after (days)",
     "Torrents with no sign of life for this many days (nobody reached, no DHT address or sighting, no tracker claiming a "
     "swarm, the last 3 scans reached nobody) are deleted once a day; a tombstone keeps their name and dates. 0 = never."),
    ("compact_auto_pct", int, 0, 90, "Maintenance", "live", None, None, "Compact automatically at (% deleted)",
     "Compact the data (restart of a few minutes, under systemd) when this share of the catalogue is deleted, at most once "
     "a week, at the hour below. 0 = only by hand (Admin → Overview)."),
    ("compact_hour", int, 0, 23, "Maintenance", "live", None, None, "Automatic compaction hour",
     "Local hour (0-23) when an automatic compaction may start."),
    ("autotune", bool, None, None, "Automation", "live", None, None, "Auto-tune",
     "Apply the safe suggestions by itself (one step at most every 30 min, undone if CPU or memory suffer)."),
    ("host", str, None, None, "Network", "restart", "TS_HOST", "host", "Listen on",
     "Web listening address: 0.0.0.0 every IPv4 interface, :: IPv4+IPv6, 127.0.0.1 behind a reverse proxy."),
    ("web_port", int, 1, 65535, "Network", "restart", "TS_WEB_PORT", "port", "Web port (TCP)",
     "Run install.sh afterwards to open the firewall."),
    ("dht_port", int, 1, 65535, "Network", "restart", "TS_DHT_PORT", "dht_port", "DHT port (UDP/TCP)",
     "Forward it on the router; run install.sh afterwards to open the firewall."),
    ("ai_port", int, 1, 65535, "AI model server", "installer", "TS_AI_PORT", None, "AI model port",
     "Port of the local llama.cpp server (127.0.0.1). Applied by install.sh."),
    ("ai_threads", int, 1, 64, "AI model server", "installer", "TS_AI_THREADS", None, "AI model threads",
     "CPU threads of the local model server. Applied by install.sh."),
]
SPEC = {k: {"key": k, "type": t, "min": lo, "max": hi, "group": g, "apply": ap, "env": env, "dest": dest,
            "label": lab, "help": hlp} for k, t, lo, hi, g, ap, env, dest, lab, hlp in _S}
TRACKERS_KEY = "trackers"      # the only list setting: tracker URLs (trackers.tracker_problem, ≤ trackers.TRACKERS_MAX)
CHOICES = {"peer_transport": ("both", "utp", "tcp"),        # str settings with a fixed list of values: a <select> in the
           "encryption": ("prefer", "plain", "require")}   # panel (the first one is the default)
OBSOLETE = ("engine",)          # settings of older versions, ignored without a warning (5.0: one engine)


def max_budget(container_mb, ai=False):
    """The largest memory budget (= install.sh max_budget): 60 % of the machine / container (minus ~768 MB for a local AI
    model). The rest is file cache, the kernel and headroom below the hard limit (a budget next to it acts too late)."""
    t = int(container_mb) - (768 if ai else 0)
    return max(128, t * 60 // 100)
LIVE = tuple(k for k, s in SPEC.items() if s["apply"] == "live")
GROUPS = tuple(dict.fromkeys(s["group"] for s in SPEC.values()))


class SettingError(ValueError):
    pass


def check(key, value, limits=None):
    """(value converted to its type, None) or (None, message). limits = {key: max} narrows a maximum (e.g. memory).
    Returns the problem as a value (no exception): the admin API shows these messages as they are."""
    s = SPEC.get(key)
    if s is None:
        return None, f"unknown setting: {key}"
    t = s["type"]
    if t is list:
        return _check_list(key, value)
    if t is bool:
        if isinstance(value, bool):
            return value, None
        if str(value).strip().lower() in ("1", "true", "yes", "y", "on"):
            return True, None
        if str(value).strip().lower() in ("0", "false", "no", "n", "off"):
            return False, None
        return None, f"{key}: expected true/false"
    if t is str:
        v = str(value).strip()
        if key in CHOICES and v not in CHOICES[key]:
            return None, f"{key}: one of {', '.join(CHOICES[key])}"
        if key == "host":
            try:
                ipaddress.ip_address(v)
            except ValueError:
                return None, f"{key}: an IP address (0.0.0.0, ::, 127.0.0.1…)"
        return v, None
    try:
        if isinstance(value, bool):
            raise ValueError
        v = t(str(value).strip()) if t is int else float(value)
        if t is int and isinstance(value, float) and value != int(value):
            raise ValueError
    except (TypeError, ValueError):
        return None, f"{key}: expected a {'whole ' if t is int else ''}number"
    if v != v:                                                      # NaN
        return None, f"{key}: expected a number"
    hi = s["max"]
    if limits and key in limits and limits[key] is not None:
        hi = min(hi, limits[key])
    if v < s["min"] or v > hi:
        return None, f"{key}: between {s['min']} and {hi}"
    if key == "mem_budget" and 0 < v < 128:
        return None, "mem_budget: 0 (automatic) or at least 128 MB"
    if key == "purge_dead_days" and 0 < v < 14:
        return None, "purge_dead_days: 0 (never) or at least 14 days"
    return (round(v, 3) if t is float else v), None


def _check_list(key, value):
    """The tracker list: a list of URLs or one string separated by commas, spaces or new lines (tools.py settings set)."""
    from trackers import TRACKERS_MAX, tracker_problem
    items = value.replace(",", " ").split() if isinstance(value, str) else value
    if not isinstance(items, (list, tuple)):
        return None, f"{key}: a list of URLs expected"
    urls = []
    for u in items:
        if not isinstance(u, str):
            return None, f"{key}: a list of URLs expected"
        u = u.strip()
        err = tracker_problem(u)
        if err:
            return None, f"{key}: {err}"
        if u in urls:
            return None, f"{key}: {u} is twice in the list"
        urls.append(u)
    if not urls:
        return None, f"{key}: keep at least one tracker (Batch scrape packets / s = 0 stops asking them)"
    if len(urls) > TRACKERS_MAX:
        return None, f"{key}: at most {TRACKERS_MAX} trackers"
    return urls, None


def validate(key, value, limits=None):
    """The value converted to its type, or SettingError (see check)."""
    v, err = check(key, value, limits)
    if err:
        raise SettingError(err)
    return v


def consistency_problem(values):
    """Cross-checks of a full set of values (ports must differ): the problem as a message, or None."""
    ports = [(k, values.get(k)) for k in ("web_port", "dht_port", "ai_port") if values.get(k) is not None]
    seen = {}
    for k, p in ports:
        if p in seen:
            return f"{k} and {seen[p]} must be different ports"
        seen[p] = k
    sh, sm = values.get("refresh_share"), values.get("refresh_share_max")
    if sh is not None and sm is not None and sm < sh:
        return "refresh_share_max must be at least refresh_share"
    return None


def check_consistency(values):
    err = consistency_problem(values)
    if err:
        raise SettingError(err)


def load(data_dir):
    """The settings saved in the panel ({key: value}); unknown or invalid entries are ignored (and logged)."""
    raw = load_json(os.path.join(data_dir, FILE), {})
    out = {}
    for k, v in (raw.get("values", {}) if isinstance(raw, dict) else {}).items():
        if k in OBSOLETE:
            continue
        try:
            out[k] = validate(k, v)
        except SettingError as e:
            log.warning("settings.json: %s (ignored)", e)
    return out


def save(data_dir, values):
    clean = {k: validate(k, v) for k, v in values.items()}
    atomic_write(os.path.join(data_dir, FILE), {"values": clean, "saved_at": int(time.time())})
    return clean


def apply_to_args(args, values):
    """Startup: panel values over the command-line options. Returns {key: unit value} of what was overridden."""
    unit = {}
    for k, v in values.items():
        dest = SPEC[k]["dest"]
        if dest and hasattr(args, dest):
            old = getattr(args, dest)
            if old != v:
                unit[k] = old
                setattr(args, dest, v)
    return unit


def unit_values(args):
    """{key: value} of the service options as given on the command line (before the panel)."""
    return {k: getattr(args, s["dest"]) for k, s in SPEC.items() if s["dest"] and hasattr(args, s["dest"])}


def shell_lines(values):
    """install.sh: KEY=value lines for the installer variables (validated, no shell syntax possible)."""
    out = []
    for k, v in sorted(values.items()):
        env = SPEC[k]["env"]
        v = validate(k, v)
        if env and (SPEC[k]["type"] is not str or all(c.isalnum() or c in ".:-_" for c in v)):
            out.append(f"{env}={str(v).lower() if isinstance(v, bool) else v}")
    return out


# ------------------------------------------------------------------ admin password (hash in the data directory)
def _pwd_path(data_dir):
    return os.path.join(data_dir, PWD_FILE)


def password_hash(pw, salt=None, it=PBKDF2_ITER):
    salt = salt or os.urandom(16).hex()
    return f"pbkdf2_sha256${it}${salt}${hashlib.pbkdf2_hmac('sha256', pw.encode(), salt.encode(), it).hex()}"


def check_hash(stored, pw):
    try:
        _algo, it, salt, h = stored.split("$")
        return hmac.compare_digest(password_hash(pw, salt, int(it)).split("$")[3], h)
    except (ValueError, AttributeError):
        return False


def read_password_hash(data_dir):
    try:
        with open(_pwd_path(data_dir)) as f:
            v = f.read().strip()
        return v if v.startswith("pbkdf2_sha256$") else None
    except OSError:
        return None


def password_problem(pw):
    """What is wrong with a new panel password (a message), or None."""
    return f"the password needs at least {PWD_MIN} characters" if len(pw) < PWD_MIN else None


def set_password(data_dir, pw):
    err = password_problem(pw)
    if err:
        raise SettingError(err)
    path = _pwd_path(data_dir)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(password_hash(pw) + "\n")
    os.replace(tmp, path)
    return read_password_hash(data_dir)


def clear_password(data_dir):
    try:
        os.remove(_pwd_path(data_dir))
        return True
    except FileNotFoundError:
        return False


# ------------------------------------------------------------------ auto-tune log
def log_autotune(data_dir, entry, keep=200):
    path = os.path.join(data_dir, AUTOTUNE_LOG)
    lines = read_autotune(data_dir, keep - 1)
    lines.append(entry)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for e in lines:
            f.write(json.dumps(e, ensure_ascii=False, separators=(",", ":")) + "\n")
    os.replace(tmp, path)


def read_autotune(data_dir, n=200):
    out = []
    try:
        with open(os.path.join(data_dir, AUTOTUNE_LOG), encoding="utf-8") as f:
            for line in f:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass
    except OSError:
        pass
    return out[-n:] if n > 0 else []


# ------------------------------------------------------------------ runtime (the running service)
DEFAULTS = {"autotune": False, "ai_port": 8091, "ai_threads": 1, "compact_auto_pct": 10, "compact_hour": 4}
AI_UNIT = "/etc/systemd/system/torrent-search-ai.service"


def ai_unit_values(path=AI_UNIT):
    """Port and threads of the installed local AI model server (its unit is world-readable), or {}."""
    import re
    try:
        with open(path) as f:
            ex = next((ln for ln in f if ln.startswith("ExecStart=")), "")
    except OSError:
        return {}
    out = {}
    m = re.search(r"--port\s+(\d+)", ex)
    if m:
        out["ai_port"] = int(m.group(1))
    m = re.search(r"\s-t\s+(\d+)", ex)
    if m:
        out["ai_threads"] = int(m.group(1))
    return out


class Manager:
    """Settings of the running service: panel values over the unit's, applied live where possible.
    unit = {key: value from the command line}; running = {key: value this process started with};
    hooks = {"crawler": fn, "scraper_pps": fn(pps), "guard": fn, "store": fn} (callables, may return None)."""

    def __init__(self, data_dir, unit, running=None, hooks=None, ai_unit=None):
        self.dir = data_dir
        self.unit = dict(unit or {})
        self.unit.update(ai_unit if ai_unit is not None else ai_unit_values())
        self.values = load(data_dir)
        self.running = dict(running or {})
        self.hooks = hooks or {}
        self.notes = []                                  # startup notes for the panel (e.g. web port fallback)

    def effective(self, key):
        if key in self.values:
            return self.values[key]
        if key in self.unit:
            return self.unit[key]
        return DEFAULTS.get(key)

    def all_effective(self):
        return {k: self.effective(k) for k in SPEC}

    def limits(self):
        try:
            from memguard import memory_limit_mb
            lim = memory_limit_mb(skip_own=True)
        except Exception:
            lim = None
        return {"mem_budget": max_budget(lim) if lim else None}

    def _hook(self, name):
        fn = self.hooks.get(name)
        try:
            return fn() if fn else None
        except Exception:
            return None

    def apply_live(self, key, value):
        """Applies one live setting to the running objects."""
        if SPEC[key]["apply"] != "live":
            return False
        if key == "queue_max":
            st = self._hook("store")
            if st is not None:
                st.queue_max = int(value)
        elif key == "mem_budget":
            g = self._hook("guard")
            if g is not None:
                from memguard import auto_budget_mb
                g.auto = not value
                g.budget = int(value) if value else auto_budget_mb()
        elif key == "purge_dead_days":
            st = self._hook("store")
            if st is not None:
                st.purge_dead_days = int(value)
        elif key in ("rescan_batch", "rescan_refill_s"):
            st = self._hook("store")
            if st is not None:
                st.set_rescan(**{key: int(value)})
        elif key.startswith("scan_") and key.endswith("_h"):
            st = self._hook("store")
            if st is not None:
                st.set_intervals({key: int(value)})
        elif key == "failed_retry_h":
            st = self._hook("store")
            if st is not None:
                st.set_failed_retry(value)
        elif key == "rules_scan_rate":
            st = self._hook("store")
            if st is not None:
                st.hidden.rate = int(value)
        elif key == "getpeers_share":
            st = self._hook("store")
            if st is not None:
                st.getpeers_share = float(value)
        elif key == "batch_scrape_pps":
            fn = self.hooks.get("scraper_pps")
            if fn:
                fn(float(value))
        elif key in ("autotune", "compact_auto_pct", "compact_hour"):
            pass                                         # read where they are used (advisor, _flusher)
        elif key == TRACKERS_KEY:
            from textutil import set_magnet_trackers
            set_magnet_trackers(configured=value)
            cr = self._hook("crawler")
            if cr is not None and hasattr(cr, "apply_setting"):
                cr.apply_setting(key, list(value))
            sc = self._hook("scraper")
            if sc is not None:
                sc.refresh_trackers()
        else:
            cr = self._hook("crawler")
            if cr is not None and hasattr(cr, "apply_setting"):
                cr.apply_setting(key, value)
        return True

    def problem(self, changes):
        """The first thing update() would refuse in `changes` (a message), or None: same checks, no exception."""
        lim = self.limits()
        clean = {}
        for k, v in (changes or {}).items():
            val, err = check(k, v, lim)
            if err:
                return err
            clean[k] = val
        merged = self.all_effective()
        merged.update(clean)
        return consistency_problem(merged)

    def update(self, changes, who="panel"):
        """Validates EVERYTHING first (nothing is saved if one value is wrong), saves, applies the live ones.
        Returns {"applied": [...], "restart": [...], "installer": [...]}."""
        lim = self.limits()
        clean = {k: validate(k, v, lim) for k, v in (changes or {}).items()}
        merged = self.all_effective()
        merged.update(clean)
        check_consistency(merged)
        self.values.update(clean)
        save(self.dir, self.values)
        out = {"applied": [], "restart": [], "installer": []}
        for k, v in clean.items():
            ap = SPEC[k]["apply"]
            if ap == "live":
                self.apply_live(k, v)
                out["applied"].append(k)
            elif ap == "restart":
                out["restart"].append(k)
            else:
                out["installer"].append(k)
        if clean:
            log.info("settings changed (%s): %s", who, ", ".join(f"{k}={v}" for k, v in clean.items()))
        return out

    def reset(self, keys):
        """Back to the unit's value (the panel value is forgotten)."""
        keys = [k for k in keys if k in SPEC]
        for k in keys:
            self.values.pop(k, None)
        save(self.dir, self.values)
        for k in keys:
            if SPEC[k]["apply"] == "live":
                self.apply_live(k, self.effective(k))
        return keys

    def pending_restart(self):
        return [k for k, s in SPEC.items() if s["apply"] == "restart" and k in self.running
                and self.effective(k) != self.running[k]]

    def describe(self):
        rows = []
        lim = self.limits()
        for k, s in SPEC.items():
            src = "panel" if k in self.values else "unit" if k in self.unit else "default"
            hi = s["max"]
            if lim.get(k) is not None:
                hi = min(hi, lim[k])
            rows.append({"key": k, "label": s["label"], "help": s["help"], "group": s["group"], "apply": s["apply"],
                         "type": s["type"].__name__, "min": s["min"], "max": hi, "env": s["env"],
                         "choices": list(CHOICES.get(k, ())) or None,
                         "value": self.effective(k), "source": src, "unit_value": self.unit.get(k, DEFAULTS.get(k)),
                         "running": self.running.get(k),
                         "pending": s["apply"] == "restart" and k in self.running and self.effective(k) != self.running[k]})
        return rows
