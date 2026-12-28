"""OwnEngine: the crawler engine (asyncio, one event loop per worker process).

The worker contract (see shards.py): Engine(store, cfg), run(), stop(), _start_job(ih, kind), jobs, live, tracker_stats,
brake, apply_setting(), set_memory_pressure(), snapshot(), and self._tick(now) once per loop iteration. The store is the
worker's RemoteStore.

A probe ("fetch": get the metadata; "refresh": re-measure the swarm) records the per-source breakdown (trackers'
scrapes, DHT addresses, peers reached by connecting: cs / cp / ci) and why it failed:
  1. scrape every tracker (batched per tick) and announce to the UDP ones with our port (peers to connect to, and
     peers behind NAT learn our address; "stopped" at the end);
  2. iterative get_peers in our own DHT node (nothing announced);
  3. connect (uTP first, TCP when uTP gets no answer; MSE first, plain if refused) to: who announced it to us, who the
     main process knows, DHT, tracker and PEX peers; read have_all / bitfield (seeder or not) and fetch the info
     dictionary with ut_metadata (SHA-1 checked).
cp / ci are distinct peers reached during the probe. Incoming TCP and uTP connections for a running probe count too.
"""
import asyncio
import errno
import heapq
import logging
import os
import random
import socket
import struct
import threading
import time
from collections import Counter, OrderedDict, deque

from sysload import CpuMeter, LoopBrake
from textutil import summarize_files
from trackers import DEFAULT_TRACKERS, DHT_SCRAPE_URL

from . import krpc, peerwire, utp
from . import trackers as trk
from .bencode import decode, encode

log = logging.getLogger("pyengine")

TICK = 0.05
BOOTSTRAP = [("router.bittorrent.com", 6881), ("router.utorrent.com", 6881), ("dht.transmissionbt.com", 6881),
             ("dht.libtorrent.org", 25401)]
NODES_MAX = 30_000
NODE_MAX_FAILS = 3               # a node that answered BEP 51 before is forgotten after this many queries in a row unanswered
# BEP 51 sampling (5.4): most DHT nodes do not implement sample_infohashes. A node that answers it is kept and asked again
# when its `interval` is over, before any new node; a new node gets ONE query (no answer or an error answer = forgotten).
# New nodes are taken by client ("v" of their DHT answers, e.g. "LT 2.0"): the client with the best answer rate first,
# BEP51_EXPLORE of the queries to a random client so the rates stay current.
BEP51_TAGS_MAX = 64              # clients whose answer rate is learnt (the rest share the tag "*")
BEP51_EXPLORE = 0.1
BEP51_SAVED = 5000               # nodes that answered, saved with the DHT state (asked again soon after a restart)
DHT_CONNECT_MAX = 60
META_T_BUCKETS = (10, 20, 30, 45, 60, 90)
TIMEOUT_MIN, TIMEOUT_MARGIN, TIMEOUT_SAMPLES = 30, 1.5, 100
MAX_FILES_KEPT = 5000
# own engine
JOB_CONNS = 12                   # connections one probe may have open or opening at once
JOB_ATTEMPTS = 100               # connection attempts per probe
META_FETCHERS = 2                # peers asked for the metadata at once (the others only report their bitfield)
CONNECT_TIMEOUT = 7.0
SESSION_MAX = 40.0
# 5.6: a fetch looks the DHT up again (cfg relookup_s, fetch_lookups lookups in all) when nothing is left to try, and ends
# once nothing is left to try for cfg fetch_idle_end_s (lookups done, nothing queued, open or connected) instead of waiting
# for its timeout: in production nearly all of the fetch slot time went to probes waiting for nothing.
RELOOKUP_S, FETCH_LOOKUPS, FETCH_IDLE_END_S = 20, 2, 5
BEP51_ROTATE = 3                 # 5.6: answers in a row without a new hash that make a node replaceable (cfg bep51_rotate)
STATUS_WAIT = 4.0                # s a connected peer is kept to learn whether it is a seeder
SETTLE_MIN_S = 6.0               # connecting time a probe keeps after the DHT lookup / trackers answered (uTP head start + TCP)
PEX_WAIT = 3.0                   # s a peer that speaks ut_pex is kept (its first PEX message comes ~1 s after the handshake)
PEX_MAX = 200                    # PEX peers queued per probe
DEAD_PEER_MIN = 30               # 5.5: minutes an address that did not connect (timeout / refused) is skipped by every probe
DEAD_PEERS_MAX = 200_000         # addresses remembered (total for all workers: shards.SPLIT_KEYS splits it)
DEAD_ERRNOS = (errno.ECONNREFUSED, errno.EHOSTUNREACH)   # connect errors that say the peer is gone (not EMFILE, ENETUNREACH…)
TRANSPORTS = ("both", "utp", "tcp")   # 5.7: cfg peer_transport (uTP first + TCP after tcp_after_s / uTP only / TCP only)
DHT_OTHER = {"dropped": "dht_q_in_dropped", "ignored": "dht_q_in_ignored", "timeouts": "dht_q_timeouts",   # node.stats → counters
             "cancelled": "dht_q_cancelled", "bad_marked": "dht_bad_marked", "bad_skipped": "dht_q_skipped_bad",
             "lookup_early": "dht_lookups_early",                                                          # (5.8)
             "first_asked": "origin_asked", "first_gave": "origin_gave", "first_only": "origin_only"}      # (5.10)
LOOKUP_ENOUGH = 3                     # 5.8: a metadata probe's get_peers lookup ends once this many nodes gave peers (0 = off)
AFTER_META_CONNS = 5                  # 5.15: new connections a metadata probe may still open once it has the metadata
GOOD_PEERS_MAX = 60_000               # 5.15: addresses that completed a handshake, tried first (total: shards.SHARED_CAPS)
DHT_FULL_ALL = 16                     # cfg dht_full_nodes: workers whose DHT node answers others (the rest are read-only, BEP 43)


def _now():
    return time.time()


def dead_error(err):
    """True for a peerwire connect error that says the address does not answer: a timeout, refused, no route to it."""
    if not err.startswith("connect: "):
        return False
    return err.startswith("connect: Timeout") or any(err.startswith(f"connect: [Errno {n}]") for n in DEAD_ERRNOS)


def fail_kind(err):
    """Why an outgoing session that never connected failed (5.7, counter conn_fail_<kind>): timeout, refused, unreachable,
    other. err is peerwire's Session.error ("connect: …")."""
    if err.startswith("connect: Timeout"):
        return "timeout"
    if err.startswith(f"connect: [Errno {errno.ECONNREFUSED}]") or "refused" in err.lower():
        return "refused"
    if any(err.startswith(f"connect: [Errno {n}]") for n in (errno.EHOSTUNREACH, errno.ENETUNREACH)):
        return "unreach"
    return "other"


peer_key = krpc.addr_key        # an address as one int (5.6; shared with the DHT node's unresponsive nodes since 5.8)


def hs_fail_kind(err):
    """Why a connection that opened gave no BitTorrent handshake (5.15): timeout | closed | torrent (another one) | other."""
    e = str(err or "")
    if e.startswith("TimeoutError"):
        return "timeout"
    if e.startswith("PeerError: other torrent"):
        return "torrent"
    if e.startswith(("IncompleteReadError", "Connection", "BrokenPipe")):
        return "closed"
    return "other"


def client_tag(v):
    """The client of a DHT node from the "v" of its messages (BEP 5: 2 letters + 2 version bytes), e.g. "LT 2.0";
    "?" without one. Only ASCII letters and numbers come out of it (it is logged)."""
    if not isinstance(v, bytes) or len(v) < 2 or not v[:2].isalpha() or not v[:2].isascii():
        return "?"
    return f"{v[:2].decode('ascii')} {v[2]}.{v[3]}" if len(v) >= 4 else v[:2].decode("ascii")


