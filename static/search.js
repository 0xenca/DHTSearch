"use strict";
/* search.js — tabs, the home page and search results of index.html (Stats in stats.js, the admin panel in admin.js). */

/* ---------------------------------------------------------------- tabs */
window.INITIAL_HASH = location.hash;              // setTab rewrites it; admin.js needs it to reopen #admin
let currentTab = "search";
window.adminUnlocked = false;                     // set by admin.js after checking the session on the server
function setTab(tab) {
  // /#admin without a session (e.g. typed on a phone, which has no Ctrl+Alt+A): ask for the password (admin.js)
  if (tab === "admin" && !window.adminUnlocked && window.askAdmin) window.askAdmin();
  currentTab = tab === "stats" ? "stats" : tab === "admin" && window.adminUnlocked ? "admin" : "search";
  for (const b of $$(".sections button")) b.setAttribute("aria-selected", String(b.dataset.tab === currentTab));
  $("#view-search").hidden = currentTab !== "search";
  $("#view-stats").hidden = currentTab !== "stats";
  $("#view-admin").hidden = currentTab !== "admin";
  document.body.dataset.tab = currentTab;
  if (location.hash.slice(1) !== currentTab && !(currentTab === "search" && !location.hash))
    history.replaceState(null, "", location.pathname + location.search + "#" + currentTab);
  Layers.hide();
  if (currentTab === "stats") loadStats({ force: true });
  if (currentTab === "admin" && window.onAdminTab) window.onAdminTab();
}
for (const b of $$(".sections button")) b.onclick = () => setTab(b.dataset.tab);
addEventListener("hashchange", () => setTab(location.hash.slice(1)));

/* ---------------------------------------------------------------- search state <-> URL */
const DEFAULT_S = { q: "", page: 1, sort: "relevance", order: "", per_page: 20, cat: "", ext: "", min_size: 0, max_size: 0,
                    min_seeds: 0, min_files: 0, max_files: 0, age: "", scope: "", health: "", checked: "", browse: false };
const S = { ...DEFAULT_S };
const SORTS = [["relevance", "Best match"], ["seeders", "Most seeders"], ["peers", "Most leechers"], ["date", "Newest"], ["size", "Size"],
               ["files", "Number of files"], ["checked", "Last health scan"], ["name", "Name (A–Z)"]];
const MB = 2 ** 20, GB = 2 ** 30;
const SIZE_FACETS = { "< 1 MB": [0, MB - 1], "1–100 MB": [MB, 100 * MB - 1], "100 MB–1 GB": [100 * MB, GB - 1],
                      "1–10 GB": [GB, 10 * GB - 1], "10–50 GB": [10 * GB, 50 * GB - 1], "> 50 GB": [50 * GB, 0] };
const AGES = [["", "Any time"], ["24h", "Last 24 h"], ["7d", "Last 7 days"], ["30d", "Last 30 days"], ["90d", "Last 90 days"]];
const HEALTHS = [["", "Any"], ["alive", "Alive (seeder reached)"], ["weak", "Leechers only"], ["claimed", "Unconfirmed (only claimed)"],
                 ["quiet", "No activity"], ["dead", "Dead (7+ days without life)"], ["unknown", "Not measured"], ["verified", "DHT estimate or tracker answered"]];
const CHECKS = [["", "Any"], ["24h", "Last 24 h"], ["week", "1–7 days ago"], ["old", "More than 7 days ago"], ["never", "Never"], ["overdue", "Overdue"]];
const SCOPES = [["", "Name and files"], ["name", "Name only"], ["files", "Files only"]];
const SYNTAX = [
  ["ubuntu desktop", "every word"], ['"the matrix"', "exact phrase"], ["debian OR ubuntu", "either word"], ["linux -server", "exclude a word"],
  ["ext:mkv,mp4", "has files with those extensions (-ext:srt excludes)"], ["cat:audio", "category: video, audio, images, docs, software, archives, data"],
  ["size>1gb", "size (size<700mb · size:1gb..4gb)"], ["seeders>=10", "seeders reached by connecting (peers>5 too)"], ["files>100", "number of files (files:10..50)"],
  ["age<7d", "indexed less than … ago (h, d, w, mo, y) · age>30d = older"], ["in:name", "search the name only (in:files: files only)"],
  ["name:matrix file:sunset", "a word only in the name / only in the files"], ["health:alive", "alive · weak · claimed · quiet · dead · unknown · verified"],
  ["checked:overdue", "health scan: 24h · week · old · never · overdue"], ["hash:6f3a9c", "by infohash (6+ characters)"],
];
const QUICK = ['"exact phrase"', "ext:mkv", "size>1gb", "seeders>=10", "age<7d", "cat:audio"];
const LEGACY_CAT = { "Vídeo": "Video", "Imágenes": "Images", "Documentos": "Documents", "Comprimidos": "Archives", "Datos": "Data", "Otros": "Other" };
const hasFilters = () => !!(S.cat || S.ext || S.min_size || S.max_size || S.min_seeds || S.min_files || S.max_files || S.age || S.scope || S.health || S.checked);
const isHome = () => !S.q.trim() && !hasFilters() && !S.browse;
const orderIsAsc = () => S.order ? S.order === "asc" : S.sort === "name";

