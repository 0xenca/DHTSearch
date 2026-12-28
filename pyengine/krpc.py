"""DHT node (BEP 5) over asyncio UDP, with what the crawler needs:

- answers ping, find_node, get_peers (with tokens), announce_peer and sample_infohashes: other nodes keep us in their
  routing tables only if we answer, and their get_peers / announce_peer queries are the main source of new hashes;
- iterative lookups (find_node, get_peers) and single queries (sample_infohashes, BEP 51);
- a Kademlia routing table with larger far buckets (like libtorrent's extended table: 128, 64, 32, 16, then 8);
- BEP 42: once our external IP is known (the "ip" field of the answers), the node id is derived from it, as nodes that
  enforce BEP 42 expect;
- BEP 33 (DHT scrape): get_peers with scrape=1 is answered with Bloom filters of the seeds (BFsd) and the other peers
  (BFpe) we store, and our own lookups can ask for them (the union estimates the size of the swarm on the DHT);
- BEP 43 (5.7): a read-only node (Node.read_only) puts "ro": 1 in its queries and answers nobody, so other nodes do not
  keep it in their routing tables: it looks up and samples like the others with far fewer packets coming in;
- 5.8: nodes that did not answer a query are remembered for a while (Node.bad, setting dht_bad_min) and lookups skip
  them without sending anything; a get_peers lookup may end once `enough` nodes gave peers (setting lookup_enough).

IPv4 only. Everything received is untrusted: malformed messages are dropped, sizes are bounded.
"""
import asyncio
import hashlib
import heapq
import hmac
import ipaddress
import math
import os
import random
import socket
import struct
import time
from collections import Counter, OrderedDict

from .bencode import decode, encode
from .utp import is_utp

K = 8
QUERY_TIMEOUT = 4.0
STALE_S = 15 * 60                 # a node silent this long is "questionable": pinged before being trusted
TOKEN_ROTATE = 300
PEERS_PER_TORRENT = 100           # what we store for others (announce_peer)
STORED_TORRENTS = 2000
PEER_TTL = 1800
SAMPLE_INTERVAL = 21600           # seconds we ask others to wait before sampling us again (BEP 51)
IN_QPS_MAX = 3000                 # incoming queries answered per second (above: dropped); Node.in_qps_max (setting dht_in_qps)
Q_TYPES = ("ping", "find_node", "get_peers", "announce_peer", "sample_infohashes")   # query names counted one by one
BAD_MIN = 15                      # 5.8: minutes a node that did not answer is skipped by lookups (Node.bad_ttl; 0 = off)
BAD_MAX = 200_000                 # nodes remembered (Node.bad_max; the engine passes this worker's share of dht_bad_max)
MAX_PENDING = 4096                # outstanding transactions
VERSION = b"DS\x04\x09"
BLOOM_BYTES = 256                 # BEP 33: 2048-bit Bloom filters, k = 2
BLOOM_M, BLOOM_K = BLOOM_BYTES * 8, 2


def _crc32c_table():
    t = []
    for i in range(256):
        c = i
        for _ in range(8):
            c = (c >> 1) ^ 0x82F63B78 if c & 1 else c >> 1
        t.append(c)
    return t


_CRC32C = _crc32c_table()


def crc32c(data):
    c = 0xFFFFFFFF
    for b in data:
        c = _CRC32C[(c ^ b) & 0xFF] ^ (c >> 8)
    return c ^ 0xFFFFFFFF


def bep42_id(ip, r=None):
    """Node id for an IPv4 address (BEP 42)."""
    r = random.randrange(8) if r is None else r & 7
    ipn = struct.unpack(">I", socket.inet_aton(ip))[0]
    crc = crc32c(struct.pack(">I", (ipn & 0x030F3FFF) | (r << 29)))
    rest = bytearray(os.urandom(17))
    rest[-1] = r
    return bytes([(crc >> 24) & 0xFF, (crc >> 16) & 0xFF, ((crc >> 8) & 0xF8) | random.randrange(8)]) + bytes(rest)


