"""Self-test of the own engine on 127.0.0.1 (no Internet): `python app.py --selftest` runs it, tests/test_pyengine.py
reuses its pieces (FakeSeeder, SimpleJob, make_torrent).

Checks: bencoding, an MSE handshake both ways, two DHT nodes answering each other (ping, find_node, get_peers + token,
announce_peer, sample_infohashes), and metadata fetched from a local seeder in plain and encrypted connections, with
its SHA-1 checked and the seeder recognised (have_all).
"""
import asyncio
import hashlib
import os
import struct

from . import krpc, mse, peerwire
from .bencode import decode, decode_prefix, encode


def make_torrent(n_files=3, piece_length=16384, size=40000, name="selftest"):
    """(info dict bytes, info hash bytes, number of pieces) of a synthetic multi-file torrent."""
    files = [{"length": size + i, "path": [f"dir{i}", f"file{i}.bin"]} for i in range(n_files)]
    total = sum(f["length"] for f in files)
    n = (total + piece_length - 1) // piece_length
    info = {"name": name, "piece length": piece_length, "pieces": os.urandom(20) * n, "files": files}
    blob = encode(info)
    return blob, hashlib.sha1(blob).digest(), n


class FakeSeeder:
    """A minimal peer on 127.0.0.1 that has one torrent: plain or MSE, have_all or a bitfield, ut_metadata."""

    def __init__(self, info, ih, num_pieces, mode="any", seed=True, corrupt=False, partial=False):
        self.info, self.ih, self.n = info, ih, num_pieces
        self.mode, self.seed, self.corrupt, self.partial = mode, seed, corrupt, partial
        self.server = None
        self.port = 0
        self.connections = self.encrypted = self.plain = self.requests = 0

    async def start(self):
        self.server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    def close(self):
        if self.server is not None:
            self.server.close()

    async def _serve(self, reader, writer):
        self.connections += 1
        try:
            first = await asyncio.wait_for(reader.read(68), 10)
            if first[:20] == peerwire.PROTOCOL:
                if self.mode == "mse":
                    return                                   # refuses plain connections
                while len(first) < 68:
                    first += await reader.read(68 - len(first))
                stream, hs = mse.Stream(reader, writer), first[:68]
                self.plain += 1
            else:
                if self.mode == "plain":
                    return                                   # does not speak MSE
                stream, _skey, ia = await mse.respond(reader, writer, first, [self.ih])
                hs = ia[:68]
                self.encrypted += 1
            if hs[28:48] != self.ih:
                return
            stream.write(peerwire.PROTOCOL + peerwire.RESERVED + self.ih + b"-FS0001-" + os.urandom(6).hex().encode())
            ext = encode({"m": {"ut_metadata": 2}, "metadata_size": len(self.info), "v": "FakeSeeder 1.0"})
            stream.write(struct.pack(">IB", 2 + len(ext), 20) + b"\x00" + ext)
            if self.seed and not self.partial:
                stream.write(struct.pack(">IB", 1, 0x0E))    # have_all
            else:
                bits = bytearray((self.n + 7) // 8)
                for i in range(self.n if self.seed else self.n // 2):
                    bits[i // 8] |= 0x80 >> (i % 8)
                if self.partial and self.seed:               # a seeder that sends a lazy bitfield + have
                    bits[0] &= 0x7F
                stream.write(struct.pack(">IB", 1 + len(bits), 5) + bytes(bits))
                if self.partial and self.seed:
                    stream.write(struct.pack(">IBI", 5, 4, 0))
            await stream.drain()
            their = 0
            while True:
                hdr = await asyncio.wait_for(stream.read_exactly(4), 15)
                ln = struct.unpack(">I", hdr)[0]
                if not ln:
                    continue
                body = await stream.read_exactly(ln)
                if body[0] != 20:
                    continue
                d, _ = decode_prefix(body[2:])
                if body[1] == 0:                             # their extension handshake: the id they want for ut_metadata
                    their = d.get(b"m", {}).get(b"ut_metadata", 0)
                    continue
                if body[1] != 2:
                    continue
                if d.get(b"msg_type") != 0:
                    continue
                self.requests += 1
                i = d[b"piece"]
                data = self.info[i * 16384:(i + 1) * 16384]
                if self.corrupt:
                    data = bytes(x ^ 0xFF for x in data)
                msg = encode({"msg_type": 1, "piece": i, "total_size": len(self.info)}) + data
                stream.write(struct.pack(">IB", 2 + len(msg), 20) + bytes([their]) + msg)
                await stream.drain()
        except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError, mse.MSEError, ValueError, KeyError):
            pass
        finally:
            writer.close()


class SimpleJob:
    """The callbacks peerwire needs, without an engine (tests and self-test)."""

    def __init__(self, ih):
        self.ih_bytes = ih
        self.finished = False
        self.info_bytes = None
        self.num_pieces = 0
        self.sessions, self.fetchers = [], set()
        self.bad = 0

    def on_tcp(self, s):
        pass

    def on_connected(self, s):
        self.sessions.append(s)

    def want_metadata(self, s):
        if self.info_bytes is not None:
            return False
        self.fetchers.add(s)
        return True

    def meta_released(self, s, bad=False):
        self.fetchers.discard(s)
        self.bad += int(bad)

    def on_metadata(self, s, blob):
        self.info_bytes = blob
        p = decode(blob).get(b"pieces", b"")
        self.num_pieces = len(p) // 20

    def release(self, s, now):
        return self.info_bytes is not None and not s.fetching and (s.have_all or s.bits is not None)

    def on_closed(self, s, connected):
        pass


class _Events:
    def __init__(self):
        self.got = []

    def __getattr__(self, name):
        if name.startswith("dht_"):
            return lambda *a: self.got.append((name[4:],) + a)
        raise AttributeError(name)


async def _checks():
    out = []
    v = {"a": [1, b"x", {"b": -2}], "s": "ñ"}
    out.append(("bencode round trip", decode(encode(v)) == {b"a": [1, b"x", {b"b": -2}], b"s": "ñ".encode()}))

    # MSE handshake on a local socket pair: payload both ways, RC4 selected
    ih = os.urandom(20)
    got = {}

    async def serve(r, w):
        st, skey, ia = await mse.respond(r, w, b"", [os.urandom(20), ih])
        got["ia"], got["skey"] = ia, skey
        st.write(b"pong" + await st.read_exactly(4))
        await st.drain()
        w.close()
    srv = await asyncio.start_server(serve, "127.0.0.1", 0)
    r, w = await asyncio.open_connection("127.0.0.1", srv.sockets[0].getsockname()[1])
    st, sel = await mse.initiate(r, w, ih, b"hello")
    st.write(b"ping")
    await st.drain()
    reply = await asyncio.wait_for(st.read_exactly(8), 5)
    w.close()
    srv.close()
    out.append(("MSE handshake (RC4, payload both ways)", sel == mse.CRYPTO_RC4 and reply == b"pongping"
                and got.get("ia") == b"hello" and got.get("skey") == ih))

    # two DHT nodes
    loop = asyncio.get_running_loop()
    ea, eb = _Events(), _Events()
    na, nb = krpc.Node(ea, allow_private=True), krpc.Node(eb, allow_private=True)
    ta, _ = await loop.create_datagram_endpoint(lambda: na, local_addr=("127.0.0.1", 0))
    tb, _ = await loop.create_datagram_endpoint(lambda: nb, local_addr=("127.0.0.1", 0))
    b_addr = tb.get_extra_info("sockname")[:2]
    try:
        r1 = await na.query(b_addr, "ping")
        r2 = await na.query(b_addr, "find_node", {b"target": os.urandom(20)})
        tih = os.urandom(20)
        r3 = await na.query(b_addr, "get_peers", {b"info_hash": tih})
        r4 = await na.query(b_addr, "announce_peer", {b"info_hash": tih, b"port": 51413, b"token": r3[b"token"]})
        r5 = await na.query(b_addr, "get_peers", {b"info_hash": tih})
        r6 = await na.query(b_addr, "sample_infohashes", {b"target": os.urandom(20)})
        bad_token = False
        try:
            await na.query(b_addr, "announce_peer", {b"info_hash": tih, b"port": 1, b"token": b"nope"})
        except krpc.KRPCError:
            bad_token = True
        out.append(("DHT ping / find_node", r1[b"id"] == nb.id and b"nodes" in r2))
        out.append(("DHT get_peers token + announce_peer", b"token" in r3 and r4[b"id"] == nb.id and bad_token
                    and any(e[0] == "announce" and e[1] == tih.hex() and e[3] == 51413 for e in eb.got)))
        out.append(("DHT stored peer returned in get_peers", krpc.unpack_peers(r5.get(b"values")) == [("127.0.0.1", 51413)]))
        out.append(("DHT sample_infohashes (BEP 51)", r6.get(b"samples") == tih and r6.get(b"num") == 1))
        out.append(("DHT routing table learns the other node", len(na.table) == 1 and len(nb.table) == 1))
    finally:
        ta.close()
        tb.close()

    # metadata from a local seeder, plain and encrypted
    info, mih, n = make_torrent()
    for mode, enc in (("plain", "plain"), ("mse", "require"), ("any", "prefer")):
        seeder = await FakeSeeder(info, mih, n, mode=mode).start()
        job = SimpleJob(mih)
        s = await peerwire.connect(job, "127.0.0.1", seeder.port, peerwire.make_peer_id(), enc, 5, 15)
        seeder.close()
        out.append((f"ut_metadata over {mode} ({enc}): SHA-1 checked, seeder seen",
                    job.info_bytes == info and s.seeder(job.num_pieces) is True and s.encrypted == (mode != "plain")))
    seeder = await FakeSeeder(info, mih, n, corrupt=True).start()
    job = SimpleJob(mih)
    await peerwire.connect(job, "127.0.0.1", seeder.port, peerwire.make_peer_id(), "plain", 5, 6)
    seeder.close()
    out.append(("corrupt metadata rejected", job.info_bytes is None and job.bad == 1))
    return out


def run(verbose=True):
    """0 when every check passes."""
    try:
        res = asyncio.run(asyncio.wait_for(_checks(), 60))
    except Exception as e:                                     # noqa: BLE001 (reported as a failed check)
        res = [(f"own engine self-test crashed: {type(e).__name__}: {e}", False)]
    if verbose:
        print("own engine (pyengine):")
        for name, ok in res:
            print(f"  [{'OK' if ok else '--'}] {name}")
    return 0 if all(ok for _n, ok in res) else 1