function toParams(forApi) {
  const p = new URLSearchParams();
  const put = (k, v) => { if (v !== "" && v != null && v !== 0 && v !== false) p.set(k, v); };
  put("q", S.q.trim()); put("cat", S.cat); put("ext", S.ext); put("min_size", S.min_size); put("max_size", S.max_size);
  put("min_seeds", S.min_seeds); put("min_files", S.min_files); put("max_files", S.max_files); put("age", S.age);
  put("scope", S.scope); put("health", S.health); put("checked", S.checked);
  if (S.sort !== "relevance") p.set("sort", S.sort);
  put("order", S.order);
  if (forApi) { p.set("per_page", S.per_page); p.set("page", S.page); if (S.page > 1) p.set("facets", "0"); }
  else {
    if (S.browse && !S.q.trim() && !hasFilters()) p.set("browse", "1");
    if (S.per_page !== DEFAULT_S.per_page) p.set("per_page", S.per_page);
    if (S.page > 1) p.set("page", S.page);
  }
  return p;
}
function fromParams(p) {
  Object.assign(S, DEFAULT_S);
  S.q = p.get("q") || ""; S.cat = LEGACY_CAT[p.get("cat")] || p.get("cat") || ""; S.ext = p.get("ext") || ""; S.age = p.get("age") || "";
  S.scope = p.get("scope") || ""; S.health = p.get("health") || ""; S.checked = p.get("checked") || "";
  S.sort = p.get("sort") || "relevance"; S.order = p.get("order") || ""; S.browse = p.get("browse") === "1";
  for (const k of ["min_size", "max_size", "min_seeds", "min_files", "max_files"]) S[k] = Math.max(0, +p.get(k) || 0);
  S.page = Math.max(1, +p.get("page") || 1); S.per_page = [10, 20, 30, 50].includes(+p.get("per_page")) ? +p.get("per_page") : DEFAULT_S.per_page;
}
function pushUrl(replace) {
  const qs = toParams(false).toString();
  const url = location.pathname + (qs ? "?" + qs : "") + (location.hash || "");
  if (url !== location.pathname + location.search + location.hash) history[replace ? "replaceState" : "pushState"](null, "", url);
}
function newSearch(opts = {}) {                   // any query/filter change goes back to page 1
  if (!opts.keepPage) S.page = 1;
  if (S.q.trim() || hasFilters()) S.browse = false;
  syncForm(); pushUrl(!!opts.replace); run();
  if (!opts.stay) scrollTo({ top: 0 });
}
function setMode() {
  const home = isHome();
  document.body.dataset.mode = home ? "home" : "serp";
  $("#home").hidden = !home; $("#serp").hidden = home;
}
async function run(opts = {}) {
  setMode();
  if (isHome()) return loadHome(opts);
  return doSearch(opts);
}

/* =====================================================================
   HOME — what the index holds right now
   ===================================================================== */
