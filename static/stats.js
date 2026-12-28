"use strict";
/* stats.js — the Stats tab (index.html) and the crawler status chip of the header.
   Cards are built ONCE (DEFS) and then only repainted in place, in one synchronous change: scrolling never jumps on a refresh,
   and a card under the mouse is not redrawn (its tooltip stays) until the mouse leaves. */

/* ---------------------------------------------------------------- header status chip (+ the home page's live figures) */
function setPill(cls, text) { const p = $("#pill-live"); if (!p) return; p.className = "live is-" + cls; $("#pill-text").textContent = text; }
function updatePill(st) {
  const banner = $("#demo-banner"); if (banner) banner.hidden = st.mode !== "demo";
  const lv = st.live || {};
  if (lv.error) setPill("bad", lv.error);
  else setPill("ok", lv.dht_nodes != null ? `live · ${fmtCompact(lv.dht_nodes)} nodes` : "starting…");
  if (window.paintHome) window.paintHome(st);
}
async function refreshPill() { try { updatePill(await api("/api/stats")); } catch { setPill("bad", "server unreachable"); } }

/* ---------------------------------------------------------------- state */
const RANGE_MAX = 30 * 86400;
const prefs = Object.assign({ range: 3600, view: {}, axis: {}, table: {} },
  (() => { try { return JSON.parse(store.get("prefs") || "{}"); } catch { return {}; } })());
delete prefs.auto; delete prefs.every;
if (!(prefs.range > 0) || prefs.range > RANGE_MAX) prefs.range = RANGE_MAX;
const savePrefs = () => store.set("prefs", JSON.stringify(prefs));
let statsInflight = false, statsData = null, statsBuilt = false, lastUpdate = 0;
const cards = [];
const C = { c1: "var(--c1)", c2: "var(--c2)", c3: "var(--c3)", c4: "var(--c4)" };
const UNIT = { d: 86400, h: 3600, m: 60, s: 1 }, UNIT_LABEL = { d: "day", h: "h", m: "min", s: "s" };
const unitOf = def => def.unit === "h" && prefs.range >= 7 * 86400 ? "d" : def.unit;

/* ---------------------------------------------------------------- range control */
for (const b of $$("#range button")) {
  b.classList.toggle("is-on", +b.dataset.r === prefs.range);
  b.onclick = () => {
    prefs.range = +b.dataset.r; savePrefs();
    $$("#range button").forEach(x => x.classList.toggle("is-on", x === b));
    loadStats({ force: true });
  };
}
function showUpdated() {
  const t = lastUpdate ? new Date(lastUpdate).toLocaleTimeString(LOCALE) : "";
  $("#updated").textContent = !lastUpdate ? "" : autoRefresh.every() ? `Updated ${t}` : `Data from ${t} · auto-refresh off`;
}
async function loadStats(opts = {}) {
  if (statsInflight) return;
  statsInflight = true;
  try {
    const [st, hist] = await Promise.all([api("/api/stats"), api("/api/history?seconds=" + prefs.range)]);
    updatePill(st);
    if (typeof currentTab !== "undefined" && currentTab !== "stats") return;
    statsData = { st, hist };
    const y = scrollY;
    buildStats();
    renderKpis(st, hist);
    for (const c of cards) c.paint(!!opts.force);
    if (Math.abs(scrollY - y) > 1) scrollTo(0, y);      // safety net: never move the reader's scroll
    lastUpdate = Date.now(); showUpdated(); autoRefresh.touch();
  } catch { setPill("bad", "server unreachable"); }
  finally { statsInflight = false; }
}

/* ---------------------------------------------------------------- headline figures */
// 5.5: totals of the last 30 days (stats.window_30d): the counters, sources, traffic and unique nodes/peers of the window
const win = a => a.window || { counters: a.counters || {}, sources: a.sources || [], days: 0 };
const wc = a => win(a).counters || {};
// "last 30 days", or "since <date>" while the service has run less than that with 5.5
const winText = a => !a.window ? "" : a.window.days >= 29.5 ? "last 30 days" : "since " + fmtDate(a.window.from);
const stateCount = (a, k) => ((a.health_states || []).find(x => x.name === k) || {}).count || 0;
function perHour(hist, key) {                    // change of a cumulative counter over the last hour of history
  if (!hist || hist.length < 2) return null;
  const last = hist[hist.length - 1], t0 = last.t - 3600;
  let first = null;
  for (const p of hist) { if (p.t >= t0 && p[key] != null) { first = p; break; } }
  if (!first || last[key] == null || last.t - first.t < 600) return null;
  return Math.max(0, (last[key] - first[key]) / (last.t - first.t) * 3600);
}
function growth(m) {                             // worker processes' growth over the last hour (~0 once warmed up)
  if (m.workers_mb_h == null) return "";
  return ` (${m.workers_mb_h > 0 ? "+" : ""}${fmtDec(m.workers_mb_h)} MB/h` + (m.kb_per_probe != null ? `, ${fmtDec(m.kb_per_probe)} KB kept per probe` : "") + ")";
}
function memFigure(m) {
  if (!m || m.rss_mb == null) return UI.figure("Program memory", "—", "not available on this system");
  const mb = x => fmtBytes((x || 0) * 1048576), cg = m.cgroup, g = m.guard;
  const main = m.rss_anon_mb != null ? m.rss_anon_mb : m.rss_mb;
  const total = g && g.anon_mb != null ? g.anon_mb : main + (m.workers_mb || 0);
  const budget = g ? (g.effective_mb || g.budget_mb) : null;
  const note = (g ? `budget ${mb(budget)}${g.effective_mb && g.effective_mb < g.budget_mb ? ` (set ${mb(g.budget_mb)}, capped below the limit)` : ""}` +
      `${g.level !== "normal" ? " · guard: " + g.level.toUpperCase() : ""} · ` : "") +
    `main ${mb(main)}` + (m.workers_mb ? ` · workers ${mb(m.workers_mb)}` : "") + growth(m) +
    (cg && cg.total_mb != null ? ` · the container shows ${mb(cg.total_mb)} (${mb(cg.page_cache_mb)} = file cache, freed when needed` +
      (cg.limit_mb ? `; hard limit ${mb(cg.limit_mb)})` : ")") : "");
  return UI.figure("Program memory", mb(total), note, g && g.level !== "normal" ? "warn" : null);
}
function renderKpis(st, hist) {
  const a = st.analytics, lv = st.live || {}, w = win(a), cn = wc(a), life = a.life || {}, c = a.checks, wt = winText(a);
  const okN = cn.metadata_ok || 0, failN = cn.probe_timeouts || 0, tot = Math.max(a.torrents, 1);
  const ph = perHour(hist, "torrents");
  const figs = [
    UI.figure("Torrents indexed", fmtNum(a.torrents), w.indexed != null ? `${fmtNum(w.indexed)} in the last 30 days (${fmtNum(w.indexed / 30)} per day)` : ""),
    UI.figure("Files found", fmtNum(a.files), a.file_index ? (a.file_index.backlog ? `file-name index: ${fmtNum(a.file_index.backlog)} torrents still to index`
      : `file-name index on disk: ${fmtBytes(a.file_index.bytes)}`) : ""),
    UI.figure("Size indexed", fmtBytes(a.bytes_indexed), "sum of every torrent"),
    UI.figure("With a seeder reached", fmtNum(stateCount(a, "alive")), `${fmtPct(stateCount(a, "alive"), tot)} · ${fmtNum(stateCount(a, "weak"))} leechers only · ` +
      `${fmtNum(stateCount(a, "claimed"))} unconfirmed · ${fmtNum(stateCount(a, "dead"))} dead · ${fmtNum(stateCount(a, "unknown"))} not measured`, "ok"),
    UI.figure("Infohashes discovered", fmtNum(w.hashes_discovered != null ? w.hashes_discovered : a.hashes_discovered), `${wt} · ${fmtNum(a.hashes_pending)} queued · ${fmtNum(a.hashes_retry)} to retry · ` +
      `${fmtNum(w.hashes_dropped != null ? w.hashes_dropped : a.hashes_dropped)} dropped as stale · ${fmtNum(a.hashes_failed)} without metadata`),
    UI.figure("Metadata downloads now", fmtNum(lv.active_probes), `${fmtNum(lv.refresh_probes || 0)} refreshing health · ` + (ph != null ? `${fmtNum(ph)} indexed/h · ` : "") +
      (okN + failN ? `${fmtPct(okN, okN + failN)} success (${wt})` : "")),
    c ? UI.figure("Health scans (24 h)", fmtNum(c.last_24h), (c.demand_per_h ? `≈ ${fmtNum(c.rate_per_h)}/h done, ≈ ${fmtNum(c.demand_per_h)}/h needed · ` : "") +
      `${fmtPct(c.coverage.ok, tot)} up to date · ${fmtNum(c.coverage.overdue)} overdue · ${fmtNum(c.coverage.never)} never scanned` + (c.backfilled ? "" : " · filling confirmed figures…"))
      : UI.figure("Health scans", "—"),
    UI.figure("DHT nodes", fmtNum(lv.dht_nodes), `routing table · ≈ ${fmtNum(w.nodes_seen != null ? w.nodes_seen : a.nodes_seen)} unique nodes seen (${wt})`),
    UI.figure("Connected peers", fmtNum(lv.peers_connected), `${fmtNum((lv.peers_connected || 0) + (lv.peers_half_open || 0))} connections (${fmtNum(lv.peers_half_open)} half-open) · ` +
      `≈ ${fmtNum(w.peers_seen != null ? w.peers_seen : a.peers_seen)} unique peers (${wt})`),
    UI.figure("Traffic ↓ / ↑", fmtBytes(w.rx_bytes != null ? w.rx_bytes : life.rx_bytes), `↑ ${fmtBytes(w.tx_bytes != null ? w.tx_bytes : life.tx_bytes)} (${wt}) · now ↓ ${fmtRate(lv.rx_bps)} ↑ ${fmtRate(lv.tx_bps)}`),
    UI.figure("BEP 51 sampling", lv.sampling === false ? "off" : fmtNum(cn.bep51_replies), lv.sampling === false ? "disabled (passive only)" : `replies to ${fmtNum(cn.bep51_queries)} queries (${wt})` +
      (lv.bep51_nodes_answering != null ? ` · ${fmtNum(lv.bep51_nodes_answering)} nodes answer it · ${fmtNum(lv.bep51_nodes_new)} new ones to try` : "") +
      (cn.bep51_nodes_rotated ? ` · ${fmtNum(cn.bep51_nodes_rotated)} replaced for bringing nothing new` : "")),
    memFigure(st.memory),
    lv.cpu == null ? UI.figure("CPU", "—", "not measured yet") : UI.figure("CPU", fmtDec(lv.cpu_pct) + " %",
      `of ${fmtDec(lv.cpu_cores)} core${lv.cpu_cores === 1 ? "" : "s"} · ${fmtDec(lv.cpu)} % of one core · crawler loop ${fmtDec(lv.loop_ms)} ms` +
      (lv.cpu_brake != null && lv.cpu_brake < 1 ? ` · CPU brake: probes at ${Math.round(lv.cpu_brake * 100)} %` : ""), lv.cpu_brake < 1 ? "warn" : null),
    life.availability_30d == null ? UI.figure("Availability (30 d)", "—") : UI.figure("Availability (30 d)", fmtDec(life.availability_30d) + " %",
      `up ${fmtDur(life.uptime_30d || 0)} of the last ${(life.window_30d || 0) / 86400 >= 29.5 ? "30 d" : fmtDur(life.window_30d || 0)} · ` +
      `${plural(life.outages_30d || 0, "stop")} (${fmtDur(life.downtime_30d || 0)}) · this session ${fmtDur(life.session_uptime || 0)}`),
  ];
  $("#kpis").replaceChildren(...figs);
}

