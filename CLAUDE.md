# CLAUDE.md — working notes for this repository

DHT Search: a BitTorrent DHT crawler (libtorrent 2.x) that indexes torrent metadata, measures the health of every swarm
periodically and serves a search web + analytics (Flask, vanilla JS). Built to run for months in a small container
(hundreds of MB of RAM, millions of torrents). User-facing documentation is `README.md`; version history is `CHANGELOG.md`.

Never write public domains, deployment hosts/IPs, admin passwords or any other credential in this file, in commits or in code.

## Working rules

- **Version on every deployed change**: bump `__version__` and `VERSION_DATE` in `version.py` (MAJOR = incompatible data
  format, MINOR = feature/behaviour, PATCH = fixes) and add an entry at the TOP of `CHANGELOG.md` with the same number
  (`tests/test_admin.py` checks they match). The web, `/api/version` and `/api/stats` expose **only the number**: never
  publish the history (no changelog in any API or page).
- **Tests are run by the user** in their own environment by default (tell them what to install with apt/pip and which
  commands to run). Only run them yourself when the user explicitly asks for it in that session.
- Keep this file and `README.md` up to date with every change.
- Untrusted text (torrent names, file names, tracker messages) is rendered with `textContent` / the `h()` helper — **never
  `innerHTML`**. `replaceChildren(...list.filter(Boolean))`: passing `null` inserts the text "null".
- The data format must stay readable by the previous version where possible; anything that converts data goes into
  `tools.py upgrade` (idempotent, offline) and, as a safety net, into the service's first start.
- `install.sh` must do the whole update by itself: code (rsync), system packages, pip dependencies (`--upgrade`), self-test,
  data conversion (`tools.py upgrade` as the service user, with the service stopped), restart. Check with `bash -n install.sh`.
- Installer inputs: every value read from the installed unit goes through `trim()`/`unit_line()`/`unit_arg()` (CR and
  blanks removed) and every answer is validated **before** the first change to the system (user name, ports, sizes).
- Never commit `__pycache__/` or `*.pyc` (ignored in `.gitignore`).
- Develop on the branch the session names; no pull requests unless asked.

## Running

```bash
pip install flask numpy regex          # + libtorrent>=2.0.9 for the real crawler (not needed by tests or demo)
python app.py --demo --port 8080       # synthetic data, no network: previews the whole UI
python app.py --selftest               # libtorrent alert/scrape self-test (needs libtorrent)
python tools.py info|upgrade --data DIR
for t in tests/test_*.py; do python "$t" || echo "FAIL $t"; done   # no network; test_migration_perf takes ~3 min
```
Chromium + Playwright are useful to screenshot `--demo` (search, `/#stats`, `/torrent/<ih>`, light/dark, mobile).
CI (`.github/workflows/tests.yml`) runs every `tests/test_*.py` except `test_migration_perf.py` without libtorrent.

## Modules

| File | Role |
|---|---|
| `app.py` | Flask app, routes (`/api/search`, `/api/torrent/<ih>`, `/api/stats`, `/api/history`, `/api/version`…), CLI flags, startup |
| `crawler.py` | libtorrent session: DHT sampling (BEP 51), metadata probes, health probes (scrape + direct connection), records history points |
| `store.py` | The data store: columns + slots + WAL + checkpoint, health application, refresh schedule (`due()`), analytics, backfills |
| `colstore.py` | `COLUMNS`: hot fields as numpy arrays per document id; `state.bin` checkpoint (mmap copy-on-write; missing columns load as zeros) |
| `slots.py` | `health.bin`: 1 KiB slot per torrent = last 40 history entries + latest per-tracker breakdown (`Breakdowns.head()` reads only at/cs/cp/ci) |
| `packing.py` | Struct packing of history (`hh`) and breakdown (`hd`) |
| `records.py` | Health rules for one torrent as a dict: `STATES`, `REFRESH_INTERVAL`, `health_state`, `apply_health`, confirmed figures |
| `search.py` | Query parser/operators, filters, sorting, ranking, facets, related; works on whole columns |
| `segindex.py` | Log-structured inverted index on disk (`data/index/`) |
| `stats.py` | Persistent counters, history tiers (`raw` 10 s · 24 h, `m5` 5 min · 30 d), HyperLogLog, uptime runs / 30-day availability |
| `admin.py`, `hiderules.py`, `aimod.py`, `peers.py` | Admin panel API, hide rules, AI moderation (local llama.cpp model), peers per torrent |
| `memguard.py`, `memstat.py` | Memory budget enforcement and accounting |
| `metalog.py`, `jsonio.py`, `textutil.py`, `trackers.py` | Immutable metadata log, JSON helpers, text/categories, default trackers |
| `verify.py` | Independent pure-Python seeder verification (scrape, announce, DHT, handshakes) |
| `tools.py` | `info`, `upgrade`, `export-v3` maintenance commands |
| `migrate_es.py` | Import of ≤ 2.9 Spanish-format data |
| `demo.py` | Synthetic activity for `--demo` (uses the real Store) |
| `static/` | `common.js` (helpers `h()`, formatting, theme, version badge, **autoRefresh**, state labels), `app.js` (search + analytics), `torrent.js` (torrent page), `admin.js` (admin panel), `style.css` |

