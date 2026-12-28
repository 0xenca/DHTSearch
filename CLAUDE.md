# CLAUDE.md — working notes for this repository

DHT Search: a BitTorrent DHT crawler (own pure-Python engine, `pyengine/`; no libtorrent since 5.0) that indexes torrent metadata, measures the health of every swarm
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
- `install.sh` makes no backup of `data/` and does not ask (5.11): backups are made at VM level. Its `data.bak*` excludes stay: they
  protect the copies made by older versions.
- Installer inputs: every value read from the installed unit goes through `trim()`/`unit_line()`/`unit_arg()` (CR and
  blanks removed) and every answer is validated **before** the first change to the system (user name, ports, sizes).
- Never commit `__pycache__/` or `*.pyc` (ignored in `.gitignore`).
- No dead code: remove functions/imports nothing calls (4.10.1 clean-up). Helpers only tests use say "used by tests" in their
  docstring; callbacks reached by name (`krpc` → `getattr(events, "dht_" + name)`, asyncio protocol methods) are not dead.
- Develop on the branch the session names; no pull requests unless asked.
- **`tests/test_static.py` must pass** (5.2.1, after 5.2.0 shipped a `NameError` at start): every global a function reads is
  defined/imported/builtin, `from <own module> import X` and `<own module>.attr` exist. Ask the user to run at least this one
  before a deploy when the full suite is not run.

## Running

```bash
pip install -r requirements.txt        # flask numpy regex: the crawler engine is stdlib only
python app.py --demo --port 8080       # synthetic data, no network: previews the whole UI
python app.py --selftest               # engine self-test on 127.0.0.1 (pyengine.selftest: MSE, DHT, metadata, uTP, PEX)
python tools.py info|upgrade --data DIR
for t in tests/test_*.py; do python "$t" || echo "FAIL $t"; done   # no network (127.0.0.1 only); test_migration_perf ~3 min
python tests/test_static.py            # seconds: undefined globals, missing own-module imports/attributes (nothing imported)
```
Chromium + Playwright screenshot `--demo` (`node docs/screenshots.js`: home, results, torrent page, stats, dark, mobile, admin).
CI (`.github/workflows/tests.yml`) installs `requirements.txt` and runs every `tests/test_*.py` except `test_migration_perf.py`.

## Modules

| File | Role |
|---|---|
| `app.py` | Flask app, routes (`/api/search`, `/api/torrent/<ih>`, `/api/stats`, `/api/history`, `/api/version`…), CLI flags, startup |
| `shards.py` | The crawler (always, since 5.0): `ShardedCrawler` (coordinator thread in the main process: probe filling, adaptive share, telemetry, history points), `worker_main`, `RemoteStore` (store facade inside a worker), `Link` (batches/telemetry), `auto_workers`/`resolve_workers`/`worker_cfg`/`node_shard`, `is_global`/`known_peers`/`history_point` |
| `pyengine/` | The crawler engine (4.9; the only one since 5.0; pure Python/asyncio, stdlib only): `bencode.py` (strict, bounded), `krpc.py` (DHT node, `Table`, `lookup`, BEP 42/51, uTP dispatch), `utp.py` (BEP 29: `Mux`, `UtpConn`, `listen`), `mse.py` (MSE/PE + RC4, `Stream`), `peerwire.py` (`Session`, `connect` (uTP/TCP race), `accept`, ut_metadata, ut_pex, seeder bits), `trackers.py` (`Client`: batched UDP/HTTP scrape, UDP announce/stopped), `engine.py` (`OwnEngine`, `Job`, `extract`), `selftest.py` (127.0.0.1 checks + `FakeSeeder`/`SimpleJob`/`make_torrent` for tests) |
| `scraper.py` | Batch scrape thread (BEP 15 UDP, 70 hashes/packet): pre-scrape of pending hashes (promotion to `prio`) and light scan of dead/quiet/unanswered torrents; escalating rests, `healthy()` pool for magnets, `refresh_trackers()`, `test_tracker(url, ih)` (admin Test button) |
| `sysload.py` | `CpuMeter` (process CPU, cores from affinity + cgroup quota) and `LoopBrake` (crawler loop work → probe factor) |
| `store.py` | The data store: columns + slots + WAL + checkpoint, health application, refresh schedule (`due()`), analytics, backfills |
| `colstore.py` | `COLUMNS`: hot fields as numpy arrays per document id; `state.bin` checkpoint (mmap copy-on-write; missing columns load as zeros) |
| `slots.py` | `health.bin`: 1 KiB slot per torrent = last 40 history entries + latest per-tracker breakdown (`Breakdowns.head()` reads only at/cs/cp/ci) |
| `packing.py` | Struct packing of history (`hh`) and breakdown (`hd`) |
| `records.py` | Health rules for one torrent as a dict: `STATES`, `REFRESH_INTERVAL` (+ `set_intervals`/`intervals_h`, 5.6 settings), `health_state`, `apply_health`, confirmed figures |
| `search.py` | Query parser/operators, filters, sorting, ranking, facets, related; works on whole columns |
| `segindex.py` | Log-structured inverted index on disk (`data/index/`) |
| `stats.py` | Persistent counters, history tiers (`raw` 10 s · 24 h, `m5` 5 min · 30 d), HyperLogLog, uptime runs / 30-day availability, last-30-days totals (`window_30d`, 5.5) |
| `admin.py`, `hiderules.py`, `aimod.py`, `peers.py` | Admin panel API (opened with Ctrl+Alt+A or `/#admin`) (incl. `/config`, `/config/reset`, `/password`, `/restart`, `/trackers`, `/trackers/test`; `restart_soon()` shared with the automatic compaction), hide rules, AI moderation (local llama.cpp model), peers per torrent |
| `settings.py` | Panel settings: `SPEC` (type, range, group, apply, env, CLI dest), `check`/`consistency_problem`/`password_problem` (problems as values; the admin API returns these, never `str(exception)`) wrapped by `validate`/`check_consistency`/`set_password` (raise), `settings.json`, password hash, auto-tune log, `Manager` (effective values, live apply, update/reset, describe) |
| `advisor.py` | Suggestions, forecast, scaling table and auto-tune from a snapshot dict (pure functions + `Advisor.tick` called by the memory guard thread) |
| `memguard.py`, `memstat.py` | Memory budget enforcement and accounting |
| `metalog.py`, `jsonio.py`, `textutil.py`, `trackers.py` | Immutable metadata log, JSON helpers, text/categories + `magnet_trackers` (pool set by `set_magnet_trackers`), default trackers + `DHT_SCRAPE_URL`, `tracker_problem`, `load_trackers_file`, `report` (admin Trackers rows) |
| `verify.py` | Independent pure-Python seeder verification (scrape, announce, DHT, handshakes) |
| `tools.py` | `info`, `upgrade`, `compact`, `settings`, `export-v3` maintenance commands |
| `compact.py` | Compaction (4.12): rewrites meta.log/names.dat/state.bin/health.bin/health.strings without deleted docs (`compact`), admin/auto request file run at start (`request(by=)`, `run_if_requested`), last report; automatic decision `auto_due`/`next_window` (5.2) |
| `graves.py` | Tombstones (5.2): `Graves` (`add`, `get`, `count`, `merge`, `disk_bytes`), immutable sorted segments in `data/graves/`, mmap + bisection |
| `rulescan.py` | What the hide rules hide (5.12): `HiddenRules` (`store.hidden`): matches per rule, background pass over past torrents, `hidden.bin`, preview |
| `failmem.py` | Failed hashes remembered compactly (5.10): `FailedMemory` (Bloom filter per time slice, fixed memory) |
| `migrate_es.py` | Import of ≤ 2.9 Spanish-format data |
| `demo.py` | Synthetic activity for `--demo` (uses the real Store) |
| `static/` | Web interface (5.1, no build step): `i18n.js` (5.16: languages, loaded in `<head>`), `i18n-admin.js` (5.17: Spanish of the panel), `core.js` (helpers, formats, icons, components `UI.*`, `Layers`, `plot`, `attachSuggest`, theme, version, **autoRefresh**), `search.js` (tab router + home + results + filters), `stats.js` (analytics), `torrent.js` (torrent page), `admin.js` (admin console), `ui.css` (the design system), `logo.svg`, `favicon.svg`, `index.html`, `torrent.html` |
| `docs/` | README images (`docs/img/*.png`, `banner.svg`) and `screenshots.js` (Playwright on `--demo`); not copied by `install.sh` |

