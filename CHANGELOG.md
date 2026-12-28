# Changelog

Version history of DHT Search (not served by the web: the site and `/api/version` only show the version number).

## 5.17.0 — 2026-12-28

The admin panel in Spanish too. No data format or setting change.
- **The admin panel follows the language selector**, which now also shows there: every section, the name and explanation of each setting,
  the suggestions, the warnings and the errors the server sends. Setting keys, values such as `prefer` and the server log stay as they are.
- Changing the language with unsaved settings or trackers asks first, and comes back to the same section.
- Stats texts that point to a group of Admin → Settings use its name in the visitor's language.
- On phones, long state labels in the panel's tables are shown whole.

## 5.16.0 — 2026-12-28

The web in Spanish too, faster figures, and CPU/memory only for the administrator. No data format or setting change.
- **English and Spanish**, with a language selector in the header of every page. The first visit follows the browser's language and the
  choice is remembered. The admin panel stays in English.
- **CPU and memory moved from Stats to Admin → System**, for the whole service and for each worker process, with their charts.
  `/api/stats` and `/api/history` no longer return them (nor `memory`): `GET /api/admin/system` does, with the admin session.
- **Fixed: some searches failed with a 500 error** when a torrent was indexed at that very moment (the index was read while it changed).
- **Home and Stats no longer wait for the figures.** Every new torrent threw them away, so each visit counted the whole catalogue
  again. The web now serves figures up to 60 s old, and one calculation is shared by everybody asking at once. Hiding or deleting
  something still drops them at that moment.
- **Search says what it is doing**: "Searching for …" with the previous results dimmed, and when it fails, whether it was the server or
  the connection, with a *Try again* button.
- **Torrent page**: when the last scan reached nobody and the figures are from an earlier one, it says so and from when. On phones the
  health chart is readable and the sources table shows every column.
- **Home page**: the search text starts at the left, and *Most seeded* / *Just indexed* leave out titles with adult words (only there;
  the search still finds them).

## 5.15.0 — 2026-12-28

More metadata from the same connections. No data format change; both settings are live.
- **A DHT search that stopped early goes on when it is needed** (`lookup_resume`, on). With *Stop a metadata search after nodes with
  peers* at 3, most probes that failed because no peer connected had asked only 3 of the 8 closest nodes. Now the search is paused, the
  answers of the queries already sent are used instead of thrown away, and the remaining nodes are asked only when none of the peers
  found gave the metadata. Counters: *Searches resumed* and how many of them gave metadata.
- **Fewer connections after the metadata** (`after_meta_conns`, 5): a probe that has the metadata used to keep connecting to every
  peer it knew just to count seeders. The first seeder figure of a new torrent may be lower until its first re-scan.
- **Peers that answered before go first**: up to 60,000 addresses that completed a handshake (memory only, about 8 MB in all).
- Analytics → Connections → Transport says what the attempts are spent on (new torrents, re-scans, after the metadata) and why
  connections that opened gave no handshake.

## 5.14.0 — 2026-12-27

The admin panel uses the whole screen. Interface only: no data format, API or setting change.
- **Sections in a bar at the top** instead of a column on the left; it stays in view while scrolling (on phones it is two rows of buttons).
- **The whole width of the window** in Admin, whatever its size. Overview and AI moderation show their cards in two columns, Peers puts
  the search beside the list on wide screens, Settings flows in as many columns as fit, and hidden torrents and search results are a
  grid of cards.
- **No sideways scrolling**: text wraps inside the tables, and where a table does not fit each row becomes a block of labelled values.
- Settings: *Find a setting* filters by name, key, help or section; the help text is shown whole. The bar with *Save* follows the page only
  while there is something to save (also in Trackers).
- Fixed: every page without the search box in the header was a little wider than windows of about 1,000 px.

## 5.13.1 — 2026-12-27

- **A hide rule that ends its pass over the past torrents is saved at that moment.** It was saved only on shutdown and once a day,
  so after a power cut or a forced stop a rule that had just ended could go through every torrent again. No data format change.

## 5.13.0 — 2026-12-27

Public figures count only what the public can see, and hide rules work through the past one at a time. No data format change.
- **Every public figure counts only visible torrents**: `/api/stats`, `/api/history` and the Stats page (torrents, files, size, health,
  categories, scans due, last 30 days) agree with what the search returns. Charts are drawn with the visible share of today, so a new
  rule moves the whole line and leaves no step. Totals of activity (metadata downloaded, scans) are not kept per torrent: they are
  given in proportion to the visible share. `/api/stats` no longer returns the blocked counters, the storage sizes nor the number of
  indexed documents. The dead-torrent totals leave out hidden ones from now on.
- **One rule at a time.** Several rules added or enabled together used to share the same pass; now they wait in the order they were
  switched on, and the panel says which one is running and which ones wait. Each rule that has to read the file lists takes its own pass.
- **A new torrent that matches a rule is hidden before it is stored as visible**; until now there was an instant between the two.
  It stays stored, so pausing or deleting the rule shows it.
- Admin → Hide rules marks an expression that was stopped for being too slow.
- The Stats card of extensions counts torrents with files of each type (as the search filter does), not files.

## 5.12.0 — 2026-12-27

Hide rules no longer load the storage, and the panel answers at once. `hidden.json` becomes `hidden.bin` (read and converted at the
first start, no pass needed; going back to an older version makes it work the rules out again).
- **Adding, pausing or enabling a rule does not read the catalogue again.** Before, any change worked every active rule out again
  over the file lists of all the torrents, at full speed and with the panel waiting. Now each rule keeps its own matches:
  pausing, enabling again and deleting only change which ones count. New torrents are checked against every rule when they are
  indexed (paused ones too).
- **Past torrents are checked in the background**, newest first (`rulescan.py`): *Past torrents checked per second* (`rules_scan_rate`,
  1,000; new section *Hide rules* of Admin → Settings, live; CLI `--rules-scan-rate`), down to half of it while the storage is busy and
  never more than 40 % of one core. A million torrents take 17-33 minutes. Whole-word rules read only what the search index
  has for those words; rules on names only read the names. The pass goes on where it was after a pause, a restart or a
  compaction. The start no longer waits for it.
