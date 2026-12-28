"use strict";
/* torrent.js — the torrent page /torrent/<infohash> (shared helpers and components in core.js). */
const IH = location.pathname.split("/").filter(Boolean).pop().toLowerCase();
const FROM_Q = new URLSearchParams(location.search).get("q") || "";
const main = $("#tmain");
const HISTORY_DAYS = 30;                          // the API only sends the last 30 days of measurements

// the header search box: suggestions go straight to the results page
attachSuggest($("#q"), $("#ac"), v => { location.href = "/?q=" + encodeURIComponent(v); });
if (FROM_Q) $("#q").value = FROM_Q;

(async function init() {
  let t;
  try { t = await api("/api/torrent/" + IH); }
  catch (e) { return e.status === 410 && e.data && e.data.gone ? renderGone(e.data) : renderMissing(e.status === 404); }
  document.title = t.name + T(" · DHT Search");
  render(t);
  api(`/api/torrent/${IH}/related`).then(renderRelated).catch(() => renderRelated([]));
  autoRefresh.touch();
  autoRefresh.set(refreshHealth);                // header refresh / auto-refresh: only the health figures are repainted
})();

// re-reads the torrent and repaints the health and sources panels (the file tree keeps its state)
async function refreshHealth() {
  const t = await api("/api/torrent/" + IH);
  const isAdmin = Array.isArray(t.peers_known);
  const hb = $("#health-body"), sb = $("#sources-body");
  if (hb) hb.replaceChildren(healthBlock(t));
  if (sb && !sb.querySelector(".verify-log, .verdict")) sb.replaceChildren(sourcesBlock(t, isAdmin));
  const ch = $("#scan-chip"); if (ch) ch.replaceWith(scanChip(t));
}

function backLink() {
  const a = h("a", { class: "crumb", href: "/" + (FROM_Q ? "?q=" + encodeURIComponent(FROM_Q) : "") }, icon("back", 16),
    FROM_Q ? [T("Results for "), h("q", null, FROM_Q)] : T("Search"));
  a.onclick = e => {                              // coming from the search page, going back keeps filters and page
    if (document.referrer && new URL(document.referrer).origin === location.origin && history.length > 1) { e.preventDefault(); history.back(); }
  };
  return a;
}
function renderMissing(notFound) {
  main.replaceChildren(backLink(),
    h("div", { class: "missing" },
      h("p", { class: "kicker" }, notFound ? "404" : T("Error")),
      h("h1", { class: "display" }, notFound ? T("This torrent is not in the index") : T("Could not load the torrent")),
      h("p", { class: "lede" }, notFound ? T("The crawler may not have fetched its metadata yet, or it was removed.") : T("Check that the server is running and try again.")),
      h("p", null, h("code", { class: "mono" }, IH)),
      UI.btn(T("Back to search"), { kind: "primary", href: "/" })));
}

// 5.2: purged after days without any sign of life; its tombstone says what it was and when it died
function renderGone(g) {
  document.title = g.name + T(" (removed) · DHT Search");
  const simQ = similarQuery(g.name);
  const days = g.alive_at && g.indexed_at ? Math.max(0, Math.round((g.alive_at - g.indexed_at) / 86400)) : null;
  main.replaceChildren(backLink(),
    h("div", { class: "missing" },
      h("p", { class: "kicker" }, h("span", { class: "tor-head__cat" }, icon(g.category, 16), TS(g.category)), " · ", UI.state("dead")),
      h("h1", { class: "display" }, g.name),
      h("p", { class: "lede" }, T`Removed from the index on ${fmtDate(g.purged_at)}: nobody had been seen in its swarm since ${fmtDate(g.alive_at)}. `,
        T("Torrents with no sign of life for weeks make room for new ones; if this one comes back to the DHT it will be indexed again.")),
      h("dl", { class: "facts" }, [
        [T("Size"), fmtBytes(g.size)], [T("Files"), fmtNum(g.files)],
        [T("Indexed"), fmtDate(g.indexed_at)], [T("Last sign of life"), fmtDate(g.alive_at) + (days != null ? T` (${plural(days, "day")} after indexing)` : "")],
        [T("Last scanned"), fmtDate(g.checked_at)], [T("Most seeders reached"), fmtNum(g.peak_seeders)], [T("Removed"), fmtDate(g.purged_at)],
      ].map(([l, v]) => [h("dt", null, l), h("dd", null, v)])),
      h("p", null, h("code", { class: "mono" }, IH)),
      h("div", { class: "tor-head__actions" },
        simQ ? UI.btn(T("Find similar"), { icon: "search", kind: "primary", href: "/?q=" + encodeURIComponent(simQ) }) : null,
        UI.btn(T("Back to search"), { kind: "ghost", href: "/" }))));
}
function similarQuery(name) {
  return name.replace(/[^\p{L}\p{N}]+/gu, " ").trim().split(/\s+/).filter(w => w.length > 2).slice(0, 4).join(" ");
}

