"""BEP 33 (DHT scrape) in the own engine, on 127.0.0.1 only:

- Bloom filter: the specification's test vector (192.0.2.0-255 and 2001:db8::-2001:db8::3e7 -> 1224.93), estimates
  for an empty, 1-address, 100-address and saturated filter, OR of filters = filter of the union;
- server side: announce_peer keeps the "seed" flag, get_peers answers BFsd/BFpe only when asked with scrape=1 and only
  with values, the filters are built from the stored peers;
- client side: lookup(on_scrape=...) asks scrape=1 through 3 nodes and receives every node's filters.
"""
import asyncio
import ipaddress
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from pyengine import krpc  # noqa: E402


def filt(ips):
    bf = bytearray(krpc.BLOOM_BYTES)
    for ip in ips:
        krpc.bloom_add(bf, ip)
    return bf


def spec_vector():
    v4 = ["192.0.2.%d" % i for i in range(256)]
    base = int(ipaddress.ip_address("2001:db8::"))
    v6 = [str(ipaddress.ip_address(base + i)) for i in range(0x3e8)]
    assert len(v4) + len(v6) == 1256
    bf = filt(v4 + v6)
    est = krpc.bloom_size(bf)
    assert abs(est - 1224.9308) < 0.01, est
    assert bytes(bf[:16]).hex() == "f6c3f5eaa07ffd91bde89f777f26fb2b", bytes(bf[:16]).hex()
    assert krpc.bloom_estimate(bf) == 1225
    print("Bloom: specification test vector (1256 addresses -> 1224.93, first bytes F6C3F5EA...): OK")


