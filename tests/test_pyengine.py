"""The own engine (pyengine/) on 127.0.0.1, no Internet:

- bencoding limits, MSE both ways (RC4 and plain selected, unknown torrent), BEP 42 node ids (spec vectors);
- DHT: an iterative get_peers through 3 nodes finds a stored peer; a read-only node (BEP 43, 5.7) and the queries/s cap;
- peer connections: MSE refused -> plain, plain-only peer with "require", lazy bitfield + have = seeder, half bitfield = leecher;
- OwnEngine in a thread with a worker's RemoteStore: fetch with a known peer (metadata, files, health breakdown, peers),
  a UDP tracker (scrape + announce peers, probe_trackers on), a re-scan without trackers (BEP 33 estimate), a re-scan
  of a leecher, a probe without peers given up, an announce_peer and
  BEP 51 samples arriving from another DHT node, an incoming peer connection;
- BEP 51 sampling (5.4, no network): nodes that answered first when due, one query per new node, best client first,
  KRPC error / timeout / local error handling, answering nodes saved across a restart;
- unreachable peers (5.5, no network): which connect errors mark an address, TTL, cap, skipped by every probe, setting 0 = off;
- ShardedCrawler with engine "own" and a real Store: the seeder found through the DHT, the torrent indexed.
"""
import asyncio
import os
import queue
import shutil
import socket
import struct
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from pyengine import krpc, mse, peerwire, utp  # noqa: E402
from pyengine.bencode import BencodeError, decode, decode_prefix, encode  # noqa: E402
from pyengine.engine import OwnEngine, extract  # noqa: E402
from pyengine.selftest import FakeSeeder, SimpleJob, make_torrent, run as selftest  # noqa: E402


def wait_for(cond, timeout=20, step=0.05, what="condition"):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(step)
    raise AssertionError(f"timed out waiting for {what}")


def free_port():
    while True:
        u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        u.bind(("127.0.0.1", 0))
        p = u.getsockname()[1]
        t = socket.socket()
        try:
            t.bind(("127.0.0.1", p))
            return p
        except OSError:
            continue
        finally:
            u.close()
            t.close()


class Aux:
    """An asyncio loop in a thread for the fake peers, tracker and DHT nodes."""

    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self.t = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.t.start()

    def call(self, coro, timeout=30):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def close(self):
        self.loop.call_soon_threadsafe(self.loop.stop)


class FakeTracker(asyncio.DatagramProtocol):
    def __init__(self, peers, only=None):
        self.peers, self.t, self.only = peers, None, only        # peers handed out only for `only` (an info hash)
        self.scrapes = self.announces = self.stopped = 0

    def connection_made(self, t):
        self.t = t

    def datagram_received(self, data, addr):
        if len(data) < 16:
            return
        cid, action, tx = struct.unpack(">QII", data[:16])
        if action == 0:
            self.t.sendto(struct.pack(">IIQ", 0, tx, 0xC0FFEE), addr)
        elif action == 2:
            n = (len(data) - 16) // 20
            self.scrapes += 1
            self.t.sendto(struct.pack(">II", 2, tx) + struct.pack(">III", 5, 9, 2) * n, addr)
        elif action == 1:
            event = struct.unpack(">I", data[80:84])[0]
            if event == 3:
                self.stopped += 1
                return
            self.announces += 1
            peers = self.peers if self.only is None or data[16:36] == self.only else []
            body = b"".join(socket.inet_aton(ip) + struct.pack(">H", p) for ip, p in peers)
            self.t.sendto(struct.pack(">IIIII", 1, tx, 1800, 2, 5) + body, addr)


def main():
    # ------------------------------------------------------------------ self-test (also part of app.py --selftest)
    assert selftest(verbose=False) == 0, "pyengine.selftest"
    print("self-test (MSE, DHT queries, ut_metadata plain/MSE, corrupt metadata): OK")

    # ------------------------------------------------------------------ bencoding
    assert decode(b"d1:ai-3e1:bl2:xyee") == {b"a": -3, b"b": [b"xy"]}
    assert decode_prefix(b"d1:ai1eeTAIL") == ({b"a": 1}, 8)
    for bad in (b"i01e", b"i-0e", b"ie", b"5:abc", b"l", b"d1:a", b"di1ei2ee", b"x", b"9999999999999:a", b"l" * 100 + b"e" * 100,
                b"d1:ai1ee!"):
        try:
            decode(bad)
            raise AssertionError(bad)
        except (BencodeError, ValueError):
            pass
    assert encode({"b": 1, "a": [b"\x00", "ñ"]}) == b"d1:al1:\x002:\xc3\xb1e1:bi1ee"
    print("bencoding (strict, bounded): OK")

    # ------------------------------------------------------------------ writes to a lost TCP connection (5.2.1)
    class W:                                            # an asyncio StreamWriter as far as Stream.write is concerned
        def __init__(self):
            self.out, self.lost = [], False

        def write(self, data):
            self.out.append(data)

        def is_closing(self):
            return self.lost
    w = W()
    s = mse.Stream(None, w)
    s.write(b"abc")
    assert w.out == [b"abc"] and s.tx == 3
    w.lost = True
    for _ in range(300):                                # a burst of ut_metadata requests after a RST
        s.write(b"xyz")
    assert w.out == [b"abc"] and s.tx == 3, "nothing written (asyncio would log every write) and nothing counted"

    class U:                                            # utp.UtpConn has no is_closing: Stream writes as before
        out = []

        def write(self, data):
            self.out.append(data)
    u = U()
    mse.Stream(None, u).write(b"q")
    assert u.out == [b"q"]
    print("Stream.write: writes to a lost TCP connection dropped silently, uTP unchanged: OK")

    import settings as SET
    assert "engine" not in SET.SPEC and "engine" in SET.OBSOLETE, "5.0: one engine"
    d0 = tempfile.mkdtemp()
    SET.save(d0, {"max_probes": 50})
    import json as _json
    with open(os.path.join(d0, SET.FILE)) as f:
        raw = _json.load(f)
    raw["values"]["engine"] = "mixed"                   # written by ≤ 4.12
    with open(os.path.join(d0, SET.FILE), "w") as f:
        _json.dump(raw, f)
    assert SET.load(d0) == {"max_probes": 50}
    print("old engine setting ignored: OK")

    # ------------------------------------------------------------------ BEP 42 (vectors from the specification)
    for ip, r, prefix in (("124.31.75.21", 1, "5fbfbf"), ("21.75.31.124", 86, "5a3ce9"), ("65.23.51.170", 22, "a5d432"),
                          ("84.124.73.14", 65, "1b0321"), ("43.213.53.83", 90, "e56f6c")):
        nid = bytes.fromhex(prefix) + os.urandom(16) + bytes([r])
        nid = nid[:2] + bytes([(nid[2] & 0xF8) | 3]) + nid[3:]
        assert krpc.bep42_ok(nid, ip), ip
        mine = krpc.bep42_id(ip)
        assert krpc.bep42_ok(mine, ip) and not krpc.bep42_ok(mine, "1.2.3.4")
    assert krpc.crc32c(b"123456789") == 0xE3069283
    print("BEP 42 node ids (spec vectors, crc32c): OK")

    _bep51_sampling()
    _bep51_rotation()
    _dead_peers()
    _probe_endings()

    aux = Aux()
    try:
        _protocols(aux)
        _engine(aux)
    finally:
        aux.close()
    _sharded()
    print("ALL OK (pyengine)")


