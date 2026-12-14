"""
Batch scrape (BEP 15, UDP trackers): one packet asks a tracker about up to 70 infohashes at once.

A health scan with connection (crawler.py) costs one probe slot for ~20 s. Asking the trackers what they claim costs one
UDP packet per 70 torrents, so this thread does two cheap jobs with it, in its own thread and without libtorrent:

  A. Pre-scrape of the pending queue: the newest hashes of the getpeers/other queues (seen once, ~70 % never deliver
     metadata) are asked to the trackers first; those with seeders/leechers in some tracker jump to the prio queue
     (store.prescrape_candidates / prescrape_result). The rest stay where they were: many swarms only live in the DHT.
  B. Light scan of the catalogue: torrents whose connection scan is spaced out (dead, quiet, claimed that nobody
     answered twice) get their tracker figures refreshed (store.light_candidates / update_light): seeders/peers claimed,
     health_at and source; no history entry and no confirmed figures. A claimed torrent whose trackers went from 0 to a
     swarm gets its miss count reset, so it is scanned with connection again soon.

Politeness: at most `pps` packets per second to EACH tracker (default 2), only UDP trackers that answer scrapes
(the crawler's tracker statistics), a tracker that fails 3 rounds in a row rests 10 minutes. Connection ids are
renewed every minute as BEP 15 asks. Memory: one batch of 70 at a time, no queues of its own.
"""
import logging
import random
import select
import socket
import struct
import threading
import time
import urllib.parse

log = logging.getLogger("scraper")

BATCH = 70                  # infohashes per scrape packet (BEP 15 allows ~74 in a 1500-byte datagram)
CID_TTL = 55                # s a connection id is used (BEP 15: valid for 1 minute)
TIMEOUT = 3.0               # s waiting for the answers of one round
FAIL_REST = (3, 600)        # after 3 failed rounds in a row a tracker rests 10 minutes
DNS_TTL = 3600
MIN_SCRAPE_RATE = 0.2       # a tracker whose scrapes (crawler stats, ≥ 50 tries) succeed less than this is not used
PROTO = 0x41727101980


def udp_trackers(urls, stats=None):
    """The UDP trackers worth asking: configured ones, minus those whose scrapes keep failing in the crawler."""
    out = []
    for u in urls or ():
        if not str(u).lower().startswith("udp://"):
            continue
        s = (stats or {}).get(u)
        if s:
            n = s.get("scrape_ok", 0) + s.get("scrape_fail", 0)
            if n >= 50 and s.get("scrape_ok", 0) / n < MIN_SCRAPE_RATE:
                continue
        out.append(u)
    return out


def scrape_packet(cid, txid, ihs):
    return struct.pack(">QII", cid, 2, txid) + b"".join(ihs)


