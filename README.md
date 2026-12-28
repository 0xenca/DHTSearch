<div align="center">

<img src="docs/img/banner.svg" alt="DHT Search — search what the swarm is sharing right now" width="100%">

<br>

**A BitTorrent DHT crawler, search engine and analytics dashboard — written from scratch in pure Python.**<br>
It discovers torrents on the DHT, fetches their metadata from the peers, makes every file name searchable and
keeps measuring each swarm, counting only the seeders it could actually **reach**.

<br>

[![Tests](https://github.com/0xenca/DHTSearch/actions/workflows/tests.yml/badge.svg)](https://github.com/0xenca/DHTSearch/actions/workflows/tests.yml)
![Python 3](https://img.shields.io/badge/python-3%20%C2%B7%20CI%203.12-3776ab?logo=python&logoColor=white)
![Flask](https://img.shields.io/badge/web-Flask-1d1b18?logo=flask)
![Engine](https://img.shields.io/badge/crawler-pure%20Python%20%C2%B7%20stdlib%20only-4f46e5)
![Protocols](https://img.shields.io/badge/BEP-5%20%C2%B7%209%20%C2%B7%2010%20%C2%B7%2011%20%C2%B7%2015%20%C2%B7%2029%20%C2%B7%2042%20%C2%B7%2051-0f9488)
![Frontend](https://img.shields.io/badge/frontend-vanilla%20JS%20%C2%B7%20no%20build-e0662b)

[Features](#-features) · [Screenshots](#-screenshots) · [Quick start](#-quick-start) · [How it works](#-how-it-works) · [Documentation](#-documentation)

</div>

---

## ✨ Features

<table>
<tr>
<td width="33%" valign="top">

### 🔎 Search that knows the files
Every **file name** inside every torrent is indexed, not just the title. Operators for phrases, extensions, size, seeders, age,
category and health; facets with counts, autocomplete, "did you mean" and highlighted matches.

</td>
<td width="33%" valign="top">

### 💚 Seeders you can trust
Trackers often claim swarms that don't exist. Each torrent is **re-scanned by connecting to its peers** (uTP and TCP, PEX, DHT);
public figures are the peers that answered, with the DHT's own estimate (BEP 33) and the trackers' claims shown apart.

</td>
<td width="33%" valign="top">

### 🕸️ Its own DHT engine
A pure-Python asyncio engine: DHT node with BEP 42/51 sampling and BEP 33 scrapes, uTP with LEDBAT, encrypted peer wire (MSE),
metadata and PEX, batched tracker scrapes. One process per core, no libtorrent, and no need for trackers.

</td>
</tr>
<tr>
<td valign="top">

### 📈 Analytics for months
Discovery, metadata success, scan coverage, network and availability — persisted across restarts, from 15 minutes
to 30 days, with charts you can switch to tables.

</td>
<td valign="top">

### 🧠 Built for small boxes
Columns mapped from disk, bounded caches split between workers, a memory guard and an advisor: millions of torrents in a
container with a few hundred MB of RAM, flat for months.

</td>
<td valign="top">

### 🛡️ Moderation & control
A hidden admin console: live settings with suggestions and auto-tune, hide rules, peers per torrent, optional local AI moderation,
an editable tracker list with a test button, dead-torrent purge with tombstones and automatic compaction — and a one-command installer that updates and rolls back by itself.

</td>
</tr>
</table>

## 📸 Screenshots

<p align="center"><img src="docs/img/home.png" alt="Home page: big search box, live figures of the index" width="100%"></p>

<table>
<tr>
<td width="50%"><img src="docs/img/results.png" alt="Search results with facets and an opened result"><br><sub><b>Results</b> — facets, health meter (reached vs. claimed) and every source of the last scan.</sub></td>
<td width="50%"><img src="docs/img/torrent.png" alt="Torrent page with health history"><br><sub><b>Torrent page</b> — verdict, confirmed figures, 30-day history, files and details.</sub></td>
</tr>
<tr>
<td><img src="docs/img/browse.png" alt="Category mosaic, most seeded and just indexed"><br><sub><b>Browse</b> — category mosaic, most seeded right now and the newest torrents.</sub></td>
<td><img src="docs/img/stats.png" alt="Analytics"><br><sub><b>Stats</b> — how the crawler is doing, from 15 minutes to 30 days.</sub></td>
</tr>
<tr>
<td><img src="docs/img/dark.png" alt="Dark theme"><br><sub><b>Dark theme</b> — follows the system, or switch it from the header.</sub></td>
<td><img src="docs/img/admin.png" alt="Admin console"><br><sub><b>Control room</b> — suggestions, forecast, scaling and every setting (hidden: Ctrl+Alt+A).</sub></td>
</tr>
</table>

<p align="center"><img src="docs/img/mobile.png" alt="Phone layout" width="300"><br><sub>Every page works on a phone.</sub></p>

<sub>Screenshots come from the demo mode (synthetic data, no network): regenerate them with <code>node docs/screenshots.js</code>.</sub>

## 🚀 Quick start

**Try it locally in one minute** (synthetic data, nothing leaves your machine):

```bash
pip install -r requirements.txt        # flask, numpy, regex — the crawler engine needs nothing else
python app.py --demo                   # → http://127.0.0.1:8080
```

**Run the real crawler:**

```bash
python app.py --selftest               # checks the engine's protocols on 127.0.0.1
python app.py                          # crawls the DHT; open UDP 6881 on the router for best results
```

**Install it as a service** (Debian/Ubuntu/Proxmox LXC, Fedora/RHEL) — it asks a few questions, sizes itself from the cores
and memory, and running it again **updates** everything (code, dependencies, data) with an automatic roll-back:

```bash
sudo ./install.sh                      # or: sudo ./install.sh --yes
```

> [!IMPORTANT]
> A DHT crawler indexes whatever circulates, **including copyrighted or illegal material**. Fill in `data/blocklist.txt`, set an
> admin password and put it behind HTTPS and a reverse proxy before exposing it. See [Limits and notes](#-documentation).

## 🧭 How it works

```mermaid
flowchart LR
    DHT(("BitTorrent<br>DHT")) -- "get_peers · announce<br>BEP 51 samples" --> W
    subgraph W["Worker processes · one per core"]
        direction TB
        N["DHT node + uTP"] --> P["Probes<br>metadata · PEX · bitfields"]
    end
    T["Trackers<br>batched scrapes"] --> P
    W -- "batches every 0.2 s" --> C["Coordinator"]
    C --> S[("Store<br>columns · WAL · index")]
    S --> API["Flask API"] --> UI["Web · Stats · Admin"]
    C -- "probes & re-scans" --> W
```

1. **Discover.** Each worker runs a DHT node: it hears `get_peers` and `announce_peer`, and samples infohashes from other nodes (BEP 51).
2. **Fetch.** A probe looks the swarm up, connects over uTP or TCP (encrypted first) and downloads the `info` dictionary (BEP 9), checked by SHA-1.
3. **Index.** Name and every file name go to an on-disk inverted index; hot fields live in memory-mapped columns.
4. **Measure, again and again.** Every torrent is re-scanned on a schedule set by its state; a scan counts the peers that **answered**
   and reads the DHT's estimate of the swarm (BEP 33). Trackers are optional.
5. **Let go.** A torrent with no sign of life for 60 days is removed to make room for new ones; a small tombstone keeps its name,
   dates and best figure, so its page says when it died instead of "not found".

```mermaid
stateDiagram-v2
    direction LR
    [*] --> Unknown
    Unknown --> Alive: a seeder reached
    Unknown --> Weak: only leechers reached
    Unknown --> Claimed: DHT or trackers claim peers,<br>nobody answers
    Unknown --> Quiet: nobody reached,<br>nothing claimed
    Claimed --> Alive
    Quiet --> Dead: no sign of life for 7 days,<br>≥ 3 empty scans
    Dead --> Alive: revives
    Dead --> [*]: 60 days without life:<br>removed, tombstone kept
    Alive --> Weak
    Weak --> Alive
```

| State | Means | Re-scanned |
|---|---|---|
| 🟢 **Alive** | at least one seeder reached by connecting | every 6 h |
| 🟡 **Leechers only** (`weak`) | peers reached, but no complete copy | every 12 h |
| 🟠 **Unconfirmed** (`claimed`) | the DHT or trackers claim a swarm nobody could reach | 12 h, backing off |
| ⚪ **No activity** (`quiet`) | nobody reached and nothing claimed | 6 h, backing off |
| 🔴 **Dead** | no sign of life for 7 days and ≥ 3 empty scans in a row | every 3 days |
| ⚫ **Not measured** (`unknown`) | not scanned yet | 30 min, backing off |

## 📚 Documentation

Everything below is folded: open what you need.

### Install, upgrade and data

<details>
<summary><b>Quick install (server): questions and defaults</b></summary>

```bash
sudo ./install.sh            # asks each setting; Enter keeps the default shown in [brackets]
```

Run it from a **complete copy of the repository** (`git clone`/`git pull`, or the branch's zip), with its folders `pyengine/` and
`static/`: the installer checks every file the service needs (`REQUIRED_FILES`) before asking anything and stops, listing what is
missing, without changing the system.

| Question | Default |
|---|---|
| Install directory / data directory | `/opt/torrentcrawler` / `/opt/torrentcrawler/data` |
| Service user | `torrentsearch` |
| Listen on | `0.0.0.0` (every IPv4 interface); `::` = IPv4 + IPv6; `127.0.0.1` = behind a reverse proxy |
| Web port (TCP) | `8080` |
| DHT port (UDP) | `6881` — the first of a **range**, one port per worker process (6881…6881+W−1): forward the whole range on the router / Proxmox host |
| Memory budget (MB) | 30 % of the machine/container RAM (22 % with the AI model), 256–1024 |
| Simultaneous probes (`--max-probes`) | suggested 125 × cores, 150 … 600 × workers, at most the memory budget in MB |
| Connection attempts per second (`--connection-speed`) | suggested 40 × cores, 30 … 300 × workers |
| Peer connections at once (`--connections-limit`) | suggested 3 × memory budget (MB), 3000 … 6000 × workers |
| Worker processes (`--workers`) | `0` = auto: cores − 1 (1 with 1–2 cores, at most 8, ~150 MB of budget each) |
| Admin password | random (printed at the end, stored in `/etc/torrent-search/env`, root only) |
| Open firewall (ufw / firewalld, if active) | yes |

It installs the packages (Debian/Ubuntu/Proxmox LXC, Fedora/RHEL), a virtualenv with the dependencies of `requirements.txt`
(pure Python wheels: no compiled BitTorrent library since 5.0), writes `/etc/systemd/system/torrent-search.service`, runs the
crawler engine's self-test on 127.0.0.1, starts the service and prints the URLs.
**Running it again updates** the code and keeps the data; the current settings become the defaults.
Unattended: `sudo ./install.sh --yes` (defaults, or environment variables `TS_DIR TS_DATA TS_USER TS_HOST TS_WEB_PORT
TS_DHT_PORT TS_WORKERS TS_MAX_PROBES TS_CONNECTION_SPEED TS_CONNECTIONS_LIMIT TS_MEM_BUDGET TS_ADMIN_PASSWORD TS_FIREWALL`). `sudo ./install.sh --uninstall` removes the service
and the code but keeps the data. **Cores** come from `nproc` limited by the cgroup CPU quota (Proxmox/Docker `cpu.max`); on an
update the current values of the unit are kept and the summary says what is suggested for the cores now available (e.g. after
going from 2 to 8 cores: `sudo env TS_MAX_PROBES=600 TS_CONNECTION_SPEED=300 ./install.sh --yes`). The service user (`TS_USER`, default `torrentsearch`) must be a lowercase name (letters, digits,
`-`, `_`) and not root; the installer checks every answer before changing anything.

</details>
<details>
<summary><b>Running by hand: options and version</b></summary>

```bash
pip install -r requirements.txt        # flask, numpy, regex (the crawler engine is pure Python: nothing else)
python app.py --selftest               # the engine's protocols on 127.0.0.1: bencode, MSE, DHT, uTP, peer wire, PEX
python app.py                          # http://127.0.0.1:8080
python app.py --demo                   # synthetic data, no network (to preview the web UI)
```

Options: `--dht-port 6881` (open UDP on the router; TCP is optional), `--max-probes 150` (simultaneous metadata downloads: the bottleneck),
`--probe-timeout 90`, `--sample-qps 5` (BEP 51 queries/s), `--queue-max 5000`, `--refresh-share 0.15` (share of probes reserved for
refreshing seeders/peers of what is already indexed), `--mem-budget MB` (see Memory), `--no-trackers`, `--no-refresh`,
`--host 0.0.0.0` (local only by default), `--data-dir PATH`, `--workers N` (crawler processes, 0 = auto; see Multi-core),
`--tracker URL` (repeatable: the tracker list, see Health), `--probe-trackers` (health probes also ask the trackers; off since 5.2).
`--engine` (≤ 4.12) is still accepted so old units start, and ignored with a warning in the log.
`python app.py --help` lists them all.

The running version number is shown in the web header, in the analytics tab and at `/api/version` (`{"version": "4.5.0"}`, nothing
else). The version history is in `CHANGELOG.md` (it travels with the code but is not published by the web).

</details>
<details>
<summary><b>Upgrading (and rolling back)</b></summary>

**The installer does everything:** `sudo ./install.sh` (or `--yes`) on an existing installation shows `Updating X -> Y`,
stops the service, copies the code, reinstalls/upgrades the Python dependencies, runs the engine self-test and then
**converts the data offline** with `tools.py upgrade` (as the service user) before starting it again. If the conversion fails it stops,
prints the log and leaves the service stopped. **It does not back up `data/`** (since 5.11): take a snapshot or backup of the VM or container before updating.

**A failed update does not leave the service down (4.9.1).** Before copying, the code being replaced is kept in `<dir>.prev` (e.g.
`/opt/torrentcrawler.prev`, without data or virtualenv). If a step fails before the data conversion (dependencies, self-test…), the
previous code is put back and the service is started again; after the conversion the new version is started (the previous code must
not read converted data); a failed conversion leaves it stopped as above. `<dir>.prev` is removed when the update finishes.

`tools.py upgrade` can also be run by hand, with the service stopped (idempotent; a second run changes nothing):
```bash
systemctl stop torrent-search
sudo -u torrentsearch /opt/torrentcrawler/.venv/bin/python /opt/torrentcrawler/tools.py upgrade --data /opt/torrentcrawler/data
systemctl start torrent-search
```
What it does: converts ≤ 3.x data to the current format; **4.5**: fills the new "seeders/peers reached" columns of every torrent from the
last per-source breakdown stored in `health.bin` (marked in the `state.bin` header, `conf_backfill`), rebuilds the 30-day uptime record
from the 5-min history and removes `history_h1.jsonl` (the 1-hour tier of up to 2 years is retired: analytics cover 30 days at most).
**4.12**: fills the "last sign of life" column (`alive_at`) from the stored dates and from the last breakdown in `health.bin`;
dead torrents are not deleted until this is done. **5.0**: removes libtorrent's DHT state files (`dht_state.bin`,
`dht_state-<i>.bin`); the engine keeps its own `dht_own.bin` / `dht_own-<i>.bin`.
Without it (manual update) the service does the same in the background on its first start.

**4.0 changes the data format.** `pip install -r requirements.txt` (adds numpy), stop the service, back up `data/`, start
it: the first start converts `torrents.jsonl` once (it is kept as `torrents.jsonl.v3`) and builds the search index in the
background (searches are partial until it finishes; the results page says so). Rollback to 3.x: stop the service and run
`python tools.py export-v3 --apply` (writes `torrents.jsonl` again and moves the 4.x files to `data/v4-moved-<date>/`).
`python tools.py info` shows what is on disk.

```bash
systemctl stop torrent-search
cp -a /opt/torrentcrawler/data /opt/torrentcrawler/data.bak        # backup (recommended)
# copy the new files over the project, then:
systemctl start torrent-search && journalctl -u torrent-search -f
```

**Since 3.0 the data files are in English too.** Versions up to 2.9 stored category names in Spanish (`Vídeo`, `Imágenes`,
`Documentos`, `Comprimidos`, `Datos`, `Otros`). On the first start of 3.x the journal is rewritten once with the English names
(the log says `N torrents had Spanish category names (<= 2.9); journal rewritten in English`), and the old Spanish comment header of
`blocklist.txt` is replaced (your patterns are kept). The rewrite needs free disk space for a second copy of `torrents.jsonl` while it runs.
Old links such as `?cat=Vídeo` and Spanish query aliases (`cat:imagenes`, `cat:comprimidos`…) keep working.

**Rolling back to 2.x** after that: stop the service and run `python migrate_es.py --to-legacy --apply` (category names back to Spanish).
Starting 3.x again converts them back automatically.

Very old installs with a single `torrents.json` are migrated automatically on first start to `torrents.jsonl` (≈ 25 s and ≈ 800 MB peak
RAM with 38,000 torrents / 2 M files); `stats.json` (counters, 24 h history) is kept. The original is left as `torrents.json.migrated`
(delete it whenever you like; it lets you go back).

</details>
<details>
<summary><b>Importing Spanish-format data (`migrate_es.py`)</b></summary>

To bring in data from another or older installation (≤ 2.9, Spanish format) at any time, put the files in `data/migrate_esp/`
(any subset of `torrents.jsonl` or the very old `torrents.json`, `hashes.json`, `peers.jsonl`, `hidden_rules.json`, `blocklist.txt`,
`nodes.json`) and run:

```bash
python migrate_es.py                     # dry run: shows what would be imported, writes nothing
systemctl stop torrent-search
python migrate_es.py --apply             # import
systemctl start torrent-search
```

| What | How |
|---|---|
| torrents | only those missing from `data/` are appended, with their health history and the categories translated; torrents already present are left as they are (the destination wins); those matching the blocklist are skipped |
| hashes | pending/failed hashes not known yet |
| peers | only for the torrents imported in that run, skipping those older than `--peer-ttl-days` (30); `--no-peers` skips them |
| hide rules, blocklist, nodes | merged without duplicates |
| not imported | `stats.json` / `history_*` (they would double count) and `trackers.txt` (it replaces the default trackers, and each extra tracker adds one scrape per probe: more network load) |

Safety: dry run by default; with `--apply` it refuses to run while the service has `data/` open; `data/migrate_esp/` is only
read; torrents and hashes are only added and every other file is backed up to `data/migrate-backup-<date>/` with the list of
what was imported. `python migrate_es.py --undo data/migrate-backup-<date>` removes it again (also after the service has run). Running it twice imports nothing twice. Run as root, it keeps the owner of `data/` on the files it writes.
Other directories: `--src DIR --dst DIR`.

</details>
<details>
<summary><b>What is in `data/`</b></summary>

| File | Contents |
|---|---|
| `meta.log` | Immutable part of every torrent (name, files, comment, trackers…), zlib-compressed, written ONCE and never rewritten |
| `names.dat` | Torrent names (append-only), read from disk |
| `state.bin` (+ `.prev`) | Checkpoint of the hot fields of every torrent as columns (~100 B per torrent): written once a day and on shutdown |
| `health-N.wal` | Health measurements since the last checkpoint (replayed after a crash, deleted after the next checkpoint) |
| `health.bin`, `health.strings` | Last 40 measurements + latest per-tracker breakdown: one 1 KiB slot per torrent updated in place (one 4 KiB page per measurement) |
| `index/` | Search index (names, file names, extensions): immutable segments written sequentially, merged in the background. Safe to delete: it is rebuilt |
| `hashes.json` + `hashes.jsonl` | Discovered infohashes: snapshot on shutdown + change log |
| `hidden.bin` | What each hide rule matches and how far its check of the past torrents has gone (saved with the checkpoint and when a rule ends its check; `hidden.json` until 5.11) |
| `stats.json`, `history_raw.jsonl`, `history_m5.jsonl` | Counters, running ranges of the last 30 days (`life.runs`) and history at 2 resolutions (10 s · 24 h, 5 min · 30 days). `history_h1.jsonl` (≤ 4.4) is deleted |
| `nodes.json`, `blocklist.txt`, `hidden_rules.json`, `peers.jsonl` | As before (`peers.jsonl` holds IPs: personal data) |
| `admin_secret.key` | Session signing key — never share or commit it |
| `settings.json` | Settings changed in the admin panel (4.7); they win over the service options at start |
| `admin_password.hash` | Admin password changed in the panel (PBKDF2 hash, 0600); wins over `TS_ADMIN_PASSWORD` |
| `autotune.jsonl` | The last 200 auto-tune steps (what, from, to, why) |
| `dht_own.bin`, `dht_own-<i>.bin` | DHT node id + routing table of worker 0 / worker *i*: a fast start after a restart (`dht_state*.bin` of ≤ 4.12 are removed by `tools.py upgrade`) |
| `compact.request`, `compact.last.json` | Compaction asked from the admin panel or by the automatic compaction (JSON `{at, by}`; run at the next start, then removed) and the report of the last one, failed attempts included (4.12, 5.2) |
| `graves/` | Tombstones of the torrents removed as dead (5.2): immutable segments `seg-*.bin` sorted by infohash, 160 bytes per torrent (name, size, files, category, dates, most seeders reached). Kept by compactions |
| `trackers.txt` | Optional tracker list, one URL per line (the panel's list wins) |
| `.compact/`, `.precompact/` | Only while a compaction runs: the new files, and the old ones until the result is verified |

**Do not commit `data/` to a repository.**

</details>

### Using it

<details>
<summary><b>Search: interface and syntax</b></summary>

A home page with the live size of the index, a category mosaic, the most seeded torrents and the newest ones; then results with facets and counts, active filters as chips, autocomplete, "Did you mean", highlighted matches (case- and accent-insensitive) and the matching **files** of each result. Everything lives in the URL: it can be shared and the Back button works (`?browse=1` lists the whole index without a query).

Syntax (also on the site: **All operators** on the home page, or **Filters → Search syntax**):

| Example | Meaning |
|---|---|
| `ubuntu desktop` | all words (the last one also as a prefix) |
| `"the matrix"` · `-"the matrix"` | exact phrase / exclude it |
| `debian OR ubuntu` · `debian \| ubuntu` | alternatives |
| `linux -server` | exclude a word |
| `ext:mkv,mp4` · `-ext:srt` | files with those extensions |
| `cat:video` | video, audio, images, docs, software, archives, data, other |
| `size>1gb` · `size<700mb` · `size:1gb..4gb` | total size |
| `seeders>=10` · `peers>5` · `files>100` · `files:10..50` | |
| `age<7d` · `age>30d` · `indexed:24h` | indexed less / more than … ago (`h d w mo y`) |
| `in:name` · `in:files` · `name:x` · `file:x` | where to search |
| `health:verified` · `alive:yes` · `health:dead` · `health:claimed` | a tracker answered / seeder reached / confirmed dead / only trackers claim peers |
| `checked:24h` · `checked:week` · `checked:old` · `checked:never` · `checked:overdue` | last periodic health scan (< 24 h, < 7 d, older, never) or overdue |
| `hash:6f3a9c` | by infohash (≥ 6 characters) |

Ranking weighs name > files, rarity of each word (IDF), density, exact phrase and, slightly, the seeders **reached by connecting**.

**Languages (5.16).** The web is in English and Spanish: the selector is in the header of every page. The first visit follows the
browser's language and the choice is kept in that browser. The admin panel follows it too (5.17): settings,
suggestions and errors included. To add or correct a translation, edit `static/i18n.js` (web) or `static/i18n-admin.js` (panel) and run
`python tests/test_i18n.py`.

**Interface (5.1).** One header on every page: the logo, *Search · Stats*, the search box (hidden on the home page, which has its own big one), a live pill (DHT nodes), auto-refresh and the light/dark switch. On wide screens the refine groups (category, health, size, extension, last scan) sit in a side rail next to the results; on phones they slide in from **Refine**. Every other option (size and file ranges, minimum seeders, age, where to search, sort, page size) is in the **Filters** drawer, next to the search syntax.

Each result is a card: category icon, highlighted name, size · files · extensions · indexed · last scan ("overdue" in amber), its state, a health meter (seeders ✓ and leechers ✓ **reached by connecting**, with "trackers say N" when trackers claim more) and magnet / copy buttons. Opening a card shows the figures reached vs. claimed, every source and the matching files; open cards survive refreshes. The torrent page link is the name.

**Auto-refresh** is **off by default**. One selector in the header (Off · 10 s · 30 s · 1 min · 5 min, remembered in the browser) and a
↻ button refresh whatever is open: the search results (without moving the scroll or closing expanded rows, and never while typing), the
analytics, a torrent page (only its health cards) and the admin panel. Hidden browser tabs do not refresh.

</details>
<details>
<summary><b>Torrent page (`/torrent/<infohash>`)</b></summary>

A standalone, shareable page. Header: category, state, name, size · files · indexed · last scan, and **Open magnet**, copy magnet / infohash, *Find similar*. **Health**: a verdict in plain words, seeders ✓ / leechers ✓ (reached), what trackers claim, last and next scan (or "overdue") and **its evolution over the last 30 days** (solid: reached; dashed: trackers). **Files**: a browsable folder tree or flat list with a text filter and extension chips. **Who reports what**: the DHT estimate (BEP 33) and each tracker's claim next to the direct connection and the DHT addresses.
A torrent removed as dead answers **410** (`{"gone": true, name, size, files, category, indexed_at, alive_at, purged_at,
peak_seeders}`) and the page shows "Removed" with its dates and *Find similar*; a torrent indexed again after its removal shows
"Back after N days". Hidden or blocked torrents never get a tombstone: they stay 404. Side column: details (infohash, pieces, creator, comment, original trackers, how it was discovered), file types and similar torrents. With an admin session it adds *Verify live now* and the known peers. "Search" goes back to the search and its filters.

</details>
<details>
<summary><b>Admin panel (Ctrl+Alt+A or `/#admin`)</b></summary>

On any page press **Ctrl+Alt+A** (Mac: ⌃⌥A) to open a password prompt. On a phone (no keyboard shortcut) open the site's URL
followed by **`/#admin`**: it shows the same prompt, or the panel straight away when the session is still open. Nothing on the
pages advertises the panel. With the right password the **Admin** tab appears.
Its sections are in a bar at the top and it uses the whole width of the window, from a phone to a wide monitor, without scrolling sideways (5.14).
The password is checked **on the server** and yields a signed session cookie (HttpOnly, SameSite=Strict, 12 h); without it `/api/admin/*` returns 401.
5 failed attempts per IP within 5 min → temporary lockout. Changing the password closes open sessions.

```bash
TS_ADMIN_PASSWORD='something-long' python app.py     # preferred: not visible in `ps` or in the unit file
python app.py --admin-password 'something-long'      # works, but visible to any local user
```
**The default is `admin`** and the log warns about it on every start. Behind a reverse proxy, serve the site over HTTPS (otherwise the
password travels in clear text), and bind the app to `--host 127.0.0.1`.

**Layout (5.1: "Control room").** A side navigation (a scrollable bar on phones): **Overview · System · Settings · Trackers · Hide rules · Hidden · Peers · AI moderation**; the last one opened is
remembered and only the visible one is loaded and refreshed. Long explanations are folded under "How it works".

**System (5.16).** CPU, program memory and crawler loop of the whole service, the same for each worker process, and their charts from
15 minutes to 30 days. Only here: the public Stats page and API do not show them.

**Overview: suggestions, forecast, scaling.** From the live figures and the last 24 h of history:
- *Suggestions* with an **Apply** button (or "Apply all safe"): fewer probes when the CPU brake is on, the CPU is above 85 % or the memory
  guard is active; more probes (×1.5 per step, up to the size suggested for the cores and memory) when work is overdue and CPU < 60 %,
  crawler loop < 200 ms and memory < 70 % of the budget; connection attempts and connections up to the suggested sizing; a larger
  maximum re-scan share when over 20 % has been overdue for 24 h with the share already at its maximum; batch scrape and give-up
  without peers when switched off; a larger memory budget when the guard slowed the crawler (never automatic). Warnings without a setting:
  default password, no incoming connections (DHT port not forwarded), trackers in use that did not answer in a day, the DHT scrape
  (BEP 33) never answering, disk full in < 30 days, memory reaching the budget in < 30 days.
- *Forecast*: health scans needed vs done per hour and the time to catch up (or how fast the backlog grows), torrents per day and
  the catalogue in 30 days, free disk and bytes per torrent, memory and its 24 h trend, CPU per core and crawler loop.
- *Scaling*: worker processes, probes, attempts/s, connections, re-scan slots and scan capacity per hour (slots × measured scans per slot
  and hour) for the current settings and for 2, 4 and 8 cores (same formulas as `install.sh`), with the time each would take to catch up.
- *Workers (4.8)*: "More worker processes" when a worker (or the single process) uses a whole core and there are cores to spare, "Fewer
  worker processes" when the memory guard is active (both need a restart, never automatic); warnings for a worker whose port gets no
  incoming connections, workers that are down, and a data store that cannot keep up with the workers (dispatch > 150 ms per round).

**Settings.** Every installer option (address, web and DHT ports, probes, connection attempts, connections, memory budget, AI server port
and threads) plus the crawler knobs (metadata wait, give-up without peers, unreachable peers (skip minutes, how many remembered), re-scan shares, re-scans per pass, batch scrape, BEP 51 rate and buffer, queue size)
and auto-tune. Each row shows the value, when it applies (**live** = at once · **restart** · **installer**), where it comes from (**panel**,
**unit** = the service options, **default**) and the suggested value. Everything is validated before anything is saved (one wrong value
saves nothing). Values are kept in `data/settings.json` and win over the unit's options when the service starts; "reset" goes back to the
unit's value. A web port saved in the panel that is busy at start falls back to the unit's port (noted in the panel) instead of a crash loop.
"Restart service" appears for pending restart settings when running under systemd (the service flushes and exits; systemd starts it again).
The memory budget can't exceed half of the container's memory limit.

**Trackers (5.2).** The tracker list is a setting (`trackers`, live) edited in its own tab: every tracker with *in use* on/off,
its batch-scrape answers and last error, whether it answered in the last 24 h, and a **Test** button (one scrape of a known hash,
with the time it took or the error). Add a URL (`udp://`, `http://` or `https://`, host and port, no credentials, ≤ 40 trackers),
**Remove the silent ones** (in use, no answer for a day), **Delete** one (out of the list and of the table, 5.5), **Save** (validated
like any setting), **Discard**, or **Back to the unit's list**. Where the list comes from: panel > `--tracker` > `data/trackers.txt` > the built-in list. Trackers are used by the batch
scrape (healthy ones only) and in magnet links; health probes use them only with *Ask trackers in every scan* on (Settings → Health scans).

**Auto-tune** (Settings → Automation, off by default): every 30 min at most it applies ONE safe suggestion (step downs first); if the CPU
brake or the memory guard trips within 30 min of an increase, the step is undone and that setting is not raised again for 6 h. Every step is
listed in the panel ("Auto-tune log", `data/autotune.jsonl`).

**Password.** Settings → Admin password (≥ 10 characters): stored as a PBKDF2 hash in `data/admin_password.hash`, it wins over
`TS_ADMIN_PASSWORD`; every other session ends. Running `install.sh` keeps it unless a new password is given (`TS_ADMIN_PASSWORD` or typed).

**Panel and installer.** `install.sh` reads the panel's settings (`tools.py settings show --shell`) and uses them as defaults with the
precedence **TS_* variables > panel > installed unit > suggested**; the summary lists them ("configured in the admin panel"). After writing
the unit it drops those panel values (the unit carries them now; the panel shows them as "unit"). Settings applied by the installer only
(AI port/threads, firewall) need `sudo ./install.sh` after changing them.
```bash
python tools.py settings show [--shell] --data DIR      # what the panel saved
python tools.py settings set max_probes=300 --data DIR  # validated (stop the service first)
python tools.py settings reset max_probes --data DIR    # back to the unit's value
python tools.py settings clear-password --data DIR      # forget the panel's password
```

**Hiding searches.** A rule = term + scope (name / files / both) + mode (whole word · substring · regular expression), case- and accent-insensitive.
Use "Preview" before applying it. Matches are **not deleted** (unlike `blocklist.txt`): they stay indexed and measured, but disappear from
search, the front page, autocomplete, "Did you mean", "Similar torrents", the analytics top list and their public page (404).
Rules apply at once to what is indexed from then on; the torrents indexed before are checked in the background, newest first (5.12: at most
*Past torrents checked per second*, Admin → Settings → *Hide rules*, 1,000, less while the storage is busy; CLI `--rules-scan-rate`), and
the panel shows the progress and the time left. Several rules changed together are checked one at a time, in the order they were
switched on (5.13). A new torrent is checked before it becomes visible, and every public figure (search, Stats, `/api/stats`,
`/api/history`) counts only visible torrents. Rules can be paused or removed and the content comes back at once. The panel lists hidden torrents with
**why** (which rule, and whether it matched the name or which files, highlighted).

**Peers and seeders.** While probing each torrent the crawler records the IPs of its swarm: connected ones (with port, client and whether it
is a **seeder** or leecher), those returned by the DHT and those announcing the torrent (unknown role). For hidden torrents the panel shows
each IP with how many hidden torrents it is in and **how many others (not hidden)**. The **peer search** (IPs or CIDR networks, "Only where
they act as seeder", "Also include hidden torrents") tells you which other torrents they appear in; clicking any IP searches for it.
"Probe peers now" makes the crawler probe those torrents right away.

Limits worth knowing:
- Each probe is a ~20 s snapshot of the swarm, not continuous monitoring; how many seeders are seen depends on how many accept the connection.
- **An IP is not a person**: CGNAT, VPNs, seedboxes, trackers returning fake peers and DHT poisoning.
- **An IP address is personal data (GDPR).** Retention `--peer-ttl-days 30`, memory cap `--peer-max 200000` (≈ 40-100 B each), `--no-peers` disables it.
- Peers only known from DHT replies (role unknown, hundreds per second) are not kept since 4.4 (memory); `--keep-dht-peers` keeps them.

</details>
<details>
<summary><b>AI moderation (Admin → AI moderation)</b></summary>

A safety model rates every torrent's name (plus its first file names) and gives a **confidence** that it is NSFW or
harmful. Above the threshold you choose the torrent is **hidden** exactly like with a hide rule — never deleted. The panel
lists what was analysed with filters (hidden by the AI / shown again by you / hidden by you / visible; category;
confidence range; name), and each torrent (or a selection) can be **shown again** (the AI never hides it again),
hidden by hand, sent back to the AI's verdict or re-analysed. Changing the threshold applies instantly to everything
already analysed; **switching the AI off** makes nothing hidden by it (the scores are kept for when it is switched on).
"Try it" classifies any text with the settings in the form before saving them.

The model runs in **its own process** (llama.cpp's `llama-server`), so the search engine's RAM does not change, and it
can live on another machine. Recommended: **Qwen3Guard-Gen-0.6B** (Q4_K_M GGUF, ~480 MB file, ~0.7 GB RAM, 119 languages,
labels Safe / Controversial / Unsafe + category). `install.sh` installs it optionally (`torrent-search-ai` service on
127.0.0.1:8091, low CPU priority, 1 thread by default). Alternatives: Llama Guard 3 1B (has a separate "minors" category,
8 languages, ~1 GB RAM, gated licence) or any chat model through an OpenAI-compatible API ("chat" profile).

Cost: roughly 0.3–1 s of one CPU core per torrent with the 0.6B model (new torrents first, then the backlog newest
first; `Max requests / s` caps it). Copyright is never asked (every film would be "unsafe"). It is a classifier reading
names: expect false positives and misses — review the list, and use `blocklist.txt` for content that must not be
indexed at all.

</details>

### Health and measurement

<details>
<summary><b>Health: what is measured and how "alive / dead" is decided</b></summary>

**DHT first (5.2).** Most public trackers rarely answer, so a health probe relies on the DHT and on connecting: it looks the
swarm up with `get_peers` asking for a **DHT scrape** (BEP 33: each node answers two Bloom filters, the seeders and the other peers
that announced to it; the union of all the answers estimates the swarm) and connects to the peers it finds. The estimate is
stored as one more source, `dht:bep33`. The probe ends once the lookup is done and its connections settled (6 s at least).
With *Ask trackers in every scan* on (`probe_trackers`, `--probe-trackers`) it also scrapes every configured tracker, as before 5.2.
The claimed figures are the maximum of the sources (DHT estimate, trackers); the public ones are those reached. From that a
**state** is decided:

| State | Criterion | Rechecked |
|---|---|---|
| **Alive** | at least one seeder **reached by connecting** | every 6 h |
| **Weak** | no seeder reached, but some leecher reached | every 12 h |
| **Unconfirmed** (`claimed`) | the DHT estimate or trackers claim seeders/peers, but the crawler could reach none (inflated, stale, NAT…) | every 12 h; while nobody answers 24 h, 2 d, then 3 d |
| **Quiet** | scanned, nobody reached and nothing claimed, not dead yet | every 6 h; while nobody answers 12 h, 24 h, then 2 d |
| **Dead** | no sign of life (see *Dead torrents*) for **7 days**, scanned since, and ≥ 3 scans in a row reaching nobody | every 3 days (in case it revives) |
| **Unknown** | never measured | 30 min, with exponential backoff up to 3 days |

Before 5.2 "dead" needed 0/0 confirmed by two trackers three times; with trackers that rarely answer almost nothing got there.
Now it follows the same signs of life as the 60-day removal: a dead torrent is one that is on its way out. Filter: `health:alive|weak|claimed|quiet|dead|unknown|verified`. Each torrent keeps its last
40 measurements (the API and its page show those of the last 30 days).

**Which torrents were scanned?** Every result shows its last scan ("6 h", "never", or "overdue" when its next scan is past due), with the
next one in the tooltip; `checked:` filters by it. Analytics → *Health scans* shows the coverage of the whole catalogue (up to date / due
within 1 h / overdue / never scanned), a matrix *state × time since the last scan* (a state whose row fills the right-hand columns is not
being re-scanned), scans done per hour and the overdue queue over time.

#### Creation date, comment and original trackers
**These cannot be obtained over the DHT**: BEP 9 only transfers the `info` dictionary; `creation date`, `comment`, `created by` and
`announce` live in the full `.torrent`. The crawler reads them if they arrive, but they are usually empty, and the site does not show what
does not exist (the reliable date is when it was indexed). To check your own data:
```bash
python3 -c "import json;n=c=0
for l in open('/opt/torrentcrawler/data/torrents.jsonl'):
    o=json.loads(l)
    if o.get('t')=='n': n+=1; c+=bool(o['r'].get('created'))
print(n,'torrents;',c,'with a creation date')"
```

</details>
<details>
<summary><b>Are the seeders real? Who reports what and how to verify it</b></summary>

**What a tracker says is not the same as what is out there.** A scrape returns the peers that *announced to it* in the last ~hour:
reachable or not (NAT without a forwarded port, uTP/encryption only), stale or even invented. That is why each measurement stores a
**per-source breakdown** (`hd` in the journal):

| Source | What it is | Verified? |
|---|---|---|
| DHT estimate (`dht:bep33`, 5.2) | seeders / other peers estimated from the BEP 33 Bloom filters of the DHT nodes asked | no: what peers announced on the DHT |
| each tracker | seeders / leechers from its scrape, addresses returned on announce, or the error | no: it is what the tracker claims |
| direct connection | seeders and leechers that **accepted the crawler's connection** and sent their bitfield | **yes** |
| DHT | addresses returned by `get_peers` | no |

**Since 4.5 the seeders and peers shown, sorted and filtered everywhere are the ones reached by connecting** (`seeders`/`peers` in the
API; what trackers claim is `claimed_seeders`/`claimed_peers`; `conf_at` = when they were measured). A probe that reached nobody at all
(network problem, no free slot) does not erase figures confirmed less than 24 h before.
It is shown in the result detail ("Sources" line), on each torrent page ("Who reports what") and in the admin panel ("Trackers: do they really answer?", response rate and last error of each tracker).

**Independent verification** (does not use the crawler): scrape and announce to each tracker, DHT lookup and a BitTorrent
handshake with each address to see whether it has the complete torrent.
```bash
python verify.py <infohash|magnet>            # table: claims S/L · returns · answer · seeders OK, plus a verdict
python verify.py <infohash> --json            # full report
```
Also available on the torrent page with an admin session: **"Verify live now"**. Limitation: plain TCP only, so a peer that only accepts
uTP or encryption shows up as "no response" even if it exists. It announces as a leecher and sends `stopped` right away so it does not
inflate the swarm.

Fixes behind the "fake-looking" figures:
- The alert mask explicitly includes `tracker_notification` (needed for `scrape_reply_alert`); `python app.py --selftest` checks it.
- "Estimated" figures used to come from `list_seeds`/`list_peers` (PEX/DHT candidates, never connected). Now only **connected** peers count.
- **The magnet had no trackers** (the ones in the `.torrent` almost never arrive via DHT): your client relied on the DHT alone while seeders
  were counted on trackers. Now it carries the trackers that answered first (the one with most seeders at the front).
- A measurement with no tracker response kept the previous figure **but dated it "now"**. Now `health_at` = when the figures were measured
  and `checked_at` = last attempt.

</details>
<details>
<summary><b>Health scans: what a scan does and how they keep up (4.6)</b></summary>

**A health scan** is a probe of up to 20 s (`refresh_window`) that never announces us in the DHT:
1. only with *Ask trackers in every scan* on (`probe_trackers`, off by default since 5.2): it asks **every configured tracker for a scrape** (what each one
   *claims*: seeders/leechers) and UDP trackers for peers (announce, then `stopped`);
2. it **looks the swarm up in the DHT** (`get_peers`): addresses of peers and, in health re-scans (`scrape=1`), the BEP 33 estimate of the swarm (metadata
   probes do not ask for it: libtorrent nodes answer it instead of the peers);
3. it **connects** to those peers, to the ones that announced it or seeded it in the last 24 h (`known_connects`) and to the ones
   connected peers tell it about (PEX, 5.0), over uTP or TCP, and counts who accepts: a complete bitfield (checked against the
   torrent's number of pieces) or have_all = seeder ✓, the rest = leecher ✓.

Since 5.0 the scan ends early only when the DHT lookup is done (5.2) or the trackers have answered, **and** the connections had their chance: nothing left to try or
open, or 6 s since the start (`SETTLE_MIN_S`). Before, it ended 1 s after the last tracker answer, cutting connections that were
still opening.

**Demand vs capacity.** Every state has its interval, so the catalogue *needs* Σ 3600 / interval scans per hour
(`checks.demand_per_h`); what is done is `checks.rate_per_h` (scans in 24 h / 24). Both are shown in Analytics next to the coverage
bar. Before 4.6 only 15 % of the probe slots re-scanned (the pending queue is always full), so with ~800k torrents ~72,000 scans/h were
needed and ~20,000/h were done. 4.6 closes the gap from both sides:

- **Intervals are settings (5.6).** Admin → Settings → *Re-scan intervals*: alive `scan_alive_h` (6 h), leechers only
  `scan_weak_h` (12 h), quiet `scan_quiet_h` (6 h), unconfirmed `scan_claimed_h` (12 h), dead `scan_dead_h` (72 h) and the back-off
  limit `scan_backoff_max_h` (72 h); live, and `--scan-<state>-h`. Alive torrents are most of the demand: a longer interval frees the
  most slots as the catalogue grows. `analytics.checks.intervals_h` carries the ones in force.
- **Spacing what never answers.** Column `miss` counts consecutive scans that reached nobody; unconfirmed and quiet torrents back off
  (×2 per miss, up to the back-off limit, 3 days by default). Reaching anyone resets it. Two thirds of a typical catalogue is "unconfirmed", so this frees most capacity.
- **Adaptive share of probe slots.** The re-scan share is `--refresh-share` (0.15) while ≤ 2 % of the catalogue is overdue and grows
  linearly to `--refresh-share-max` (0.40) at ≥ 20 % overdue (`live.refresh_share_now`, `live.refresh_target`). Equal values = fixed share.
- **Most useful first.** Overdue torrents are taken by *relative lateness* (time past due / interval): an alive torrent 6 h late goes
  before an unconfirmed one 6 h late.
- **Re-scan supply (5.3).** Every *Seconds between passes* (`rescan_refill_s`, 5) the store lines up the *Overdue re-scans picked per
  pass* (`rescan_batch`, 2048) most overdue torrents, leaving out the ones already being scanned (they stay overdue until their result
  arrives, at most 15 min). Before 5.3 the list was a fixed 512 that still held the running re-scans, so re-scans never went past ~512
  at once whatever the target. Both are in Admin → Settings → Health scans (live) and `--rescan-batch` / `--rescan-refill-s`;
  Analytics → *Health scans* shows the re-scans running, lined up and the last pass (ms, picked). The advisor suggests doubling the
  batch when the running re-scans stay below 80 % of the target with ≥ 2 % overdue for 24 h.
- **DHT signals.** An `announce_peer` for an indexed torrent (someone is in its swarm *now*) sets `ann_at`; if it came after the last
  scan (≥ 1 h ago) and the torrent is not alive/weak, its priority gets +1. Its announcer is connected to directly on the next scan.
- **Batch scrape** (`scraper.py`, `--batch-scrape-pps`, 2 packets/s per tracker, 0 = off): one UDP packet asks a tracker about 70
  torrents. It refreshes what the trackers claim for dead, quiet and twice-unanswered torrents (`light_scans`; no history entry,
  confirmed figures and `checked_at` untouched; a torrent whose trackers go from 0 to a swarm is re-scanned with connection soon),
  and pre-scrapes the newest pending hashes of the `getpeers`/`other` queues: those some tracker knows jump to `prio`
  (`prescrape_asked`, `prescrape_hits`, `probes_prescraped` / `metadata_ok_prescraped`). Only UDP trackers whose scrapes work: a
  tracker that fails 3 times in a row rests 10 min, then 1 h, then 6 h each time, and one answer resets it (5.2). A tracker that
  answers a scrape of many hashes with an error ("Exceeded maximum number of torrents in scrape request") is sent half as many next
  time (≥ 8), not counted as a failure; that size − 1 is its ceiling and after 200 answers it tries a quarter more (5.5; Admin →
  Trackers → *Per packet*, counter `batch_scrape_shrunk`).

**Incoming connections.** UDP DHT queries are what discovery feeds on (`get_peers`, `announce_peer`), and the announces of indexed
torrents are used as above. TCP/uTP peers connecting to us during a probe count in the confirmed figures (`incoming_tcp`,
`incoming_utp`); outside a probe the handshake is refused (uTP SYNs are reset at once). Announcing ourselves in every swarm to attract
connections would pose as a peer with no data in other people's swarms: never done.

**Scaling with cores.** Each crawler process runs one asyncio loop and Python has the GIL, so one process never uses more than one
core: since 4.8 the crawler runs as several **worker processes** (see Multi-core). The installer suggests values from the cores, the memory
budget and the workers. CPU is measured (`live.cpu` = % of one core, `cpu_pct` = % of the
cores available, `cpu_cores` from affinity and the cgroup quota, `loop_ms` = crawler loop work per iteration; history points `cpu`,
`cpu_cores`, `loop_ms`; shown in Admin → System since 5.16). **CPU brake**: if the crawler loop works > 500 ms per iteration for a
minute, probes drop by 25 % steps (down to 25 %), like the memory guard; < 200 ms for a minute brings them back (`live.cpu_brake`).

</details>
<details>
<summary><b>Measurement accuracy</b></summary>

- **Seeders ✓ / Peers ✓** = reached by connecting (`?` = never measured). Tracker figures are kept apart ("Trackers claim") and never
  counted as seeders. A worse tracker measurement without a scrape **does not overwrite** a recent verified one.
- **Per-torrent health history** (last 40 measurements).
- **Guaranteed refresh**: with the pending queue always full, already indexed torrents were never refreshed; they now have a reserved share (`--refresh-share`).
- **Deferred retries** (5 min) that actually run; previously, with the queue full, the retry was dropped immediately.
- Zero is no longer confused with "not measured", and rates/success are computed from persistent cumulative counters.

</details>
<details>
<summary><b>Dead torrents: deletion, tombstones and compaction (4.12, 5.2)</b></summary>

A torrent that shows **no sign of life for 60 days** is deleted to leave disk for live ones. Signs of life (column `alive_at`):
a seeder or leecher reached by connecting, peers found on the DHT, trackers claiming seeders/peers (also in a batch scrape),
someone looking it up or announcing it on the DHT, and indexing itself. Once a day (the first pass one hour after the start) the
service deletes, in batches of 5,000, the torrents that meet **all** of:

- no sign of life for N days, and indexed more than N days ago;
- scanned again after the last sign of life, and ≥ 3 scans in a row without reaching anybody (`miss`).

N is the setting *Delete dead torrents after (days)* (Admin → Settings → Maintenance, applies at once; `--purge-dead-days`,
`TS_PURGE_DEAD_DAYS`; default 60, 0 = never, otherwise at least 14). The count is the counter `dead_purged`. A deleted torrent
leaves search at once; if it shows up again on the DHT it is fetched and indexed again as a new one (counter `revived`).

**Tombstones (5.2).** Before a batch is deleted, one 160-byte record per torrent goes to `data/graves/` (name up to 108 bytes,
size, files, category, indexed / last sign of life / removed / last scan dates, most seeders reached): ~160 MB per million removed
torrents, read with a binary search on memory-mapped files (no RAM per tombstone). If the write fails nothing is deleted. Torrents
hidden by rules or AI and blocked ones get no tombstone. Analytics → Content charts the removals per day and the average life by
category; Admin → Overview counts the tombstones and the torrents that came back.

Deleting only marks the torrent: its disk space comes back with a **compaction**, which rewrites `meta.log`, `names.dat`,
`state.bin`, `health.bin` and `health.strings` without the deleted torrents and rebuilds the search index after the start
(searches are partial until it finishes). Admin → Overview → **Dead torrents and disk** shows the deleted torrents, how much a
compaction would free and the last compaction; **Compact now** (only under systemd) restarts the service, compacts before serving
and starts it again.

**Automatic compaction (5.2).** Under systemd the service asks for a compaction by itself when the deleted torrents reach
*Compact automatically at (% deleted)* (`compact_auto_pct`, 10 %, 0 = off) during the hour *Automatic compaction hour*
(`compact_hour`, 4 = 04:00 local time), at most once every 7 days (failed attempts count, so a failing compaction does not loop)
and only with enough free disk; then it restarts, compacts and serves again. The Overview card shows the next window.

By hand, with the service stopped:

```bash
systemctl stop torrent-search
sudo -u torrentsearch /opt/torrentcrawler/.venv/bin/python /opt/torrentcrawler/tools.py compact --data /opt/torrentcrawler/data
systemctl start torrent-search
```

The installer offers it when ≥ 10 % of the torrents are deleted (`TS_COMPACT=y` to accept it with `--yes`). Safety: it needs free
disk for the live share of the files (+64 MB) or does nothing; the new files are written to `data/.compact/`, the old ones are
moved to `data/.precompact/` (kept with `--keep`), the result is opened and counted, and any failure puts the old files back. The
last report is `data/compact.last.json`. After a compaction the previous version (4.11) can no longer read the data.

</details>
<details>
<summary><b>Persistent analytics</b></summary>

They survive restarts and deployments: cumulative counters, number of sessions, traffic (↓/↑), **unique nodes and peers**
seen (HyperLogLog) and a history with ranges from 15 min to **30 days** (10 s points for 24 h, 5-min points for 30 days).

**Totals are of the last 30 days (5.5)**, not since the first start: at the start of each UTC day `stats.json` keeps a mark of
the counters, sources and traffic (`days`) and the unique nodes/peers of that day (`hll_days`, 4 KiB HyperLogLog each, ±2 %).
The figures of the window are the current counters minus the oldest mark inside the last 30 days, and the union of the daily
HyperLogLogs (`/api/stats` → `analytics.window`). KPIs, metadata success, BEP 51, traffic, unique nodes/peers, the indexing
breakdowns, how infohashes are discovered, dead torrents, peer connections and *The last 30 days* card use them; "torrents indexed
in the last 30 days" comes from the indexing dates. Right after upgrading the window starts at the upgrade and the web says
"since <date>" until 30 days have passed.
Total/rate (per hour, per day on long ranges), Y axis "from 0 / fitted", health scans, infohash flow, metadata success, BEP 51, catalogue
health, seeder distribution, age, top torrents and a summary. Updated in place without scroll jumps, with the header's auto-refresh.

**Availability is measured over the last 30 days**, not since the first start: the service records the time ranges it was running
(`life.runs` in `stats.json`, a gap > 2 min is a stop) and shows "Availability (30 d)", the time up and the list of stops of the last 30
days, so a long planned shutdown stops counting after 30 days. A new installation counts from its first start.

</details>

### Crawler, performance and memory

<details>
<summary><b>Probe order and connection settings</b></summary>

The bottleneck is not discovering hashes (dozens arrive per second) but fetching their metadata. One LIFO queue per source:
`peer` (announce_peer with IP:port; the crawler connects to it directly), `prio` (seen ≥ 2 times, retries), `getpeers` (someone is
looking for it right now) and `other` (BEP 51, seen once). **Which one gets probed is decided by each queue's recent success** (Thompson
sampling with decay over ~4,000 probes): the best performer gets most probes, the others keep being explored and win probes back if they
improve. (An earlier version gave `peer` fixed priority assuming "whoever announces it has it"; in production it had a 2.9 % success rate
and starved the rest: −23 % torrents/day.)

`--queue-max` (5,000) caps EACH queue: up to 20,000 pending hashes in total (LIFO: a hash that waited longer than ~25 min is
practically never probed, it only took memory). `hashes.json` is saved every 5 min with failed and retrying
hashes only (pending ones expire within minutes); a full save happens when the service stops.

**BEP 51 on demand.** Sampling (`dht_sample_infohashes`) only asks for more hashes while the `other` queue holds fewer than 2,000
(`--bep51-buffer`, 0 = always): anything that will not be probed soon would be dropped anyway.

**Asking the nodes that answer (5.4).** Most DHT nodes do not implement BEP 51 (about 1 in 20 answered when every node was
asked alike), so the sampler learns who does:
- a node that answered is asked again when it says so (`interval`, up to 6 h, 0–30 % jitter), **before any new node**; after 3
  queries in a row without an answer (retries at 2, 4 and 8 min) it is forgotten;
- a new node gets **one** query: no answer, or an error answer such as 204 "method unknown", and it is forgotten, making room
  (*DHT nodes kept for sampling*, `bep51_nodes_max`, 30,000 in all, split between workers; 5.6: a setting, ~300 bytes each) for others;
- when the pool is full (5.6), an answering node whose last `bep51_rotate` (3) answers brought no hash new to its worker is replaced
  by a new node (`bep51_nodes_rotated`; live `bep51_nodes_stale`; 0 = never), so the pool keeps the nodes that still bring hashes;
- new nodes are taken by client (the `v` tag of their DHT answers, e.g. "LT 2.0"; nodes named in a BEP 51 answer form their own
  group): the client that answers most often first, 10 % of the new-node queries to any client so the rates stay current;
- the nodes that answered (≤ 5,000 per worker) are saved with the DHT state and asked again within 5 minutes of a restart.

So raising `sample_qps` mostly finds more answering nodes; once found, each costs one query per interval. In `live`:
`bep51_paused`, `bep51_buffer`, `bep51_nodes_due`, `bep51_nodes_answering`, `bep51_nodes_new`; in `counters`:
`bep51_paused_ticks`, `bep51_nodes_evicted`, `bep51_nodes_found`, `bep51_unsupported`, `bep51_queries_known`,
`bep51_queries_new`, `bep51_nodes_rotated`. Analytics → *BEP 51 sampling* shows the nodes that answer, the new ones to try and the
replaced ones. Admin → Settings → *BEP 51 sampling* holds `sample_qps`, `bep51_buffer`, `bep51_nodes_max` and `bep51_rotate`.

**Not announcing in the DHT.** A probe looks peers up with `get_peers` (which does not announce) and connects to up to 60 of them; it never
sends `announce_peer`, so swarms do not keep connecting to a torrent we only probed for a few seconds (≤ 4.3 announced: ~364 ghost
incoming connections/s in production). `--dht-announce` (≤ 4.12) is accepted and has no effect.

To measure, in `/api/stats` → `counters`: `probes_X` / `metadata_ok_X` per queue, `meta_t_lt10 … meta_t_ge90` (seconds until metadata
arrived: tells you whether `--probe-timeout` cuts off successes), `dht_lookups`, `dht_connects`, `direct_connects`; in `live`, `incoming_connections`.

#### Connection settings (for fetching metadata)

Each connection attempt gives up after 7 s; metadata up to 32 MB is accepted (torrents with tens of thousands of files).

Knobs that DO increase the load — use them deliberately:
- `--connection-speed N` (default 30): connection attempts per second, in total (split between workers). With 150 probes that is ~9 peers
  tried per torrent in 45 s; it would give the most success, and adds the most connections (and conntrack entries).
- `--nopeer-giveup N` (**30 by default since 4.6**, 0 = off): gives up after N s on a probe with no candidate peer at all (no tracker,
  DHT or announce gave one); frees slots = more probes per hour.
- `--probe-timeout N` (90) is the MAXIMUM wait for metadata: the effective timeout (`live.probe_timeout_now`) is 1.5 × the 95th
  percentile of how long the last 400 successes took, never below 30 s (fixed until 100 successes are known).
- **Probe endings (5.6, Admin → Settings → *Probe endings*).** Once every peer found was tried, a probe searches the DHT again
  `relookup_s` (20) seconds after its start, up to `fetch_lookups` (2) lookups (in production the second one brought ~19 % of the
  metadata); then it ends `fetch_idle_end_s` (5) seconds after nothing is left to try (lookups done, nothing queued, opening or
  connected) instead of waiting for the timeout: the slot goes to another hash or a re-scan. A PEX list, an announce or an incoming
  peer starts the wait again; 0 = wait for the timeout (≤ 5.5). Counter `probe_idle_end` (Analytics → *Connections*).
- **get_peers hashes (5.6, `getpeers_share`, 1 = no limit).** Hashes seen only in someone's get_peers query rarely get metadata
  (~2 % in production, ~8 % for BEP 51 samples); at most this share of the last 1000 metadata probes takes them, the rest of the
  slots go to the other queues or to re-scans (`getpeers_held`).
- **Sampled hashes (5.10, Admin → Settings → *Sampled hashes*, `ask_origin`, on).** The DHT node whose BEP 51 sample listed a hash
  stores peers for it: the metadata probe asks it at once, along with the closest nodes. Counters `origin_asked`, `origin_gave`,
  `origin_only`, `metadata_ok_origin` (Analytics → *Connections* → *DHT node*). CLI `--no-ask-origin`.
- **Failed hashes (5.10, Admin → Settings → *Failed hashes*, `failed_retry_h`, 6 h, 0-24).** A hash that gave no metadata is not
  probed again for this long unless someone announces it (≤ 7 MB, memory only; 0 = only the last 20,000 failed ones wait).
  Counter `failed_skipped`. CLI `--failed-retry-h`.
- Connecting directly to whoever announces (`connect_peer`) adds at most ~1 connection per announce with IP:port (~2/s in production).

In `/api/stats` → `live`: `incoming_connections` (if it stays at 0, the port is not open on the router), `connection_attempts` and
`connect_timeouts`; in `counters`: `probe_nopeers`, `direct_connects`, and why probes end without metadata: `fail_nopeers` (nobody
to ask), `fail_noconnect` (peers found, none accepted the connection), `fail_nometa` (connected, the metadata never came).
Analytics → *Indexing* shows them as "Why probes end without metadata", next to "Metadata success by queue" and "Time until the
metadata arrived"; the *Metadata downloads* KPI shows torrents indexed per hour.

</details>
<details>
<summary><b>Pending queue</b></summary>

BEP 51 sampling discovers thousands of infohashes per minute, far more than can be resolved. The queue is bounded (`--queue-max`) and
processed **newest first**; when full, the oldest are dropped. Sample hashes seen once get 1 attempt; those received via `announce` /
`get_peers` or seen repeatedly move to the front and get up to 3 (spaced 5 min apart).

</details>
<details>
<summary><b>Multi-core: worker processes (4.8)</b></summary>

```
main process: data store (single writer) · web · batch scrape · memory guard · advisor · coordinator
   ├── worker 0: crawler engine · DHT node + uTP on DHT_PORT     · its share of the probes
   ├── worker 1: crawler engine · DHT node + uTP on DHT_PORT + 1 · …
   └── …
```
- **One DHT node per worker**, each with its own node id, routing table and port: passive discovery (queries and announces that reach
  each node) and BEP 51 sampling both scale; known nodes are split between workers by a hash of their address, so no node is asked twice.
- **The data store stays single**, in the main process: workers send what they find (hashes, metadata, health, failures, nodes, peers,
  counters, traffic) in batches every 0.2 s and the coordinator applies them with the same code as before. No data conversion; a hash a
  worker has already reported twice is only counted.
- **The coordinator hands out the probes** with the same rules as the single process (forced re-scans, adaptive re-scan share, pending,
  re-scans), up to each worker's share of `--max-probes` × the memory guard × that worker's CPU brake; it slows down by itself when
  applying the batches gets slow (`live.dispatch_ms`).
- **Live settings** are split between workers (`connection_speed`, `connections_limit`, `sample_qps`, `max_probes`); the memory guard
  level and BEP 51 back-pressure reach every worker. Memory and CPU of the workers are included in the budget, the KPIs and the charts.
- **A worker that dies** is restarted (5 s, doubling up to 5 min) and its probes go back to the queue (`probes_requeued`, `worker_restarts`).
  On stop every worker saves its DHT routing table (`dht_own.bin` for worker 0, `dht_own-<i>.bin`).
- `--workers 0` (default) = **cores − 1**, between 1 and 8, and no more than one per ~150 MB of memory budget; `--workers 1` = the single
  process of ≤ 4.7. In the panel: Settings → Crawler → Worker processes (applied on restart).
- **Ports**: worker *i* listens on `--dht-port` + *i* (UDP for the DHT and uTP, TCP for peers). `install.sh` checks the whole range is free,
  opens it in ufw/firewalld and tells which range to forward. Analytics → System → **Crawler processes** shows each worker's port, state,
  DHT nodes, probes, traffic and incoming connections; Admin → System adds its CPU, loop and memory; history gauges `workers`, `dispatch_ms`.

</details>
<details>
<summary><b>Crawler engine: `pyengine/` (4.9; the only one since 5.0)</b></summary>

The crawler engine is written for this program in pure Python (asyncio, standard library only) and runs in the worker processes.
Up to 4.12 libtorrent was a second engine; 5.0 removed it (a native memory leak of ~10–20 KB per probed torrent, and nothing left that
it did better once uTP and PEX were added here).

| Module | Does |
|---|---|
| `krpc.py` | DHT node (BEP 5): routing table with larger far buckets, answers ping / find_node / get_peers (tokens) / announce_peer / sample_infohashes, iterative lookups, BEP 42 node id, BEP 51 queries |
| `utp.py` | uTP (BEP 29) on the DHT socket: outgoing and incoming connections, LEDBAT congestion window, retransmission (RTO, fast and partial-ack), receive window, FIN with linger, RESET |
| `peerwire.py` | Peer connection over uTP or TCP: handshake, BEP 10 extensions, BEP 9 ut_metadata (SHA-1 checked), BEP 11 PEX (peers received), have_all / bitfield / have → seeder or leecher, client name |
| `mse.py` | Message Stream Encryption (DH 768 bits + RC4): tried first, plain again if the peer refuses it; also accepted on incoming connections |
| `trackers.py` | UDP scrapes batched per tick (70 hashes per packet), UDP announces (peers to connect to, then "stopped"), batched HTTP scrapes |
| `engine.py` | `OwnEngine`: probes, connection budget (`connection_speed` per second, `connections_limit`), health breakdown, BEP 51 sampling, telemetry |
| `selftest.py` | Checks on 127.0.0.1 run by `app.py --selftest` (and so by `install.sh`): MSE, DHT queries, metadata plain/encrypted, corrupt metadata, uTP + PEX |

- **uTP first, TCP joins.** Many peers (behind NAT, or clients that prefer it) only answer uTP. A connection starts with a uTP SYN; if
  it has not connected after `tcp_after_s` (1 s), TCP starts too and the first to connect wins. An address where uTP lost goes straight
  to TCP for the rest of the probe. uTP shares the DHT port (UDP), so nothing new has to be forwarded.
- **Peer connections (5.7, Admin → Settings → *Peer connections*, live).** `peer_transport`: `both` (as above), `utp` (uTP only: no
  TCP at all) or `tcp` (TCP only); `tcp_after_s` (0–5 s; 3 or more = TCP only once uTP got no answer, since uTP gives up after 3 s);
  `encryption`: `prefer` (MSE, plain once more when refused: a second connection), `plain` or `require`. Every TCP that joins a uTP
  attempt and every plain retry is one more entry in the router's connection table (counters `conn_tcp_joined`, `conn_mse_retry`).
  CLI `--peer-transport`, `--tcp-after-s`, `--encryption`.
- **Incoming uTP** is accepted only while a probe runs and there is room: ≤ 256 half-open, 10 s to say something, ≤ 20 SYNs per second
  per address; the answer to a SYN is one packet of the same size (no amplification). Anything else gets a RESET (≤ 200/s).
- **PEX (BEP 11).** Peers that speak `ut_pex` send the addresses they know; up to 200 per probe are tried (`pex_msgs`, `pex_peers`,
  `pex_connects`). A connected peer that announced PEX is kept up to 3 s for its first list. We never send PEX. PEX addresses are stored
  as source `x` only with `--keep-dht-peers` (role unknown, like DHT replies).
- **Exact seeders on re-scans.** The coordinator sends each re-scan the torrent's number of pieces (from its metadata), so a bitfield is
  checked against it; the metadata is not downloaded again.
- **Counted**: trackers' scrapes per URL, DHT addresses, peers reached by connecting (`cs`/`cp`/`ci`: distinct peers during the probe),
  `md`, the failure reasons and the adaptive timeout. Analytics → **Connections** (5.7, totals of the last 30 days):
  - *New connections per second*: uTP attempts, TCP connects, DHT queries sent and received (history `fu`, `ft`, `qo`, `qi`; `fi` =
    peers connecting to us): what fills a router's connection table;
  - *uTP and TCP*: attempts, connected, failed, share of the connections made (`conn_utp_ok`/`_fail`, `conn_tcp_ok`/`_fail`), TCP that
    joined a uTP attempt, plain retries, peers connecting to us (`incoming_tcp`, `incoming_utp`), unreachable addresses skipped;
  - *How outgoing connections end*: handshake done, no answer (`conn_fail_timeout`), refused, no route (`conn_fail_unreach`), other
    error, opened without a BitTorrent handshake (`conn_hs_fail`), probe ended first (`conn_cancelled`);
  - *Handshakes*: outgoing / incoming, encrypted / plain (`hs_out_mse`, `hs_out_plain`, `hs_in_mse`, `hs_in_plain`);
  - *DHT node*: queries received and sent by type (`dht_q_in_<type>`, `dht_q_out_<type>`; unknown names count as `other`), not
    answered by read-only nodes (`dht_q_in_ignored`), dropped above the cap (`dht_q_in_dropped`), sent without answer (`dht_q_timeouts`);
  - *Peer connections open* and *Probes: PEX, DHT estimate and swarm reach* (`scans_reached`, `scans_seeded`, `seeds_reached`).
- **DHT node (5.7, Admin → Settings → *DHT node*, live).** Every worker runs a DHT node on its own port, and every node other nodes
  keep in their tables receives queries from all over the world (one new router table entry each). `dht_full_nodes` (16 = all):
  workers from that number on run a **read-only** node (BEP 43: `"ro": 1` in its queries, so others do not keep it, and it answers
  nobody; it still searches and samples, and reads the infohash of a get_peers it gets). Fewer full nodes = far fewer packets in, but
  fewer get_peers / announce_peer hashes. `dht_in_qps` (6000 in all, split among the workers): incoming queries answered per second,
  the rest dropped. CLI `--dht-full-nodes`, `--dht-in-qps`. The Crawler processes card shows each worker's node (full / read-only).
- **Unresponsive DHT nodes (5.8, Admin → Settings → *Unresponsive DHT nodes*, live).** Most get_peers queries a lookup sends get no
  answer, and the same dead nodes keep coming back in other nodes' answers. A node that let a query time out is skipped by every
  lookup for `dht_bad_min` minutes (15; 0 = off) without a packet sent; any answer from it forgets it at once. `dht_bad_max`
  (200 000 in total, split among the workers, ~120 B each). CLI `--dht-bad-min`, `--dht-bad-max`.
- **More from each connection (5.15, live).** `lookup_resume` (on; *DHT lookups*): a search stopped by `lookup_enough` is paused, and goes
  on with the remaining close nodes only when none of its peers gave the metadata. `after_meta_conns` (5; *After the metadata*; 100 = no
  limit): new connections a metadata probe may open once it has the metadata. Addresses that completed a handshake are tried first. CLI
  `--no-lookup-resume`, `--after-meta-conns`.
- **DHT lookups (5.8, Admin → Settings → *DHT lookups*, live).** `lookup_enough` (3; 0 = off): a metadata probe's DHT search ends
  once that many nodes answered with peers (the closest nodes store the same announcements); a second search still comes when every
  peer was tried (`fetch_lookups`). Health re-scans always ask every close node. CLI `--lookup-enough`. Analytics → Connections →
  *DHT node* counts the queries not sent (`dht_q_skipped_bad`), nodes marked (`dht_bad_marked`), searches ended early
  (`dht_lookups_early`) and queries a finished search no longer waited for (`dht_q_cancelled`, not counted as unanswered).
- **Worker balance (5.9, Admin → Settings → *Worker balance*, live).** Workers do not cost the same CPU (the one with a full DHT
  node answers other nodes too). With `cpu_balance` on (default), every `cpu_balance_min` minutes (5) the probes move one
  step (10 %) from the workers whose mean CPU is more than 10 % above the average to those below it; their share of
  `connection_speed` and `connections_limit` moves with them (the totals stay the same). The *Crawler processes* card shows
  each worker's share. CLI `--no-cpu-balance`, `--cpu-balance-min`.
- **Router connection table.** Each new address (a peer, a DHT node) is an entry in the router's table until its timeout. To lower
  them: `tcp_after_s` 3 (TCP only when uTP fails), `encryption` plain, fewer `dht_full_nodes`, `dht_bad_min` and `lookup_enough`
  (5.8), a longer `dead_peer_min`, a lower `sample_qps`; on the router, shorter UDP timeouts (above all `udp-stream-timeout`: a node
  that answers or pings back keeps its entry for the stream timeout). Analytics → *Connections* shows the effect per second.
- **Reachability**: incoming = TCP and uTP peers plus DHT queries from nodes it never wrote to (they only arrive if the port is reachable).
- **Unreachable peers (5.5).** Most connection attempts end in a timeout (the peer left, or is behind a NAT). An address whose
  outgoing connection timed out, was refused or had no route is remembered for `dead_peer_min` minutes (30; 0 = off) and every
  probe skips it without spending an attempt (`dead_peer_skips`; marked: `dead_peers_marked`; remembered now: live `dead_peers`).
  At most `dead_peers_max` addresses (200,000 in all since 5.6, split among the workers, the oldest forgotten first; one int per
  address, ~120 bytes each, memory only). Both are live settings (Admin → Settings → *Unreachable peers*, `--dead-peer-min`,
  `--dead-peers-max`).
- **Not done**: the IPv6 DHT, HTTP announces, sending PEX. RC4 runs in Python: fine for metadata.

</details>
<details>
<summary><b>Memory (4.4): built to run for a year in a small container</b></summary>

Program memory (what the process itself holds: `rss_anon_mb` in Admin → System / `/api/admin/system` → `memory`) **does not grow
with the catalogue**:

- **Columns mapped, not loaded.** The hot fields of every torrent (~100 B: size, seeders, dates, flags…) and the
  infohash index (12 B) live in `state.bin` and the process works on a *private (copy-on-write) mapping* of it. Pages
  that are only read are file cache: the kernel drops them whenever memory is needed and reads them again later. Only
  the pages changed since the last checkpoint are program memory, and each checkpoint (daily, or earlier when needed)
  gives them back. 4.3 kept all of it in RAM (plus up to 2× while growing): ~1 GB at 5 M torrents.
- **Bounded work memory.** Whole-catalogue passes (refresh schedule, analytics every 10 s, checkpoint) go in chunks of
  256 K rows; the refresh scan no longer runs every 5 s when nothing is due. Names, file lists, history, breakdowns
  and the search index are on disk (pread/mmap); the index keeps no per-segment data in RAM and its in-RAM delta is
  200 K postings (~15 MB, was 1 M ≈ 75 MB). History charts are packed (~170 B per point instead of ~1.3 KB).
- **Smaller caps:** pending hashes 4 × 5,000 (was 4 × 20,000), failed 20,000, retries 5,000, saved DHT nodes 20,000,
  BEP 51 nodes 30,000, peers 200,000, DHT-only peers not kept, at most 5,000 files of a torrent become Python objects
  (a torrent with 400,000 files is summarized in one pass), extension statistics bounded.
- **The crawler engine** only probes: ≤ 12 connections and 100 attempts per probe, ≤ 64 KiB buffered per uTP connection,
  a bounded DHT store (2,000 torrents × 100 peers) and `--connections-limit 3000` in total.
- **malloc that gives memory back:** big blocks are always mapped and returned at once (glibc raises that threshold by
  itself after the first big free, then keeps the memory: RSS that only grows), 2 arenas, free memory trimmed every
  minute. Set at startup (`memstat.tune_malloc`) and in the unit (`MALLOC_*` variables).

**Memory guard** (`memguard.py`). Rather than "free memory when it is already full", it keeps the program under a
**budget** — `--mem-budget MB` (`TS_MEM_BUDGET`; `install.sh` asks; default 30 % of the container/service limit,
256–1024 MB, at most 60 % of the container) — and acts early, every 10 s (see also "Memory over the long run"):

| Program memory | Level | What it does |
|---|---|---|
| < 75 % of the budget | normal | nothing (free heap trimmed every minute) |
| ≥ 75 % | high | half the probes and connections, index delta written to disk, pending queues to ¼, peers to ½, caches dropped |
| ≥ 90 % | critical | no new probes (running ones finish), ¼ of the connections, queues to 200, peers to ¼, a checkpoint |

It steps down only below 65 % / 80 %. The level and the budget are shown in Admin → System ("Program memory") and in
`/api/admin/system` → `memory.guard`; transitions are logged (`memory high: program … MB of a … MB budget`).

**systemd limits** (written by `install.sh`, see `deploy/torrent-search.service`): `MemoryHigh` = 2 × budget (above it
the kernel reclaims this service's file cache first, so the rest of the container is never starved) and `MemoryMax` =
2.5 × budget, at most 85 % of the container (last resort: the service is restarted, the container stays up). The
container/systemd figure also counts reclaimable file cache: that is expected, compare `rss_anon_mb` with the budget.

Upgrading from 4.3: nothing to do. The first start reads the old `state.bin` and writes it again in the new layout
(sparse: room for new torrents costs no disk). Rolling back to 4.3 rebuilds the columns from `meta.log` on its first
start (health figures come back from `health.bin`; AI scores are recomputed).

**Disk wear.** Writes are sequential and written once: metadata appended to `meta.log`, index segments written once
and merged by tiers, one 4 KiB page per health measurement, a daily checkpoint. The mapping is private: changes are
never written back to `state.bin` by the kernel (that would rewrite pages all day), only by the checkpoint.

</details>
<details>
<summary><b>Memory over the long run (4.10): flat, and when to add RAM</b></summary>

With worker processes, memory is the **whole service**: main process + every worker. "Program memory" in Admin → System shows that
total (what the memory guard counts) with its parts: main, workers, file cache and the hard limit. Nothing in this program
should grow with time:

- **Shared caps, not N copies.** Everything a worker keeps beyond one probe has a cap that is a TOTAL split among the
  workers (`shards.SHARED_CAPS`): BEP 51 nodes 30,000 in all (4.8/4.9 kept 30,000 *per worker*), the "already sent" hash
  memory 200,000 in all with 20-byte keys, the DHT store. Peer lists handed with a probe are
  dropped as soon as it starts.
- **Light workers.** A worker no longer re-runs `app.py` (spawn re-executes the main script in every child: Flask, the
  Store and numpy loaded 7 times for nothing). A worker at rest is ~10 MB plus its engine; under high load ~100 MB.
- **Workers give memory back** (garbage collection + malloc trim) every minute (4.10.1) and at once when the guard is at
  high/critical; what the trims gave back is shown (`trim_freed_mb`): if memory stops growing with it, it was malloc's
  free memory, not a leak.
- **Growth is measured, not guessed** (4.10.1). Admin → System → Crawler processes shows each worker's growth over the last hour
  (**MB/h**, from 10 min after it started) and, on hovering its memory, the sizes of its structures (DHT nodes, stored
  peers, probes, uTP connections, queues — counts only). "Program memory" adds the workers' total MB/h
  and the **KB kept per finished probe**: once warmed up both should be ~0; a steady positive value is a leak, and the
  structure that grows with it says where.
- **The guard counts what the kernel counts** (under systemd: the service cgroup's anonymous memory, if higher than the sum
  of the processes) against an **effective budget** of at most 85 % of the service's hard limit (`MemoryMax`, which also
  counts file cache): a budget next to the limit acted too late and the kernel killed the service.
- **Budget at most 60 % of the machine/container** (minus ~768 MB with a local AI model): `install.sh` proposes it (and
  cuts it with `--yes`), the panel refuses more. 2 GiB → 1228 MB.
- **Safety net: worker recycling.** Each worker has a cap = (effective budget × 0.85 − main process) / workers (≥ 96 MB).
  A worker above it for two readings (or the biggest one when the guard is critical) is stopped in order — it saves its
  DHT state (a few KB), its probes go back to the queue — and started again at once; at most one per minute. It keeps the
  service up, but **a recycle is a bug**: the worker should not have grown.

**Bug or more RAM?** Admin → Overview says which (`advisor.memory_verdict`):

| Admin says | Meaning | What to do |
|---|---|---|
| **Memory leak in the crawler (bug)** | a worker was recycled (Crawler processes: "N recycle(s)") | check MB/h and the diagnostics in Crawler processes, or send `journalctl -u torrent-search \| grep "memory:"` (each worker logs the size of its structures every 10 min) |
| **Workers keep growing (probable bug)** | workers running ≥ 2 h grew more than 3 % of the budget in the last hour | the same |
| **Memory keeps growing (probable bug)** | +3 % of the budget per hour for 8 h at a steady load | the same |
| **Not enough memory for this configuration** | no leak, but the guard slowed the crawler > 10 % of 24 h, or each worker gets < 100 MB | add the RAM it says (≈ (160 + 100 × workers) / 0.85 / 0.6 MB), or use one worker fewer |

A bigger budget is never suggested while there is a leak. The catalogue itself does not need more RAM as it grows: it
lives in files (mapped, file cache the kernel frees); only the disk grows (Overview → forecast).

</details>

### Operations

<details>
<summary><b>Diagnostics</b></summary>

```bash
journalctl -u torrent-search -f | grep -E "store loaded|own engine|summary|external IP|memory:|maintenance|migrated"
```
Every minute each worker logs a summary: routing table, known nodes, BEP 51 queries/replies, the nodes that answer BEP 51 and the
answers per client (new nodes answered/asked, e.g. `LT 2.0 120/300`), probes, connections and DHT queries received. Private IPs and our own external IP are never connected to or queried.

Since 2.9 log lines and API error messages are in English: update any alert or script that matched the old Spanish text.

</details>
<details>
<summary><b>systemd service</b></summary>

See `deploy/torrent-search.service` (or the minimal unit of your install: `WorkingDirectory=/opt/torrentcrawler`, `ExecStart=… .venv/bin/python app.py`).
`SIGTERM` is handled as a normal exit: everything is flushed before stopping.

</details>
<details>
<summary><b>Tests (no network)</b></summary>

```bash
python tests/test_stats.py             # HyperLogLog, history tiers, stats.json migration, last-30-days window
python tests/test_search.py            # search engine, journal, compaction, health, on-disk category compatibility
python tests/test_rulescan.py          # hide rules in the background: steps, pause, restart, compaction, pace, preview
python tests/test_admin.py             # hide rules, peers, admin API (login, public 404, peer search)
python tests/test_packing.py           # compact in-memory representations
python tests/test_verify.py            # verify.py verdicts
python tests/test_migrate_es.py        # importing Spanish-format data, undo, --to-legacy
python tests/test_i18n.py              # every text of the web and the panel has its Spanish translation
python tests/test_memory.py            # cold data on disk, history split, compaction with concurrent writes, file index, packed peers
python tests/test_lowmem.py            # mapped columns, checkpoint adoption, 4.3 checkpoints, memory guard, packed history
python tests/test_tools_upgrade.py     # tools.py upgrade on 4.4 data: confirmed figures, 30-day uptime, idempotent
python tests/test_schedule.py          # 4.6 re-scan schedule: backoff, relative lateness, announce boost, demand, adaptive share, re-scan supply (5.3)
python tests/test_scraper.py           # batch scrape against fake UDP trackers on 127.0.0.1 (pre-scrape, light scan, rests, Test, packet size per tracker)
python tests/test_sysload.py           # CPU meter, cgroup quota, loop brake
python tests/test_install_sizing.py    # installer sizing by cores / memory, panel settings precedence (bash)
python tests/test_install_files.py     # installer: required files list = repository, incomplete copy, roll-back by stage (bash)
python tests/test_settings.py          # 4.7 panel settings: validation, live apply, admin API, password, tools.py settings
python tests/test_advisor.py           # suggestions, forecast, scaling, auto-tune, sizing parity with install.sh
python tests/test_pyengine.py          # crawler engine on 127.0.0.1: bencode, MSE, BEP 42, DHT lookups, read-only DHT node, silent DHT nodes and early lookup end, peer wire, probes, PEX, uTP in/out, BEP 51 sampling, unreachable peers, transport modes, sharded
python tests/test_utp.py               # 5.0 uTP: headers, transfers with loss and reordering, windows, FIN/linger, RESET, incoming limits, TCP race
python tests/test_purge.py             # 4.12 signs of life, dead candidates, daily deletion, alive_at backfill, setting; 5.2 tombstones, revived
python tests/test_compact.py           # 4.12 compaction: every field kept, failures restore the data, admin request; 5.2 automatic compaction
python tests/test_bep33.py             # 5.2 DHT scrape: Bloom filter spec vector, estimates, seed flag, lookup with scrape=1 on 127.0.0.1
python tests/test_graves.py            # 5.2 tombstones: sorted segments, binary search, merge, truncated names, broken segment set aside
python tests/test_static.py            # 5.2.1 static checks, nothing imported: undefined globals, missing imports/attributes of own modules
python tests/test_shards.py            # 4.8 worker processes (3 real processes, fake engine): dispatch, kill/restart, telemetry, CPU balance, stop
N=20000 python tests/test_migration_perf.py   # migration from the old format and performance
```

</details>
<details>
<summary><b>Limits and notes</b></summary>

- It cannot index "all" torrents: the DHT is not enumerable; you see the part your queries reach, and it grows over the days.
- The hot part of the catalogue is a mapped file (see Memory): program memory stays under `--mem-budget` whatever its size.
- A DHT crawler indexes whatever circulates, **including copyrighted or illegal material**. You are responsible for how it is used: fill in
  `data/blocklist.txt` before exposing it, and do not publish it on the Internet without authentication and a reverse proxy (it runs
  Flask's development server).
- Torrent names are untrusted text; the site always renders them with `textContent` (never `innerHTML`).

</details>

---

<div align="center">
<sub>Version history in <a href="CHANGELOG.md"><code>CHANGELOG.md</code></a> · the web shows only the version number · notes for contributors in <a href="CLAUDE.md"><code>CLAUDE.md</code></a></sub>
</div>
