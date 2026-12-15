"""Tracker client for probes: UDP (BEP 15) scrapes and announces on one socket, HTTP scrapes in a small thread pool.

Scrapes are batched: the probes started in the same tick ask each tracker in one packet (up to 70 hashes, like
scraper.py). Announces (UDP only) return peers to connect to and are followed by "stopped" when the probe ends, so the
tracker does not keep us as a peer. A tracker that fails 3 times in a row rests 10 minutes, then 1 h, then 6 h while it
keeps failing (FAIL_STEPS); one answer brings it back to the first step.
"""
import asyncio
import random
import socket
import struct
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from .bencode import decode

PROTO = 0x41727101980
TIMEOUT = 4.0
CID_TTL = 55
DNS_TTL = 3600
FAIL_REST = 3                       # failures in a row before a rest
FAIL_STEPS = (600, 3600, 21600)     # successive rests (s) while it keeps failing: 10 min, 1 h, 6 h
BATCH = 70
BATCH_MIN = 8                       # 5.5: smallest scrape a tracker is sent after it refused bigger ones
BATCH_GROW = 200                    # answers at a reduced size before trying a quarter more (up to the size it refused, − 1)
HTTP_THREADS = 4


class TrackerError(Exception):
    pass


class TrackerAnswer(TrackerError):
    """The tracker answered with an error message (BEP 15 action 3), e.g. "Exceeded maximum number of torrents in scrape
    request": it is up, the request was not to its liking."""