def parse_scrape(data, n):
    """[(seeders, completed, leechers)] for the n hashes asked (a short answer gives fewer)."""
    k = min(n, (len(data) - 8) // 12)
    return [struct.unpack_from(">III", data, 8 + 12 * i) for i in range(max(k, 0))]


class Tracker:
    __slots__ = ("url", "host", "port", "addr", "dns_at", "sock", "cid", "cid_at", "fails", "rest_until",
                 "ok", "err", "last_error", "next_at")

    def __init__(self, url):
        u = urllib.parse.urlsplit(url)
        self.url, self.host, self.port = url, u.hostname, u.port
        self.addr, self.dns_at, self.sock = None, 0.0, None
        self.cid, self.cid_at = None, 0.0
        self.fails, self.rest_until = 0, 0.0
        self.ok = self.err = 0
        self.last_error = ""
        self.next_at = 0.0

    def resolve(self, now):
        if self.addr is None or now - self.dns_at > DNS_TTL:
            if not self.host or not self.port:
                raise OSError("UDP tracker URL without host/port")
            fam, _, _, _, addr = socket.getaddrinfo(self.host, self.port, 0, socket.SOCK_DGRAM)[0]
            if self.sock is None or self.sock.family != fam:
                self.close()
                self.sock = socket.socket(fam, socket.SOCK_DGRAM)
                self.sock.setblocking(False)
            self.addr, self.dns_at = addr, now
        return self.addr

    def close(self):
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
        self.sock = None

    def failed(self, now, why):
        self.err += 1
        self.fails += 1
        self.last_error = str(why)[:120]
        self.cid = None
        if self.fails >= FAIL_REST[0]:
            self.rest_until, self.fails = now + FAIL_REST[1], 0


def exchange(reqs, timeout, clock=time.time):
    """reqs = {tracker: (payload, action, txid)} sent at once; waits for all answers (select) at most `timeout`.
    Returns {tracker: data or Exception}."""
    out, wait = {}, {}
    for t, (payload, action, txid) in reqs.items():
        try:
            t.sock.sendto(payload, t.addr)
            wait[t.sock.fileno()] = (t, action, txid)
        except OSError as e:
            out[t] = e
    end = clock() + timeout
    while wait:
        left = end - clock()
        if left <= 0:
            break
        r, _, _ = select.select([w[0].sock for w in wait.values()], [], [], left)
        for sk in r:
            t, action, txid = wait.get(sk.fileno(), (None, 0, 0))
            if t is None:
                continue
            try:
                data, _ = sk.recvfrom(65536)
            except OSError as e:
                out[t] = e
                wait.pop(sk.fileno(), None)
                continue
            if len(data) < 8:
                continue
            act, tid = struct.unpack(">II", data[:8])
            if tid != txid:
                continue                                   # late answer of an older round: ignore
            if act == 3:
                out[t] = OSError("tracker error: " + data[8:].decode("utf-8", "replace")[:100])
            elif act == action:
                out[t] = data
            else:
                continue
            wait.pop(sk.fileno(), None)
    for t, _, _ in wait.values():
        out[t] = TimeoutError("no answer")
    return out


class BatchScraper(threading.Thread):
    def __init__(self, store, trackers_fn, pps=2.0, live=None, clock=time.time, timeout=TIMEOUT):
        super().__init__(daemon=True, name="scraper")
        self.store, self.trackers_fn = store, trackers_fn
        self.pps = float(pps)
        self.live = live if live is not None else {}
        self.clock, self.timeout = clock, timeout
        self.trackers = {}                     # url -> Tracker
        self.stop_evt = threading.Event()
        self.rounds = 0
        self._rate = []                        # (t, hashes) of the last minute

    def stop(self):
        self.stop_evt.set()

    def _sync(self):
        urls = set(self.trackers_fn() or ())
        for u in list(self.trackers):
            if u not in urls:
                self.trackers.pop(u).close()
        for u in urls:
            if u not in self.trackers:
                self.trackers[u] = Tracker(u)

    def _ready(self, now):
        """Trackers allowed to receive a packet now (not resting, rate limit, address resolved)."""
        out = []
        for t in self.trackers.values():
            if now < t.rest_until or now < t.next_at:
                continue
            try:
                t.resolve(now)
            except OSError as e:
                t.failed(now, f"DNS: {e}")
                continue
            out.append(t)
        return out

    def _connect(self, ts, now):
        """Renews the connection ids that are missing or older than CID_TTL (one parallel round)."""
        need = [t for t in ts if t.cid is None or now - t.cid_at > CID_TTL]
        if not need:
            return ts
        reqs = {}
        for t in need:
            txid = random.getrandbits(32)
            reqs[t] = (struct.pack(">QII", PROTO, 0, txid), 0, txid)
        res = exchange(reqs, self.timeout, self.clock)
        now = self.clock()
        for t, r in res.items():
            if isinstance(r, Exception) or len(r) < 16:
                t.failed(now, r if isinstance(r, Exception) else "short connect reply")
            else:
                t.cid, t.cid_at = struct.unpack(">Q", r[8:16])[0], now
        return [t for t in ts if t.cid is not None]

    def scrape(self, ihs_hex):
        """Asks every usable tracker about these hashes (≤ BATCH). Returns {ih: (max seeders, max leechers, trackers)}."""
        ihs_hex = list(ihs_hex)[:BATCH]
        if not ihs_hex:
            return {}
        now = self.clock()
        ts = self._connect(self._ready(now), now)
        if not ts:
            return {}
        ihs = [bytes.fromhex(x) for x in ihs_hex]
        reqs = {}
        for t in ts:
            txid = random.getrandbits(32)
            reqs[t] = (scrape_packet(t.cid, txid, ihs), 2, txid)
            t.next_at = now + 1.0 / max(self.pps, 0.01)
        res = exchange(reqs, self.timeout, self.clock)
        now = self.clock()
        agg = {}
        for t, r in res.items():
            if isinstance(r, Exception):
                t.failed(now, r)
                continue
            t.ok += 1
            t.fails = 0
            for ih, (sd, _done, lc) in zip(ihs_hex, parse_scrape(r, len(ihs))):
                a = agg.get(ih)
                agg[ih] = (sd, lc, 1) if a is None else (max(a[0], sd), max(a[1], lc), a[2] + 1)
        return agg

    def round(self):
        """One batch: newest unasked pending hashes first, the rest of the packet for the catalogue's light scan."""
        now = self.clock()
        pend = self.store.prescrape_candidates(BATCH // 2)
        light = self.store.light_candidates(BATCH - len(pend), now)
        if not pend and not light:
            return 0
        res = self.scrape(pend + light)
        if not res:                                    # no tracker answered: unmark nothing, they are simply not promoted
            self.store.counters["batch_scrape_empty"] += 1
            return 0
        self.rounds += 1
        self.store.counters["batch_scrapes"] += 1
        if pend:
            self.store.prescrape_result(pend, {ih: res[ih][:2] for ih in pend if ih in res})
        if light:
            self.store.update_light({ih: res[ih] for ih in light if ih in res}, now)
        return len(pend) + len(light)

    def snapshot(self, now=None):
        now = now or self.clock()
        self._rate = [x for x in self._rate if now - x[0] < 60]
        return {"pps": self.pps, "rounds": self.rounds,
                "hashes_per_min": sum(x[1] for x in self._rate),
                "trackers": [{"url": t.url, "ok": t.ok, "err": t.err, "resting": now < t.rest_until,
                              "last_error": t.last_error} for t in self.trackers.values()]}

    def run(self):
        if self.pps <= 0:
            return
        log.info("batch scrape on: %.1f packets/s per tracker, %d hashes per packet", self.pps, BATCH)
        last_sync = 0.0
        while not self.stop_evt.is_set():
            try:
                now = self.clock()
                if now - last_sync >= 60:
                    last_sync = now
                    self._sync()
                n = self.round() if self.trackers and self.pps > 0 else 0       # pps 0 (admin panel): paused
                if n:
                    self._rate.append((now, n))
                self.live["batch_scrape"] = self.snapshot(now)
                wait = 1.0 / self.pps if n and self.pps > 0 else 5.0
            except Exception:
                log.exception("batch scrape round")
                wait = 10.0
            self.stop_evt.wait(wait)
        for t in self.trackers.values():
            t.close()