## Data directory (`data/`, never committed)

`meta.log` (immutable metadata), `names.dat`, `state.bin` (+`.prev`, column checkpoint; its JSON header carries extras such as
`conf_backfill`), `health-N.wal`, `health.bin` + `health.strings`, `index/`, `hashes.json(l)`, `hidden.bin` (≤ 5.11 `hidden.json`), `stats.json`,
`history_raw.jsonl`, `history_m5.jsonl`, `nodes.json`, `blocklist.txt`, `hidden_rules.json`, `peers.jsonl` (IPs: personal data),
`ai.json`, `admin_secret.key` (secret), `settings.json` (panel settings), `admin_password.hash` (panel password, 0600),
`autotune.jsonl`, `dht_own.bin` (worker 0) / `dht_own-<i>.bin` (worker i): bencoded node id + compact nodes; `worker_cfg` still names
`state_file` `dht_state[-i].bin` and the engine replaces `dht_state` by `dht_own`. libtorrent's `dht_state*.bin` (≤ 4.12) are deleted by
`tools.py upgrade` (`libtorrent_state_removed`).
`compact.request` (JSON `{at, by: admin|auto}`, an old bare number still reads; run by `app.main` before the Store opens), `compact.last.json`
(last report or failed attempt, with `at`/`by`: the automatic compaction's 7-day gap reads it), `graves/` (tombstones, `seg-<ms>-<pid>-<seq>.bin`;
`.tmp` left by a crash removed at start, an unreadable segment renamed `.broken`), `trackers.txt` (optional list, one URL per line),
`.compact/` and `.precompact/` (only while compacting: new files / old files until verified, the latter kept with `--keep`).
`history_h1.jsonl` belongs to ≤ 4.4 and is deleted.
WAL events: `h` health measurement, `c` checked_at only, `a` AI result, `l` light (batch-scrape) result.

## Health model (4.5)

- Every probe stores a per-source breakdown: each tracker's scrape (what it *claims*), DHT addresses, and the **direct
  connection** (`cs` seeders / `cp` leechers that accepted the connection, `ci` peers connected at all).
- Columns: `seeders`/`peers` = max across trackers (claims); `cseeds`/`cpeers`/`conf_at` = **reached by connecting** and when.
  A probe that reached nobody (`cs=cp=ci=0`) keeps confirmed figures younger than 24 h (`CONF_KEEP`).
- Public API/UI: `seeders`/`peers` = confirmed; `claimed_seeders`/`claimed_peers` = DHT estimate / trackers (`records.confirmed_view`).
  5.2: the BEP 33 estimate is a pseudo-tracker entry `{"u": "dht:bep33", "s", "l"}` in the breakdown `tr` (`trackers.DHT_SCRAPE_URL`; no
  format change); the UI calls it "DHT estimate (BEP 33)" and claims "DHT / trackers claim". `magnet_trackers` skips it.
  Sorting, `seeders>`/`peers>` operators, min seeders, ranking, related, analytics top lists all use the confirmed columns.
- States (`records.STATES`, codes are stored: append new ones at the end; DHT first since 5.2): unknown (src none and no `conf_at`, 30 min
  with backoff), alive (`cseeds>0`, re-scan 6 h), weak (`cpeers>0`, 12 h), claimed (`seeders`/`peers` > 0 = DHT estimate or trackers,
  nobody reached, 12 h, backed off by `miss`), dead (`now − alive_at ≥ DEAD_AFTER` 7 d, `checked_at > alive_at`, `miss ≥ DEAD_MISS` 3;
  3 d), else quiet (6 h, backed off by `miss`). `records.health_state(rec, now)` and the vectorized `store.states(docs, now=None)` must
  stay identical (`tests/test_schedule.py`). The ≤ 5.1 dead flag bit (colstore bit 4) and `DEAD_MIN_*`/`dead_streak_entry` are gone;
  `store.unanswered_run(hh)` only counts the unanswered run for unknown's backoff.
- Scan visibility: `checked_at` = last scan, `store.due()` = next; search results carry `checked_at`/`next_check_at`;
  `checked:24h|week|old|never|overdue` filter + facet; analytics `checks` = buckets, state × freshness matrix, coverage
  (ok / soon / overdue / never); counters `health_checks`, `health_checks_reached`; history points `chk` and `overdue`.
- Intervals are settings (5.6, group *Re-scan intervals*): `scan_alive_h` 6, `scan_weak_h` 12, `scan_quiet_h` 6, `scan_claimed_h` 12,
  `scan_dead_h` 72, `scan_backoff_max_h` 72 (live, hook `store` → `Store.set_intervals` → `records.set_intervals`, which mutates
  `REFRESH_INTERVAL` in place and sets `records.BACKOFF_MAX`; `store.due` reads `records.BACKOFF_MAX` at call time: never import it
  by value). `app.main` applies them at start (`SCAN_KEYS`). `analytics.checks.intervals_h`; UI texts read it (no fixed "6 h" in UI).
  The numbers in this section are the defaults.
- Torrent page / API history: only the last 30 days of `hh` (`TORRENT_HISTORY_DAYS` in `app.py`); 6th field of an entry = `cs`.

## Re-scan scheduling (4.6)

- `miss` (uint8 column, also `rec["miss"]`): consecutive scans with `cs + cp == 0`, updated with every breakdown (`records.next_miss`,
  `store._apply`). `records.state_interval(state, miss)`: claimed/quiet (`BACKOFF_STATES`) ×2 per miss above 1, ≤ `BACKOFF_MAX` 3 d.
  `records.refresh_due_at` and the vectorized `store.due()` must stay identical (`tests/test_schedule.py` checks it).
  Scan base = `checked_at`, else `health_at` (`records.scan_base`): the batch scrape updates `health_at` but must never postpone scans.
- Re-scan supply (5.3): `_due_refill` lines up the `rescan_batch` (2048) most overdue docs, at most one pass per `rescan_refill_s` (5 s);
  `next_refresh` records the doc in `_due_out` {doc: handed_at} and passes leave those out (`_out_docs`, sorted array + `np.isin`) until
  `update_health`, `defer_refresh` or `RESCAN_OUT_TTL` 900 s (≤ `RESCAN_OUT_MAX`). Running ones still count in `overdue_n`. Settings
  `rescan_batch`/`rescan_refill_s` (live → `Store.set_rescan`, which also starts the next pass at once; CLI `--rescan-batch`,
  `--rescan-refill-s`; no `TS_*`). Live (`rescan_stats()`, added by `ShardedCrawler._fill` and the demo): `rescan_lined_up`,
  `rescan_out`, `rescan_batch`, `rescan_refill_s`, `rescan_pass_ms`, `rescan_pass_picked`. Advisor `rescan_batch` ×2 when running <
  80 % of the target, the last pass was full and is used up, ≥ 2 % overdue for 24 h (safe while a pass < 500 ms). Before 5.3: 512
  fixed and running ones kept in the list → re-scans capped below ~512.
- `store.scan_priority(docs, now)` = (now − due) / interval, +1 when `ann_at > checked_at`, ≥ `ANNOUNCE_MIN_GAP` 1 h since the scan
  and not alive/weak. `_due_refill` keeps the top `rescan_batch` and counts `overdue_n`; `ann_at` is set in `add_hash` (indexed, src announce).