/* ---------------------------------------------------------------- page */
const extOf = p => { const b = p.slice(p.lastIndexOf("/") + 1), i = b.lastIndexOf("."); return i > 0 ? b.slice(i + 1).toLowerCase().slice(0, 8) : ""; };
const plain = s => s.toLowerCase().normalize("NFD").replace(/\p{M}/gu, "");
function scanChip(t) {
  const sc = scanText(t);
  return h("span", { id: "scan-chip", class: "tag" + (sc.cls ? " tag--warn" : ""), title: sc.title },
    sc.cls === "never" ? T("never scanned") : T`scanned ${fmtRel(t.checked_at)}` + (sc.cls === "over" ? T(" · overdue") : ""));
}

function render(t) {
  const isAdmin = Array.isArray(t.peers_known);          // the API only sends peers to an admin session
  const simQ = similarQuery(t.name);
  const copyMagnet = UI.btn(T("Copy magnet"), { icon: "copy", kind: "ghost", onclick: () => copyText(t.magnet, copyMagnet) });
  const copyHash = UI.btn(T("Copy infohash"), { kind: "ghost", onclick: () => copyText(t.ih, copyHash) });
  const hiddenBanner = t.hidden_by && t.hidden_by.length ? UI.alert("warn", h("b", null, T("Hidden from public search")), T(" by ") +
    [t.hidden_by.includes("ai") ? T("AI moderation") : null, t.hidden_by.filter(x => x !== "ai").length ? t.hidden_by.filter(x => x !== "ai").length + T(" admin panel rule(s)") : null].filter(Boolean).join(T(" and ")) +
    T(". Only you (with an admin session) see this page; for everyone else it does not exist. Admin → AI moderation can show it again.")) : null;
  const rv = t.revived;
  const revivedBanner = rv ? UI.alert("info", h("b", null, T`Back after ${plural(Math.max(1, Math.round((t.indexed_at - rv.purged_at) / 86400)), "day")}`),
    T`: removed as dead on ${fmtDate(rv.purged_at)} (no sign of life since ${fmtDate(rv.alive_at)}), first indexed on ${fmtDate(rv.first_indexed_at)}.`) : null;
  main.replaceChildren(...[                              // replaceChildren(null) would insert the text "null"
    backLink(),
    hiddenBanner,
    revivedBanner,
    h("header", { class: "tor-head" },
      h("div", { class: "tor-head__kicker" }, h("span", { class: "tor-head__cat" }, icon(t.category, 16), TS(t.category)), UI.state(t.state),
        t.private ? UI.tag(T("private"), "warn", T("Private torrent: DHT/PEX are not used")) : null),
      h("h1", { class: "tor-head__title" }, t.name),
      h("div", { class: "tor-head__meta" },
        h("span", null, h("b", null, fmtBytes(t.size))), h("span", null, plural(t.file_count, "file")),
        h("span", { title: fmtDateTime(t.indexed_at) }, T`indexed ${fmtRel(t.indexed_at)}`), scanChip(t)),
      h("div", { class: "tor-head__actions" },
        UI.btn(T("Open magnet"), { icon: "magnet", kind: "primary", cls: "btn--lg", href: t.magnet }), copyMagnet, copyHash,
        simQ ? UI.btn(T("Find similar"), { icon: "search", kind: "quiet", href: "/?q=" + encodeURIComponent(simQ) }) : null)),
    h("div", { class: "tor-layout" },
      h("div", { class: "tor-main" },
        UI.panel({ title: T("Health"), id: "card-health", kicker: T("Measured by connecting to the swarm") }, h("div", { id: "health-body" }, healthBlock(t))),
        UI.panel({ title: T("Files"), id: "card-files", sub: `${plural(t.file_count, "file")} · ${fmtBytes(t.size)}` }, filesBlock(t.files, t)),
        UI.panel({ title: T("Who reports what"), id: "card-sources", sub: T("What the crawler reached next to what the DHT and trackers claim") }, h("div", { id: "sources-body" }, sourcesBlock(t, isAdmin))),
        isAdmin ? UI.panel({ title: T("Known peers"), kicker: T("Admin only") },
          peerTable(t.peers_known, ip => { sessionStorage.setItem("admSearchIp", ip); location.href = "/#admin"; })) : null),
      h("aside", { class: "tor-side" },
        UI.panel({ title: T("Details") }, infoBlock(t)),
        UI.panel({ title: T("File types") }, compositionBlock(t)),
        UI.panel({ title: T("Similar torrents"), id: "related-slot" }, h("div", { class: "loading" }, h("span", { class: "spinner" }), T("Searching…")))))].filter(Boolean));
  if (hiddenBanner)                                      // rule names (the page does not know them)
    fetch("/api/admin/rules", { credentials: "same-origin" }).then(r => r.ok ? r.json() : null).then(r => {
      if (!r) return;
      const names = t.hidden_by.map(id => (r.rules.find(x => x.id === id) || {}).term).filter(Boolean);
      if (names.length) hiddenBanner.lastChild.append(T(" Rules: "), ...names.map(n => UI.tag("“" + n + "”", "code")));
    }).catch(() => {});
}