let homeBuilt = false;
const HOME = {};
function buildHome() {
  if (homeBuilt) return;
  homeBuilt = true;
  const hq = h("input", { id: "hq", type: "search", placeholder: "Movies, music, software, a file name…", "aria-label": "Search", enterkeyhint: "search", autocomplete: "off", "data-autofocus": "" });
  const hac = h("div", { class: "suggest", role: "listbox", hidden: true });
  const form = h("form", { class: "hero-search", role: "search", autocomplete: "off" },
    h("label", { class: "hero-search__field" }, icon("search", 22, "hero-search__icon"), hq), hac,
    h("button", { type: "submit", class: "btn btn--primary btn--lg" }, "Search"));
  form.onsubmit = e => { e.preventDefault(); S.q = hq.value.trim(); if (S.q) newSearch(); };
  HOME.ac = attachSuggest(hq, hac, v => { hq.value = v; S.q = v; newSearch(); });
  HOME.input = hq;
  HOME.figures = h("div", { class: "home-figures", "aria-live": "polite" }, ["Torrents", "Files", "Indexed size", "Seeder reached"].map(l => UI.figure(l, h("span", { class: "skeleton" }, "000"))));
  HOME.live = h("p", { class: "home-live" });
  HOME.cats = h("div", { class: "cat-grid" });
  HOME.top = h("ol", { class: "rank-list" }, h("li", { class: "skeleton-row" }));
  HOME.fresh = h("ul", { class: "fresh-list" }, h("li", { class: "skeleton-row" }));
  const quick = h("div", { class: "hero__quick" }, h("span", null, "Try"),
    QUICK.map(x => h("button", { type: "button", class: "chip-code", onclick: () => { hq.value = (hq.value.trim() + " " + x).trim(); hq.focus(); } }, x)),
    h("button", { type: "button", class: "linkish", onclick: () => openFilters(true) }, "All operators"));
  const steps = [
    ["1", "Discover", "Worker processes join the DHT as ordinary nodes and listen for infohashes being announced and searched, and sample other nodes (BEP 51)."],
    ["2", "Index", "For each new infohash the crawler connects to the swarm and fetches the torrent's metadata: its name and the full list of files."],
    ["3", "Verify", "Every torrent is re-scanned periodically: the DHT is asked (peers and a seeders estimate) and the crawler connects to the peers. Only peers that answer count as seeders; after 60 days without any sign of life a torrent makes room for new ones."],
  ];
  $("#home").replaceChildren(
    h("section", { class: "hero" },
      h("div", { class: "hero__inner" },
        h("p", { class: "kicker" }, "Live index of the BitTorrent DHT"),
        h("h1", { class: "hero__title" }, "Search what the swarm", h("br"), "is sharing ", h("em", null, "right now.")),
        h("p", { class: "hero__lede" }, "Torrents discovered by our own crawler, with every file name searchable — and seeders that were actually reached, not just claimed."),
        form, quick)),
    h("section", { class: "wrap home-band" }, HOME.figures, HOME.live),
    h("section", { class: "wrap home-sec" },
      h("header", { class: "home-sec__head" }, h("h2", null, "Browse by category"),
        UI.btn("Browse everything", { kind: "ghost", after: "arrow", onclick: () => { S.browse = true; S.sort = "seeders"; newSearch(); } })),
      HOME.cats),
    h("section", { class: "wrap home-cols" },
      UI.panel({ title: "Most seeded", kicker: "Seeders reached by connecting", tools: UI.btn("More", { kind: "quiet", sm: true, after: "arrow",
        onclick: () => { S.browse = true; S.sort = "seeders"; S.order = ""; newSearch(); } }) }, HOME.top),
      UI.panel({ title: "Just indexed", kicker: "Newest metadata fetched", tools: UI.btn("More", { kind: "quiet", sm: true, after: "arrow",
        onclick: () => { S.browse = true; S.sort = "date"; S.order = ""; newSearch(); } }) }, HOME.fresh)),
    h("section", { class: "wrap home-sec" },
      h("header", { class: "home-sec__head" }, h("h2", null, "How the figures are made")),
      h("div", { class: "steps" }, steps.map(([n, t, d]) => h("div", { class: "step" }, h("span", { class: "step__n" }, n), h("h3", null, t), h("p", null, d)))),
      h("div", { class: "legend-states" }, STATE_ORDER.map(k => h("div", { class: "legend-states__item" }, UI.state(k), h("p", null, STATE_HELP[k]))))));
}
window.paintHome = st => {
  if (!homeBuilt) return;
  const a = st.analytics, lv = st.live || {}, tot = Math.max(a.torrents, 1), alive = stateCount(a, "alive");
  HOME.figures.replaceChildren(
    UI.figure("Torrents", fmtCompact(a.torrents), null, null, fmtNum(a.torrents) + " torrents"),
    UI.figure("Files", fmtCompact(a.files), null, null, fmtNum(a.files) + " files"),
    UI.figure("Indexed size", fmtBytes(a.bytes_indexed), null, null, "Sum of the size of every torrent"),
    UI.figure("Seeder reached", fmtDec(alive / tot * 100) + " %", null, "ok", `${fmtNum(alive)} torrents where the crawler connected to a seeder in the latest scan`));
  HOME.live.replaceChildren(h("i", { class: "pulse", "aria-hidden": "true" }),
    lv.dht_nodes != null ? `Crawling now · ${fmtNum(lv.dht_nodes)} DHT nodes in the routing table · ${fmtCompact(a.window ? a.window.hashes_discovered : a.hashes_discovered)} infohashes discovered${a.window ? ` (${winText(a)})` : ""} · ${fmtNum(lv.active_probes || 0)} metadata downloads in flight`
      : "The crawler is starting…");
  const cats = [...(a.categories || [])].sort((x, y) => y.count - x.count);
  HOME.cats.replaceChildren(...cats.map((c, i) => h("button", { type: "button", class: "cat-tile" + (i === 0 ? " is-lead" : ""), style: `--share:${(c.count / tot * 100).toFixed(1)}%`,
    onclick: () => { S.cat = c.name; S.sort = "seeders"; S.order = ""; newSearch(); } },
    h("span", { class: "cat-tile__icon" }, icon(c.name, i === 0 ? 28 : 22)),
    h("span", { class: "cat-tile__name" }, c.name),
    h("span", { class: "cat-tile__count" }, fmtCompact(c.count)),
    h("span", { class: "cat-tile__meta" }, `${fmtDec(c.count / tot * 100)} % · ${fmtBytes(c.bytes)}`),
    h("span", { class: "cat-tile__bar", "aria-hidden": "true" }))));
  const top = (a.top_seeded || []).slice(0, 8);
  HOME.top.replaceChildren(...(top.length ? top.map((r, i) => h("li", { class: "rank" },
    h("span", { class: "rank__n" }, String(i + 1)),
    h("div", { class: "rank__body" }, h("a", { class: "tlink", href: "/torrent/" + r.ih }, r.name),
      h("span", { class: "rank__meta" }, fmtBytes(r.size), " · ", h("b", { class: "ok-text" }, fmtNum(r.seeders)), " seeders · ", fmtNum(r.peers), " leechers"))))
    : [h("li", null, UI.empty("No seeder reached yet", "The first health scans take a few minutes."))]));
};
async function loadHome() {
  buildHome();
  const [st, fresh] = await Promise.allSettled([api("/api/stats"), api("/api/search?sort=date&per_page=8&facets=0")]);
  if (st.status === "fulfilled") updatePill(st.value); else setPill("bad", "server unreachable");
  if (fresh.status === "fulfilled") {
    const rows = fresh.value.results || [];
    HOME.fresh.replaceChildren(...(rows.length ? rows.map(r => h("li", { class: "fresh" },
      h("span", { class: "fresh__icon" }, icon(r.category, 18)),
      h("div", { class: "fresh__body" }, h("a", { class: "tlink", href: "/torrent/" + r.ih }, r.name),
        h("span", { class: "fresh__meta" }, `${r.category} · ${fmtBytes(r.size)} · ${plural(r.file_count, "file")}`)),
      h("span", { class: "fresh__age", title: fmtDateTime(r.indexed_at) }, fmtAgo(r.indexed_at))))
      : [h("li", null, UI.empty("Nothing indexed yet", "The crawler is discovering infohashes and downloading their metadata; come back in a few minutes."))]));
  }
}