def estimates():
    assert krpc.bloom_estimate(bytearray(krpc.BLOOM_BYTES)) == 0
    one = filt(["10.1.2.3"])
    assert sum(bin(b).count("1") for b in one) in (1, 2)
    assert krpc.bloom_estimate(one) in (0, 1), krpc.bloom_size(one)    # a single address setting one bit twice -> 0.5
    assert krpc.bloom_estimate(filt(["10.1.2.3", "10.1.2.3"])) == krpc.bloom_estimate(one), "duplicates count once"
    hundred = ["10.0.%d.%d" % (i // 200, i % 200 + 1) for i in range(100)]
    est = krpc.bloom_estimate(filt(hundred))
    assert 90 <= est <= 110, est
    sat = krpc.bloom_size(bytes([0xFF]) * krpc.BLOOM_BYTES)
    assert 7700 < sat < 7900, sat
    assert krpc.bloom_size(bytes([0xFF]) * krpc.BLOOM_BYTES) >= krpc.bloom_size(filt(hundred))
    a, b = filt(hundred[:60]), filt(hundred[40:])
    assert bytes(x | y for x, y in zip(a, b)) == bytes(filt(hundred)), "OR of filters = filter of the union"
    v6 = filt(["2001:db8::1"])
    assert any(v6) and krpc.bloom_estimate(v6) in (0, 1)
    print("Bloom: estimates 0 / 1 / ~100 / saturated, OR = union, IPv6: OK")


def server_filters():
    n = krpc.Node(None, allow_private=True)
    ih, now = os.urandom(20), time.time()
    seeds = ["10.0.0.%d" % i for i in range(1, 4)]
    peers = ["10.0.1.%d" % i for i in range(1, 6)]
    for ip in seeds:
        n._store(ih, (ip, 6881), now, seed=True)
    for ip in peers:
        n._store(ih, (ip, 6881), now)
    assert all(t < 0 for (ip, _p), t in n.peers[ih].items() if ip in seeds)
    assert all(t > 0 for (ip, _p), t in n.peers[ih].items() if ip in peers)
    sd, pe = n._filters(ih)
    assert len(sd) == len(pe) == krpc.BLOOM_BYTES
    assert sd == bytes(filt(seeds)) and pe == bytes(filt(peers))
    assert n._filters(os.urandom(20)) == (bytes(krpc.BLOOM_BYTES), bytes(krpc.BLOOM_BYTES))
    # a seed that announces again as a leecher becomes a leecher (latest announce wins)
    n._store(ih, (seeds[0], 6881), now)
    sd, pe = n._filters(ih)
    assert sd == bytes(filt(seeds[1:])) and pe == bytes(filt(peers + seeds[:1]))
    # expired peers leave the filters once _values pruned them (seeds keep -t: the age is abs(t))
    n._store(ih, ("10.0.2.1", 6881), now - krpc.PEER_TTL - 10, seed=True)
    n._values(ih, now)
    assert ("10.0.2.1", 6881) not in n.peers[ih]
    print("Server: seed flag stored, BFsd/BFpe built from the stored peers, expiry: OK")


async def network_cases():
    loop = asyncio.get_running_loop()
    nodes, trs = [], []
    for _ in range(3):
        n = krpc.Node(None, allow_private=True)
        t, _ = await loop.create_datagram_endpoint(lambda n=n: n, local_addr=("127.0.0.1", 0))
        nodes.append((n, t.get_extra_info("sockname")[:2]))
        trs.append(t)
    try:
        (a, _aa), (b, ba), (c, ca) = nodes
        await a.query(ba, "ping")
        await b.query(ca, "ping")                       # a knows b, b knows c
        ih = os.urandom(20)

        # announce_peer with seed=1 through the network: b keeps the flag
        r = await a.query(ba, "get_peers", {b"info_hash": ih})
        assert b"BFsd" not in r, "no filters without values"
        await a.query(ba, "announce_peer", {b"info_hash": ih, b"port": 7001, b"token": r[b"token"], b"seed": 1})
        assert b.peers[ih][("127.0.0.1", 7001)] < 0, "seed flag kept"
        r = await a.query(ba, "get_peers", {b"info_hash": ih})
        await a.query(ba, "announce_peer", {b"info_hash": ih, b"port": 7002, b"token": r[b"token"]})
        assert b.peers[ih][("127.0.0.1", 7002)] > 0, "no seed flag -> leecher"

        # filters only when asked
        r = await a.query(ba, "get_peers", {b"info_hash": ih})
        assert b"values" in r and b"BFsd" not in r and b"BFpe" not in r
        r = await a.query(ba, "get_peers", {b"info_hash": ih, b"scrape": 1})
        assert len(r[b"BFsd"]) == len(r[b"BFpe"]) == krpc.BLOOM_BYTES
        assert r[b"BFsd"] == bytes(filt(["127.0.0.1"])) == r[b"BFpe"], "same IP as seed (port 7001) and peer (7002)"

        # c holds other swarm members; a's lookup with on_scrape collects b's and c's filters
        seeds = ["10.0.0.%d" % i for i in range(1, 4)]
        peers = ["10.0.1.%d" % i for i in range(1, 6)]
        now = time.time()
        for ip in seeds:
            c._store(ih, (ip, 6881), now, seed=True)
        for ip in peers:
            c._store(ih, (ip, 6881), now)
        got, vals = [], []
        sent = await a.lookup(ih, "get_peers", on_values=vals.extend, on_scrape=lambda sd, pe: got.append((sd, pe)),
                              time_limit=5)
        assert sent >= 2, sent
        assert len(got) == 2, len(got)
        sd = bytes(map(lambda x: x[0] | x[1], zip(got[0][0], got[1][0])))
        pe = bytes(map(lambda x: x[0] | x[1], zip(got[0][1], got[1][1])))
        assert sd == bytes(filt(seeds + ["127.0.0.1"])) and pe == bytes(filt(peers + ["127.0.0.1"]))
        assert abs(krpc.bloom_estimate(sd) - 4) <= 1 and abs(krpc.bloom_estimate(pe) - 6) <= 1
        assert ("127.0.0.1", 7001) in vals and ("10.0.0.1", 6881) in vals

        # without on_scrape the lookup does not ask for filters (and never calls back)
        before = c.stats["q_in_get_peers"]
        await a.lookup(ih, "get_peers", on_values=lambda ps: None, time_limit=5)
        assert c.stats["q_in_get_peers"] > before
    finally:
        for t in trs:
            t.close()
        await asyncio.sleep(0.05)
    print("Network: announce seed=1, scrape=1 answers, lookup(on_scrape) through 3 nodes: OK")


def job_estimate():
    from pyengine.engine import Job
    from trackers import DHT_SCRAPE_URL

    job = Job(None, "00" * 20, "refresh", 30)
    assert job.dht_estimate() is None
    job.bf_sd, job.bf_pe = filt(["10.0.0.1", "10.0.0.2"]), filt(["10.0.1.1"])
    assert job.dht_estimate() == (2, 1), job.dht_estimate()
    d = job.detail(time.time())
    assert {"u": DHT_SCRAPE_URL, "s": 2, "l": 1} in d["tr"], d["tr"]
    assert d["cs"] == d["cp"] == d["ci"] == 0
    assert DHT_SCRAPE_URL == "dht:bep33"
    print("Job: estimate from the OR of the filters: OK")


def main():
    spec_vector()
    estimates()
    server_filters()
    asyncio.run(network_cases())
    job_estimate()
    print("test_bep33: all OK")


if __name__ == "__main__":
    main()