/* ---------------------------------------------------------------- health */
function healthBlock(t) {
  const never = !t.checked_at && t.health_src === "none";
  const conf = !!t.conf_at;
  const claimS = t.claimed_seeders || 0, claimP = t.claimed_peers || 0;
  const hh = (t.hh || []).filter(p => p[0] >= Date.now() / 1000 - HISTORY_DAYS * 86400);
  const sc = scanText(t);
  const nxt = !t.next_check_at ? "—" : t.next_check_at * 1000 <= Date.now() ? T("overdue: as soon as a probe slot is free") : T("around ") + fmtDateTime(t.next_check_at) + ` (${fmtRel(t.next_check_at)})`;
  // figures up to 24 h old are kept when a scan reaches nobody (records.CONF_KEEP): say from when they are
  const kept = t.seeders + t.peers > 0 && t.hd && !(t.hd.cs || t.hd.cp || t.hd.ci) && t.hd.at > t.conf_at + 60;
  const reached = n => !conf ? T("nobody reached yet") : n ? T`reached ${fmtRel(t.conf_at)}` : T("nobody reached");
  const suspicious = claimS + claimP > 0 && !(t.seeders + t.peers);
  return h("div", { class: "stack" },
    h("div", { class: "verdict-box verdict-box--" + t.state }, UI.state(t.state), h("p", null, kept ? T`The latest scan (${fmtRel(t.hd.at)}) reached nobody. These figures are from the previous one that did, ${fmtRel(t.conf_at)}: they are kept for up to 24 h.` : T(STATE_HELP[t.state] || ""))),
    h("div", { class: "health-figs" },
      UI.figure(T("Seeders ✓"), never ? "?" : fmtNum(t.seeders), reached(t.seeders), t.seeders ? "ok" : null),
      UI.figure(T("Leechers ✓"), never ? "?" : fmtNum(t.peers), reached(t.peers)),
      UI.figure(T("DHT / trackers claim"), t.health_src === "none" ? "—" : `${fmtNum(claimS)} / ${fmtNum(claimP)}`, T("seeders / leechers, unverified"), suspicious ? "warn" : "dim"),
      UI.figure(T("Last scan"), sc.cls === "never" ? T("never") : sc.text, t.checked_at ? fmtDateTime(t.checked_at) : T("only the metadata was fetched"), sc.cls === "over" ? "warn" : null)),
    suspicious ? UI.alert("warn", T("The DHT estimate or trackers claim peers, but the crawler could not connect to any of them: the figures may be inflated, stale or behind NAT. They are not counted as seeders.")) : null,
    UI.note((conf ? T`Confirmed figures from ${fmtRel(t.conf_at)}. ` : "") +
      T`Next scan: ${nxt}. Torrents are re-scanned by state: the ones with seeders most often, dead ones least; after a long time without any sign of life they are removed.` +
      ((t.miss || 0) > 1 && (t.state === "claimed" || t.state === "quiet")
        ? T` Nobody answered the last ${fmtNum(t.miss)} scans, so this one is spaced out (the interval doubles up to 3 days); tracker figures are still refreshed in between by a light batch scrape.` : "")),
    hh.length >= 2 ? healthChart(hh) : UI.note(hh.length ? T("Only one measurement in the last 30 days; the trend appears after the next scan.") : T("No measurement in the last 30 days.")));
}
function healthChart(hh) {
  const ts = hh.map(p => p[0]);
  const cs = hh.map(p => p.length > 5 ? p[5] : null);    // seeders confirmed by connecting (older measurements did not store it)
  const mx = Math.max(4, ...hh.map((p, i) => Math.max(p[1], p[2], cs[i] || 0)));
  const e = Math.pow(10, Math.floor(Math.log10(mx))), f = mx / e, top = (f <= 1 ? 1 : f <= 2 ? 2 : f <= 5 ? 5 : 10) * e;
  const series = [{ name: T("Seeders reached"), c: "var(--st-alive)", dots: true, area: true },
                  { name: T("Claimed: seeders"), c: "var(--c1)", dashed: true }, { name: T("Claimed: leechers"), c: "var(--c2)", dashed: true }];
  return h("figure", { class: "chart-fig" },
    plot({ ts, arrs: [cs, hh.map(p => p[1]), hh.map(p => p[2])], series, fmt: fmtNum, min: 0, max: top, ticks: [0, 1, 2, 3, 4].map(i => top * i / 4),
      title: T("Seeders reached and claimed figures (DHT estimate / trackers) over the last 30 days"),
      width: Math.min(Math.max(main.clientWidth - 90, 300), 800), height: 210 }),
    h("figcaption", null, legend(series), h("span", { class: "note" }, T("last 30 days at most"))));
}