/* =====================================================================
   FILTERS — one drawer with every option and the query syntax
   ===================================================================== */
const F = {};
let filtersEl = null;
function numInput(id, ph, onchange) { const i = h("input", { id, type: "number", min: "0", placeholder: ph, inputmode: "numeric" }); i.onchange = onchange; F[id] = i; return i; }
function sel(id, opts, onchange) { const s = UI.select(opts, null, null, null); s.id = id; s.onchange = onchange; F[id] = s; return s; }
function buildFilters() {
  const cats = h("select", { id: "f-cat" }, h("option", { value: "" }, "All categories")); F["f-cat"] = cats;
  cats.onchange = () => { S.cat = cats.value; newSearch({ stay: true }); };
  api("/api/categories").then(l => { for (const c of l) cats.append(h("option", { value: c }, c)); syncForm(); }).catch(() => {});
  const ext = h("input", { id: "f-ext", placeholder: "mkv, mp4, flac…" }); F["f-ext"] = ext;
  ext.onchange = () => { S.ext = ext.value.trim().replace(/[\s,]+/g, ",").replace(/^,|,$/g, ""); newSearch({ stay: true }); };
  const unit = id => { const u = UI.select([["1048576", "MB"], ["1073741824", "GB"], ["1099511627776", "TB"]], "1073741824"); u.className = "unit"; F[id] = u; return u; };
  const size = which => {
    const n = numInput("f-" + which + "size", which, () => { S[which + "_size"] = Math.round((+F["f-" + which + "size"].value || 0) * +F["u-" + which].value); newSearch({ stay: true }); });
    const u = unit("u-" + which); u.onchange = n.onchange;
    return h("span", { class: "pair" }, n, u);
  };
  const order = h("button", { type: "button", class: "btn btn--icon", id: "f-order", title: "Reverse the order", onclick: () => { S.order = orderIsAsc() ? "desc" : "asc"; newSearch({ stay: true }); } });
  F["f-order"] = order;
  const reset = UI.btn("Reset filters", { kind: "ghost", onclick: () => { const q = S.q, sort = S.sort, pp = S.per_page; Object.assign(S, DEFAULT_S, { q, sort, per_page: pp }); newSearch({ stay: true }); } });
  const qInput = () => $("#q");
  const body = h("div", { class: "stack stack--lg" },
    h("div", { class: "form-grid" },
      UI.field("Category", cats), UI.field("Extensions", ext, "comma separated"),
      UI.field("Search in", sel("f-scope", SCOPES, () => { S.scope = F["f-scope"].value; newSearch({ stay: true }); })),
      UI.field("Health", sel("f-health", HEALTHS, () => { S.health = F["f-health"].value; newSearch({ stay: true }); })),
      UI.field("Minimum size", size("min")), UI.field("Maximum size", size("max")),
      UI.field("Minimum seeders", numInput("f-seeds", "0", () => { S.min_seeds = +F["f-seeds"].value || 0; newSearch({ stay: true }); }), "reached by connecting"),
      UI.field("Number of files", h("span", { class: "pair" },
        numInput("f-minfiles", "min", () => { S.min_files = +F["f-minfiles"].value || 0; newSearch({ stay: true }); }),
        numInput("f-maxfiles", "max", () => { S.max_files = +F["f-maxfiles"].value || 0; newSearch({ stay: true }); }))),
      UI.field("Indexed", sel("f-age", AGES, () => { S.age = F["f-age"].value; newSearch({ stay: true }); })),
      UI.field("Last health scan", sel("f-checked", CHECKS, () => { S.checked = F["f-checked"].value; newSearch({ stay: true }); })),
      UI.field("Sort by", h("span", { class: "pair" }, sel("f-sort", SORTS, () => { S.sort = F["f-sort"].value; S.order = ""; newSearch({ stay: true }); }), order)),
      UI.field("Results per page", sel("f-pp", [[10, "10"], [20, "20"], [30, "30"], [50, "50"]], () => { S.per_page = +F["f-pp"].value; newSearch({ stay: true }); }))),
    h("section", { class: "syntax", id: "syntax" },
      h("h3", null, "Search operators"),
      h("p", { class: "note" }, "Type them right in the search box. Click one to add it."),
      h("dl", { class: "syntax__list" }, SYNTAX.map(([ex, txt]) => [
        h("dt", null, h("button", { type: "button", class: "chip-code", onclick: () => {
          const q = qInput(); q.value = (q.value.trim() + " " + ex).trim(); S.q = q.value; Layers.hide(); newSearch(); } }, ex)),
        h("dd", null, txt)]))));
  filtersEl = UI.drawer("Filters", body, [reset, h("span", { class: "spacer" }), UI.btn("Show results", { kind: "primary", onclick: () => Layers.hide() })]);
}
function openFilters(syntax) {
  Layers.show(filtersEl);
  if (syntax) setTimeout(() => $("#syntax").scrollIntoView({ block: "start", behavior: "smooth" }), 60);
}
function syncForm() {
  $("#q").value = S.q;
  if (HOME.input && document.activeElement !== HOME.input) HOME.input.value = S.q;
  const set = (id, v) => { if (F[id] && document.activeElement !== F[id]) F[id].value = v; };
  set("f-cat", S.cat); set("f-ext", S.ext.replace(/,/g, ", ")); set("f-scope", S.scope); set("f-age", S.age); set("f-health", S.health); set("f-checked", S.checked);
  set("f-sort", S.sort); set("f-pp", S.per_page); set("f-seeds", S.min_seeds || ""); set("f-minfiles", S.min_files || ""); set("f-maxfiles", S.max_files || "");
  for (const w of ["min", "max"]) {
    const v = S[w + "_size"], u = v >= 2 ** 40 ? 2 ** 40 : v >= GB ? GB : v >= MB ? MB : GB;
    if (F["u-" + w] && document.activeElement !== F["f-" + w + "size"]) { F["u-" + w].value = String(u); F["f-" + w + "size"].value = v ? +(v / u).toFixed(2) : ""; }
  }
  if (F["f-order"]) F["f-order"].replaceChildren(icon(orderIsAsc() ? "up" : "down", 16));
}