- Admin → Hide rules shows how much of the past each rule has checked and the time left. *Preview* takes at most 1.5 s: on a big
  catalogue it checks the newest torrents and estimates the rest. The *Hidden* list no longer locks the storage while it sorts.
- **The public cannot tell that there are hidden torrents:** `/api/stats` no longer returns how many there are, and
  `/api/torrent/<ih>/related` answers the same for a hidden torrent as for one that is not indexed.

## 5.11.0 — 2026-12-27

- `install.sh` no longer asks to back up `data/` before updating and makes no copy of it: the service runs in containers and
  the backup is made at VM level. `TS_BACKUP` is gone (ignored if still set). A failed data conversion still leaves the service
  stopped, but there is no copy to go back to other than the VM's. Copies made by older versions (`data.bak-<date>`) are not
  touched. No data format change.

## 5.10.1 — 2026-12-27

- **Metadata probes get the peers of libtorrent nodes again.** Since 5.2 every get_peers asked for the DHT scrape (BEP 33,
  `scrape=1`), and libtorrent answers it with the two Bloom filters *instead of* the peers. Metadata probes were left with the
  peers of the other clients: "no peers" became their main failure, and `ask_origin` (5.10) got peers from 0.1 % of the nodes
  asked. A metadata probe no longer asks for the filters; health re-scans still do (their DHT estimate is a measurement), so a
  new torrent has its DHT estimate from its first re-scan. No setting, no data format change.

## 5.10.0 — 2026-12-27

Two changes to get metadata from more of the hashes probed. In production ~3 % of the metadata probes succeed and two of
every three failures find no peers. Each has its own section in Admin → Settings (live). No data format change.
- **Sampled hashes** (`ask_origin`, on): the DHT node whose BEP 51 sample listed a hash stores peers for it, but its address was
  thrown away and the search started from scratch. It now travels with the hash, and the metadata probe's DHT search asks
  that node at once, along with the closest nodes known. Counters `origin_asked`, `origin_gave` (it gave peers), `origin_only`
  (no other node did), `metadata_ok_origin` (metadata downloaded from a peer it gave). CLI `--no-ask-origin`.
- **Failed hashes** (`failed_retry_h`, 6 h; 0 = off): a failed hash was meant to rest 6 hours, but only the last 20,000 were kept, a
  few minutes at ~3,000 failures per minute; the DHT then brought them back as new. They are now remembered in a fixed amount
  of memory (`failmem.py`: Bloom filters by time slice, at most 7 MB, empty after a restart). An announce is always taken.
  Counter `failed_skipped`. CLI `--failed-retry-h`.
- Analytics → Connections: *Node that gave the hash* (DHT node card) and *Failed hashes not probed again* (probes card).

## 5.9.1 — 2026-12-23

- History points in memory no longer store the traffic counters (`rxb`, `txb`) twice: 272 bytes per point instead of 288.
  No data format change.
- `tests/test_lowmem.py` measures the packed history against its real number of fields (5.7 added six counters and the
  old fixed limit of 250 bytes no longer held).

## 5.9.0 — 2026-12-17

The workers no longer get the same number of probes whatever their CPU: the probes move, a small step at a time, towards
the workers with less CPU. No data format change.
- **Worker balance** (new section of Admin → Settings, live): *Balance probes by CPU* (`cpu_balance`, on) and *Rebalance every*
  (`cpu_balance_min`, 5 min). With read-only DHT nodes (5.7) the worker with the full node also answers other nodes and used
  ~100 % of its core while the others had room. Every period the coordinator compares each worker's mean CPU with the
  average: more than 10 % above → its weight ×0.9, more than 10 % below → ×1.1 (weights scaled to average 1, kept between
  0.25 and 2.5). Its share of the probes and of *Connection attempts / s* and *Connections at once* follows its weight (the
  totals do not change). Off = even shares, as before. A restarted worker gets its weighted share at once.
- Analytics → System → *Crawler processes*: column *Share* (part of the probes each worker gets) and a chip saying whether the
  balance is on. Counter `cpu_balance_steps`; each step is logged with the CPU and the new shares. CLI `--no-cpu-balance`,
  `--cpu-balance-min`.

## 5.8.0 — 2026-12-16

Fewer DHT queries for the same results: the lookups stop asking nodes that do not answer and stop once enough nodes gave
peers. Each knob in its own section of Admin → Settings (live). No data format change.
- **Unresponsive DHT nodes** (new section): a node that let a query time out is remembered for *Skip silent DHT nodes for*
  (`dht_bad_min`, 15 min; 0 = off) and every lookup treats it as failed **without sending anything**; a node that answers
  anything is forgotten at once. *Silent DHT nodes remembered* (`dht_bad_max`, 200 000 in total, split among the workers, ~120
  bytes each, oldest forgotten first). In production ~70 % of the get_peers sent got no answer: the same dead nodes come back in
  other nodes' answers, each costs a router table entry and holds a lookup slot for 4 s.
- **DHT lookups** (new section): *Stop a metadata search after nodes with peers* (`lookup_enough`, 3; 0 = off as before): a metadata
  probe's get_peers search ends once that many nodes answered with peers instead of asking all 8 closest nodes (they store the same
  announcements). Health re-scans always ask every close node (their DHT figures and BEP 33 estimate are a measurement).
- A query the lookup no longer waits for (it ended) is counted apart (`dht_q_cancelled`), no longer as a node that did not answer:
  the "got no answer" share of Analytics → Connections → DHT node is now about the nodes alone.
- Analytics → Connections → *DHT node*: queries not sent to silent nodes (and their share), nodes marked and remembered now,
  searches ended early, queries left behind. Counters `dht_q_skipped_bad`, `dht_bad_marked`, `dht_lookups_early`,
  `dht_q_cancelled`; live and memory diagnostics `dht_bad`. CLI `--dht-bad-min`, `--dht-bad-max`, `--lookup-enough`.