def bep42_ok(node_id, ip):
    if len(node_id) != 20:
        return False
    r = node_id[19] & 7
    ipn = struct.unpack(">I", socket.inet_aton(ip))[0]
    crc = crc32c(struct.pack(">I", (ipn & 0x030F3FFF) | (r << 29)))
    return (node_id[0] == (crc >> 24) & 0xFF and node_id[1] == (crc >> 16) & 0xFF
            and (node_id[2] & 0xF8) == ((crc >> 8) & 0xF8))


def is_global(ip, allow_private=False):
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if a.version != 4:
        return False
    return allow_private or a.is_global


def pack_nodes(nodes):
    out = []
    for nid, (ip, port) in nodes:
        try:
            out.append(nid + socket.inet_aton(ip) + struct.pack(">H", port))
        except OSError:
            pass
    return b"".join(out)


def unpack_nodes(blob):
    out = []
    if not isinstance(blob, bytes):
        return out
    for i in range(0, len(blob) - 25, 26):
        nid = blob[i:i + 20]
        ip = socket.inet_ntoa(blob[i + 20:i + 24])
        port = struct.unpack(">H", blob[i + 24:i + 26])[0]
        if port:
            out.append((nid, (ip, port)))
    return out


def unpack_peers(values):
    out = []
    if not isinstance(values, list):
        return out
    for v in values[:500]:
        if isinstance(v, bytes) and len(v) == 6:
            port = struct.unpack(">H", v[4:])[0]
            if port:
                out.append((socket.inet_ntoa(v[:4]), port))
    return out


def bloom_add(bf, ip):
    """Inserts an IP address in a BEP 33 Bloom filter (bytearray of BLOOM_BYTES): two 16-bit little-endian indices
    from the SHA-1 of the raw address bytes, bit i = 1 << (i % 8) of byte i // 8."""
    h = hashlib.sha1(ipaddress.ip_address(ip).packed).digest()
    for i in ((h[0] | h[1] << 8) % BLOOM_M, (h[2] | h[3] << 8) % BLOOM_M):
        bf[i >> 3] |= 1 << (i & 7)


def bloom_size(bf):
    """BEP 33 size estimate of a filter (or of the OR of several), as the spec computes it: c = min(m - 1, zero bits),
    log(c / m) / (k * log(1 - 1/m)). A saturated filter (c = 0) is taken as c = 1: the largest value it can express
    (~7800; beyond ~6000 the estimate is unreliable)."""
    zeros = BLOOM_M - sum(bin(b).count("1") for b in bf)
    c = max(1, min(BLOOM_M - 1, zeros))
    return math.log(c / BLOOM_M) / (BLOOM_K * math.log(1 - 1 / BLOOM_M))


def bloom_estimate(bf):
    """Distinct addresses in a filter as an integer (an empty filter is 0)."""
    return 0 if not any(bf) else int(round(bloom_size(bf)))


def addr_key(ip, port):
    """An address as one int (packed IP << 16 | port): ~4x less memory than an (ip, port) tuple key. None if the IP
    does not parse."""
    try:
        b = socket.inet_aton(ip) if ":" not in ip else socket.inet_pton(socket.AF_INET6, ip)
    except (OSError, TypeError, ValueError):
        return None
    return int.from_bytes(b, "big") << 16 | (int(port) & 0xFFFF)


def pack_addr(addr):
    return socket.inet_aton(addr[0]) + struct.pack(">H", addr[1])


def _dist(a, b):
    return int.from_bytes(a, "big") ^ int.from_bytes(b, "big")


class KRPCError(Exception):
    """A query without an answer (timeout, bad answer) or with an error answer (KRPCRemoteError)."""


class KRPCRemoteError(KRPCError):
    """The node answered with a KRPC error (e.g. 204 "method unknown"): it is alive but refused the query."""


class KRPCLocalError(KRPCError):
    """The query was never sent or its answer can no longer arrive (too many pending, socket closed): says nothing
    about the node."""


