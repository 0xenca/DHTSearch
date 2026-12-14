"""The own engine (pyengine/) on 127.0.0.1, no Internet:

- bencoding limits, MSE both ways (RC4 and plain selected, unknown torrent), BEP 42 node ids (spec vectors);
- DHT: an iterative get_peers through 3 nodes finds a stored peer;
- peer connections: MSE refused -> plain, plain-only peer with "require", lazy bitfield + have = seeder, half bitfield = leecher;
- OwnEngine in a thread with a worker's RemoteStore: fetch with a known peer (metadata, files, health breakdown, peers),
  a UDP tracker (scrape + announce peers), a re-scan of a leecher, a probe without peers given up, an announce_peer and
  BEP 51 samples arriving from another DHT node, an incoming peer connection;
- ShardedCrawler with engine "own" and a real Store: the seeder found through the DHT, the torrent indexed.
"""
import asyncio
import hashlib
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

from pyengine import krpc, mse, peerwire  # noqa: E402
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

    import settings as SET
    assert SET.validate("engine", " own ") == "own"
    try:
        SET.validate("engine", "lt")
        raise AssertionError("engine accepts anything")
    except SET.SettingError:
        pass
    assert SET.CHOICES["engine"] == ("libtorrent", "own", "mixed") and SET.SPEC["engine"]["env"] == "TS_ENGINE"
    print("engine setting (choices, TS_ENGINE): OK")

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
                         "nopeer_giveup": 2, "refresh_window": 4, "health_window": 3, "probe_timeout": 30,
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
        assert eng.snapshot()["incoming_tcp"] >= 1 or eng.live_c["incoming_tcp"] >= 1
        print("engine: incoming peer connection for a running probe: OK")

        snap = eng.snapshot()
        assert snap["engine"] == "own" and snap["active_probes"] == 0 and snap["nodes_known_to_crawl"] >= 1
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
        cr = ShardedCrawler(st, {"engine": "own", "port": port, "bootstrap": [list(naddr)], "allow_private": True,
                                 "use_trackers": False, "max_probes": 4, "refresh": False}, 1)
        st.add_hash(ih_b.hex(), "get_peers", prio=True)
        cr.start()
        try:
            wait_for(lambda: ih_b.hex() in st.torrents, 60, what="torrent indexed through the own engine worker")
            wait_for(lambda: st.counters.get("eng_own_metadata_ok", 0) == 1, 10, what="per-engine counter")
            assert st.counters.get("eng_own_probes_fetch", 0) >= 1
            wait_for(lambda: (cr.live.get("engines") or {}).get("own", {}).get("workers") == 1, 10, what="live per engine")
            ws = cr.workers_report()
            assert ws[0]["engine"] == "own", ws
        finally:
            cr.stop()
            cr.join(10)
            st.close() if hasattr(st, "close") else None
        print("ShardedCrawler engine=own: DHT lookup -> seeder -> indexed, per-engine counters and live: OK")
    finally:
        aux.close()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
