"""
Admin panel API (/api/admin/*).

Access: password checked ON THE SERVER (--admin-password or the TS_ADMIN_PASSWORD variable; "admin" by default)
-> signed session cookie (HttpOnly, SameSite=Strict, 12 h). The signing key is generated once in data/admin_secret.key.
Changing the password invalidates open sessions. 5 failed attempts per IP every 5 min; after that, 429.
Requests that change anything require JSON (a form on another site cannot send it without a CORS preflight).
"""
import hashlib
import hmac
import ipaddress
import logging
import os
import threading
import time
from collections import deque
from datetime import timedelta

import numpy as np
from flask import Blueprint, jsonify, request, session

from hiderules import Matcher, check
from peers import parse_ip_specs
import settings as SET
from records import health_state
from store import RecView
from textutil import magnet_of

log = logging.getLogger("admin")
bp = Blueprint("admin", __name__, url_prefix="/api/admin")
_CFG = {"store": None, "pwd": "admin", "pwd_tag": ""}
_FAILS = {}
_FAILS_LOCK = threading.Lock()
MAX_FAILS, FAIL_WINDOW = 5, 300


def init(app, get_store, password, data_dir, get_crawler=None, get_ai=None, get_settings=None, get_advisor=None):
    """Registers the blueprint. get_store / get_crawler / get_ai / get_settings: callables returning the Store, the
    crawler, the AI moderator and the settings manager (settings.Manager). A password changed in the panel
    (data/admin_password.hash) wins over `password` (--admin-password / TS_ADMIN_PASSWORD)."""
    key_path = os.path.join(data_dir, "admin_secret.key")
    try:
        with open(key_path, "rb") as f:
            key = f.read()
        if len(key) < 32:
            raise FileNotFoundError
    except FileNotFoundError:
        key = os.urandom(48)
        fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(key)
    app.secret_key = key
    app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Strict",
                      SESSION_COOKIE_NAME="ts_admin", PERMANENT_SESSION_LIFETIME=timedelta(hours=12))
    _CFG["get_store"] = get_store
    _CFG["get_crawler"] = get_crawler or (lambda: None)
    _CFG["get_ai"] = get_ai or (lambda: None)
    _CFG["get_settings"] = get_settings or (lambda: None)
    _CFG["get_advisor"] = get_advisor or (lambda: None)
    _CFG["dir"], _CFG["key"] = data_dir, key
    _CFG["pwd"] = password
    _set_password_state(SET.read_password_hash(data_dir))
    app.register_blueprint(bp)


def _set_password_state(phash):
    """phash = hash saved from the panel (or None: the unit's password). The tag rides in the (signed, not encrypted)
    session cookie, so it is derived with a slow KDF salted by the server secret: it can't be brute-forced back to the
    password. A new password = a new tag = every other session ends."""
    _CFG["phash"] = phash
    secret = phash if phash else _CFG["pwd"]
    _CFG["pwd_tag"] = hashlib.pbkdf2_hmac("sha256", secret.encode(), b"ts-admin:" + _CFG["key"], 200_000).hex()[:16]


def default_password():
    return _CFG.get("pwd") == "admin" and not _CFG.get("phash")


def _password_ok(pwd):
    if _CFG.get("phash"):
        return SET.check_hash(_CFG["phash"], pwd)
    return hmac.compare_digest(pwd.encode(), _CFG["pwd"].encode())


def is_admin():
    return session.get("admin") is True and session.get("tag") == _CFG["pwd_tag"]


def _store():
    return _CFG["get_store"]()


@bp.before_request
def _guard():
    if request.endpoint in ("admin.login", "admin.me"):
        return None
    if not is_admin():
        return jsonify({"error": "unauthorized"}), 401
    if request.method in ("POST", "PATCH", "DELETE") and not request.is_json:
        return jsonify({"error": "JSON expected"}), 415
    return None