- Coordinator (`ShardedCrawler`): re-scan target = `max_probes_now()` × `records.adaptive_share(refresh_share, refresh_share_max, overdue_n, live_count)`
  (base at ≤ 2 % overdue, max at ≥ 20 %); `max_probes_now` = max_probes × mem_factor × brake.factor. Re-scans connect to
  `shards.known_peers` (announcers or seeders seen < 24 h, ≤ `KNOWN_CONNECT_MAX` 8). Fetch timeout = engine `probe_timeout_now` (1.5 × p95
  of the last 400 successes, 30 s … `--probe-timeout`, fixed until 100; the coordinator shows the workers' mean). Failures:
  `fail_nopeers` / `fail_noconnect` / `fail_nometa`.
- get_peers hashes (5.6, setting `getpeers_share`, group *get_peers hashes*, live via hook `store`): `Store.next_pending` skips the
  `getpeers` queue (counter `getpeers_held`) while it had ≥ that share of the last `GETPEERS_WINDOW` 1000 fetch starts (`_starts` deque
  of bools + `_starts_gp`, `_note_start`); 1 = no limit, 0 = never. The coordinator's `_fill` then gives the slot to a re-scan.
- Failed hashes (5.10, setting `failed_retry_h`, group *Failed hashes*, live via hook `store` → `Store.set_failed_retry`): `hashes` keeps
  the full state of ≤ `FAILED_MAX` failed ones; `mark_failed` (final) also adds to `Store.failed_mem` (`failmem.FailedMemory`: `SLICES` 6
  Bloom filters of 1 MiB, new slice every ttl/6 or `SLICE_MAX` 500k, ≤ 7; memory only, cleared at critical memory). `add_hash` of an
  unknown hash without peer/prio that is in it → False, counter `failed_skipped`. 0 = off.
- Hash origin (5.10, setting `ask_origin`, group *Sampled hashes*, live, engine): `_on_samples` → `add_hash(..., node=)` → event `h` 6th
  field → `HashState.nd` → `Store.hash_node` → 5th field of a job → `RemoteStore.nd` → `Job.origin` → `krpc.lookup(first=, on_first=)`:
  asked at once whatever its distance or `bad` mark. node.stats `first_asked/_gave/_only` → `origin_asked`/`origin_gave`/`origin_only`
  (`DHT_OTHER`); `metadata_ok_origin` = metadata from a peer in `Job.origin_peers`.
- Batch scrape (`scraper.py`): `store.prescrape_candidates` marks `HashState.ps` = 1 (asked), `prescrape_result` sets 2 and enqueues in
  `prio`; `store.light_candidates` walks the catalogue with a cursor (≤ 4 chunks per call, one lap at most, rests 5 min after an
  empty lap); `store.update_light` → `_apply_light` (claims, health_at, src; never history, confirmed figures or checked_at).
  5.2: a tracker that fails `FAIL_REST` 3 times rests `FAIL_STEPS` 10 min → 1 h → 6 h (also `pyengine/trackers.py`), one answer resets it;
  `answered(now)` gates scrapes, `healthy(now)` (answer < `HEALTHY_S` 24 h) feeds `set_magnet_trackers(healthy=)` from `snapshot()`;
  `refresh_trackers()` re-reads the list at once (live setting); snapshot rows carry `rest_until`, `ok_at`, `answering`, `since`, `batch`.
  5.5: packet size per tracker = `pyengine.trackers.BatchSize` (also the engine `Client`, `batch(url)`, `_flush_scrapes` chunks per
  tracker): an error answer (`scraper.ErrorAnswer` / `trackers.TrackerAnswer`, BEP 15 action 3) to a scrape of `asked` > `BATCH_MIN` 8
  hashes → n = asked // 2, cap = asked − 1, NOT a failure (no rest; `err` + `last_error`, counter `batch_scrape_shrunk`); after
  `BATCH_GROW` 200 full answers n += n // 4 ≤ cap. Memory only.
- `checks.demand_per_h` (Σ 3600 / interval), `rate_per_h`, `light_scans` in analytics; live: `refresh_share_now`, `refresh_target`,
  `max_probes_now`, `probe_timeout_now`, `cpu`, `cpu_pct`, `cpu_cores`, `loop_ms`, `cpu_brake`, `batch_scrape`.
- Installer sizing (`detect_cores`, `suggest_sizing`, `in_range` between the `# --- sizing` markers, tested by
  `tests/test_install_sizing.py`): probes 125×cores (150–600×W, ≤ budget MB), attempts/s 40×cores (30–300×W), connections 3×budget
  (3000–6000×W), W = workers (4.8). On updates the unit's current values win; the summary warns when they are below the suggestion.

## Analytics and uptime

- History gauges include `cpu`, `cpu_cores`, `loop_ms` (4.6); Indexing cards "Metadata success by queue", "Time until the metadata
  arrived", "Why probes end without metadata" read cumulative counters (`probes_X`, `metadata_ok_X`, `meta_t_*`, `fail_*`).
- History ranges are capped at 30 days (`stats.HISTORY_MAX`); the UI range buttons go 15 min … 30 d.
- **Totals are of the last 30 days (5.5), never "since the start" or "since version X"** in the UI: `Stats.days` (stats.json key
  `days`) = a mark `{t, c: counters, s: sources, rx, tx}` at the first tick of each UTC day (`_roll_day`, from `tick()`; first one at the
  first start of 5.5; kept ≥ now − 31 d) and `Stats.day_hll` (key `hll_days`, {day number: [nodes, peers]} HLL p=`DAY_HLL_P` 12, the
  last `WINDOW_DAYS` 30; `note_node`/`note_peer` hash once (`_hash64`) into the lifetime and today's HLL). `window_30d(now)` (cached
  30 s) = counters/sources minus the oldest mark with t ≥ now − 30 d (negatives dropped), traffic, `HLL.union` of the daily HLLs;
  `from`/`days` say where it starts. `Store.analytics()["window"]`: counters, sources (list), rx/tx, nodes_seen/peers_seen, `indexed`
  (live docs with indexed_at in the last 30 d, from the columns), hashes_discovered/dropped, checks, light_scans. `stats.js`:
  `win(a)`, `wc(a)` (falls back to lifetime `counters` when an old server has no window), `winText(a)` ("last 30 days" or "since
  <date>"); a new analytics figure built on counters uses `wc(a)`. The demo inserts a mark 30 days back. Lifetime `counters`,
  `sources`, `life.*` stay in the API (advisor, tools).
- `life.runs` = `[[start, end], …]` ranges the service was running (a gap > `RUN_GAP` 120 s is a stop), pruned to 30 days;
  `runs_since` marks since when they are known (rebuilt from `m5`/`raw` history the first time). `uptime_30d()` gives
  `availability_30d`, `uptime_30d`, `window_30d`, `downtimes_30d`, `outages_30d`; the running session's range reaches "now".

## Admin settings, advice and auto-tune (4.7)

- Precedence: service = panel (`data/settings.json`) > command line; installer = `TS_*` > panel > unit > suggested. `app.main` applies
  the panel over `args` right after parsing (`SET.unit_values` keeps the unit's values for "reset" and the source column). A busy
  panel web port falls back to the unit's (`_can_listen`, note in the panel). After writing the unit, `install.sh` runs
  `tools.py settings reset` for the keys it manages (the unit carries them) and `clear-password` when a new password was given.
- Types: int/float/bool/str plus `list` (5.2, only `trackers`: list or comma/space string; every URL `trackers.tracker_problem`, no
  duplicates, not empty, ≤ `TRACKERS_MAX` 40; problems as values). `probe_trackers` (bool, live, no `TS_*`: not an installer question),
  `compact_auto_pct` (0–90, default 10) and `compact_hour` (0–23, default 4) are panel-only (dest None, `DEFAULTS`). The tracker list
  source: panel > `--tracker` > `data/trackers.txt` > `DEFAULT_TRACKERS` (resolved in `app.main` before `unit_values`).
- Groups = the sections (`fieldset.setgroup`) of Admin → Settings, in SPEC order. The user wants **each improvement in its own
  section** (5.6): *Probe endings*, *Unreachable peers*, *Re-scan intervals*, *BEP 51 sampling*, *get_peers hashes*, 5.7: *Peer
  connections*, *DHT node*, 5.8: *Unresponsive DHT nodes*, *DHT lookups*, 5.9: *Worker balance*, 5.10: *Sampled hashes*, *Failed hashes*, 5.12: *Hide rules*, 5.15: *After the metadata* (`AM`) (constants `PE`, `UP`, `RI`, `B5`,
  `GP`, `PC`, `DN`, `BN`, `LK`, `WB`, `SO`, `FH`, `HR`; `tests/test_settings.py` checks the members). Engine
  keys passed as they are: `app.ENGINE_KEYS` (numbers, clamped to SPEC) and `app.CHOICE_KEYS` (str in `settings.CHOICES`, else the
  first choice). A str setting with `CHOICES` is a `<select>` in the panel (`describe()` → `choices`).
- Apply: `live` via `Manager.apply_live` (crawler `apply_setting`, store `queue_max`, guard budget, `scraper_pps` hook; `trackers` →
  `set_magnet_trackers(configured=)` + crawler (cfg message to every worker) + hook `scraper` `refresh_trackers()`),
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

- `app.py` always runs `ShardedCrawler(store, ccfg, n)` with `n = resolve_workers(args.workers, cores, budget)` ≥ 1 (5.0: no in-process
  crawler). Auto = `clamp(cores − 1, 1, 8)` and ≤ budget_mb // 150 (`MB_PER_WORKER`); setting `workers` 0–16. `--engine` and
  `--dht-announce` (≤ 4.12 units) are accepted hidden and ignored (`--engine` logs a warning); `settings.OBSOLETE` = keys of an old
  `settings.json` skipped silently (`engine`).
- Processes use the **spawn** context + `Pipe`. Workers never import the Store or numpy. Worker i: port `port + i`, `state_file`
  `dht_state-i.bin` (worker 0: `dht_state.bin`; the engine stores `dht_own…`), `SPLIT_KEYS` (`connection_speed`, `connections_limit`,
  `sample_qps`, `max_probes`, `dead_peers_max`, `dht_in_qps`, `dht_bad_max`) split /N (5.9: `BALANCE_KEYS` `max_probes`,
  `connection_speed`, `connections_limit` split by the CPU weights instead, see CPU balance). BEP 51 nodes sharded by `node_shard` = `crc32(addr) % N` (engine `_add_node`); seed nodes sent
  sharded at spawn.
- **Engine contract** (what a worker runs: `shards.ENGINE` = `pyengine.engine:OwnEngine`, or cfg `engine_class` "module:Class" in
  tests): `Engine(store, cfg)` with `run`, `stop`, `_start_job(ih, kind)`, `jobs`, `live`, `tracker_stats`, `brake`, `apply_setting`,
  `set_memory_pressure`, `snapshot`; it must call `self._tick(now)` every loop iteration (the worker sets it to `Link.tick`).
  `tests/fake_engine.py` is a minimal one.
- `RemoteStore` turns every store write into an ordered event: `h` add_hash (LRU dedup: only 1st and 2nd sighting travel, later ones are
  counted as `hash_events`), `m` save_torrent, `u` update_health, `f` mark_failed, `d` defer_refresh, `n` note_node, `p` note_peer,
  `P` peers.note (src d/x dropped in the worker unless `keep_dht`). Reads return what the job carried (`hp` known peers, `np` number
  of pieces via `num_pieces(ih)`, popped) or None.
- Messages main → worker: `jobs` [(ih, kind, peers, num_pieces, node)] (num_pieces = `Store.num_pieces(ih)` for re-scans, else 0; 3-tuples
  still accepted), `cfg`, `mem`, `q` (length of the main `other` queue: BEP 51 back-pressure), `stop`.
  Worker → main: `b` batches (ev, cnt deltas, ended, aborted, traffic, live every `LIVE_S` 2 s, trk) every `FLUSH_S` 0.2 s, `bye`.
- Coordinator (`ShardedCrawler.run`): `_apply` (events to the Store; `P` with src a/d only when the ih is in flight or indexed), `_fill`
  (global `_fill_probes` logic every `FILL_S`; per-worker cap = split(max_probes_now, alive) × worker cpu_brake; own `dispatch` brake),
  `_aggregate` (sums; CPU = own + workers; loop = max; mem = own + `child_mem_mb()`), `_record_point` via `shards.history_point`.
  `_apply` also counts `scans`, `scans_reached` (ci/cs/cp > 0), `scans_seeded`, `seeds_reached` (5.0; the analytics `conns` card divides
  by `scans`, not by the Store's lifetime `health_checks`).
- A dead worker: in-flight fetch probes → `Store.requeue_probe` (status probing → pending, front of the queue, `probes_requeued`),
  restart after 5 s doubling to 300 s (`worker_restarts`). `stop()` blocks ≤ 60 s while workers save their DHT state, then kills.
- `memguard.check` adds `crawler.child_mem_mb()`. Gauges `workers`, `dispatch_ms`. `live.workers` = per-worker rows (port, alive,
  restarts, dht_nodes, probes, cpu, loop_ms, rx/tx, incoming, mem_mb, error) for the Analytics "Crawler processes" card.
- Sizing per worker (bash `suggest_sizing CORES MEM [W]`, `auto_workers CORES MEM`; Python `advisor.suggest_sizing(cores, budget, workers)`):
  probes `clamp(125·cores, 150, 600·W)` ≤ budget, attempts/s `clamp(40·cores, 30, 300·W)`, connections `clamp(3·budget, 3000, 6000·W)`.
  `install.sh` validates the DHT range (≤ 65535, not the web/AI port, UDP free) and opens it (ufw `a:b`, firewalld `a-b`).
- CPU balance (5.9, settings group *Worker balance* `WB`, live, coordinator only: `ShardedCrawler.apply_setting` returns early for
  `cpu_balance`/`cpu_balance_min`): `Worker.weight` (1 = even), `_balance(now)` every `LIVE_S` adds `w.live["cpu"]` to
  `cpu_sum`/`cpu_n`; every `cpu_balance_min` × 60 s `balance_weights(weights, mean cpu)` (pure: > `BALANCE_TOL` 10 % above the
  mean ×(1 − `BALANCE_STEP`), below ×(1 + step), scaled to average 1, in [`BALANCE_MIN` 0.25, `BALANCE_MAX` 2.5]); skipped while a
  worker has no reading or all are < `BALANCE_MIN_CPU` 10 %. `_set_weights` sends every alive worker `cfg` with `_share(key)` =
  `weighted_split(total, weights, i)` (equal weights = `split`, same numbers as before) for `BALANCE_KEYS`; `_fill` caps use
  `weighted_split(maxp, alive weights)`; `_spawn` sends the weighted cfg when weights are not all 1. Off or n = 1 → weights 1
  again. Counter `cpu_balance_steps`, live `cpu_balance`, worker rows `share`. CLI `--no-cpu-balance` (dest `cpu_balance`),
  `--cpu-balance-min`, both in `ccfg`.
- Tests: `tests/test_shards.py` runs 3 real worker processes with `tests/fake_engine.py` (ports 7000–7002, no network).
- Memory (4.10): `worker_cfg` adds the shared caps (`SHARED_CAPS`: `bep51_nodes_max` 30 000 (a setting since 5.6; was cfg
  `nodes_max`), `dht_max_torrents` 1000, split /N with minimums; `ShardedCrawler.apply_setting` splits a live SHARED_CAPS key the same way) and `lru_max` (`LRU_MAX // N`, ≥ `LRU_MIN`); `_LRU` keys are 20 bytes.
  `Link.tick` drops `hp`/`peers.known` once a probe started; a `mem` level ≥ 1 makes the worker `gc.collect()` + `trim()`.
  Telemetry `live.diag` = `mem_diag(eng, store, link)` (+ engine `mem_diag()`), logged every `DIAG_S` 600 s as `w<i> … memory:`.
  Recycling: `set_memory_budget` (called by `MemGuard.check` with the effective budget) → `worker_cap_mb` = (budget ×
  `BUDGET_SHARE` − main) / N ≥ `WORKER_CAP_MIN`; `_check_memory` (every `LIVE_S`) → `_recycle` after `RECYCLE_OVER` readings or the
  biggest at critical, ≤ 1 per `RECYCLE_GAP`; `_lost` restarts a recycled worker at once (not counted in `restarts`), kill after
  `RECYCLE_STOP_WAIT`. Counter `worker_recycles`; rows carry `recycles`, `cap_mb`.
- Memory trend (4.10.1): `Link.periodic_trim` (every `TRIM_S` 60 s in `flush`: `gc.collect()` + `trim()`, RssAnon before/after →
  diag `trim_last_kb`, `trim_freed_mb`, `gc_objects`; engine `mem_diag()` adds its structure sizes, `utp_conns` included).
  Coordinator `_mem_trend` (every `LIVE_S`, one sample per `TREND_S`,
  `TREND_N` = 1 h; `Worker.finished` counts ended probes, reset with `trend` on spawn) → `w.mb_h` (after `TREND_MIN_S`), live
  `workers_mb_h`, `kb_per_probe` (≥ 100 probes), `trim_freed_mb`; `/api/admin/system` `memory.*` via `app._workers_trend`. Rows carry
  `mb_h`, `finished`, `diag` = `_public_diag` (numbers only: **mem_diag must hold counts only, never addresses or hashes**: it is
  public until 5.15; only the admin sees it since 5.16). UI (Admin → System): "MB/h" column, diag in the memory cell's title. `advisor.memory_verdict` also flags workers up ≥ `TREND_UPTIME_H`
  whose summed `mb_h` > `LEAK_MB_H` × budget, citing `kb_per_probe`.
- `MemGuard`: anon = max(main + workers, service cgroup anon) under systemd (`INVOCATION_ID`); `effective_mb()` = min(budget,
  `LIMIT_SHARE` 0.85 × MemoryMax); `levels` deque (24 h) → `high_share_24h`. Budget ≤ `settings.max_budget(container)` = 60 %
  (−768 MB with local AI), same as bash `max_budget` (`test_install_sizing` checks parity); `memory_limit_mb(skip_own=True)` =
  container memory without the service's own limit (panel limit, advisor `mem_limit_mb`).
- `advisor.memory_verdict`: leak (any recycle, workers' hourly growth, or 8 h slope > `LEAK_MB_H` × budget per hour) vs ram (guard high > 10 % of 24 h or
  worker cap < `WORKER_MB_TYPICAL`) vs ok; a leak suppresses the "Larger memory budget" suggestion.

## Crawler engine (4.9, `pyengine/`; the only engine since 5.0)

- 5.0 removed libtorrent (`crawler.py`, `WorkerCrawler`, the `engine` setting, per-engine counters `eng_*`, `live.engines`, the Engines
  card, `advisor.engine_comparison`, python3-libtorrent in install.sh/CI). Do not reintroduce engine choice without a reason.
- `OwnEngine` is a `threading.Thread` subclass (do not name methods like Thread internals: `_bootstrap`, `_stop`… → `_dht_bootstrap`).
  `run()` = `asyncio.run(_main)`: UDP DHT node on `port` (also uTP: `self.utp = node.utp = utp.Mux(node.send_raw, _on_incoming_utp)`),
  tracker UDP socket (ephemeral), TCP server on `port`; every `TICK` 0.05 s: `_service_jobs`, `_connect_round` (token bucket
  `connection_speed`/s, `connections_limit` × mem factor, ≤ `JOB_CONNS` 12 open and `JOB_ATTEMPTS` 100 per probe, round-robin),
  `_flush_scrapes`, `_sample_nodes`, `self._tick(now)`; loop work + event-loop lag feed the `LoopBrake`. cfg `utp` False = TCP only.
- Job rules: fetch timeout `probe_timeout_now`, refresh `finish_at = start + refresh_window`. Tracker answers (all in: +1 s, else +4 s)
  and, for fetches, the metadata (+1/4/`health_window` s; `finish_at` capped at now + `health_window`) set `settle_at`; `_settled`
  ends the probe after `settle_at` only when nothing is queued/open and no lookup runs, or `SETTLE_MIN_S` 6 s since the start (5.0:
  before, the probe ended 1 s after the trackers, cutting connections still opening). Re-scans never shorten on metadata.
  5.2: trackers are asked per probe only with `use_trackers` and `probe_trackers` (cfg, default False, live); the DHT lookup's end
  sets `settle_at` = now + 1 (fetch and re-scan).
- BEP 33 (5.2; re-scans only since 5.10.1: **libtorrent answers `scrape=1` with the filters INSTEAD of `values`**, so a fetch must never
  ask for it; re-scans still lose those peers): `lookup(..., on_scrape=)` adds `scrape: 1` to get_peers and calls `on_scrape(BFsd, BFpe)` for 256-byte filters; the Job ORs
  them (`bf_sd`/`bf_pe`), `dht_estimate()` = `krpc.bloom_estimate` of each (`bloom_add`: sha1(ip.packed), indices h0|h1<<8 and h2|h3<<8
  mod 2048, bit 1 << (i % 8); `bloom_size` = log(c/m) / (k·log(1−1/m)), c = max(1, min(m−1, zeros))); `detail()` appends the
  `dht:bep33` entry, `_report` takes the max with it and src "scrape" when trackers or BEP 33 answered. Counters `bep33_replies`,
  `bep33_probes`. Server side: `_store(..., seed=)` keeps a seed as a negative time, `announce_peer` reads `seed`, get_peers with
  `scrape=1` and values answers `_filters(ih)`. Advisor warns when `bep33_replies` stays 0 (uptime > 1 h, ≥ 100 scans/h).
  `nopeer_giveup`, `_fail_reason`, `meta_t_*`.
  Probe endings (5.6, `_fetch_idle`, fetch without metadata): "idle" = nothing queued, `open == 0`, no live session (`Job.active`:
  added in `on_connected`, removed in `on_closed`; incoming sessions do not count in `open`), no fetcher, lookup task done. Idle with
  `lookups < fetch_lookups` (2) → `_lookup` again once `now − started ≥ relookup_s` (20; `RELOOKUP_S` is only the default); idle with
  all lookups done → `Job.idle_at`, and after `fetch_idle_end_s` (5; 0 = off) the probe fails with `_fail_reason` + counter
  `probe_idle_end`. Not idle → `idle_at = 0`. In production > 95 % of fetch slot time went to probes waiting their 60 s timeout.
  Peers are keyed by (ip, port); `cs` = seeders, `cp` = reached − seeders, `ci` = reached (distinct during the probe). Roles are decided
  at the end (`Session.seeder(num_pieces)`: have_all, full bitfield, lazy bitfield + have; without num_pieces `looks_seed_bits`).
  Re-scans get `num_pieces` from the coordinator; `Job.meta_known()` (metadata, or a re-scan with num_pieces) → no metadata fetch and
  sessions released once their role is known. ≤ `META_FETCHERS` 2 sessions fetch metadata at once; `Job.release` closes a session once
  its role is known, but keeps a `ut_pex` peer ≤ `PEX_WAIT` 3 s for its first PEX message.
- Candidates: `hash_peers` (fetch, `direct_connects`), `store.peers.peers_of` = known peers sent with a re-scan (`known_connects`),
  DHT values (≤ 60, `dht_connects`, `P` src d), UDP tracker announce peers, announce_peer to our node for a running probe (front),
  PEX (`Job.on_pex`: ≤ `PEX_MAX` 200 per probe, `pex_msgs`/`pex_peers`/`pex_connects`, `P` src x; `peers.py` `_SRC_BITS` x = 8).
- DHT node: answers queries (rate cap `IN_QPS_MAX`), stores announced peers (≤ 2000 torrents × 100), token = sha1(secret+ip)[:8]
  rotated 5 min (HMAC-SHA256 since 4.10.2; MSE keeps SHA-1: the protocol mandates it); events `dht_get_peers` → add_hash get_peers, `dht_announce` → add_hash announce + note_peer + `P` src a,
  `dht_node(addr, nid, v)` → `_add_node(addr, client_tag(v))` (sharded with `node_shard`), `dht_query_in` (unsolicited = incoming),
  `dht_external_ip` (10 DISTINCT voters; then BEP 42 id and table rebuild). `krpc.datagram_received`: non-"d" datagrams that
  `utp.is_utp` go to `node.utp`. Incoming (`live.incoming_connections`) = TCP in + uTP in + unsolicited DHT queries.
  Query failures: `KRPCRemoteError` (error answer), `KRPCLocalError` (busy/closed: says nothing about the node), else `KRPCError` (timeout).
- BEP 51 sampling (5.4, `_sample_nodes`/`_on_samples`): `known_nodes` addr → [due, fails, tag, answered, stale]; answering nodes in
  `node_heap` (asked first when due at their `interval`, forgotten after `NODE_MAX_FAILS` 3 misses); new nodes in `fresh` {tag: deque}
  get ONE query (timeout or error answer → `_forget_node`; local error → back to the front); `_next_fresh` picks the tag with the best
  `(answered+1)/(asked+2)` (`tag_stats`), `BEP51_EXPLORE` 10 % random; tags `client_tag(v)` ("LT 2.0", "?" none, "~" named by a BEP 51
  answer, "*" beyond `BEP51_TAGS_MAX` 64). Answering nodes (≤ `BEP51_SAVED` 5000) saved in `dht_own*.bin` key `bep51` (6-byte addrs),
  `_restore_answering` due within 5 min. Live `bep51_nodes_answering`, `bep51_nodes_new`, `bep51_nodes_due` (summed by the coordinator);
  counters `bep51_nodes_found`, `bep51_unsupported`, `bep51_queries_known`/`_new`; the 60 s log lists `bep51_clients()`.
  5.6: pool = cfg `bep51_nodes_max` (`_nodes_max`). `stale` = answers in a row whose samples were all old to the worker (`add_hash`
  returned False: `RemoteStore` LRU past the 2nd sighting); ≥ cfg `bep51_rotate` (3, 0 = off) → `stale_nodes`. A full pool
  `_add_node` → `_make_room` forgets one stale node (`bep51_nodes_rotated`) for the new one; `_maintain` looks for new nodes while
  any are stale. Live `bep51_nodes_stale` (summed), `mem_diag` `bep51_stale`.
- uTP (`utp.py`, 5.0): header `>BBHIIIHH`, initiator recv_id r / send_id r+1, SYN seq 1, acceptor random seq; STATE does not use a seq.
  `UtpConn` is its own reader/writer (`read`, `write`, `drain`, `close`, `abort`, `get_extra_info`, `kind = "utp"`). LEDBAT cwnd
  (100 ms target), RFC 6298 RTO, fast retransmit after dup acks (early retransmit with few packets), NewReno partial-ack resend while
  `recover`; a closed window is probed only from `_tick` (1/s); data beyond `RECV_MAX + MSS` is not taken. `close()` = "closing":
  queued data then a FIN (in `outq`, retransmitted), conn kept until all acked or `LINGER_S` 5 s (then RESET); `abort()` forgets at
  once; `Mux.close` = FIN + abort. RESETs are matched by id, id ± 1 against `send_id`. Limits: `UTP_MAX` 2000 conns, `HALF_OPEN_MAX`
  256, `HALF_OPEN_S` 10, `SYN_PER_IP` 20/s, `RESETS_PER_S` 200, `IDLE_S` 60; incoming only when `on_accept` says so (a probe runs and
  there is room). Stats in `Mux.stats` (packets/bytes in/out, retransmits, syn_in/rejected, resets).
- peerwire `connect` always closes its connection and calls `job.on_closed` (also when cancelled at job end); MSE first then plain once
  (`encryption` cfg: prefer | plain | require). `_open`: uTP SYN first (unless the address is in `job.no_utp`), TCP joins after
  `UTP_HEADSTART` 1 s or when uTP fails; first to connect wins; uTP that did not win = `on_transport(utp, False)` + `no_utp`. Counters
  `conn_<utp|tcp>_<ok|fail>` (outgoing), live `<kind>_ok`. `Stream.read_exactly` is safe to time out and retry (partial data stays buffered).
  `Stream.write` drops writes when the writer `is_closing()` (5.2.1: asyncio logs every write to a lost TCP transport) and never
  raises: `Job.meta_released` calls `_maybe_fetch` on OTHER sessions; a lost session ends at its next read.
- Peer connections (5.7, settings group *Peer connections*, live, no `TS_*`): `peer_transport` both|utp|tcp → `OwnEngine._transport()`
  = (mux or None, use_tcp) (cfg `utp` False still = TCP only); `tcp_after_s` (0–5, default `peerwire.UTP_HEADSTART` 1) → `connect(...,
  tcp_after, use_tcp)` → `_open`: uTP alone `tcp_after` s, then TCP joins (`job.note("conn_tcp_joined")`); `use_tcp=False` never opens TCP
  (uTP failure = the session's failure). `encryption` prefer|plain|require (cfg existed; now a setting): a plain retry after a refused
  MSE = `job.note("conn_mse_retry")`. peerwire `_note(job, key)` calls `job.note` only when the job has it (SimpleJob has none).
- Connection counters (5.7, store counters → 30-day window): `Job.on_closed` for outgoing sessions without a handshake:
  `conn_hs_fail` (transport opened), `conn_cancelled` (no error: the probe ended while connecting), else `conn_fail_<fail_kind(error)>`
  timeout|refused|unreach|other; `Job.on_connected` → `hs_<in|out>_<mse|plain>`; `_on_incoming` → `incoming_tcp`.
- DHT node (5.7, group *DHT node*, live): `dht_full_nodes` (0–16, default 16 = all): `_apply_dht` (at start and on the setting) sets
  `node.read_only = worker_index >= dht_full_nodes` and `node.in_qps_max` = cfg `dht_in_qps` (SPLIT_KEYS total, default 6000; was
  `IN_QPS_MAX` 3000 per node). krpc read-only (BEP 43): queries carry top-level `ro: 1`; incoming queries counted (`q_in_*`,
  `ignored`), `query_in` and the `get_peers` event still fire, no answer. Any node skips `table.add` for `ro` at the top level or in
  `a`. `q_in_<name>` keys are bounded (`krpc.Q_TYPES`, else `other`). `_dht_counters` (from `_stats`) adds node.stats deltas to the
  store: `dht_q_in_<type>`, `dht_q_out_<type>`, `dht_q_in_ignored`, `dht_q_in_dropped`, `dht_q_timeouts` (`DHT_OTHER`). Live
  `dht_read_only` (worker row `dht_ro`, coordinator `dht_read_only_nodes`); `ShardedCrawler.snapshot` adds `peer_transport`,
  `tcp_after_s`, `encryption` for the UI.
- Silent DHT nodes (5.8, group *Unresponsive DHT nodes*, live): `krpc.Node.bad` {`krpc.addr_key(ip, port)` (= engine `peer_key`):
  when, int s} oldest first; `_timeout` of a query NOT cancelled → `table.fail` + `mark_bad` (counter `bad_marked`); a cancelled one
  (its lookup ended) only counts `cancelled` (before 5.8 it counted as a timeout); `_on_reply` from the address pops it. `lookup`
  moves bad candidates of the K best into `failed` without a query (`bad_skipped`) and recomputes the best (so a lookup does not end
  just because its best were all silent). `bad_ttl` = cfg `dht_bad_min` × 60 (0 = off: `prune_bad` clears, nothing marked),
  `bad_max` = cfg `dht_bad_max` (SPLIT_KEYS total), set by `_apply_dht`; `prune_bad` every 2 s with `_prune_dead`. Live / `mem_diag`
  `dht_bad` (summed). `node.query` itself never consults `bad` (pings and BEP 51 sampling still go).
- DHT lookups (5.8, group *DHT lookups*, live): `lookup(..., enough=)` ends once `enough` nodes answered with global peers (counter
  `lookup_early`; running queries are cancelled by the `finally`); `_lookup` passes cfg `lookup_enough` (default `LOOKUP_ENOUGH` 3)
  for `kind == "fetch"` only, 0 for re-scans. Store counters via `DHT_OTHER`: `dht_q_cancelled`, `dht_bad_marked`,
  `dht_q_skipped_bad`, `dht_lookups_early` (shown in `dhtCard`; skipped queries are not in `qo`: never sent).
- More from each connection (5.15, live): `lookup(on_pause=)`: at `enough` it sends nothing more, drains the queries already sent and awaits
  the future `on_pause()` returned (`Job.lookup_more`); `_fetch_idle` resolves it when nothing is left to try (`dht_lookups_resumed`,
  `metadata_ok_resumed`); `Job.lookup_over()` = task done or paused. Setting `lookup_resume` (fetch only). `Job.may_connect()`: a fetch
  with metadata opens ≤ `after_meta_conns` (5, ≥ 100 = no limit) more. `good_peers` (OrderedDict of `peer_key`, `SHARED_CAPS`
  `good_peers_max` 60 000): outgoing handshakes, queued at the front by `add_peers`, dropped by `mark_dead`. Counters `conn_try_fetch`,
  `conn_try_refresh`, `conn_try_after_meta`, `conn_try_good`, `conn_hs_<timeout|closed|torrent|other>` (parts of `conn_hs_fail`).
- Analytics section **Connections** (5.7, `stats.js` sec `conn`): `flows` (line, unit `s`: history `fu`/`ft`/`qo`/`qi` from
  `shards.flow_counts`, also `fi`), `transport` (`transportCard`), `outcomes` (`outcomeRows`), `hsenc` (`handshakeRows`), `dhtq`
  (`dhtCard`), `peers` (moved from Network), `conns` (`connsTable`: PEX, BEP 33, scans reached/seeded, seeders per scan,
  fail_noconnect share, probes ended early, get_peers held; 30-day counters). **A new history key must be in `stats.GAUGES` or
  `stats.CUMULATIVE`**: the packed tiers keep only `FIELDS` (5.7 found `dpg` dropped since 5.2).
- Unreachable peers (5.5): `OwnEngine.dead_peers` {`peer_key(ip, port)`: when it failed, int s} in insertion order (re-mark = pop +
  insert). 5.6: one int per address (packed IP << 16 | port; an IP that does not parse is not marked) ≈ 120 B instead of ~450 B with
  tuple keys; `mark_dead`/`is_dead` still take (ip, port).
  `Job.on_closed` → `mark_dead` when the outgoing session never connected and `dead_error(s.error)` (peerwire "connect: Timeout…",
  or `[Errno n]` in `DEAD_ERRNOS` = ECONNREFUSED, EHOSTUNREACH; not EMFILE/ENETUNREACH, not incoming). `_connect_round` pops until an
  address not tried and not `is_dead` (dead → `job.tried`, counter `dead_peer_skips`, no token; it stays in `cand`, so the failure
  is `fail_noconnect`). TTL = cfg `dead_peer_min` × 60 (0 = off: nothing marked, `_prune_dead` clears), checked on lookup and pruned
  from the old end every 2 s; cap = cfg `dead_peers_max` (in `SPLIT_KEYS`: a total). Counters `dead_peers_marked`, `dead_peer_skips`
  (store counters: persistent, in the 30-day window); live and `mem_diag` `dead_peers` (summed in `_aggregate`). Settings rows in
  group *Unreachable peers* (live, no `TS_*`; `dead_peers_max` default 200 000 since 5.6, ≤ 2 000 000), CLI `--dead-peer-min`, `--dead-peers-max`, both in `ccfg` and the demo `dcfg`. Engine `_stats`: `incoming_utp`, `utp_conns`, `utp_half_open`, `utp_retransmits`, `utp_syn_rejected`.
- Tests: `tests/test_pyengine.py` `_dead_peers()` (no network: errors, TTL, cap, skip without an attempt, off at 0; 5.7: session
  endings counted, `_transport()` modes, `_apply_dht`, `_dht_counters`, `flow_counts`; 5.8: silent nodes TTL/cap/off and their
  counters), read-only node case and (5.8) `silent_and_enough_case` (mute socket skipped without a query, early end with
  `alpha=1`, an answer forgets a node) in `_protocols`,
  `tests/test_utp.py` (5.7: uTP only / TCP only / TCP joining noted / plain retry noted), `_probe_endings()`
  (relookup, idle end, live sessions keep a probe, 0 = off), `_bep51_rotation()` (pool size, stale nodes replaced, off at 0);
  `tests/test_utp.py` (two Muxes on 127.0.0.1, lossy/reordering sendto, windows, FIN/linger, RESET, incoming limits, SYN
  timeout, peerwire race), `tests/test_pyengine.py` (localhost only: fake seeders (TCP and/or uTP, PEX), fake UDP tracker, extra DHT
  nodes, BEP 51 sampling without network (`_bep51_sampling`), engine thread with a `RemoteStore` (fetch, re-scan, PEX over uTP with num_pieces, incoming TCP and uTP), and a
  `ShardedCrawler` + real Store finding the seeder through the DHT). `--selftest` runs `pyengine.selftest.run()`.

## Dead-torrent purge, tombstones and compaction (4.12, 5.2)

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
  restarts (`restart_soon`, systemd only). Overview card `#adm-disk`. `tools.py compact --data DIR [--keep]` (refuses while running).
  `install.sh` offers it when ≥ 10 % deleted (`TS_COMPACT`, one-shot: no SPEC row), STAGE converting → converted.
- Tombstones (5.2, `graves.py`): `purge_dead` builds `Store._grave(d, now)` records (None for hidden, AI-hidden or blocked; peak = max of
  `hh` cs and `cseeds`) and `graves.add()`s them **before** deleting the batch (OSError → log, nothing deleted, stop the pass); counters
  `dead_life_s_<cat>`/`dead_n_<cat>` (alive_at − indexed_at) and history key `dpg` (`shards.history_point`). Record `REC` `<20sIIIIQIHBB108s`
  = 160 B (ih, indexed/alive/purged/checked_at, size, files, peak, cat, name length, name ≤ 108 B cut on a UTF-8 boundary); segment =
  `HEAD` `<8sQ` ("DHTGRAV1", count) + records sorted by ih, written streaming to `.tmp`, fsync, `os.replace`; > `MERGE_AT` 16 segments →
  streaming heap merge (newest wins). No RAM per record (mmap + bisection). `Store.grave(ih)` = None when indexed, blocked or matched
  by an active hide rule. `/api/torrent/<ih>`: no doc + grave → 410 `{"gone": true, ...}`; doc + grave → `rec["revived"]`; `save_torrent`
  counts `revived`. Analytics `tombstones`; `tools.py info` counts them; `tools.py upgrade` creates `graves/` (`graves_dir_created`).
  Compaction never touches `graves/`.
- Automatic compaction (5.2): `app._flusher(..., every_10min=auto_compact)`; under `INVOCATION_ID` and not demo, `compact.auto_due(data_dir,
  est, pct, hour, now, free)` → (bool, why): pct > 0, deleted share ≥ pct, local hour == `compact_hour`, ≥ `AUTO_GAP` 7 d since the last
  attempt (`compact.last.json` `at`), no request pending, free disk ≥ `space_needed`; then `compact.request(by="auto")` +
  `admin.restart_soon()`. `GET /compact` adds `revived`, `tombstones`, `auto` {pct, hour, next_at (`next_window`, systemd only)}.
- Tests: `tests/test_purge.py`, `tests/test_compact.py`, `tests/test_graves.py`, `tests/test_bep33.py`.

## Hide rules (5.12, `rulescan.py`)

- `Store.hidden` = `HiddenRules`; `_Rule` {matcher, enabled, `docs` (sorted uint32 doc ids matched, replaced never mutated), `left` (docs ≥
  left are checked), `total`, `cands`}. Every change of `store.rules` (RuleBook) must be followed by `hidden.sync()` (no disk reads).
  `save_torrent`/`import_record` → `on_new(cols.n, …)` **before** `_ingest` (5.13: never visible, not even for an instant; paused rules too, so
  `left` stays true). `ver` changes with anything that changes what is
  hidden (`_delete_doc` included); `docs(rule=None)` caches the union by `ver` and skips deleted docs.
- Thread `hide-rules` (`_loop`, only with `indexing=True`): **one rule at a time** (5.13, user's rule): `_waiting()` = enabled rules with `left` > 0
  and not `matcher.slow`, by `_Rule.turn` (order switched on; half-done ones first after a start); `_step(limit)` = next ≤ 500 docs of the
  first one. `pending()` = sum over the waiting rules; `status()` rows carry `state` (done, running, waiting, paused) and `slow`. Pace: `rate` (setting `rules_scan_rate`, hook `store`) × `load()` (= `crawler.dispatch.factor`, ≥ `MIN_FACTOR` 0.5), rest ≥
  `WORK_REST` 1.5 × work, `BURST` 2000 docs without pauses after a change. `_candidates`: word rules → index postings (+ the docs not
  indexed yet, ≤ `INDEX_TAIL`); name-only rules read `names.dat`; else `meta.log` (range dropped from the page cache).
- `hidden.bin`: `DHTHIDE1`, u32 header length, JSON {n, last (infohash of doc n−1), rules}, uint32 ids. Written with each checkpoint and when a rule
  ends its pass (5.13.1, `_save_ended`: `meta.sync()` first, `n` must be on disk; `_save_lock`);
  `open()` checks docs ≥ n. `compact.py` writes it with the new ids (`save(live=)`). A pass ≤ `START_NOW` 3000 ends before the web starts.
- **The public must not know that hidden torrents exist** (user's rule): figures and progress only under `/api/admin/*`; nothing in
  `/api/stats`, and a hidden torrent answers exactly like one not indexed (`tests/test_admin.py`).
- Public figures count visible torrents only (5.13). `Store.analytics()` = visible figures + `"all"` (totals with hidden: advisor, history
  points; never public). The web serves `public_analytics()` (no `all`, no `blocked*`; counters in `_OF_TORRENTS` × visible share) and
  `public_history()` (points are stored with totals, served × today's visible share). A new public figure or counter of torrents goes
  through them. `purge_dead` counters leave out hidden torrents.
- **Figures of the web (5.16).** `public_analytics()`/`public_history()` read `_web_analytics()`: figures ≤ `WEB_FIGURES_S` 60 s old, one
  calculation at a time (`_analytics_lock`). `_invalidate(new=True)` (a torrent was only added) keeps them; any other change drops them at
  once (`_web_gen`), so something just hidden or deleted never stays in the public figures.
- **CPU and memory are not public (5.16)**: `app._LOAD_LIVE`/`_LOAD_WORKER`/`_LOAD_HISTORY` are left out of `/api/stats` and
  `/api/history`; `GET /api/admin/system` serves them to Admin → System. A new gauge of load goes into those sets (`tests/test_admin.py`).
- Tests: `tests/test_rulescan.py`.

## Frontend conventions (5.1 interface)

- **Languages (5.16, `static/i18n.js`).** English is the text in the code, Spanish the dictionary `ES`; `LANG` is fixed
  while the page is open. Every visible text of core/search/stats/torrent/admin.js is `T("…")` or ``T`… ${v}` `` (key `… {0}`); constants
  are marked `N("…")` and translated where shown, `T(STATE_LABEL[s])`; texts of the server go through `TS()` (`SERVER_ES`, `SERVER_RULES`: a
  new category, bucket, filter chip or search warning needs its entry); HTML uses `data-t` / `data-t-attr="title,…"`. `plural(n, "file")` needs
  both forms. Never use `T` or `N` as a local name. `T()` in a module constant is fixed at load. `tests/test_i18n.py` fails on a
  missing or left-over translation. Numbers and dates through `fmtNum`/`fmtDec`/`fmtDate` (`locale()`). `#lang` stores `localStorage.lang` and reloads.
- **Spanish of the admin panel (5.17, `static/i18n-admin.js`)**, loaded just before `admin.js`: it adds the texts of admin.js to `ES`, and
  `ADMIN_SERVER_ES` holds what the server writes for the admin (settings labels/help/groups, advisor, API errors, hide rules, AI, trackers,
  verify): plain texts, or templates with `{0}` that become `SERVER_RULES` (what fills them is translated too). **A new setting, suggestion or
  error message needs its entry there**, written exactly as the Python f-string with its values as `{n}`; admin.js shows it with `TS()`.
  A text named elsewhere (a group, a button) uses the same Spanish name. `window.unsavedChanges` = asked before a language change.
- `ADULT` in `search.js` keeps titles with adult words out of the two lists of the home page only.
- **Files and load order.** `i18n.js` in `<head>`, then `index.html`: `core.js`, `stats.js`, `search.js`, `i18n-admin.js`, `admin.js`;
  `torrent.html`: `core.js`, `torrent.js`, `i18n-admin.js`, `admin.js`. Plain scripts sharing globals (no modules, no build). `core.js` must stay page-agnostic.
- **Design system** = `ui.css` only, sections in order: tokens · base · primitives · components · chrome · home · results · stats ·
  torrent · admin · responsive (960 px = rail/narrow switch, 640 px = phone, 1100 px = torrent side column). Tokens: `--paper --card
  --sunk --rule --ink --ink-2..4 --accent --c1..c4` (chart series) `--st-<state>` (health colours) `--ok/warn/bad(-soft)`; the same
  names for light and dark (`prefers-color-scheme` unless `html[data-theme]`; the dark block is repeated for both). BEM-like
  classes (`block__elem`, `block--mod`), state classes `is-*`. Colour only for health and charts. System fonts (`--serif` headings
  and figures, `--sans`, `--mono`): never load fonts or anything from a CDN. Base form rules use `:where()` so component rules win.
  `[hidden]` is `display:none !important`.
- **Components** (`UI` in core.js, return DOM nodes): `btn` (kinds primary/accent/ghost/quiet/danger/magnet, `sm`, `icon`, `href`),
  `tag`, `state`, `role`, `panel`, `figure`, `field`, `select`, `toggle` (`.input`), `seg` (`.set`/`.btn`), `help` (`<details>`),
  `alert`, `empty`, `note`, `table` (head items `string` or `[label, title, cls]`), `pager`, `toast`, `drawer`, `meter` (seeders
  reached + "trackers say"), `seedsInline`, `bars`; plus `sourcesList`, `peerTable`, `plot` (SVG line/area chart with tooltip),
  `legend`, `attachSuggest` (autocomplete on any input), `icon(name)` (inline SVG set `ICONS`, category icons by name).
  `Layers` shows ONE drawer/rail at a time with the shared `.scrim` (Escape closes). Build new UI from these, not ad-hoc markup.
- **Pages.** `body[data-tab]` (search/stats/admin, set by `setTab`) and `body[data-mode]` (home/results): the header search box is
  hidden on home/stats/admin. Home (`buildHome`, `paintHome(st)` fed by the live pill's `/api/stats`) vs results (`isHome()`: no
  query, no filter, no `browse`). URL params as before (incl. `LEGACY_CAT`) + `browse=1` (UI only, not sent to the API).
  Results: `article.hit` cards, open ones in `openRows` (survive refreshes); refine rail `#facets` (off-canvas ≤ 960 px via
  `Layers`); the rest of the filters in the drawer built by `buildFilters` (ids `f-*`) with the syntax list.
- Auto-refresh is global and **off by default**: `<select id="auto-refresh">` + `#refresh-now` in the header of every page,
  stored in `localStorage.autoRefresh`; each page registers one handler with `autoRefresh.set(fn)` (search re-runs silently
  keeping scroll and open cards and never while typing; analytics `loadStats`; torrent page repaints only the health cards;
  admin `window.onAdminRefresh`). Nothing else may poll on a timer.
- Analytics: `SECTIONS` + `DEFS` in `stats.js`, cards built once (`makeCard`, `#card-<id>`) and repainted in place (not while
  hovered); kinds: line, bars, top, life (5.5: *The last 30 days*, was *All-time record*), coverage, matrix, workers, conns, dead
  (5.2: `deaths` line of `dpg`, `dead` = `deadTable`), transport, dhtq (5.7). Rate units `UNIT` d/h/m/s. Totals come from `analytics.window` (see Analytics and uptime).
  Range in `#range`, prefs in `localStorage.prefs`.
- Admin console (`admin.js`, 5.14 layout): `.console` = `.console__head`, a sticky top bar `.console__nav` (`SUBTABS`, `localStorage.admSub`,
  `aria-selected`; two rows of buttons ≤ 720 px) and one `.console__pane--<id>` per section. **It uses the whole window**
  (`body[data-tab="admin"]` sets `--maxw: none`, header and footer too): panes are grids, `column(...cards)` puts cards side by side from
  1280 px (Peers from 1600), `.setgrid` is CSS columns, `.cards` a card grid. **Nothing in admin may scroll sideways**: tables get
  `tbl--stack` (or `tbl--stack-wide` with many columns): `UI.table` writes each column's name in `data-label` and a container query turns
  rows into labelled blocks where the box is narrow; the cell naming the row has class `is-key`. `filterSettings` = *Find a setting*;
  `.savebar.is-dirty` is sticky only with unsaved changes. Only the visible one loads/refreshes; settings refresh is skipped while the form has unsaved edits (`CFG.dirty`).
  Settings: one `fieldset.setgroup` per group in `.setgrid`, rows `.setting`; a `list` setting shows a link to its own tab.
  Trackers tab (5.2): `buildTrackers`/`loadTrackers`/`renderTrackers`, state `TRK = {data, draft, dirty, tests, deleted}` (5.5: a
  *Delete* button per row removes the URL from `draft` and hides the row via `deleted` until reload/Discard; column *Per packet*); saves through
  `/api/admin/config` `{changes: {trackers}}`, "Back to the unit's list" = `/config/reset`; refresh skipped while `TRK.dirty`.
- Torrent page (5.2): `api()` errors carry `e.data` (JSON body); a 410 with `gone` → `renderGone(g)` (dates, Find similar via
  `similarQuery`); `rec.revived` → a "Back after N days" alert.
- Admin access: Ctrl+Alt+A or the URL `/#admin` (phones): `setTab("admin")` without a session calls `window.askAdmin` (= `openLogin`),
  admin.js opens the dialog when `/api/admin/me` says no session and the hash was `#admin` (`window.INITIAL_HASH`); torrent.html
  sends `#admin` to `/#admin`. Nothing visible advertises the panel.
- README screenshots: `node docs/screenshots.js [--python PY] [--wait N]` (Playwright + Chromium; starts `--demo` on 127.0.0.1:8090
  with a temporary data dir, writes `docs/img/*.png`, fails on console errors). Regenerate them when the UI changes visibly.
