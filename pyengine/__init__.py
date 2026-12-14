"""The crawler engine (4.9, the only one since 5.0): pure Python (standard library, asyncio), run inside a shards worker.

    bencode.py   strict, bounded bencoding (DHT messages, extension messages, metadata)
    krpc.py      DHT node: BEP 5 (routing table, answers, iterative get_peers), BEP 42 node id, BEP 51 sampling
    utp.py       uTP (BEP 29) on the DHT socket: outgoing and incoming connections, LEDBAT, RTO, limits
    mse.py       Message Stream Encryption (BEP 8 style MSE/PE: DH 768 bits + RC4), initiator and responder
    peerwire.py  BitTorrent connection (uTP first, TCP joins): handshake, BEP 10, BEP 9 ut_metadata (SHA-1 checked),
                 BEP 11 PEX (peers received), seeders
    trackers.py  UDP tracker client (BEP 15): batched scrapes and announces on one socket
    engine.py    OwnEngine: jobs, timeouts and the health breakdown of every probe

What it does not do: IPv6 DHT, sending PEX, downloading pieces.
"""