/* ---------------------------------------------------------------- card definitions */
const SECTIONS = [
  ["scans", "Health scans", "Seeders and leechers are re-measured periodically: how much of the catalogue is up to date."],
  ["index", "Indexing", "From an infohash seen on the DHT to a searchable torrent with its file list."],
  ["net", "Network & DHT", "Traffic, the routing table and BEP 51 sampling."],
  ["conn", "Connections", "How the crawler reaches peers (uTP, TCP, encryption), why connections fail, and the DHT node's queries: " +
    "everything that opens an entry in a router's connection table."],
  ["content", "Content", "What the index holds and how alive it is."],
  ["system", "System", "Worker processes, CPU and the last 30 days."],
];
const SRC_NAMES = { announce: "announce_peer", get_peers: "get_peers", bep51: "BEP 51 (sampling)" };
const CHECK_LABEL = { "< 6 h": "< 6 h", "6-24 h": "6–24 h", "1-7 d": "1–7 d", "> 7 d": "> 7 d", never: "never" };
const DEFS = [
  { sec: "scans", id: "coverage", kind: "coverage", title: "Scan coverage of the catalogue", wide: true,
    get: a => a.checks && (a.window ? { ...a.checks, done_30d: a.window.checks, light_scans: a.window.light_scans, window_text: winText(a) } : a.checks) },
  { sec: "scans", id: "matrix", kind: "matrix", span2: true, title: "Health state × time since the last scan", get: a => a.checks },
  { sec: "scans", id: "scans", kind: "line", title: "Health scans done", rateOnly: true, unit: "h", series: [{ key: "chk", name: "Scans", c: C.c3 }] },
  { sec: "scans", id: "overdue", kind: "line", title: "Torrents with an overdue scan", fmt: fmtNum, int: true, axis: "fit", series: [{ key: "overdue", name: "Overdue", c: C.c4 }] },
  { sec: "index", id: "torrents", kind: "line", title: "Torrents indexed", fmt: fmtNum, cumulative: true, unit: "h", int: true, axis: "fit", series: [{ key: "torrents", name: "Torrents", c: C.c1 }] },
  { sec: "index", id: "files", kind: "line", title: "Files found", fmt: fmtNum, cumulative: true, unit: "h", int: true, axis: "fit", series: [{ key: "files", name: "Files", c: C.c1 }] },
  { sec: "index", id: "flow", kind: "line", title: "Infohash flow per minute", rateOnly: true, unit: "m",
    series: [{ key: "hashes", name: "Discovered", c: C.c1 }, { key: "ok", name: "With metadata", c: C.c3 }, { key: "fail", name: "Probes without metadata", c: C.c2 }, { key: "drop", name: "Dropped as stale", c: C.c4 }] },
  { sec: "index", id: "success", kind: "line", title: "Metadata success rate", ratio: { num: "ok", plus: "fail" }, fixedMax: 100, fmt: v => fmtDec(v) + " %", series: [{ key: "ok", name: "Success", c: C.c3 }] },
  { sec: "index", id: "byqueue", kind: "bars", title: "Metadata success by queue", fmt: v => fmtDec(v) + " %", extraHead: "Found / probed", get: a => queueRows(wc(a)) },
  { sec: "index", id: "meta_t", kind: "bars", title: "Time until the metadata arrived", extraHead: "Share", get: a => metaTimeRows(wc(a)) },
  { sec: "index", id: "whyfail", kind: "bars", title: "Why probes end without metadata", extraHead: "Share", get: a => failRows(wc(a)) },
  { sec: "index", id: "verified", kind: "line", title: "Torrents with a claimed swarm size (DHT estimate or tracker)", fmt: fmtNum, int: true, axis: "fit", series: [{ key: "verified", name: "Verified", c: C.c3 }] },
  { sec: "index", id: "queue", kind: "line", title: "Queued infohashes", fmt: fmtNum, int: true, axis: "fit", series: [{ key: "pending", name: "Queued", c: C.c1 }] },
  { sec: "net", id: "bw", kind: "line", title: "Bandwidth", fmt: fmtRate, bytes: true, series: [{ key: "rx_bps", name: "In", c: C.c1 }, { key: "tx_bps", name: "Out", c: C.c2 }] },
  { sec: "net", id: "nodes", kind: "line", title: "DHT nodes in the routing table", fmt: fmtNum, int: true, axis: "fit", series: [{ key: "dht_nodes", name: "Nodes", c: C.c1 }] },
  { sec: "net", id: "bep", kind: "line", title: "BEP 51: queries and replies per minute", rateOnly: true, unit: "m", series: [{ key: "bq", name: "Queries", c: C.c1 }, { key: "br", name: "Replies", c: C.c3 }] },
  { sec: "conn", id: "flows", kind: "line", title: "New connections per second (what fills a router's connection table)", wide: true, rateOnly: true, unit: "s",
    series: [{ key: "fu", name: "uTP attempts to peers", c: C.c1 }, { key: "ft", name: "TCP connects to peers", c: C.c2 },
             { key: "qo", name: "DHT queries sent", c: C.c3 }, { key: "qi", name: "DHT queries received", c: C.c4 }] },
  { sec: "conn", id: "transport", kind: "transport", title: "uTP and TCP: attempts and answers", wide: true,
    get: (a, st) => ({ c: a ? wc(a) : {}, lv: (st && st.live) || {}, wt: a ? winText(a) : "" }) },
  { sec: "conn", id: "outcomes", kind: "bars", title: "How outgoing connections end", wideLabel: true, extraHead: "Share", get: a => outcomeRows(wc(a)) },
  { sec: "conn", id: "hsenc", kind: "bars", title: "Handshakes: encrypted or plain", wideLabel: true, extraHead: "Share", get: a => handshakeRows(wc(a)) },
  { sec: "conn", id: "dhtq", kind: "dhtq", title: "DHT node: queries received and sent", span2: true,
    get: (a, st) => ({ c: a ? wc(a) : {}, lv: (st && st.live) || {}, wt: a ? winText(a) : "" }) },
  { sec: "conn", id: "peers", kind: "line", title: "Peer connections open", fmt: fmtNum, int: true,
    series: [{ key: "peers", name: "Connected peers", c: C.c1 }, { key: "connections", name: "Connections (incl. half-open)", c: C.c2 }] },
  { sec: "conn", id: "conns", kind: "conns", title: "Probes: PEX, DHT estimate and swarm reach", get: (a, st) => ({ c: a ? wc(a) : {}, lv: (st && st.live) || {}, wt: a ? winText(a) : "" }) },
  { sec: "content", id: "states", kind: "bars", title: "Is it still alive?", wideLabel: true,
    get: a => STATE_ORDER.map(k => (a.health_states || []).find(x => x.name === k)).filter(Boolean).map(x => ({ name: STATE_LABEL[x.name], v: x.count, extra: STATE_HELP[x.name], color: `var(--st-${x.name})` })) },
  { sec: "content", id: "cats", kind: "bars", title: "Torrents by category", extraHead: "Size", get: a => a.categories.map(x => ({ name: x.name, v: x.count, extra: fmtBytes(x.bytes) })) },
  { sec: "content", id: "sizes", kind: "bars", title: "Size distribution", get: a => a.size_buckets.map(x => ({ name: x.name, v: x.count })) },
  { sec: "content", id: "seeds", kind: "bars", title: "Seeders reached by connecting", get: a => (a.seed_buckets || []).map(x => ({ name: x.name, v: x.count })) },
  { sec: "content", id: "exts", kind: "bars", title: "Torrents with files of each type", get: a => a.extensions.map(x => ({ name: "." + x.name, v: x.count })) },
  { sec: "content", id: "src", kind: "bars", title: "How infohashes are discovered", get: a => (win(a).sources || []).map(x => ({ name: SRC_NAMES[x.name] || x.name, v: x.count })) },
  { sec: "content", id: "health", kind: "bars", title: "Evidence behind the figures", wideLabel: true,
    get: a => [{ name: "Crawler connected", v: a.health_reached || 0 }, { name: "DHT estimate or tracker answered", v: a.health_verified }, { name: "Neither answered", v: a.health_unverified }] },
  { sec: "content", id: "ages", kind: "bars", title: "Age of indexed content", get: a => (a.age_buckets || []).map(x => ({ name: x.name, v: x.count })) },
  { sec: "content", id: "top", kind: "top", title: "Most seeded torrents", wide: true, get: a => a.top_seeded || [] },
  { sec: "content", id: "deaths", kind: "line", title: "Dead torrents removed", fmt: fmtNum, cumulative: true, unit: "d", int: true, axis: "fit",
    series: [{ key: "dpg", name: "Removed", c: C.c4 }] },
  { sec: "content", id: "dead", kind: "dead", title: "Dead torrents: how long they lived", get: a => ({ c: wc(a), tomb: a.tombstones || 0, wt: winText(a) }) },
  { sec: "system", id: "workers", kind: "workers", title: "Crawler processes", wide: true, get: (a, st) => (st && st.live) || {} },
  { sec: "system", id: "cpu", kind: "line", title: "CPU of every process (% of one core)", fmt: v => fmtDec(v) + " %", series: [{ key: "cpu", name: "CPU", c: C.c1 }] },
  { sec: "system", id: "loop", kind: "line", title: "Crawler loop and store dispatch (ms)", fmt: v => fmtDec(v) + " ms",
    series: [{ key: "loop_ms", name: "Loop (slowest worker)", c: C.c3 }, { key: "dispatch_ms", name: "Store dispatch", c: C.c2 }] },
  { sec: "system", id: "life", kind: "life", title: "The last 30 days", wide: true, get: a => a.life || {} },
];