def _protocols(aux):
    async def mse_cases():
        ih = os.urandom(20)
        res = {}

        async def serve(r, w):
            try:
                st, _k, ia = await mse.respond(r, w, b"", [ih], prefer=mse.CRYPTO_PLAIN)
                res["ia"] = ia
                st.write(await st.read_exactly(3))
                await st.drain()
            except mse.MSEError as e:
                res["err"] = str(e)
            w.close()
        srv = await asyncio.start_server(serve, "127.0.0.1", 0)
        port = srv.sockets[0].getsockname()[1]
        r, w = await asyncio.open_connection("127.0.0.1", port)
        st, sel = await mse.initiate(r, w, ih, b"IA")
        st.write(b"abc")
        await st.drain()
        echo = await asyncio.wait_for(st.read_exactly(3), 5)
        w.close()
        assert sel == mse.CRYPTO_PLAIN and echo == b"abc" and res["ia"] == b"IA" and not st.encrypted
        r, w = await asyncio.open_connection("127.0.0.1", port)
        try:
            await mse.initiate(r, w, os.urandom(20), b"IA", timeout=3)
            raise AssertionError("unknown torrent accepted")
        except (mse.MSEError, asyncio.IncompleteReadError, OSError):
            pass
        w.close()
        srv.close()
        await asyncio.sleep(0.05)
        assert "unknown" in res.get("err", ""), res
    aux.call(mse_cases())
    print("MSE: plain selected by the responder, unknown torrent refused: OK")

    async def lookup_case():
        loop = asyncio.get_running_loop()
        nodes, tr = [], []
        for _ in range(3):
            n = krpc.Node(None, allow_private=True)
            t, _ = await loop.create_datagram_endpoint(lambda n=n: n, local_addr=("127.0.0.1", 0))
            nodes.append((n, t.get_extra_info("sockname")[:2]))
            tr.append(t)
        (a, _aa), (b, ba), (c, ca) = nodes
        await a.query(ba, "ping")
        await b.query(ca, "ping")                       # a knows b, b knows c
        ih = os.urandom(20)
        c._store(ih, ("127.0.0.1", 6000), time.time())
        found = []
        sent = await a.lookup(ih, "get_peers", on_values=found.extend, time_limit=5)
        for t in tr:
            t.close()
        assert found == [("127.0.0.1", 6000)] and sent >= 2, (found, sent)
        assert any(addr == ca for _nid, addr in a.table.nodes()), "a learned c during the lookup"
    aux.call(lookup_case())
    print("DHT: iterative get_peers through 3 nodes finds the stored peer: OK")

    async def read_only_case():                         # 5.7, BEP 43 (setting dht_full_nodes) and the dht_in_qps cap
        loop = asyncio.get_running_loop()

        class Ev:
            def __init__(self):
                self.gp = []

            def dht_get_peers(self, ih, addr):
                self.gp.append(ih)
        ev = Ev()
        full, ro = krpc.Node(None, allow_private=True), krpc.Node(ev, allow_private=True)
        ro.read_only = True
        tf, _ = await loop.create_datagram_endpoint(lambda: full, local_addr=("127.0.0.1", 0))
        tr, _ = await loop.create_datagram_endpoint(lambda: ro, local_addr=("127.0.0.1", 0))
        fa, ra = tf.get_extra_info("sockname")[:2], tr.get_extra_info("sockname")[:2]
        try:
            r = await ro.query(fa, "ping")                  # a read-only node asks as usual (and learns the full one)…
            assert r[b"id"] == full.id and any(a == fa for _n, a in ro.table.nodes())
            assert not any(a == ra for _n, a in full.table.nodes()), "…but is not put in the full node's table"
            ih = os.urandom(20)
            try:
                await full.query(ra, "get_peers", {b"info_hash": ih}, timeout=0.5)
                raise AssertionError("a read-only node answered")
            except krpc.KRPCError:
                pass
            assert ro.stats["ignored"] == 1 and ro.stats["q_in_get_peers"] == 1 and ev.gp == [ih.hex()], (ro.stats, ev.gp)
            ro.read_only, ro.in_qps_max = False, 2          # full again; at most 2 answered per second
            ro._in_window = [0.0, 0]
            res = await asyncio.gather(*(full.query(ra, "ping", timeout=0.5) for _ in range(4)), return_exceptions=True)
            assert sum(isinstance(x, dict) for x in res) == 2 and ro.stats["dropped"] == 2, (res, ro.stats)
            try:
                await ro.query(fa, "x" * 30)                # an unknown query name: counted as "other" (bounded keys)
                raise AssertionError("an unknown query answered")
            except krpc.KRPCRemoteError:
                pass
        finally:
            tf.close()
            tr.close()
        assert full.stats["q_in_other"] == 1 and not any(k.startswith("q_in_x") for k in full.stats), dict(full.stats)
    aux.call(read_only_case())
    print("DHT: read-only node (BEP 43) asks but is not kept and answers nobody; queries/s cap; bounded query names: OK")

    async def silent_and_enough_case():                 # 5.8: settings dht_bad_min / dht_bad_max and lookup_enough
        loop = asyncio.get_running_loop()
        a = krpc.Node(None, allow_private=True)
        ta, _ = await loop.create_datagram_endpoint(lambda: a, local_addr=("127.0.0.1", 0))
        mute, _ = await loop.create_datagram_endpoint(asyncio.DatagramProtocol, local_addr=("127.0.0.1", 0))
        ma = mute.get_extra_info("sockname")[:2]
        ih = os.urandom(20)
        holders, ts = [], [ta, mute]
        for i in range(3):                              # three nodes that store peers for ih
            n = krpc.Node(None, allow_private=True)
            t, _ = await loop.create_datagram_endpoint(lambda n=n: n, local_addr=("127.0.0.1", 0))
            ts.append(t)
            n._store(ih, ("127.0.0.1", 6100 + i), time.time())
            holders.append(t.get_extra_info("sockname")[:2])
        try:
            try:
                await a.query(ma, "ping", timeout=0.3)
                raise AssertionError("a mute socket answered")
            except krpc.KRPCError:
                pass
            assert a.is_bad(ma, time.time()) and a.stats["bad_marked"] == 1 and a.stats["timeouts"] == 1, dict(a.stats)
            for h in holders:
                await a.query(h, "ping")                # a knows the three holders
            q0 = a.stats["q_out_get_peers"]
            found = []
            sent = await a.lookup(ih, "get_peers", alpha=1, time_limit=5, seeds=[ma], on_values=found.extend, enough=1)
            assert sent == 1 and len(found) == 1 and a.stats["lookup_early"] == 1, (sent, found, dict(a.stats))
            assert a.stats["bad_skipped"] >= 1 and a.stats["q_out_get_peers"] == q0 + 1, "the mute node was not asked"
            found = []
            sent = await a.lookup(ih, "get_peers", alpha=1, time_limit=5, on_values=found.extend)   # enough=0: all asked
            assert sent >= 3 and len(set(found)) == 3 and a.stats["lookup_early"] == 1, (sent, found)
            found, held = [], []                        # 5.15: paused after enough nodes, resumed on demand

            def pause():
                held.append(loop.create_future())
                return held[-1]
            t = asyncio.ensure_future(a.lookup(ih, "get_peers", alpha=1, time_limit=5, on_values=found.extend, enough=1,
                                               on_pause=pause))
            await asyncio.sleep(0.5)
            assert len(held) == 1 and len(found) == 1 and not t.done(), "waits without asking anyone else"
            held[0].set_result(None)
            sent = await asyncio.wait_for(t, 5)
            assert sent >= 3 and len(set(found)) == 3 and len(held) == 1 and a.stats["lookup_early"] == 2, (sent, found)
            t = asyncio.ensure_future(a.lookup(ih, "get_peers", time_limit=5, on_values=found.extend, enough=1,
                                               on_pause=pause))
            await asyncio.sleep(0.5)
            assert not t.done()
            t.cancel()                                  # the probe ended while its search was paused
            await asyncio.gather(t, return_exceptions=True)
            assert t.cancelled()
            ih2, far_ih = os.urandom(20), []            # 5.10: `first` is asked although the table does not know it
            o = krpc.Node(None, allow_private=True)
            to, _ = await loop.create_datagram_endpoint(lambda: o, local_addr=("127.0.0.1", 0))
            ts.append(to)
            o._store(ih2, ("127.0.0.1", 6200), time.time())
            oa, found = to.get_extra_info("sockname")[:2], []
            await a.lookup(ih2, "get_peers", time_limit=5, on_values=found.extend, first=oa, on_first=far_ih.extend)
            assert found == far_ih == [("127.0.0.1", 6200)], (found, far_ih)
            assert (a.stats["first_asked"], a.stats["first_gave"], a.stats["first_only"]) == (1, 1, 1), dict(a.stats)
            await a.lookup(ih2, "get_peers", time_limit=5, first=ma)          # a silent one: the search just goes on
            assert (a.stats["first_asked"], a.stats["first_gave"]) == (2, 1), dict(a.stats)
            a.mark_bad(holders[0])
            await a.query(holders[0], "ping")           # it answers: forgotten at once
            assert not a.is_bad(holders[0], time.time()) and len(a.bad) == 1
        finally:
            for t in ts:
                t.close()
    aux.call(silent_and_enough_case())
    print("DHT: silent nodes skipped by lookups without a query, forgotten when they answer; early end with enough nodes: OK")

    info, ih, n = make_torrent(n_files=2, size=70000)

    async def wire_cases():
        out = {}
        for name, kw, enc in (("fallback", dict(mode="plain"), "prefer"), ("require", dict(mode="plain"), "require"),
                              ("lazy", dict(partial=True), "plain"), ("leecher", dict(seed=False), "plain")):
            sd = await FakeSeeder(info, ih, n, **kw).start()
            job = SimpleJob(ih)
            s = await peerwire.connect(job, "127.0.0.1", sd.port, peerwire.make_peer_id(), enc, 3, 6)
            sd.close()
            out[name] = (job, s, sd)
        wrong = await FakeSeeder(info, os.urandom(20), n).start()
        job = SimpleJob(ih)
        s = await peerwire.connect(job, "127.0.0.1", wrong.port, peerwire.make_peer_id(), "plain", 3, 4)
        wrong.close()
        out["wrong"] = (job, s, wrong)
        return out
    r = aux.call(wire_cases(), 60)
    job, s, sd = r["fallback"]
    assert job.info_bytes == info and not s.encrypted and sd.connections == 2, "MSE refused -> plain on a 2nd connection"
    job, s, sd = r["require"]
    assert job.info_bytes is None and not s.handshaken, "require: a plain-only peer is not used"
    job, s, _ = r["lazy"]
    assert job.info_bytes == info and s.seeder(job.num_pieces) is True and not s.have_all, "lazy bitfield + have = seeder"
    job, s, _ = r["leecher"]
    assert job.info_bytes == info and s.seeder(job.num_pieces) is False, "half the pieces = leecher"
    job, s, _ = r["wrong"]
    assert not s.handshaken and job.info_bytes is None and not job.sessions, s.error   # a peer without it hangs up
    assert peerwire.client_name(b"-qB4630-abcdefghijkl") == "qBittorrent 4.6.3.0"
    assert peerwire.client_name(b"x" * 20, b"Transmission 4.0<script>") == "Transmission 4.0script"
    assert peerwire.looks_seed_bits(b"\xff\xff\xe0") and not peerwire.looks_seed_bits(b"\xff\xa0")
    print("peer wire: MSE -> plain fallback, require, lazy bitfield seeder, leecher, wrong torrent, client names: OK")

    blob, _ih, _n = make_torrent(n_files=2)
    x = extract(decode(blob))
    assert x["name"] == "selftest" and x["file_count"] == 2 and x["files"][0][0] == "selftest/dir0/file0.bin"
    assert x["size"] == 40000 + 40001 and x["piece_length"] == 16384 and x["private"] is False
    single = extract({b"name": b"one.iso", b"length": 5, b"piece length": 16384, b"private": 1})
    assert single["files"] == [("one.iso", 5)] and single["category"] and single["private"] is True
    padded = extract({b"name": b"h", b"piece length": 16384, b"files": [
        {b"length": 3, b"path": [b"a.mkv"]}, {b"length": 9, b"path": [b".pad", b"9"], b"attr": b"p"}]})
    assert padded["file_count"] == 1 and padded["size"] == 3
    print("metadata extraction (multi-file, single file, padding files): OK")