/* ---------------------------------------------------------------- who reports what */
function sourcesBlock(t, isAdmin) {
  const d = t.hd;
  const out = h("div", { class: "stack" });
  if (!d) out.append(UI.note(T("No per-source breakdown yet: it appears after the next measurement.")));
  else {
    const rows = d.tr.map(x => h("tr", null,
      h("td", { class: "is-left is-key", title: x.u === DHT_ESTIMATE ? T("Bloom filters of the DHT nodes that store this swarm (BEP 33): an estimate of distinct seeders and leechers") : x.u }, x.u === DHT_ESTIMATE ? T("DHT estimate (BEP 33)") : hostOf(x.u)),
      h("td", { class: x.s != null ? "" : "is-bad" }, x.s != null ? fmtNum(x.s) : "—"),
      h("td", null, x.l != null ? fmtNum(x.l) : "—"),
      h("td", { title: T("IP:port addresses the tracker returned when the crawler announced") }, x.r != null ? fmtNum(x.r) : "—"),
      h("td", { class: "is-left" }, x.s != null ? UI.tag(T("answered"), "ok") : UI.tag(x.e || x.ae || T("no response"), "bad"))));
    rows.unshift(h("tr", { class: "is-highlight" }, h("td", { class: "is-left is-key" }, h("b", null, T("Direct connection (crawler)"))),
      h("td", { class: d.cs ? "is-ok" : "is-bad" }, fmtNum(d.cs)), h("td", null, fmtNum(d.cp)), h("td", null, fmtNum(d.ci) + T(" connected")),
      h("td", { class: "is-left" }, d.md ? UI.tag(T("metadata received"), "accent") : d.cs || d.cp || d.ci ? UI.tag(T("verified"), "accent") : UI.tag(T("nobody answered")))));
    rows.push(h("tr", null, h("td", { class: "is-left is-key" }, T("DHT (get_peers)")), h("td", null, "—"), h("td", null, "—"), h("td", null, fmtNum(d.dht)), h("td", { class: "is-left" }, UI.tag(T("unverified")))));
    out.append(
      UI.table([[T("Source"), null, "is-left"], T("Seeders"), T("Leechers"), T("Addresses"), [T("Status"), null, "is-left"]], rows, "tbl--stack"),
      UI.note(T`Probe ${fmtRel(d.at)}. The DHT estimate counts the addresses the DHT nodes keep for this swarm; trackers report what they believe (peers that announced to them in the last hour or so, reachable or not). Trackers are only asked in scans when the admin enables it. `,
        h("b", null, T("Only the direct connection is verified")), T(": peers that accepted the connection and showed the complete torrent. Many claimed seeders and 0 connected usually means "),
        T("seeders behind NAT, uTP/encryption only, expired, or inflated figures.")));
  }
  if (isAdmin) out.append(verifyBox(t));
  return out;
}
function verifyBox(t) {
  const box = h("div", { class: "stack" });
  const btn = UI.btn(T("Verify live now"), { kind: "primary", icon: "pulse" });
  btn.onclick = async () => {
    btn.disabled = true; box.replaceChildren(UI.note(T("Asking the trackers and the DHT and connecting to every peer (≈ 20–30 s)…")));
    try {
      const r = await fetch("/api/admin/verify", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ih: t.ih }) });
      const j = await r.json(); if (!r.ok) throw new Error(j.error || r.status);
      for (let i = 0; i < 90; i++) {
        await new Promise(res => setTimeout(res, 1500));
        const v = await (await fetch("/api/admin/verify/" + j.id, { credentials: "same-origin" })).json();
        if (v.state === "running") { box.replaceChildren(h("div", { class: "verify-log" }, v.log.map(l => h("div", null, "· " + TS(l))))); continue; }
        if (v.state === "error" || !v.result) throw new Error(v.log.slice(-1)[0] || "error");
        box.replaceChildren(verifyReport(v.result)); return;
      }
      throw new Error(T("took too long"));
    } catch (e) { box.replaceChildren(UI.alert("bad", T("Could not verify: ") + TS(e.message))); }
    finally { btn.disabled = false; }
  };
  return h("div", { class: "subpanel" }, h("h3", null, T("Independent verification"), UI.tag("admin", "accent")),
    UI.note(T("Independent of the crawler: scrape and announce to every tracker, a DHT lookup, and a BitTorrent handshake with every address to see whether it really has the complete torrent. From the console: "),
      h("code", { class: "mono" }, T("python verify.py ") + t.ih)), h("div", null, btn), box);
}
function verifyReport(r) {
  const s = r.summary, good = s.seeds_confirmed > 0;
  const row = (name, said, ret, c, err) => h("tr", null, h("td", { class: "is-left" }, name), h("td", null, said), h("td", null, ret),
    h("td", null, fmtNum(c.reachable) + " / " + fmtNum(c.tested)), h("td", { class: c.seeds ? "is-ok" : "" }, fmtNum(c.seeds)), h("td", null, fmtNum(c.leechers)),
    h("td", { class: "is-left" + (err ? " is-bad" : "") }, TS(err) || "ok"));
  const rows = r.trackers.map(x => row(hostOf(x.url), x.scrape ? `${fmtNum(x.scrape.seeders)} / ${fmtNum(x.scrape.leechers)}` : "—", fmtNum(x.returned), x.check, x.scrape_error || x.announce_error));
  if (r.dht) rows.push(row(T`DHT (${fmtNum(r.dht.nodes_replied)} nodes)`, "—", fmtNum(r.dht.peers), r.dht.check, r.dht.error || (r.dht.nodes_replied ? "" : T("no node answered"))));
  const peers = r.peers.filter(p => p.status === "seed" || p.status === "leecher").slice(0, 40);
  return h("div", { class: "stack" },
    h("div", { class: "verdict" + (good ? " is-good" : "") }, icon(good ? "check" : "warn", 18), h("b", null, TS(r.verdict))),
    UI.table([[T("Source"), null, "is-left"], T("Says S / L"), T("Addresses"), T("Answer"), T("Seeders OK"), T("Leechers OK"), [T("Error"), null, "is-left"]], rows),
    UI.note(T`${fmtNum(s.addresses)} distinct addresses, ${fmtNum(s.tested)} tested, ${fmtNum(s.reachable)} answered → `,
      h("b", null, T`${fmtNum(s.seeds_confirmed)} seeders and ${fmtNum(s.leechers_confirmed)} leechers confirmed`), ` (${s.took_s} s). `,
      T("Unencrypted TCP only: a peer that only accepts uTP or encryption counts as “no answer” even if it exists.")),
    peers.length ? UI.table([T("Peer"), T("Role"), T("Completed"), T("Client"), T("Via")], peers.map(p => h("tr", null, h("td", { class: "mono" }, `${p.ip}:${p.port}`),
      h("td", null, UI.tag(p.status === "seed" ? T("seeder") : T("leecher"), p.status === "seed" ? "ok" : "accent")),
      h("td", null, Math.round((p.progress || 0) * 100) + " %"), h("td", null, p.client || "—"), h("td", null, p.sources.map(x => x === "DHT" ? x : hostOf(x)).join(", ")))), "tbl--left") : null);
}