/* ---------------------------------------------------------------- indexing breakdowns (counters of the last 30 days) */
const QUEUE_NAMES = { peer: "Announced + IP:port", prio: "Priority", getpeers: "Searched (get_peers)", other: "BEP 51 samples", prescraped: "Pre-scrape hits" };
function queueRows(cn) {
  return Object.keys(QUEUE_NAMES).map(k => {
    const n = cn["probes_" + k] || 0, ok = cn["metadata_ok_" + k] || 0;
    return n ? { name: QUEUE_NAMES[k], v: Math.min(ok / n * 100, 100), extra: `${fmtNum(ok)} / ${fmtNum(n)}` } : null;
  }).filter(Boolean);
}
const META_T = [["lt10", "< 10 s"], ["lt20", "10–20 s"], ["lt30", "20–30 s"], ["lt45", "30–45 s"], ["lt60", "45–60 s"], ["lt90", "60–90 s"], ["ge90", "≥ 90 s"]];
function shareRows(pairs) {
  const tot = pairs.reduce((x, [, , v]) => x + v, 0);
  return tot ? pairs.map(([, name, v]) => ({ name, v, extra: fmtDec(v / tot * 100) + " %" })) : [];
}
const metaTimeRows = cn => shareRows(META_T.map(([k, name]) => [k, name, cn["meta_t_" + k] || 0]));
const failRows = cn => shareRows([["fail_nopeers", "No peer found", cn.fail_nopeers || 0], ["fail_noconnect", "No peer accepted", cn.fail_noconnect || 0],
                                  ["fail_nometa", "Connected, no metadata", cn.fail_nometa || 0]]);

const viewOf = def => def.rateOnly || def.ratio ? "rate" : (def.cumulative && prefs.view[def.id]) || "total";
const axisOf = def => prefs.axis[def.id] || (viewOf(def) === "total" && def.axis) || "zero";