## Data directory (`data/`, never committed)

`meta.log` (immutable metadata), `names.dat`, `state.bin` (+`.prev`, column checkpoint; its JSON header carries extras such as
`conf_backfill`), `health-N.wal`, `health.bin` + `health.strings`, `index/`, `hashes.json(l)`, `hidden.json`, `stats.json`,
`history_raw.jsonl`, `history_m5.jsonl`, `nodes.json`, `blocklist.txt`, `hidden_rules.json`, `peers.jsonl` (IPs: personal data),
`ai.json`, `admin_secret.key` (secret). `history_h1.jsonl` belongs to ≤ 4.4 and is deleted.

## Health model (4.5)

- Every probe stores a per-source breakdown: each tracker's scrape (what it *claims*), DHT addresses, and the **direct
  connection** (`cs` seeders / `cp` leechers that accepted the connection, `ci` peers connected at all).
- Columns: `seeders`/`peers` = max across trackers (claims); `cseeds`/`cpeers`/`conf_at` = **reached by connecting** and when.
  A probe that reached nobody (`cs=cp=ci=0`) keeps confirmed figures younger than 24 h (`CONF_KEEP`).
- Public API/UI: `seeders`/`peers` = confirmed; `claimed_seeders`/`claimed_peers` = trackers (`records.confirmed_view`).
  Sorting, `seeders>`/`peers>` operators, min seeders, ranking, related, analytics top lists all use the confirmed columns.
- States (`records.STATES`, codes are stored: append new ones at the end): alive (`cseeds>0`, re-scan 6 h), weak (`cpeers>0`,
  12 h), claimed (trackers claim >0, nobody reached, 12 h), quiet (trackers 0/0, 6 h), dead (≥ 3 verified 0/0 scrapes ≥ 12 h
  apart and no seeder reached, 3 d), unknown (never measured, 30 min with backoff). `store.states()` is the vectorized twin of
  `records.health_state()`: keep both in step.
- Scan visibility: `checked_at` = last scan, `store.due()` = next; search results carry `checked_at`/`next_check_at`;
  `checked:24h|week|old|never|overdue` filter + facet; analytics `checks` = buckets, state × freshness matrix, coverage
  (ok / soon / overdue / never); counters `health_checks`, `health_checks_reached`; history points `chk` and `overdue`.
- Torrent page / API history: only the last 30 days of `hh` (`TORRENT_HISTORY_DAYS` in `app.py`); 6th field of an entry = `cs`.

## Analytics and uptime

- History ranges are capped at 30 days (`stats.HISTORY_MAX`); the UI range buttons go 15 min … 30 d.
- `life.runs` = `[[start, end], …]` ranges the service was running (a gap > `RUN_GAP` 120 s is a stop), pruned to 30 days;
  `runs_since` marks since when they are known (rebuilt from `m5`/`raw` history the first time). `uptime_30d()` gives
  `availability_30d`, `uptime_30d`, `window_30d`, `downtimes_30d`, `outages_30d`; the running session's range reaches "now".

## Frontend conventions

- Auto-refresh is global and **off by default**: `<select id="auto-refresh">` + `#refresh-now` in the header of every page,
  stored in `localStorage.autoRefresh`; each page registers one handler with `autoRefresh.set(fn)` (search re-runs silently
  keeping scroll and expanded rows and never while typing; analytics `loadStats`; torrent page repaints only the health cards;
  admin `window.onAdminRefresh`). Nothing else may poll on a timer.
- Results are a dense table (`resultsTable`/`resultRows` in `app.js`); expanded rows survive refreshes (`openRows`).
- Analytics cards are built once (`DEFS` in `app.js`) and repainted in place; kinds: line, bars, top, life, coverage, matrix.
- Same CSS variables for light and dark themes; compact overrides live at the end of `style.css`.