class Table:
    """Routing table: bucket b holds nodes whose XOR distance to us has bit length b+1 (b = 0 … 159)."""

    def __init__(self, own_id):
        self.own = own_id
        self.buckets = [OrderedDict() for _ in range(160)]       # addr -> [id, last_seen, fails]
        self.where = {}                                          # addr -> bucket index

    @staticmethod
    def capacity(b):
        return max(K, 128 >> (159 - b)) if b >= 155 else K

    def _bucket(self, nid):
        return max(_dist(self.own, nid).bit_length() - 1, 0)

    def __len__(self):
        return len(self.where)

    def add(self, nid, addr, now):
        if nid == self.own or len(nid) != 20:
            return False
        b = self.where.get(addr)
        if b is not None:
            e = self.buckets[b][addr]
            if e[0] != nid:                                      # same address, new id: start over
                del self.buckets[b][addr]
                del self.where[addr]
            else:
                e[1], e[2] = now, 0
                self.buckets[b].move_to_end(addr)
                return True
        b = self._bucket(nid)
        bk = self.buckets[b]
        if len(bk) >= self.capacity(b):
            bad = next((a for a, e in bk.items() if e[2] >= 2 or now - e[1] > 2 * STALE_S), None)
            if bad is None:
                return False
            del bk[bad]
            del self.where[bad]
        bk[addr] = [nid, now, 0]
        self.where[addr] = b
        return True

    def fail(self, addr):
        b = self.where.get(addr)
        if b is None:
            return
        e = self.buckets[b][addr]
        e[2] += 1
        if e[2] >= 3:
            del self.buckets[b][addr]
            del self.where[addr]

    def closest(self, target, n=K):
        allnodes = ((e[0], a) for bk in self.buckets for a, e in bk.items() if e[2] < 2)
        return heapq.nsmallest(n, allnodes, key=lambda x: _dist(x[0], target))

    def stale(self, now, n):
        out = []
        for bk in self.buckets:
            for a, e in bk.items():
                if now - e[1] > STALE_S:
                    out.append(a)
                    if len(out) >= n:
                        return out
        return out

    def nodes(self):
        return [(e[0], a) for bk in self.buckets for a, e in bk.items()]

    def rebuild(self, own_id):
        old = self.nodes()
        self.__init__(own_id)
        now = time.time()
        for nid, a in old:
            self.add(nid, a, now)