/* ---------------------------------------------------------------- build once */
function buildStats() {
  if (statsBuilt) return;
  statsBuilt = true;
  const frag = document.createDocumentFragment();
  const toc = [h("button", { type: "button", onclick: () => $("#kpis").scrollIntoView({ behavior: "smooth", block: "center" }) }, "Overview")];
  for (const [id, title, sub] of SECTIONS) {
    const grid = h("div", { class: "chart-grid" });
    for (const def of DEFS.filter(d => d.sec === id)) { const card = makeCard(def); cards.push(card); grid.append(card.el); }
    frag.append(h("section", { class: "stats-sec", id: "sec-" + id },
      h("header", { class: "stats-sec__head" }, h("h2", { class: "stats-sec__title" }, title), h("p", { class: "stats-sec__sub" }, sub)), grid));
    toc.push(h("button", { type: "button", onclick: () => $("#sec-" + id).scrollIntoView({ behavior: "smooth", block: "start" }) }, title));
  }
  $("#charts").replaceChildren(frag);
  $("#stats-toc").replaceChildren(...toc);
}

function makeCard(def) {
  const card = { def, hover: false };
  const body = h("div", { class: "chart-card__body" + (def.kind === "line" ? " is-plot" : "") });
  const badge = UI.tag("fitted axis", "warn", "The Y axis does not start at 0: it magnifies small changes");
  badge.hidden = true; card.badge = badge;
  const tools = h("div", { class: "chart-card__tools" }, badge);
  if (def.kind === "line" && def.cumulative) {
    card.seg = UI.seg([["total", "Total"], ["rate", "Rate"]], viewOf(def), v => { prefs.view[def.id] = v; savePrefs(); card.paint(true); }, "View");
    tools.append(card.seg);
  }
  if (def.kind === "line" && def.fixedMax == null) {
    card.axBtn = h("button", { type: "button", class: "linkish", title: "Y axis: from 0 / fitted to the data",
      onclick: () => { prefs.axis[def.id] = axisOf(def) === "fit" ? "zero" : "fit"; savePrefs(); card.paint(true); } });
    tools.append(card.axBtn);
  }
  if (def.kind === "line" || def.kind === "bars") {
    card.tbBtn = h("button", { type: "button", class: "linkish", onclick: () => { prefs.table[def.id] = !prefs.table[def.id]; savePrefs(); card.paint(true); } });
    tools.append(card.tbBtn);
  }
  card.el = h("article", { class: "chart-card" + (def.wide ? " is-wide" : "") + (def.span2 ? " is-span2" : ""), id: "card-" + def.id },
    h("header", { class: "chart-card__head" }, h("h3", null, def.title), tools),
    def.kind === "line" && def.series.length > 1 ? legend(def.series) : null, body);
  card.el.addEventListener("mouseenter", () => { card.hover = true; });
  card.el.addEventListener("mouseleave", () => { card.hover = false; });

  card.paint = force => {
    if (!statsData || (card.hover && !force)) return;
    const { st, hist } = statsData, asTable = !!prefs.table[def.id], a = st.analytics;
    let node;
    if (def.kind === "line") {
      const mdl = lineModel(def, hist), mode = axisOf(def);
      node = asTable ? lineTable(mdl, def) : lineChart(mdl, def, mode);
      badge.hidden = asTable || !node.__fitted;
      if (card.axBtn) card.axBtn.textContent = mode === "fit" ? "Axis: fitted" : "Axis: from 0";
      if (card.seg) { card.seg.set(viewOf(def)); card.seg.btn("rate").textContent = "Rate /" + UNIT_LABEL[unitOf(def)]; }
    } else if (def.kind === "bars") {
      const rows = def.get(a);
      node = asTable ? barTable(rows, def.extraHead, def.fmt) : UI.bars(rows, def.fmt, { wideLabel: def.wideLabel });
    } else if (def.kind === "life") node = lifeTable(def.get(a), a, st);
    else if (def.kind === "coverage") node = coverage(def.get(a), st.live || {});
    else if (def.kind === "matrix") node = scanMatrix(def.get(a));
    else if (def.kind === "workers") node = workersTable(def.get(a, st));
    else if (def.kind === "conns") node = connsTable(def.get(a, st));
    else if (def.kind === "transport") node = transportCard(def.get(a, st));
    else if (def.kind === "dhtq") node = dhtCard(def.get(a, st));
    else if (def.kind === "dead") node = deadTable(def.get(a));
    else node = topTable(def.get(a));
    if (card.tbBtn) card.tbBtn.textContent = asTable ? "Chart" : "Table";
    body.replaceChildren(node);
  };
  return card;
}

/* ---------------------------------------------------------------- series models */
function medStep(T) {
  const d = [];
  for (let i = 1; i < T.length; i++) d.push(T[i] - T[i - 1]);
  d.sort((a, b) => a - b);
  return d.length ? d[Math.floor(d.length / 2)] : 10;
}
// rate of a cumulative counter over a sliding window; broken at gaps (restarts) and missing values
function rateArr(T, X, perSec, win) {
  const n = T.length, out = new Array(n).fill(null);
  if (n < 2) return out;
  const med = medStep(T), gap = Math.max(60, med * 4), w = Math.max(win, med * 3);
  let j = 0, segStart = 0;
  for (let i = 0; i < n; i++) {
    if (i > 0 && T[i] - T[i - 1] > gap) segStart = i;
    if (X[i] == null) continue;
    j = Math.max(j, segStart);
    while (j + 1 < i && T[i] - T[j + 1] >= w) j++;
    if (X[j] != null && T[i] - T[j] >= w * 0.8) out[i] = Math.max(0, (X[i] - X[j]) / (T[i] - T[j]) * perSec);
  }
  return out;
}
function lineModel(def, hist) {
  const T = hist.map(p => p.t), get = k => hist.map(p => (p[k] == null ? null : p[k]));
  const view = viewOf(def);
  if (def.ratio) {
    const a = rateArr(T, get(def.ratio.num), 1, 120), b = rateArr(T, get(def.ratio.plus), 1, 120);
    return { T, view, fmt: def.fmt, arrs: [a.map((v, i) => (v == null || b[i] == null || v + b[i] <= 0 ? null : v / (v + b[i]) * 100))] };
  }
  if (view === "rate") {
    const un = unitOf(def), u = UNIT[un], win = un === "d" ? 6 * 3600 : un === "h" ? 180 : 60, lab = " /" + UNIT_LABEL[un];
    return { T, view, fmt: v => fmtDec(v) + lab, arrs: def.series.map(s => rateArr(T, get(s.key), u, win)) };
  }
  return { T, view, fmt: def.fmt, arrs: def.series.map(s => get(s.key)) };
}
function niceStep(raw) {
  const e = Math.pow(10, Math.floor(Math.log10(raw))), f = raw / e;
  return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 2.5 ? 2.5 : f <= 5 ? 5 : 10) * e;
}
function yScale(arrs, mode, def, integer) {
  if (def.fixedMax != null) return { min: 0, max: def.fixedMax, ticks: [0, 25, 50, 75, 100], fitted: false };
  let mn = Infinity, mx = -Infinity;
  for (const a of arrs) for (const v of a) if (v != null) { if (v < mn) mn = v; if (v > mx) mx = v; }
  let lo, hi;
  if (mode === "fit") {
    let span = mx - mn; if (span <= 0) span = Math.max(Math.abs(mx) * 0.02, 1);
    lo = mn - span * 0.12; hi = mx + span * 0.12;
    if (mn >= 0 && lo < 0) lo = 0;
  } else { lo = 0; hi = mx > 0 ? mx : 1; }
  const u = def.bytes ? Math.pow(1024, Math.max(0, Math.floor(Math.log(Math.max(hi, 1)) / Math.log(1024)))) : 1;
  lo /= u; hi /= u;
  let step = niceStep((hi - lo) / 4);
  if (integer && u === 1) step = Math.max(step, 1);
  const min = Math.floor(lo / step + 1e-9) * step; let max = Math.ceil(hi / step - 1e-9) * step;
  if (max <= min) max = min + step;
  const ticks = [];
  for (let v = min; v <= max + step * 1e-6; v += step) ticks.push(Number((v * u).toPrecision(12)));
  return { min: min * u, max: max * u, ticks, fitted: mode === "fit" && min > 0 };
}
function lineChart(mdl, def, mode) {
  const { T, arrs, fmt } = mdl;
  if (T.length < 2 || !arrs.some(a => a.some(v => v != null)))
    return UI.empty("Collecting data…", def.rateOnly || mdl.view === "rate" ? "The rate needs a few minutes of history." : "One point every 10 seconds.");
  const sc = yScale(arrs, mode, def, !!def.int && mdl.view === "total");
  const el = plot({ T, arrs, fmt, title: def.title, min: sc.min, max: sc.max, ticks: sc.ticks, gap: Math.max(60, medStep(T) * 4),
    series: def.series.map(s => ({ name: s.name, c: s.c, area: def.series.length === 1 })) });
  el.__fitted = sc.fitted;
  return el;
}
function lineTable(mdl, def) {
  const idx = [];
  for (let i = mdl.T.length - 1; i >= 0 && idx.length < 30; i--) idx.push(i);
  const long = mdl.T[mdl.T.length - 1] - mdl.T[0] > 2 * 86400;
  return UI.table(["Time", ...def.series.map(s => s.name)], idx.map(i => h("tr", null, h("td", null, long ? fmtDateTime(mdl.T[i]) : fmtTime(mdl.T[i], true)),
    mdl.arrs.map(a => h("td", null, a[i] == null ? "—" : mdl.fmt(a[i]))))));
}
function barTable(rows, extraHead, fmt) {
  const f = fmt || fmtNum, ex = rows.some(r => r.extra);
  return UI.table(["Name", fmt ? "Value" : "Count", ex ? extraHead || "Size" : null].filter(Boolean),
    rows.map(r => h("tr", null, h("td", null, r.name), h("td", null, f(r.v)), ex ? h("td", null, r.extra || "") : null)));
}