def _dead_peers():
    """5.5: an address that did not connect is skipped by every probe for dead_peer_min minutes (cap dead_peers_max)."""
    import errno
    import pyengine.engine as E
    from shards import RemoteStore
    assert E.dead_error("connect: TimeoutError") and E.dead_error(f"connect: [Errno {errno.ECONNREFUSED}] Connect call failed")
    assert E.dead_error(f"connect: [Errno {errno.EHOSTUNREACH}] No route to host")
    assert not E.dead_error(f"connect: [Errno {errno.EMFILE}] Too many open files") and not E.dead_error("OSError: x")
    assert not E.dead_error("") and not E.dead_error("IncompleteReadError: 0 bytes"), "only connect errors"
    tmp = tempfile.mkdtemp(prefix="dead-")
    st = RemoteStore(tmp)
    eng = OwnEngine(st, {"port": 1, "allow_private": True, "utp": False, "connection_speed": 100, "dead_peer_min": 30,
                         "dead_peers_max": 3, "state_file": os.path.join(tmp, "dht_state.bin")})
    now = int(time.time())                          # 5.6: times are kept as whole seconds
    a, b, c, d = (("10.9.0.1", 1001), ("10.9.0.2", 1002), ("10.9.0.3", 1003), ("10.9.0.4", 1004))
    for x in (a, b, c):
        eng.mark_dead(x, now)
    eng.mark_dead(a, now + 1)                       # marked again: the newest
    eng.mark_dead(d, now + 2)                       # over the cap: the oldest (b) is forgotten
    K = lambda *xs: [E.peer_key(*x) for x in xs]       # 5.6: addresses are kept as one int each
    assert list(eng.dead_peers) == K(c, a, d) and st.counters["dead_peers_marked"] == 5, list(eng.dead_peers)
    assert E.peer_key("10.9.0.1", 1001) == (10 << 40 | 9 << 32 | 1 << 16 | 1001) and E.peer_key("::1", 80) == (1 << 16 | 80)
    assert E.peer_key("not an ip", 1) is None
    eng.mark_dead(("not an ip", 1), now)
    assert len(eng.dead_peers) == 3 and st.counters["dead_peers_marked"] == 5, "an address that does not parse is not kept"
    assert eng.is_dead(a, now + 60) and not eng.is_dead(b, now + 60)
    assert not eng.is_dead(c, now + 30 * 60 + 1) and E.peer_key(*c) not in eng.dead_peers, "expired: forgotten when looked up"
    eng._prune_dead(now + 30 * 60 + 1.5)
    assert list(eng.dead_peers) == K(d), "pruned from the old end"
    # a probe skips a dead address without spending a connection attempt; the live one is tried
    job = E.Job(eng, "ab" * 20, "fetch", 30)
    eng.jobs[job.ih] = job
    live = ("10.9.0.9", 1009)
    eng.mark_dead(a)
    assert job.add_peers([a, live]) == 2
    tasks = []

    class Task:                                          # hashable (job.tasks is a set)
        def add_done_callback(self, cb):
            pass

    class Loop:
        def create_task(self, coro):
            coro.close()                                 # no connection is made in this test
            tasks.append(Task())
            return tasks[-1]
    eng.loop, eng._ctok_t = Loop(), time.time() - 1
    eng._connect_round()
    assert job.attempts == 1 and len(tasks) == 1 and a in job.tried and live in job.tried, (job.attempts, job.tried)
    assert st.counters["dead_peer_skips"] == 1 and a in job.cand, "still a candidate: the probe failed for nobody accepting"
    # what marks an address: an outgoing connection that never connected with a timeout / refused, not incoming ones
    class Sess:                                          # what on_closed reads of a peerwire.Session (hashable)
        def __init__(self, ip, err, incoming):
            self.ip, self.port, self.error, self.incoming, self.stream, self.transport = ip, 2000, err, incoming, None, None

    def sess(ip, err, incoming=False):
        return Sess(ip, err, incoming)
    job.on_closed(sess("10.9.1.1", "connect: TimeoutError"), False)
    job.on_closed(sess("10.9.1.2", "connect: TimeoutError", incoming=True), False)
    job.on_closed(sess("10.9.1.3", f"connect: [Errno {errno.EMFILE}] Too many open files"), False)
    job.on_closed(sess("10.9.1.4", "PeerError: bad handshake"), True)
    assert E.peer_key("10.9.1.1", 2000) in eng.dead_peers and len(eng.dead_peers) == 3, list(eng.dead_peers)
    assert eng.mem_diag()["dead_peers"] == 3
    # 5.15: a peer that completed a handshake goes first; one that stops connecting is no longer good
    good, other = ("10.9.2.1", 2001), ("10.9.2.2", 2002)
    eng.mark_good(good)
    j2 = E.Job(eng, "cd" * 20, "fetch", 30)
    j2.add_peers([other, good])
    assert list(j2.queue) == [good, other]
    # …and with the metadata in hand a fetch opens after_meta_conns more at most, a re-scan is not limited
    eng.cfg["after_meta_conns"] = 1
    j2.info_bytes = b"d"
    assert j2.may_connect()
    j2.after_meta = 1
    assert not j2.may_connect()
    j2.kind = "refresh"
    assert j2.may_connect()
    eng.mark_dead(good, now)
    assert not eng.is_good(good)
    del eng.dead_peers[E.peer_key(*good)]
    eng.cfg["good_peers_max"] = 2
    for i in range(4):
        eng.mark_good(("10.9.3.1", 3000 + i))
    assert len(eng.good_peers) == 2 and eng.is_good(("10.9.3.1", 3003))
    assert [E.hs_fail_kind(x) for x in ("TimeoutError: ", "IncompleteReadError: 0 bytes", "PeerError: other torrent", "MSEError: x")] \
        == ["timeout", "closed", "torrent", "other"]
    # 5.7: how outgoing sessions end (Analytics → Connections); incoming ones and handshaken ones are not counted here
    assert st.counters["conn_fail_timeout"] == 1 and st.counters["conn_fail_other"] == 1, dict(st.counters)
    assert E.fail_kind(f"connect: [Errno {errno.ECONNREFUSED}] Connect call failed") == "refused"
    assert E.fail_kind(f"connect: [Errno {errno.ENETUNREACH}] Network is unreachable") == "unreach"
    assert E.fail_kind("connect: ConnectionResetError") == "other" and E.fail_kind("connect: TimeoutError") == "timeout"
    job.on_closed(sess("10.9.1.6", f"connect: [Errno {errno.EHOSTUNREACH}] No route to host"), False)
    s7 = sess("10.9.1.7", "MSEError: refused")
    s7.transport = "tcp"                                 # opened, no BitTorrent handshake
    job.on_closed(s7, False)
    job.on_closed(sess("10.9.1.8", ""), False)           # the probe ended while it was connecting
    assert (st.counters["conn_fail_unreach"], st.counters["conn_hs_fail"], st.counters["conn_cancelled"]) == (1, 1, 1)
    job.note("conn_tcp_joined")
    assert st.counters["conn_tcp_joined"] == 1
    # 5.7: peer_transport → what peerwire.connect gets (mux or None, TCP allowed)
    mux = object()
    eng.utp = mux
    for mode, want in (("both", (mux, True)), ("utp", (mux, False)), ("tcp", (None, True)), ("bogus", (mux, True))):
        eng.cfg["utp"] = True
        eng.apply_setting("peer_transport", mode)
        assert eng._transport() == want, (mode, eng._transport())
    eng.cfg["utp"] = False                               # the older cfg switch still means TCP only
    eng.apply_setting("peer_transport", "utp")
    assert eng._transport() == (None, True)
    eng.utp = None
    # 5.7: workers from dht_full_nodes on run a read-only DHT node (BEP 43); dht_in_qps is this worker's share already
    eng.node, eng.worker_index = krpc.Node(None, allow_private=True), 2
    eng.apply_setting("dht_full_nodes", 2)
    assert eng.node.read_only and eng.live["dht_read_only"]
    eng.apply_setting("dht_full_nodes", 3)
    eng.apply_setting("dht_in_qps", 250)
    assert not eng.node.read_only and eng.node.in_qps_max == 250
    # the node's query counts become store counters (deltas: nothing is counted twice)
    eng.node.stats.update({"q_in_get_peers": 5, "q_out_find_node": 7, "ignored": 2, "dropped": 1, "timeouts": 3})
    eng._dht_counters()
    eng.node.stats["q_in_get_peers"] += 1
    eng._dht_counters()
    got = {k: st.counters[k] for k in ("dht_q_in_get_peers", "dht_q_out_find_node", "dht_q_in_ignored", "dht_q_in_dropped",
                                        "dht_q_timeouts")}
    assert got == {"dht_q_in_get_peers": 6, "dht_q_out_find_node": 7, "dht_q_in_ignored": 2, "dht_q_in_dropped": 1,
                   "dht_q_timeouts": 3}, got
    from shards import flow_counts
    fc = flow_counts(dict(st.counters))
    assert fc["qo"] == 7 and fc["qi"] == 6 + 1 and fc["ft"] == fc["fu"] == 0, fc
    # 5.8: silent DHT nodes (TTL, cap, off at 0) and their counters
    nd, t0 = eng.node, time.time()
    eng.apply_setting("dht_bad_min", 10)
    eng.apply_setting("dht_bad_max", 2)
    assert nd.bad_ttl == 600 and nd.bad_max == 2
    for i in range(3):
        nd.mark_bad((f"10.8.0.{i}", 6881), now=t0 + i)
    assert len(nd.bad) == 2 and not nd.is_bad(("10.8.0.0", 6881), t0 + 5), "the cap forgets the oldest"
    assert nd.is_bad(("10.8.0.2", 6881), t0 + 5) and not nd.is_bad(("10.8.0.2", 6881), t0 + 2 + 600), "expired"
    nd.prune_bad(t0 + 1 + 600)
    assert not nd.bad
    nd.mark_bad(("10.8.0.9", 6881))
    eng.apply_setting("dht_bad_min", 0)                  # off: forgotten, nothing marked
    nd.mark_bad(("10.8.0.10", 6881))
    assert not nd.bad and not nd.is_bad(("10.8.0.9", 6881), time.time())
    nd.stats.update({"bad_skipped": 4, "lookup_early": 2, "cancelled": 1})
    eng._dht_counters()
    assert (st.counters["dht_q_skipped_bad"], st.counters["dht_lookups_early"], st.counters["dht_q_cancelled"],
            st.counters["dht_bad_marked"]) == (4, 2, 1, 4), dict(st.counters)
    assert flow_counts(dict(st.counters))["qo"] == 7, "skipped queries were never sent"
    eng.node = None
    eng.apply_setting("dead_peer_min", 0)                # off: nothing is remembered or skipped
    eng.mark_dead(("10.9.1.5", 1))
    assert not eng.is_dead(("10.9.1.1", 2000), time.time())
    eng._prune_dead(time.time())
    assert not eng.dead_peers
    shutil.rmtree(tmp, ignore_errors=True)
    print("unreachable peers: errors that mark, TTL, cap, skipped without an attempt, off at 0; 5.7: session endings counted, "
          "transport modes; 5.8: silent DHT nodes: OK")