/* ---------------------------------------------------------------- active filters as removable chips */
function activeChips() {
  const c = [], add = (label, clear) => c.push({ label, clear });
  if (S.cat) add(S.cat, () => S.cat = "");
  if (S.ext) add(S.ext.split(",").map(e => "." + e).join(" "), () => S.ext = "");
  if (S.min_size || S.max_size) add("Size " + (S.min_size ? fmtBytes(S.min_size) : "0") + " – " + (S.max_size ? fmtBytes(S.max_size) : "∞"), () => { S.min_size = 0; S.max_size = 0; });
  if (S.min_seeds) add("≥ " + fmtNum(S.min_seeds) + " seeders", () => S.min_seeds = 0);
  if (S.min_files || S.max_files) add("Files " + fmtNum(S.min_files) + " – " + (S.max_files ? fmtNum(S.max_files) : "∞"), () => { S.min_files = 0; S.max_files = 0; });
  if (S.age) add("Indexed: " + (AGES.find(a => a[0] === S.age) || [, S.age])[1], () => S.age = "");
  if (S.scope) add(S.scope === "name" ? "Name only" : "Files only", () => S.scope = "");
  if (S.health) add((HEALTHS.find(a => a[0] === S.health) || [, S.health])[1], () => S.health = "");
  if (S.checked) add("Scanned: " + (CHECKS.find(a => a[0] === S.checked) || [, S.checked])[1], () => S.checked = "");
  return c;
}