class Node(asyncio.DatagramProtocol):
    """One DHT node. `events` receives: get_peers(ih, addr), announce(ih, ip, port, addr), node(addr, id),
    query_in(addr, unsolicited), external_ip(ip). Rates are left to the caller (the engine's token buckets)."""

    def __init__(self, events=None, node_id=None, allow_private=False, stored_torrents=STORED_TORRENTS):
        self.events = events
        self.stored_torrents = int(stored_torrents)     # torrents whose announced peers we keep for others
        self.id = node_id or os.urandom(20)
        self.table = Table(self.id)
        self.allow_private = allow_private
        self.transport = None
        self.pending = {}                       # tid -> (future, addr, timer)
        self._tid = random.randrange(65536)
        self.peers = OrderedDict()              # ih -> OrderedDict((ip, port) -> t); t < 0: announced as a seed (BEP 33)
        self._secret = [os.urandom(16), os.urandom(16)]
        self._secret_at = time.time()
        self._in_window = [0.0, 0]
        self.contacted = OrderedDict()          # addresses we sent to recently (to tell unsolicited queries apart)
        self.ext_votes = {}                     # ip -> set of nodes that said it is our address (distinct voters)
        self.ext_ip = None
        self.stats = Counter()                  # q_in_<type|other>, q_out_<type>, r_in, timeouts, cancelled, dropped, ignored,
        #                                         bad_marked, bad_skipped, lookup_early, bytes_in/out
        self.closed = False
        self.utp = None                         # utp.Mux sharing this socket (uTP datagrams go to it)
        # 5.7 (BEP 43): a read-only node marks its queries "ro": 1, so other nodes do not put it in their routing tables,
        # and does not answer queries (it still reads the infohash of a get_peers): far fewer packets come in
        self.read_only = False
        self.in_qps_max = IN_QPS_MAX
        # 5.8: nodes that let a query time out: addr_key -> when (int s), oldest first; lookups skip them for bad_ttl s
        self.bad = {}
        self.bad_ttl = BAD_MIN * 60
        self.bad_max = BAD_MAX

    # -------------------------------------------------------------- transport
    def connection_made(self, transport):
        self.transport = transport

    def connection_lost(self, exc):
        self.closed = True
        for fut, _a, timer in self.pending.values():
            timer.cancel()
            if not fut.done():
                fut.set_exception(KRPCLocalError("closed"))
        self.pending.clear()

    def error_received(self, exc):
        self.stats["socket_errors"] += 1

    def _send(self, msg, addr):
        if self.transport is None or self.closed:
            return
        data = encode(msg)
        try:
            self.transport.sendto(data, addr)
        except OSError:
            self.stats["socket_errors"] += 1
            return
        self.stats["bytes_out"] += len(data) + 28

    def send_raw(self, data, addr):
        """A datagram that is not KRPC (uTP) through the same socket."""
        if self.transport is None or self.closed:
            raise OSError("socket closed")
        self.transport.sendto(data, addr)

    def datagram_received(self, data, addr):
        addr = (addr[0], addr[1])
        if not is_global(addr[0], self.allow_private):
            return
        if self.utp is not None and data[:1] != b"d" and is_utp(data):
            self.utp.datagram_received(data, addr)
            return
        self.stats["bytes_in"] += len(data) + 28
        try:
            msg = decode(data)
        except ValueError:
            self.stats["bad_in"] += 1
            return
        if not isinstance(msg, dict):
            return
        y = msg.get(b"y")
        if y == b"q":
            self._on_query(msg, addr)
        elif y in (b"r", b"e"):
            self._on_reply(msg, addr, y == b"e")

    # -------------------------------------------------------------- outgoing queries
    def _next_tid(self):
        self._tid = (self._tid + 1) & 0xFFFF
        return struct.pack(">H", self._tid)

    def query(self, addr, q, args=None, timeout=QUERY_TIMEOUT):
        """Future resolving to the answer's "r" dict (KRPCError on timeout or error answer)."""
        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        if len(self.pending) >= MAX_PENDING or self.closed:
            fut.set_exception(KRPCLocalError("busy"))
            return fut
        tid = self._next_tid()
        while tid in self.pending:
            tid = self._next_tid()
        a = {b"id": self.id}
        a.update(args or {})
        timer = loop.call_later(timeout, self._timeout, tid)
        self.pending[tid] = (fut, addr, timer)
        self.contacted[addr] = time.time()
        self.contacted.move_to_end(addr)
        if len(self.contacted) > 20000:
            self.contacted.popitem(last=False)
        self.stats["q_out_" + q] += 1
        msg = {b"t": tid, b"y": b"q", b"q": q.encode(), b"a": a, b"v": VERSION}
        if self.read_only:
            msg[b"ro"] = 1                          # BEP 43: top-level key
        self._send(msg, addr)
        return fut

    def _timeout(self, tid):
        p = self.pending.pop(tid, None)
        if p is None:
            return
        fut, addr, _ = p
        if fut.cancelled():                        # the lookup ended before the answer: says nothing about the node
            self.stats["cancelled"] += 1
            return
        self.stats["timeouts"] += 1
        self.table.fail(addr)
        self.mark_bad(addr)
        if not fut.done():
            fut.set_exception(KRPCError("timeout"))

    # -------------------------------------------------------------- nodes that do not answer (5.8)
    def mark_bad(self, addr, now=None):
        """A node let a query time out: lookups skip it for bad_ttl seconds (oldest forgotten first past bad_max)."""
        if self.bad_ttl <= 0:
            return
        k = addr_key(addr[0], addr[1])
        if k is None:
            return
        b = self.bad
        b.pop(k, None)
        b[k] = int(now if now is not None else time.time())
        self.stats["bad_marked"] += 1
        while len(b) > max(self.bad_max, 1):
            del b[next(iter(b))]

    def is_bad(self, addr, now):
        if not self.bad:
            return False
        k = addr_key(addr[0], addr[1])
        t = self.bad.get(k)
        if t is None:
            return False
        if now - t >= self.bad_ttl:
            del self.bad[k]
            return False
        return True

    def prune_bad(self, now):
        """Forgets the nodes whose time is up (all of them when the setting is 0)."""
        b = self.bad
        if self.bad_ttl <= 0:
            b.clear()
            return
        while b:
            k = next(iter(b))
            if now - b[k] < self.bad_ttl:
                break
            del b[k]

    def _on_reply(self, msg, addr, is_err):
        tid = msg.get(b"t")
        p = self.pending.get(tid) if isinstance(tid, bytes) else None
        if p is None or p[1] != addr:
            return
        del self.pending[tid]
        fut, _, timer = p
        timer.cancel()
        if self.bad:                               # it answers after all
            self.bad.pop(addr_key(addr[0], addr[1]), None)
        if fut.done():
            return
        if is_err:
            fut.set_exception(KRPCRemoteError(repr(msg.get(b"e"))[:80]))
            return
        r = msg.get(b"r")
        if not isinstance(r, dict) or not isinstance(r.get(b"id"), bytes) or len(r[b"id"]) != 20:
            fut.set_exception(KRPCError("bad answer"))
            return
        self.stats["r_in"] += 1
        ip = msg.get(b"ip")
        if isinstance(ip, bytes) and len(ip) == 6:
            self._vote_ip(socket.inet_ntoa(ip[:4]), addr)
        nid = r[b"id"]
        self.table.add(nid, addr, time.time())
        self._event("node", addr, nid, msg.get(b"v"))       # v: the node's client and version (BEP 51 sampling learns by it)
        fut.set_result(r)

    def _vote_ip(self, ip, voter):
        """Our external IP = what 10 DIFFERENT nodes say (one node alone cannot make us block an address)."""
        if not is_global(ip, self.allow_private) or ip == self.ext_ip:
            return
        vs = self.ext_votes.get(ip)
        if vs is None:
            if len(self.ext_votes) > 64:
                self.ext_votes.clear()
            vs = self.ext_votes[ip] = set()
        vs.add(voter[0])
        if len(vs) >= 10:
            best = ip
            self.ext_ip = best
            self.ext_votes.clear()
            self._event("external_ip", best)
            if not bep42_ok(self.id, best):
                self.id = bep42_id(best)
                self.table.rebuild(self.id)

    # -------------------------------------------------------------- incoming queries
    def _token(self, ip, secret=None):
        # opaque write token (BEP 5 leaves the function to the node): HMAC-SHA256 of the asker's IP with a rotating secret
        return hmac.new(secret or self._secret[0], ip.encode(), hashlib.sha256).digest()[:8]

    def _token_ok(self, ip, tok):
        return any(hmac.compare_digest(tok, self._token(ip, s)) for s in self._secret) if isinstance(tok, bytes) else False

    def _on_query(self, msg, addr):
        now = time.time()
        w = self._in_window
        if now - w[0] >= 1.0:
            w[0], w[1] = now, 0
        w[1] += 1
        if w[1] > self.in_qps_max:
            self.stats["dropped"] += 1
            return
        if now - self._secret_at > TOKEN_ROTATE:
            self._secret = [os.urandom(16), self._secret[0]]
            self._secret_at = now
        tid, q, a = msg.get(b"t"), msg.get(b"q"), msg.get(b"a")
        if not isinstance(tid, bytes) or len(tid) > 16 or not isinstance(q, bytes) or not isinstance(a, dict):
            return
        nid = a.get(b"id")
        if not isinstance(nid, bytes) or len(nid) != 20:
            return self._error(tid, addr, 203, "bad id")
        qs = q.decode("latin-1")
        self.stats["q_in_" + (qs if qs in Q_TYPES else "other")] += 1      # bounded keys: the name comes from strangers
        self._event("query_in", addr, addr not in self.contacted)
        if self.read_only:
            self.stats["ignored"] += 1              # BEP 43: no answer, the asker forgets us
            ih = a.get(b"info_hash")
            if q == b"get_peers" and isinstance(ih, bytes) and len(ih) == 20:
                self._event("get_peers", ih.hex(), addr)
            return
        if msg.get(b"ro") != 1 and a.get(b"ro") != 1:   # BEP 43 (top level; inside "a" from older clients)
            self.table.add(nid, addr, now)
        r = {b"id": self.id}
        if q == b"ping":
            pass
        elif q == b"find_node":
            t = a.get(b"target")
            if not isinstance(t, bytes) or len(t) != 20:
                return self._error(tid, addr, 203, "bad target")
            r[b"nodes"] = pack_nodes(self.table.closest(t, K))
        elif q == b"get_peers":
            ih = a.get(b"info_hash")
            if not isinstance(ih, bytes) or len(ih) != 20:
                return self._error(tid, addr, 203, "bad info_hash")
            r[b"token"] = self._token(addr[0])
            vals = self._values(ih, now)
            if vals:
                r[b"values"] = vals
                if a.get(b"scrape") == 1:
                    r[b"BFsd"], r[b"BFpe"] = self._filters(ih)
            r[b"nodes"] = pack_nodes(self.table.closest(ih, K))
            self._event("get_peers", ih.hex(), addr)
        elif q == b"announce_peer":
            ih, tok = a.get(b"info_hash"), a.get(b"token")
            if not isinstance(ih, bytes) or len(ih) != 20 or not isinstance(tok, bytes):
                return self._error(tid, addr, 203, "bad announce")
            if not self._token_ok(addr[0], tok):
                return self._error(tid, addr, 203, "bad token")
            port = addr[1] if a.get(b"implied_port") else a.get(b"port")
            if not isinstance(port, int) or not 0 < port < 65536:
                return self._error(tid, addr, 203, "bad port")
            self._store(ih, (addr[0], port), now, seed=a.get(b"seed") == 1)
            self._event("announce", ih.hex(), addr[0], port, addr)
        elif q == b"sample_infohashes":
            t = a.get(b"target")
            if not isinstance(t, bytes) or len(t) != 20:
                return self._error(tid, addr, 203, "bad target")
            keys = list(self.peers.keys())
            r[b"samples"] = b"".join(random.sample(keys, min(len(keys), 20)))
            r[b"num"] = len(keys)
            r[b"interval"] = SAMPLE_INTERVAL
            r[b"nodes"] = pack_nodes(self.table.closest(t, K))
        else:
            return self._error(tid, addr, 204, "method unknown")
        try:
            self._send({b"t": tid, b"y": b"r", b"r": r, b"ip": pack_addr(addr), b"v": VERSION}, addr)
        except (OSError, ValueError):
            pass

    def _error(self, tid, addr, code, text):
        self._send({b"t": tid, b"y": b"e", b"e": [code, text]}, addr)

    def _store(self, ih, peer, now, seed=False):
        d = self.peers.get(ih)
        if d is None:
            d = self.peers[ih] = OrderedDict()
            if len(self.peers) > self.stored_torrents:
                self.peers.popitem(last=False)
        else:
            self.peers.move_to_end(ih)
        d[peer] = -now if seed else now
        d.move_to_end(peer)
        if len(d) > PEERS_PER_TORRENT:
            d.popitem(last=False)

    def _values(self, ih, now):
        d = self.peers.get(ih)
        if not d:
            return None
        for p in [p for p, t in d.items() if now - abs(t) > PEER_TTL]:
            del d[p]
        if not d:
            del self.peers[ih]
            return None
        ps = list(d.keys())
        return [pack_addr(p) for p in random.sample(ps, min(len(ps), 50))]

    def _filters(self, ih):
        """BEP 33 filters of the peers stored for ih (after _values pruned the expired ones): seeds, other peers."""
        sd, pe = bytearray(BLOOM_BYTES), bytearray(BLOOM_BYTES)
        for (ip, _port), t in (self.peers.get(ih) or {}).items():
            bloom_add(sd if t < 0 else pe, ip)
        return bytes(sd), bytes(pe)

    def _event(self, name, *args):
        if self.events is not None:
            try:
                getattr(self.events, "dht_" + name)(*args)
            except Exception:
                self.stats["event_errors"] += 1

    # -------------------------------------------------------------- iterative lookups
    async def lookup(self, target, q="get_peers", alpha=8, max_queries=100, time_limit=20.0, seeds=(), on_values=None,
                     on_scrape=None, enough=0, first=None, on_first=None, on_pause=None):
        """Iterative find_node / get_peers towards target: ends when the K closest nodes known have all been asked, or
        (enough > 0, 5.8) once `enough` nodes answered with peers. Nodes in `bad` count as failed without a query.
        Calls on_values(list of (ip, port)) as peers arrive and, with on_scrape (get_peers asks scrape=1, BEP 33),
        on_scrape(BFsd, BFpe) for every answer carrying both filters. first (5.10): a node asked at once whatever its
        distance (its BEP 51 sample listed the hash: it stores peers for it); on_first(peers) gets the peers it gives,
        before on_values. on_pause (5.15): with `enough` nodes heard the lookup sends nothing more, takes the answers of the
        queries already sent and waits for the future on_pause() returned; once it is resolved the search goes on to its
        natural end (None = it ends there, as before). Returns the number of queries sent."""
        loop = asyncio.get_running_loop()
        end = loop.time() + time_limit
        cand = {}                                   # addr -> node id (None: a seed whose id is unknown)
        for nid, a in self.table.closest(target, 16):
            cand[a] = nid
        for a in seeds:
            cand.setdefault(tuple(a), None)
        asked, failed = set(), set()
        running = {}                                # future -> addr
        sent = 0
        key = b"info_hash" if q == "get_peers" else b"target"
        extra = {b"scrape": 1} if on_scrape is not None and q == "get_peers" else {}
        far = 1 << 161
        gave = 0                                    # nodes that answered with peers
        first_gave = False
        more = None                                 # paused: the future that says "go on"
        try:
            if first is not None:
                asked.add(first)
                sent += 1
                self.stats["first_asked"] += 1
                running[self.query(first, q, {key: target, **extra})] = first
            while loop.time() < end or more is not None:
                if more is not None and (more.done() or not running):
                    t = loop.time()
                    await more
                    end += loop.time() - t          # the time spent waiting is not search time
                    more, enough = None, 0
                now = time.time()
                while True:
                    best = sorted((x for x in cand.items() if x[0] not in failed),
                                  key=lambda x: _dist(x[1], target) if x[1] else far)[:K]
                    skip = [a for a, _ in best if a not in asked and self.is_bad(a, now)]
                    if not skip:
                        break
                    failed.update(skip)             # did not answer a moment ago: not asked again (5.8)
                    self.stats["bad_skipped"] += len(skip)
                todo = [a for a, _ in best if a not in asked]
                if not todo and not running:
                    break
                for a in todo if more is None else ():
                    if len(running) >= alpha or sent >= max_queries:
                        break
                    asked.add(a)
                    sent += 1
                    running[self.query(a, q, {key: target, **extra})] = a
                if not running:
                    break
                done, _ = await asyncio.wait(list(running), timeout=max(end - loop.time(), 0.01),
                                             return_when=asyncio.FIRST_COMPLETED)
                for f in done:
                    a = running.pop(f)
                    if f.cancelled() or f.exception() is not None:
                        failed.add(a)
                        continue
                    r = f.result()
                    cand[a] = r[b"id"]
                    for nid, na in unpack_nodes(r.get(b"nodes"))[:16]:
                        if na not in cand and na != a and is_global(na[0], self.allow_private):
                            cand[na] = nid
                    if on_values is not None and b"values" in r:
                        ps = [p for p in unpack_peers(r[b"values"]) if is_global(p[0], self.allow_private)]
                        if ps:
                            gave += 1
                            if a == first:
                                first_gave = True
                                self.stats["first_gave"] += 1
                                if on_first is not None:
                                    on_first(ps)
                            on_values(ps)
                    if on_scrape is not None:
                        sd, pe = r.get(b"BFsd"), r.get(b"BFpe")
                        if isinstance(sd, bytes) and isinstance(pe, bytes) and len(sd) == len(pe) == BLOOM_BYTES:
                            on_scrape(sd, pe)
                if sent >= max_queries and not running:
                    break
                if 0 < enough <= gave and more is None:
                    self.stats["lookup_early"] += 1     # enough nodes gave peers: the rest would mostly repeat them
                    if on_pause is None:
                        break
                    more = on_pause()
        finally:
            if first_gave and gave == 1:
                self.stats["first_only"] += 1       # no other node gave peers while the search ran
            for f in running:
                if not f.done():
                    f.cancel()
        return sent