/* ---------------------------------------------------------------- special cards */
function workersTable(lv) {
  const ws = lv.workers || [];
  if (!ws.length) return UI.empty("No crawler process yet", "They start a few seconds after the service.");
  const diag = w => w.diag ? Object.keys(w.diag).sort().map(k => `${k}=${w.diag[k]}`).join(" ") : "";
  return h("div", { class: "stack" },
    h("div", { class: "chips" },
      UI.tag(`${lv.workers_alive}/${lv.workers_total} running`, lv.workers_alive === lv.workers_total ? "ok" : "bad"),
      UI.tag(`CPU ${fmtDec(lv.cpu || 0)} % of one core (${fmtDec(lv.cpu_pct || 0)} % of ${fmtDec(lv.cpu_cores || 0)} cores)`),
      UI.tag(`store dispatch ${fmtDec(lv.dispatch_ms || 0)} ms`),
      lv.memory_level ? UI.tag("memory guard active", "warn") : null,
      lv.workers_mb_h != null ? UI.tag("growth" + growth(lv)) : null,
      lv.trim_freed_mb ? UI.tag(`malloc trims gave back ${fmtNum(lv.trim_freed_mb)} MB`) : null,
      lv.cpu_balance != null && ws.length > 1 ? UI.tag(lv.cpu_balance ? "probes balanced by CPU" : "even probe shares", null,
        "Admin → Settings → Worker balance: the probes move towards the workers with less CPU, a small step every few minutes") : null),
    UI.table(["#", "DHT port", ["State", null, "is-left"], "DHT nodes", ["DHT node", "full: answers other nodes · read-only (BEP 43): only asks"], "Probes", ["Share", "Part of the probes (and of the connection budget) this worker gets: even, or moved by the CPU balance"], "CPU", "Loop", "↓ / ↑", "Incoming", ["Memory / cap", "Hover a worker's memory for the sizes of its structures"], ["MB/h", "Growth over the last hour (shown after 10 min): ~0 once warmed up"]],
      ws.map(w => h("tr", { class: w.alive ? "" : "is-bad" },
        h("td", null, String(w.i)), h("td", { class: "mono" }, String(w.port)),
        h("td", { class: "is-left", title: w.error || "" }, w.alive ? UI.tag(`up ${fmtDur(w.uptime)}` + (w.restarts ? ` · ${w.restarts} restart(s)` : ""), "ok") : UI.tag("down" + (w.error ? ": " + w.error : ""), "bad")),
        h("td", null, fmtNum(w.dht_nodes || 0)), h("td", null, w.dht_ro == null ? "—" : w.dht_ro ? "read-only" : "full"), h("td", null, fmtNum(w.probes || 0)),
        h("td", null, w.share != null ? fmtDec(w.share * 100) + " %" : "—"),
        h("td", { class: (w.cpu || 0) > 85 ? "is-warn" : "" }, w.cpu != null ? fmtDec(w.cpu) + " %" : "—"),
        h("td", { title: w.cpu_brake < 1 ? "CPU brake active" : "" }, w.loop_ms != null ? fmtDec(w.loop_ms) + " ms" + (w.cpu_brake < 1 ? " ⚠" : "") : "—"),
        h("td", null, `${fmtRate(w.rx_bps || 0)} / ${fmtRate(w.tx_bps || 0)}`),
        h("td", { class: w.incoming || w.dht_ro ? "" : "is-warn", title: w.incoming ? "" : w.dht_ro ? "Read-only DHT node: other nodes stop writing to it" : "No incoming connection: is this port forwarded?" }, fmtNum(w.incoming || 0)),
        h("td", { class: w.recycles ? "is-warn" : "", title: (w.recycles ? `Recycled ${w.recycles} time(s) for memory: a leak to report\n` : "") + diag(w) },
          (w.mem_mb != null ? fmtNum(w.mem_mb) + (w.cap_mb ? " / " + fmtNum(w.cap_mb) : "") + " MB" : "—") + (w.recycles ? ` · ${w.recycles} recycle(s)` : "")),
        h("td", { class: (w.mb_h || 0) > 20 ? "is-warn" : "" }, w.mb_h != null ? (w.mb_h > 0 ? "+" : "") + fmtDec(w.mb_h) : "—")))));
}
function connsTable(d) {
  const c = d.c, g = n => c[n] || 0;
  const scans = g("scans");
  const rows = [
    ["PEX messages", fmtNum(g("pex_msgs")), "Peer exchange (BEP 11): connected peers telling us about other peers"],
    ["Peers learnt by PEX", `${fmtNum(g("pex_peers"))} · ${fmtNum(g("pex_connects"))} connected`],
    ["DHT scrape answers (BEP 33)", fmtNum(g("bep33_replies")), "DHT nodes that answered a get_peers with Bloom filters of the seeders and leechers they store"],
    ["Measurements with a DHT estimate", fmtPct(g("bep33_probes"), scans), "Health measurements whose lookup brought at least one BEP 33 answer"],
    [`Health measurements (${d.wt || "total"})`, fmtNum(scans)],
    ["…reaching some peer", fmtPct(g("scans_reached"), scans)],
    ["…reaching a seeder", fmtPct(g("scans_seeded"), scans)],
    ["Seeders reached per measurement", scans ? fmtDec(g("seeds_reached") / scans) : "—"],
    ["Metadata probes where nobody accepted", fmtPct(g("fail_noconnect"), g("metadata_ok") + g("fail_nopeers") + g("fail_noconnect") + g("fail_nometa")),
     "Share of the finished metadata probes where every connection attempt failed"],
    ["Metadata probes ended early", `${fmtNum(g("probe_idle_end"))} · ${fmtPct(g("probe_idle_end"), g("fail_nopeers") + g("fail_noconnect") + g("fail_nometa"))} of the failed ones`,
     "Failed probes that ended once nothing was left to try (DHT searches done, every peer tried) instead of waiting for the timeout: their slot went to another hash or a re-scan"],
    ["Failed hashes not probed again", fmtNum(g("failed_skipped")),
     "Times a hash that gave no metadata lately showed up again and was ignored (Admin → Settings → Failed hashes)"],
    ["get_peers hashes held back", fmtNum(g("getpeers_held")),
     "Times a slot skipped the get_peers queue because it already had its share of the metadata probes (Admin → Settings: get_peers hashes)"],
  ];
  return h("dl", { class: "facts" }, rows.map(([label, v, tip]) => [h("dt", { title: tip || null }, label), h("dd", null, v)]));
}
/* ---------------------------------------------------------------- 5.7: Connections (counters of the last 30 days) */
const since57 = UI.note.bind(null, "Counted from version 5.7 on: the figures appear as connections are made.");
// how an outgoing session ended: the BitTorrent handshake, or why not ("no answer": nothing came back in time, uTP 3 s / TCP 7 s;
// "opened, no handshake": encryption refused, closed, another torrent; "probe ended first": still opening when the probe finished)
const OUTCOMES = [["hs_out", "Handshake done", "var(--ok)"], ["conn_fail_timeout", "No answer", "var(--c4)"],
                  ["conn_fail_refused", "Refused", "var(--c2)"], ["conn_fail_unreach", "No route", "var(--c3)"],
                  ["conn_hs_fail", "Opened, no handshake", "var(--c1)"], ["conn_fail_other", "Other error", "var(--ink-4)"],
                  ["conn_cancelled", "Probe ended first", "var(--ink-4)"]];