/* ---------------------------------------------------------------- details */
function infoBlock(t) {
  const copy = UI.btn("", { icon: "copy", kind: "quiet", sm: true, title: T("Copy infohash"), onclick: () => copyText(t.ih, copy) });
  const rows = [
    [T("Infohash"), h("span", { class: "hashline" }, h("code", { class: "mono" }, t.ih), copy)],
    [T("Size"), T`${fmtBytes(t.size)} (${fmtNum(t.size)} bytes)`],
    [T("Files"), fmtNum(t.file_count) + (t.files_truncated ? T` · the first ${fmtNum(t.files.length)} are stored` : "")],
    [T("Pieces"), t.piece_length ? `${fmtNum(t.num_pieces)} × ${fmtBytes(t.piece_length)}` : "—"],
    t.created ? [T("Created"), fmtDate(t.created) + (t.created_by ? " · " + t.created_by : "")] : (t.created_by ? [T("Created with"), t.created_by] : null),
    [T("Indexed"), `${fmtDateTime(t.indexed_at)} (${fmtRel(t.indexed_at)})`],
    [T("Last seen"), fmtRel(t.last_seen)],
    [T("Discovered via"), T(SRC_LONG[t.src]) || t.src],
    [T("Private"), t.private ? T("yes (DHT and PEX are not used)") : T("no")],
  ].filter(Boolean);
  return h("div", { class: "stack" },
    h("dl", { class: "facts" }, rows.map(([k, v]) => [h("dt", null, k), h("dd", null, v)])),
    !t.created ? UI.note(T("The creation date does not travel with metadata fetched via DHT (BEP 9 only transfers the “info” dictionary): the reliable date is when it was indexed.")) : null,
    t.comment ? h("div", { class: "subpanel" }, h("h3", null, T("Comment")), h("div", { class: "prose-box" }, t.comment)) : null,
    t.trackers && t.trackers.length ? h("details", { class: "disclosure" }, h("summary", null, icon("info", 14), T`Trackers in the torrent (${t.trackers.length})`),
      h("ul", { class: "plain mono" }, t.trackers.map(u => h("li", null, u)))) : null);
}
function compositionBlock(t) {
  const by = new Map();
  for (const [p, s] of t.files) { const e = extOf(p) || T("(none)"); const c = by.get(e) || { n: 0, b: 0 }; c.n++; c.b += s; by.set(e, c); }
  const rows = [...by.entries()].sort((a, b) => b[1].b - a[1].b).slice(0, 8);
  if (!rows.length) return UI.note(T("No file list."));
  return h("div", { class: "stack" },
    UI.bars(rows.map(([e, c]) => ({ name: e === "(none)" ? e : "." + e, v: c.b, label: fmtBytes(c.b), extra: plural(c.n, "file") }))),
    t.files_truncated ? UI.note(T`Computed over the first ${fmtNum(t.files.length)} of ${fmtNum(t.file_count)} files.`) : null);
}