def _probe_endings():
    """5.6: a fetch with nothing left to try looks the DHT up again after relookup_s (fetch_lookups in all) and ends
    fetch_idle_end_s later, counted with its usual reason + probe_idle_end; anything alive keeps it; 0 = old behaviour."""
    import pyengine.engine as E
    from shards import RemoteStore
    tmp = tempfile.mkdtemp(prefix="ends-")
    st = RemoteStore(tmp)
    eng = OwnEngine(st, {"port": 1, "allow_private": True, "utp": False, "nopeer_giveup": 0, "fetch_lookups": 2,
                         "relookup_s": 20, "fetch_idle_end_s": 5, "state_file": os.path.join(tmp, "dht_state.bin")})

    class Done:                                          # a finished DHT lookup task
        def done(self):
            return True
    looked = []

    def lookup(job):
        looked.append(job.ih)
        job.lookups += 1
        job.lookup_task = Done()
    # 5.10.1: only re-scans ask for the BEP 33 filters (libtorrent sends them instead of the peers)
    asked = {}

    class Nd:
        async def lookup(self, ih, q, **kw):
            asked[len(asked)] = kw["on_scrape"] is not None
    eng.node = Nd()

    async def both():
        eng.loop = asyncio.get_running_loop()
        for kind in ("fetch", "refresh"):
            jb = E.Job(eng, "b1" * 20, kind, 60)
            OwnEngine._lookup(eng, jb)
            await jb.lookup_task
    asyncio.run(both())
    assert asked == {0: False, 1: True}, asked
    eng.node = eng.loop = None
    st.counters.clear()
    eng._lookup = lookup

    def new_job(ih):
        job = E.Job(eng, ih, "fetch", 60)
        eng.jobs[ih] = job
        lookup(job)
        return job
    j = new_job("a1" * 20)
    t0 = j.started
    eng._service_jobs(t0 + 5)
    assert j.ih in eng.jobs and looked == [j.ih], "too early for the second lookup"
    eng._service_jobs(t0 + 20)
    assert looked == [j.ih] * 2 and j.lookups == 2 and not j.idle_at, "second lookup after relookup_s"
    eng._service_jobs(t0 + 21)
    assert j.idle_at == t0 + 21 and j.ih in eng.jobs, "nothing left: the wait starts"
    j.add_peers([("10.8.0.1", 1)])                       # something new (e.g. PEX): the wait starts again
    eng._service_jobs(t0 + 23)
    assert not j.idle_at and j.ih in eng.jobs
    j.queue.clear()
    j.tried.add(("10.8.0.1", 1))
    eng._service_jobs(t0 + 24)
    eng._service_jobs(t0 + 28.9)
    assert j.ih in eng.jobs, "fetch_idle_end_s not over yet"
    eng._service_jobs(t0 + 29.1)
    assert j.ih not in eng.jobs and st.counters["probe_idle_end"] == 1 and st.counters["fail_noconnect"] == 1, st.counters
    assert ("f", j.ih) in st.ev, "counted as a failed probe"
    # a live session (an incoming peer does not count in open) or a metadata fetch keeps the probe
    k = new_job("b2" * 20)
    k.lookups = 2
    s = object()
    k.active.add(s)
    for dt in (21, 30, 40):
        eng._service_jobs(k.started + dt)
    assert k.ih in eng.jobs and not k.idle_at
    k.active.discard(s)
    eng._service_jobs(k.started + 41)
    eng._service_jobs(k.started + 46.5)
    assert k.ih not in eng.jobs and st.counters["fail_nopeers"] == 1 and st.counters["probe_idle_end"] == 2
    # 5.15: a paused search goes on as soon as nothing is left to try, before the idle wait
    class Paused:
        def done(self):
            return False

    class Fut:
        ok = False

        def done(self):
            return self.ok

        def set_result(self, _v):
            self.ok = True
    p = new_job("d4" * 20)
    p.lookups = 2
    p.lookup_task, p.lookup_more = Paused(), Fut()
    fut = p.lookup_more
    p.open = 1
    eng._service_jobs(p.started + 2)
    assert not fut.ok, "a connection is still opening"
    p.open = 0
    eng._service_jobs(p.started + 3)
    assert fut.ok and p.lookup_more is None and not p.idle_at and st.counters["dht_lookups_resumed"] == 1
    eng._service_jobs(p.started + 9)
    assert p.ih in eng.jobs, "the search is running again"
    del eng.jobs[p.ih]
    # 0 = wait for the timeout (as before 5.6); fetch_lookups 1 = no second lookup
    eng.apply_setting("fetch_idle_end_s", 0)
    eng.apply_setting("fetch_lookups", 1)
    m = new_job("c3" * 20)
    del looked[:]
    for dt in (10, 25, 50, 59):
        eng._service_jobs(m.started + dt)
    assert m.ih in eng.jobs and looked == [] and st.counters["probe_idle_end"] == 2
    eng._service_jobs(m.started + 60)
    assert m.ih not in eng.jobs and st.counters["fail_nopeers"] == 2, "the timeout still ends it"
    shutil.rmtree(tmp, ignore_errors=True)
    print("probe endings: second lookup after relookup_s, end when nothing is left to try, live sessions keep it, 0 = off: OK")