## 5.7.0 — 2026-12-16

Fewer connections for the router's table, each knob in its own section of Admin → Settings, and an Analytics section that
shows every kind of connection. No data format change.
- **Peer connections** (new section *Peer connections*, live):
  - *Transport to peers* (`peer_transport`): `both` (uTP first, TCP joins), `utp` (uTP only) or `tcp` (TCP only);
  - *TCP joins uTP after* (`tcp_after_s`, 1 s as before; 3 or more = TCP only once uTP got no answer);
  - *Handshake encryption* (`encryption`): `prefer` (MSE, plain once more when refused: a second connection), `plain` or `require`.
  In production every failed uTP attempt also started a TCP connection one second later: two router table entries per
  unanswered peer.
- **DHT node** (new section *DHT node*, live): *Workers with a full DHT node* (`dht_full_nodes`, 16 = all as before). The other
  workers run a read-only node (BEP 43): `"ro": 1` in their queries, so other nodes do not keep them in their tables, and they
  answer nobody (they still search, sample and read the infohash of a get_peers). Far fewer DHT queries come in (in production
  ~270 a second, each a new router table entry), at the cost of fewer get_peers / announce_peer hashes. *DHT queries answered / s*
  (`dht_in_qps`, 6000 in total, split among the workers; was 3000 per node, fixed). A node now also recognises `ro` at the top
  level of a query, as BEP 43 says (it only looked inside `a`), and counts unknown query names as `other` (the names come from
  strangers: their number is now bounded).
- **Analytics → Connections** (new section, totals of the last 30 days):
  - *New connections per second*: uTP attempts, TCP connects, DHT queries sent and received;
  - *uTP and TCP*: attempts, connected, failed, share of the connections made, TCP that joined a uTP attempt, plain retries after
    a refused MSE, peers connecting to us (TCP and uTP), unreachable addresses skipped, the transport settings in use;
  - *How outgoing connections end*: handshake done, no answer, refused, no route, other error, opened without a BitTorrent
    handshake, probe ended first;
  - *Handshakes*: encrypted or plain, outgoing and incoming;
  - *DHT node*: queries received and sent by type, not answered (read-only), dropped above the cap, sent without answer, how many
    nodes are read-only.
  The *Peer connections open* chart and the probes card (PEX, DHT estimate, swarm reach) move here. *Crawler processes* shows each
  worker's DHT node (full / read-only).
- New counters: `conn_fail_timeout`, `conn_fail_refused`, `conn_fail_unreach`, `conn_fail_other`, `conn_hs_fail`, `conn_cancelled`,
  `conn_tcp_joined`, `conn_mse_retry`, `hs_out_mse`, `hs_out_plain`, `hs_in_mse`, `hs_in_plain`, `incoming_tcp`,
  `dht_q_in_<type>`, `dht_q_out_<type>`, `dht_q_in_ignored`, `dht_q_in_dropped`, `dht_q_timeouts`. History points `fu`, `ft`, `fi`,
  `qo`, `qi`.
- Fix: the history now keeps `dpg` (dead torrents removed). It was sent since 5.2, but the packed history tiers dropped it, so the
  *Dead torrents removed* chart stayed empty.

## 5.6.1 — 2026-12-16

Test fix only; the service behaves exactly as 5.6.0.
- `tests/test_schedule.py`: the 5.6 re-scan intervals check used the last Store the file had opened instead of the first one
  (the variable `st` had been reassigned earlier), so it compared torrents that were not the ones it had set up and failed. It
  now keeps that Store as `st1`. The whole suite (every `tests/test_*.py` except `test_migration_perf.py`) passes.

## 5.6.0 — 2026-12-16

Probes stop waiting for nothing, a configurable BEP 51 node pool, a cap on get_peers hashes, re-scan intervals as settings and
a smaller memory of unreachable peers. Each one has its own section in Admin → Settings. No data format change.
- **Probe endings** (`pyengine/engine.py` `_fetch_idle`): in production more than 95 % of the metadata probes' slot time went to
  probes that failed, most of them waiting the whole timeout (60 s) with nothing left to try. A metadata probe now searches the
  DHT again *Search the DHT again after* (`relookup_s`, 20 s; was 30 s fixed) seconds from its start once every peer found was
  tried, up to *DHT lookups per metadata probe* (`fetch_lookups`, 2), and then ends *End when nothing is left to try*
  (`fetch_idle_end_s`, 5 s; 0 = wait for the timeout as before) seconds after its lookups are done and every peer was tried,
  closed or refused. A PEX list, an announce or an incoming peer starts the wait again. Counted with its usual reason
  (`fail_*`) and `probe_idle_end`; Analytics → *Peer connections* shows *Metadata probes ended early*. `probe_timeout` and
  `nopeer_giveup` move to this section.
- **BEP 51 node pool** (*BEP 51 sampling* section, with `sample_qps` and `bep51_buffer`): *DHT nodes kept for sampling*
  (`bep51_nodes_max`, 30,000 in total, split among the workers; was fixed) and *Replace nodes after* (`bep51_rotate`, 3): when
  the pool is full, an answering node whose last N answers brought no hash new to its worker is replaced by a new node (counter
  `bep51_nodes_rotated`, live `bep51_nodes_stale`; 0 = never). In production the pool was full and no new node was tried.
- **get_peers hashes** (`getpeers_share`, 1 = no limit): the hashes seen only in get_peers queries (~2 % get metadata, against ~8 %
  for BEP 51 samples) take at most this share of the last 1000 metadata probes; the slots left go to the other queues or to
  re-scans. Counter `getpeers_held`.
- **Re-scan intervals** (`scan_alive_h` 6, `scan_weak_h` 12, `scan_quiet_h` 6, `scan_claimed_h` 12, `scan_dead_h` 72,
  `scan_backoff_max_h` 72): were fixed; live (`records.set_intervals`, a new pass at once). `/api/stats` `analytics.checks.intervals_h`
  carries the ones in force and the coverage card quotes them.
