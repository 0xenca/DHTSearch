"""BitTorrent peer connections for probes: handshake (plain or MSE), BEP 10 extension handshake, BEP 9 ut_metadata
(the info dictionary, SHA-1 checked against the info hash), BEP 11 peer exchange (peers the peer tells us about) and who
is a seeder (have_all / full bitfield, BEP 6).

Transport: uTP first (BEP 29, utp.py, on the DHT socket) when the probe has a uTP socket; TCP joins the race when uTP has
not connected after `tcp_after` s (UTP_HEADSTART by default; at once when uTP fails) and the first to connect wins (an
address where uTP lost goes to job.no_utp for the rest of the probe). 5.7: `tcp=False` = uTP only (no TCP at all), no mux =
TCP only (engine setting peer_transport). Every TCP that joins a uTP race is one more connection in the router's table:
job.note("conn_tcp_joined").

Nothing is downloaded or uploaded: we say "have none" and never send pieces or PEX. A session reports to its probe
(`job`, see engine.Job) through a few callbacks: on_transport, on_connected, on_metadata, on_pex, on_closed; the job reads
the bitfield it kept.
"""
import asyncio
import hashlib
import os
import re
import struct

from . import mse, utp
from .bencode import decode_prefix, encode

PROTOCOL = b"\x13BitTorrent protocol"
RESERVED = bytes([0, 0, 0, 0, 0, 0x10, 0, 0x04])      # extension protocol (BEP 10) + fast extension (BEP 6)
UT_METADATA_ID = 3                                   # the id we ask peers to use for ut_metadata messages to us
UT_PEX_ID = 1                                        # … and for ut_pex messages
UTP_HEADSTART = 1.0                                  # s uTP has alone before TCP joins (default of the setting tcp_after_s)
PEX_PER_MSG = 50                                     # "added" peers read from one PEX message
PIECE = 16384
MAX_METADATA = 32 * 1024 * 1024
MAX_MSG = 2 * 1024 * 1024 + 64
CLIENT_VERSION = "DHTSearch 5.0"
_CLIENTS = {"qB": "qBittorrent", "UT": "µTorrent", "UM": "µTorrent Mac", "TR": "Transmission", "DE": "Deluge",
            "LT": "libtorrent", "lt": "libTorrent (rakshasa)", "BC": "BitComet", "AZ": "Vuze", "BI": "BiglyBT",
            "KT": "KTorrent", "BT": "BitTorrent", "FD": "Free Download Manager", "XL": "Xunlei", "TL": "Tribler",
            "PI": "PicoTorrent", "SD": "Thunder", "WW": "WebTorrent", "FW": "FrostWire", "AG": "Ares", "BN": "Baidu"}
_SAFE = re.compile(r"[^\w .,()/+:#@\-µ]")


def make_peer_id():
    return b"-DS0500-" + os.urandom(6).hex().encode()


def handshake_msg(ih, peer_id):
    return PROTOCOL + RESERVED + ih + peer_id


def client_name(peer_id, v=None):
    if isinstance(v, bytes) and v:
        return _SAFE.sub("", v.decode("utf-8", "replace"))[:40]
    if isinstance(peer_id, bytes) and len(peer_id) >= 8 and peer_id[0:1] == b"-" and peer_id[7:8] == b"-":
        code = peer_id[1:3].decode("latin-1")
        ver = peer_id[3:7].decode("latin-1")
        name = _CLIENTS.get(code, code)
        return _SAFE.sub("", f"{name} {'.'.join(c for c in ver if c.isalnum())}")[:40]
    return ""


def is_seed_bits(bits, num_pieces):
    """Full bitfield for num_pieces? (spare bits of the last byte are ignored)."""
    if not bits or not num_pieces:
        return False
    full, rem = divmod(num_pieces, 8)
    if len(bits) < full + (1 if rem else 0):
        return False
    if bits[:full] != b"\xff" * full:
        return False
    if rem:
        mask = (0xFF << (8 - rem)) & 0xFF
        return bits[full] & mask == mask
    return True