function outcomeRows(cn) {
  const val = k => k === "hs_out" ? (cn.hs_out_mse || 0) + (cn.hs_out_plain || 0) : cn[k] || 0;
  const tot = OUTCOMES.reduce((x, [k]) => x + val(k), 0);
  return tot ? OUTCOMES.map(([k, name, color]) => ({ name, v: val(k), color, extra: fmtPct(val(k), tot) })) : [];
}
function handshakeRows(cn) {
  const rows = [["hs_out_mse", "Outgoing, encrypted (MSE)"], ["hs_out_plain", "Outgoing, plain"], ["hs_in_mse", "Incoming, encrypted (MSE)"], ["hs_in_plain", "Incoming, plain"]];
  const tot = rows.reduce((x, [k]) => x + (cn[k] || 0), 0);
  return tot ? rows.map(([k, name], i) => ({ name, v: cn[k] || 0, color: i < 2 ? C.c1 : C.c3, extra: fmtPct(cn[k] || 0, tot) })) : [];
}
const MODE_LABEL = { both: "uTP first, then TCP", utp: "uTP only", tcp: "TCP only" };
function transportCard(d) {
  const c = d.c, lv = d.lv, g = k => c[k] || 0;
  const made = g("conn_utp_ok") + g("conn_tcp_ok");
  const row = (name, k, tip) => {
    const ok = g(`conn_${k}_ok`), fail = g(`conn_${k}_fail`), att = ok + fail, p = att ? ok / att * 100 : 0;
    return h("tr", null, h("th", { class: "is-left", title: tip }, name), h("td", null, fmtNum(att)), h("td", { class: "is-ok" }, fmtNum(ok)), h("td", null, fmtNum(fail)),
      h("td", { class: "is-strong" }, att ? fmtDec(p) + " %" : "—"), h("td", null, fmtPct(ok, made)),
      h("td", { class: "is-left" }, h("div", { class: "stackbar stackbar--thin", role: "img", "aria-label": `${fmtDec(p)} % answered` },
        att ? [h("i", { style: `flex-basis:${p.toFixed(2)}%;background:var(--ok)`, title: `${fmtNum(ok)} connected` }),
               h("i", { style: `flex-basis:${(100 - p).toFixed(2)}%;background:var(--c4)`, title: `${fmtNum(fail)} failed` })] : null)));
  };
  const mode = lv.peer_transport || "both", joined = g("conn_tcp_joined"), utpAtt = g("conn_utp_ok") + g("conn_utp_fail");
  return h("div", { class: "stack" },
    h("div", { class: "chips" },
      UI.tag("Transport: " + (MODE_LABEL[mode] || mode)),
      mode === "both" && lv.tcp_after_s != null ? UI.tag(`TCP joins after ${fmtDec(+lv.tcp_after_s)} s`) : null,
      lv.encryption ? UI.tag("Encryption: " + lv.encryption) : null,
      UI.tag(`${fmtNum(lv.peers_connected || 0)} connected · ${fmtNum(lv.peers_half_open || 0)} opening now`)),
    utpAtt + g("conn_tcp_ok") + g("conn_tcp_fail") ? UI.table([["Transport", null, "is-left"], "Attempts", "Connected", "Failed", "Answered", ["Share", "Of the connections made"], ["", null, "is-left"]],
      [row("uTP", "utp", "uTP (BEP 29) over the DHT UDP port: tried first. A uTP attempt that lost the race to TCP counts as failed"),
       row("TCP", "tcp", "TCP to the peer's port: joins uTP after the head start, or alone in TCP-only mode")]) : UI.empty("No connection yet"),
    h("dl", { class: "facts" },
      h("dt", { title: "Each one is a second connection (one more router table entry) for the same peer. Admin → Settings → Peer connections: raise “TCP joins uTP after” to have fewer" },
        "TCP joined a uTP attempt"), h("dd", null, joined ? `${fmtNum(joined)} · ${fmtPct(joined, utpAtt)} of the uTP attempts` : "—"),
      h("dt", { title: "The peer refused the encrypted handshake and was connected again in plain text (a second connection). Handshake encryption “plain” avoids it" },
        "Plain again after MSE was refused"), h("dd", null, fmtNum(g("conn_mse_retry"))),
      h("dt", { title: "Peers that connected to us (the ports are reachable): TCP and uTP" }, "Peers connecting to us"),
        h("dd", null, `TCP ${fmtNum(g("incoming_tcp"))} · uTP ${fmtNum(g("incoming_utp"))}`),
      h("dt", { title: "Addresses that did not connect (no answer, refused, no route) are skipped by every probe for a while: attempts not made (Admin → Settings → Unreachable peers)" },
        "Unreachable addresses skipped"), h("dd", null, `${fmtNum(g("dead_peer_skips"))} attempts saved · ${fmtNum(g("dead_peers_marked"))} marked · ${fmtNum(lv.dead_peers || 0)} remembered now`),
      h("dt", { title: "What the connection attempts are for. After the metadata: attempts of a probe that already had it, to count seeders (Admin → Settings → After the metadata); they are part of the new torrents' attempts" },
        "Attempts by purpose"), h("dd", null, `New torrents ${fmtNum(g("conn_try_fetch"))} · Re-scans ${fmtNum(g("conn_try_refresh"))} · After the metadata ${fmtNum(g("conn_try_after_meta"))}`),
      h("dt", { title: "Attempts to an address that had completed a handshake with us before: tried ahead of the others" },
        "Attempts to known good peers"), h("dd", null, fmtNum(g("conn_try_good"))),
      h("dt", { title: "Connections that opened but gave no BitTorrent handshake. Closed by the peer is what a peer that refuses encryption does, or one that no longer has the torrent" },
        "Opened, no handshake"), h("dd", null, `Closed by the peer ${fmtNum(g("conn_hs_closed"))} · No answer ${fmtNum(g("conn_hs_timeout"))} · Other ${fmtNum(g("conn_hs_torrent") + g("conn_hs_other"))}`)),
    UI.note(`Totals ${d.wt || "since the start"}.`));
}
const DHT_Q = [["ping", "ping"], ["find_node", "find_node"], ["get_peers", "get_peers"], ["announce_peer", "announce_peer"],
               ["sample_infohashes", "sample_infohashes (BEP 51)"], ["other", "other"]];