# ------------------------------------------------------------------ session
@bp.post("/login")
def login():
    ip = request.remote_addr or "?"
    now = time.time()
    with _FAILS_LOCK:
        if len(_FAILS) > 5000:                              # one entry per IP that ever failed: forget the stale ones
            for k in [k for k, v in _FAILS.items() if not v or v[-1] < now - FAIL_WINDOW]:
                del _FAILS[k]
        dq = _FAILS.setdefault(ip, deque())
        while dq and dq[0] < now - FAIL_WINDOW:
            dq.popleft()
        if len(dq) >= MAX_FAILS:
            return jsonify({"error": f"Too many attempts. Wait {int(dq[0] + FAIL_WINDOW - now) // 60 + 1} min."}), 429
    if not request.is_json:
        return jsonify({"error": "JSON expected"}), 415
    pwd = str((request.get_json(silent=True) or {}).get("password", ""))
    if not _password_ok(pwd):
        with _FAILS_LOCK:
            _FAILS[ip].append(now)
        time.sleep(0.4)                                     # slows down brute force
        return jsonify({"error": "Wrong password"}), 403
    with _FAILS_LOCK:
        _FAILS.pop(ip, None)
    session.clear()
    session.permanent = True
    session["admin"] = True
    session["tag"] = _CFG["pwd_tag"]
    return jsonify({"ok": True})


@bp.post("/logout")
def logout():
    session.clear()
    return jsonify({"ok": True})


@bp.get("/me")
def me():
    return jsonify({"admin": is_admin()})


# ------------------------------------------------------------------ status
@bp.get("/status")
def status():
    st = _store()
    return jsonify({"hidden": len(st.hidden), "torrents": len(st.torrents), "rules": len(st.rules.list()),
                    "rules_pass": st.hidden.status()[1], "peers": st.peers.summary(), "forced_pending": st.forced_pending(),
                    "default_password": default_password()})


def _tracker_report():
    cr = _CFG["get_crawler"]()
    fn = getattr(cr, "tracker_report", None)
    try:
        return fn() if fn else []
    except Exception:
        return []


@bp.get("/trackers")
def trackers_get():
    """Admin -> Trackers: the list in use (setting `trackers`), where it comes from, and how each tracker answers (batch
    scrape and, with probe_trackers, the probes)."""
    import trackers as TR
    mgr, cr = _CFG["get_settings"](), _CFG["get_crawler"]()
    if mgr is not None:
        in_use, src = list(mgr.effective(SET.TRACKERS_KEY) or []), "panel" if SET.TRACKERS_KEY in mgr.values else "unit"
    else:
        in_use, src = list((getattr(cr, "cfg", None) or {}).get("trackers") or []), "unit"
    bs = (getattr(cr, "live", None) or {}).get("batch_scrape") or {}
    rows = TR.report(in_use, _tracker_report(), bs.get("trackers") or [])
    return jsonify({"rows": rows[:TR.TRACKERS_MAX * 2], "in_use": in_use, "source": src, "max": TR.TRACKERS_MAX,
                    "unit_value": mgr.unit.get(SET.TRACKERS_KEY) if mgr is not None else None,
                    "probe_trackers": bool(mgr.effective("probe_trackers")) if mgr is not None else False,
                    "batch_on": bool(bs) and float(bs.get("pps") or 0) > 0, "batch_answering": int(bs.get("answering") or 0)})


@bp.post("/trackers/test")
def trackers_test():
    """One scrape of an indexed torrent (the one trackers claim most seeders for) to this tracker, short timeout."""
    import trackers as TR
    from scraper import test_tracker
    url = str((request.get_json(silent=True) or {}).get("url") or "").strip()
    err = TR.tracker_problem(url)
    if err:
        return jsonify({"error": err}), 400
    return jsonify({"url": url, **test_tracker(url, _test_hash())})


def _test_hash():
    st = _store()
    try:
        n = int(st.cols.n)
        if n:
            return st.cols.ih_hex(int(st.cols.c["seeders"][:n].argmax()))
    except Exception:
        log.debug("no indexed torrent for the tracker test", exc_info=True)
    return os.urandom(20).hex()


# ------------------------------------------------------------ settings, suggestions, forecast (settings.py, advisor.py)
def _mgr():
    m = _CFG["get_settings"]()
    if m is None:
        raise _NoSettings()
    return m


class _NoSettings(Exception):
    pass


@bp.errorhandler(_NoSettings)
def _no_settings(_e):
    return jsonify({"error": "settings are not available (the service is still starting)"}), 503