- **Unreachable peers** (own section): addresses are kept as one int each (`peer_key`), ~120 bytes per entry instead of ~450; the
  default of `dead_peers_max` rises to 200,000 (up to 2,000,000).
- Settings `nodes_max` (worker cfg) is now `bep51_nodes_max`; new CLI options `--fetch-lookups`, `--relookup-s`,
  `--fetch-idle-end-s`, `--bep51-nodes-max`, `--bep51-rotate`, `--getpeers-share`, `--scan-<state>-h`, `--scan-backoff-max-h`.

## 5.5.0 — 2026-12-15

Unreachable peers, trackers that refuse big scrapes, deleting trackers, and analytics over the last 30 days.
- **Unreachable peers are remembered** (`pyengine/engine.py`): an address whose outgoing connection timed out, was refused or had
  no route is skipped by every probe for *Skip unreachable peers for* minutes (`dead_peer_min`, 30, 0 = off), without spending a
  connection attempt; *Unreachable peers remembered* (`dead_peers_max`, 60,000 in total, split among the workers, oldest
  forgotten first; ~200 bytes each, memory only). Both live in Admin → Settings → Crawler; also `--dead-peer-min`,
  `--dead-peers-max`. Counters `dead_peers_marked`, `dead_peer_skips`; live `dead_peers`; Analytics → *Peer connections*.
- **Scrape packet size per tracker** (`scraper.py`, `pyengine/trackers.py` `BatchSize`): a tracker that answers a scrape of many
  hashes with an error (e.g. "Exceeded maximum number of torrents in scrape request") gets half as many next time instead of
  failing and resting; that size − 1 becomes its ceiling, and after 200 answers it tries a quarter more. Counter
  `batch_scrape_shrunk`; Admin → Trackers shows *Per packet*.
- **Delete trackers** in Admin → Trackers: a *Delete* button per row takes it out of the list and out of the table (then Save).
- **Analytics over the last 30 days**, not since the first start or since a version: `stats.json` keeps a mark of the counters,
  sources and traffic at the start of each UTC day (`days`) and the unique nodes/peers of each day (`hll_days`, 4 KiB HLLs);
  `/api/stats` `analytics.window` = counters, sources, traffic, unique nodes/peers of the window, torrents indexed in the last
  30 days, infohashes discovered/dropped, scans. The KPIs, the indexing breakdowns, *How infohashes are discovered*, *Dead
  torrents*, *Peer connections*, the scan coverage note and the home page use them; *All-time record* is now *The last 30
  days*. Until 5.5 has run 30 days the window starts at its first start and the web says "since <date>". Older versions ignore
  the new keys.

## 5.4.0 — 2026-12-15

