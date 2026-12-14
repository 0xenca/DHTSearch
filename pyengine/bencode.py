"""Bencoding. The decoder is strict and bounded: everything it reads comes from strangers on the Internet."""

MAX_DEPTH = 64


class BencodeError(ValueError):
    pass


def decode_prefix(data, start=0, max_depth=MAX_DEPTH):
    """(value, end offset) of the bencoded value starting at `start` (ut_metadata messages carry raw bytes after it)."""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise BencodeError("bytes expected")
    data = bytes(data)
    n = len(data)

    def dec(i, depth):
        if i >= n:
            raise BencodeError("truncated")
        if depth > max_depth:
            raise BencodeError("too deep")
        c = data[i]
        if c == 0x69:                                   # i<int>e
            j = data.find(b"e", i + 1, i + 66)
            if j < 0:
                raise BencodeError("bad int")
            s = data[i + 1:j]
            if not s or (s[0:1] == b"0" and len(s) > 1) or s.startswith(b"-0") or not s.lstrip(b"-").isdigit():
                raise BencodeError("bad int")
            return int(s), j + 1
        if c == 0x6C:                                   # l…e
            out, i = [], i + 1
            while True:
                if i >= n:
                    raise BencodeError("truncated list")
                if data[i] == 0x65:
                    return out, i + 1
                v, i = dec(i, depth + 1)
                out.append(v)
        if c == 0x64:                                   # d…e (keys are byte strings)
            out, i = {}, i + 1
            while True:
                if i >= n:
                    raise BencodeError("truncated dict")
                if data[i] == 0x65:
                    return out, i + 1
                k, i = dec(i, depth + 1)
                if not isinstance(k, bytes):
                    raise BencodeError("non-string key")
                v, i = dec(i, depth + 1)
                out[k] = v
        if 0x30 <= c <= 0x39:                           # <len>:<bytes>
            j = data.find(b":", i, i + 12)
            if j < 0:
                raise BencodeError("bad string length")
            ln = data[i:j]
            if not ln.isdigit():
                raise BencodeError("bad string length")
            k = int(ln)
            if j + 1 + k > n:
                raise BencodeError("truncated string")
            return data[j + 1:j + 1 + k], j + 1 + k
        raise BencodeError("invalid byte 0x%02x" % c)

    return dec(start, 0)


def decode(data):
    v, end = decode_prefix(data)
    if end != len(data):
        raise BencodeError("trailing data")
    return v


def encode(v):
    out = []
    _enc(v, out)
    return b"".join(out)


def _enc(v, out):
    if isinstance(v, bool):
        v = int(v)
    if isinstance(v, int):
        out.append(b"i%de" % v)
    elif isinstance(v, str):
        b = v.encode()
        out.append(b"%d:" % len(b))
        out.append(b)
    elif isinstance(v, (bytes, bytearray)):
        out.append(b"%d:" % len(v))
        out.append(bytes(v))
    elif isinstance(v, (list, tuple)):
        out.append(b"l")
        for x in v:
            _enc(x, out)
        out.append(b"e")
    elif isinstance(v, dict):
        out.append(b"d")
        items = [((k.encode() if isinstance(k, str) else bytes(k)), x) for k, x in v.items()]
        for k, x in sorted(items, key=lambda kv: kv[0]):
            out.append(b"%d:" % len(k))
            out.append(k)
            _enc(x, out)
        out.append(b"e")
    else:
        raise TypeError(f"cannot bencode {type(v).__name__}")
