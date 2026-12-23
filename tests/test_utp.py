"""uTP (pyengine/utp.py, BEP 29) on 127.0.0.1, no Internet: transfers with packet loss and reordering, FIN and RESET,
buffer limits, incoming SYN limits and expiry, SYN timeout, and peerwire on top (uTP first, TCP fallback)."""
import asyncio
import os
import random
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from pyengine import peerwire, utp  # noqa: E402
from pyengine.selftest import FakeSeeder, SimpleJob, make_torrent  # noqa: E402


def lossy(mux, loss, reorder, rnd):
    """Drops `loss` of the datagrams this mux sends and delays `reorder` of them (they arrive after later ones)."""
    send = mux.sendto
    loop = asyncio.get_running_loop()

    def f(data, addr):
        r = rnd.random()
        if r < loss:
            return
        if r < loss + reorder:
            loop.call_later(0.01 + rnd.random() * 0.03, send, data, addr)
            return
        send(data, addr)
    mux.sendto = f


async def pair(on_accept):
    a, ta = await utp.listen("127.0.0.1", 0)
    b, tb = await utp.listen("127.0.0.1", 0, on_accept)
    return a, ta, b, tb, tb.get_extra_info("sockname")[:2]


async def transfer(size, loss, reorder, seed):
    rnd = random.Random(seed)
    got = {}
    done = asyncio.Event()

    def accept(conn):
        async def serve():
            buf = bytearray()
            while len(buf) < size:
                chunk = await conn.read(65536)
                if not chunk:
                    break
                buf += chunk
                assert len(conn.rbuf) <= utp.RECV_MAX + 2 * utp.MSS
            got["data"] = bytes(buf)
            conn.write(b"thanks")
            await conn.drain()
            await asyncio.sleep(0.5)                # the reply gets through before the FIN
            conn.close()
            done.set()
        asyncio.get_running_loop().create_task(serve())
        return True
    a, ta, b, tb, baddr = await pair(accept)
    lossy(a, loss, reorder, rnd)
    lossy(b, loss, reorder, rnd)
    try:
        c = a.connect(baddr)
        await asyncio.wait_for(c.wait_connected(), 10)
        data = os.urandom(size)
        t0 = time.time()
        for i in range(0, size, 50_000):
            c.write(data[i:i + 50_000])
            await c.drain()
            assert len(c.sbuf) + c.inflight <= utp.SEND_MAX + 50_000
        reply = await asyncio.wait_for(c.read(6), 30)
        c.close()
        await asyncio.wait_for(done.wait(), 30)
        assert got["data"] == data and reply == b"thanks", (len(got.get("data", b"")), size)
        return time.time() - t0, a.stats["retransmits"]
    finally:
        a.close()
        b.close()
        ta.close()
        tb.close()


