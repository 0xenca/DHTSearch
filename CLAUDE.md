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
- **A new module, package file or static file goes into `REQUIRED_FILES` in `install.sh`** (block `# --- files`): the installer
  refuses an incomplete copy before changing anything, and `tests/test_install_files.py` fails until the list matches the repository
  (top-level `*.py`, `pyengine/*.py`, `static/*`, `requirements.txt`).
- **Memory must stay flat for years** (4.10): every collection that lives longer than one probe has a cap; in workers the cap
  is a TOTAL split by N (`shards.SHARED_CAPS`, `lru_max`, `worker_cfg`), never one full copy per worker. Workers must not
  import the web, the Store or numpy (`_start_process` hides `__main__.__file__` during spawn; `mem_diag()["heavy"]` must be 0).
  A worker recycle means a leak: find it, do not raise caps or the budget.
- Roll-back in `install.sh` (`on_exit` trap, `STAGE`): stopped → start again; copied → restore `<dir>.prev` (rsync `--checksum`) and
  start; converting → leave stopped; converted → start the new version; done → nothing. Keep `STAGE` updated if steps move.
- **Every `install.sh` option has an entry in `settings.SPEC`** (env `TS_*`, apply `live`/`restart`/`installer`) so it can be
  seen and changed in Admin → Settings; a new installer question needs its SPEC row, its `parse_panel` case and its precedence.
- Installer inputs: every value read from the installed unit goes through `trim()`/`unit_line()`/`unit_arg()` (CR and
  blanks removed) and every answer is validated **before** the first change to the system (user name, ports, sizes).
- Never commit `__pycache__/` or `*.pyc` (ignored in `.gitignore`).
- No dead code: remove functions/imports nothing calls (4.10.1 clean-up). Helpers only tests use say "used by tests" in their
  docstring; callbacks reached by name (`krpc` → `getattr(events, "dht_" + name)`, asyncio protocol methods) are not dead.
- Develop on the branch the session names; no pull requests unless asked.

## Running

```bash
pip install flask numpy regex          # + libtorrent>=2.0.9 for the real crawler (not needed by tests or demo)
python app.py --demo --port 8080       # synthetic data, no network: previews the whole UI
python app.py --selftest               # libtorrent alert/scrape self-test (needs libtorrent)
python tools.py info|upgrade --data DIR
for t in tests/test_*.py; do python "$t" || echo "FAIL $t"; done   # no network (127.0.0.1 only); test_migration_perf ~3 min
```
Chromium + Playwright are useful to screenshot `--demo` (search, `/#stats`, `/torrent/<ih>`, light/dark, mobile).
CI (`.github/workflows/tests.yml`) runs every `tests/test_*.py` except `test_migration_perf.py` without libtorrent.

## Modules