def _bep51_rotation():
    """5.6: the BEP 51 pool size is a setting; a full pool replaces an answering node whose last bep51_rotate answers
    brought nothing new (counter bep51_nodes_rotated); 0 = never."""
    from concurrent.futures import Future

    from shards import RemoteStore
    tmp = tempfile.mkdtemp(prefix="rot-")
    st = RemoteStore(tmp)
    eng = OwnEngine(st, {"port": 1, "allow_private": True, "utp": False, "bep51_nodes_max": 2, "bep51_rotate": 2,
                         "state_file": os.path.join(tmp, "dht_state.bin")})
    A, B, C, D = (("10.7.0.1", 1), ("10.7.0.2", 1), ("10.7.0.3", 1), ("10.7.0.4", 1))

    def answer(t, samples):
        f = Future()
        f.set_result({b"samples": samples, b"interval": 600})
        eng._on_samples(t, f)
    eng._add_node(A)
    eng._add_node(B)
    eng._add_node(C)
    assert set(eng.known_nodes) == {A, B}, "pool full, nobody to replace"
    answer(A, b"")
    answer(B, b"q" * 20)
    assert not eng.stale_nodes and eng.known_nodes[A][4] == 1 and eng.known_nodes[B][4] == 0
    answer(A, b"q" * 20)                                 # 2nd sighting by this worker: still news (it travels)
    assert eng.known_nodes[A][4] == 0
    answer(A, b"q" * 20)                                 # 3rd: nothing new
    answer(A, b"")
    assert eng.stale_nodes == {A} and eng.snapshot()["bep51_nodes_stale"] == 1
    eng._add_node(C)
    assert set(eng.known_nodes) == {B, C} and st.counters["bep51_nodes_rotated"] == 1 and not eng.stale_nodes
    answer(B, b"")
    answer(B, b"")
    assert eng.stale_nodes == {B}
    eng.apply_setting("bep51_rotate", 0)                 # off: answering nodes stay
    eng._add_node(D)
    assert set(eng.known_nodes) == {B, C} and st.counters["bep51_nodes_rotated"] == 1
    eng.apply_setting("bep51_nodes_max", 3)              # a bigger pool takes new nodes again
    eng._add_node(D)
    assert D in eng.known_nodes
    shutil.rmtree(tmp, ignore_errors=True)
    print("BEP 51 pool: size setting, nodes that bring nothing new replaced, off at 0: OK")