def looks_seed_bits(bits):
    """Without the metadata: every byte full except a last one whose set bits are a prefix (101… is not)."""
    if not bits:
        return False
    if bits[:-1] != b"\xff" * (len(bits) - 1):
        return False
    last = bits[-1]
    return last != 0 and ((~last & 0xFF) + 1) & (~last & 0xFF) == 0 and last & 0x80


class PeerError(Exception):
    pass


class Session:
    """One connection to one peer for one probe."""

    def __init__(self, job, ip, port, peer_id, incoming=False):
        self.job, self.ip, self.port, self.incoming = job, ip, port, incoming
        self.our_id = peer_id
        self.stream = None
        self.handshaken = False
        self.encrypted = False
        self.remote_id = b""
        self.client = ""
        self.ext = False
        self.ut_id = None                    # the peer's id for ut_metadata
        self.pex = False                     # the peer speaks ut_pex (it may send us peers)
        self.pex_msgs = 0
        self.transport = ""                  # "utp" or "tcp"
        self.meta_size = 0
        self.bits = None                     # bytearray bitfield
        self.have_all = False
        self.have_none = False
        self.upload_only = False
        self.meta = None                     # piece index -> bytes received (memory grows with what arrives, not the claim)
        self.meta_bad = False
        self.fetching = False
        self.closed = False
        self.error = ""

    # ------------------------------------------------------------- status the job reads
    def seeder(self, num_pieces):
        """True / False / None (unknown yet)."""
        if self.have_all:
            return True
        if self.have_none:
            return False if num_pieces else None
        if self.bits is not None:
            if num_pieces:
                return is_seed_bits(bytes(self.bits), num_pieces)
            return True if looks_seed_bits(bytes(self.bits)) else None
        return False if num_pieces else None

    # ------------------------------------------------------------- protocol
    async def _read_handshake(self, timeout):
        st = self.stream
        hs = await asyncio.wait_for(st.read_exactly(68), timeout)
        if hs[:20] != PROTOCOL:
            raise PeerError("not BitTorrent")
        if hs[28:48] != self.job.ih_bytes:
            raise PeerError("other torrent")
        self.ext = bool(hs[25] & 0x10)
        self.remote_id = hs[48:68]
        self.client = client_name(self.remote_id)

    def _send(self, msg_id, payload=b""):
        self.stream.write(struct.pack(">IB", 1 + len(payload), msg_id) + payload)

    def _send_ext(self, ext_id, d, tail=b""):
        self._send(20, bytes([ext_id]) + encode(d) + tail)

    def _after_handshake(self):
        self.handshaken = True
        if self.ext:
            self._send_ext(0, {"m": {"ut_metadata": UT_METADATA_ID, "ut_pex": UT_PEX_ID}, "v": CLIENT_VERSION, "reqq": 250})
        self._send(0x0F)                     # have_none (BEP 6): we have nothing to offer
        self.job.on_connected(self)

    async def loop(self, max_s):
        """Reads messages until the job is done with this peer or max_s passes."""
        loop = asyncio.get_running_loop()
        end = loop.time() + max_s
        st = self.stream
        await st.drain()
        while not self.job.finished:
            left = end - loop.time()
            if left <= 0 or self.job.release(self, loop.time()):
                return
            try:                                         # short waits: the job may release a quiet peer meanwhile
                hdr = await asyncio.wait_for(st.read_exactly(4), min(left, 2))
            except asyncio.TimeoutError:
                continue                                 # nothing lost: Stream keeps partial data in its buffer
            n = struct.unpack(">I", hdr)[0]
            if n == 0:
                continue
            if n > MAX_MSG:
                raise PeerError("message too large")
            body = await asyncio.wait_for(st.read_exactly(n), min(max(end - loop.time(), 0.5), 15))
            self._on_message(body[0], body[1:])
            await st.drain()

    def _on_message(self, mid, p):
        if mid == 5:                                     # bitfield
            if len(p) <= 1 << 20:
                self.bits = bytearray(p)
        elif mid == 4 and len(p) == 4:                   # have
            i = struct.unpack(">I", p)[0]
            if self.bits is None:
                self.bits = bytearray()
            if i < 8 << 20:
                need = i // 8 + 1
                if len(self.bits) < need:
                    self.bits.extend(b"\x00" * (need - len(self.bits)))
                self.bits[i // 8] |= 0x80 >> (i % 8)
        elif mid == 0x0E:                                # have_all
            self.have_all = True
        elif mid == 0x0F:                                # have_none
            self.have_none = True
        elif mid == 20 and p:
            self._on_extended(p[0], p[1:])

    def _on_extended(self, eid, p):
        try:
            d, end = decode_prefix(p)
        except ValueError:
            return
        if not isinstance(d, dict):
            return
        if eid == 0:                                     # extension handshake
            m = d.get(b"m")
            if isinstance(m, dict) and isinstance(m.get(b"ut_metadata"), int) and 0 < m[b"ut_metadata"] < 256:
                self.ut_id = m[b"ut_metadata"]
            if isinstance(m, dict) and isinstance(m.get(b"ut_pex"), int) and 0 < m[b"ut_pex"] < 256:
                self.pex = True
            ms = d.get(b"metadata_size")
            if isinstance(ms, int) and 0 < ms <= MAX_METADATA:
                self.meta_size = ms
            if d.get(b"upload_only"):
                self.upload_only = True
            if isinstance(d.get(b"v"), bytes):
                self.client = client_name(self.remote_id, d[b"v"])
            self._maybe_fetch()
        elif eid == UT_METADATA_ID:
            t = d.get(b"msg_type")
            piece = d.get(b"piece")
            if t == 0 and isinstance(piece, int):          # a request to us: reject (we serve nothing)
                if self.ut_id:
                    self._send_ext(self.ut_id, {"msg_type": 2, "piece": piece})
            elif t == 1 and isinstance(piece, int) and self.meta is not None:
                self._on_piece(piece, p[end:])
            elif t == 2:
                self.meta_bad = True                     # rejected: ask someone else
                self._stop_fetch()
        elif eid == UT_PEX_ID:
            self.pex_msgs += 1
            added = d.get(b"added")
            peers = []
            if isinstance(added, bytes):
                for i in range(0, min(len(added), 6 * PEX_PER_MSG) - 5, 6):
                    ip = ".".join(str(b) for b in added[i:i + 4])
                    port = struct.unpack(">H", added[i + 4:i + 6])[0]
                    if port:
                        peers.append((ip, port))
            self.job.on_pex(self, peers)

    def _maybe_fetch(self):
        if self.fetching or self.meta_bad or not self.ut_id or not self.meta_size or not self.job.want_metadata(self):
            return
        self.fetching = True
        self.meta = {}
        for i in range((self.meta_size + PIECE - 1) // PIECE):
            self._send_ext(self.ut_id, {"msg_type": 0, "piece": i})

    def _stop_fetch(self):
        if self.fetching:
            self.fetching = False
            self.meta = None
            self.job.meta_released(self)

    def _on_piece(self, i, data):
        n = (self.meta_size + PIECE - 1) // PIECE
        if not 0 <= i < n or i in self.meta:
            return
        want = min(PIECE, self.meta_size - i * PIECE)
        if len(data) != want:
            self.meta_bad = True
            self._stop_fetch()
            return
        self.meta[i] = bytes(data)
        if len(self.meta) == n:
            blob = b"".join(self.meta[k] for k in range(n))
            self.meta = None
            self.fetching = False
            if hashlib.sha1(blob).digest() == self.job.ih_bytes:
                self.job.on_metadata(self, blob)
            else:
                self.meta_bad = True
                self.job.meta_released(self, bad=True)

    def close(self):
        if self.closed:
            return
        self.closed = True
        if self.stream is not None:
            self.stream.close()
        self._stop_fetch()


async def _tcp(job, s, ip, port, connect_timeout):
    try:
        rw = await asyncio.wait_for(asyncio.open_connection(ip, port), connect_timeout)
    except (OSError, asyncio.TimeoutError):
        job.on_transport(s, "tcp", False)
        raise
    s.transport = "tcp"
    job.on_transport(s, "tcp", True)
    return rw


def _ok(t):
    return t is not None and t.done() and not t.cancelled() and t.exception() is None


def _note(job, key):
    """A connection event for the probe's counters (5.7); jobs without `note` (tests, selftest) ignore it."""
    fn = getattr(job, "note", None)
    if fn is not None:
        fn(key)


async def _open(job, s, ip, port, mux, connect_timeout, tcp_after=UTP_HEADSTART, use_tcp=True):
    """(reader, writer). uTP first when the probe has a uTP socket and this address did not ignore it before; TCP starts
    too when uTP has not connected after `tcp_after` s (or failed): the first to connect wins, the other is dropped.
    uTP that did not win counts as a uTP failure and the address goes to job.no_utp (TCP directly next time).
    use_tcp=False: uTP only (a uTP failure is the session's failure)."""
    a = (ip, port)
    no_utp = getattr(job, "no_utp", None)
    conn = None
    if mux is not None and (not use_tcp or (no_utp is not None and a not in no_utp)):
        try:
            conn = mux.connect(a)
        except ConnectionError:
            conn = None                                  # too many uTP connections: TCP this time
    if conn is None:
        if not use_tcp:
            raise ConnectionError("uTP only: no uTP connection available")
        return await _tcp(job, s, ip, port, connect_timeout)
    ut = asyncio.ensure_future(asyncio.wait_for(conn.wait_connected(), utp.UTP_TIMEOUT))
    tcp = None
    won = False
    try:
        await asyncio.wait({ut}, timeout=utp.UTP_TIMEOUT + 1 if not use_tcp else max(float(tcp_after), 0.0))
        if not _ok(ut) and not use_tcp:
            job.on_transport(s, "utp", False)
            if ut.done() and not ut.cancelled() and isinstance(ut.exception(), OSError):
                raise ut.exception()
            raise asyncio.TimeoutError()
        if not _ok(ut):
            _note(job, "conn_tcp_joined")
            tcp = asyncio.ensure_future(asyncio.wait_for(asyncio.open_connection(ip, port), connect_timeout))
            pending = {ut, tcp}
            while pending and not _ok(ut) and not _ok(tcp):
                _, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
        if _ok(ut):
            won = True
            s.transport = "utp"
            job.on_transport(s, "utp", True)
            return conn, conn
        no_utp.add(a)
        job.on_transport(s, "utp", False)
        if not _ok(tcp):
            job.on_transport(s, "tcp", False)
            raise tcp.exception() if tcp.done() and not tcp.cancelled() else asyncio.TimeoutError()
        s.transport = "tcp"
        job.on_transport(s, "tcp", True)
        return tcp.result()
    finally:
        if not won:
            conn.abort()
        ut.cancel()
        if tcp is not None:
            if won and _ok(tcp):
                tcp.result()[1].close()                  # both connected: keep uTP
            tcp.cancel()


async def connect(job, ip, port, peer_id, encryption="prefer", connect_timeout=7.0, max_s=30.0, mux=None,
                  tcp_after=UTP_HEADSTART, use_tcp=True):
    """Outgoing session. encryption: "prefer" (MSE, plain again if refused: a second connection), "plain", "require".
    mux: utp.Mux (uTP first; None = TCP only); tcp_after: seconds uTP has alone before TCP joins; use_tcp=False: uTP only.
    Always closes its connection and calls job.on_closed, also when cancelled (the probe ended)."""
    modes = {"prefer": ("mse", "plain"), "plain": ("plain",), "require": ("mse",)}.get(encryption, ("mse", "plain"))
    s = Session(job, ip, port, peer_id)
    writer = None
    try:
        for k, mode in enumerate(modes):
            if job.finished:
                break
            try:
                reader, writer = await _open(job, s, ip, port, mux, connect_timeout, tcp_after, use_tcp)
            except (OSError, asyncio.TimeoutError) as e:
                s.error = "connect: " + (type(e).__name__ if isinstance(e, asyncio.TimeoutError) else str(e))[:60]
                break
            try:
                ia = handshake_msg(job.ih_bytes, peer_id)
                if mode == "mse":
                    s.stream, sel = await mse.initiate(reader, writer, job.ih_bytes, ia, timeout=connect_timeout + 3)
                    s.encrypted = sel == mse.CRYPTO_RC4
                else:
                    s.stream = mse.Stream(reader, writer)
                    s.stream.write(ia)
                    await s.stream.drain()
                await s._read_handshake(connect_timeout + 3)
                s._after_handshake()
                await s.loop(max_s)
                break
            except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError, mse.MSEError, PeerError, ValueError) as e:
                s.error = (type(e).__name__ + ": " + str(e))[:80]
                if s.handshaken or k + 1 >= len(modes) or isinstance(e, PeerError):
                    break
                _close(writer)                           # refused the MSE handshake: try plain once
                writer, s.stream = None, None
                _note(job, "conn_mse_retry")
    finally:
        s.close()
        _close(writer)
        job.on_closed(s, connected=s.handshaken)
    return s


def _close(writer):
    if writer is not None:
        try:
            writer.close()
        except Exception:
            pass


async def accept(reader, writer, find_job, skeys, peer_id, timeout=10.0, max_s=30.0):
    """Incoming connection (TCP, or a utp.UtpConn as reader and writer): plain or MSE handshake for one of our probes
    (`find_job(ih_bytes)`), else closed."""
    peer = writer.get_extra_info("peername") or ("?", 0)
    job = s = None
    try:
        first = await asyncio.wait_for(reader.read(68), timeout)
        if first[:20] == PROTOCOL:
            while len(first) < 68:
                more = await asyncio.wait_for(reader.read(68 - len(first)), timeout)
                if not more:
                    raise PeerError("closed")
                first += more
            job = find_job(first[28:48])
            if job is None:
                raise PeerError("unknown torrent")
            stream, rest = mse.Stream(reader, writer, buf=first[68:]), first[:68]
        else:
            stream, ih, ia = await mse.respond(reader, writer, first, skeys(), timeout=timeout)
            job = find_job(ih)
            if job is None or ia[:20] != PROTOCOL or len(ia) < 68:
                raise PeerError("unknown torrent")
            rest = ia[:68]
            if len(ia) > 68:
                stream.buf[:0] = ia[68:]
        s = Session(job, peer[0], peer[1], peer_id, incoming=True)
        s.stream = stream
        s.encrypted = stream.encrypted
        s.transport = getattr(writer, "kind", "tcp")
        s.ext = bool(rest[25] & 0x10)
        s.remote_id = rest[48:68]
        s.client = client_name(s.remote_id)
        job.on_transport(s, s.transport, True)
        stream.write(handshake_msg(job.ih_bytes, peer_id))
        s._after_handshake()
        await s.loop(max_s)
    except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError, mse.MSEError, PeerError, ValueError) as e:
        if s is not None:
            s.error = str(e)[:80]
    finally:
        try:
            writer.close()
        except Exception:
            pass
        if s is not None:
            s.close()
            job.on_closed(s, connected=s.handshaken)
    return s