class Job:
    """One probe, also the object peerwire sessions report to."""

    def __init__(self, eng, ih, kind, timeout):
        self.eng = eng
        self.ih = ih
        self.ih_bytes = bytes.fromhex(ih)
        self.kind = kind
        self.started = _now()
        self.deadline = self.started + timeout
        self.finish_at = None
        self.settle_at = 0.0            # DHT lookup done / tracker answers / metadata in: may end once connections settle
        self.finished = False
        self.saved = self.md = False
        self.seeds = self.peers = 0
        self.scrape_asked = self.scrape_n = 0
        self.scrape_ok = False
        self.tr = {}
        self.bf_sd = self.bf_pe = None  # BEP 33: OR of the seed / peer Bloom filters the DHT answered with
        self.announced = []             # trackers that took our announce ("stopped" at the end)
        self.dht_ips = set()
        self.origin = None              # DHT node whose BEP 51 sample brought the hash: asked first (5.10)
        self.origin_peers = set()       # (ip, port) it gave us
        self.peer_ips = set()           # (ip, port) with the handshake done (any role)
        self.seed_ips = set()           # (ip, port) seeders
        self.cand = set()               # every candidate address (why a probe failed)
        self.queue = deque()            # addresses to connect to
        self.tried = set()
        self.attempts = 0
        self.dht_conn = 0
        self.tasks = set()
        self.open = 0                   # connections open or opening
        self.sessions = {}              # (ip, port) -> peerwire.Session (handshaken)
        self.fetchers = set()
        self.info_bytes = None
        self.num_pieces = 0
        self.lookups = 0
        self.lookup_task = None
        self.lookup_more = None         # 5.15: future of a paused lookup (enough nodes gave peers); resolved = go on
        self.resumed = False            # its lookup went on after the first peers failed
        self.after_meta = 0             # connections opened with the metadata already in hand
        self.t_conn = {}                # session -> when its handshake finished
        self.no_utp = set()             # (ip, port) that ignored a uTP SYN: TCP directly
        self.pex_n = 0                  # PEX peers queued
        self.active = set()             # sessions handshaken and not closed yet (incoming ones too: they do not count in open)
        self.idle_at = 0.0              # since when nothing is left to try (fetch_idle_end_s)

    # ------------------------------------------------------------- candidates
    def add_peers(self, peers, front=False, counter=None):
        n = 0
        for ip, port in peers:
            a = (ip, int(port))
            if a in self.cand or not self.eng._peer_ok(ip) or not 0 < a[1] < 65536:
                continue
            self.cand.add(a)
            if front or self.eng.is_good(a):
                self.queue.appendleft(a)
            else:
                self.queue.append(a)
            n += 1
        if n and counter:
            self.eng.store.counters[counter] += n
        return n

    # ------------------------------------------------------------- peerwire callbacks
    def note(self, key):
        """A connection event counted as it is (peerwire: conn_tcp_joined, conn_mse_retry)."""
        self.eng.store.counters[key] += 1

    def on_transport(self, s, kind, ok):
        if ok:
            self.eng.live_c[kind + "_ok"] += 1
        if not s.incoming:
            self.eng.store.counters[f"conn_{kind}_{'ok' if ok else 'fail'}"] += 1

    def on_pex(self, s, peers):
        c = self.eng.store.counters
        c["pex_msgs"] += 1
        fresh = [p for p in peers if self.eng._peer_ok(p[0])]
        c["pex_peers"] += len(fresh)
        if self.finished or not fresh:
            return
        ps = self.eng.store.peers
        if getattr(ps, "enabled", False):
            for ip, port in fresh:
                ps.note(self.ih, ip, port, -1, "", "x")
        room = PEX_MAX - self.pex_n
        if room > 0:
            self.pex_n += self.add_peers(fresh[:room], counter="pex_connects")

    def on_connected(self, s):
        self.active.add(s)
        if not s.incoming:                                 # an incoming one comes from a port nobody listens on
            self.eng.mark_good((s.ip, s.port))
        self.peer_ips.add((s.ip, s.port))
        self.sessions[(s.ip, s.port)] = s
        self.t_conn[s] = self.eng.loop.time()
        self.eng.live_c["handshakes"] += 1
        if s.encrypted:
            self.eng.live_c["encrypted"] += 1
        # 5.7: handshakes by direction and encryption (Analytics → Connections)
        self.eng.store.counters[f"hs_{'in' if s.incoming else 'out'}_{'mse' if s.encrypted else 'plain'}"] += 1

    def may_connect(self):
        """Is there an address to try and room for it? 5.15: a metadata probe that already has the metadata opens at most
        after_meta_conns more (they only measure the new torrent's health; its first re-scan does it in full)."""
        if not self.queue or self.attempts >= JOB_ATTEMPTS:
            return False
        cap = int(self.eng.cfg.get("after_meta_conns", AFTER_META_CONNS))
        return self.kind != "fetch" or self.info_bytes is None or cap >= JOB_ATTEMPTS or self.after_meta < cap

    def lookup_over(self):
        """The DHT lookup ended, or is paused with enough nodes heard."""
        return self.lookup_task is None or self.lookup_task.done() or self.lookup_more is not None

    def meta_known(self):
        """Metadata in hand, or a re-scan that already knows the number of pieces (seeders told by their bitfield)."""
        return self.info_bytes is not None or (self.kind == "refresh" and self.num_pieces > 0)

    def want_metadata(self, s):
        if self.meta_known() or self.finished:
            return False
        if len(self.fetchers) >= META_FETCHERS and s not in self.fetchers:
            return False
        self.fetchers.add(s)
        return True

    def meta_released(self, s, bad=False):
        self.fetchers.discard(s)
        if bad:
            self.eng.store.counters["own_meta_bad"] += 1
        if self.info_bytes is None:                       # let a waiting peer try
            for o in list(self.sessions.values()):
                if o is not s and not o.fetching and not o.meta_bad and o.ut_id:
                    o._maybe_fetch()
                    if o.fetching:
                        break

    def on_metadata(self, s, blob):
        self.fetchers.discard(s)
        if self.info_bytes is not None or self.finished:
            return
        try:
            info = decode(blob)
            if not isinstance(info, dict):
                raise ValueError("not a dict")
        except ValueError:
            self.eng.store.counters["own_meta_bad"] += 1
            return
        self.info_bytes = blob
        if self.kind == "fetch" and self.resumed:
            self.eng.store.counters["metadata_ok_resumed"] += 1
        if self.kind == "fetch" and (s.ip, s.port) in self.origin_peers:
            self.eng.store.counters["metadata_ok_origin"] += 1
        self.num_pieces = _num_pieces(info)
        self.eng._on_metadata(self, info)

    def release(self, s, now):
        """May this session close? Once its role is known (or it had time to tell) and it is not fetching."""
        if s.fetching:
            return False
        age = now - self.t_conn.get(s, now)
        told = s.have_all or s.have_none or s.bits is not None
        if s.pex and not s.pex_msgs and age < PEX_WAIT and self.pex_n < PEX_MAX:
            return False                                   # its peer list is on the way
        if self.meta_known():
            return told or age > STATUS_WAIT
        if s.meta_bad or (not s.ut_id and age > STATUS_WAIT):
            return told or age > STATUS_WAIT
        return False                                       # may still give us the metadata

    def on_closed(self, s, connected):
        self.fetchers.discard(s)
        self.active.discard(s)
        eng = self.eng
        if not connected and s.error.startswith("connect: Timeout"):
            eng.live_c["connect_timeouts"] += 1
        if not connected and not s.incoming:
            # 5.7: how outgoing sessions end without a BitTorrent handshake (Analytics → Connections)
            if s.transport:
                key = "conn_hs_fail"                       # the connection opened, the handshake did not happen
                eng.store.counters["conn_hs_" + hs_fail_kind(s.error)] += 1
            elif not s.error:
                key = "conn_cancelled"                     # the probe ended while it was connecting
            else:
                key = "conn_fail_" + fail_kind(s.error)
            eng.store.counters[key] += 1
            if dead_error(s.error):
                eng.mark_dead((s.ip, s.port))
        if s.stream is not None and s.transport != "utp":   # uTP datagrams are counted by the Mux
            eng.traffic_rx += s.stream.rx
            eng.traffic_tx += s.stream.tx

    # ------------------------------------------------------------- result
    def roles(self):
        """(ip, port) -> 1 seeder / 0 leecher / -1 unknown, for every peer reached."""
        out = {}
        for a, s in self.sessions.items():
            r = s.seeder(self.num_pieces)
            out[a] = 1 if r else (0 if r is False else -1)
        return out

    def detail(self, now):
        tr = [{"u": u, **v} for u, v in self.tr.items()]
        est = self.dht_estimate()
        if est is not None:                 # stored like a tracker's scrape (same breakdown format, readable by 5.1)
            tr.append({"u": DHT_SCRAPE_URL, "s": est[0], "l": est[1]})
        return {"at": int(now),
                "tr": tr,
                "cs": len(self.seed_ips), "cp": len(self.peer_ips - self.seed_ips), "ci": len(self.peer_ips),
                "dht": len(self.dht_ips), "md": int(self.md)}

    def dht_estimate(self):
        """(seeders, other peers) the DHT reports for the torrent (BEP 33 filters), or None if no node sent them."""
        if self.bf_sd is None:
            return None
        return krpc.bloom_estimate(self.bf_sd), krpc.bloom_estimate(self.bf_pe)


