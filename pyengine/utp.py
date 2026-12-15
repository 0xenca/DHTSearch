"""uTP (BEP 29): BitTorrent connections over UDP, sharing the DHT node's socket (krpc.Node hands us every datagram whose
first byte is a uTP header; KRPC messages start with "d").

Many peers (behind NAT, or clients that prefer it) only answer uTP; a probe tries uTP first and TCP when the SYN gets
no answer within UTP_TIMEOUT. A UtpConn is used like an asyncio (reader, writer) pair: read(n) / write / drain / close /
get_extra_info("peername"), so MSE (mse.Stream) and the peer wire protocol (peerwire.Session) run on it unchanged.

What is implemented: SYN / STATE / DATA / FIN / RESET, sequence and ack numbers, the advertised receive window,
retransmission on timeout (RFC 6298 RTO), after 3 duplicate acks and on partial acks while recovering (NewReno style),
a simplified LEDBAT congestion window (100 ms target
delay from the peer's timestamp difference), packets ≤ PACKET_MAX bytes. Selective acks from peers are skipped (we never
send them); out-of-order packets are kept (≤ OOO_MAX) until the gap is filled.

close() sends what is queued and a FIN and lingers ≤ LINGER_S until it is acked; abort() forgets at once.

Memory stays flat: ≤ UTP_MAX connections per socket, ≤ RECV_MAX / SEND_MAX buffered per connection, idle and half-open
connections expire, the per-IP SYN counters are cleared every second. Incoming SYNs are accepted only while the owner says
so (`on_accept`: a probe is running and there is room), ≤ HALF_OPEN_MAX at once and ≤ SYN_PER_IP per second per address;
the answer to a SYN is one packet of the same size (no amplification).
"""
import asyncio
import os
import struct
import time
from collections import Counter, deque

ST_DATA, ST_FIN, ST_STATE, ST_RESET, ST_SYN = range(5)
VERSION = 1
HEADER = struct.Struct(">BBHIIIHH")
HDR = HEADER.size                       # 20
PACKET_MAX = 1400
MSS = PACKET_MAX - HDR                  # payload per packet
RECV_MAX = 64 * 1024                    # receive buffer (advertised window) per connection
SEND_MAX = 64 * 1024                    # unsent + in-flight bytes before drain() waits
OOO_MAX = 64                            # out-of-order packets kept per connection
TICK_S = 0.05
UTP_TIMEOUT = 3.0                       # a SYN without answer for this long: the caller falls back to TCP
SYN_INTERVAL = 1.0
SYN_TRIES = 3
RTO_INIT, RTO_MIN, RTO_MAX = 1.0, 0.5, 10.0
MAX_RETX = 6                            # the same packet sent this many times without an ack: connection lost
IDLE_S = 60.0
LINGER_S = 5.0                          # after close(): time left to get the queued data and the FIN acked
HALF_OPEN_S = 10.0                      # an incoming connection that sent no data for this long is dropped
HALF_OPEN_MAX = 256
SYN_PER_IP = 20                         # incoming SYNs per second per address
UTP_MAX = 2000                          # connections per socket
RESETS_PER_S = 200
TARGET_US = 100_000                     # LEDBAT target queuing delay
CWND_INIT, CWND_MAX = 4 * MSS, 64 * 1024


def is_utp(data):
    """A uTP v1 header (type 0-4)? KRPC (bencoded dict) starts with 0x64 and never matches."""
    return len(data) >= HDR and (data[0] & 0x0F) == VERSION and (data[0] >> 4) <= ST_SYN


def _now_us():
    return int(time.monotonic() * 1_000_000) & 0xFFFFFFFF


def _acked(seq, ack):
    """Is packet `seq` covered by cumulative ack `ack` (16-bit wrap)?"""
    return ((ack - seq) & 0xFFFF) < 0x8000


def parse(data):
    """(type, connection id, timestamp, timestamp difference, window, seq, ack, payload) or None. Extensions are skipped."""
    if not is_utp(data):
        return None
    tv, ext, cid, ts, tsd, wnd, seq, ack = HEADER.unpack_from(data)
    off = HDR
    while ext:
        if off + 2 > len(data):
            return None
        ext, ln = data[off], data[off + 1]
        off += 2 + ln
        if off > len(data):
            return None
    return tv >> 4, cid, ts, tsd, wnd, seq, ack, data[off:]