def _config_payload(mgr, with_report=True):
    import getpass
    from version import __version__
    out = {"settings": mgr.describe(), "groups": list(SET.GROUPS), "pending_restart": mgr.pending_restart(),
           "notes": list(mgr.notes), "systemd": bool(os.environ.get("INVOCATION_ID")), "panel_password": bool(_CFG.get("phash")),
           "info": {"install_dir": os.path.dirname(os.path.abspath(__file__)), "data_dir": os.path.abspath(_CFG["dir"]),
                    "service_user": getpass.getuser(), "version": __version__},
           "autotune_log": SET.read_autotune(_CFG["dir"], 50)[::-1]}
    adv = _CFG["get_advisor"]()
    if with_report and adv is not None:
        try:
            out.update(adv.report())
        except Exception:
            log.exception("advisor report")
            out["advisor_error"] = True
    return out


@bp.get("/config")
def config_get():
    return jsonify(_config_payload(_mgr()))


@bp.post("/config")
def config_set():
    mgr = _mgr()
    changes = (request.get_json(silent=True) or {}).get("changes")
    if not isinstance(changes, dict) or not changes:
        return jsonify({"error": "changes: {setting: value} expected"}), 400
    err = mgr.problem(changes)                   # the validation message as a value (never an exception's text)
    if err:
        return jsonify({"error": err}), 400
    try:
        res = mgr.update(changes, who="admin panel")
    except SET.SettingError:
        return jsonify({"error": "invalid settings"}), 400
    return jsonify({"ok": True, **res, **_config_payload(mgr)})


@bp.post("/config/reset")
def config_reset():
    mgr = _mgr()
    keys = (request.get_json(silent=True) or {}).get("keys")
    if not isinstance(keys, list) or not all(isinstance(k, str) and k in SET.SPEC for k in keys):
        return jsonify({"error": "keys: list of setting names expected"}), 400
    return jsonify({"ok": True, "reset": mgr.reset(keys), **_config_payload(mgr)})


@bp.post("/password")
def password_change():
    """New admin password (hash in data/admin_password.hash). Every OTHER session ends; this one stays signed in."""
    b = request.get_json(silent=True) or {}
    cur, new = str(b.get("current", "")), str(b.get("new", ""))
    if not _password_ok(cur):
        time.sleep(0.4)
        return jsonify({"error": "The current password is wrong"}), 403
    err = SET.password_problem(new)
    if err:
        return jsonify({"error": err}), 400
    try:
        ph = SET.set_password(_CFG["dir"], new)
    except SET.SettingError:
        return jsonify({"error": "invalid password"}), 400
    _set_password_state(ph)
    session["tag"] = _CFG["pwd_tag"]
    log.warning("admin password changed from the panel (other sessions signed out)")
    return jsonify({"ok": True})


@bp.post("/restart")
def restart():
    """Restarts the service (settings that apply on restart): flushes everything and exits with a non-zero code,
    which systemd's Restart=on-failure turns into a restart. Only under systemd: otherwise nobody would start it again."""
    if not os.environ.get("INVOCATION_ID"):
        return jsonify({"error": "not running under systemd: restart it yourself"}), 409
    restart_soon()
    log.warning("restart requested from the admin panel")
    return jsonify({"ok": True})


def restart_soon():
    """Restart through systemd (SIGUSR1 -> app.py flushes and exits 75): the admin panel and the automatic compaction."""
    import signal

    def later():
        time.sleep(1.0)
        os.kill(os.getpid(), signal.SIGUSR1)          # app.py: SIGUSR1 -> flush and exit(75)
    threading.Thread(target=later, daemon=True).start()


@bp.get("/compact")
def compact_get():
    """Deleted torrents still on disk, the space a compaction would give back, the last compaction (4.12)."""
    import compact
    st, mgr = _CFG["get_store"](), _CFG["get_settings"]()
    est = st.compact_estimate()
    pct = int(mgr.effective("compact_auto_pct") or 0) if mgr is not None else 0
    hour = int(mgr.effective("compact_hour") or 0) if mgr is not None else 4
    systemd = bool(os.environ.get("INVOCATION_ID"))
    return jsonify({**est, "dead_purged": int(st.counters.get("dead_purged", 0)), "revived": int(st.counters.get("revived", 0)),
                    "tombstones": st.graves.count(), "requested": compact.requested(_CFG["dir"]),
                    "last": compact.last_report(_CFG["dir"]), "systemd": systemd,
                    "auto": {"pct": pct, "hour": hour,
                             "next_at": compact.next_window(_CFG["dir"], est, pct, hour) if systemd else None}})