def _bep51_sampling():
    """5.4: BEP 51 sampling without network: nodes that answered first when due, one query per new node, new nodes by the
    answer rate of their client, local errors keep the turn, three misses forget an answering node, saved across restarts;
    a KRPC error answer is a KRPCRemoteError, too many pending queries a KRPCLocalError."""
    import pyengine.engine as E
    from shards import RemoteStore
    loop = asyncio.new_event_loop()
    try:
        async def nodes():
            a, b = krpc.Node(None, allow_private=True), krpc.Node(None, allow_private=True)
            await loop.create_datagram_endpoint(lambda: a, local_addr=("127.0.0.1", 0))
            tb, _ = await loop.create_datagram_endpoint(lambda: b, local_addr=("127.0.0.1", 0))
            errs = []
            for q in ("no_such_method", "ping"):
                try:
                    await a.query(tb.get_extra_info("sockname")[:2], q, timeout=2)
                except krpc.KRPCError as e:
                    errs.append(e)
            full = {i.to_bytes(4, "big"): (loop.create_future(), None, loop.call_later(60, lambda: None))
                    for i in range(krpc.MAX_PENDING)}             # as many queries waiting as allowed
            a.pending.update(full)
            try:
                await a.query(tb.get_extra_info("sockname")[:2], "ping")
            except krpc.KRPCError as e:
                errs.append(e)
            for _f, _a, tm in full.values():
                tm.cancel()
            a.pending.clear()
            a.transport.close()
            b.transport.close()
            return errs
        errs = loop.run_until_complete(nodes())
        assert len(errs) == 2 and isinstance(errs[0], krpc.KRPCRemoteError) and isinstance(errs[1], krpc.KRPCLocalError), errs
        assert E.client_tag(b"LT\x02\x00") == "LT 2.0" and E.client_tag(b"UT") == "UT" and E.client_tag(None) == "?"
        assert E.client_tag(b"\xff\xfe\x01\x02") == "?" and E.client_tag(b"L") == "?"

        tmp = tempfile.mkdtemp(prefix="bep51-")
        st = RemoteStore(tmp)
        cfg = {"port": 1, "allow_private": True, "sample_qps": 100, "bep51_buffer": 0,
               "state_file": os.path.join(tmp, "dht_state.bin")}
        eng = OwnEngine(st, dict(cfg))
        sent = []

        class N:                                         # the DHT node as far as sampling is concerned
            id = b"i" * 20
            table = type("T", (), {"nodes": staticmethod(lambda: [])})()

            def query(self, addr, q, a):
                f = loop.create_future()
                sent.append((addr, f))
                return f
        eng.node = N()
        explore, E.BEP51_EXPLORE = E.BEP51_EXPLORE, 0.0
        try:
            lt, ut = b"LT\x02\x00", b"UT\x01\x00"
            for i in range(4):
                eng.dht_node((f"10.0.0.{i + 1}", 6881), b"x" * 20, lt)
                eng.dht_node((f"10.0.1.{i + 1}", 6881), b"x" * 20, ut)
            eng.dht_node(("10.0.0.1", 6881), b"x" * 20, ut)            # already known
            assert len(eng.known_nodes) == 8 and eng.snapshot()["bep51_nodes_new"] == 8

            def ask(n, now):
                del sent[:]
                eng._tokens, eng._tok_t = float(n), now
                eng._sample_nodes(now)
                return [a for a, _f in sent]

            def settle():
                loop.run_until_complete(asyncio.sleep(0))
            t0 = time.time()
            # both clients unknown (1/2): LT first (first seen), then UT (LT fell to 1/3)
            got = ask(2, t0)
            assert got == [("10.0.0.1", 6881), ("10.0.1.1", 6881)], got
            sent[0][1].set_result({b"samples": b"s" * 20, b"interval": 600, b"num": 7})
            sent[1][1].set_exception(krpc.KRPCRemoteError("204"))
            settle()
            assert eng.known_nodes[("10.0.0.1", 6881)][3] is True and ("10.0.1.1", 6881) not in eng.known_nodes
            assert st.counters["bep51_replies"] == 1 and st.counters["bep51_unsupported"] == 1
            assert st.counters["bep51_nodes_found"] == 1 and st.counters["bep51_nodes_evicted"] == 1
            assert any(e[0] == "h" and e[1] == ("73" * 20) and e[2] == "bep51" for e in st.ev)
            assert eng.tag_stats == {"LT 2.0": [1, 1], "UT 1.0": [1, 0]}
            # LT answers better (2/3 against 1/3): its new nodes go first; a timeout forgets a new node, "busy" keeps it
            got = ask(2, t0 + 1)
            assert got == [("10.0.0.2", 6881), ("10.0.0.3", 6881)], got
            sent[0][1].set_exception(krpc.KRPCError("timeout"))
            sent[1][1].set_exception(krpc.KRPCLocalError("busy"))
            settle()
            assert ("10.0.0.2", 6881) not in eng.known_nodes and eng.known_nodes[("10.0.0.3", 6881)][0] < 0
            assert eng.tag_stats["LT 2.0"] == [2, 1] and list(eng.fresh["LT 2.0"])[0] == ("10.0.0.3", 6881)
            # the answering node comes first once its interval (600 s × 1…1.3) is over
            assert ask(1, t0 + 100) == [("10.0.0.3", 6881)]
            sent[0][1].set_exception(krpc.KRPCError("timeout"))
            settle()
            now = t0 + 800
            for k in range(3):                       # three queries in a row without answer: forgotten at the fourth turn
                assert ask(1, now) == [("10.0.0.1", 6881)], (k, sent)
                sent[0][1].set_exception(krpc.KRPCError("timeout"))
                settle()
                assert eng.known_nodes[("10.0.0.1", 6881)][1] == k + 1
                now += 120 * 2 ** k * 1.3 + 1
            got = ask(1, now)
            assert ("10.0.0.1", 6881) not in eng.known_nodes and got and got[0] != ("10.0.0.1", 6881), got
            # an answering node is saved with the DHT state and asked again (within 5 min) after a restart
            sent[0][1].set_result({b"samples": b"", b"interval": 21600})
            settle()
            ok = [t for t, e in eng.known_nodes.items() if e[3]]
            assert ok == [got[0]], ok
            eng._save_state()
            eng2 = OwnEngine(RemoteStore(tmp), dict(cfg))
            state = eng2._load_state()
            assert state["bep51"] == ok, state
            eng2._restore_answering(state["bep51"], now)
            e2 = eng2.known_nodes[ok[0]]
            assert e2[3] is True and now <= e2[0] <= now + 300 and eng2.snapshot()["bep51_nodes_answering"] == 1
        finally:
            E.BEP51_EXPLORE = explore
    finally:
        loop.close()
    print("BEP 51 sampling: answering nodes first, one query per new node, best client first, errors, restart: OK")


