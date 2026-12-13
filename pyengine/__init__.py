"""Own crawler engine (4.9): pure Python (standard library, asyncio), the same worker contract as the libtorrent one.

    bencode.py   strict, bounded bencoding (DHT messages, extension messages, metadata)
    krpc.py      DHT node: BEP 5 (routing table, answers, iterative get_peers), BEP 42 node id, BEP 51 sampling
    mse.py       Message Stream Encryption (BEP 8 style MSE/PE: DH 768 bits + RC4), initiator and responder
    peerwire.py  BitTorrent connection: handshake, BEP 10 extensions, BEP 9 ut_metadata (SHA-1 checked), seeders
    trackers.py  UDP tracker client (BEP 15): batched scrapes and announces on one socket
    engine.py    OwnEngine: jobs, timeouts and health breakdown like crawler.Crawler, run inside a shards worker

What it does not do (yet): uTP, PEX, IPv6 DHT, downloading pieces.
"""