@bp.post("/compact")
def compact_post():
    """"Compact": the data is rewritten without the deleted torrents at the next start, so the service restarts now
    (only under systemd, like /restart). Search and crawling stop for the time it takes."""
    if not os.environ.get("INVOCATION_ID"):
        return jsonify({"error": "not running under systemd: stop the service and run tools.py compact"}), 409
    import compact
    compact.request(_CFG["dir"])
    restart_soon()
    log.warning("compaction requested from the admin panel: restarting")
    return jsonify({"ok": True})


# ------------------------------------------------------------ live verification
_VERIFY = {}                     # id -> {"ih", "state": running|done|error, "log": [...], "result": {...}}
_VERIFY_LOCK = threading.Lock()
VERIFY_MAX_RUNNING, VERIFY_KEEP = 2, 30


@bp.post("/verify")
def verify_start():
    """INDEPENDENT check (verify.py, independent of the crawler): scrape + announce to every tracker, DHT, and a handshake with every peer."""
    import verify as V
    st = _store()
    ih = str((request.get_json(silent=True) or {}).get("ih", "")).lower()
    rec = st.get(ih) if len(ih) == 40 else None
    if not rec:
        return jsonify({"error": "not found"}), 404
    cr = _CFG["get_crawler"]()
    cfg = getattr(cr, "cfg", {}) or {}
    trackers = list(cfg.get("trackers") or V.DEFAULT_TRACKERS)
    trackers += [t["u"] for t in (rec.get("hd") or {}).get("tr") or [] if t.get("u")]
    trackers += list(rec.get("trackers") or [])
    trackers = [t for t in dict.fromkeys(trackers) if t.startswith(("udp://", "http://", "https://"))][:30]
    with _VERIFY_LOCK:
        if sum(1 for v in _VERIFY.values() if v["state"] == "running") >= VERIFY_MAX_RUNNING:
            return jsonify({"error": "verifications already running; wait for them to finish"}), 429
        vid = os.urandom(6).hex()
        job = _VERIFY[vid] = {"id": vid, "ih": ih, "state": "running", "log": [], "started": int(time.time()), "result": None}
        for old in sorted(_VERIFY, key=lambda k: _VERIFY[k]["started"])[:-VERIFY_KEEP]:
            if _VERIFY[old]["state"] != "running":
                del _VERIFY[old]

    def run():
        try:
            rep = V.verify(ih, trackers, num_pieces=rec.get("num_pieces") or None, size=rec.get("size") or 1,
                           port=int(cfg.get("port", 6881)), progress=lambda t: job["log"].append(t))
            rep["verdict"] = V.verdict(rep)
            rep["peers"] = rep["peers"][:300]
            job["result"], job["state"] = rep, "done"
        except Exception as e:                          # must never bring the server down
            job["log"].append(f"error: {type(e).__name__}: {e}")
            job["state"] = "error"
    threading.Thread(target=run, daemon=True, name="verify-" + vid).start()
    return jsonify({"id": vid, "trackers": trackers})


@bp.get("/verify/<vid>")
def verify_get(vid):
    job = _VERIFY.get(vid)
    if not job:
        return jsonify({"error": "does not exist"}), 404
    return jsonify(job)


# ------------------------------------------------------------------ rules
@bp.get("/rules")
def rules_list():
    st = _store()
    known, scan = st.hidden.status()
    rules = [{**r, **known.get(r["id"], {"count": 0, "matches": 0, "progress": 0.0})} for r in st.rules.list()]
    return jsonify({"rules": rules, "hidden": len(st.hidden), "rules_pass": scan})


def _rules_settled(st):
    """After a change of the rules (already in force; past torrents are checked in the background: rulescan.py). Waits a
    moment, so a rule on few torrents answers with its final figures."""
    st.hidden.settle(0.4)
    return st.hidden.status()


def _rule_input():
    """(term, scope, mode, note, problem): problem is the message for the admin when the rule is invalid."""
    b = request.get_json(silent=True) or {}
    scope = b.get("scope") or "all"
    mode = b.get("mode") or "word"
    term, problem = check(b.get("term"), scope, mode)
    return term, scope, mode, str(b.get("note") or ""), problem


@bp.post("/rules/preview")
def rules_preview():
    term, scope, mode, _, problem = _rule_input()
    if problem:
        return jsonify({"error": problem}), 400
    m = Matcher({"id": "preview", "term": term, "scope": scope, "mode": mode})
    return jsonify(_store().hidden.preview(m))