class UtpConn:
    """One uTP connection: also its own asyncio-style reader and writer."""
    kind = "utp"

    def __init__(self, mux, addr, recv_id, send_id, incoming):
        self.mux, self.addr = mux, addr
        self.recv_id, self.send_id = recv_id, send_id
        self.incoming = incoming
        self.state = "syn_sent"
        self.seq = 1
        self.ack_nr = 0
        self.rbuf = bytearray()
        self.ooo = {}                       # seq -> (type, payload)
        self.ooo_bytes = 0
        self.eof = False
        self.err = None
        self.sbuf = bytearray()
        self.outq = deque()                 # [seq, payload, sent_at, transmissions, type]
        self.fin_sent = False
        self.close_at = 0.0
        self.inflight = 0
        self.peer_wnd = RECV_MAX
        self.cwnd = float(CWND_INIT)
        self.srtt = None
        self.rttvar = 0.0
        self.rto = RTO_INIT
        self.dup = 0
        self.last_ack = None
        self.recover = None                 # after a loss: the last seq sent then (partial acks resend the next hole)
        self.reply_us = 0
        self.delay_min = [None, None]       # minimum one-way delay seen this minute and the previous one (base delay)
        self.delay_minute = 0
        self.got_data = False
        self.created = self.last_rx = time.monotonic()
        self.syn_at, self.syn_tries = 0.0, 0
        self.adv_wnd = RECV_MAX
        self.probe_at = 0.0
        self.rx = self.tx = 0
        self.connected = None               # outgoing: future set when the SYN is answered
        self._rwait = self._wwait = None

    # ------------------------------------------------------------- asyncio-style interface
    def get_extra_info(self, name, default=None):
        return self.addr if name == "peername" else default

    async def wait_connected(self):
        await self.connected

    async def read(self, n=-1):
        while not self.rbuf:
            if self.err is not None:
                raise ConnectionResetError(str(self.err))
            if self.eof or self.state != "connected":
                return b""
            self._rwait = asyncio.get_running_loop().create_future()
            try:
                await self._rwait
            finally:
                self._rwait = None
        k = len(self.rbuf) if n is None or n < 0 else min(n, len(self.rbuf))
        out = bytes(self.rbuf[:k])
        del self.rbuf[:k]
        if self.adv_wnd < 4 * MSS and self._rcv_wnd() >= 4 * MSS and self.state == "connected":
            self._send_state()                     # the window opened again: tell the peer
        return out

    def write(self, data):
        if self.state != "connected" or not data:
            return
        self.sbuf += data
        self._flush()

    async def drain(self):
        while self.state == "connected" and len(self.sbuf) + self.inflight > SEND_MAX:
            self._wwait = asyncio.get_running_loop().create_future()
            try:
                await self._wwait
            finally:
                self._wwait = None
        if self.err is not None:
            raise ConnectionResetError(str(self.err))

    def close(self):
        """Reading and writing stop at once; the data still queued goes out, then a FIN, and the connection lingers until
        all of it is acked (≤ LINGER_S) so the peer's late packets get acks instead of a RESET."""
        if self.state == "closed":
            return
        if self.state != "connected":
            self._end(None)
            return
        self.state = "closing"
        self.close_at = time.monotonic()
        self.rbuf.clear()
        self.ooo.clear()
        self.ooo_bytes = 0
        self._flush()
        self._wake()

    def abort(self):
        """Forget the connection at once without telling the peer (a SYN that got no answer, the socket closing)."""
        if self.state != "closed":
            self._end(None)

    # ------------------------------------------------------------- internals
    def _end(self, err):
        self.state = "closed"
        if err is not None and self.err is None:
            self.err = err
        self.mux._remove(self)
        self.sbuf.clear()
        self.outq.clear()
        self.ooo.clear()
        self.inflight = self.ooo_bytes = 0
        if self.connected is not None and not self.connected.done():
            self.connected.set_exception(ConnectionResetError(str(err or "uTP connection closed")))
        self._wake()

    def _wake(self):
        for f in (self._rwait, self._wwait):
            if f is not None and not f.done():
                f.set_result(None)

    def _rcv_wnd(self):
        return max(RECV_MAX - len(self.rbuf) - self.ooo_bytes, 0)

    def _send(self, typ, seq, payload=b""):
        wnd = self._rcv_wnd()
        if typ != ST_SYN:
            self.adv_wnd = wnd
        cid = self.recv_id if typ == ST_SYN else self.send_id
        self.mux._sendto(HEADER.pack((typ << 4) | VERSION, 0, cid, _now_us(), self.reply_us, wnd, seq, self.ack_nr) + payload,
                         self.addr)
        self.tx += len(payload)

    def _send_state(self):
        self._send(ST_STATE, self.seq)

    def _send_syn(self, now):
        self.syn_at = now
        self.syn_tries += 1
        self._send(ST_SYN, 1)

    def _flush(self, probe=False):
        if self.state not in ("connected", "closing"):
            return
        win = max(min(int(self.cwnd), self.peer_wnd), 0)
        now = time.monotonic()
        while self.sbuf and len(self.outq) < 512:
            n = min(MSS, len(self.sbuf))
            if self.inflight + n > win and (self.inflight or not probe):
                break                              # a closed window is probed by _tick only (one packet per second)
            probe = False
            payload = bytes(self.sbuf[:n])
            del self.sbuf[:n]
            self.outq.append([self.seq, payload, now, 1, ST_DATA])
            self._send(ST_DATA, self.seq, payload)
            self.seq = (self.seq + 1) & 0xFFFF
            self.inflight += n
        if self.state == "closing" and not self.sbuf and not self.fin_sent and len(self.outq) < 512:
            self.fin_sent = True
            self.outq.append([self.seq, b"", now, 1, ST_FIN])
            self._send(ST_FIN, self.seq)
            self.seq = (self.seq + 1) & 0xFFFF
        if self._wwait is not None and len(self.sbuf) + self.inflight <= SEND_MAX:
            self._wake()

    def _on_packet(self, typ, ts, tsd, wnd, seq, ack, payload, now):
        self.last_rx = now
        self.reply_us = (_now_us() - ts) & 0xFFFFFFFF
        self.peer_wnd = wnd
        if typ == ST_RESET:
            self.mux.stats["resets_in"] += 1
            self._end(ConnectionResetError("uTP reset by the peer"))
            return
        if self.state == "syn_sent":
            if typ != ST_STATE:
                return
            self.ack_nr = (seq - 1) & 0xFFFF       # the peer's first data packet will carry `seq`
            self.state = "connected"
            self.seq = 2
            if self.connected is not None and not self.connected.done():
                self.connected.set_result(None)
            return
        self._on_ack(typ, ack, tsd, now)
        if self.state == "closed":
            return
        if typ in (ST_DATA, ST_FIN):
            if not self.got_data:
                self.got_data = True
                if self.incoming:
                    self.mux.half_open -= 1
            self._on_data(typ, seq, payload)

    def _on_ack(self, typ, ack, tsd, now):
        acked, sample = 0, None
        q = self.outq
        while q and _acked(q[0][0], ack):
            e = q.popleft()
            acked += len(e[1])
            if e[3] == 1:
                sample = now - e[2]
        if acked:
            self.inflight = max(self.inflight - acked, 0)
            self.dup = 0
            if self.recover is not None:
                if _acked(self.recover, ack):
                    self.recover = None
                elif q:
                    self._resend(q[0], now)        # partial ack: the next packet of that window was lost too
            if sample is not None:
                if self.srtt is None:
                    self.srtt, self.rttvar = sample, sample / 2
                else:
                    self.rttvar = 0.75 * self.rttvar + 0.25 * abs(self.srtt - sample)
                    self.srtt = 0.875 * self.srtt + 0.125 * sample
                self.rto = min(max(self.srtt + 4 * self.rttvar, RTO_MIN), RTO_MAX)
            self._ledbat(acked, tsd, now)
            self._flush()
        elif typ == ST_STATE:
            if q and ack == self.last_ack:
                self.dup += 1
                if self.dup >= min(3, max(len(q) - 1, 1)):   # fast retransmit (early retransmit, RFC 5827)
                    self.dup = 0
                    self.recover = (self.seq - 1) & 0xFFFF
                    self.cwnd = max(self.cwnd / 2, float(MSS))
                    self._resend(q[0], now)
            self._flush()                          # maybe a window update
        self.last_ack = ack
        if self.state == "closing" and self.fin_sent and not q:
            self._end(None)                        # everything we sent, FIN included, was acked

    def _ledbat(self, acked, tsd, now):
        if not tsd:
            self.cwnd = min(self.cwnd + acked * MSS / self.cwnd, CWND_MAX)
            return
        minute = int(now // 60)
        if minute != self.delay_minute:
            self.delay_minute, self.delay_min = minute, [None, self.delay_min[0]]
        if self.delay_min[0] is None or tsd < self.delay_min[0]:
            self.delay_min[0] = tsd
        base = min(x for x in self.delay_min if x is not None)
        off = (TARGET_US - (tsd - base)) / TARGET_US
        self.cwnd = min(max(self.cwnd + off * acked * MSS / self.cwnd, MSS), CWND_MAX)

    def _on_data(self, typ, seq, payload):
        d = (seq - self.ack_nr - 1) & 0xFFFF
        if d == 0 and len(self.rbuf) + len(payload) > RECV_MAX + MSS:
            d = 0x8000                             # beyond our window: not taken (nor acked), the sender sends it again
        if d == 0:
            self._deliver(typ, payload)
            self.ack_nr = seq
            while True:
                nxt = (self.ack_nr + 1) & 0xFFFF
                e = self.ooo.pop(nxt, None)
                if e is None:
                    break
                self.ooo_bytes -= len(e[1])
                self._deliver(*e)
                self.ack_nr = nxt
        elif d < OOO_MAX and seq not in self.ooo and self.ooo_bytes + len(payload) <= RECV_MAX:
            self.ooo[seq] = (typ, bytes(payload))
            self.ooo_bytes += len(payload)
        if self.state != "closed":
            self._send_state()

    def _deliver(self, typ, payload):
        if typ == ST_FIN:
            self.eof = True
        elif payload and not self.eof and self.state == "connected":
            self.rbuf += payload
            self.rx += len(payload)
        if self._rwait is not None:
            self._wake()

    def _resend(self, e, now):
        e[2] = now
        e[3] += 1
        self.mux.stats["retransmits"] += 1
        self._send(e[4], e[0], e[1])

    def _tick(self, now):
        if self.state == "syn_sent":
            if now - self.syn_at >= SYN_INTERVAL:
                if self.syn_tries >= SYN_TRIES:
                    self._end(TimeoutError("uTP: no answer to the SYN"))
                else:
                    self._send_syn(now)
            return
        if self.incoming and not self.got_data and now - self.created > HALF_OPEN_S:
            self._end(TimeoutError("uTP: half-open"))
            return
        if self.state == "closing" and now - self.close_at > LINGER_S:
            self.mux.stats["resets_out"] += 1
            self._send(ST_RESET, self.seq)         # not all acked in time: tell the peer instead of leaving it waiting
            self._end(None)
            return
        if now - self.last_rx > IDLE_S:
            self._end(TimeoutError("uTP: idle"))
            return
        if self.outq and now - self.outq[0][2] > self.rto:
            e = self.outq[0]
            if e[3] >= MAX_RETX:
                self._end(TimeoutError("uTP: no acks"))
                return
            self.rto = min(self.rto * 2, RTO_MAX)
            self.cwnd = float(MSS)
            self.recover = (self.seq - 1) & 0xFFFF
            self._resend(e, now)
        elif not self.outq and self.sbuf and now - self.probe_at >= 1.0:
            self.probe_at = now
            self._flush(probe=True)                # closed window: probe with one packet


class Mux:
    """The uTP connections of one UDP socket. `sendto(data, addr)` sends a datagram; `on_accept(conn)` decides whether an
    incoming connection is taken (True) or reset (False)."""

    def __init__(self, sendto, on_accept=None):
        self.sendto = sendto
        self.on_accept = on_accept
        self.conns = {}                     # (addr, recv_id) -> UtpConn
        self.half_open = 0
        self.stats = Counter()              # packets_in/out, bytes_in/out, syn_in, syn_rejected, resets_in/out, retransmits
        self._syn_ip = {}
        self._syn_sec = 0
        self._resets = 0
        self._task = None
        self.closed = False

    def start(self):
        if self._task is None:
            self._task = asyncio.get_running_loop().create_task(self._ticker())

    async def _ticker(self):
        while not self.closed:
            await asyncio.sleep(TICK_S)
            self.tick(time.monotonic())

    def tick(self, now):
        sec = int(now)
        if sec != self._syn_sec:
            self._syn_sec, self._resets = sec, 0
            self._syn_ip.clear()
        for c in list(self.conns.values()):
            c._tick(now)

    def close(self):
        self.closed = True
        if self._task is not None:
            self._task.cancel()
        for c in list(self.conns.values()):
            c.close()                              # FIN once, no lingering: the socket goes away
            c.abort()

    def _sendto(self, data, addr):
        self.stats["packets_out"] += 1
        self.stats["bytes_out"] += len(data) + 28
        try:
            self.sendto(data, addr)
        except OSError:
            self.stats["send_errors"] += 1

    def _remove(self, c):
        if self.conns.get((c.addr, c.recv_id)) is c:
            del self.conns[(c.addr, c.recv_id)]
            if c.incoming and not c.got_data:
                self.half_open -= 1

    def connect(self, addr):
        """An outgoing connection (SYN sent); await conn.wait_connected() before using it."""
        if self.closed or len(self.conns) >= UTP_MAX:
            raise ConnectionError("uTP: too many connections")
        addr = (addr[0], int(addr[1]))
        for _ in range(8):
            rid = int.from_bytes(os.urandom(2), "big")
            if (addr, rid) not in self.conns:
                break
        else:
            raise ConnectionError("uTP: no free connection id")
        c = UtpConn(self, addr, rid, (rid + 1) & 0xFFFF, False)
        c.connected = asyncio.get_running_loop().create_future()
        c.connected.add_done_callback(lambda f: f.cancelled() or f.exception())   # never "exception was never retrieved"
        self.conns[(addr, rid)] = c
        c._send_syn(time.monotonic())
        return c

    def _reset(self, addr, cid, seq):
        if self._resets >= RESETS_PER_S:
            return
        self._resets += 1
        self.stats["resets_out"] += 1
        self._sendto(HEADER.pack((ST_RESET << 4) | VERSION, 0, cid, _now_us(), 0, 0, (seq + 1) & 0xFFFF, seq), addr)

    def datagram_received(self, data, addr):
        p = parse(data)
        if p is None:
            return
        self.stats["packets_in"] += 1
        self.stats["bytes_in"] += len(data) + 28
        typ, cid, ts, tsd, wnd, seq, ack, payload = p
        addr = (addr[0], addr[1])
        now = time.monotonic()
        if typ == ST_SYN:
            c = self.conns.get((addr, (cid + 1) & 0xFFFF))
            if c is not None:                      # our answer got lost: answer again
                c._send_state()
                return
            self._accept(addr, cid, ts, seq, now)
            return
        c = self.conns.get((addr, cid))
        if c is None and typ == ST_RESET:          # a RESET may carry our send id: recv id = send id ± 1 (as libutp)
            for k in ((cid + 1) & 0xFFFF, (cid - 1) & 0xFFFF):
                o = self.conns.get((addr, k))
                if o is not None and o.send_id == cid:
                    c = o
                    break
        if c is None:
            if typ != ST_RESET:
                self._reset(addr, cid, seq)
            return
        c._on_packet(typ, ts, tsd, wnd, seq, ack, payload, now)

    def _accept(self, addr, cid, ts, seq, now):
        self.stats["syn_in"] += 1
        n_ip = self._syn_ip.get(addr[0], 0)
        if (self.on_accept is None or self.closed or len(self.conns) >= UTP_MAX or self.half_open >= HALF_OPEN_MAX
                or n_ip >= SYN_PER_IP or len(self._syn_ip) >= 4096):
            self.stats["syn_rejected"] += 1
            self._reset(addr, cid, seq)
            return
        self._syn_ip[addr[0]] = n_ip + 1
        c = UtpConn(self, addr, (cid + 1) & 0xFFFF, cid, True)
        c.state = "connected"
        c.seq = int.from_bytes(os.urandom(2), "big")
        c.ack_nr = seq
        c.reply_us = (_now_us() - ts) & 0xFFFFFFFF
        self.conns[(addr, c.recv_id)] = c
        self.half_open += 1
        if not self.on_accept(c):
            self.stats["syn_rejected"] += 1
            self._remove(c)
            c.state = "closed"
            self._reset(addr, cid, seq)
            return
        c._send_state()


class _Endpoint(asyncio.DatagramProtocol):
    def __init__(self, mux_box):
        self.box = mux_box

    def datagram_received(self, data, addr):
        self.box[0].datagram_received(data, addr)

    def error_received(self, exc):
        pass


async def listen(host, port, on_accept=None):
    """A UDP socket with only uTP on it (tests and the self-test's fake seeder; the engine shares the DHT socket).
    Returns (mux, transport)."""
    box = [None]
    loop = asyncio.get_running_loop()
    transport, _ = await loop.create_datagram_endpoint(lambda: _Endpoint(box), local_addr=(host, port))
    box[0] = Mux(transport.sendto, on_accept)
    box[0].start()
    return box[0], transport
