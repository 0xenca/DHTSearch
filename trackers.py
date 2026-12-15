"""Default public trackers (batch scrape, magnet links and verify.py).

The list in use is edited in the admin panel (Admin -> Trackers, setting `trackers`); without a panel list it comes from
--tracker URL (repeatable), then data/trackers.txt (one URL per line, "#" = comment), then DEFAULT_TRACKERS.
Since 5.2 health scans ask the DHT (BEP 33) and only ask trackers with the setting probe_trackers: trackers are used
by the batch scrape (70 hashes per packet) and in magnet links. Some public trackers rate-limit or block IPs that query
a lot: the "Trackers" table in the admin panel shows which ones answer.
"""
from urllib.parse import urlsplit

DHT_SCRAPE_URL = "dht:bep33"        # the DHT's own estimate (BEP 33), stored in a breakdown like a tracker's scrape
TRACKERS_MAX = 40
TRACKER_URL_MAX = 200

DEFAULT_TRACKERS = [
    "udp://tracker.opentrackr.org:1337/announce",
    "udp://open.stealth.si:80/announce",
    "udp://open.demonii.com:1337/announce",
    "udp://tracker.skynetcloud.site:6969/announce",
    "udp://tracker.qu.ax:6969/announce",
    "udp://exodus.desync.com:6969/announce",
    "udp://tracker.gmi.gd:6969/announce",
    "udp://tracker.nyaa.vc:6969/announce",
    "udp://explodie.org:6969/announce",
    "udp://tracker.corpscorp.online:80/announce",
    "udp://tracker.bittor.pw:1337/announce",
    "udp://tracker-udp.gbitt.info:80/announce",
    "udp://tracker.ducks.party:1984/announce",
    "http://tracker2.dler.org:80/announce",
    "http://tracker.dler.org:6969/announce",
    "http://tracker.dler.com:6969/announce",
    "http://tracker.renfei.net:8080/announce",
    "udp://retracker01-msk-virt.corbina.net:80/announce",
    "udp://tracker.peerfect.org:6969/announce",
    "udp://tracker.opentrackr.com:6969/announce",
]


def tracker_problem(url):
    """Why a tracker URL is not acceptable (a sentence), or None: udp/http/https with a host and a port (udp), no
    credentials, at most TRACKER_URL_MAX characters, printable ASCII only."""
    if not isinstance(url, str) or not url:
        return "empty tracker URL"
    if len(url) > TRACKER_URL_MAX:
        return f"tracker URL longer than {TRACKER_URL_MAX} characters"
    if any(ord(ch) <= 32 or ord(ch) > 126 for ch in url):
        return "tracker URL with spaces or non-ASCII characters"
    try:
        u = urlsplit(url)
        port = u.port
    except ValueError:
        return f"not a valid URL: {url}"
    if u.scheme not in ("udp", "http", "https"):
        return f"tracker URLs start with udp://, http:// or https://: {url}"
    if not u.hostname:
        return f"tracker URL without a host: {url}"
    if u.username or u.password:
        return "tracker URLs must not carry a user or password"
    if u.scheme == "udp" and not port:
        return f"UDP tracker URL without a port: {url}"
    return None


def report(configured, probe=(), batch=(), now=None, day=86400):
    """Rows of Admin -> Trackers: the trackers in use first, then those only seen elsewhere (probes asking the trackers of
    a .torrent). probe = crawler.tracker_report() rows, batch = the batch scrape's snapshot rows. Each row: url, in_use,
    probe {…}, batch {…}, answering (an answer in the last `day` seconds), last_ok, last_error, silent (in use, asked for
    at least a day, or ≥ 20 failed probe scrapes, and no answer in the last day: what "Remove the silent ones" removes)."""
    import time
    now = now or time.time()
    rows = {u: {"url": u, "in_use": True, "probe": None, "batch": None} for u in configured or ()}
    for p in probe or ():
        rows.setdefault(p["url"], {"url": p["url"], "in_use": False, "probe": None, "batch": None})["probe"] = p
    for b in batch or ():
        rows.setdefault(b["url"], {"url": b["url"], "in_use": False, "probe": None, "batch": None})["batch"] = b
    for r in rows.values():
        p, b = r["probe"] or {}, r["batch"] or {}
        r["last_ok"] = max(int(p.get("last_ok") or 0), int(b.get("ok_at") or 0)) or None
        r["answering"] = bool(r["last_ok"]) and now - r["last_ok"] < day
        r["last_error"] = b.get("last_error") or p.get("last_error") or None     # the batch scrape's is the newest
        asked = (b.get("since") and now - b["since"] >= day) or int(p.get("scrape_fail") or 0) >= 20
        r["silent"] = r["in_use"] and not r["answering"] and bool(asked)
    return sorted(rows.values(), key=lambda r: (not r["in_use"], not r["answering"], r["url"]))


def load_trackers_file(path):
    """List from data/trackers.txt, or None if it does not exist or is empty."""
    try:
        with open(path, encoding="utf-8") as f:
            urls = [ln.split("#", 1)[0].strip() for ln in f]
    except FileNotFoundError:
        return None
    urls = [u for u in dict.fromkeys(urls) if u and tracker_problem(u) is None]
    return urls[:TRACKERS_MAX] or None


if __name__ == "__main__":
    print("\n".join(DEFAULT_TRACKERS))