BEP 51 sampling learns which DHT nodes answer it. In production the own engine got ~1 answer per 20 `sample_infohashes`
queries (libtorrent's sampling, before 5.0 on that server, ~1 in 2): most DHT nodes do not implement BEP 51, and every new
node was asked up to 3 times, before the nodes that had answered (a new node was always "due" first).
- Nodes that answered are asked first, again when their `interval` is over (≤ 6 h); three queries in a row without an
  answer forget them.
- A new node gets **one** query: no answer or a KRPC error answer (e.g. 204 "method unknown") forgets it. A query that never
  left the machine (too many pending, socket closed) keeps its turn (`krpc.KRPCLocalError`; error answers are `KRPCRemoteError`).
- New nodes are taken by client (the `v` of their DHT answers, e.g. "LT 2.0"; nodes a BEP 51 answer points to form their own
  group): the client with the best answer rate first, 10 % of the new-node queries to any client so the rates stay current.
- The nodes that answered (≤ 5000 per worker) are saved with the DHT state (`dht_own*.bin`, key `bep51`; older files still
  read) and asked again within 5 minutes after a restart.
- Analytics → *BEP 51 sampling* adds the nodes that answer and the new ones to try (live `bep51_nodes_answering`,
  `bep51_nodes_new`); counters `bep51_nodes_found`, `bep51_unsupported`, `bep51_queries_known`, `bep51_queries_new`; the
  60 s summary log lists answers per client (e.g. `LT 2.0 120/300`).

## 5.3.0 — 2026-12-15

Health re-scans could not pass ~500 at once, whatever the probe slots and the overdue backlog (seen in production: 7 workers,
1400 re-scan slots, 262,000 overdue, ~450 re-scans running, each worker stuck around 360 of its 500 probes):
- **Fix**: a pass over the catalogue lined up the 512 most overdue torrents, and a re-scan stays overdue until its result
  arrives, so most of the list were re-scans already running, skipped by the coordinator. The Store now remembers the re-scans
  it handed out and leaves them out of the next passes until their result, a defer, or 15 min (a worker that died).
- **Settings** (Admin → Settings → Health scans, live): *Overdue re-scans picked per pass* (`rescan_batch`, 2048, 256–50,000;
  was a fixed 512) and *Seconds between passes* (`rescan_refill_s`, 5, 1–60). Also `--rescan-batch`, `--rescan-refill-s`.
- Analytics → Health scans shows the re-scans running and lined up, the batch, the gap and the last pass (duration, picked);
  live figures `rescan_lined_up`, `rescan_out`, `rescan_batch`, `rescan_refill_s`, `rescan_pass_ms`, `rescan_pass_picked`.
- The advisor suggests a bigger batch when re-scans stay below their target while every pass is used up (safe for auto-tune
  while a pass takes < 500 ms).

## 5.2.1 — 2026-12-15

- **Fix: the service did not start** (5.2.0): `compact.requested()` and `compact.last_report()` had been deleted by mistake, so
  the compaction check at every start raised `NameError` (also the admin "Dead torrents and disk" card).
- **Fix: bursts of "socket.send() raised exception."** in the log: after a peer reset a TCP connection, every later write of the
  session (a burst of `ut_metadata` requests, or rejections of a peer's requests) made asyncio log a warning. `mse.Stream.write`
  now drops writes to a connection that is closing; the session ends at its next read.
- New `tests/test_static.py` (no dependency, runs in CI): every global name read by a function or a module body is defined,
  and imports/attributes of the project's own modules exist, without importing anything.

## 5.2.0 — 2026-12-15

Health measured **DHT first**: most public trackers rarely answer, so probes no longer wait for them, and the dead torrents
removed after 60 days leave a **tombstone** instead of a 404. No data conversion: 5.1 still reads the data.
- **DHT scrape (BEP 33)**: every probe's `get_peers` asks `scrape=1`; the seed / peer Bloom filters of every node are OR-ed and
  the estimate is stored as the pseudo-tracker `dht:bep33` in the per-source breakdown (same format: 5.1 shows it as one more
  tracker). Our own DHT node keeps the `seed` flag of `announce_peer` and answers `BFsd`/`BFpe`. Counters `bep33_replies`,
  `bep33_probes` (Analytics → connections card); the advisor warns when no node ever answered.
- **Probes without trackers** by default (setting `probe_trackers`, live, off): the probe may end 1 s after the DHT lookup once
  its connections settled (6 s at least), so scans are shorter. The batch scrape still uses trackers.
- **Health states**: "claimed" = DHT estimate or trackers say > 0 and nobody was reached; **dead** = no sign of life for 7 days,
  scanned since then and 3 scans in a row reaching nobody (`DEAD_AFTER`, `DEAD_MISS`), no longer "two trackers said 0/0". The
  old dead flag bit is not written any more.
- **Trackers editable in Admin → Trackers** (setting `trackers`, a list of ≤ 40 udp/http/https URLs, live): switch each one
  on/off, add one, **Test** it (one scrape of a known hash), "Remove the silent ones" (no answer in 24 h), save, or go back to
  the unit's list. Precedence panel > `--tracker` > `data/trackers.txt` > built-in list. The batch scrape rests a failing tracker
  10 min → 1 h → 6 h and only scrapes with trackers that answer; magnet links carry the trackers that answered for the torrent,
  then the healthy ones (or the configured list), ≤ 8.
- **Tombstones** (`graves.py`, `data/graves/`): the purge writes one 160-byte record per removed torrent (name, size, files,
  category, dates, most seeders reached) before deleting it; nothing is deleted if the write fails. No tombstone for torrents
  hidden by rules, AI or the block list. `/api/torrent/<ih>` answers **410** with the tombstone and the torrent page shows
  "removed" with "Find similar"; a torrent indexed again shows "back after N days" (counter `revived`).
- **Automatic compaction** (settings `compact_auto_pct` 10 %, 0 = off, and `compact_hour` 4, live): under systemd, when deleted
  documents reach the share at that hour, at most every 7 days (failed attempts count) and with enough free disk, the service asks
  for a compaction and restarts. Admin → Overview shows the next window, tombstones and revived torrents.
- **Analytics**: "Dead torrents removed" per day (history key `dpg`) and a "Dead torrents: how long they lived" card (removed, tombstones, back again,
  average life by category). Texts say "DHT / trackers claim"; the DHT estimate shows as "DHT estimate (BEP 33)".
- `tools.py info` counts tombstones; `tools.py upgrade` creates `data/graves/`.

## 5.1.0 — 2026-12-15

A new web interface, written from scratch (no change to the API, the data or the crawler):
- **Design system** (`static/ui.css`): calm and editorial, light by default with a dark theme (system or header switch); colour is
  kept for health states and charts. System fonts only (serif headings, sans text, mono hashes): nothing loaded from outside.
- **Home**: a big search box with syntax examples, live figures of the index, a category mosaic, "Most seeded" and "Just indexed",
  and how the measurement works. `?browse=1` lists the whole index without a query.
- **Results**: cards with a health meter (seeders / leechers reached, "trackers say N" when they claim more), a refine rail on wide
  screens (a sliding panel behind **Refine** on phones) and every other option in a **Filters** drawer with the search syntax. The
  old "advanced options" toggle (`localStorage.advOpen`) is gone.
- **Torrent page**: verdict, confirmed figures, 30-day chart, file tree with extension chips, "Who reports what", details and
  similar torrents in a side column.
- **Stats**: sections with a sticky table of contents, KPI cards and charts redrawn (total/rate, fitted axis, table view).
- **Admin ("Control room")**: side navigation (a scrollable bar on phones), new login dialog, same features and API calls.
- Files: `core.js` (helpers + components + charts), `search.js`, `stats.js`, `torrent.js`, `admin.js`, `ui.css`, `logo.svg`,
  `favicon.svg`; `common.js`, `app.js` and `style.css` are removed (the installer's copy deletes them). `install.sh` does not copy
  `docs/` (README images).
- README: a public cover with screenshots, features and diagrams; every technical section kept, folded.

## 5.0.0 — 2026-12-14

libtorrent is gone: the crawler always runs its own pure-Python engine (`pyengine/`) in worker processes, now with **uTP**
(BEP 29) and **peer exchange** (BEP 11). libtorrent leaked native memory on every probed torrent, and most of what it did better
(reaching peers behind NAT or that only speak uTP) is now done here:
- **uTP** shares the DHT port (nothing new to forward). Every connection starts with uTP; TCP joins after 1 s if uTP has not
  connected, and the first to connect wins. Incoming uTP connections are accepted while a probe runs, with limits (≤ 256
  half-open, ≤ 20 SYNs/s per address, no amplification).
- **PEX**: peers tell us the peers they know; up to 200 per probe are tried.
- **Re-scans** know the torrent's number of pieces, so seeders are told exactly by their bitfield and the metadata is not
  downloaded again.
- **Probes no longer end 1 s after the trackers answer**: they end early only when no connection is left to try or open, or
  after 6 s. Before, a probe cut connections that were still opening, which made "reached nobody" far too common.
- Analytics → System: the "Engines compared" card is replaced by **Peer connections** (uTP / TCP ok and failed, incoming TCP / uTP,
  PEX, scans that reached somebody or a seeder).

Install and upgrade: `install.sh` no longer asks for an engine nor installs python3-libtorrent; the virtualenv only needs
`requirements.txt` (flask, numpy, regex). The `engine` setting is dropped (old `settings.json` files are read without error);
`--engine` and `--dht-announce` in an old unit are accepted and ignored. `tools.py upgrade` deletes libtorrent's DHT state files
(`dht_state*.bin`); the engine keeps `dht_own*.bin`. The data format does not change: 4.12 can read the data.

## 4.12.0 — 2026-12-14

Dead torrents are deleted to leave disk for live ones. Every torrent now remembers when it last showed any sign of life
(new column `alive_at`: a seeder or leecher reached, DHT peers, trackers claiming peers, a DHT sighting or announce, indexing).
Once a day the service deletes those with no sign of life for 60 days (setting "Delete dead torrents after (days)", 0 = never,
at least 14; `--purge-dead-days`, `TS_PURGE_DEAD_DAYS`) that were also indexed that long ago, scanned again after their last sign
of life and missed at least 3 scans in a row. Deleted torrents leave search at once; their disk space comes back with a
**compaction**: Admin → Overview → "Dead torrents and disk" shows how many are deleted and how much compaction would free, and
"Compact now" restarts the service, rewrites the data without them before serving and rebuilds the search index (systemd only).
Also `tools.py compact --data DIR` (service stopped) and the installer, which offers it when ≥ 10 % are deleted (`TS_COMPACT=y`).
Compaction checks the free disk first, verifies the result and puts the previous files back on any failure.
Data: the new column is filled from what is already stored (`tools.py upgrade`, or in the background on the first start);
nothing is deleted until that is done. 4.11 can still read the data (it ignores the column) until a compaction.

## 4.11.0 — 2026-12-14

Web redesign: the whole screen is used and everything is more compact, with every function kept. One header bar holds the
brand, tabs, the search box (also on torrent pages, where it starts a new search), auto-refresh, status and theme. Search
results take the full width with the refine groups in a side bar on wide screens (folded behind "Refine" on phones);
analytics, torrent pages and the admin panel fill as many columns as fit (settings are one table per group, side by side);
table heads and toolbars stay under the header while scrolling. The admin panel can be opened on a phone with the URL
`/#admin` (password prompt, or the panel if the session is open); nothing visible advertises it. No data conversion.

## 4.10.2 — 2026-12-14

Code-scanning and CI fixes. The own engine's DHT write tokens are now an HMAC-SHA256 of the asking IP with a rotating 16-byte
secret (was a plain SHA-1; tokens are opaque, other nodes are not affected; checked in constant time). Settings validation
returns its messages as values (`settings.check`, `Manager.problem`, `password_problem`): the admin API answers with them
without passing exception text to the client. The settings test no longer depends on running outside systemd (CI runners are
systemd services). No data conversion.

## 4.10.1 — 2026-12-14

Memory growth made visible, and less of it. With 4.10.0 the workers no longer blow up but still grow a few MB per minute
under heavy load (~7–8 KB per finished probe, 6× less than 4.9), until the recycling net catches them. Now every worker runs
garbage collection + malloc trim every minute (not only under memory pressure) and reports what it gave back; its
diagnostics also count libtorrent's own structures (DHT node cache, stored peers and items, DHT observers, peers, torrents
by state, disk and rate-limiter queues). Analytics → Crawler processes shows each worker's growth over the last hour (MB/h)
and its diagnostics (hover the memory cell; counts only); "Program memory" adds the workers' growth and the KB kept per
finished probe (`/api/stats` → `memory.workers_mb_h`, `kb_per_probe`, `trim_freed_mb`). Admin → Overview reports a leak
when the workers keep growing for an hour after warming up (2 h), before any recycle. Code clean-up: unused functions and
imports removed. No data conversion.

## 4.10.0 — 2026-12-13

Memory that stays flat with worker processes. With 7 workers the service grew ~40 MB/min until the kernel killed it: each
worker kept full copies of structures sized for a single process (30,000 BEP 51 nodes, a 200,000-hash memory, libtorrent's
DHT store and alert queue) and re-ran the whole web program (Flask, the Store, numpy) because spawn re-executes the main script.
Now those caps are totals split among the workers, the hash memory uses 20-byte keys, peer lists are dropped once a probe
starts, workers do not load the web/Store/numpy (~10 MB at rest), and they give memory back when the guard asks. The memory
guard counts the whole service (main + workers, or the service cgroup if higher) against an effective budget of at most 85 %
of the hard limit; the budget is at most 60 % of the machine/container (installer and panel). Safety net: a worker above its
share of the budget is recycled in order (DHT state saved, probes requeued, restarted at once, at most one per minute) and
reported as a leak. Admin → Overview tells a leak (bug: send the `memory:` lines of the journal) from a real shortage of RAM
(how much to add, or one worker fewer). Analytics: "Program memory" is the whole service with its parts; "Crawler
processes" shows memory / cap and recycles per worker. No data conversion.

## 4.9.1 — 2026-12-13

Installer fixes after an update from an incomplete copy (without `pyengine/`) stopped at the self-test and left the service down.
`install.sh` now checks, before asking anything or changing the system, that every file the service needs is there (list
`REQUIRED_FILES`) and stops listing the missing ones. A step that fails after the service was stopped no longer leaves it down:
before the data conversion the previous code is restored from `<dir>.prev` and started again; after it, the new version is started;
a failed conversion still leaves it stopped with the backup. No data conversion.

## 4.9.0 — 2026-12-13

An own crawler engine, without libtorrent (`pyengine/`, pure Python with asyncio, standard library only), selectable with the new
setting Crawler engine (`--engine`, `TS_ENGINE`, panel and installer): `libtorrent` (default), `own`, or `mixed` (alternating worker
by worker, at least 2) to compare them. It is a DHT node of its own (answers ping, find_node, get_peers, announce_peer and
sample_infohashes so other nodes keep sending traffic; iterative lookups; BEP 42 node id from the external IP voted by 10 different
nodes; BEP 51 sampling), connects to peers with encryption (MSE/PE, plain again if refused) or plain, reads have_all / bitfield to
tell seeders and fetches the metadata with ut_metadata, checking its SHA-1. Trackers: batched UDP scrapes, UDP announces (peers to
connect to, "stopped" afterwards), batched HTTP scrapes. Same probe rules, timeouts, health breakdown and failure reasons as the
libtorrent engine; its DHT state goes to `dht_own-<i>.bin`. Not done: uTP, PEX, IPv6 DHT. Analytics → System: "Engines compared"
card (metadata success, time, failure reasons, peers and seeders reached, CPU per probe) from new per-engine counters
`eng_<lt|own>_*`; the Crawler processes card shows each worker's engine. The advisor says which engine finds more metadata after
500 probes each. `app.py --selftest` (run by install.sh) also checks the own engine on 127.0.0.1. No data conversion.

## 4.8.0 — 2026-12-13

The crawler uses every core. It runs as several worker processes (`--workers`, `TS_WORKERS`, default 0 = cores − 1, at most 8 and one
per ~150 MB of memory budget), each with its own libtorrent session and DHT node on its own port (DHT port + i: forward the whole range).
The main process keeps the single data store and a coordinator that hands out the probes with the same rules as before and applies
what the workers find, in batches. Known DHT nodes are split between workers; live settings, the memory guard level and BEP 51
back-pressure reach every worker; their memory and CPU count in the budget and the charts. A worker that dies is restarted and its
probes go back to the queue; each one saves its DHT routing table on stop (`dht_state-<i>.bin`, worker 0 keeps `dht_state.bin`).
`install.sh` asks the number of workers, checks and opens the port range and sizes probes, attempts and connections per worker.
Analytics → System: "Crawler processes" card, store dispatch time in the loop chart, new history gauges `workers`, `dispatch_ms`.
Admin: workers in the scaling table, more/fewer workers suggestions, per-worker incoming-connection warnings. One process
(`--workers 1`, and machines with 1–2 cores) works as in 4.7. No data conversion.

## 4.7.0 — 2026-12-13

A compact admin panel that suggests and changes the configuration. Sub-tabs (Overview · Settings · Trackers · Hide rules · Hidden ·
Peers · AI moderation) with short help folded under "How it works". Overview: suggestions from the measured load (more or fewer
probes, connection attempts and connections for the cores and memory, larger re-scan share, batch scrape, give-up without peers,
memory budget; plus warnings: default password, no incoming connections, trackers that never answer, disk or memory running out),
each with an "Apply" button; a forecast (scans needed vs done and time to catch up, indexing pace, days of disk, memory trend, CPU)
and a scaling table of what 2 / 4 / 8 cores would do. Settings: every installer option and the crawler knobs in one dense form,
saved in `data/settings.json`, most applied at once (ports and address on restart, with a "Restart service" button under systemd;
the AI server's port and threads by `install.sh`); each value shows whether it comes from the panel, the unit or the default.
Optional auto-tune (off by default): one safe step at most every 30 min, undone if the CPU brake or the memory guard trips.
The admin password can be changed in the panel (hash in `data/admin_password.hash`, other sessions end). `install.sh` reads the
panel's settings as defaults (TS_* > panel > unit > suggested), lists them in the summary and keeps the panel's password unless a
new one is given. New history gauges `mem_mb`, `rprobes`. `tools.py settings show|set|reset|clear-password`. No data conversion.

## 4.6.0 — 2026-12-13

Health scans that keep up with the catalogue. Unconfirmed and quiet torrents that nobody answers are spaced out (12 h → 24 h →
2 d → 3 d, new column `miss`); overdue torrents are taken by relative lateness, and one announced in the DHT after its last scan
goes first (column `ann_at`); a re-scan connects straight to whoever announced or seeded it in the last 24 h. The share of probe
slots for re-scans adapts to the backlog (15 % → `--refresh-share-max` 40 %). New batch scrape (`scraper.py`, 70 hashes per UDP
packet, `--batch-scrape-pps`): pre-selects pending hashes some tracker knows and refreshes tracker figures of dead, quiet and
unanswered torrents. Probes: give up after 30 s without any candidate peer (`--nopeer-giveup` default), adaptive metadata timeout,
reasons for failure counted. CPU is measured (KPI, charts) and a CPU brake cuts probes when the crawler loop is saturated.
Analytics show scans needed vs done per hour, the adaptive share, success by queue, time until metadata and why probes fail.
`install.sh` suggests probes, connection attempts and connections from the cores and memory budget. The new columns load as
zeros from older data: no conversion needed.

## 4.5.1 — 2026-12-13

Installer: an update could stop at "useradd: invalid user name ''" when the service user came out empty. The user name is now
validated before anything changes (empty = torrentsearch, an old unit running as root moves to a service user, invalid
names are asked again or rejected with --yes), and every value read from the installed unit (user, directories, flags) is
cleaned of Windows line endings and blanks. Compiled Python files (`__pycache__`) are no longer in the repository.

## 4.5.0 — 2026-12-13

Real figures and a compact web. Seeders/peers shown, sorted and filtered are those CONFIRMED by connecting (what trackers
claim stays as a secondary figure); new health state "claimed" (trackers report a swarm nobody could reach). Periodic health
scans are visible: last/next scan per torrent, `checked:` filter and facet, coverage bar and state x freshness matrix in
Analytics, scans per hour. Torrent and site analytics cover the last 30 days at most (the 1 h · 2 years history tier is
retired). Availability is measured over the last 30 days with the list of downtimes. Compact redesign with dense result
rows and an optional global auto-refresh (off by default). The version history is no longer published (only the number).
`install.sh` converts the data (`tools.py upgrade`): confirmed figures from health.bin, 30-day uptime from the 5-min history.

## 4.4.0 — 2026-12-09

Low memory for a year of uninterrupted running in a small container: the torrent columns are a private mapping of the checkpoint instead of a copy in RAM (program memory no longer grows with the catalogue), a memory guard keeps the program under a budget (--mem-budget; slows the crawler and releases memory at 75 % / 90 %), malloc gives memory back, chunked whole-catalogue passes, smaller index delta, queues and caps, packed history, libtorrent tuned for probing, DHT-only peers not kept, MemoryHigh/MemoryMax in the systemd unit. The checkpoint format changes (converted on the first start).

## 4.3.0 — 2026-10-04

AI moderation speaks Ollama's native API (/api/generate, raw prompt, logprobs): real confidence percentages with Ollama (0.12+) instead of 0/50/100 %, and no double prompt template. Auto-detected (GET /api/version) or chosen in "Server API".

## 4.2.4 — 2026-10-04

AI moderation: the wait for each answer is editable in the panel ("Timeout per request", 600 s by default; it was a hidden 60 s), a timeout says so clearly and is retried after 30 s instead of the long network backoff.

## 4.2.3 — 2026-10-04

AI moderation: requests (and "Try it") went to the SAVED endpoint instead of the one in the form, and an old error stayed on screen after changing it. Clear errors (HTTP code, wrong API key, missing /v1/completions -> use the 'chat' type), saving the settings wakes the worker at once, and an endpoint ending in /v1 is accepted.

## 4.2.2 — 2026-10-04

install.sh: says WHY llama.cpp could not be downloaded (HTTP code / error from GitHub) and accepts a package downloaded by hand: TS_AI_LLAMA=/path/llama-bNNNN-bin-ubuntu-x64.tar.gz.

## 4.2.1 — 2026-10-04

install.sh: llama.cpp is now published as .tar.gz (it was .zip), so the local AI model server was not installed; both formats are accepted, with a fallback when the GitHub API is rate-limited.

## 4.2.0 — 2026-10-04

AI moderation (Admin): a safety model (Qwen3Guard-Gen-0.6B or Llama Guard 3 through llama.cpp, or any OpenAI-compatible endpoint) rates torrent names and first file names as NSFW/harmful and hides those above a confidence threshold. Admin list with filters (state, category, confidence, name), show again / hide / re-analyse, threshold applied instantly, switch off = nothing hidden by it. install.sh can set up the local model server (optional, ~0.7 GB RAM in its own process).

## 4.1.0 — 2026-10-04

install.sh: one-command installer/updater. Asks the settings with defaults (install and data directories, listen address — every interface by default —, web port, DHT UDP port, simultaneous downloads, admin password), installs packages, virtualenv and libtorrent, writes the systemd unit, opens the firewall, runs the self-test and starts the service. --yes for unattended, --uninstall.

## 4.0.0 — 2026-10-03

New storage engine for millions of torrents on small servers (data format change: converted once on the first start; `tools.py export-v3` rolls back). Immutable compressed metadata log, hot fields as columns (~100 B per torrent in RAM), fixed slots for health history, a daily checkpoint + health WAL instead of a journal that is re-read and compacted, and a log-structured on-disk index (sequential segments, tiered merges) replacing the SQLite file index, which wrote ~2 MB per indexed torrent. Startup in seconds, vectorized search, filters, facets, analytics and refresh scheduling.

## 3.1.2 — 2026-10-03

Fix: a full pass over an uncompacted journal (hide rules with substring/regex at startup, compaction, big phrase searches) held the parsed record of almost every torrent in RAM until it reached its latest breakdown line: GBs of peak memory that stayed allocated. Now memory stays flat.

## 3.1.1 — 2026-10-03

Memory shown in Analytics and /api/stats, split into program memory and reclaimable file cache; the page cache of whole-file passes (startup, compaction, index build, big scans) is released afterwards, so systemd/Proxmox no longer report the journal as used RAM.

## 3.1.0 — 2026-10-03

Low memory: ~1.5 KB per torrent instead of ~6.5 KB (624 -> 195 MB with 70,000 torrents). File lists, per-tracker breakdown and older history are read from the journal on demand; the file-name index lives on disk (files.idx) and now covers ALL files; packed peers and hash states. Indexing is as fast or faster; searches are 1.3-2.5x slower.

## 3.0.0 — 2026-10-03

Data files in English too: category names are written in English, and a journal from <= 2.9 is rewritten once at startup. New migrate_es.py imports Spanish-format data from data/migrate_esp. Rolling back to 2.x requires converting the data back (migrate_es.py --to-legacy).

## 2.9.0 — 2026-10-03

Web, API, logs, CLI help, code and docs in English. Data files unchanged (byte-identical journal; the historical on-disk category names are kept and translated on load/save).

## 2.8.0 — 2026-10-03

On-demand BEP 51: stops asking for samples while 2,000 are waiting (--bep51-buffer); nodes that never answer are dropped after 3 attempts; randomized rescheduling (no more long silences followed by floods).

## 2.7.0 — 2026-10-01

Version shown in the web and in /api/stats. hashes.json saved every 5 min without pending hashes (full on shutdown).

## 2.6.0 — 2026-10-01

Adaptive split of probes across queues by measured success; probes no longer announce us in the DHT (end of the ghost incoming connections); time-to-metadata histogram.

## 2.5.0 — 2026-10-01

Load-neutral libtorrent tuning: peer_connect_timeout 7 s and max_metadata_size 32 MB.

## 2.4.0 — 2026-10-01

Per-source queues and direct connection to whoever announces the torrent (announce_peer).

## 2.3.0 — 2026-09-30

Less RAM (~2 GB → ~0.65 GB with 70,000 torrents) with the same files on disk.

## 2.2.0 — 2026-09-29

20 default trackers (trackers.py) and data/trackers.txt.

## 2.1.0 — 2026-09-29

Per-tracker breakdown, seeders confirmed by connecting, magnet links with trackers, and verify.py.

## 2.0.0 — 2026-09-28

Starting point: search engine, analytics, admin panel, peers and multi-tracker health.