/* =====================================================================
   RESULTS
   ===================================================================== */
let searchSeq = 0, lastFacets = null, lastSearch = null;
async function doSearch(opts = {}) {
  const seq = ++searchSeq;
  if (!opts.silent && !lastSearch) $("#results").replaceChildren(...Array.from({ length: 6 }, () => h("div", { class: "hit hit--ghost" })));
  let data;
  try { data = await api("/api/search?" + toParams(true)); }
  catch { if (!opts.silent) $("#results").replaceChildren(UI.empty("Could not reach the server", "Check your connection and try again.")); return; }
  if (seq !== searchSeq) return;                  // a newer search arrived
  lastSearch = data;
  if (data.facets) lastFacets = data.facets;
  const y = scrollY;
  renderSummary(data);
  renderFacets();
  const box = $("#results");
  if (!data.results.length) {
    box.replaceChildren(UI.empty(data.suggestion ? "No results" : "Nothing matches",
      data.suggestion ? "Try the suggestion above." : "Try fewer words, another spelling, or remove a filter."));
    $("#pager").replaceChildren();
  } else {
    box.replaceChildren(...data.results.map(hit));
    UI.pager($("#pager"), data.page, data.pages, p => { S.page = p; syncForm(); pushUrl(false); doSearch(); scrollTo({ top: 0, behavior: "smooth" }); });
  }
  if (opts.silent && Math.abs(scrollY - y) > 1) scrollTo(0, y);     // an auto-refresh never moves the page
}

function renderSummary(d) {
  const sortSel = UI.select(SORTS.filter(([v]) => v !== "relevance" || d.terms.length), d.sort, v => { S.sort = v; S.order = ""; newSearch({ stay: true }); }, "Sort by", "select--plain");
  const dir = UI.btn("", { icon: orderIsAsc() ? "up" : "down", title: orderIsAsc() ? "Ascending: click to reverse" : "Descending: click to reverse", kind: "quiet",
    onclick: () => { S.order = orderIsAsc() ? "desc" : "asc"; newSearch({ stay: true }); } });
  const chips = activeChips();
  const q = S.q.trim();
  const head = h("div", { class: "serp__bar" },
    h("div", { class: "serp__count" },
      h("h1", null, d.total ? [h("b", null, fmtNum(d.total)), d.total === 1 ? " result" : " results"] : "No results",
        q ? [" for ", h("q", null, q)] : S.browse && !hasFilters() ? " in the whole index" : ""),
      h("span", { class: "note" }, `${d.took_ms} ms${d.cached ? " · cached" : ""}`)),
    h("div", { class: "serp__ctrls" },
      UI.btn("Refine", { icon: "sliders", kind: "ghost", cls: "only-narrow", onclick: () => Layers.toggle($("#facets")) }),
      UI.btn("Filters" + (chips.length ? ` · ${chips.length}` : ""), { icon: "sliders", kind: chips.length ? "accent" : "ghost", cls: "only-wide", onclick: () => openFilters() }),
      h("label", { class: "sortby" }, h("span", null, "Sort"), sortSel), dir));
  const parts = [head];
  const inq = (d.applied || []).map(a => UI.tag(a, "code", "Typed in the search itself"));
  if (chips.length || inq.length) parts.push(h("div", { class: "chips" },
    chips.map(c => h("button", { type: "button", class: "chip-x", title: "Remove this filter", onclick: () => { c.clear(); newSearch({ stay: true }); } }, c.label, icon("close", 12))),
    inq, chips.length > 1 ? h("button", { type: "button", class: "linkish", onclick: () => { const keep = { q: S.q, sort: S.sort, per_page: S.per_page }; Object.assign(S, DEFAULT_S, keep); newSearch({ stay: true }); } }, "Clear all") : null));
  if (d.suggestion) parts.push(h("p", { class: "dym" }, "Did you mean ", h("a", { href: "#", onclick: e => { e.preventDefault(); S.q = d.suggestion; newSearch(); } }, d.suggestion), "?"));
  for (const w of d.warnings || []) parts.push(UI.alert("warn", w));
  $("#summary").replaceChildren(...parts);
}