def _engine(aux):
    from shards import RemoteStore
    tmp = tempfile.mkdtemp(prefix="pyeng-")
    info, ih_b, n = make_torrent(n_files=3, size=50000, name="Engine Test")
    ih = ih_b.hex()
    seeder = aux.call(FakeSeeder(info, ih_b, n).start())
    leech = aux.call(FakeSeeder(info, ih_b, n, seed=False).start())
    loop = aux.loop

    async def mk_tracker():
        tr = FakeTracker([("127.0.0.1", leech.port)], only=ih_b)
        await loop.create_datagram_endpoint(lambda: tr, local_addr=("127.0.0.1", 0))
        return tr
    tracker = aux.call(mk_tracker())
    turl = f"udp://127.0.0.1:{tracker.t.get_extra_info('sockname')[1]}/announce"

    async def mk_node():
        nd = krpc.Node(None, allow_private=True)
        t, _ = await loop.create_datagram_endpoint(lambda: nd, local_addr=("127.0.0.1", 0))
        return nd, t.get_extra_info("sockname")[:2]
    other, other_addr = aux.call(mk_node())
    sampled = os.urandom(20)
    other._store(sampled, ("127.0.0.1", 7777), time.time())       # what BEP 51 samples of "other" will return

    port = free_port()
    st = RemoteStore(tmp, seed_nodes=[f"{other_addr[0]}:{other_addr[1]}"])
    eng = OwnEngine(st, {"port": port, "bootstrap": [], "allow_private": True, "use_trackers": True, "trackers": [turl],
                         "probe_trackers": True, "nopeer_giveup": 2, "refresh_window": 4, "health_window": 3, "probe_timeout": 30,
                         "state_file": os.path.join(tmp, "dht_state-3.bin"), "sample_qps": 20})
    jobs = queue.Queue()

    def tick(now):
        while not jobs.empty():
            eng._start_job(*jobs.get())
    eng._tick = tick
    eng.start()
    try:
        wait_for(lambda: eng.node is not None and eng.node.transport is not None, what="engine started")
        evs = lambda t: [e for e in list(st.ev) if e[0] == t]  # noqa: E731

        # fetch: the announced peer is a seeder; the tracker adds the leecher
        st.hp[ih] = [("127.0.0.1", seeder.port)]
        jobs.put((ih, "fetch"))
        wait_for(lambda: any(e[1] == ih for e in evs("u")), 30, what="health of the fetch probe")
        m = [e for e in evs("m") if e[1] == ih]
        assert len(m) == 1 and m[0][2]["name"] == "Engine Test" and m[0][2]["file_count"] == 3, m
        u = [e for e in evs("u") if e[1] == ih][0]
        d = u[6]
        assert d["md"] == 1 and d["cs"] == 1 and d["ci"] == 2 and d["cp"] == 1, d
        assert u[2] == 5 and u[3] == 2 and u[4] == "scrape" and u[5] == 1, u              # tracker's claim, max with reached
        assert d["tr"] == [{"u": turl, "s": 5, "l": 2, "r": 1}], d["tr"]
        assert st.counters["metadata_ok"] == 1 and st.counters["meta_t_lt10"] == 1 and st.counters["direct_connects"] == 1
        roles = {(e[2], e[4]) for e in evs("P") if e[6] == "c"}
        assert ("127.0.0.1", 1) in roles and ("127.0.0.1", 0) in roles, roles
        assert tracker.scrapes == 1 and tracker.announces == 1, (tracker.scrapes, tracker.announces)
        wait_for(lambda: tracker.stopped == 1, 5, what="stopped sent to the tracker")
        assert ih not in eng.jobs and not eng.by_bytes
        print("engine fetch: metadata, files, cs/cp/ci, tracker scrape + announce peers + stopped, roles: OK")

        # re-scan: a known leecher (no metadata saved again)
        ih2_info, ih2_b, n2 = make_torrent(name="rescan")
        ih2 = ih2_b.hex()
        lee2 = aux.call(FakeSeeder(ih2_info, ih2_b, n2, seed=False).start())
        st.peers.known[ih2] = [("127.0.0.1", lee2.port)]
        jobs.put((ih2, "refresh"))
        wait_for(lambda: any(e[1] == ih2 for e in evs("u")), 15, what="health of the re-scan")
        d2 = [e for e in evs("u") if e[1] == ih2][0][6]
        assert d2["cs"] == 0 and d2["cp"] == 1 and d2["ci"] == 1 and not any(e[1] == ih2 for e in evs("m")), d2
        assert st.counters["known_connects"] == 1
        lee2.close()
        print("engine re-scan: known leecher reached, no metadata saved: OK")

        # a probe nobody can answer: given up after nopeer_giveup
        ih3 = os.urandom(20).hex()
        jobs.put((ih3, "fetch"))
        wait_for(lambda: any(e[1] == ih3 for e in evs("f")), 10, what="probe without peers given up")
        assert st.counters["fail_nopeers"] == 1 and st.counters["probe_nopeers"] == 1
        print("engine: probe without any peer given up (fail_nopeers): OK")

        # DHT traffic reaching our node: get_peers + announce_peer from another node
        async def announce():
            r = await other.query(("127.0.0.1", port), "get_peers", {b"info_hash": ih_b})
            await other.query(("127.0.0.1", port), "announce_peer", {b"info_hash": ih_b, b"port": 6111, b"token": r[b"token"]})
        aux.call(announce())
        wait_for(lambda: any(e[1] == ih and e[2] == "announce" for e in evs("h")), 5, what="announce event")
        h = [e for e in evs("h") if e[1] == ih and e[2] == "announce"][0]
        assert h[3] is True and h[4] == ("127.0.0.1", 6111), h
        assert any(e[1] == ih and e[2] == "get_peers" for e in evs("h"))
        assert any(e[0] == "P" and e[6] == "a" and e[3] == 6111 for e in st.ev)
        print("engine DHT node: get_peers and announce_peer from strangers become hashes (+ announcer): OK")

        # BEP 51: the seed node answers sample_infohashes with what it stores
        wait_for(lambda: any(e[1] == sampled.hex() and e[2] == "bep51" for e in evs("h")), 10, what="BEP 51 sample")
        assert st.counters["bep51_replies"] >= 1
        print("engine BEP 51: sampled hashes of a known node: OK")

        # incoming connection for a running probe
        ih4_info, ih4_b, n4 = make_torrent(name="incoming")
        ih4 = ih4_b.hex()
        jobs.put((ih4, "refresh"))
        wait_for(lambda: ih4 in eng.jobs, 5, what="incoming probe running")

        async def dial_in():
            r, w = await asyncio.open_connection("127.0.0.1", port)
            w.write(peerwire.PROTOCOL + peerwire.RESERVED + ih4_b + b"-XX0001-" + b"0" * 12)
            w.write(struct.pack(">IB", 1, 0x0E))
            await w.drain()
            hs = await asyncio.wait_for(r.readexactly(68), 5)
            await asyncio.sleep(0.5)
            w.close()
            return hs
        hs = aux.call(dial_in())
        assert hs[28:48] == ih4_b
        wait_for(lambda: any(e[1] == ih4 for e in evs("u")), 10, what="re-scan with an incoming seeder")
        d4 = [e for e in evs("u") if e[1] == ih4][0][6]
        assert d4["ci"] == 1, d4
        wait_for(lambda: eng.snapshot()["incoming_tcp"] >= 1, 5, what="incoming TCP in the live figures")
        print("engine: incoming peer connection for a running probe: OK")

        # re-scan with PEX: the known leecher tells us (ut_pex) about a seeder that only speaks uTP; num_pieces from the store
        ih5_info, ih5_b, n5 = make_torrent(name="pex")
        ih5 = ih5_b.hex()
        utp_seed = aux.call(FakeSeeder(ih5_info, ih5_b, n5, transports=("utp",)).start())
        lee5 = aux.call(FakeSeeder(ih5_info, ih5_b, n5, seed=False, pex=[("127.0.0.1", utp_seed.port)]).start())
        st.peers.known[ih5] = [("127.0.0.1", lee5.port)]
        st.np[ih5] = n5
        jobs.put((ih5, "refresh"))
        wait_for(lambda: ih5 in eng.jobs, 5, what="PEX probe running")
        assert eng.jobs[ih5].num_pieces == n5 and ih5 not in st.np
        wait_for(lambda: any(e[1] == ih5 for e in evs("u")), 15, what="re-scan through PEX")
        d5 = [e for e in evs("u") if e[1] == ih5][0][6]
        assert d5["cs"] == 1 and d5["cp"] == 1 and d5["ci"] == 2, (d5, dict(st.counters))
        assert lee5.pex_sent >= 1 and utp_seed.utp_connections >= 1
        c = st.counters
        assert c["pex_msgs"] >= 1 and c["pex_peers"] >= 1 and c["pex_connects"] >= 1 and c["conn_utp_ok"] >= 1, dict(c)
        assert not any(e[0] == "P" and e[6] == "x" for e in st.ev), "PEX peers are not kept without keep_dht"
        for x in (utp_seed, lee5):
            x.close()
        print("engine re-scan: PEX peer reached over uTP, seeder told by num_pieces: OK")

        # incoming uTP (on the DHT port) for a running probe
        ih6_info, ih6_b, n6 = make_torrent(name="incoming utp")
        ih6 = ih6_b.hex()
        jobs.put((ih6, "refresh"))
        wait_for(lambda: ih6 in eng.jobs, 5, what="incoming uTP probe running")

        async def dial_utp():
            mux, t = await utp.listen("127.0.0.1", 0)
            try:
                c = mux.connect(("127.0.0.1", port))
                await asyncio.wait_for(c.wait_connected(), 5)
                c.write(peerwire.PROTOCOL + peerwire.RESERVED + ih6_b + b"-XX0001-" + b"1" * 12)
                c.write(struct.pack(">IB", 1, 0x0E))       # have_all
                hs = await asyncio.wait_for(c.read(68), 5)
                while len(hs) < 68:
                    hs += await asyncio.wait_for(c.read(68 - len(hs)), 5)
                await asyncio.sleep(0.5)
                c.close()
                await asyncio.sleep(0.3)
                return hs
            finally:
                mux.close()
                t.close()
        hs = aux.call(dial_utp())
        assert hs[28:48] == ih6_b
        wait_for(lambda: any(e[1] == ih6 for e in evs("u")), 10, what="re-scan with an incoming uTP seeder")
        d6 = [e for e in evs("u") if e[1] == ih6][0][6]
        assert d6["ci"] == 1 and st.counters["incoming_utp"] == 1, (d6, st.counters["incoming_utp"])
        # live figures are refreshed every 2 s (_stats); since 5.2 a re-scan can end ~1 s after the DHT lookup, before that
        wait_for(lambda: eng.snapshot()["incoming_utp"] >= 1, 5, what="incoming uTP in the live figures")
        print("engine: incoming uTP connection for a running probe: OK")

        # 5.2 default: probes without trackers. The DHT scrape (BEP 33) of "other" is the claim; the tracker is not asked
        eng.apply_setting("probe_trackers", False)
        ih7_info, ih7_b, n7 = make_torrent(name="bep33")
        ih7 = ih7_b.hex()
        lee7 = aux.call(FakeSeeder(ih7_info, ih7_b, n7, seed=False).start())

        async def store7():
            now = time.time()
            other._store(ih7_b, ("127.0.0.1", lee7.port), now)              # a DHT value: reached as a leecher
            other._store(ih7_b, ("127.0.0.2", 6881), now, seed=True)        # announced as a seed (nobody listens)
        aux.call(store7())
        scrapes0, b33 = tracker.scrapes, st.counters["bep33_probes"]
        jobs.put((ih7, "refresh"))
        wait_for(lambda: any(e[1] == ih7 for e in evs("u")), 15, what="re-scan with the DHT scrape")
        u7 = [e for e in evs("u") if e[1] == ih7][0]
        d7 = u7[6]
        est = [t for t in d7["tr"] if t["u"] == "dht:bep33"]
        assert len(est) == 1 and len(d7["tr"]) == 1, d7["tr"]                    # no tracker entry at all
        assert est[0]["s"] <= 1 and est[0]["l"] <= 1 and est[0]["s"] + est[0]["l"] >= 1, est
        assert d7["cp"] == 1 and d7["dht"] == 2, d7
        assert u7[4] == "scrape" and u7[5] == 1, u7                             # BEP 33 counts as a claiming source
        assert tracker.scrapes == scrapes0, "probe_trackers off: the tracker is not asked"
        assert st.counters["bep33_replies"] >= 1 and st.counters["bep33_probes"] == b33 + 1
        lee7.close()
        print("engine re-scan without trackers: DHT scrape (BEP 33) estimate stored as dht:bep33: OK")

        snap = eng.snapshot()
        assert snap["active_probes"] == 0 and snap["nodes_known_to_crawl"] >= 1
    finally:
        eng.stop()
        eng.join(10)
        for x in (seeder, leech):
            x.close()
    assert not eng.is_alive()
    assert os.path.exists(os.path.join(tmp, "dht_own-3.bin")), "own state file (never libtorrent's)"
    assert eng.error is None, eng.error
    shutil.rmtree(tmp, ignore_errors=True)
    print("engine stop: state saved to dht_own-<i>.bin: OK")