function dhtCard(d) {
  const c = d.c, lv = d.lv, g = k => c[k] || 0;
  const rin = DHT_Q.reduce((x, [k]) => x + g("dht_q_in_" + k), 0), rout = DHT_Q.reduce((x, [k]) => x + g("dht_q_out_" + k), 0);
  const ro = lv.dht_read_only_nodes || 0, n = lv.workers_total || (lv.workers || []).length || 0;
  if (!rin && !rout && !g("dht_q_in_dropped")) return h("div", { class: "stack" }, UI.empty("No DHT query counted yet"), since57());
  return h("div", { class: "stack" },
    h("div", { class: "chips" },
      n ? UI.tag(ro ? `${ro} of ${n} DHT nodes read-only (BEP 43)` : `${n} full DHT node${n === 1 ? "" : "s"}`, ro ? "warn" : null,
        "Read-only nodes do not answer other nodes and are not kept in their tables: fewer packets come in (Admin → Settings → DHT node)") : null,
      g("dht_q_in_ignored") ? UI.tag(`${fmtNum(g("dht_q_in_ignored"))} not answered (read-only)`) : null,
      g("dht_q_in_dropped") ? UI.tag(`${fmtNum(g("dht_q_in_dropped"))} dropped above the cap`, "warn", "More queries per second than “DHT queries answered / s”") : null,
      UI.tag(`${fmtPct(g("dht_q_timeouts"), rout)} of the sent queries got no answer`)),
    UI.table([["Query", null, "is-left"], ["Received", "Queries other nodes sent to ours"], ["", null, "is-left"], ["Sent", "Queries our lookups and sampling sent"], ["", null, "is-left"]],
      [...DHT_Q.map(([k, name]) => {
        const i = g("dht_q_in_" + k), o = g("dht_q_out_" + k);
        if (!i && !o) return null;
        const bar = (v, tot, col) => h("td", { class: "is-left" }, h("div", { class: "bars__track bars__track--cell" }, h("i", { style: `width:${tot ? Math.max(v / tot * 100, v ? 1 : 0).toFixed(1) : 0}%;background:${col}` })));
        return h("tr", null, h("th", { class: "is-left mono" }, name), h("td", null, fmtNum(i)), bar(i, rin, C.c4), h("td", null, fmtNum(o)), bar(o, rout, C.c3));
      }).filter(Boolean),
       h("tr", null, h("th", { class: "is-left" }, "Total"), h("td", { class: "is-strong" }, fmtNum(rin)), h("td"), h("td", { class: "is-strong" }, fmtNum(rout)), h("td"))]),
    // 5.8: what the lookups did not send
    h("dl", { class: "facts" },
      h("dt", { title: "Nodes that let a query time out are skipped by every lookup for a while: queries not sent (Admin → Settings → Unresponsive DHT nodes)" },
        "Silent nodes skipped"),
        h("dd", null, `${fmtNum(g("dht_q_skipped_bad"))} queries not sent (${fmtPct(g("dht_q_skipped_bad"), rout + g("dht_q_skipped_bad"))} of the lookups' queries) · ${fmtNum(g("dht_bad_marked"))} marked · ${fmtNum(lv.dht_bad || 0)} remembered now`),
      h("dt", { title: "Metadata searches that stopped once enough nodes gave peers, instead of asking every close node (Admin → Settings → DHT lookups)" },
        "Searches ended early"), h("dd", null, fmtNum(g("dht_lookups_early"))),
      h("dt", { title: "Searches that had stopped early and went on because no peer found so far gave the metadata. Metadata: probes that then succeeded (Admin → Settings → DHT lookups)" },
        "Searches resumed"), h("dd", null, `${fmtNum(g("dht_lookups_resumed"))} · ${fmtNum(g("metadata_ok_resumed"))} gave metadata`),
      h("dt", { title: "Searches that also asked the node whose BEP 51 sample listed the hash (Admin → Settings → Sampled hashes). Only it: no other node gave peers in that search. Metadata: downloaded from a peer that node gave" },
        "Node that gave the hash"),
        h("dd", null, `${fmtNum(g("origin_asked"))} asked · ${fmtPct(g("origin_gave"), g("origin_asked"))} gave peers · ${fmtPct(g("origin_only"), g("origin_asked"))} only it · ${fmtNum(g("metadata_ok_origin"))} metadata from its peers`),
      h("dt", { title: "Queries a search no longer waited for (it had ended): not counted as unanswered" },
        "Left behind when a search ended"), h("dd", null, fmtNum(g("dht_q_cancelled")))),
    UI.note(`Totals ${d.wt || "since the start"}. Every query to or from a different node is a new entry in a router's connection table.`));
}
// 5.2: torrents removed after days without any sign of life (tombstones) and how long they lived, by category
function deadTable(d) {
  const c = d.c, cats = Object.keys(c).filter(k => k.startsWith("dead_n_") && c[k]).map(k => k.slice(7));
  const rows = cats.map(cat => ({ name: cat, v: c["dead_life_s_" + cat] / c["dead_n_" + cat] / 86400, extra: `${fmtNum(c["dead_n_" + cat])} removed` }))
    .sort((x, y) => y.v - x.v);
  return h("div", { class: "stack" },
    h("dl", { class: "facts" },
      h("dt", { title: "Torrents removed by the dead-torrent purge (" + (d.wt || "total") + ")" }, "Removed as dead"), h("dd", null, fmtNum(c.dead_purged || 0)),
      h("dt", { title: "What is left of them: name, size, dates (their page answers \"removed\")" }, "Tombstones"), h("dd", null, fmtNum(d.tomb)),
      h("dt", { title: "Removed as dead, then found in the DHT again and indexed again (" + (d.wt || "total") + ")" }, "Came back"), h("dd", null, fmtNum(c.revived || 0))),
    rows.length ? UI.bars(rows, v => fmtDec(v) + " d", { wideLabel: false }) : UI.note("No dead torrent removed yet: the average life by category (from indexing to the last sign of life) appears here."));
}
function topTable(rows) {
  if (!rows.length) return UI.empty("No seeder reached yet");
  return UI.table([["Torrent", null, "is-left"], "Seeders ✓", "Leechers ✓", ["Claimed", "What the DHT estimate or trackers claim (unverified)"], "Size"],
    rows.map(r => h("tr", null,
      h("td", { class: "is-left is-wrap" }, h("a", { href: "/torrent/" + r.ih, class: "tlink" }, r.name)),
      h("td", { class: "is-ok" }, fmtNum(r.seeders)), h("td", null, fmtNum(r.peers)),
      h("td", { class: "muted" }, r.claimed_seeders != null ? fmtNum(r.claimed_seeders) : "—"), h("td", null, fmtBytes(r.size)))));
}
const TIER_LABEL = { raw: "10 s · last 24 h", m5: "5 min · last 30 days" };
function lifeTable(life, a, st) {
  const w = win(a), wt = winText(a) || "since the start", days = Math.max(w.days || 0, 1 / 24);
  const downs = life.downtimes_30d || [];
  const disc = w.hashes_discovered || 0;
  const rows = [
    ["Running version", st && st.version ? "v" + st.version : "—"],
    ["Window", a.window ? (a.window.days >= 29.5 ? `the last 30 days (from ${fmtDateTime(a.window.from)})` :
      `since ${fmtDateTime(a.window.from)} (${fmtDur(a.window.days * 86400)}: the counts reach 30 days once the service has run that long)`) : "—"],
    ["Availability (30 d)", life.availability_30d == null ? "—" : `${fmtDec(life.availability_30d)} % · up ${fmtDur(life.uptime_30d)} of ${fmtDur(life.window_30d)} · this session ${fmtDur(life.session_uptime || 0)}`],
    ["Stops (30 d)", downs.length ? h("ul", { class: "plain" }, downs.slice(0, 8).map(([f, t, s]) => h("li", null, `${fmtDateTime(f)} → ${fmtDateTime(t)} (${fmtDur(s)})`)),
      downs.length > 8 ? h("li", { class: "muted" }, `… and ${downs.length - 8} more`) : null) : "none"],
    ["Traffic", `↓ ${fmtBytes(w.rx_bytes || 0)} · ↑ ${fmtBytes(w.tx_bytes || 0)} (${wt}; average ${fmtRate(((w.rx_bytes || 0) + (w.tx_bytes || 0)) / (days * 86400))})`],
    ["Torrents indexed (30 d)", w.indexed != null ? `${fmtNum(w.indexed)} (${fmtNum(w.indexed / 30)}/day) · ${fmtNum(a.torrents)} in the index` : fmtNum(a.torrents)],
    ["Infohashes discovered", `${fmtNum(disc)} (${wt}; ${fmtNum(disc / days)}/day)` + (disc && w.indexed != null && days >= 29.5 ? ` · ${fmtDec(w.indexed / disc * 100)} % ended up indexed` : "")],
    ["Unique seen (estimate ±2 %)", `≈ ${fmtNum(w.nodes_seen || 0)} DHT nodes · ≈ ${fmtNum(w.peers_seen || 0)} peers (${wt})`],
    ["Health evidence", `crawler connected to ${fmtNum(a.health_reached || 0)} · a tracker answered for ${fmtNum(a.health_verified)} of ${fmtNum(a.torrents)} torrents`],
    ...Object.entries(life.coverage || {}).map(([k, v]) => ["History " + (TIER_LABEL[k] || k), v.points ? `${fmtNum(v.points)} points · since ${fmtDateTime(v.from)}` : "no data yet"]),
  ];
  return h("dl", { class: "facts facts--wide" }, rows.map(([k, v]) => [h("dt", null, k), h("dd", null, v)]));
}
const COV_PARTS = [["ok", "Up to date", "var(--st-alive)", "scanned within the interval of its state"],
                   ["soon", "Due within 1 h", "var(--c1)", "its next scan is due within the hour"],
                   ["overdue", "Overdue", "var(--c4)", "its next scan is past due: waiting for a free probe slot"],
                   ["never", "Never scanned", "var(--c2)", "only its metadata was fetched; seeders/peers never measured"]];