| File | Role |
|---|---|
| `app.py` | Flask app, routes (`/api/search`, `/api/torrent/<ih>`, `/api/stats`, `/api/history`, `/api/version`…), CLI flags, startup |
| `shards.py` | Multi-core (4.8): `ShardedCrawler` (coordinator thread in the main process, same interface as `Crawler`), `worker_main`, `RemoteStore` (store facade inside a worker), `Link` (batches/telemetry), `WorkerCrawler`, `auto_workers`/`resolve_workers`/`worker_cfg`/`node_shard` |
| `pyengine/` | Own engine (4.9, pure Python/asyncio, stdlib only): `bencode.py` (strict, bounded), `krpc.py` (DHT node, `Table`, `lookup`, BEP 42/51), `mse.py` (MSE/PE + RC4, `Stream`), `peerwire.py` (`Session`, `connect`, `accept`, ut_metadata, seeder bits), `trackers.py` (`Client`: batched UDP/HTTP scrape, UDP announce/stopped), `engine.py` (`OwnEngine`, `Job`, `extract`), `selftest.py` (127.0.0.1 checks + `FakeSeeder`/`SimpleJob`/`make_torrent` for tests) |
| `crawler.py` | libtorrent session: DHT sampling (BEP 51), metadata probes, health probes (scrape + direct connection), records history points; adaptive re-scan share, adaptive probe timeout, failure reasons, CPU brake |
| `scraper.py` | Batch scrape thread (BEP 15 UDP, 70 hashes/packet): pre-scrape of pending hashes (promotion to `prio`) and light scan of dead/quiet/unanswered torrents |
| `sysload.py` | `CpuMeter` (process CPU, cores from affinity + cgroup quota) and `LoopBrake` (crawler loop work → probe factor) |
| `store.py` | The data store: columns + slots + WAL + checkpoint, health application, refresh schedule (`due()`), analytics, backfills |
| `colstore.py` | `COLUMNS`: hot fields as numpy arrays per document id; `state.bin` checkpoint (mmap copy-on-write; missing columns load as zeros) |
| `slots.py` | `health.bin`: 1 KiB slot per torrent = last 40 history entries + latest per-tracker breakdown (`Breakdowns.head()` reads only at/cs/cp/ci) |
| `packing.py` | Struct packing of history (`hh`) and breakdown (`hd`) |
| `records.py` | Health rules for one torrent as a dict: `STATES`, `REFRESH_INTERVAL`, `health_state`, `apply_health`, confirmed figures |
| `search.py` | Query parser/operators, filters, sorting, ranking, facets, related; works on whole columns |
| `segindex.py` | Log-structured inverted index on disk (`data/index/`) |
| `stats.py` | Persistent counters, history tiers (`raw` 10 s · 24 h, `m5` 5 min · 30 d), HyperLogLog, uptime runs / 30-day availability |
| `admin.py`, `hiderules.py`, `aimod.py`, `peers.py` | Admin panel API (opened with Ctrl+Alt+A or `/#admin`) (incl. `/config`, `/config/reset`, `/password`, `/restart`), hide rules, AI moderation (local llama.cpp model), peers per torrent |
| `settings.py` | Panel settings: `SPEC` (type, range, group, apply, env, CLI dest), `check`/`consistency_problem`/`password_problem` (problems as values; the admin API returns these, never `str(exception)`) wrapped by `validate`/`check_consistency`/`set_password` (raise), `settings.json`, password hash, auto-tune log, `Manager` (effective values, live apply, update/reset, describe) |
| `advisor.py` | Suggestions, forecast, scaling table and auto-tune from a snapshot dict (pure functions + `Advisor.tick` called by the memory guard thread) |
| `memguard.py`, `memstat.py` | Memory budget enforcement and accounting |
| `metalog.py`, `jsonio.py`, `textutil.py`, `trackers.py` | Immutable metadata log, JSON helpers, text/categories, default trackers |
| `verify.py` | Independent pure-Python seeder verification (scrape, announce, DHT, handshakes) |
| `tools.py` | `info`, `upgrade`, `compact`, `settings`, `export-v3` maintenance commands |
| `compact.py` | Compaction (4.12): rewrites meta.log/names.dat/state.bin/health.bin/health.strings without deleted docs (`compact`), admin request file run at start (`request`, `run_if_requested`), last report |
| `migrate_es.py` | Import of ≤ 2.9 Spanish-format data |
| `demo.py` | Synthetic activity for `--demo` (uses the real Store) |
| `static/` | `common.js` (helpers `h()`, formatting, theme, version badge, **autoRefresh**, state labels), `app.js` (search + analytics), `torrent.js` (torrent page), `admin.js` (admin panel), `style.css` |

## Data directory (`data/`, never committed)

