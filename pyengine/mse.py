"""Message Stream Encryption (MSE/PE, the "BitTorrent protocol encryption" of Vuze/libtorrent/µTorrent/qBittorrent).

DH key exchange (768-bit prime, generator 2), the info hash as shared secret (SKEY), RC4 with the first 1024 bytes of
each keystream dropped. Only obfuscation: its purpose is getting through peers and ISPs that refuse plain BitTorrent.

    A -> B  Ya, PadA
    B -> A  Yb, PadB
    A -> B  SHA1('req1', S), SHA1('req2', SKEY) xor SHA1('req3', S), RC4a(VC, crypto_provide, len(PadC), PadC, len(IA)), RC4a(IA)
    B -> A  RC4b(VC, crypto_select, len(PadD), PadD), payload (RC4b or plain, as selected)

RC4 runs in pure Python (~2-4 MB/s): enough for metadata (a few KiB to a few MiB per torrent) and handshakes.
"""
import asyncio
import hashlib
import os
import random

P = int("FFFFFFFFFFFFFFFFC90FDAA22168C234C4C6628B80DC1CD129024E088A67CC74020BBEA63B139B22514A08798E3404DDEF9519B3CD3A4"
        "31B302B0A6DF25F14374FE1356D6D51C245E485B576625E7EC6F44C42E9A63A36210000000000090563", 16)
G = 2
VC = b"\x00" * 8
CRYPTO_PLAIN, CRYPTO_RC4 = 0x01, 0x02
PAD_MAX = 512
BT_HEADER = b"\x13BitTorrent protocol"


class MSEError(Exception):
    pass


def _sha1(*parts):
    # SHA-1 is what the MSE/PE protocol specifies (HASH('req1', S), 'keyA'/'keyB' RC4 keys…): other clients only speak this
    h = hashlib.sha1()
    for p in parts:
        h.update(p)
    return h.digest()


class RC4:
    __slots__ = ("S", "i", "j")

    def __init__(self, key, drop=1024):
        S = bytearray(range(256))
        j = 0
        kl = len(key)
        for i in range(256):
            j = (j + S[i] + key[i % kl]) & 0xFF
            S[i], S[j] = S[j], S[i]
        self.S, self.i, self.j = S, 0, 0
        if drop:
            self.crypt(bytes(drop))

    def crypt(self, data):
        S, i, j = self.S, self.i, self.j
        out = bytearray(len(data))
        for k, b in enumerate(data):
            i = (i + 1) & 0xFF
            si = S[i]
            j = (j + si) & 0xFF
            sj = S[j]
            S[i], S[j] = sj, si
            out[k] = b ^ S[(si + sj) & 0xFF]
        self.i, self.j = i, j
        return bytes(out)


class DH:
    def __init__(self):
        self.x = int.from_bytes(os.urandom(20), "big")
        self.pub = pow(G, self.x, P).to_bytes(96, "big")

    def secret(self, other):
        y = int.from_bytes(other, "big")
        if not 1 < y < P - 1:
            raise MSEError("bad public key")
        return pow(y, self.x, P).to_bytes(96, "big")


def _pad():
    return os.urandom(random.randint(0, PAD_MAX))


class Stream:
    """A connection after the handshake: plain or RC4 both ways. Same interface either way."""

    def __init__(self, reader, writer, enc=None, dec=None, buf=b""):
        self.reader, self.writer, self.enc, self.dec = reader, writer, enc, dec
        self.buf = bytearray(self.dec.crypt(buf) if (dec and buf) else buf)
        self.rx = self.tx = 0
        self.encrypted = enc is not None

    async def read_exactly(self, n):
        while len(self.buf) < n:
            chunk = await self.reader.read(max(n - len(self.buf), 16384))
            if not chunk:
                raise asyncio.IncompleteReadError(bytes(self.buf), n)
            self.rx += len(chunk)
            self.buf += self.dec.crypt(chunk) if self.dec else chunk
        out = bytes(self.buf[:n])
        del self.buf[:n]
        return out

    def write(self, data):
        closing = getattr(self.writer, "is_closing", None)      # TCP: asyncio's writer; uTP's UtpConn drops it by itself
        if closing is not None and closing():
            return      # lost (RST): asyncio would log "socket.send() raised exception" for every later write (a burst of
            #             ut_metadata requests); the session ends at its next read. No exception: Job.meta_released
            #             writes to OTHER sessions, outside their own error handling
        self.tx += len(data)
        self.writer.write(self.enc.crypt(data) if self.enc else data)

    async def drain(self):
        await self.writer.drain()

    def close(self):
        try:
            self.writer.close()
        except Exception:
            pass


async def _read_until(reader, buf, pattern, limit, deadline):
    """Reads into buf until `pattern` appears within the first `limit` bytes; returns the index just past it."""
    loop = asyncio.get_running_loop()
    while True:
        k = buf.find(pattern, 0, limit)
        if k >= 0:
            return k + len(pattern)
        if len(buf) >= limit:
            raise MSEError("sync pattern not found")
        left = deadline - loop.time()
        if left <= 0:
            raise MSEError("handshake timeout")
        chunk = await asyncio.wait_for(reader.read(4096), left)
        if not chunk:
            raise MSEError("connection closed during the handshake")
        buf += chunk