def _sharded():
    """ShardedCrawler running the own engine in a worker process: the seeder is found through a local DHT node."""
    from shards import ShardedCrawler
    from store import Store
    tmp = tempfile.mkdtemp(prefix="pyeng-sh-")
    aux = Aux()
    try:
        info, ih_b, n = make_torrent(n_files=2, name="Sharded Own")
        seeder = aux.call(FakeSeeder(info, ih_b, n).start())

        async def mk_node():
            nd = krpc.Node(None, allow_private=True)
            t, _ = await aux.loop.create_datagram_endpoint(lambda: nd, local_addr=("127.0.0.1", 0))
            nd._store(ih_b, ("127.0.0.1", seeder.port), time.time())
            return nd, t.get_extra_info("sockname")[:2]
        _nd, naddr = aux.call(mk_node())
        st = Store(tmp)
        port = free_port()
        cr = ShardedCrawler(st, {"port": port, "bootstrap": [list(naddr)], "allow_private": True,
                                 "use_trackers": False, "max_probes": 4, "refresh": False, "health_window": 3}, 1)
        st.add_hash(ih_b.hex(), "get_peers", prio=True)
        cr.start()
        try:
            wait_for(lambda: ih_b.hex() in st.torrents, 60, what="torrent indexed through the own engine worker")
            wait_for(lambda: st.counters.get("metadata_ok", 0) == 1, 10, what="metadata counter")
            wait_for(lambda: cr.live.get("workers_alive") == 1, 10, what="live figures")
            wait_for(lambda: st.counters.get("scans", 0) >= 1, 15, what="health measurement counted by the coordinator")
            assert st.counters["scans_reached"] >= 1 and st.counters["scans_seeded"] >= 1 and st.counters["seeds_reached"] >= 1, \
                {k: st.counters[k] for k in ("scans", "scans_reached", "scans_seeded", "seeds_reached")}
            ws = cr.workers_report()
            assert ws[0]["alive"] and ws[0]["port"] == port, ws
        finally:
            cr.stop()
            cr.join(10)
            st.close() if hasattr(st, "close") else None
        print("ShardedCrawler: DHT lookup -> seeder -> indexed, counters and live: OK")
    finally:
        aux.close()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