def _num_pieces(info):
    p = info.get(b"pieces")
    if isinstance(p, bytes) and p:
        return len(p) // 20
    pl = info.get(b"piece length")
    total = sum(sz for _p, sz in _files(info))
    return (total + pl - 1) // pl if isinstance(pl, int) and pl > 0 else 0


def _s(v):
    return v.decode("utf-8", "replace") if isinstance(v, bytes) else ""


def _files(info):
    """(path, size) of the real files (padding files left out), multi-file paths under the torrent's name."""
    name = _s(info.get(b"name.utf-8") or info.get(b"name"))
    fl = info.get(b"files")
    if isinstance(fl, list):
        for f in fl:
            if not isinstance(f, dict):
                continue
            ln = f.get(b"length")
            if not isinstance(ln, int) or ln < 0:
                continue
            attr = f.get(b"attr")
            if isinstance(attr, bytes) and b"p" in attr:
                continue
            parts = f.get(b"path.utf-8") or f.get(b"path")
            if not isinstance(parts, list):
                continue
            path = "/".join(_s(x) for x in parts if isinstance(x, bytes))
            yield (name + "/" + path if name else path), ln
        return
    ln = info.get(b"length")
    if isinstance(ln, int) and ln >= 0:
        yield name, ln
        return
    tree = info.get(b"file tree")                          # BitTorrent v2 only (hybrid torrents have "files" too)
    if isinstance(tree, dict):
        stack = [((name,) if name else (), tree)]
        n = 0
        while stack and n < 1_000_000:
            pre, node = stack.pop()
            for k, v in node.items():
                if not isinstance(v, dict):
                    continue
                if k == b"" and isinstance(v.get(b"length"), int):
                    n += 1
                    yield "/".join(pre), v[b"length"]
                else:
                    stack.append((pre + (_s(k),), v))


def extract(info):
    """The torrent's searchable fields from its info dictionary (what Store.save_torrent takes)."""
    name = _s(info.get(b"name.utf-8") or info.get(b"name")) or "?"
    total = [0]

    def gen():
        for p, sz in _files(info):
            total[0] += sz
            yield p, sz
    files, n_files, category, exts = summarize_files(gen(), name, MAX_FILES_KEPT)
    pl = info.get(b"piece length")
    return {"name": name, "size": total[0], "files": files, "file_count": n_files, "category": category, "exts": exts,
            "piece_length": pl if isinstance(pl, int) else 0, "created": 0, "comment": "", "created_by": "",
            "private": info.get(b"private") == 1, "trackers": []}


