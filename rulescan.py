"""
What the hide rules hide, worked out little by little (5.12).

Every rule (hiderules.py) keeps two things: the sorted document ids it matches and `left`, how far its pass over the
torrents indexed BEFORE it has gone. The pass goes from the newest to the oldest: documents >= left are checked, those
below are not yet. So:
  · a new torrent is checked against every rule when it is indexed (Store.save_torrent -> on_new), paused ones included;
  · a new rule starts with left = number of documents, and a background thread takes it to 0 in small steps, at most `rate`
    torrents per second (setting rules_scan_rate), slower while the Store is busy;
  · pausing or enabling a rule only changes which matches count: no pass. A rule paused half way stops, and goes on from
    there when it is enabled again.
Before 5.12 every change read the file lists of the whole catalogue again (or of every match of every word rule) at full
speed, with the panel waiting for the answer.

What a pass reads: a whole-word rule only the documents the search index has for its words; a rule on names only, the names
(names.dat); the rest, meta.log. ONE rule at a time (5.13), in the order they were added or enabled; the others wait their turn.

Saved in DATA/hidden.bin with each checkpoint and when a rule ends its pass (JSON header + document ids, 4 bytes per match),
so a restart goes on where it was and a power cut does not repeat a pass that had ended. (<= 5.11: hidden.json, read once.)
Document ids change with a compaction: compact.py writes them translated.
"""
import hashlib
import json
import logging
import os
import struct
import threading
import time

import numpy as np

from colstore import F_DELETED
from hiderules import Matcher, evaluate
from jsonio import load_json
from memstat import drop_cache
from textutil import _LETTERS

log = logging.getLogger("rules")

FILE, OLD_FILE = "hidden.bin", "hidden.json"
MAGIC = b"DHTHIDE1"
_LEN = struct.Struct("<I")
SCAN_RATE = 1000                 # torrents checked per second (setting rules_scan_rate)
BURST = 2000                     # the first torrents after a change go without pauses: a rule on few torrents ends at once
WORK_REST = 1.5                  # seconds of rest per second of work, at least (never more than 40 % of one core)
MIN_FACTOR = 0.5                 # the slowest the busy Store makes the pass (it must end in a realistic time)
START_NOW = 3000                 # at the start: a pass this short is done before the web answers
INDEX_TAIL = 5000                # documents the search index may be behind for a word rule to use it
PREVIEW_S = 1.5                  # longest preview
_NONE = np.zeros(0, np.uint32)


def _sig(rule):
    return hashlib.sha1(json.dumps([rule["term"], rule["scope"], rule["mode"]]).encode()).hexdigest()


def _old_sig(matchers):
    """Signature hidden.json (<= 5.11) carried: of all the active rules together."""
    rules = sorted((m.id, m.scope, m.mode, m.needle or (m.rx.pattern if m.rx else "")) for m in matchers)
    return hashlib.sha1(json.dumps(rules).encode()).hexdigest()


class _Rule:
    __slots__ = ("id", "sig", "matcher", "enabled", "docs", "left", "total", "cands", "turn")

    def __init__(self, rule, left, matcher=None):
        self.id, self.sig, self.enabled = rule["id"], _sig(rule), bool(rule.get("enabled", True))
        self.matcher = matcher or Matcher(rule)
        self.turn = 0                            # the lowest unfinished one goes first
        self.docs = _NONE                        # matches, sorted (replaced, never changed in place)
        self.restart(left)

    def restart(self, left):
        self.left = self.total = left            # documents below `left` are not checked yet; `total` = where it started
        self.cands = None                        # documents that can match (word rules), False = any; None = not known yet

    def remaining(self):
        return int(np.searchsorted(self.cands, self.left)) if isinstance(self.cands, np.ndarray) else self.left