@bp.post("/rules")
def rules_add():
    st = _store()
    term, scope, mode, note, problem = _rule_input()
    if not problem:
        with st.lock:                                       # no torrent gets in between the rule and its first check
            rule, problem = st.rules.try_add(term, scope, mode, note)
            st.hidden.sync()
    if problem:
        return jsonify({"error": problem}), 400
    known, scan = _rules_settled(st)
    return jsonify({"rule": {**rule, **known.get(rule["id"], {})}, "rules_pass": scan})


@bp.patch("/rules/<rid>")
def rules_update(rid):
    st = _store()
    b = request.get_json(silent=True) or {}
    changes = {k: b[k] for k in ("enabled", "note") if k in b}
    rule = st.rules.update(rid, **changes)
    if not rule:
        return jsonify({"error": "does not exist"}), 404
    if "enabled" in changes:
        st.hidden.sync()
    known, scan = _rules_settled(st)
    return jsonify({"rule": {**rule, **known.get(rid, {})}, "rules_pass": scan})


@bp.delete("/rules/<rid>")
def rules_delete(rid):
    st = _store()
    if not st.rules.delete(rid):
        return jsonify({"error": "does not exist"}), 404
    st.hidden.sync()
    return jsonify({"ok": True, "hidden": len(st.hidden)})


# ------------------------------------------------------------ hidden content
def _brief(st, r):
    return {"ih": r["ih"], "name": r["name"], "size": r["size"], "file_count": r["file_count"], "seeders": r.get("cseeds", 0),
            "peers": r.get("cpeers", 0), "claimed_seeders": r["seeders"], "verified": r.get("health_src") == "scrape",
            "state": health_state(r),
            "category": r["category"], "indexed_at": r.get("indexed_at", 0), "health_at": r.get("health_at", 0),
            "known_peers": st.peers.count(r["ih"]), "hidden_by": list(st.hidden.get(r["ih"]))}


def _hidden_ihs(st, rule=None):
    return [st.cols.ih_hex(d) for d in st.hidden.docs(rule).tolist()]