class OwnEngine(threading.Thread):
    worker_index, worker_count = 0, 1

    def __init__(self, store, cfg=None):
        super().__init__(daemon=True, name="pyengine")
        c = {"port": 6881, "max_probes": 60, "probe_timeout": 90, "adaptive_timeout": True, "health_window": 18,
             "refresh_window": 20, "sample_qps": 10, "connection_speed": 30, "connections_limit": 3000,
             "nopeer_giveup": 30, "bep51_buffer": 2000, "use_trackers": True, "probe_trackers": False, "refresh": True,
             "relookup_s": RELOOKUP_S, "fetch_lookups": FETCH_LOOKUPS, "fetch_idle_end_s": FETCH_IDLE_END_S,
             "bep51_rotate": BEP51_ROTATE,
             "peer_transport": "both", "tcp_after_s": peerwire.UTP_HEADSTART,
             "dht_full_nodes": DHT_FULL_ALL, "dht_in_qps": krpc.IN_QPS_MAX,
             "dht_bad_min": krpc.BAD_MIN, "dht_bad_max": krpc.BAD_MAX, "lookup_enough": LOOKUP_ENOUGH,
             "lookup_resume": True, "after_meta_conns": AFTER_META_CONNS, "good_peers_max": GOOD_PEERS_MAX,
             "encryption": "prefer", "ask_origin": True,
             "utp": True,
             "bootstrap": None, "allow_private": False, "state_file": os.path.join(store.dir, "dht_state.bin")}
        c.update(cfg or {})
        c["trackers"] = list(c.get("trackers") or DEFAULT_TRACKERS)
        self.cfg, self.store = c, store
        base, fname = os.path.split(c["state_file"])
        self.state_file = os.path.join(base, fname.replace("dht_state", "dht_own", 1))
        self.stop_evt = threading.Event()
        self.jobs = {}
        self.by_bytes = {}
        self.known_nodes = {}             # (ip, port) -> [due, fails, tag, answered, stale]; see BEP51_*
        self.node_heap = []               # (due, addr) of the nodes that answered sample_infohashes
        self.fresh = {}                   # tag -> deque of new nodes not asked yet
        self.tag_stats = {}               # tag -> [new nodes asked, of them answered]
        self.live = {}
        self.live_c = Counter()           # running totals: tcp_ok, utp_ok, handshakes, encrypted, connect_timeouts, incoming_*
        self.tracker_stats = {}
        self.error = None
        self.ext_ips = set()
        self.mem_level, self.mem_factor = 0, 1.0
        self.cpu = CpuMeter()
        self.brake = LoopBrake()
        self._meta_dt = deque(maxlen=400)
        self.probe_timeout_now = int(c["probe_timeout"])
        self._tokens = 0.0
        self._tok_t = time.time()
        self._ctokens = 0.0
        self._ctok_t = time.time()
        self.peer_id = peerwire.make_peer_id()
        self.node = self.trk = self.utp = None
        self.loop = None
        self.conns = 0                    # connections open or opening (all probes)
        self.traffic_rx = self.traffic_tx = 0
        self._prev = None
        self._scrape_q = []               # ih_bytes waiting for this tick's batched scrape
        self._bg = set()                  # background tasks (kept referenced)
        self.sample_supported = True
        self.dead_peers = {}              # peer_key(ip, port) -> when it last failed to connect, whole seconds (oldest first)
        self.good_peers = OrderedDict()   # peer_key of the addresses that completed a handshake with us, the latest last
        self.stale_nodes = set()          # answering BEP 51 nodes whose last bep51_rotate answers brought no new hash
        self._dht_seen = Counter()        # node.stats already added to the store counters (dht_q_* deltas, 5.7)

    # ------------------------------------------------------------------ contract
    def stop(self):
        self.stop_evt.set()

    def _tick(self, now):
        """Replaced by shards.Link.tick in a worker."""

    def run(self):
        try:
            asyncio.run(self._main())
        except Exception as e:
            self.error = f"own engine stopped: {type(e).__name__}: {e}"
            log.exception(self.error)

    def max_probes_now(self):
        return int(self.cfg["max_probes"] * self.mem_factor * self.brake.factor)

    def set_memory_pressure(self, level):
        level = max(0, min(int(level), 2))
        self.mem_level, self.mem_factor = level, (1.0, 0.5, 0.0)[level]
        self.live["memory_level"] = level

    def apply_setting(self, key, value):
        self.cfg[key] = value
        if key == "probe_timeout":
            self._update_timeout()
        elif key in ("dht_full_nodes", "dht_in_qps", "dht_bad_min", "dht_bad_max"):
            self._apply_dht()

    def _apply_dht(self):
        """5.7: the DHT node of workers ≥ dht_full_nodes is read-only (BEP 43); dht_in_qps caps the queries it answers.
        5.8: dht_bad_min / dht_bad_max = how long and how many nodes that did not answer lookups skip (0 min = off)."""
        nd = self.node
        if nd is None:
            return
        nd.bad_ttl = max(int(self.cfg.get("dht_bad_min", krpc.BAD_MIN) or 0), 0) * 60
        nd.bad_max = max(int(self.cfg.get("dht_bad_max", krpc.BAD_MAX) or 0), 1)
        nd.prune_bad(time.time())
        nd.read_only = self.worker_index >= int(self.cfg.get("dht_full_nodes", DHT_FULL_ALL))
        nd.in_qps_max = max(int(self.cfg.get("dht_in_qps") or krpc.IN_QPS_MAX), 1)
        self.live["dht_read_only"] = nd.read_only

    def _transport(self):
        """(mux or None, use_tcp) for peerwire.connect from cfg peer_transport (cfg utp False = TCP only, as before 5.7)."""
        mode = self.cfg.get("peer_transport", "both")
        if mode not in TRANSPORTS or self.utp is None:
            mode = "both" if self.utp is not None else "tcp"
        if not self.cfg.get("utp", True):
            mode = "tcp"
        return (None if mode == "tcp" else self.utp), mode != "utp"

    # ------------------------------------------------------------------ dead peers (5.5)
    def _dead_ttl(self):
        return float(self.cfg.get("dead_peer_min", DEAD_PEER_MIN) or 0) * 60

    def mark_dead(self, a, now=None):
        """An address that did not connect (timeout, refused, no route): skipped by every probe for dead_peer_min minutes.
        Oldest first in insertion order; the cap (dead_peers_max, this worker's share) drops the oldest."""
        k = peer_key(*a)
        if self._dead_ttl() <= 0 or k is None:
            return
        d = self.dead_peers
        d.pop(k, None)
        d[k] = int(time.time() if now is None else now)
        self.store.counters["dead_peers_marked"] += 1
        self.good_peers.pop(k, None)
        cap = max(int(self.cfg.get("dead_peers_max", DEAD_PEERS_MAX) or 0), 0)
        while len(d) > cap:
            del d[next(iter(d))]

    def is_dead(self, a, now):
        k = peer_key(*a)
        t = self.dead_peers.get(k)
        if t is None:
            return False
        if now - t < self._dead_ttl():
            return True
        del self.dead_peers[k]
        return False

    def mark_good(self, a):
        """An address that completed a BitTorrent handshake: the next probe that finds it as a candidate tries it first."""
        k = peer_key(*a)
        if k is None:
            return
        g = self.good_peers
        g[k] = None
        g.move_to_end(k)
        while len(g) > max(int(self.cfg.get("good_peers_max") or GOOD_PEERS_MAX), 1):
            g.popitem(last=False)

    def is_good(self, a):
        return bool(self.good_peers) and peer_key(*a) in self.good_peers

    def _prune_dead(self, now):
        """Drops expired entries from the old end (every 2 s, with the telemetry); all of them when the setting is 0."""
        d, ttl = self.dead_peers, self._dead_ttl()
        if ttl <= 0:
            d.clear()
            return
        while d:
            k = next(iter(d))
            if now - d[k] < ttl:
                break
            del d[k]

    def _conn_limit(self):
        return max(int((self.cfg.get("connections_limit") or 3000) * (1.0, 0.5, 0.25)[self.mem_level]), 20)

    def _peer_ok(self, ip):
        return bool(ip) and ip not in self.ext_ips and krpc.is_global(ip, self.cfg["allow_private"])

    # ------------------------------------------------------------------ main loop
    async def _main(self):
        loop = self.loop = asyncio.get_running_loop()
        port = int(self.cfg["port"])
        state = self._load_state()
        self.node = krpc.Node(self, state.get("id"), allow_private=self.cfg["allow_private"],
                              stored_torrents=int(self.cfg.get("dht_max_torrents") or krpc.STORED_TORRENTS))
        try:
            await loop.create_datagram_endpoint(lambda: self.node, local_addr=("0.0.0.0", port))
        except OSError as e:
            self.error = f"DHT port {port}/udp: {e}"
            log.error(self.error)
            return
        self.utp = self.node.utp = utp.Mux(self.node.send_raw, self._on_incoming_utp)   # uTP on the DHT socket
        self.utp.start()
        self._apply_dht()
        self.trk = trk.Client(self.peer_id, port, self.cfg["allow_private"])
        await loop.create_datagram_endpoint(lambda: self.trk, local_addr=("0.0.0.0", 0))
        server = None
        try:
            server = await asyncio.start_server(self._on_incoming, "0.0.0.0", port, backlog=128)
        except OSError as e:
            log.warning("peer port %s/tcp not available (%s): no incoming peer connections", port, e)
        log.info("own engine: DHT node %s on port %s (%d nodes from the last run)", self.node.id.hex()[:12], port,
                 len(state.get("nodes", [])))
        self._restore_answering(state.get("bep51", []), time.time())
        for addr in list(self.store.nodes)[:20000]:
            try:
                ip, _, p = addr.rpartition(":")
                self._add_node((ip, int(p)))
            except ValueError:
                pass
        self._spawn(self._dht_bootstrap(state.get("nodes", [])))
        t_stats = t_pt = t_maint = t_state = t_sum = 0.0
        try:
            while not self.stop_evt.is_set():
                t0 = loop.time()
                await asyncio.sleep(TICK)
                lag = max(loop.time() - t0 - TICK, 0.0)
                t_work = time.monotonic()
                now = time.time()
                try:
                    self._service_jobs(now)
                    self._connect_round()
                    self._flush_scrapes()
                    self._sample_nodes(now)
                    self._tick(now)
                    if now - t_stats >= 2:
                        t_stats = now
                        self._prune_dead(now)
                        self.node.prune_bad(now)
                        self._stats(now)
                    if now - t_pt >= 10:
                        t_pt = now
                        self._record_point(now)
                    if now - t_maint >= 30:
                        t_maint = now
                        self._spawn(self._maintain())
                    if now - t_state >= 300:
                        t_state = now
                        self._save_state()
                    if now - t_sum >= 60:
                        t_sum = now
                        self._log_summary()
                except Exception:
                    log.exception("error in the own engine loop")
                self._note_loop((time.monotonic() - t_work) * 1000.0 + lag * 1000.0)
        finally:
            self._save_state()
            for job in list(self.jobs.values()):
                self._close_job(job)
            for t in list(self._bg):
                t.cancel()
            if server is not None:
                server.close()
            self.utp.close()
            self.trk.close()
            if self.node.transport is not None:
                self.node.transport.close()
            await asyncio.sleep(0)

    def _spawn(self, coro):
        t = self.loop.create_task(coro)
        self._bg.add(t)
        t.add_done_callback(self._bg_done)
        return t

    def _bg_done(self, t):
        self._bg.discard(t)
        if not t.cancelled() and t.exception() is not None:
            log.debug("background task: %r", t.exception())

    # ------------------------------------------------------------------ DHT events (krpc.Node -> engine)
    def dht_get_peers(self, ih, addr):
        self.store.add_hash(ih, "get_peers", prio=False)

    def dht_announce(self, ih, ip, port, addr):
        peer = (ip, port) if port and self._peer_ok(ip) else None
        self.store.add_hash(ih, "announce", prio=True, peer=peer)
        job = self.jobs.get(ih)
        if peer and job is not None and not job.finished:
            job.add_peers([peer], front=True, counter="direct_connects")
        self.store.note_peer(ip)
        if peer is not None:
            self.store.peers.note(ih, ip, port, -1, "", "a")

    def dht_node(self, addr, nid, v=None):
        self._add_node(addr, client_tag(v))

    def dht_query_in(self, addr, unsolicited):
        if unsolicited:
            self.live_c["incoming_dht"] += 1

    def dht_external_ip(self, ip):
        if ip not in self.ext_ips:
            self.ext_ips.add(ip)
            log.info("external IP detected: %s (excluded from queries and connections)", ip)

    # ------------------------------------------------------------------ DHT upkeep and BEP 51
    async def _dht_bootstrap(self, saved):
        loop = self.loop
        seeds = [tuple(a) for a in saved][:300]
        boot = self.cfg["bootstrap"] if self.cfg["bootstrap"] is not None else BOOTSTRAP
        for host, port in boot:
            try:
                infos = await asyncio.wait_for(loop.getaddrinfo(host, port, family=socket.AF_INET, type=socket.SOCK_DGRAM), 5)
                seeds.extend(i[4][:2] for i in infos[:2])
            except (OSError, asyncio.TimeoutError):
                pass
        seeds += [a for a in list(self.known_nodes)[:200] if a not in seeds]
        if not seeds:
            return
        futs = [self.node.query(a, "find_node", {b"target": self.node.id}) for a in seeds[:400]]
        await asyncio.gather(*futs, return_exceptions=True)
        await self.node.lookup(self.node.id, "find_node", seeds=seeds[:50], max_queries=150)
        log.info("own engine: DHT bootstrap done, %d nodes in the routing table", len(self.node.table))

    async def _maintain(self):
        node = self.node
        if len(node.table) < 20:
            await self._dht_bootstrap([])
            return
        stale = node.table.stale(time.time(), 16)
        if stale:
            await asyncio.gather(*[node.query(a, "ping") for a in stale], return_exceptions=True)
        if len(self.known_nodes) < self._nodes_max() or self.stale_nodes:
            await node.lookup(os.urandom(20), "find_node", max_queries=60)        # new nodes for BEP 51

    def _nodes_max(self):
        return int(self.cfg.get("bep51_nodes_max") or NODES_MAX)

    def _make_room(self):
        """Pool full: forgets one answering node whose last bep51_rotate answers brought no new hash (5.6), so a new
        node can be tried. False if there is none."""
        rot = int(self.cfg.get("bep51_rotate", BEP51_ROTATE) or 0)
        while self.stale_nodes:
            t = self.stale_nodes.pop()
            e = self.known_nodes.get(t)
            if e is None or not rot or e[4] < rot:
                continue
            self._forget_node(t)
            self.store.counters["bep51_nodes_rotated"] += 1
            return True
        return False

    def _add_node(self, addr, tag="?"):
        """A node for BEP 51 sampling, waiting for its one query among the new nodes of its client (`tag`)."""
        t = (addr[0], int(addr[1]))
        if t in self.known_nodes or t[0] in self.ext_ips or not krpc.is_global(t[0], self.cfg["allow_private"]):
            return
        if not 0 < t[1] < 65536:
            return
        if self.worker_count > 1:
            from shards import node_shard
            if node_shard(f"{t[0]}:{t[1]}", self.worker_count) != self.worker_index:
                return
        if len(self.known_nodes) >= self._nodes_max() and not self._make_room():
            return
        if tag not in self.tag_stats:
            if len(self.tag_stats) >= BEP51_TAGS_MAX:
                tag = "*"
            self.tag_stats.setdefault(tag, [0, 0])
        self.known_nodes[t] = [-1.0, 0, tag, False, 0]
        self.fresh.setdefault(tag, deque()).append(t)
        self.store.note_node(f"{t[0]}:{t[1]}")

    def _restore_answering(self, addrs, now):
        """Nodes that answered BEP 51 before the restart (saved with the DHT state): asked again within 5 minutes."""
        for a in addrs:
            t = (a[0], int(a[1]))
            if (t in self.known_nodes or len(self.known_nodes) >= self._nodes_max() or not 0 < t[1] < 65536
                    or not krpc.is_global(t[0], self.cfg["allow_private"])):
                continue
            due = now + random.uniform(0, 300)
            self.known_nodes[t] = [due, 0, "?", True, 0]
            heapq.heappush(self.node_heap, (due, t))

    def _forget_node(self, t):
        self.stale_nodes.discard(t)
        if self.known_nodes.pop(t, None) is not None:
            self.store.counters["bep51_nodes_evicted"] += 1

    def _tag_rate(self, tag):
        asked, ok = self.tag_stats.get(tag, (0, 0))
        return (ok + 1) / (asked + 2)                 # an unknown client starts at 1/2: it gets tried

    def _next_fresh(self):
        """The next new node to ask: from the client with the best answer rate (BEP51_EXPLORE: any client)."""
        while self.fresh:
            tags = list(self.fresh)
            tag = random.choice(tags) if len(tags) > 1 and random.random() < BEP51_EXPLORE else max(tags, key=self._tag_rate)
            q = self.fresh[tag]
            t = q.popleft()
            if not q:
                del self.fresh[tag]
            e = self.known_nodes.get(t)
            if e is not None and not e[3] and e[0] < 0:
                return t, e
        return None, None

    def _sample_nodes(self, now):
        """BEP 51: spends this tick's sample_infohashes queries (sample_qps per second): first the nodes that answered
        before and whose interval is over, then new nodes (one query each)."""
        if self.node is None or not (self.node_heap or self.fresh):
            return
        qps = float(self.cfg["sample_qps"])
        buf = int(self.cfg.get("bep51_buffer") or 0)
        q = getattr(self.store, "queues", {}).get("other")
        paused = bool(buf and q is not None and len(q) >= buf)
        self.live["bep51_paused"] = paused
        if paused:
            self._tokens, self._tok_t = 0.0, now
            self.store.counters["bep51_paused_ticks"] += 1
            return
        self._tokens = min(self._tokens + (now - self._tok_t) * qps, qps * 2)
        self._tok_t = now
        hp, known, c = self.node_heap, self.known_nodes, self.store.counters
        while self._tokens >= 1:
            t = None
            while hp and hp[0][0] <= now:
                due, a = heapq.heappop(hp)
                e = known.get(a)
                if e is None or e[0] != due:
                    continue
                if e[1] >= NODE_MAX_FAILS:
                    self._forget_node(a)
                    continue
                e[1] += 1
                e[0] = now + 120 * (2 ** (e[1] - 1)) * random.uniform(1.0, 1.3)     # asked again if it does not answer
                heapq.heappush(hp, (e[0], a))
                t = a
                c["bep51_queries_known"] += 1
                break
            if t is None:
                t, e = self._next_fresh()
                if t is None:
                    break
                e[0], e[1] = now, 1
                self.tag_stats[e[2]][0] += 1
                c["bep51_queries_new"] += 1
            self._tokens -= 1
            c["bep51_queries"] += 1
            fut = self.node.query(t, "sample_infohashes", {b"target": os.urandom(20)})
            fut.add_done_callback(lambda f, t=t: self._on_samples(t, f))

    def _on_samples(self, t, fut):
        if fut.cancelled():
            return
        e = self.known_nodes.get(t)
        exc = fut.exception()
        if exc is not None:
            if e is None:
                return
            if isinstance(exc, krpc.KRPCLocalError):          # never left this machine: the node keeps its turn
                if e[3]:
                    e[1] = max(e[1] - 1, 0)
                else:
                    e[0], e[1] = -1.0, 0
                    self.tag_stats[e[2]][0] -= 1
                    self.fresh.setdefault(e[2], deque()).appendleft(t)
                return
            if isinstance(exc, krpc.KRPCRemoteError):
                self.store.counters["bep51_unsupported"] += 1
            if not e[3]:                                       # a new node has one chance
                self._forget_node(t)
            return                                             # an answering one: NODE_MAX_FAILS (see _sample_nodes)
        r = fut.result()
        st = self.store
        st.counters["bep51_replies"] += 1
        samples = r.get(b"samples")
        new = 0
        if isinstance(samples, bytes):
            for i in range(0, min(len(samples), 20 * 200) - 19, 20):
                st.counters["bep51_hashes"] += 1
                new += bool(st.add_hash(samples[i:i + 20].hex(), "bep51", node=t))
        for _nid, a in krpc.unpack_nodes(r.get(b"nodes"))[:16]:
            self._add_node(a, "~")                         # "~": nodes a BEP 51 answer pointed to
        if e is None:
            return
        if not e[3]:
            e[3] = True
            self.tag_stats[e[2]][1] += 1
            st.counters["bep51_nodes_found"] += 1
        e[4] = 0 if new else min(e[4] + 1, 255)            # 5.6: answers in a row that brought no new hash
        rot = int(self.cfg.get("bep51_rotate", BEP51_ROTATE) or 0)
        if rot and e[4] >= rot:
            self.stale_nodes.add(t)
        else:
            self.stale_nodes.discard(t)
        interval = r.get(b"interval")
        interval = interval if isinstance(interval, int) and interval > 0 else 60
        nxt = time.time() + min(max(interval, 60), 21600) * random.uniform(1.0, 1.3)
        e[0], e[1] = nxt, 0
        heapq.heappush(self.node_heap, (nxt, t))

    def bep51_clients(self, n=5):
        """The clients with the most new nodes asked: [(tag, asked, answered)] (logs; tags are 2 letters + numbers)."""
        return sorted(((g, a, o) for g, (a, o) in self.tag_stats.items() if a), key=lambda x: -x[1])[:n]

    # ------------------------------------------------------------------ probes
    def _start_job(self, ih, kind):
        ih = ih.lower()
        if ih in self.jobs:
            return
        if self.node is None or self.loop is None or len(ih) != 40:
            (self.store.mark_failed if kind == "fetch" else self.store.defer_refresh)(ih)
            return
        timeout = self.probe_timeout_now if kind == "fetch" else self.cfg["refresh_window"]
        job = Job(self, ih, kind, timeout)
        self.jobs[ih] = job
        self.by_bytes[job.ih_bytes] = job
        if kind == "refresh":
            job.finish_at = job.started + self.cfg["refresh_window"]
            num_pieces = getattr(self.store, "num_pieces", None)
            job.num_pieces = int(num_pieces(ih) or 0) if num_pieces else 0     # seeders by their bitfield, exactly
            job.add_peers([(r["ip"], r["port"]) for r in self.store.peers.peers_of(ih, 8)], front=True,
                          counter="known_connects")
        else:
            job.add_peers([tuple(p) for p in self.store.hash_peers(ih)], front=True, counter="direct_connects")
            hash_node = getattr(self.store, "hash_node", None)
            nd = hash_node(ih) if hash_node and self.cfg.get("ask_origin", True) else None
            if nd and krpc.is_global(nd[0], self.cfg["allow_private"]):
                job.origin = tuple(nd)
        if self.cfg["use_trackers"] and self.cfg.get("probe_trackers"):    # 5.2: off by default (DHT first)
            job.tr = {u: {} for u in self.cfg["trackers"]}
            job.scrape_asked = len(self.cfg["trackers"])
            self._scrape_q.append(job.ih_bytes)
            for u in self.cfg["trackers"]:
                if u.startswith("udp://") and not self.trk.resting(u):
                    self._spawn(self._announce(job, u))
        self._lookup(job)

    def _lookup(self, job):
        job.lookups += 1
        self.store.counters["dht_lookups"] += 1

        def values(ps):
            if job.finished:
                return
            fresh = [p for p in ps if self._peer_ok(p[0])]
            for ip, _p in fresh:
                if len(job.dht_ips) < 500:
                    job.dht_ips.add(ip)
                if getattr(self.store.peers, "enabled", False):
                    self.store.peers.note(job.ih, ip, _p, -1, "", "d")
            room = DHT_CONNECT_MAX - job.dht_conn
            if room > 0:
                job.dht_conn += job.add_peers(fresh[:room], counter="dht_connects")

        def first_values(ps):                        # 5.10: what the node that listed the hash gave
            job.origin_peers.update((ip, int(p)) for ip, p in ps[:200])

        def scrape(sd, pe):                          # BEP 33: the union of every node's filters estimates the swarm
            if job.finished:
                return
            self.store.counters["bep33_replies"] += 1
            if job.bf_sd is None:
                job.bf_sd, job.bf_pe = bytearray(sd), bytearray(pe)
            else:
                for i in range(krpc.BLOOM_BYTES):
                    job.bf_sd[i] |= sd[i]
                    job.bf_pe[i] |= pe[i]

        def done(_t=None):                           # the DHT has been asked: the probe may end once connections settle
            if not job.finished:
                x = time.time() + 1
                job.settle_at = min(job.settle_at or x, x)

        def pause():                                 # 5.15: enough nodes gave peers: wait to see if any of them connects
            job.lookup_more = self.loop.create_future()
            done()
            return job.lookup_more
        # 5.8: a metadata probe stops asking once lookup_enough nodes gave peers; a re-scan asks every close node (its DHT
        # figures and BEP 33 estimate are a measurement)
        # 5.10.1: only a re-scan asks for the BEP 33 filters. libtorrent nodes (most of the DHT) answer scrape=1 with the
        # filters INSTEAD of the peers: a metadata probe that asked for them was told of almost nobody to connect to.
        enough = int(self.cfg.get("lookup_enough", LOOKUP_ENOUGH) or 0) if job.kind == "fetch" else 0
        # 5.15: the search is not dropped there but paused: _fetch_idle resumes it when none of those peers was of use
        job.lookup_more = None
        resume = job.kind == "fetch" and bool(self.cfg.get("lookup_resume", True))
        job.lookup_task = self._spawn(self.node.lookup(job.ih_bytes, "get_peers", on_values=values,
                                                       on_scrape=scrape if job.kind == "refresh" else None,
                                                       time_limit=min(25.0, max(job.deadline - time.time(), 5.0)),
                                                       enough=enough, first=job.origin, on_first=first_values,
                                                       on_pause=pause if resume else None))
        job.lookup_task.add_done_callback(done)

    async def _announce(self, job, url):
        try:
            seeds, leech, peers = await self.trk.announce(url, job.ih_bytes)
        except trk.TrackerError as e:
            self._tr_stat(url, "announce_fail", str(e))
            d = job.tr.setdefault(url, {})
            if "r" not in d:
                d["ae"] = str(e)[:160]
            return
        self._tr_stat(url, "announce_ok")
        if job.finished:
            self.trk.stopped(url, job.ih_bytes)
            return
        job.announced.append(url)
        d = job.tr.setdefault(url, {})
        d["r"] = max(d.get("r", 0), len(peers))
        d.pop("ae", None)
        job.add_peers(peers)

    def _flush_scrapes(self):
        if not self._scrape_q:
            return
        batch, self._scrape_q = self._scrape_q, []
        for u in self.cfg["trackers"]:
            n = max(self.trk.batch(u), 1)                  # 5.5: a tracker that refused big scrapes gets smaller ones
            for i in range(0, len(batch), n):
                self._spawn(self._scrape(u, batch[i:i + n]))

    async def _scrape(self, url, ihs):
        try:
            res = await self.trk.scrape(url, ihs)
        except trk.TrackerError as e:
            self._tr_stat(url, "scrape_fail", str(e))
            for ihb in ihs:
                job = self.by_bytes.get(ihb)
                if job is not None and "s" not in job.tr.get(url, {}):
                    job.tr.setdefault(url, {})["e"] = str(e)[:160]
            return
        self._tr_stat(url, "scrape_ok")
        now = time.time()
        for ihb, (s, l) in res.items():
            job = self.by_bytes.get(ihb)
            if job is None or job.finished:
                continue
            job.scrape_ok = True
            job.scrape_n += 1
            job.tr.setdefault(url, {}).update(s=s, l=l)
            job.tr[url].pop("e", None)
            job.seeds, job.peers = max(job.seeds, s), max(job.peers, l)
            if job.finish_at:
                allin = job.scrape_asked and job.scrape_n >= job.scrape_asked
                x = now + (1 if allin else 4)
                job.settle_at = min(job.settle_at or x, x)

    def _tr_stat(self, url, key, err=""):
        s = self.tracker_stats.get(url)
        if s is None:
            if len(self.tracker_stats) > 200:
                return
            s = self.tracker_stats[url] = {"scrape_ok": 0, "scrape_fail": 0, "announce_ok": 0, "announce_fail": 0,
                                           "last_ok": 0, "last_fail": 0, "last_error": ""}
        s[key] += 1
        if key.endswith("_ok"):
            s["last_ok"] = int(time.time())
        else:
            s["last_fail"], s["last_error"] = int(time.time()), str(err)[:160]

    def _connect_round(self):
        """Hands out this tick's connection attempts (connection_speed per second) round-robin over the probes."""
        now = time.time()
        rate = float(self.cfg["connection_speed"])
        self._ctokens = min(self._ctokens + (now - self._ctok_t) * rate, max(rate, 1.0))
        self._ctok_t = now
        limit = self._conn_limit()
        dead_on = bool(self.dead_peers)
        mux, use_tcp = self._transport()
        tcp_after = float(self.cfg.get("tcp_after_s", peerwire.UTP_HEADSTART))
        jobs = [j for j in self.jobs.values() if not j.finished and j.open < JOB_CONNS and j.may_connect()]
        random.shuffle(jobs)
        while self._ctokens >= 1 and jobs and self.conns < limit:
            nxt = []
            for job in jobs:
                if self._ctokens < 1 or self.conns >= limit:
                    break
                a = None
                while job.queue:                         # skips addresses already tried or known dead (no token spent)
                    b = job.queue.popleft()
                    if b in job.tried:
                        continue
                    if dead_on and self.is_dead(b, now):
                        job.tried.add(b)
                        self.store.counters["dead_peer_skips"] += 1
                        continue
                    a = b
                    break
                if a is None:
                    continue
                job.tried.add(a)
                job.attempts += 1
                self.store.counters["conn_try_" + job.kind] += 1     # 5.15: what the attempts are spent on
                if job.kind == "fetch" and job.info_bytes is not None:
                    job.after_meta += 1
                    self.store.counters["conn_try_after_meta"] += 1
                if self.is_good(a):
                    self.store.counters["conn_try_good"] += 1
                job.open += 1
                self.conns += 1
                self._ctokens -= 1
                self.live_c["connection_attempts"] += 1
                t = self.loop.create_task(peerwire.connect(job, a[0], a[1], self.peer_id, self.cfg["encryption"],
                                                           CONNECT_TIMEOUT, SESSION_MAX, mux, tcp_after, use_tcp))
                job.tasks.add(t)
                t.add_done_callback(lambda t, job=job: self._conn_done(job, t))
                if job.open < JOB_CONNS and job.may_connect():
                    nxt.append(job)
            jobs = nxt

    def _conn_done(self, job, t):
        job.tasks.discard(t)
        job.open -= 1
        self.conns -= 1
        if not t.cancelled() and t.exception() is not None:
            log.debug("peer session: %r", t.exception())

    async def _on_incoming(self, reader, writer):
        self.live_c["incoming_tcp"] += 1
        self.store.counters["incoming_tcp"] += 1
        if self.conns >= self._conn_limit() or not self.jobs:
            writer.close()
            return
        self.conns += 1
        try:
            await peerwire.accept(reader, writer, self.by_bytes.get, lambda: list(self.by_bytes), self.peer_id)
        finally:
            self.conns -= 1

    def _on_incoming_utp(self, conn):
        """A uTP SYN (utp.Mux): taken while a probe runs and there is room; the handshake decides which probe."""
        if self.conns >= self._conn_limit() or not self.jobs:
            return False
        self.live_c["incoming_utp"] += 1
        self.store.counters["incoming_utp"] += 1
        self.conns += 1
        self._spawn(self._serve_utp(conn))
        return True

    async def _serve_utp(self, conn):
        try:
            await peerwire.accept(conn, conn, self.by_bytes.get, lambda: list(self.by_bytes), self.peer_id)
        finally:
            self.conns -= 1

    def _on_metadata(self, job, info):
        if job.saved:
            return
        job.saved = job.md = True
        now = time.time()
        if job.kind == "fetch":
            dt = now - job.started
            self._meta_dt.append(dt)
            b = next((x for x in META_T_BUCKETS if dt < x), None)
            self.store.counters[f"meta_t_lt{b}" if b else f"meta_t_ge{META_T_BUCKETS[-1]}"] += 1
            try:
                self.store.save_torrent(job.ih, extract(info))
                self.store.counters["metadata_ok"] += 1
            except Exception:
                log.exception("could not read the metadata of %s", job.ih)
        if job.kind != "fetch":
            return
        allin = job.scrape_asked and job.scrape_n >= job.scrape_asked
        if not job.scrape_asked:                     # no trackers in probes (5.2 default): the DHT lookup decides
            fin = now + 4
        else:
            fin = now + (1 if allin else 4 if job.scrape_ok else self.cfg["health_window"])
        job.settle_at = min(job.settle_at or fin, fin)
        cap = now + self.cfg["health_window"]
        job.finish_at = min(job.finish_at, cap) if job.finish_at else cap

    def _service_jobs(self, now):
        for ih, job in list(self.jobs.items()):
            done = False
            if job.finish_at and (now >= job.finish_at or self._settled(job, now)):
                done = True
                self._report(job, now)
            elif not job.saved and now >= job.deadline:
                done = True
                if job.kind == "fetch":
                    self.store.counters[self._fail_reason(job)] += 1
                    self.store.mark_failed(ih)
            elif (job.kind == "fetch" and not job.saved and self.cfg["nopeer_giveup"]
                  and now - job.started >= self.cfg["nopeer_giveup"] and not job.cand and not job.peer_ips
                  and not job.open):
                done = True
                self.store.counters["probe_nopeers"] += 1
                self.store.counters["fail_nopeers"] += 1
                self.store.mark_failed(ih)
            elif job.kind == "fetch" and not job.saved:
                done = self._fetch_idle(job, now)
            if done:
                self._close_job(job)

    def _fetch_idle(self, job, now):
        """A fetch with nothing left to try (DHT lookup done, nothing queued, opening or connected): looks the DHT up
        again after relookup_s (fetch_lookups lookups in all), then ends after fetch_idle_end_s more of the same (5.6;
        0 = waits for its timeout as before). Anything new (PEX, an announce, an incoming peer) starts the wait again.
        True when the probe ended (counted as failed)."""
        c = self.cfg
        idle = (not job.queue and not job.open and not job.active and not job.fetchers
                and job.lookup_task is not None and job.lookup_over())
        if not idle:
            job.idle_at = 0.0
            return False
        if not job.lookup_task.done():                   # 5.15: paused, and no peer it gave was of use: go on with it
            job.idle_at = 0.0
            if not job.lookup_more.done():
                job.lookup_more.set_result(None)
                self.store.counters["dht_lookups_resumed"] += 1
                job.resumed = True
            job.lookup_more = None
            return False
        if job.lookups < int(c.get("fetch_lookups", FETCH_LOOKUPS) or 1):
            job.idle_at = 0.0
            if now - job.started >= float(c.get("relookup_s", RELOOKUP_S) or RELOOKUP_S):
                self._lookup(job)                        # nothing left to try: look the DHT up once more
            return False
        wait = float(c.get("fetch_idle_end_s", FETCH_IDLE_END_S) or 0)
        if wait <= 0:
            return False
        if not job.idle_at:
            job.idle_at = now
            return False
        if now - job.idle_at < wait:
            return False
        st = self.store
        st.counters[self._fail_reason(job)] += 1
        st.counters["probe_idle_end"] += 1
        st.mark_failed(job.ih)
        return True

    @staticmethod
    def _settled(job, now):
        """Early end: the trackers answered (or the metadata came) and the connections had their chance: nothing queued
        or open (PEX and role waits included) and no DHT lookup running, or SETTLE_MIN_S since the start."""
        if not job.settle_at or now < job.settle_at:
            return False
        if now - job.started >= SETTLE_MIN_S:
            return True
        return not job.may_connect() and not job.open and job.lookup_over()

    def _report(self, job, now):
        roles = job.roles()
        job.seed_ips = {a for a, r in roles.items() if r == 1}
        ps = self.store.peers
        if getattr(ps, "enabled", False):
            for a, s in job.sessions.items():
                ps.note(job.ih, s.ip, s.port if not s.incoming else 0, roles.get(a, -1), s.client, "c")
        d = job.detail(now)
        est = job.dht_estimate()
        if est is not None:
            self.store.counters["bep33_probes"] += 1
        es, ep = est or (0, 0)
        seeds, peers = max(job.seeds, es, d["cs"]), max(job.peers, ep, d["cp"])
        claims = job.scrape_ok or est is not None     # a source that states a swarm size answered (trackers or BEP 33)
        self.store.update_health(job.ih, seeds, peers, "scrape" if claims else "swarm",
                                 job.scrape_n + (est is not None), detail=d)

    @staticmethod
    def _fail_reason(job):
        if not job.cand and not job.dht_ips and not job.peer_ips:
            return "fail_nopeers"
        if not job.peer_ips:
            return "fail_noconnect"
        return "fail_nometa"

    def _close_job(self, job):
        job.finished = True
        for t in list(job.tasks):
            t.cancel()
        if job.lookup_task is not None and not job.lookup_task.done():
            job.lookup_task.cancel()
        for u in job.announced:
            self.trk.stopped(u, job.ih_bytes)
        self.jobs.pop(job.ih, None)
        self.by_bytes.pop(job.ih_bytes, None)

    # ------------------------------------------------------------------ telemetry
    def _update_timeout(self):
        mx = int(self.cfg["probe_timeout"])
        if not self.cfg.get("adaptive_timeout", True) or len(self._meta_dt) < TIMEOUT_SAMPLES:
            self.probe_timeout_now = mx
        else:
            xs = sorted(self._meta_dt)
            p95 = xs[min(int(len(xs) * 0.95), len(xs) - 1)]
            self.probe_timeout_now = int(min(mx, max(TIMEOUT_MIN, p95 * TIMEOUT_MARGIN)))
        self.live["probe_timeout_now"] = self.probe_timeout_now
        return self.probe_timeout_now

    def _note_loop(self, ms):
        before = self.brake.factor
        f = self.brake.note(ms)
        if f != before:
            log.warning("CPU brake (own engine): %.0f ms per iteration: probes at %d %%", ms, f * 100)
            self.live["cpu_brake"] = f

    def _stats(self, now):
        node, tc, ux = self.node, self.trk, self.utp.stats
        rx = node.stats["bytes_in"] + tc.rx + ux["bytes_in"] + self.traffic_rx
        tx = node.stats["bytes_out"] + tc.tx + ux["bytes_out"] + self.traffic_tx
        rx_all, tx_all = rx, tx                          # peer traffic is counted when each connection closes
        rx_bps = tx_bps = 0.0
        if self._prev:
            dt = max(now - self._prev[0], 0.001)
            drx, dtx = max(rx - self._prev[1], 0), max(tx - self._prev[2], 0)
            rx_bps, tx_bps = max(rx_all - self._prev[3], 0) / dt, max(tx_all - self._prev[4], 0) / dt
            self.store.stats.add_traffic(drx, dtx)
        self._prev = (now, rx, tx, rx_all, tx_all)
        self._dht_counters()
        lc = self.live_c
        connected = sum(1 for j in self.jobs.values() for s in j.sessions.values() if not s.closed)
        self.live.update({
            "rx_total": rx_all, "tx_total": tx_all, "rx_bps": rx_bps, "tx_bps": tx_bps,
            "dht_rx_total": node.stats["bytes_in"], "dht_tx_total": node.stats["bytes_out"],
            "dht_nodes": len(node.table), "dht_nodes_metric": len(node.table),
            "peers_connected": connected,
            "peers_half_open": max(self.conns - connected, 0),
            # the port is reachable if strangers reach it: TCP peers, or DHT queries from nodes we never wrote to
            "incoming_connections": lc["incoming_tcp"] + lc["incoming_dht"] + lc["incoming_utp"],
            "incoming_tcp": lc["incoming_tcp"], "incoming_dht": lc["incoming_dht"], "incoming_utp": lc["incoming_utp"],
            "utp_conns": len(self.utp.conns), "utp_half_open": self.utp.half_open,
            "utp_retransmits": ux["retransmits"], "utp_syn_rejected": ux["syn_rejected"],
            "connection_attempts": lc["connection_attempts"], "connect_timeouts": lc["connect_timeouts"],
            "dead_peers": len(self.dead_peers), "dht_bad": len(node.bad),
            "handshakes": lc["handshakes"], "encrypted": lc["encrypted"],
            "dht_queries_in": sum(v for k, v in node.stats.items() if k.startswith("q_in_")),
            "dht_timeouts": node.stats["timeouts"], "external_ip_known": bool(node.ext_ip),
        })

    def _dht_counters(self):
        """5.7: the DHT node's query counts as store counters (persistent, 30-day window): dht_q_in_<type>, dht_q_out_<type>,
        dht_q_in_dropped (above dht_in_qps), dht_q_in_ignored (read-only node), dht_q_timeouts; 5.8: dht_q_cancelled (the
        lookup ended first), dht_bad_marked, dht_q_skipped_bad (not sent: the node did not answer lately), dht_lookups_early;
        5.10: origin_asked, origin_gave (it gave peers), origin_only (no other node did while the search ran)."""
        st, seen = self.node.stats, self._dht_seen
        c = self.store.counters
        for k in [k for k in st if k.startswith(("q_in_", "q_out_"))] + list(DHT_OTHER):
            d = st.get(k, 0) - seen[k]
            if d > 0:
                c["dht_" + k if k.startswith("q_") else DHT_OTHER[k]] += d
                seen[k] += d

    def _record_point(self, now):
        cpu = self.cpu.sample()
        loop_avg, loop_max = self.brake.window()
        self._update_timeout()
        lv = self.live
        if cpu is not None:
            lv["cpu"], lv["cpu_pct"] = cpu
        lv["cpu_cores"], lv["loop_ms"], lv["loop_ms_max"] = self.cpu.cores, loop_avg, loop_max
        lv["cpu_brake"], lv["max_probes_now"] = self.brake.factor, self.max_probes_now()

    def _log_summary(self):
        c = self.store.counters
        log.info("60s summary (own engine) | table %d nodes | known nodes %d | BEP51 %d queries %d replies, %d nodes answer "
                 "(new nodes by client: %s) | probes %d | connections %d | DHT in %s", len(self.node.table), len(self.known_nodes),
                 c.get("bep51_queries", 0), c.get("bep51_replies", 0), sum(1 for e in self.known_nodes.values() if e[3]),
                 ", ".join(f"{g} {o}/{a}" for g, a, o in self.bep51_clients()) or "-", len(self.jobs), self.conns,
                 {k[5:]: v for k, v in self.node.stats.items() if k.startswith("q_in_")})

    def mem_diag(self):
        """Sizes of the own engine's structures that live longer than a probe (see shards.mem_diag)."""
        nd, tk = self.node, self.trk
        return {"by_bytes": len(self.by_bytes), "bg": len(self._bg), "conns": self.conns,
                "dht_store": len(nd.peers) if nd else 0, "dht_table": len(nd.table) if nd else 0,
                "dht_pending": len(nd.pending) if nd else 0, "contacted": len(nd.contacted) if nd else 0,
                "trk_pending": len(tk.pending) if tk else 0, "trk_urls": len(tk.t) if tk else 0,
                "sessions": sum(len(j.sessions) for j in self.jobs.values()),
                "utp_conns": len(self.utp.conns) if self.utp else 0, "dead_peers": len(self.dead_peers),
                "good_peers": len(self.good_peers), "dht_bad": len(nd.bad) if nd else 0,
                "bep51_new": sum(len(q) for q in self.fresh.values()), "bep51_tags": len(self.tag_stats),
                "bep51_stale": len(self.stale_nodes)}

    def snapshot(self):
        lv = dict(self.live)
        lv["active_probes"] = len(self.jobs)
        lv["refresh_probes"] = sum(1 for j in self.jobs.values() if j.kind == "refresh")
        lv["nodes_known_to_crawl"] = len(self.known_nodes)
        now = time.time()
        ans = [e for e in self.known_nodes.values() if e[3]]
        fresh = sum(len(q) for q in self.fresh.values())
        lv["bep51_nodes_answering"], lv["bep51_nodes_new"] = len(ans), fresh
        lv["bep51_nodes_due"] = sum(1 for e in ans if e[0] <= now) + fresh
        lv["bep51_nodes_stale"] = len(self.stale_nodes)
        q = getattr(self.store, "queues", {}).get("other")
        lv["bep51_buffer"] = [len(q) if q is not None else 0, int(self.cfg.get("bep51_buffer") or 0)]
        lv["sampling"] = True
        lv["error"] = self.error
        return lv

    # ------------------------------------------------------------------ state
    def _load_state(self):
        try:
            with open(self.state_file, "rb") as f:
                d = decode(f.read())
            nid = d.get(b"id")
            nodes = [a for _n, a in krpc.unpack_nodes(d.get(b"nodes", b""))]
            b51 = d.get(b"bep51", b"")                     # 5.4: nodes that answered BEP 51 (6 bytes each)
            b51 = [(socket.inet_ntoa(b51[i:i + 4]), struct.unpack(">H", b51[i + 4:i + 6])[0])
                   for i in range(0, min(len(b51), 6 * BEP51_SAVED) - 5, 6)] if isinstance(b51, bytes) else []
            return {"id": nid if isinstance(nid, bytes) and len(nid) == 20 else None, "nodes": nodes, "bep51": b51}
        except (OSError, ValueError, AttributeError):
            return {}

    def _save_state(self):
        if self.node is None:
            return
        try:
            tmp = self.state_file + ".tmp"
            with open(tmp, "wb") as f:
                ans = [t for t, e in self.known_nodes.items() if e[3]][:BEP51_SAVED]
                f.write(encode({"id": self.node.id, "nodes": krpc.pack_nodes(self.node.table.nodes()[:2000]),
                                "bep51": b"".join(krpc.pack_addr(t) for t in ans)}))
            os.replace(tmp, self.state_file)
        except OSError as e:
            log.debug("could not save the DHT state: %s", e)