function facetGroup(title, items, active, onclick, label, dot) {
  const shown = items.filter(i => i.count > 0 || active(i.name));
  if (!shown.length) return null;
  const max = Math.max(1, ...shown.map(i => i.count));
  return h("section", { class: "facet" }, h("h3", { class: "facet__title" }, title),
    h("ul", { class: "facet__list" }, shown.map(i => h("li", null, h("button", { type: "button", class: "facet__item" + (active(i.name) ? " is-on" : ""), "aria-pressed": String(active(i.name)),
      title: title === "Health" ? STATE_HELP[i.name] || null : null, onclick: () => onclick(i.name) },
      dot ? h("i", { class: "dot dot--" + i.name, "aria-hidden": "true" }) : null,
      h("span", { class: "facet__label" }, label ? label(i.name) : i.name),
      h("span", { class: "facet__n" }, fmtCompact(i.count)),
      h("span", { class: "facet__bar", "aria-hidden": "true", style: `--w:${(i.count / max * 100).toFixed(1)}%` }))))));
}
function renderFacets() {
  const f = lastFacets, box = $("#facets");
  if (!f || (lastSearch && !lastSearch.total && !hasFilters())) { box.replaceChildren(); return; }
  const sizeActive = n => { const r = SIZE_FACETS[n]; return r && S.min_size === r[0] && S.max_size === r[1]; };
  const groups = [
    facetGroup("Category", f.categories, n => S.cat === n, n => { S.cat = S.cat === n ? "" : n; newSearch({ stay: true }); }),
    f.states ? facetGroup("Health", STATE_ORDER.map(k => f.states.find(x => x.name === k)).filter(Boolean), n => S.health === n, n => { S.health = S.health === n ? "" : n; newSearch({ stay: true }); }, n => STATE_LABEL[n] || n, true) : null,
    facetGroup("Size", f.sizes, sizeActive, n => { const r = SIZE_FACETS[n]; if (sizeActive(n)) { S.min_size = 0; S.max_size = 0; } else { S.min_size = r[0]; S.max_size = r[1]; } newSearch({ stay: true }); }),
    facetGroup("Extension", f.extensions, n => S.ext === n, n => { S.ext = S.ext === n ? "" : n; newSearch({ stay: true }); }, n => "." + n),
    f.checked ? facetGroup("Last health scan", f.checked, n => S.checked === n, n => { S.checked = S.checked === n ? "" : n; newSearch({ stay: true }); }, n => (CHECKS.find(c => c[0] === n) || [, n])[1]) : null,
  ];
  box.replaceChildren(...[
    h("header", { class: "rail__head" }, h("h2", null, "Refine"), UI.btn("", { icon: "close", title: "Close", kind: "quiet", cls: "only-narrow", onclick: () => Layers.hide() })),
    ...groups,
    UI.btn("More filters", { icon: "sliders", kind: "ghost", cls: "rail__more", onclick: () => openFilters() }),
  ].filter(Boolean));
}