@bp.get("/hidden")
def hidden_list():
    st = _store()
    rule = request.args.get("rule") or None
    q = (request.args.get("q") or "").strip().lower()
    sort = request.args.get("sort") or "seeders"
    try:
        page = max(1, int(request.args.get("page", 1)))
        per = min(100, max(5, int(request.args.get("per_page", 20))))
    except ValueError:
        page, per = 1, 20
    docs, C = st.hidden.docs(rule), st.cols.c               # sorted by columns, without the lock: may be many
    if q:
        docs = np.array([d for d in docs.tolist() if q in st.name_of(d).lower() or st.cols.ih_hex(d).startswith(q)], np.int64)
    if sort == "name":
        docs = sorted(docs.tolist(), key=lambda d: st.name_of(d).lower())
    elif sort == "peers_known":
        docs = sorted(docs.tolist(), key=lambda d: -st.peers.count(st.cols.ih_hex(d)))
    else:
        keys = {"date": ("indexed_at",), "size": ("size",)}.get(sort, ("cpeers", "cseeds"))     # the last one first
        docs = docs[np.lexsort([-C[k][docs].astype(np.int64) for k in keys])].tolist()
    total = len(docs)
    items = [_brief(st, RecView(st, d)) for d in docs[(page - 1) * per: page * per]]
    for it in items:                                        # where it matches (outside the lock: decompresses files)
        it["matches"] = st.match_details(it["ih"], max_files=5)
    return jsonify({"total": total, "page": page, "per_page": per, "pages": max(1, -(-total // per)), "results": items})


@bp.get("/torrent/<ih>")
def torrent(ih):
    st = _store()
    ih = ih.lower()
    rec = st.get(ih)
    if not rec:
        return jsonify({"error": "not found"}), 404
    return jsonify({"torrent": {k: rec[k] for k in ("ih", "name", "size", "file_count", "seeders", "peers", "state", "category")},
                    "hidden_by": rec.get("hidden_by", []), "matches": st.match_details(ih, max_files=50),
                    "peers": st.peers.peers_of(ih)})


@bp.post("/refresh")
def refresh():
    """Asks the crawler to probe NOW (health + peers) the given torrents, or those hidden by a rule."""
    st = _store()
    b = request.get_json(silent=True) or {}
    ihs = [str(x).lower() for x in (b.get("ihs") or [])][:1000]
    if not ihs:
        docs, C = st.hidden.docs(b.get("rule") or None), st.cols.c       # those most likely to answer first
        ihs = [st.cols.ih_hex(d) for d in docs[np.lexsort([-C[k][docs].astype(np.int64) for k in ("seeders", "cseeds")])].tolist()]
    n = st.request_refresh(ihs)
    return jsonify({"queued": n, "pending": st.forced_pending()})


# ------------------------------------------------------------------ peers
@bp.get("/peers")
def peers_of_hidden():
    """Peers/seeders seen in hidden torrents (all, or those of one rule), aggregated by IP."""
    st = _store()
    rule = request.args.get("rule") or None
    only_seeds = request.args.get("seeds") == "1"
    only_else = request.args.get("elsewhere") == "1"
    ihs = _hidden_ihs(st, rule)
    rows = st.peers.aggregate(ihs, hidden=set(st.hidden))
    if only_seeds:
        rows = [r for r in rows if r["role"] == 1]
    if only_else:
        rows = [r for r in rows if r["elsewhere"] > 0]
    rows.sort(key=lambda r: (-r["in_set"], -r["seed_in"], -r["elsewhere"], -r["last"]))
    with_peers = sum(1 for ih in ihs if st.peers.count(ih))
    return jsonify({"torrents": len(ihs), "torrents_with_peers": with_peers, "total": len(rows), "results": rows[:2000],
                    "truncated": len(rows) > 2000, "peers_enabled": st.peers.enabled})


@bp.route("/peer-search", methods=["GET", "POST"])
def peer_search():
    """In which other torrents do these IPs appear? Hidden ones are excluded by default (already covered by the block)."""
    st = _store()
    b = request.get_json(silent=True) or {} if request.method == "POST" else request.args
    only_seeds = str(b.get("seeds", "")) in ("1", "true", "True")
    include_hidden = str(b.get("include_hidden", "")) in ("1", "true", "True")
    from_rule = b.get("from_rule")
    from_seeds = str(b.get("from_seeds", "")) in ("1", "true", "True")
    bad = []
    if from_rule is not None:                              # "all peers of the hidden content" (of one rule or all)
        rows = st.peers.aggregate(_hidden_ihs(st, from_rule or None), hidden=set(st.hidden))
        specs = [ipaddress.ip_address(r["ip"]) for r in rows if not from_seeds or r["role"] == 1]
    else:
        specs, bad = parse_ip_specs(str(b.get("ips", "")))
    if not specs:
        return jsonify({"error": "Enter at least one valid IP or network (e.g. 203.0.113.7 or 203.0.113.0/24)", "invalid": bad}), 400
    found = st.peers.find(specs, only_seeds=only_seeds)
    hid = st.hidden
    out, ips_found, recs = [], set(), []
    with st.lock:
        for ih, hits in found.items():
            r = st.torrents.get(ih)
            if r is None or (ih in hid and not include_hidden):
                continue
            it = _brief(st, r)
            recs.append(r)
            ips_found.update(x[0] for x in hits)
            hits.sort(key=lambda x: (-x[1], -x[2]))
            it["match_count"] = len(hits)
            it["match_seeds"] = sum(1 for x in hits if x[1] == 1)
            it["matched"] = [{"ip": ip, "role": role, "last": last} for ip, role, last in hits[:30]]
            out.append(it)
    out.sort(key=lambda x: (-x["match_count"], -x["match_seeds"], -x["seeders"]))
    total, out = len(out), out[:501]
    keep = {x["ih"] for x in out}
    cold = st.cold_views([x for x in keep])                             # breakdown + trackers: from disk, no lock
    for it in out:
        c = cold.get(it["ih"]) or {}
        it["magnet"] = magnet_of({"ih": it["ih"], "name": it["name"], "hd": c.get("hd"), "trackers": c.get("trackers")})
    return jsonify({"searched": len(specs), "invalid": bad, "total": total, "results": out[:500],
                    "truncated": total > 500, "ips_with_hits": len(ips_found)})


# ------------------------------------------------------------ AI moderation (aimod.py)
class _NoAI(Exception):
    pass


def _ai():
    ai = _CFG["get_ai"]()
    if ai is None:
        raise _NoAI()
    return ai


@bp.errorhandler(_NoAI)
def _no_ai(_e):
    return jsonify({"error": "AI moderation is not available in this mode"}), 404


@bp.get("/ai")
def ai_status():
    return jsonify(_ai().status())


@bp.post("/ai/config")
def ai_config():
    ai, changes = _ai(), request.get_json(silent=True) or {}
    _, problem = ai.check(changes)
    if problem:
        return jsonify({"error": problem}), 400
    try:
        cfg = ai.update(changes)
    except ValueError:                                      # config changed meanwhile: check() vs update()
        log.warning("AI config update rejected", exc_info=True)
        return jsonify({"error": "invalid AI settings, try again"}), 400
    return jsonify({"ok": True, "config": cfg, **_store().ai_counts()})


@bp.post("/ai/test")
def ai_test():
    """Classifies a text or an indexed torrent NOW with the settings in the form (without saving them)."""
    ai, st = _ai(), _store()
    b = request.get_json(silent=True) or {}
    cfg, problem = ai.check(b.get("config") or {})
    if problem:
        return jsonify({"error": problem}), 400
    text = str(b.get("text") or "").strip()[:900]
    ih = str(b.get("ih") or "").strip().lower()
    if ih:
        d = st.doc(ih)
        text = st.ai_text(d, cfg["files"]) if d >= 0 else None
    elif text:
        from aimod import torrent_text
        text = torrent_text(text, [], 0)
    if not text:
        return jsonify({"error": "write a torrent name (or give an indexed infohash)"}), 400
    t0 = time.time()
    from aimod import ModelError, ModelUnreachable
    try:
        r = ai.classify(text, cfg)
    # Exception details (URLs, model output, internals) go to the server log, not to the browser.
    except ModelUnreachable as e:
        log.warning("AI test: %s", e)
        return jsonify({"error": f"cannot reach the model at {cfg['endpoint']} (refused, DNS or no answer within "
                                 f"{cfg['timeout']} s): check the endpoint and the timeout. Details in the server log."}), 502
    except ModelError as e:
        log.warning("AI test: %s", e)
        return jsonify({"error": f"the model at {cfg['endpoint']} answered with an error (HTTP error, not JSON, or "
                                 "missing model name). Details in the server log."}), 502
    except (ValueError, KeyError, TypeError):
        log.warning("AI test: unexpected model answer", exc_info=True)
        return jsonify({"error": f"the model at {cfg['endpoint']} answered something unexpected. "
                                 "Details in the server log."}), 502
    score = int(round(r["score"] * 100))
    hides = score >= cfg["threshold"] and bool(set(r["cats"]) & set(cfg["act_on"]))
    return jsonify({"text": text, "score": score, "cats": r["cats"], "label": r["label"], "logprobs": r["logprobs"], "api": r.get("api"),
                    "raw": r["raw"], "would_hide": hides, "ms": int((time.time() - t0) * 1000)})


@bp.get("/ai/items")
def ai_items():
    st = _store()
    a = request.args
    try:
        page = max(1, int(a.get("page", 1)))
        per = min(100, max(5, int(a.get("per_page", 20))))
        smin, smax = int(a.get("min", 0)), int(a.get("max", 100))
    except ValueError:
        return jsonify({"error": "invalid number"}), 400
    return jsonify(st.ai_list(state=a.get("state", "hidden"), smin=smin, smax=smax, cat=a.get("cat") or None,
                              q=(a.get("q") or "").strip()[:200], sort=a.get("sort", "score"), page=page, per=per))


@bp.post("/ai/items")
def ai_items_action():
    st = _store()
    b = request.get_json(silent=True) or {}
    ihs = [str(x) for x in (b.get("ihs") or [])][:5000]
    action = b.get("action")
    if action not in ("allow", "hide", "reset", "reanalyse"):
        return jsonify({"error": "action must be allow, hide, reset or reanalyse"}), 400
    n = st.ai_override(ihs, action)
    if action == "reanalyse":
        _ai().notify()
    return jsonify({"ok": True, "changed": n, **st.ai_counts()})


@bp.post("/ai/reanalyse-all")
def ai_reanalyse_all():
    _store().ai_reanalyse_all()
    _ai().notify()
    return jsonify({"ok": True, **_store().ai_counts()})