`meta.log` (immutable metadata), `names.dat`, `state.bin` (+`.prev`, column checkpoint; its JSON header carries extras such as
`conf_backfill`), `health-N.wal`, `health.bin` + `health.strings`, `index/`, `hashes.json(l)`, `hidden.json`, `stats.json`,
`history_raw.jsonl`, `history_m5.jsonl`, `nodes.json`, `blocklist.txt`, `hidden_rules.json`, `peers.jsonl` (IPs: personal data),
`ai.json`, `admin_secret.key` (secret), `settings.json` (panel settings), `admin_password.hash` (panel password, 0600),
`autotune.jsonl`, `dht_state.bin` (single process / worker 0) and `dht_state-<i>.bin` (worker i, 4.8), `dht_own-<i>.bin`
(own engine: bencoded node id + compact nodes; derived from `state_file` by replacing `dht_state`, never libtorrent's file).
`compact.request` (admin asked for a compaction; run by `app.main` before the Store opens), `compact.last.json` (last report),
`.compact/` and `.precompact/` (only while compacting: new files / old files until verified, the latter kept with `--keep`).
`history_h1.jsonl` belongs to ≤ 4.4 and is deleted.
WAL events: `h` health measurement, `c` checked_at only, `a` AI result, `l` light (batch-scrape) result.

## Health model (4.5)

- Every probe stores a per-source breakdown: each tracker's scrape (what it *claims*), DHT addresses, and the **direct
  connection** (`cs` seeders / `cp` leechers that accepted the connection, `ci` peers connected at all).
- Columns: `seeders`/`peers` = max across trackers (claims); `cseeds`/`cpeers`/`conf_at` = **reached by connecting** and when.
  A probe that reached nobody (`cs=cp=ci=0`) keeps confirmed figures younger than 24 h (`CONF_KEEP`).
- Public API/UI: `seeders`/`peers` = confirmed; `claimed_seeders`/`claimed_peers` = trackers (`records.confirmed_view`).
  Sorting, `seeders>`/`peers>` operators, min seeders, ranking, related, analytics top lists all use the confirmed columns.
- States (`records.STATES`, codes are stored: append new ones at the end): alive (`cseeds>0`, re-scan 6 h), weak (`cpeers>0`,
  12 h), claimed (trackers claim >0, nobody reached, 12 h, backed off by `miss`), quiet (trackers 0/0, 6 h, backed off by `miss`), dead (≥ 3 verified 0/0 scrapes ≥ 12 h
  apart and no seeder reached, 3 d), unknown (never measured, 30 min with backoff). `store.states()` is the vectorized twin of
  `records.health_state()`: keep both in step.
- Scan visibility: `checked_at` = last scan, `store.due()` = next; search results carry `checked_at`/`next_check_at`;
  `checked:24h|week|old|never|overdue` filter + facet; analytics `checks` = buckets, state × freshness matrix, coverage
  (ok / soon / overdue / never); counters `health_checks`, `health_checks_reached`; history points `chk` and `overdue`.
- Torrent page / API history: only the last 30 days of `hh` (`TORRENT_HISTORY_DAYS` in `app.py`); 6th field of an entry = `cs`.

## Re-scan scheduling (4.6)

- `miss` (uint8 column, also `rec["miss"]`): consecutive scans with `cs + cp == 0`, updated with every breakdown (`records.next_miss`,
  `store._apply`). `records.state_interval(state, miss)`: claimed/quiet (`BACKOFF_STATES`) ×2 per miss above 1, ≤ `BACKOFF_MAX` 3 d.
  `records.refresh_due_at` and the vectorized `store.due()` must stay identical (`tests/test_schedule.py` checks it).
  Scan base = `checked_at`, else `health_at` (`records.scan_base`): the batch scrape updates `health_at` but must never postpone scans.
- `store.scan_priority(docs, now)` = (now − due) / interval, +1 when `ann_at > checked_at`, ≥ `ANNOUNCE_MIN_GAP` 1 h since the scan
  and not alive/weak. `_due_refill` keeps the top 512 and counts `overdue_n`; `ann_at` is set in `add_hash` (indexed, src announce).
- Crawler: re-scan target = `max_probes_now()` × `records.adaptive_share(refresh_share, refresh_share_max, overdue_n, live_count)`
  (base at ≤ 2 % overdue, max at ≥ 20 %); `max_probes_now` = max_probes × mem_factor × brake.factor. Re-scans connect to
  `_known_peers` (announcers or seeders seen < 24 h, ≤ 8). Fetch timeout = `probe_timeout_now` (1.5 × p95 of the last 400
  successes, 30 s … `--probe-timeout`, fixed until 100). Failures: `fail_nopeers` / `fail_noconnect` / `fail_nometa`.
- Batch scrape (`scraper.py`): `store.prescrape_candidates` marks `HashState.ps` = 1 (asked), `prescrape_result` sets 2 and enqueues in
  `prio`; `store.light_candidates` walks the catalogue with a cursor (≤ 4 chunks per call, one lap at most, rests 5 min after an
  empty lap); `store.update_light` → `_apply_light` (claims, health_at, src; never history, confirmed figures or checked_at).
- `checks.demand_per_h` (Σ 3600 / interval), `rate_per_h`, `light_scans` in analytics; live: `refresh_share_now`, `refresh_target`,
  `max_probes_now`, `probe_timeout_now`, `cpu`, `cpu_pct`, `cpu_cores`, `loop_ms`, `cpu_brake`, `batch_scrape`.
- Installer sizing (`detect_cores`, `suggest_sizing`, `in_range` between the `# --- sizing` markers, tested by
  `tests/test_install_sizing.py`): probes 125×cores (150–600×W, ≤ budget MB), attempts/s 40×cores (30–300×W), connections 3×budget
  (3000–6000×W), W = workers (4.8). On updates the unit's current values win; the summary warns when they are below the suggestion.

## Analytics and uptime

- History gauges include `cpu`, `cpu_cores`, `loop_ms` (4.6); Indexing cards "Metadata success by queue", "Time until the metadata
  arrived", "Why probes end without metadata" read cumulative counters (`probes_X`, `metadata_ok_X`, `meta_t_*`, `fail_*`).
- History ranges are capped at 30 days (`stats.HISTORY_MAX`); the UI range buttons go 15 min … 30 d.
- `life.runs` = `[[start, end], …]` ranges the service was running (a gap > `RUN_GAP` 120 s is a stop), pruned to 30 days;
  `runs_since` marks since when they are known (rebuilt from `m5`/`raw` history the first time). `uptime_30d()` gives
  `availability_30d`, `uptime_30d`, `window_30d`, `downtimes_30d`, `outages_30d`; the running session's range reaches "now".

## Admin settings, advice and auto-tune (4.7)

- Precedence: service = panel (`data/settings.json`) > command line; installer = `TS_*` > panel > unit > suggested. `app.main` applies
  the panel over `args` right after parsing (`SET.unit_values` keeps the unit's values for "reset" and the source column). A busy
  panel web port falls back to the unit's (`_can_listen`, note in the panel). After writing the unit, `install.sh` runs
  `tools.py settings reset` for the keys it manages (the unit carries them) and `clear-password` when a new password was given.
- Apply: `live` via `Manager.apply_live` (crawler `apply_setting`, store `queue_max`, guard budget, `scraper_pps` hook),
  `restart` (pending until restart; `/api/admin/restart` only under systemd: SIGUSR1 → exit 75 → `Restart=on-failure`),
  `installer` (AI port/threads). `Manager.update` validates everything before saving anything. `mem_budget` ≤ half the memory limit.
- Password: `admin_password.hash` (PBKDF2) wins over `TS_ADMIN_PASSWORD`; `admin._set_password_state` derives the session tag from it,
  so a change ends every other session (the changing one gets the new tag).
- Advisor: `measures` (1 h / 24 h history: `chk`, `torrents`, `cpu`, `loop_ms`, `rprobes`, `mem_mb`, `overdue`), `suggest` (keyed and
  `safe` → auto-tune may apply), `advice` (warnings, no key), `forecast`, `scaling` (2/4/8 cores, `suggest_sizing` = install.sh's,
  `tests/test_advisor.py` checks parity; per worker since 4.8). Auto-tune: `AUTOTUNE_GAP` 30 min, one safe step (step downs first), undo within
  `UNDO_WINDOW` when the brake or guard trips, then `UNDO_COOLOFF` 6 h before raising that key again.
- History gauges `mem_mb` and `rprobes` (4.7) feed the memory trend and the measured scans per slot.
- Admin UI: sub-tabs (`SUBTABS`, `localStorage.admSub`); only the visible one loads/refreshes; settings refresh is skipped while the form has
  unsaved edits (`CFG.dirty`).

## Worker processes (4.8, `shards.py`)

- `app.py`: `n = resolve_workers(args.workers, cores, budget)`; n ≤ 1 → `crawler.Crawler` (unchanged, used by tests/demo/small hosts),
  else `ShardedCrawler(store, ccfg, n)`. Auto = `clamp(cores − 1, 1, 8)` and ≤ budget_mb // 150 (`MB_PER_WORKER`); setting `workers` 0–16.
- Processes use the **spawn** context + `Pipe`. Workers never import the Store or numpy. Worker i: port `port + i`, `state_file`
  `dht_state-i.bin` (worker 0: `dht_state.bin`), `SPLIT_KEYS` (`connection_speed`, `connections_limit`, `sample_qps`, `max_probes`) split /N,
  `alert_wait_ms` 100. BEP 51 nodes sharded by `crc32(addr) % N` (`WorkerCrawler._add_node`); seed nodes sent sharded at spawn.
- **Engine contract** (what a worker runs, `ENGINES` or "module:Class"): `Engine(store, cfg)` with `run`, `stop`, `_start_job(ih, kind)`,
  `jobs`, `live`, `tracker_stats`, `brake`, `apply_setting`, `set_memory_pressure`, `snapshot`; it must call `self._tick(now)` every loop
  iteration (the worker sets it to `Link.tick`). `crawler.Crawler` satisfies it; `tests/fake_engine.py` is a minimal one.
- `RemoteStore` turns every store write into an ordered event: `h` add_hash (LRU dedup: only 1st and 2nd sighting travel, later ones are
  counted as `hash_events`), `m` save_torrent, `u` update_health, `f` mark_failed, `d` defer_refresh, `n` note_node, `p` note_peer,
  `P` peers.note. Reads return what the job carried (`hp` known peers) or None.
- Messages main → worker: `jobs` [(ih, kind, peers)], `cfg`, `mem`, `q` (length of the main `other` queue: BEP 51 back-pressure), `stop`.
  Worker → main: `b` batches (ev, cnt deltas, ended, aborted, traffic, live every `LIVE_S` 2 s, trk) every `FLUSH_S` 0.2 s, `bye`.
- Coordinator (`ShardedCrawler.run`): `_apply` (events to the Store; `P` with src a/d only when the ih is in flight or indexed), `_fill`
  (global `_fill_probes` logic every `FILL_S`; per-worker cap = split(max_probes_now, alive) × worker cpu_brake; own `dispatch` brake),
  `_aggregate` (sums; CPU = own + workers; loop = max; mem = own + `child_mem_mb()`), `_record_point` via `crawler.history_point`.
- A dead worker: in-flight fetch probes → `Store.requeue_probe` (status probing → pending, front of the queue, `probes_requeued`),
  restart after 5 s doubling to 300 s (`worker_restarts`). `stop()` blocks ≤ 60 s while workers save their DHT state, then kills.
- `memguard.check` adds `crawler.child_mem_mb()`. Gauges `workers`, `dispatch_ms`. `live.workers` = per-worker rows (port, alive,
  restarts, dht_nodes, probes, cpu, loop_ms, rx/tx, incoming, mem_mb, error) for the Analytics "Crawler processes" card.
- Sizing per worker (bash `suggest_sizing CORES MEM [W]`, `auto_workers CORES MEM`; Python `advisor.suggest_sizing(cores, budget, workers)`):
  probes `clamp(125·cores, 150, 600·W)` ≤ budget, attempts/s `clamp(40·cores, 30, 300·W)`, connections `clamp(3·budget, 3000, 6000·W)`.
  `install.sh` validates the DHT range (≤ 65535, not the web/AI port, UDP free) and opens it (ufw `a:b`, firewalld `a-b`).
- Tests: `tests/test_shards.py` runs 3 real worker processes with `tests/fake_engine.py` (ports 7000–7002, no network).
- Memory (4.10): `worker_cfg` adds the shared caps (`SHARED_CAPS`: `nodes_max` 30 000, `dht_max_torrents` 1000, `alert_queue_size`
  2000 split /N with minimums; `dht_max_peers` per torrent) and `lru_max` (`LRU_MAX // N`, ≥ `LRU_MIN`); `_LRU` keys are 20 bytes.
  `Link.tick` drops `hp`/`peers.known` once a probe started; a `mem` level ≥ 1 makes the worker `gc.collect()` + `trim()`.
  Telemetry `live.diag` = `mem_diag(eng, store, link)` (+ engine `mem_diag()`), logged every `DIAG_S` 600 s as `w<i> … memory:`.
  Recycling: `set_memory_budget` (called by `MemGuard.check` with the effective budget) → `worker_cap_mb` = (budget ×
  `BUDGET_SHARE` − main) / N ≥ `WORKER_CAP_MIN`; `_check_memory` (every `LIVE_S`) → `_recycle` after `RECYCLE_OVER` readings or the
  biggest at critical, ≤ 1 per `RECYCLE_GAP`; `_lost` restarts a recycled worker at once (not counted in `restarts`), kill after
  `RECYCLE_STOP_WAIT`. Counter `worker_recycles`; rows carry `recycles`, `cap_mb`.
- Memory trend (4.10.1): `Link.periodic_trim` (every `TRIM_S` 60 s in `flush`: `gc.collect()` + `trim()`, RssAnon before/after →
  diag `trim_last_kb`, `trim_freed_mb`, `gc_objects`). `crawler.LT_MEM_METRICS` (session counters copied to `lt_gauges` in
  `_on_session_stats`) go into `Crawler.mem_diag` as `lt_*`. Coordinator `_mem_trend` (every `LIVE_S`, one sample per `TREND_S`,
  `TREND_N` = 1 h; `Worker.finished` counts ended probes, reset with `trend` on spawn) → `w.mb_h` (after `TREND_MIN_S`), live
  `workers_mb_h`, `kb_per_probe` (≥ 100 probes), `trim_freed_mb`; `/api/stats` `memory.*` via `app._workers_trend`. Rows carry
  `mb_h`, `finished`, `diag` = `_public_diag` (numbers only: **mem_diag must hold counts only, never addresses or hashes**: it is
  public). UI: "MB/h" column, diag in the memory cell's title. `advisor.memory_verdict` also flags workers up ≥ `TREND_UPTIME_H`
  whose summed `mb_h` > `LEAK_MB_H` × budget, citing `kb_per_probe`.
- `MemGuard`: anon = max(main + workers, service cgroup anon) under systemd (`INVOCATION_ID`); `effective_mb()` = min(budget,
  `LIMIT_SHARE` 0.85 × MemoryMax); `levels` deque (24 h) → `high_share_24h`. Budget ≤ `settings.max_budget(container)` = 60 %
  (−768 MB with local AI), same as bash `max_budget` (`test_install_sizing` checks parity); `memory_limit_mb(skip_own=True)` =
  container memory without the service's own limit (panel limit, advisor `mem_limit_mb`).
- `advisor.memory_verdict`: leak (any recycle, workers' hourly growth, or 8 h slope > `LEAK_MB_H` × budget per hour) vs ram (guard high > 10 % of 24 h or
  worker cap < `WORKER_MB_TYPICAL`) vs ok; a leak suppresses the "Larger memory budget" suggestion.

## Own engine (4.9, `pyengine/`)

- Setting `engine` (`settings.CHOICES`: libtorrent | own | mixed; str with choices → `<select>` in the panel; restart; `--engine`,
  `TS_ENGINE`, installer question + `parse_panel` + `--engine` in the unit). `app.py` uses `ShardedCrawler` whenever engine ≠ libtorrent
  (own only runs in workers; libtorrent not required for `own`). `shards.engine_of(setting, i)`: mixed → odd workers own;
  `resolve_workers(…, engine)` gives ≥ 2 for mixed; "module:Class" strings pass through (tests). `shards.ENGINES["own"]` =
  `pyengine.engine:OwnEngine`.
- `OwnEngine` is a `threading.Thread` subclass (do not name methods like Thread internals: `_bootstrap`, `_stop`… → `_dht_bootstrap`).
  `run()` = `asyncio.run(_main)`: UDP DHT node on `port`, tracker UDP socket (ephemeral), TCP server on `port`; every `TICK` 0.05 s:
  `_service_jobs`, `_connect_round` (token bucket `connection_speed`/s, `connections_limit` × mem factor, ≤ `JOB_CONNS` 12 open and
  `JOB_ATTEMPTS` 100 per probe, round-robin), `_flush_scrapes`, `_sample_nodes`, `self._tick(now)`; loop work + event-loop lag feed
  the `LoopBrake`. Constants shared with `crawler.py` are copied (importing crawler would load libtorrent): keep them in step.
- Job rules mirror `Crawler`: fetch timeout `probe_timeout_now`, refresh `finish_at = start + refresh_window`, metadata →
  `finish_at` 1/4/`health_window` s, `nopeer_giveup`, `_fail_reason`, `meta_t_*`, one re-lookup after `RELOOKUP_S` without candidates.
  Peers are keyed by (ip, port); `cs` = seeders, `cp` = reached − seeders, `ci` = reached (distinct during the probe). Roles are decided
  at the end (`Session.seeder(num_pieces)`: have_all, full bitfield, lazy bitfield + have; without metadata `looks_seed_bits`).
  ≤ `META_FETCHERS` 2 sessions fetch metadata at once; `Job.release` closes a session once its role is known.
- Candidates: `hash_peers` (fetch, `direct_connects`), `store.peers.peers_of` = known peers sent with a re-scan (`known_connects`),
  DHT values (≤ 60, `dht_connects`, `P` src d), UDP tracker announce peers, announce_peer to our node for a running probe (front).
- DHT node: answers queries (rate cap `IN_QPS_MAX`), stores announced peers (≤ 2000 torrents × 100), token = sha1(secret+ip)[:8]
  rotated 5 min (HMAC-SHA256 since 4.10.2; MSE keeps SHA-1: the protocol mandates it); events `dht_get_peers` → add_hash get_peers, `dht_announce` → add_hash announce + note_peer + `P` src a,
  `dht_node` → `_add_node` (sharded with `node_shard`), `dht_query_in` (unsolicited = incoming), `dht_external_ip` (10 DISTINCT
  voters; then BEP 42 id and table rebuild). Incoming (`live.incoming_connections`) = TCP in + unsolicited DHT queries.
- peerwire `connect` always closes its socket and calls `job.on_closed` (also when cancelled at job end); MSE first then plain once
  (`encryption` cfg: prefer | plain | require). `Stream.read_exactly` is safe to time out and retry (partial data stays buffered).
- Per-engine counters (coordinator `_apply`/`_fill`): `eng_<lt|own>_` + `ENGINE_COUNTERS` (metadata_ok, fail_*, probe_nopeers,
  meta_t_*), `probes_fetch`/`probes_refresh`, `scans`, `scans_reached`, `scans_seeded`, `seeds_reached`; `live.engines` = per engine
  {workers, cpu, probes, dht_nodes, rx/tx, mem_mb, incoming}. Analytics card `engines` (`enginesTable`); advisor
  `engine_comparison` (≥ 500 finished fetches each, ≥ 10 points apart).
- Tests: `tests/test_pyengine.py` (localhost only: fake seeders, fake UDP tracker, extra DHT nodes, engine thread with a
  `RemoteStore`, and a `ShardedCrawler` with engine own + real Store finding the seeder through the DHT). `--selftest` runs
  `pyengine.selftest.run()` first.

## Dead-torrent purge and compaction (4.12)

- Column `alive_at` (uint32, last COLUMNS entry) = last sign of life: `_ingest` (max(indexed, last_seen)), `add_hash` on an indexed doc
  (DHT sighting / announce), `_apply` when seeders/peers claimed > 0 or the detail has `cs`/`cp`/`ci`/`dht` > 0, `_apply_light` with
  claims > 0. `conf_at` alone is NOT life (empty probes set it). Backfill: `_backfill_alive_columns` (vectorized max of `seed_ok_at`,
  `last_seen`, `ann_at`, `indexed_at`, `conf_at` where cseeds+cpeers > 0, `health_at` where seeders+peers > 0) after replay, then
  `backfill_alive` reads `Breakdowns.life_at(d)` from `health.bin`; flag `alive_backfill` in the state.bin header (`tools.py upgrade`
  or the background backfill thread). **Nothing is purged until it is set.**
- `Store.dead_candidates(days, now)`: live, `alive_at` and `indexed_at` older than `days`, `checked_at > alive_at`, `miss ≥ DEAD_MISS` 3.
  `purge_dead` (from `maintenance()`, every `PURGE_EVERY` 24 h, first `PURGE_FIRST` 1 h after start) deletes in `PURGE_BATCH` 5000 under
  the lock like `Store.delete` (meta `d` record + `F_DELETED`), counter `dead_purged`. Setting `purge_dead_days` (0 = never, else ≥ 14,
  live, `--purge-dead-days`, `TS_PURGE_DEAD_DAYS`, installer question + `parse_panel`, `PANEL_KEYS`).
- `compact.compact(data_dir, keep)`: restores an interrupted `.precompact` first; opens the Store (no indexing/session), checkpoints;
  "nothing to compact" without deleted docs; needs free disk = size × live share + 64 MB; copies raw meta records (`iterate(decode=False)`
  + `MetaLog.append_raw`), names, non-empty 1 KiB health slots + `health.strings`, columns via memmap scratch arrays and `Columns.save`
  (extras keep `conf_backfill`/`alive_backfill`); swaps files inside the data dir (old ones + WALs → `.precompact`); verifies with a new
  Store that `live_count` matches; any failure removes the new files (`REPLACED` + `MOVED_ONLY`) and restores. The index is rebuilt.
- Admin: `GET /api/admin/compact` (estimate: deleted, reclaim_bytes, last report, requested, systemd), `POST` writes the request and
  restarts (`_restart_soon`, systemd only). Overview card `#adm-disk`. `tools.py compact --data DIR [--keep]` (refuses while running).
  `install.sh` offers it when ≥ 10 % deleted (`TS_COMPACT`, one-shot like `TS_BACKUP`: no SPEC row), STAGE converting → converted.
- Tests: `tests/test_purge.py`, `tests/test_compact.py`.

## Frontend conventions

- Auto-refresh is global and **off by default**: `<select id="auto-refresh">` + `#refresh-now` in the header of every page,
  stored in `localStorage.autoRefresh`; each page registers one handler with `autoRefresh.set(fn)` (search re-runs silently
  keeping scroll and expanded rows and never while typing; analytics `loadStats`; torrent page repaints only the health cards;
  admin `window.onAdminRefresh`). Nothing else may poll on a timer.
- Admin panel styles: `.adm-tabs`, `.adm-sg` + `.sev` (bad/warn/info), `.adm-fc`, `.adm-scale`, `.adm-set`, `.adm-help` (`<details>`).
- Layout (4.11): full width (no `max-width` on `main`; `--pad`), one header bar with the search form inside (`#search-form` in
  `.top`; hidden on the analytics/admin tabs via `body[data-tab]`, set by `setTab`; torrent.html has a plain GET form to `/?q=`),
  `--top-h` = header height (ResizeObserver in common.js) for sticky table heads/toolbars. Search view: `.slayout` = `#facets`
  side bar (≥ 1200 px, `:has()`) + `.smain` (summary, results, pager); ≤ 860 px the facets fold behind `#refine-toggle`.
  One stylesheet, rules grouped by page; no override blocks at the end. Admin settings: one `table.adm-set` per group in `.adm-setgrid`.
- Admin access: Ctrl+Alt+A or the URL `/#admin` (phones): `setTab("admin")` without a session calls `window.askAdmin` (= `openLogin`),
  admin.js opens the dialog when `/api/admin/me` says no session and the hash was `#admin`; torrent.html sends `#admin` to `/#admin`.
  Nothing visible advertises the panel.
- Results are a dense table (`resultsTable`/`resultRows` in `app.js`); expanded rows survive refreshes (`openRows`).
- Analytics cards are built once (`DEFS` in `app.js`) and repainted in place; kinds: line, bars, top, life, coverage, matrix.
- Same CSS variables for light and dark themes; compact overrides live at the end of `style.css`.