const detailUrl = r => "/torrent/" + r.ih + (S.q.trim() ? "?q=" + encodeURIComponent(S.q.trim()) : "");
const openRows = new Set();                       // expanded results survive an auto-refresh
function hit(r) {
  const sc = scanText(r);
  const copy = UI.btn("", { icon: "copy", title: "Copy magnet link", kind: "quiet", onclick: e => { e.stopPropagation(); copyText(r.magnet, copy); } });
  const more = h("div", { class: "hit__more" }, openRows.has(r.ih) ? detailBox(r) : null);
  const toggle = UI.btn("", { icon: "down", title: "Details", kind: "quiet", cls: "hit__toggle" });
  const el = h("article", { class: "hit" + (openRows.has(r.ih) ? " is-open" : ""), "data-ih": r.ih },
    h("span", { class: "hit__icon", title: r.category }, icon(r.category, 20)),
    h("div", { class: "hit__main" },
      h("a", { class: "hit__title", href: detailUrl(r) }, hlNodes(r.name_hl)),
      h("div", { class: "hit__meta" },
        h("span", null, fmtBytes(r.size)),
        h("span", null, plural(r.file_count, "file")),
        r.exts.length ? h("span", { class: "hit__exts" }, r.exts.slice(0, 3).map(e => "." + e).join(" ")) : null,
        h("span", { title: fmtDateTime(r.indexed_at) }, "indexed " + fmtAgo(r.indexed_at) + (fmtAgo(r.indexed_at) === "now" ? "" : " ago")),
        h("span", { class: "hit__scan is-" + (sc.cls || "ok"), title: sc.title }, sc.cls === "never" ? "never scanned" : "scanned " + sc.text + (sc.text === "now" ? "" : " ago") + (sc.cls === "over" ? " · overdue" : "")),
        r.private ? UI.tag("private", "warn", "Private torrent: DHT/PEX are not used") : null,
        r.state !== "alive" ? UI.state(r.state) : null)),
    h("div", { class: "hit__health" }, UI.meter(r)),
    h("div", { class: "hit__actions" },
      UI.btn("", { icon: "magnet", title: "Open in your BitTorrent client", kind: "magnet", href: r.magnet }), copy, toggle),
    more);
  const flip = () => {
    const open = !el.classList.contains("is-open");
    el.classList.toggle("is-open", open);
    if (open) { openRows.add(r.ih); if (!more.firstChild) more.append(detailBox(r)); } else openRows.delete(r.ih);
    toggle.setAttribute("aria-expanded", String(open));
  };
  toggle.onclick = e => { e.stopPropagation(); flip(); };
  el.onclick = e => { if (!e.target.closest("a, button, .hit__more")) flip(); };
  return el;
}
function detailBox(r) {
  return h("div", { class: "detail" },
    h("dl", { class: "detail__facts" },
      h("div", null, h("dt", null, "Reached by connecting"), h("dd", null, h("b", null, `${fmtNum(r.seeders)} seeders · ${fmtNum(r.peers)} leechers`), r.conf_at ? ` · ${fmtRel(r.conf_at)}` : " · never connected")),
      h("div", null, h("dt", null, "DHT / trackers claim"), h("dd", { class: r.state === "claimed" ? "warn-text" : null }, `${fmtNum(r.claimed_seeders)} seeders · ${fmtNum(r.claimed_peers)} leechers`)),
      h("div", null, h("dt", null, "Health scan"), h("dd", null, scanText(r).title))),
    sourcesList(r.hd),
    (r.matched_files || []).length ? h("div", { class: "detail__files" }, h("h4", null, "Matching files"),
      h("ul", null, r.matched_files.map(m => h("li", { title: m.path }, h("span", null, hlNodes(m.hl)), h("i", null, fmtBytes(m.size)))))) : null,
    r.top_files && !(r.matched_files || []).length ? h("div", { class: "detail__files" }, h("h4", null, "Files"),
      h("ul", null, r.top_files.map(f => h("li", null, h("span", null, f))), r.file_count > 3 ? h("li", { class: "muted" }, `… and ${fmtNum(r.file_count - r.top_files.length)} more`) : null)) : null,
    h("div", { class: "detail__actions" },
      UI.btn("Open magnet", { icon: "magnet", kind: "primary", href: r.magnet }),
      UI.btn("Torrent page", { after: "arrow", kind: "ghost", href: detailUrl(r) })));
}

/* ---------------------------------------------------------------- the header search box */
const headAc = attachSuggest($("#q"), $("#ac"), v => { $("#q").value = v + " "; S.q = v; newSearch(); });
$("#q").addEventListener("input", () => {
  clearTimeout(window.__st);
  window.__st = setTimeout(() => { if (S.q !== $("#q").value.trim()) { S.q = $("#q").value.trim(); newSearch({ replace: true, stay: true }); } }, 450);
});
$("#search-form").onsubmit = e => { e.preventDefault(); clearTimeout(window.__st); headAc.close(); S.q = $("#q").value.trim(); newSearch(); };
addEventListener("popstate", () => { fromParams(new URLSearchParams(location.search)); syncForm(); run(); });
addEventListener("keydown", e => {                // "/" focuses the search box
  if (e.key !== "/" || e.ctrlKey || e.metaKey || e.altKey || /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement.tagName)) return;
  if (currentTab !== "search") return;
  e.preventDefault(); (isHome() && HOME.input ? HOME.input : $("#q")).focus();
});

/* ---------------------------------------------------------------- refresh (header ↻ / auto-refresh): whatever view is open */
async function refreshView(o) {
  if (currentTab === "stats") return loadStats({ force: !!o.manual });
  if (currentTab === "admin") { refreshPill(); if (window.onAdminRefresh) window.onAdminRefresh(); return; }
  if (isHome()) return loadHome();
  refreshPill();
  if (!o.manual && document.activeElement === $("#q") && (headAc.open || $("#q").value.trim() !== S.q)) return;   // typing
  return doSearch({ silent: true });
}

/* ---------------------------------------------------------------- start */
(function init() {
  buildFilters();
  fromParams(new URLSearchParams(location.search));
  syncForm();
  setTab(location.hash.slice(1) || "search");
  run();
  if (!isHome()) refreshPill();
  autoRefresh.set(refreshView);                  // off by default: nothing reloads by itself unless chosen in the header
})();