async def main():
    # ------------------------------------------------------------ headers
    assert utp.is_utp(utp.HEADER.pack((utp.ST_SYN << 4) | 1, 0, 1, 0, 0, 0, 1, 0))
    assert not utp.is_utp(b"d1:ad2:id20:" + b"x" * 20) and not utp.is_utp(b"\x51" * 20) and not utp.is_utp(b"\x42" * 20)
    p = utp.parse(utp.HEADER.pack((utp.ST_DATA << 4) | 1, 1, 7, 0, 0, 100, 5, 4) + b"\x00\x04abcd" + b"payload")
    assert p is not None and p[0] == utp.ST_DATA and p[1] == 7 and p[5] == 5 and p[7] == b"payload", p
    assert utp.parse(utp.HEADER.pack((utp.ST_DATA << 4) | 1, 1, 7, 0, 0, 0, 5, 4) + b"\x00\x09ab") is None, "truncated"
    assert utp._acked(65535, 2) and not utp._acked(3, 2) and utp._acked(2, 2)
    print("headers, extensions skipped, sequence wrap: OK")

    # ------------------------------------------------------------ transfers
    dt, rt = await transfer(200_000, 0.0, 0.0, 1)
    print(f"200 KB without loss: {dt:.2f} s: OK")
    dt, rt = await transfer(1_000_000, 0.10, 0.05, 2)
    assert rt > 0
    print(f"1 MB with 10 % loss and 5 % reordered: {dt:.1f} s, {rt} retransmissions: OK")

    # ------------------------------------------------------------ RESET, FIN, buffer limit (the reader does not read)
    held = []

    def keep(conn):
        held.append(conn)
        return True
    a, ta, b, tb, baddr = await pair(keep)
    try:
        c = a.connect(baddr)
        await asyncio.wait_for(c.wait_connected(), 5)
        c.write(os.urandom(300_000))
        await asyncio.sleep(1.0)
        srv = held[0]
        assert len(srv.rbuf) <= utp.RECV_MAX + utp.MSS and srv._rcv_wnd() < utp.MSS, len(srv.rbuf)
        assert len(c.sbuf) > 0, "the sender waits for the window"
        try:
            await asyncio.wait_for(c.drain(), 0.3)
            raise AssertionError("drain should wait while the peer's window is full")
        except asyncio.TimeoutError:
            pass
        n = len(await srv.read(1 << 20))
        await asyncio.sleep(0.5)
        assert n > 0 and len(srv.rbuf) > 0, "window update: more data came"
        srv.close()                                         # FIN: the other side reads the end
        await asyncio.sleep(0.3)
        assert c.eof or c.state == "closed" or c.err is not None
        # a packet for a connection nobody knows: RESET
        c2 = a.connect(baddr)
        await asyncio.wait_for(c2.wait_connected(), 5)
        srv2 = held[1]
        srv2.abort()                                        # the server forgets it without telling
        c2.write(b"hello")
        await asyncio.sleep(0.3)
        assert c2.state == "closed" and isinstance(c2.err, ConnectionResetError), (c2.state, c2.err)
        try:
            await c2.read(10)
            raise AssertionError("read after a reset")
        except ConnectionResetError:
            pass
        assert b.stats["resets_out"] >= 1 and a.stats["resets_in"] >= 1
    finally:
        a.close()
        b.close()
        ta.close()
        tb.close()
    print("receive window and drain back-pressure, window update, FIN, RESET for unknown connections: OK")

    # ------------------------------------------------------------ close() with data still queued, on a lossy path
    held.clear()
    a, ta, b, tb, baddr = await pair(keep)
    lossy(a, 0.1, 0.0, random.Random(5))
    try:
        c = a.connect(baddr)
        await asyncio.wait_for(c.wait_connected(), 10)
        data = os.urandom(30_000)
        c.write(data)
        c.close()                                           # at once: the queued data and the FIN still go out
        assert c.state == "closing" and await c.read(10) == b"" and (a.conns or c.fin_sent is False)
        srv = held[0]
        buf = bytearray()
        while True:
            chunk = await asyncio.wait_for(srv.read(65536), 15)
            if not chunk:
                break
            buf += chunk
        assert bytes(buf) == data and srv.eof, len(buf)
        t0 = time.time()
        while a.conns and time.time() - t0 < utp.LINGER_S + 1:
            await asyncio.sleep(0.1)
        assert not a.conns and c.state == "closed" and c.err is None, (c.state, c.err)
        # the linger runs out (the peer acks nothing): RESET, so the peer does not wait for the idle timeout
        c = a.connect(baddr)
        await asyncio.wait_for(c.wait_connected(), 10)
        lossy(a, 1.0, 0.0, random.Random(6))               # from now on nothing of ours arrives …
        old_linger, utp.LINGER_S = utp.LINGER_S, 0.5
        try:
            c.write(b"x" * 5000)
            c.close()
            await asyncio.sleep(1.0)
            assert c.state == "closed" and not a.conns
        finally:
            utp.LINGER_S = old_linger
    finally:
        a.close()
        b.close()
        ta.close()
        tb.close()
    print("close() sends the queued data and a FIN, lingers until acked: OK")

    # ------------------------------------------------------------ incoming limits
    old = utp.HALF_OPEN_MAX, utp.HALF_OPEN_S, utp.SYN_PER_IP
    utp.HALF_OPEN_MAX, utp.HALF_OPEN_S, utp.SYN_PER_IP = 3, 1.0, 100
    held.clear()
    a, ta, b, tb, baddr = await pair(keep)
    try:
        cs = [a.connect(baddr) for _ in range(5)]
        await asyncio.sleep(0.3)
        ok = [c for c in cs if c.state == "connected"]
        assert len(ok) == 3 and b.half_open == 3 and b.stats["syn_rejected"] >= 2, (len(ok), b.half_open, b.stats)
        assert all(c.state == "closed" for c in cs if c not in ok), "over the half-open limit: reset"
        ok[0].write(b"data")                                # no longer half-open
        await asyncio.sleep(0.2)
        assert b.half_open == 2, b.half_open
        await asyncio.sleep(0.9)
        assert b.half_open == 0 and len(b.conns) == 1, (b.half_open, len(b.conns))   # the silent ones expired
        utp.SYN_PER_IP = 2
        b._syn_ip.clear()
        cs = [a.connect(baddr) for _ in range(4)]
        await asyncio.sleep(0.3)
        assert sum(c.state == "connected" for c in cs) == 2, "SYNs per address and second"
        b.on_accept = lambda conn: False                    # the owner refuses (no probe running): reset
        c = a.connect(baddr)
        await asyncio.sleep(0.3)
        assert c.state == "closed" and isinstance(c.err, ConnectionResetError)
    finally:
        utp.HALF_OPEN_MAX, utp.HALF_OPEN_S, utp.SYN_PER_IP = old
        a.close()
        b.close()
        ta.close()
        tb.close()
    print("incoming: half-open limit, half-open expiry, SYNs per address, refused by the owner: OK")

    # ------------------------------------------------------------ SYN without answer, then peerwire's TCP fallback
    old = utp.SYN_INTERVAL, utp.UTP_TIMEOUT
    utp.SYN_INTERVAL, utp.UTP_TIMEOUT = 0.2, 0.6
    a, ta = await utp.listen("127.0.0.1", 0)
    try:
        c = a.connect(("127.0.0.1", 9))                     # nothing answers uTP there
        try:
            await asyncio.wait_for(c.wait_connected(), 2)
            raise AssertionError("connected to nothing")
        except (ConnectionError, asyncio.TimeoutError):
            pass
        assert c.state == "closed" and not a.conns
        info, ih, n = make_torrent()
        seeder = await FakeSeeder(info, ih, n, transports=("tcp",)).start()        # TCP only
        job = SimpleJob(ih)
        t0 = time.time()
        s = await peerwire.connect(job, "127.0.0.1", seeder.port, peerwire.make_peer_id(), "prefer", 5, 10, mux=a)
        seeder.close()
        assert job.info_bytes == info and s.transport == "tcp", (s.transport, s.error)
        assert job.transports[:2] == [("utp", False), ("tcp", True)] and ("127.0.0.1", seeder.port) in job.no_utp
        assert time.time() - t0 < 5
        seeder = await FakeSeeder(info, ih, n, transports=("tcp", "utp"), mode="plain").start()   # both: uTP wins
        job = SimpleJob(ih)
        s = await peerwire.connect(job, "127.0.0.1", seeder.port, peerwire.make_peer_id(), "prefer", 5, 10, mux=a)
        seeder.close()
        assert job.info_bytes == info and s.transport == "utp" and not s.encrypted and seeder.utp_connections == 2, \
            (s.transport, seeder.utp_connections)       # MSE refused over uTP: plain again over uTP

        # 5.7 (setting peer_transport / tcp_after_s): uTP only never tries TCP, TCP only never tries uTP, and a TCP that
        # joins a uTP attempt is reported to the job (job.note: Analytics → Connections)
        class NoteJob(SimpleJob):
            def __init__(self, ih):
                super().__init__(ih)
                self.notes = []

            def note(self, key):
                self.notes.append(key)
        pid = peerwire.make_peer_id
        seeder = await FakeSeeder(info, ih, n, transports=("tcp",)).start()        # TCP only
        job = NoteJob(ih)
        s = await peerwire.connect(job, "127.0.0.1", seeder.port, pid(), "plain", 5, 10, mux=a, use_tcp=False)
        assert not s.handshaken and s.transport == "" and s.error.startswith("connect: "), (s.transport, s.error)
        assert job.transports == [("utp", False)] and job.notes == [] and seeder.connections == 0, (job.transports, job.notes)
        job = NoteJob(ih)
        s = await peerwire.connect(job, "127.0.0.1", seeder.port, pid(), "plain", 5, 10, mux=a, tcp_after=0.05)
        assert job.info_bytes == info and s.transport == "tcp" and job.notes == ["conn_tcp_joined"], (s.transport, job.notes)
        job = NoteJob(ih)
        s = await peerwire.connect(job, "127.0.0.1", seeder.port, pid(), "plain", 5, 10, mux=None)
        seeder.close()
        assert job.info_bytes == info and job.transports == [("tcp", True)] and job.notes == [], (job.transports, job.notes)
        seeder = await FakeSeeder(info, ih, n, transports=("utp",)).start()        # uTP only
        job = NoteJob(ih)
        s = await peerwire.connect(job, "127.0.0.1", seeder.port, pid(), "prefer", 5, 10, mux=a, use_tcp=False)
        seeder.close()
        assert job.info_bytes == info and s.transport == "utp" and job.notes == [] and job.transports == [("utp", True)], \
            (s.transport, job.notes, job.transports)
        seeder = await FakeSeeder(info, ih, n, transports=("tcp",), mode="plain").start()   # refuses MSE: plain again
        job = NoteJob(ih)
        s = await peerwire.connect(job, "127.0.0.1", seeder.port, pid(), "prefer", 5, 10, mux=None)
        seeder.close()
        assert job.info_bytes == info and not s.encrypted and job.notes == ["conn_mse_retry"], job.notes
    finally:
        utp.SYN_INTERVAL, utp.UTP_TIMEOUT = old
        a.close()
        ta.close()
    print("SYN timeout, peerwire uTP first / TCP fallback remembered, plain retry over uTP, uTP only / TCP only / "
          "TCP joining reported: OK")


if __name__ == "__main__":
    asyncio.run(asyncio.wait_for(main(), 240))
    print("ALL OK (utp)")