class HiddenRules:
    """store.hidden: the torrents the enabled rules hide (`ih in hidden`, len, iteration, get) and the background pass."""

    def __init__(self, store):
        self.st = store
        self.rules = []                          # _Rule, paused ones included
        self.ver = 0                             # changes with anything that changes what is hidden
        self._docs = (-1, _NONE)
        self.rate = SCAN_RATE
        self.load = None                         # callable -> 1.0 (idle) … 0: how busy the Store is (app: dispatch brake)
        self.speed = 0.0                         # torrents checked per second lately
        self.checked = 0                         # torrents checked by passes since the start
        self._credit = 0
        self._turns = 0
        self._cond = threading.Condition()
        self._step_lock = threading.Lock()
        self._save_lock = threading.Lock()       # the checkpoint and the end of a pass write the same file
        self._stop = False
        self._thread = None
        self._ready = False                      # open() done: before that there is nothing valid to save

    # ------------------------------------------------------------ what is hidden
    def docs(self, rule=None):
        """Sorted document ids hidden by one enabled rule, or by any."""
        if rule is not None:
            with self.st.lock:
                return next((self._live(r.docs) for r in self.rules if r.id == rule and r.enabled), _NONE)
        ver, arr = self._docs
        if ver != self.ver:
            with self.st.lock:
                ver = self.ver
                parts = [r.docs for r in self.rules if r.enabled and len(r.docs)]
                arr = self._live(np.unique(np.concatenate(parts))).astype(np.int64) if parts else np.zeros(0, np.int64)
                self._docs = (ver, arr)
        return arr

    def _live(self, docs):                       # (with the Store's lock when `docs` may include the torrent being added)
        return docs[(self.st.cols.c["flags"][docs] & F_DELETED) == 0] if len(docs) else docs

    def __contains__(self, ih):
        d = self.st.doc(ih)
        return d >= 0 and _has(self.docs(), d)

    def get(self, ih, default=()):
        """The enabled rules that hide a torrent."""
        d = self.st.doc(ih)
        return tuple(r.id for r in self.rules if r.enabled and _has(r.docs, d)) if d >= 0 else default

    def __len__(self):
        return len(self.docs())

    def __iter__(self):
        return iter([self.st.cols.ih_hex(d) for d in self.docs().tolist()])

    # ------------------------------------------------------------ changes
    def sync(self):
        """The rules changed (added, paused, enabled, deleted): applied at once to what is known; the thread does the rest."""
        with self.st.lock:
            old, n, new = {r.id: r for r in self.rules}, self.st.cols.n, []
            for rule in self.st.rules.list():
                r, on = old.get(rule["id"]), bool(rule.get("enabled", True))
                if r is None or r.sig != _sig(rule):
                    r = _Rule(rule, n)
                elif on and not r.enabled and r.matcher.slow:      # a regex given up as too slow gets another try
                    r.matcher = Matcher(rule)
                    r.restart(n)
                if on and (rule["id"] not in old or not r.enabled):
                    self._turns += 1
                    r.turn = self._turns                           # after those already waiting
                r.enabled = on
                new.append(r)
            self.rules = new
            self._changed()
        with self._cond:
            self._credit = BURST
            self._cond.notify_all()

    def _changed(self, new=False):
        self.ver += 1
        self.st._invalidate(new)

    def on_new(self, d, name, paths):
        """A torrent about to be stored as document d (the Store holds its lock): hidden before any reader can see it. docs()
        waits for the lock, so whoever sees the document sees it hidden."""
        hits = evaluate([r.matcher for r in self.rules], name, paths)
        if hits:
            for r in self.rules:
                if r.id in hits:
                    r.docs = np.append(r.docs, np.uint32(d))       # the newest document: still sorted
            self._changed(new=True)

    # ------------------------------------------------------------ the pass over the torrents already indexed
    def _candidates(self, m, left):
        """Documents below `left` that CAN match a word rule, from the search index. False = any can."""
        toks = [t for t in m.tokens if t not in _LETTERS] if m.mode == "word" else []      # single letters are not indexed
        upto = self.st.index.indexed_upto()
        if not toks or left - upto > INDEX_TAIL:
            return False
        parts = [np.arange(min(upto, left), left, dtype=np.uint32)]                          # not indexed yet: check them
        for field in (b"n",) * (m.scope != "files") + (b"f",) * (m.scope != "name"):
            acc = None
            for t in toks:
                p = self.st.index.postings(field + t.encode())
                acc = p if acc is None else np.intersect1d(acc, p, assume_unique=True)
                if not len(acc):
                    break
            parts.append(acc)
        c = np.unique(np.concatenate(parts)).astype(np.uint32)
        return c[:np.searchsorted(c, left)]

    def _pick(self, r, limit):
        """(documents to read, new left): the newest `limit` a rule has to check."""
        if r.cands is None:
            r.cands = self._candidates(r.matcher, r.left)
        if r.cands is False:
            lo = max(r.left - limit, 0)
            return self._live(np.arange(lo, r.left, dtype=np.int64)), lo
        c = r.cands[:np.searchsorted(r.cands, r.left)][-limit:]
        return self._live(c.astype(np.int64)), int(c[0]) if len(c) == limit else 0

    def _read(self, docs, names_only):
        """(doc, name, file paths) of a few documents."""
        st = self.st
        todo = docs.tolist()
        if names_only or not todo:
            for d in todo:
                yield d, st.name_of(d), ()
            return
        offs = [int(x) for x in st.cols.c["on"][docs]]
        if offs[-1] - offs[0] < len(offs) * 16384:         # close together: one read forward, else one read each
            i = 0
            for off, rec in st.meta.iterate(start=offs[0], chunk=256 << 10):
                if off == offs[i]:
                    yield todo[i], *_text(st, todo[i], rec)
                    i += 1
                if i == len(offs) or off >= offs[-1]:
                    break
            drop_cache(st.meta.fd, offs[0], offs[-1] - offs[0])     # a bulk pass must not push out the pages in use
            todo, offs = todo[i:], offs[i:]
        for d, off in zip(todo, offs):
            try:
                rec = st.meta.read(off)
            except Exception:                                   # a damaged record: its name is still known
                rec = {}
            yield d, *_text(st, d, rec)

    def _waiting(self):
        """The enabled rules with torrents left to check, the one being worked on first (a regex given up as too slow has
        nothing to do until it is enabled again)."""
        return sorted((r for r in list(self.rules) if r.enabled and r.left > 0 and not r.matcher.slow), key=lambda r: r.turn)

    def _step(self, limit):
        """Checks the next `limit` documents of the first rule waiting. Returns how many were read, or None when nothing is
        left."""
        with self._step_lock:
            wait = self._waiting()
            if not wait:
                return None
            r = wait[0]
            m, left = r.matcher, r.left
            docs, lo = self._pick(r, limit)
            found = [d for d, name, paths in self._read(docs, m.scope == "name") if evaluate([m], name, paths)]
            with self.st.lock:
                if r.left == left:                          # else: started again meanwhile
                    if found:
                        r.docs = np.union1d(r.docs, np.array(found, np.uint32))
                        self._changed()
                    r.left = lo
                    if not lo:
                        r.cands = None
                        log.info("hide rule %s: every torrent checked, %d match", r.id, len(r.docs))
            self.checked += len(docs)
            if not r.left:
                self._save_ended()
            return len(docs)

    def _save_ended(self):
        """A rule ended its pass: saved now, the next checkpoint may be a day away."""
        with self.st.lock:
            n = self.st.cols.n
        try:
            self.st.meta.sync()                             # hidden.bin is only valid with its n documents on disk
            self.save(n)
        except OSError as e:
            log.warning("hide rules: %s could not be saved (%s): left for the next checkpoint", FILE, e)

    def run_now(self):
        """The whole pass at once, without pauses (a short one at the start; tests)."""
        while self._step(500) is not None:
            pass
        with self._cond:
            self._cond.notify_all()

    def pending(self):
        """Torrents still to check, all the rules waiting together."""
        return sum(r.remaining() for r in self._waiting())

    def settle(self, timeout):
        """Waits a moment for the pass: a rule on few torrents is done by then."""
        with self._cond:
            return self._cond.wait_for(lambda: not self._waiting(), timeout)

    def start(self):
        if self.pending() <= START_NOW:
            self.run_now()
        else:
            log.info("hide rules: %d torrents to check in the background", self.pending())
        self._thread = threading.Thread(target=self._loop, name="hide-rules", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop = True
        with self._cond:
            self._cond.notify_all()
        if self._thread:
            self._thread.join(timeout=30)

    def _allowed(self):
        """Torrents per second now: the setting, less while the Store is busy."""
        try:
            f = float(self.load()) if self.load else 1.0
        except Exception:
            f = 1.0
        return max(self.rate * min(max(f, MIN_FACTOR), 1.0), 1.0)

    def _loop(self):
        while not self._stop:
            t0, allowed = time.monotonic(), self._allowed()
            try:
                n = self._step(int(min(max(allowed / 5, 20), 500)))
            except Exception:
                log.exception("hide rules: the pass failed, trying again in a minute")
                n, allowed = 1, 1 / 60
                self._credit = 0
            with self._cond:
                if n is None:
                    self.speed = 0.0
                    self._cond.notify_all()
                    self._cond.wait_for(lambda: self._stop or bool(self._waiting()))
                    continue
                if self._credit > 0:
                    self._credit -= max(n, 1)
                    continue
                work = time.monotonic() - t0
                pause = max(n / allowed - work, work * WORK_REST)
                self._cond.wait_for(lambda: self._stop or self._credit > 0, pause)
            now = n / max(time.monotonic() - t0, 1e-6)
            if n:
                self.speed = now if not self.speed else self.speed * 0.9 + now * 0.1

    # ------------------------------------------------------------ admin panel
    def status(self):
        """{rule id: {count, matches, progress, state: done | running | waiting | paused, slow}} and the whole pass: torrents
        left, their time."""
        rules, wait = {}, self._waiting()
        with self.st.lock:
            rs = [(r, len(self._live(r.docs))) for r in self.rules]
        for r, m in rs:
            rules[r.id] = {"count": m if r.enabled else 0, "matches": m,
                           "progress": round(1 - r.left / r.total, 4) if r.total and r.left else 1.0,
                           "state": "paused" if not r.enabled else "done" if r not in wait else "running" if r is wait[0] else "waiting",
                           "slow": r.matcher.slow}
        left = self.pending()
        return rules, {"pending": left, "eta_s": int(left / (self.speed or self._allowed())), "rate": self.rate}

    def preview(self, matcher, limit=20):
        """What a rule would hide, without saving it: the newest torrents that fit in PREVIEW_S. {count, scanned, total,
        estimate (of the whole catalogue), sample…}."""
        r = _Rule({"id": matcher.id, "term": "", "scope": matcher.scope, "mode": matcher.mode}, self.st.cols.n, matcher)
        hits, scanned, total = [], 0, None
        end = time.monotonic() + PREVIEW_S
        while r.left > 0 and time.monotonic() < end:
            t0 = time.monotonic()
            docs, lo = self._pick(r, 200)
            if total is None:
                total = r.remaining() if r.cands is not False else self.st.live_count
            for d, name, paths in self._read(docs, matcher.scope == "name"):
                if evaluate([matcher], name, paths):
                    hits.append(d)
            r.left = lo
            scanned += len(docs)
            time.sleep(min(time.monotonic() - t0, 0.05))         # half the time for the crawler and the web
        partial = r.left > 0
        hid, seeds = self.docs(), self.st.cols.c["cseeds"]
        top = sorted(hits, key=lambda d: (-int(seeds[d]), d))[:limit]
        return {"count": len(hits), "already_hidden": sum(1 for d in hits if _has(hid, d)), "scanned": scanned,
                "total": total or 0, "partial": partial,
                "estimate": int(len(hits) * max(total / max(scanned, 1), 1)) if partial else len(hits),
                "sample": [{"ih": self.st.cols.ih_hex(d), "name": self.st.name_of(d), "seeders": int(seeds[d])} for d in top]}

    # ------------------------------------------------------------ disk
    def save(self, n, path=None, live=None):
        """hidden.bin, valid for the first n documents (later ones are checked again when it is loaded). live: the documents a
        compaction keeps (sorted); ids are written as their new numbers."""
        if self._ready:
            with self._save_lock:
                self._save(n, path, live)

    def _save(self, n, path, live):
        with self.st.lock:
            rules = [(r.id, r.sig, r.docs, r.left, r.total) for r in self.rules]
        dst = path or os.path.join(self.st.dir, FILE)
        if not rules and path is None:
            for f in (FILE, OLD_FILE):
                _remove(os.path.join(self.st.dir, f))
            return
        if live is not None:
            new = lambda x: int(np.searchsorted(live, x))
            rules = [(i, s, np.searchsorted(live, d[np.isin(d, live)]).astype(np.uint32), new(left), new(total))
                     for i, s, d, left, total in rules]
        last = int(live[n - 1]) if live is not None and n else n - 1
        rules = [(i, s, d[:np.searchsorted(d, n)], left, total) for i, s, d, left, total in rules]
        head = json.dumps({"n": n, "last": self.st.cols.ih_hex(last) if n else "",
                           "rules": [{"id": i, "sig": s, "count": len(d), "left": min(left, n), "total": min(total, n)}
                                     for i, s, d, left, total in rules]}).encode()
        with open(dst + ".tmp", "wb") as f:
            f.write(MAGIC + _LEN.pack(len(head)) + head)
            for _, _, d, _, _ in rules:
                f.write(d.astype("<u4").tobytes())
            f.flush()
            os.fsync(f.fileno())
        os.replace(dst + ".tmp", dst)
        if path is None:
            _remove(os.path.join(self.st.dir, OLD_FILE))

    def open(self):
        """At the start: the rules, what was saved of them, and the torrents indexed after the last save (checked now)."""
        self.sync()
        self._ready = True
        if not self.rules:
            return
        st = self.st
        n = self._load()
        if n is None:
            n = self._load_old()
        if n is None:                                            # nothing usable: every rule starts over
            return
        tail = self._live(np.arange(n, st.cols.n, dtype=np.int64))
        for s in range(0, len(tail), 2000):
            for d, name, paths in self._read(tail[s:s + 2000], False):
                self.on_new(d, name, paths)
        self.checked += len(tail)
        for r in self.rules:
            if r.left < r.total:                                 # half way at the stop: goes on before the others
                r.turn = 0
        self._changed()

    def _load(self):
        try:
            with open(os.path.join(self.st.dir, FILE), "rb") as f:
                b = f.read()
            if b[:8] != MAGIC:
                return None
            o = 12 + _LEN.unpack_from(b, 8)[0]
            h = json.loads(b[12:o])
            n = int(h["n"])
            if not 0 <= n <= self.st.cols.n or (n and self.st.cols.ih_hex(n - 1) != h["last"]):
                return None                                      # other data (documents renumbered)
            ours = {(r.id, r.sig): r for r in self.rules}
            found = []
            for x in h["rules"]:
                d = np.frombuffer(b, "<u4", int(x["count"]), o).astype(np.uint32)
                o += 4 * len(d)
                r = ours.get((x["id"], x["sig"]))
                if r is not None and (not len(d) or int(d[-1]) < n):
                    found.append((r, d, int(x["left"]), int(x["total"])))
        except (OSError, ValueError, KeyError, TypeError, struct.error):
            return None
        for r, d, left, total in found:
            r.docs, r.left, r.total = d, left, total
        for r in self.rules:                                     # added after the save: the tail is checked for every rule
            r.left, r.total = min(r.left, n), min(r.total, n)
        return n

    def _load_old(self):
        """hidden.json (<= 5.11): complete for the rules that were active, if they are still the same ones; else its matches
        stay hidden while the pass runs again."""
        h = load_json(os.path.join(self.st.dir, OLD_FILE), None)
        if not isinstance(h, dict):
            return None
        n = int(h.get("n", -1))
        whole = 0 <= n <= self.st.cols.n and h.get("sig") == _old_sig([r.matcher for r in self.rules if r.enabled])
        if not whole:
            n = self.st.cols.n
        got = {}
        for ih, rids in (h.get("hidden") or {}).items():
            d = self.st.doc(ih)
            if 0 <= d < n:
                for rid in rids:
                    got.setdefault(rid, []).append(d)
        for r in self.rules:
            r.docs = np.array(sorted(got.get(r.id, ())), np.uint32)
            r.left = r.total = 0 if whole and r.enabled else n
        return n


def _has(arr, d):
    i = int(np.searchsorted(arr, d))
    return i < len(arr) and int(arr[i]) == d


def _text(st, d, rec):
    r = rec.get("r") or {}
    return r.get("name") or st.name_of(d), [x[0] for x in r.get("files") or []]


def _remove(p):
    try:
        os.remove(p)
    except OSError:
        pass