/* ---------------------------------------------------------------- files: tree / list / filters */
function filesBlock(files, t) {
  const st = { q: "", ext: "", sort: "name", mode: "tree" };
  const list = h("div", { class: "files", role: "tree" });
  const note = h("p", { class: "note" });
  const exts = new Map();
  for (const [p] of files) { const e = extOf(p); if (e) exts.set(e, (exts.get(e) || 0) + 1); }
  const topExts = [...exts.entries()].sort((a, b) => b[1] - a[1]).slice(0, 8);

  const input = h("input", { type: "search", class: "files__filter", placeholder: T`Filter ${plural(files.length, "file")}…`, "aria-label": T("Filter files") });
  const sortSel = UI.select([["name", T("By name")], ["size", T("Largest first")]], "name", v => { st.sort = v; draw(); }, T("Sort files"));
  const mode = UI.seg([["tree", T("Tree")], ["list", T("List")]], "tree", v => { st.mode = v; draw(); }, T("View"));
  const expand = UI.btn(T("Expand all"), { kind: "quiet", sm: true });
  const collapse = UI.btn(T("Collapse"), { kind: "quiet", sm: true });
  const chips = h("div", { class: "chips" }, topExts.map(([e, n]) => h("button", { type: "button", class: "chip-f", "data-e": e, onclick: () => { st.ext = st.ext === e ? "" : e; draw(); } }, "." + e, h("i", null, fmtNum(n)))));

  const byName = (a, b) => a.name.localeCompare(b.name, "en", { numeric: true });
  const cmp = () => st.sort === "size" ? (a, b) => b.size - a.size : byName;
  const sizeCell = n => h("span", { class: "files__size" }, fmtBytes(n));
  const fileRow = (f, depth) => h("div", { class: "files__row", style: `--d:${depth}`, title: f.path, role: "treeitem" }, icon("file", 14, "files__ico"), h("span", { class: "files__name" }, f.name), sizeCell(f.size));
  function dirNode(node, depth, open) {
    const body = h("div", { class: "files__kids", hidden: !open, role: "group" });
    let built = false;
    const build = () => { if (!built) { built = true; body.replaceChildren(...children(node, depth + 1)); } };
    const caret = icon(open ? "down" : "right", 14, "files__caret");
    const btn = h("button", { type: "button", class: "files__row files__row--dir", style: `--d:${depth}`, "aria-expanded": String(open), "data-dir": "1", role: "treeitem" },
      caret, icon("folder", 14, "files__ico"), h("span", { class: "files__name" }, node.name), h("span", { class: "files__count" }, plural(node.count, "file")), sizeCell(node.size));
    btn.onclick = () => { const o = body.hidden; body.hidden = !o; btn.setAttribute("aria-expanded", String(o)); btn.firstChild.replaceWith(icon(o ? "down" : "right", 14, "files__caret")); if (o) build(); };
    if (open) build();
    return h("div", null, btn, body);
  }
  function children(node, depth) {
    const dirs = [...node.dirs.values()].sort(st.sort === "size" ? (a, b) => b.size - a.size : byName);
    return [...dirs.map(d => dirNode(d, depth, false)), ...node.files.slice().sort(cmp()).map(f => fileRow(f, depth))];
  }
  function buildTree() {
    const r = { name: "", dirs: new Map(), files: [], size: 0, count: 0 };
    for (const [p, s] of files) {
      const parts = p.split("/"); let n = r;
      for (let i = 0; i < parts.length - 1; i++) {
        let c = n.dirs.get(parts[i]);
        if (!c) { c = { name: parts[i], dirs: new Map(), files: [], size: 0, count: 0 }; n.dirs.set(parts[i], c); }
        n = c;
      }
      n.files.push({ name: parts[parts.length - 1], size: s, path: p });
    }
    (function agg(n) { n.size = 0; n.count = 0; for (const d of n.dirs.values()) { agg(d); n.size += d.size; n.count += d.count; } for (const f of n.files) { n.size += f.size; n.count++; } })(r);
    return r;
  }
  function highlight(path) {
    if (!st.q) return path;
    const i = plain(path).indexOf(st.q);
    return i < 0 ? path : [path.slice(0, i), h("mark", null, path.slice(i, i + st.q.length)), path.slice(i + st.q.length)];
  }
  const stored = t.files_truncated ? T` · the torrent has ${fmtNum(t.file_count)} files and only the first ${fmtNum(files.length)} are stored` : "";
  function draw() {
    for (const c of chips.children) c.classList.toggle("is-on", c.dataset.e === st.ext);
    const filtering = st.q || st.ext, flat = filtering || st.mode === "list";
    expand.hidden = collapse.hidden = flat;
    mode.hidden = !!filtering;
    if (flat) {
      const rows = files.map(([p, s]) => ({ path: p, size: s })).filter(f => (!st.ext || extOf(f.path) === st.ext) && (!st.q || plain(f.path).includes(st.q)));
      rows.sort(st.sort === "size" ? (a, b) => b.size - a.size : (a, b) => a.path.localeCompare(b.path, "en", { numeric: true }));
      const total = rows.reduce((a, r) => a + r.size, 0), shown = rows.slice(0, 600);
      list.replaceChildren(...(rows.length ? shown.map(f => h("div", { class: "files__row files__row--flat", title: f.path }, icon("file", 14, "files__ico"), h("span", { class: "files__name" }, highlight(f.path)), sizeCell(f.size)))
        : [UI.empty(T("No file matches"))]));
      note.textContent = `${plural(rows.length, "file")} · ${fmtBytes(total)}` + (rows.length > 600 ? T(" · showing 600") : "") + stored;
      return;
    }
    const root = buildTree();
    list.replaceChildren(...(!root.files.length && root.dirs.size === 1 ? [dirNode([...root.dirs.values()][0], 0, true)] : children(root, 0)));
    note.textContent = `${plural(files.length, "file")} · ${fmtBytes(root.size)}` + stored;
  }
  input.oninput = () => { st.q = plain(input.value.trim()); draw(); };
  expand.onclick = () => { let n = 0; const open = () => { for (const b of list.querySelectorAll('button[data-dir][aria-expanded="false"]')) { if (n++ < 3000) b.click(); } };
    for (let i = 0; i < 12; i++) { const before = n; open(); if (n === before) break; } };
  collapse.onclick = () => draw();
  draw();
  return h("div", { class: "stack" },
    h("div", { class: "toolbar" }, h("label", { class: "files__search" }, icon("search", 16), input), sortSel, mode, expand, collapse),
    topExts.length ? chips : null, note, list);
}

/* ---------------------------------------------------------------- similar */
function renderRelated(items) {
  const slot = $("#related-slot"); if (!slot) return;
  const body = items.length ? h("ul", { class: "related" }, items.map(r => h("li", null,
    h("a", { class: "tlink", href: "/torrent/" + r.ih + (FROM_Q ? "?q=" + encodeURIComponent(FROM_Q) : "") }, r.name),
    h("span", { class: "related__meta" }, `${fmtBytes(r.size)} · `, h("b", { class: r.seeders ? "ok-text" : null }, fmtNum(r.seeders)), T` seeders · ${TS(r.category)}`))))
    : UI.note(T("No torrents with similar names in the index."));
  slot.lastChild.replaceWith(body);
}