class BatchSize:
    """How many infohashes one tracker is asked about in one scrape (5.5; also scraper.Tracker). Starts at BATCH; an error
    answer to a scrape of `asked` > BATCH_MIN hashes halves it and makes asked − 1 its ceiling; after BATCH_GROW full answers
    it tries a quarter more, never above the ceiling. Kept in memory only."""
    __slots__ = ("n", "cap", "good")

    def __init__(self):
        self.n, self.cap, self.good = BATCH, BATCH, 0

    def refused(self, asked):
        """An error answer to a scrape of `asked` hashes. True when the size went down (not a failure of the tracker)."""
        if asked <= BATCH_MIN:
            return False
        self.cap = max(BATCH_MIN, min(self.cap, asked - 1))
        self.n = max(BATCH_MIN, min(self.n, asked // 2))
        self.good = 0
        return True

    def answered(self, asked):
        if asked < self.n or self.n >= self.cap:
            return                                       # a short scrape says nothing about the size
        self.good += 1
        if self.good >= BATCH_GROW:
            self.n, self.good = min(self.cap, self.n + max(1, self.n // 4)), 0


class _T:
    __slots__ = ("url", "host", "port", "addr", "dns_at", "cid", "cid_at", "cid_fut", "fails", "rest_until", "rests", "size")

    def __init__(self, url):
        u = urllib.parse.urlsplit(url)
        self.url, self.host, self.port = url, u.hostname, u.port
        self.addr, self.dns_at = None, 0.0
        self.cid, self.cid_at, self.cid_fut = None, 0.0, None
        self.fails, self.rest_until, self.rests = 0, 0.0, 0
        self.size = BatchSize()


class Client(asyncio.DatagramProtocol):
    def __init__(self, peer_id, port, allow_private=False):
        self.peer_id, self.port, self.allow_private = peer_id, port, allow_private
        self.transport = None
        self.pending = {}                  # txid -> (future, action)
        self.t = {}                        # url -> _T
        self.key = random.getrandbits(32)
        self.pool = None
        self.rx = self.tx = 0

    # ---------------------------------------------------------------- transport
    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        self.rx += len(data) + 28
        if len(data) < 8:
            return
        act, tid = struct.unpack(">II", data[:8])
        p = self.pending.pop(tid, None)
        if p is None:
            return
        fut, action = p
        if fut.done():
            return
        if act == 3:
            fut.set_exception(TrackerAnswer("tracker error: " + data[8:].decode("utf-8", "replace")[:100]))
        elif act == action:
            fut.set_result(data)
        else:
            fut.set_exception(TrackerError("unexpected answer"))

    def error_received(self, exc):
        pass

    def close(self):
        if self.transport is not None:
            self.transport.close()
        if self.pool is not None:
            self.pool.shutdown(wait=False, cancel_futures=True)

    # ---------------------------------------------------------------- helpers
    def resting(self, url, now=None):
        t = self.t.get(url)
        return t is not None and (now or time.time()) < t.rest_until

    def batch(self, url):
        """Infohashes this tracker takes in one scrape (BatchSize; HTTP trackers: BATCH)."""
        t = self.t.get(url)
        return t.size.n if t is not None and url.startswith("udp://") else BATCH

    def _tr(self, url):
        t = self.t.get(url)
        if t is None:
            t = self.t[url] = _T(url)
        return t

    def _ok(self, t):
        t.fails = t.rests = 0

    def _failed(self, t, now):
        t.fails += 1
        t.cid = None
        if t.fails >= FAIL_REST:
            t.rest_until, t.fails = now + FAIL_STEPS[min(t.rests, len(FAIL_STEPS) - 1)], 0
            t.rests += 1

    async def _resolve(self, t):
        now = time.time()
        if t.addr is None or now - t.dns_at > DNS_TTL:
            if not t.host or not t.port:
                raise TrackerError("UDP tracker URL without host/port")
            loop = asyncio.get_running_loop()
            try:
                infos = await asyncio.wait_for(loop.getaddrinfo(t.host, t.port, family=socket.AF_INET,
                                                                type=socket.SOCK_DGRAM), TIMEOUT)
            except (OSError, asyncio.TimeoutError) as e:
                t.dns_at = now                    # do not ask the resolver again at once
                raise TrackerError(f"DNS: {e}")
            if not infos:
                raise TrackerError("DNS: no IPv4 address")
            t.addr, t.dns_at = infos[0][4][:2], now
        return t.addr

    def _tx(self, addr, payload, action, txid):
        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        self.pending[txid] = (fut, action)
        try:
            self.transport.sendto(payload, addr)
            self.tx += len(payload) + 28
        except OSError as e:
            self.pending.pop(txid, None)
            fut.set_exception(TrackerError(str(e)))
        return fut

    async def _request(self, addr, payload_fn, action):
        txid = random.getrandbits(32)
        while txid in self.pending:
            txid = random.getrandbits(32)
        try:
            return await asyncio.wait_for(self._tx(addr, payload_fn(txid), action, txid), TIMEOUT)
        except asyncio.TimeoutError:
            raise TrackerError("no answer (timeout)")
        finally:
            self.pending.pop(txid, None)

    async def _cid(self, t):
        now = time.time()
        if t.cid is not None and now - t.cid_at < CID_TTL:
            return t.cid
        if t.cid_fut is not None and not t.cid_fut.done():
            return await asyncio.shield(t.cid_fut)
        loop = asyncio.get_running_loop()
        t.cid_fut = loop.create_future()
        try:
            addr = await self._resolve(t)
            data = await self._request(addr, lambda tx: struct.pack(">QII", PROTO, 0, tx), 0)
            if len(data) < 16:
                raise TrackerError("short connect answer")
            t.cid, t.cid_at = struct.unpack(">Q", data[8:16])[0], time.time()
            t.cid_fut.set_result(t.cid)
            return t.cid
        except Exception as e:
            if not t.cid_fut.done():
                t.cid_fut.set_exception(e if isinstance(e, TrackerError) else TrackerError(str(e)))
                t.cid_fut.exception()             # retrieved: no "never retrieved" warning
            raise

    # ---------------------------------------------------------------- public
    async def scrape(self, url, ihs):
        """{ih_bytes: (seeders, leechers)} for up to batch(url) hashes. TrackerError if the tracker does not answer."""
        ihs = list(ihs)[:BATCH]
        if url.startswith("udp://"):
            t = self._tr(url)
            ihs = ihs[:t.size.n]
            now = time.time()
            if now < t.rest_until:
                raise TrackerError("resting after repeated failures")
            try:
                cid = await self._cid(t)
            except TrackerError:
                self._failed(t, time.time())
                raise
            try:
                data = await self._request(t.addr, lambda tx: struct.pack(">QII", cid, 2, tx) + b"".join(ihs), 2)
            except TrackerAnswer:
                if not t.size.refused(len(ihs)):           # too many hashes for it: a smaller batch next time
                    self._failed(t, time.time())
                raise
            except TrackerError:
                self._failed(t, time.time())
                raise
            self._ok(t)
            t.size.answered(len(ihs))
            out = {}
            for i, ih in enumerate(ihs):
                if 8 + 12 * (i + 1) > len(data):
                    break
                s, _c, l = struct.unpack_from(">III", data, 8 + 12 * i)
                out[ih] = (s, l)
            return out
        if url.startswith(("http://", "https://")):
            return await self._http_scrape(url, ihs)
        raise TrackerError("unsupported tracker scheme")

    async def announce(self, url, ih, numwant=200, event=2):
        """(seeders, leechers, [(ip, port)]) from a UDP tracker (as a leecher, so we do not inflate the seeders)."""
        if not url.startswith("udp://"):
            raise TrackerError("announce: UDP trackers only")
        t = self._tr(url)
        if time.time() < t.rest_until:
            raise TrackerError("resting after repeated failures")
        try:
            cid = await self._cid(t)
            data = await self._request(t.addr, lambda tx: struct.pack(
                ">QII20s20sQQQIIIiH", cid, 1, tx, ih, self.peer_id, 0, 1, 0, event, 0, self.key, numwant, self.port), 1)
        except TrackerError:
            self._failed(t, time.time())
            raise
        self._ok(t)
        if len(data) < 20:
            raise TrackerError("short announce answer")
        _interval, leech, seeds = struct.unpack(">III", data[8:20])
        peers = []
        for i in range(20, len(data) - 5, 6):
            port = struct.unpack(">H", data[i + 4:i + 6])[0]
            if port:
                peers.append((socket.inet_ntoa(data[i:i + 4]), port))
        return seeds, leech, peers[:numwant]

    def stopped(self, url, ih):
        """Fire and forget: we leave the swarm (no answer awaited)."""
        t = self.t.get(url)
        if t is None or t.cid is None or t.addr is None or time.time() - t.cid_at >= CID_TTL or self.transport is None:
            return
        try:
            pkt = struct.pack(">QII20s20sQQQIIIiH", t.cid, 1, random.getrandbits(32), ih, self.peer_id, 0, 1, 0, 3, 0,
                              self.key, 0, self.port)
            self.transport.sendto(pkt, t.addr)
            self.tx += len(pkt) + 28
        except OSError:
            pass

    async def _http_scrape(self, url, ihs):
        full = scrape_url(url, ihs)
        t = self._tr(url)
        if time.time() < t.rest_until:
            raise TrackerError("resting after repeated failures")
        if self.pool is None:
            self.pool = ThreadPoolExecutor(HTTP_THREADS, thread_name_prefix="http-scrape")
        loop = asyncio.get_running_loop()
        try:
            body = await asyncio.wait_for(loop.run_in_executor(self.pool, _http_get, full, 6), 8)
            d = decode(body)
            if not isinstance(d, dict):
                raise TrackerError("bad answer")
            if b"failure reason" in d:
                raise TrackerError(str(d[b"failure reason"])[:100])
        except (TrackerError, ValueError, asyncio.TimeoutError, OSError) as e:
            self._failed(t, time.time())
            raise TrackerError(str(e)[:100] or type(e).__name__)
        self._ok(t)
        files = d.get(b"files") if isinstance(d.get(b"files"), dict) else {}
        out = {}
        for ih in ihs:
            f = files.get(ih)
            if isinstance(f, dict):
                s, l = f.get(b"complete", 0), f.get(b"incomplete", 0)
                out[ih] = (s if isinstance(s, int) else 0, l if isinstance(l, int) else 0)
            else:
                out[ih] = (0, 0)
        return out


def scrape_url(url, ihs):
    """The HTTP scrape URL of an announce URL for these infohashes (bytes), or TrackerError (no "announce" in the path)."""
    u = urllib.parse.urlsplit(url)
    path, _, last = u.path.rpartition("/")
    if not last.startswith("announce"):
        raise TrackerError("no scrape URL")
    surl = urllib.parse.urlunsplit((u.scheme, u.netloc, path + "/" + last.replace("announce", "scrape", 1), u.query, ""))
    sep = "&" if "?" in surl else "?"
    return surl + sep + "&".join("info_hash=" + urllib.parse.quote_from_bytes(ih) for ih in ihs)


def _http_get(url, timeout):
    req = urllib.request.Request(url, headers={"User-Agent": "DHTSearch/4.9"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            self_rx = r.read(2_000_000)
            return self_rx
    except Exception as e:
        raise TrackerError(f"{type(e).__name__}: {e}")