// the re-scan intervals in force (analytics checks.intervals_h, 5.6: they are settings), e.g. "alive 6 h, weak 12 h…"
const fmtHours = v => v >= 48 && v % 24 === 0 ? `${v / 24} d` : `${fmtDec(v)} h`;
function intervalsText(iv) {
  if (!iv) return "";
  const parts = [["alive", "alive"], ["weak", "leechers only"], ["quiet", "quiet"], ["claimed", "unconfirmed"], ["dead", "dead"]]
    .filter(([k]) => iv[k] != null).map(([k, l]) => `${l} ${fmtHours(iv[k])}`);
  return parts.join(", ") + (iv.backoff_max != null ? `; quiet and unconfirmed ones spaced out up to ${fmtHours(iv.backoff_max)} while nobody answers` : "");
}
function coverage(c, lv) {
  if (!c) return UI.empty("No data yet");
  const ivText = intervalsText(c.intervals_h);
  const helpOf = (k, help) => k === "ok" && ivText ? `${help} (${ivText})` : help;
  const cv = c.coverage, tot = Math.max(COV_PARTS.reduce((x, [k]) => x + (cv[k] || 0), 0), 1);
  const pct = k => (cv[k] || 0) / tot * 100;
  return h("div", { class: "stack" },
    h("div", { class: "stackbar", role: "img", "aria-label": COV_PARTS.map(([k, l]) => `${l} ${fmtDec(pct(k))} %`).join(", ") },
      COV_PARTS.map(([k, l, col, help]) => pct(k) > 0 ? h("i", { style: `flex-basis:${pct(k).toFixed(2)}%;background:${col}`, title: `${l}: ${fmtNum(cv[k])} torrents (${fmtDec(pct(k))} %) — ${helpOf(k, help)}` }) : null)),
    h("div", { class: "keys" }, COV_PARTS.map(([k, l, col, help]) => h("div", { class: "keys__item", title: helpOf(k, help) },
      h("i", { style: `background:${col}` }), h("span", null, l), h("b", null, fmtNum(cv[k] || 0)), h("small", null, fmtDec(pct(k)) + " %")))),
    c.demand_per_h ? UI.note(`Needed ≈ ${fmtNum(c.demand_per_h)} scans/h to keep everything up to date · doing ≈ ${fmtNum(c.rate_per_h)}/h` +
      (lv.refresh_target != null ? ` · ${fmtNum(lv.refresh_target)} of ${fmtNum(lv.max_probes_now)} probe slots re-scan now (${fmtDec((lv.refresh_share_now || 0) * 100)} %: the share grows while scans are overdue)` : "") +
      (lv.rescan_batch != null ? ` · ${fmtNum(lv.refresh_probes || 0)} re-scans running, ${fmtNum(lv.rescan_lined_up || 0)} lined up (up to ${fmtNum(lv.rescan_batch)} per pass every ${lv.rescan_refill_s} s; last pass ${fmtNum(lv.rescan_pass_ms || 0)} ms, ${fmtNum(lv.rescan_pass_picked || 0)} picked)` : "") +
      (c.light_scans ? ` · ${fmtNum(c.light_scans)} light tracker-only refreshes (batch scrape) of dead, quiet and unanswered torrents` : "")) : null,
    UI.note(`${fmtNum(c.last_24h)} torrents scanned in the last 24 h · ${fmtNum(c.done_30d != null ? c.done_30d : c.done)} scans ${c.window_text || "in total"}. ` +
      "A scan looks the swarm up in the DHT (peers + a BEP 33 seeders estimate) and connects to the peers until the lookup ends (≥ 6 s); only peers that accept the connection count. " +
      (ivText ? `Re-scanned by state: ${ivText}.` : "Torrents nobody answers are spaced out.") + (c.backfilled ? "" : " Filling the confirmed figures of the existing catalogue…")));
}
function scanMatrix(c) {
  if (!c) return UI.empty("No data yet");
  const idx = Object.fromEntries(c.states.map((k, i) => [k, i]));
  const rows = STATE_ORDER.filter(k => k in idx).map(k => [k, c.matrix[idx[k]]]);
  const max = Math.max(1, ...rows.flatMap(([, r]) => r));
  const cell = (n, k, b) => h("td", { class: "heat" + (n ? "" : " is-zero"), title: `${STATE_LABEL[k]} · last scan ${CHECK_LABEL[b] || b}: ${fmtNum(n)} torrents`,
    style: n ? `--heat:${Math.round(10 + Math.sqrt(n / max) * 72)}%` : null }, n ? fmtCompact(n) : "·");
  return h("div", { class: "stack" },
    UI.table([["State", null, "is-left"], ...c.buckets.map(b => CHECK_LABEL[b] || b), "Total"],
      rows.map(([k, r]) => h("tr", null, h("th", { class: "is-left", title: STATE_HELP[k] }, UI.state(k)), r.map((n, j) => cell(n, k, c.buckets[j])),
        h("td", { class: "is-strong" }, fmtNum(r.reduce((x, y) => x + y, 0))))), "tbl--heat"),
    UI.note("Darker = more torrents. A row filling the right-hand columns is a state whose torrents are not being re-scanned."));
}
