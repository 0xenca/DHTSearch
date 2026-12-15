"""Offline tests of the batch scrape (scraper.py) against fake UDP trackers on 127.0.0.1. Run: python tests/test_scraper.py"""
import os, socket, struct, sys, tempfile, threading, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import scraper as SC
from packing import unpack_hh
from store import Store


class FakeTracker(threading.Thread):
    """BEP 15 tracker: connect + scrape. swarm = {ih bytes: (seeders, completed, leechers)}; mode: ok | silent | error | short.
    limit: more hashes than this in one scrape get an error answer (like opentracker's "Exceeded maximum number…")."""
    def __init__(self, swarm, mode="ok", limit=None):
        super().__init__(daemon=True)
        self.swarm, self.mode, self.limit = swarm, mode, limit
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(0.2)
        self.url = "udp://127.0.0.1:%d/announce" % self.sock.getsockname()[1]
        self.connects = self.scrapes = 0
        self.sizes, self.cids = [], set()
        self.stop = False
        self.start()

    def run(self):
        while not self.stop:
            try:
                data, addr = self.sock.recvfrom(65536)
            except socket.timeout:
                continue
            except OSError:
                return
            cid, action, txid = struct.unpack(">QII", data[:16])
            if self.mode == "silent":
                continue
            if action == 0:
                self.connects += 1
                new = 1000 + self.connects
                self.cids.add(new)
                self.sock.sendto(struct.pack(">IIQ", 0, txid, new), addr)
            elif action == 2:
                self.scrapes += 1
                ihs = [data[16 + 20 * i: 36 + 20 * i] for i in range((len(data) - 16) // 20)]
                self.sizes.append((len(data), len(ihs)))
                assert cid in self.cids, "scrape with a connection id we gave"
                if self.mode == "error":
                    self.sock.sendto(struct.pack(">II", 3, txid) + b"go away", addr); continue
                if self.limit is not None and len(ihs) > self.limit:
                    self.sock.sendto(struct.pack(">II", 3, txid) + b"Exceeded maximum number of torrents in scrape request", addr)
                    continue
                if self.mode == "short":
                    ihs = ihs[:1]
                body = b"".join(struct.pack(">III", *self.swarm.get(ih, (0, 0, 0))) for ih in ihs)
                self.sock.sendto(struct.pack(">II", 2, txid) + body, addr)

    def close(self):
        self.stop = True; self.join(1); self.sock.close()


# --- packet format and parsing
pkt = SC.scrape_packet(7, 9, [bytes([i]) * 20 for i in range(70)])
assert len(pkt) == 16 + 70 * 20 == 1416, "70 hashes fit in one UDP datagram under 1500 bytes"
assert struct.unpack(">QII", pkt[:16]) == (7, 2, 9)
reply = struct.pack(">II", 2, 9) + struct.pack(">III", 5, 1, 2) + struct.pack(">III", 0, 0, 0)
assert SC.parse_scrape(reply, 2) == [(5, 1, 2), (0, 0, 0)]
assert SC.parse_scrape(reply, 5) == [(5, 1, 2), (0, 0, 0)], "a short answer gives fewer"
assert SC.parse_scrape(reply[:10], 3) == []
assert SC.udp_trackers(["udp://a:1/announce", "http://b/announce", "UDP://c:2", "udp://bad:3"],
                       {"udp://bad:3": {"scrape_ok": 2, "scrape_fail": 98}, "udp://a:1/announce": {"scrape_ok": 1, "scrape_fail": 9}}) \
    == ["udp://a:1/announce", "UDP://c:2"], "only UDP; one that fails ≥ 80 % of ≥ 50 scrapes is left out"
print("packet format, parsing, usable trackers: OK")

# --- a round against several trackers: max per hash, trackers counted, errors and silence tolerated
H = lambda i: ("%040x" % (0xabc000 + i))
swarm1 = {bytes.fromhex(H(1)): (10, 3, 4), bytes.fromhex(H(2)): (0, 0, 0)}
swarm2 = {bytes.fromhex(H(1)): (25, 0, 1), bytes.fromhex(H(3)): (0, 0, 7)}
t1, t2, t3, t4 = FakeTracker(swarm1), FakeTracker(swarm2), FakeTracker({}, "silent"), FakeTracker({}, "error")
st = Store(tempfile.mkdtemp())
bs = SC.BatchScraper(st, lambda: [t1.url, t2.url, t3.url, t4.url], pps=100, timeout=0.5)
bs._sync()
t0 = time.time()
res = bs.scrape([H(1), H(2), H(3)])
assert time.time() - t0 < 3, "trackers are asked in parallel: a silent one costs one timeout, not one each"
assert res[H(1)] == (25, 4, 2) and res[H(2)] == (0, 0, 2) and res[H(3)] == (0, 7, 2), res
tr = {t.url: t for t in bs.trackers.values()}
assert tr[t3.url].cid is None and tr[t3.url].err == 1, "silent tracker: no connection id"
assert tr[t4.url].err == 1 and "go away" in tr[t4.url].last_error
assert t1.connects == 1 and t1.scrapes == 1
bs.scrape([H(1)]); assert t1.connects == 1 and t1.scrapes == 2, "the connection id is reused within a minute"
for t in bs.trackers.values():
    t.cid_at -= 120; t.next_at = 0
bs.scrape([H(1)]); assert t1.connects == 2, "renewed after a minute"
for _ in range(3):
    for t in bs.trackers.values(): t.next_at = 0
    bs.scrape([H(1)])
assert tr[t3.url].rest_until > time.time(), "3 failed rounds in a row: the tracker rests"
r3 = tr[t3.url]
assert r3 not in bs._ready(time.time())
print("parallel round, max across trackers, connection ids, errors, rest: OK")

# --- 5.2: rests grow while a tracker keeps failing (10 min, 1 h, 6 h); one answer resets them; answering ones -> magnets
x = SC.Tracker("udp://x.example:1/announce")
steps = []
for _ in range(4):
    for _ in range(SC.FAIL_REST):
        x.failed(1000.0, "timeout")
    steps.append(x.rest_until - 1000.0)
assert steps == [600, 3600, 21600, 21600], steps
x.answered(2000.0)
assert x.rests == 0 and x.fails == 0 and x.healthy(2000.0 + 3600) and not x.healthy(2000.0 + SC.HEALTHY_S + 1)
from textutil import _MAGNET_POOL, magnet_trackers
snap = bs.snapshot()
assert snap["answering"] == 2 and set(_MAGNET_POOL["healthy"]) == {t1.url, t2.url}, snap
row = {r["url"]: r for r in snap["trackers"]}
assert row[t1.url]["answering"] and not row[t3.url]["answering"] and row[t3.url]["rest_until"] > 0 and row[t1.url]["since"] > 0
mt = magnet_trackers({"hd": None, "trackers": ["udp://own.example:1/announce"]})
assert mt[:2] == _MAGNET_POOL["healthy"][:2] and mt[-1] == "udp://own.example:1/announce" and len(mt) <= 8
print("escalating rests, answering trackers in magnets: OK")

# --- 5.2: the admin panel's "Test" (one scrape, UDP)
r = SC.test_tracker(t2.url, H(1), timeout=1.0)
assert r["ok"] and r["seeders"] == 25 and r["leechers"] == 1 and r["ms"] >= 0 and r["error"] is None, r
r = SC.test_tracker(t3.url, H(1), timeout=0.5)
assert not r["ok"] and "no answer" in r["error"], r
r = SC.test_tracker(t4.url, H(1), timeout=0.5)
assert not r["ok"] and "go away" in r["error"], r
assert not SC.test_tracker("ftp://x.example/announce", H(1))["ok"]
print("tracker test (ok, silent, error, bad scheme): OK")

# --- packets per second per tracker
bs2 = SC.BatchScraper(st, lambda: [t1.url], pps=2, timeout=0.5); bs2._sync()
n0 = t1.scrapes
bs2.scrape([H(1)]); bs2.scrape([H(1)])
assert t1.scrapes == n0 + 1, "a second packet within 1/pps s is not sent"
next(iter(bs2.trackers.values())).next_at = 0; bs2.scrape([H(1)]); assert t1.scrapes == n0 + 2
big = [H(100 + i) for i in range(150)]
next(iter(bs2.trackers.values())).next_at = 0; bs2.scrape(big)
assert t1.sizes[-1] == (16 + 70 * 20, 70), "never more than 70 per packet"
print("rate limit per tracker and batch size: OK")

# --- 5.5: a tracker that refuses big scrapes gets smaller packets (not a failure); it grows back slowly, never past what it refused
from pyengine.trackers import BATCH_GROW, BATCH_MIN, BatchSize
z = BatchSize()
assert (z.n, z.cap) == (70, 70) and z.refused(70) and (z.n, z.cap) == (35, 69)
assert z.refused(35) and (z.n, z.cap) == (17, 34)
for _ in range(BATCH_GROW):
    z.answered(17)
assert z.n == 21, z.n
z.answered(21); z.answered(5); assert z.good == 1, "a short scrape says nothing about the size"
for _ in range(BATCH_GROW * 10):
    z.answered(z.n)
assert z.n == 34, "grows back up to the size it refused − 1"
assert not BatchSize().refused(BATCH_MIN), "an error to a small scrape is a real failure"
tL = FakeTracker({bytes.fromhex(H(1)): (9, 0, 1)}, limit=20)
bsL = SC.BatchScraper(st, lambda: [tL.url], pps=100, timeout=0.5); bsL._sync()
xL = next(iter(bsL.trackers.values()))
many = [H(1)] + [H(300 + i) for i in range(69)]
assert bsL.scrape(many) == {} and xL.size.n == 35 and xL.fails == 0 and xL.err == 1 and "35 hashes" in xL.last_error
xL.next_at = 0; assert bsL.scrape(many) == {} and xL.size.n == 17
xL.next_at = 0; res = bsL.scrape(many)
assert tL.sizes[-1][1] == 17 and res[H(1)] == (9, 1, 1) and len(res) == 17 and xL.ok == 1 and xL.rest_until == 0, (tL.sizes, res)
assert st.counters["batch_scrape_shrunk"] == 2 and bsL.snapshot()["trackers"][0]["batch"] == 17
tL.close()
print("per-tracker packet size after \"too many torrents\": OK")

# --- use A: pending hashes found by a tracker jump to the prio queue; the rest stay
stA = Store(tempfile.mkdtemp()); stA.queue_max = 10000; stA.sched = "fixed"
for i in range(1, 6):
    stA.add_hash(H(i), "get_peers" if i % 2 else "bep51")
swA = {bytes.fromhex(H(1)): (3, 0, 0), bytes.fromhex(H(4)): (0, 0, 2)}
tA = FakeTracker(swA)
bsA = SC.BatchScraper(stA, lambda: [tA.url], pps=100, timeout=0.5); bsA._sync()
cand = stA.prescrape_candidates(35)
assert sorted(cand) == sorted(H(i) for i in range(1, 6)) and stA.prescrape_candidates(35) == [], "each hash is asked once"
for ih in cand: stA.hashes[ih]["ps"] = 0                    # (undo, so round() picks them)
assert bsA.round() == 5
assert stA.counters["prescrape_asked"] == 5 and stA.counters["prescrape_hits"] == 2
assert H(1) in stA._inq["prio"] and H(4) in stA._inq["prio"] and H(2) not in stA._inq["prio"]
assert stA.hashes[H(1)]["ps"] == 2 and stA.hashes[H(2)]["ps"] == 1
order = [stA.next_pending() for _ in range(5)]
assert set(order[:2]) == {H(1), H(4)}, ("promoted ones are probed first (fixed order: peer, prio, …)", order)
assert stA.counters["probes_prescraped"] == 2
stA.save_torrent(H(1), {"name": "found", "size": 1, "files": [("a.mkv", 1)]})
assert stA.counters["metadata_ok_prescraped"] == 1
print("use A, pre-scrape of the pending queue (promotion to prio, counters): OK")

# --- use B: light scan of dead / quiet / claimed-unanswered torrents (tracker figures only)
stB = Store(tempfile.mkdtemp())
now = time.time()
old = now - 2 * 86400
def mkt(i, s, p, cs, misses):
    ih = H(500 + i)
    stB.save_torrent(ih, {"name": f"t{i}", "size": 1, "files": [("a.mkv", 1)]})
    for k in range(misses or 1):
        stB.update_health(ih, s, p, "scrape", 1, at=old - 3600 * (misses - k),
                          detail={"at": int(old), "tr": [], "cs": cs, "cp": 0, "ci": cs, "dht": 0, "md": 0})
    return ih
claimed2 = mkt(1, 40, 9, 0, 2)          # trackers claim, nobody answered twice: light-scanned
claimed1 = mkt(2, 40, 9, 0, 1)          # only once: still scanned with connection normally
alive = mkt(3, 5, 1, 3, 1)              # alive: never light-scanned
quiet = mkt(4, 0, 0, 0, 1)              # 0/0: light-scanned
recent = mkt(5, 0, 0, 0, 1)
d = stB.doc(recent); stB.cols.c["health_at"][d] = int(now - 600)       # asked 10 min ago: not yet
lc = stB.light_candidates(70, now)
assert sorted(lc) == sorted([claimed2, quiet]), lc
hh_before = len(unpack_hh(stB.torrents[quiet]["hh"]))
ck_before = stB.torrents[quiet]["checked_at"]
swB = {bytes.fromhex(quiet): (12, 0, 3), bytes.fromhex(claimed2): (0, 0, 0)}
tB = FakeTracker(swB)
bsB = SC.BatchScraper(stB, lambda: [tB.url], pps=100, timeout=0.5); bsB._sync()
stB._light_cur = 0
assert bsB.round() == 2
rq, rc = stB.torrents[quiet], stB.torrents[claimed2]
assert rq["seeders"] == 12 and rq["peers"] == 3 and rq["health_at"] >= int(now) - 1, rq
assert rq["checked_at"] == ck_before, "checked_at untouched: the connection scan is not postponed"
assert len(unpack_hh(rq["hh"])) == hh_before, "no history entry per batch"
assert rq["cseeds"] == 0 and rq["miss"] == 0, "claims went 0 -> swarm: miss reset, so it is scanned soon"
assert rc["seeders"] == 0 and rc["peers"] == 0 and rc["miss"] == 2
assert stB.counters["light_scans"] == 2 and stB.counters["batch_scrapes"] == 1
assert stB.light_candidates(70, now + 60) == [], "nothing again within 6 h"
# replay from the WAL after a crash
stB.wal.flush() if hasattr(stB.wal, "flush") else None
stC = Store(stB.dir)
assert stC.torrents[quiet]["seeders"] == 12 and stC.torrents[quiet]["miss"] == 0, "light results are journaled"
print("use B, light scan (claims only, no history, checked_at kept, WAL replay): OK")

# --- the thread itself: off with pps 0; runs rounds and publishes its state
live = {}
z = SC.BatchScraper(stB, lambda: [tB.url], pps=0, live=live); z.start(); z.join(1)
assert not z.is_alive() and live == {}
stD = Store(tempfile.mkdtemp()); stD.queue_max = 1000
for i in range(10): stD.add_hash(H(900 + i), "get_peers")
th = SC.BatchScraper(stD, lambda: [tB.url], pps=20, live=live, timeout=0.5); th.start()
for _ in range(50):
    if stD.counters["prescrape_asked"] >= 10: break
    time.sleep(0.05)
th.stop(); th.join(2)
assert stD.counters["prescrape_asked"] == 10 and live["batch_scrape"]["rounds"] >= 1 and not th.is_alive()
assert live["batch_scrape"]["trackers"][0]["ok"] >= 1
print("thread: off at 0 pps, rounds, live state: OK")

for t in (t1, t2, t3, t4, tA, tB):
    t.close()
print("ALL OK (scraper)")