async def _read_n(reader, buf, n, deadline):
    loop = asyncio.get_running_loop()
    while len(buf) < n:
        left = deadline - loop.time()
        if left <= 0:
            raise MSEError("handshake timeout")
        chunk = await asyncio.wait_for(reader.read(4096), left)
        if not chunk:
            raise MSEError("connection closed during the handshake")
        buf += chunk


async def initiate(reader, writer, skey, ia=b"", provide=CRYPTO_RC4 | CRYPTO_PLAIN, timeout=10.0):
    """Outgoing handshake. `ia` (the BitTorrent handshake) travels encrypted inside it. Returns (Stream, selected)."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    dh = DH()
    writer.write(dh.pub + _pad())
    await writer.drain()
    buf = bytearray()
    await _read_n(reader, buf, 96, deadline)
    S = dh.secret(bytes(buf[:96]))
    del buf[:96]
    enc = RC4(_sha1(b"keyA", S, skey))
    dec = RC4(_sha1(b"keyB", S, skey))
    padc = b""
    msg = (_sha1(b"req1", S) + bytes(a ^ b for a, b in zip(_sha1(b"req2", skey), _sha1(b"req3", S)))
           + enc.crypt(VC + provide.to_bytes(4, "big") + len(padc).to_bytes(2, "big") + padc + len(ia).to_bytes(2, "big") + ia))
    writer.write(msg)
    await writer.drain()
    # B's answer starts after PadB (0-512 bytes): find RC4b(VC) = the first 8 bytes of B's keystream
    vc_enc = RC4(_sha1(b"keyB", S, skey)).crypt(VC)
    end = await _read_until(reader, buf, vc_enc, PAD_MAX + 8, deadline)
    dec.crypt(VC)
    del buf[:end]
    await _read_n(reader, buf, 6, deadline)
    head = dec.crypt(bytes(buf[:6]))
    del buf[:6]
    select = int.from_bytes(head[:4], "big")
    padd = int.from_bytes(head[4:6], "big")
    if padd > PAD_MAX or select not in (CRYPTO_PLAIN, CRYPTO_RC4) or not (select & provide):
        raise MSEError(f"bad crypto_select {select}")
    await _read_n(reader, buf, padd, deadline)
    dec.crypt(bytes(buf[:padd]))
    del buf[:padd]
    if select == CRYPTO_RC4:
        return Stream(reader, writer, enc, dec, bytes(buf)), select
    return Stream(reader, writer, None, None, bytes(buf)), select


async def respond(reader, writer, first, skeys, prefer=CRYPTO_RC4, timeout=10.0):
    """Incoming encrypted handshake. `first` = bytes already read; `skeys` = info hashes we accept.
    Returns (Stream, info hash, initial payload)."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    buf = bytearray(first)
    await _read_n(reader, buf, 96, deadline)
    dh = DH()
    S = dh.secret(bytes(buf[:96]))
    del buf[:96]
    writer.write(dh.pub + _pad())
    await writer.drain()
    end = await _read_until(reader, buf, _sha1(b"req1", S), PAD_MAX + 20, deadline)
    del buf[:end]
    await _read_n(reader, buf, 20, deadline)
    x = bytes(buf[:20])
    del buf[:20]
    r3 = _sha1(b"req3", S)
    want = bytes(a ^ b for a, b in zip(x, r3))
    skey = next((k for k in skeys if _sha1(b"req2", k) == want), None)
    if skey is None:
        raise MSEError("unknown torrent")
    dec = RC4(_sha1(b"keyA", S, skey))
    enc = RC4(_sha1(b"keyB", S, skey))
    await _read_n(reader, buf, 14, deadline)
    head = dec.crypt(bytes(buf[:14]))
    del buf[:14]
    if head[:8] != VC:
        raise MSEError("bad VC")
    provide = int.from_bytes(head[8:12], "big")
    padc = int.from_bytes(head[12:14], "big")
    if padc > PAD_MAX:
        raise MSEError("bad PadC")
    await _read_n(reader, buf, padc + 2, deadline)
    rest = dec.crypt(bytes(buf[:padc + 2]))
    del buf[:padc + 2]
    ia_len = int.from_bytes(rest[padc:padc + 2], "big")
    await _read_n(reader, buf, ia_len, deadline)
    ia = dec.crypt(bytes(buf[:ia_len]))
    del buf[:ia_len]
    select = prefer if provide & prefer else (CRYPTO_RC4 if provide & CRYPTO_RC4 else CRYPTO_PLAIN if provide & CRYPTO_PLAIN else 0)
    if not select:
        raise MSEError("no common crypto method")
    padd = b""
    writer.write(enc.crypt(VC + select.to_bytes(4, "big") + len(padd).to_bytes(2, "big") + padd))
    await writer.drain()
    if select == CRYPTO_RC4:
        return Stream(reader, writer, enc, dec, bytes(buf)), skey, ia
    return Stream(reader, writer, None, None, bytes(buf)), skey, ia
