"use strict";
/* admin.js — admin panel (index.html) and the admin session on torrent.html.
   Shortcut: Ctrl+Alt+A (on Mac ⌃⌥A), or the URL /#admin (phones). Opens the password dialog; the password is checked ON THE SERVER,
   which returns a session cookie. This file only renders: without a session, the /api/admin/* API answers 401.
   Nothing visible advertises the panel. */
(function () {
  const HAS_PANEL = !!document.getElementById("view-admin");

  async function req(method, path, body) {
    const opts = { method, credentials: "same-origin", headers: {} };
    if (method !== "GET") { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body || {}); }
    const r = await fetch(path, opts);
    let data = null;
    try { data = await r.json(); } catch {}
    if (!r.ok) {
      if (r.status === 401 && path !== "/api/admin/login") lock();
      const e = new Error((data && data.error) || (T("Error ") + r.status)); e.status = r.status; e.data = data; throw e;
    }
    return data;
  }

  /* ---------------------------------------------------------------- access */
  function unlock() { window.adminUnlocked = true; const t = document.getElementById("tab-admin"); if (t) t.hidden = false; }
  function lock() {
    window.adminUnlocked = false;
    const t = document.getElementById("tab-admin"); if (t) t.hidden = true;
    if (HAS_PANEL && typeof currentTab !== "undefined" && currentTab === "admin") setTab("search");
  }
  function goAdmin() { if (HAS_PANEL) { location.hash = "admin"; setTab("admin"); } else location.href = "/#admin"; }

  let dlg, pwd, msg, okBtn;
  function openLogin() {
    if (window.adminUnlocked) return goAdmin();
    if (!dlg) {
      pwd = h("input", { type: "password", autocomplete: "current-password", placeholder: T("Password"), "aria-label": T("Admin password"), required: true });
      msg = h("p", { class: "login__msg", role: "alert" });
      okBtn = UI.btn(T("Sign in"), { kind: "primary", type: "submit" });
      const form = h("form", { class: "login" },
        h("img", { src: "/static/logo.svg", alt: "", width: "40", height: "40" }),
        h("h2", null, T("Admin access")),
        h("p", { class: "note" }, T("Enter the password to unlock the panel.")),
        pwd, msg, h("div", { class: "login__btns" }, UI.btn(T("Cancel"), { kind: "ghost", onclick: () => dlg.close() }), okBtn));
      form.onsubmit = async e => {
        e.preventDefault();
        okBtn.disabled = true; msg.textContent = "";
        try { await req("POST", "/api/admin/login", { password: pwd.value }); pwd.value = ""; dlg.close(); unlock(); goAdmin(); }
        catch (err) { msg.textContent = TS(err.message); pwd.select(); form.classList.remove("is-shaking"); void form.offsetWidth; form.classList.add("is-shaking"); }
        finally { okBtn.disabled = false; }
      };
      dlg = h("dialog", { class: "modal", id: "adm-login" }, form);
      dlg.addEventListener("click", e => { if (e.target === dlg) dlg.close(); });   // click outside: close
      document.body.append(dlg);
    }
    msg.textContent = ""; pwd.value = "";
    dlg.showModal(); pwd.focus();
  }
  document.addEventListener("keydown", e => {
    if (e.ctrlKey && e.altKey && !e.shiftKey && !e.metaKey && e.code === "KeyA") { e.preventDefault(); openLogin(); }
  });
  // /#admin is the way in on a phone: it opens the panel with a session, else the password dialog.
  // The torrent page sends /torrent/…#admin to /#admin.
  window.askAdmin = openLogin;
  if (!HAS_PANEL && location.hash === "#admin") { location.replace("/#admin"); return; }
  const wantsAdmin = () => window.INITIAL_HASH === "#admin" || location.hash === "#admin";
  req("GET", "/api/admin/me").then(r => {
    if (!r.admin) { if (HAS_PANEL && wantsAdmin()) openLogin(); return; }
    unlock();
    if (HAS_PANEL && wantsAdmin()) setTab("admin");
  }).catch(() => {});
  if (!HAS_PANEL) return;

  /* ============================================================ PANEL ============================================================ */
  const A = { rules: [], byId: {}, rule: "", hq: "", hsort: "seeders", hpage: 1, pSeeds: false, pElse: false, built: false };
  const SCOPES = [["all", T("Name and files")], ["name", T("Name only")], ["files", T("Files only")]];
  const MODES = [["word", T("Whole word")], ["substring", T("Contains the text")], ["regex", T("Regular expression")]];
  const lbl = (list, v) => (list.find(x => x[0] === v) || [, v])[1];
  const E = {};
  const toast = UI.toast;
  const ruleName = id => id === "ai" ? T("AI moderation") : A.byId[id] ? A.byId[id].term : T("(deleted rule)");
  const errBox = e => UI.alert("bad", TS(e.message));
  const SUBTABS = [["overview", T("Overview"), "pulse"], ["system", T("System"), "chip"], ["settings", T("Settings"), "sliders"], ["trackers", T("Trackers"), "info"], ["rules", T("Hide rules"), "close"],
                   ["hidden", T("Hidden"), "folder"], ["peers", T("Peers"), "search"], ["ai", T("AI moderation"), "sparkle"]];
  const card = (o, ...body) => UI.panel(o, ...body);
  const column = (...cards) => h("div", { class: "console__col" }, ...cards);   // side by side on wide screens

  function build() {
    if (A.built) return;
    A.built = true;
    E.status = h("p", { class: "note" });
    E.pwdWarn = UI.alert("bad", T("You are using the default password (\"admin\"). Anyone reaching this site can sign in: start with --admin-password or the TS_ADMIN_PASSWORD variable."));
    E.pwdWarn.hidden = true;
    const logout = UI.btn(T("Sign out"), { icon: "logout", kind: "ghost", sm: true, onclick: async () => { try { await req("POST", "/api/admin/logout"); } catch {} lock(); } });

    /* --- rules --- */
    E.term = h("input", { type: "text", placeholder: T("Word, text or expression to hide…"), "aria-label": T("Term"), maxlength: "200" });
    E.scope = UI.select(SCOPES, "all", null, T("Where to search"));
    E.mode = UI.select(MODES, "word", null, T("Match type"));
    E.prevBtn = UI.btn(T("Preview"), { kind: "ghost", onclick: previewRule });
    E.addBtn = UI.btn(T("Hide"), { kind: "primary", type: "submit" });
    E.preview = h("div", { class: "subpanel", hidden: true });
    E.ruleForm = h("form", { class: "inline-form" }, E.term, E.scope, E.mode, E.prevBtn, E.addBtn);
    E.ruleForm.onsubmit = e => { e.preventDefault(); addRule(); };
    E.rulesBox = h("div");

    /* --- hidden --- */
    E.ruleSel1 = h("select", { "aria-label": T("Filter by rule") }); E.ruleSel1.onchange = () => setRule(E.ruleSel1.value);
    E.hq = h("input", { type: "search", placeholder: T("Filter by name or infohash…"), "aria-label": T("Filter hidden") });
    let hqT; E.hq.oninput = () => { clearTimeout(hqT); hqT = setTimeout(() => { A.hq = E.hq.value.trim(); A.hpage = 1; loadHidden(); }, 300); };
    const hsort = UI.select([["seeders", T("Most seeders")], ["peers_known", T("Most known peers")], ["date", T("Recently indexed")], ["size", T("Size")], ["name", T("Name")]],
      A.hsort, v => { A.hsort = v; A.hpage = 1; loadHidden(); }, T("Order"));
    E.refreshBtn = UI.btn(T("Probe peers now"), { kind: "ghost", title: T("The crawler reconnects to the swarm of these torrents as soon as it has a free slot and records their peers") });
    E.refreshBtn.onclick = async () => {
      busy(E.refreshBtn, true, T("Queuing…"));
      try { const r = await req("POST", "/api/admin/refresh", { rule: A.rule }); toast(T`${fmtNum(r.queued)} torrents queued for probing (${fmtNum(r.pending)} pending). Peers will appear within seconds or minutes.`); loadStatus(); }
      catch (e) { toast(TS(e.message), true); } finally { busy(E.refreshBtn, false); }
    };
    E.hsum = h("p", { class: "note" }); E.hlist = h("div", { class: "cards" }); E.hpager = h("nav", { class: "pager" });

    /* --- peers of hidden content --- */
    E.ruleSel2 = h("select", { "aria-label": T("Filter by rule") }); E.ruleSel2.onchange = () => setRule(E.ruleSel2.value);
    const allBtn = UI.btn(T("Search these peers in other torrents"), { kind: "primary", title: T("Searches all these IPs in torrents that are NOT hidden"),
      onclick: () => searchPeers({ from_rule: A.rule, from_seeds: A.pSeeds }, A.pSeeds ? T("seeders of hidden content") : T("all peers of hidden content")) });
    E.psum = h("p", { class: "note" }); E.pbox = h("div");

    /* --- peer search --- */
    E.ips = h("textarea", { rows: "3", placeholder: T("IPs or networks separated by spaces, commas or line breaks.  E.g.: 203.0.113.7  198.51.100.0/24  2001:db8::1"), "aria-label": T("IPs to search") });
    E.sSeeds = false; E.sHidden = false;
    const sForm = h("form", { class: "stack" }, E.ips,
      h("div", { class: "toolbar" }, UI.toggle(T("Only where they act as seeder"), false, v => E.sSeeds = v), UI.toggle(T("Also include hidden torrents"), false, v => E.sHidden = v),
        h("span", { class: "spacer" }), UI.btn(T("Search"), { kind: "primary", type: "submit", icon: "search" })));
    sForm.onsubmit = e => { e.preventDefault(); searchPeers({ ips: E.ips.value }, null); };
    E.ssum = h("p", { class: "note" }); E.sres = h("div", { class: "cards" });
    E.searchCard = card({ title: T("Peer search in other torrents"), id: "adm-search" },
      UI.help(null, T("Are these peers or seeders in torrents NOT covered by any rule? Already hidden content is excluded by default. Click any IP in the tables to search it here.")),
      sForm, E.ssum, E.sres);

    const panes = {
      overview: buildOverview(),
      system: buildSystem(),
      settings: buildSettings(),
      trackers: buildTrackers(),
      rules: [card({ title: T("Hide from search") },
        UI.help(null, T("Torrents whose name or files match disappear from search, autocomplete, \"similar\" and their public page. "),
          h("b", null, T("They are not deleted")), T(": they stay indexed, keep being measured, and you can show them again by pausing or deleting the rule. A new rule applies at once to what is indexed from then on; past torrents are checked little by little in the background. Case and accents do not matter. "),
          h("b", null, T("Whole word")), T(": \"foo\" hides \"Foo.Bar.mkv\" but not \"foobar\"; several words = that sequence. "),
          h("b", null, T("Contains")), T(": also inside other words. "), h("b", null, T("Regex")), T(": Python regular expression.")),
        E.ruleForm, E.preview, E.rulesBox)],
      hidden: [card({ title: T("Hidden content and why"), id: "adm-hidden" },
        h("div", { class: "toolbar" }, E.ruleSel1, E.hq, hsort, h("span", { class: "spacer" }), E.refreshBtn), E.hsum, E.hlist, E.hpager)],
      peers: [card({ title: T("Peers and seeders of hidden content"), id: "adm-peers" },
        UI.help(null, T("IPs seen in the swarm of hidden torrents. \"Elsewhere\" = in how many NON-hidden torrents the same IP appears. "),
          T("An IP is not a person: CGNAT, VPNs, seedboxes and fake DHT peers share or invent addresses.")),
        h("div", { class: "toolbar" }, E.ruleSel2,
          UI.toggle(T("Seeders only"), A.pSeeds, v => { A.pSeeds = v; loadPeers(); }),
          UI.toggle(T("Only those in other torrents"), A.pElse, v => { A.pElse = v; loadPeers(); }), h("span", { class: "spacer" }), allBtn),
        E.psum, E.pbox), E.searchCard],
      ai: buildAI(),
    };
    E.subBtns = {}; E.panes = {};
    const nav = h("nav", { class: "console__nav", role: "tablist", "aria-label": T("Admin sections") }, SUBTABS.map(([id, label, ic]) => {
      const b = h("button", { type: "button", role: "tab", "aria-selected": "false", onclick: () => showSub(id) }, icon(ic, 16), h("span", null, label));
      E.subBtns[id] = b; return b;
    }));
    for (const [id] of SUBTABS) E.panes[id] = h("div", { class: "console__pane console__pane--" + id, role: "tabpanel", hidden: true }, panes[id]);
    $("#view-admin").replaceChildren(h("div", { class: "console" },
      h("header", { class: "console__head" }, h("h1", { class: "display display--sm" }, T("Control room")), E.status, logout),
      nav, E.pwdWarn, ...SUBTABS.map(([id]) => E.panes[id])));
  }

  /* ---------------------------------------------------------------- sub-tabs */
  function curSub() {
    const v = store.get("admSub");
    return SUBTABS.some(([id]) => id === v) ? v : "overview";
  }
  function showSub(id, noLoad) {
    store.set("admSub", id);
    for (const [k] of SUBTABS) { E.panes[k].hidden = k !== id; E.subBtns[k].setAttribute("aria-selected", String(k === id)); }
    if (!noLoad) loadSub(id);
  }
  function loadSub(id) {
    if (id === "overview" || id === "settings") loadConfig();
    else if (id === "system") loadSystem();
    else if (id === "trackers") loadTrackers();
    else if (id === "rules") loadRules();
    else if (id === "hidden") loadHidden();
    else if (id === "peers") loadPeers();
    else if (id === "ai") { loadAI(true); loadAIList(); }
  }

  /* ---------------------------------------------------------------- overview: suggestions, forecast, scaling, disk */
  const CFG = { data: null, dirty: false, inputs: {} };
  const APPLY = { live: ["ok", T("applies at once")], restart: ["warn", T("applies when the service restarts")], installer: ["accent", T("applied by install.sh (run it again)")] };
  const SOURCES = { panel: T("panel"), unit: T("unit"), default: T("default") };       // where a setting's value comes from
  const LEVELS = { high: T("high"), critical: T("critical") };                       // memory guard
  const fmtH = x => x == null ? "—" : x < 1 ? "< 1 h" : x < 48 ? fmtDec(x) + " h" : fmtDec(x / 24) + " d";
  const fmtVal = v => Array.isArray(v) ? T`${v.length} URLs` : typeof v === "boolean" ? (v ? T("on") : T("off")) : typeof v === "number" ? (Number.isInteger(v) ? fmtNum(v) : fmtDec(v)) : String(v);

  function buildOverview() {
    E.ovNotes = h("div", { class: "stack" });
    E.ovAuto = h("span", { class: "note" });
    E.ovApplyAll = UI.btn(T("Apply all safe"), { kind: "ghost", sm: true, title: T("Applies every suggestion marked safe"), onclick: () => {
      const ch = {}; (CFG.data.suggestions || []).filter(x => x.safe && x.key).forEach(x => ch[x.key] = x.value);
      if (Object.keys(ch).length) saveChanges(ch, E.ovApplyAll);
    } });
    E.ovSugg = h("div", { class: "advice" }, T("Loading…"));
    E.ovFc = h("div", { class: "fig-grid" });
    E.ovScale = h("div");
    E.ovDisk = h("div", null, T("Loading…"));
    const forecast = card({ title: T("Forecast") }, E.ovFc);
    return [column(
      card({ title: T("Suggestions"), tools: [E.ovAuto, E.ovApplyAll] }, E.ovNotes, E.ovSugg),
      card({ title: T("Scaling: what more cores would give") },
        UI.help(null, T("Suggested sizing for each number of cores (same formulas as install.sh: probes 125 × cores, attempts 40 × cores, "),
          T("connections 3 × memory budget) and the re-scan capacity it would give, from the scans per re-scan slot and hour measured on this machine. "),
          T("The crawler is limited by the network, not the CPU: more cores mostly allow more probes and connection attempts without the CPU brake.")),
        E.ovScale)),
      column(forecast, card({ title: T("Dead torrents and disk"), id: "adm-disk" },
        UI.help(null, T("Torrents with no sign of life for the days set in Settings → Maintenance (nobody reached, no DHT address or sighting, "),
          T("no tracker claiming a swarm, and the last 3 scans reached nobody) are deleted once a day; a tombstone keeps their name and "),
          T("dates, so their page says when they died instead of \"not found\". Deleted torrents keep their disk until a compaction rewrites "),
          T("the data without them: the service restarts, compacts (minutes with millions of torrents: the web is unavailable meanwhile) and "),
          T("rebuilds the search index in the background. It runs by itself (Settings → Maintenance: share deleted and hour, at most once a "),
          T("week, under systemd), with the button below, or with tools.py compact with the service stopped.")),
        E.ovDisk))];
  }

  async function loadDisk() {
    let d;
    try { d = await req("GET", "/api/admin/compact"); }
    catch (e) { if (e.status !== 401) E.ovDisk.replaceChildren(errBox(e)); return; }
    const last = d.last;
    const btn = UI.btn(d.requested ? T("Compaction pending") : T("Compact now"), { kind: "primary", disabled: !d.systemd || !d.deleted || d.requested,
      title: !d.systemd ? T("Not running under systemd: stop the service and run tools.py compact") : !d.deleted ? T("Nothing deleted to remove") : T("Restarts and compacts") });
    btn.onclick = async () => {
      if (!confirm(T`Compact now? The service restarts and rewrites its data without ${fmtNum(d.deleted)} deleted torrents ` +
                   T`(≈ ${fmtBytes(d.reclaim_bytes)} back). The web is unavailable while it runs; the search index is rebuilt afterwards.`)) return;
      busy(btn, true, T("Restarting…"));
      try { await req("POST", "/api/admin/compact"); toast(T("Compacting… the page reloads in 60 s.")); setTimeout(() => location.reload(), 60000); }
      catch (e) { toast(TS(e.message), true); busy(btn, false); }
    };
    E.ovDisk.replaceChildren(
      h("div", { class: "fig-grid" },
        UI.figure(T("Deleted, still on disk"), fmtNum(d.deleted), T`of ${fmtNum(d.documents)} documents`, d.deleted ? "warn" : null),
        UI.figure(T("A compaction frees ≈"), fmtBytes(d.reclaim_bytes), T("metadata, names, health slots, index")),
        UI.figure(T("Dead torrents deleted"), fmtNum(d.dead_purged), d.purge_dead_days ? T`after ${fmtNum(d.purge_dead_days)} days without a sign of life` : T("purge off (0 days)")),
        UI.figure(T("Tombstones"), fmtNum(d.tombstones), T`${fmtNum(d.revived)} came back and were indexed again`),
        UI.figure(T("Automatic compaction"), !d.auto || !d.auto.pct ? T("off") : d.auto.next_at ? fmtRel(d.auto.next_at) : T("waiting"),
          !d.auto || !d.auto.pct ? T("Settings → Maintenance") : !d.systemd ? T("only under systemd") :
          d.auto.next_at ? T`${fmtDateTime(d.auto.next_at)} · ≥ ${d.auto.pct} % deleted` : T`when ≥ ${d.auto.pct} % is deleted, at ${String(d.auto.hour).padStart(2, "0")}:00`),
        UI.figure(T("Last compaction"), last && last.at ? fmtRel(last.at) : T("never"), !last ? "" : (last.by === "auto" ? T("automatic · ") : "") +
          (last.result === "ok" ? T`${fmtNum(last.deleted)} removed · ${fmtDec(last.freed_mb)} MB freed · ${fmtDec(last.seconds)} s`
          : last.result === "failed" ? T("failed: the data was left as it was (see the log)") : TS(last.result)))),
      h("div", { class: "toolbar toolbar--end" }, btn));
  }

  function renderOverview(d) {
    const notes = (d.notes || []).map(n => UI.alert("bad", TS(n)));
    if ((d.pending_restart || []).length) notes.push(restartBanner(d));
    E.ovNotes.replaceChildren(...notes);
    const auto = (d.settings || []).find(r => r.key === "autotune");
    const last = (d.autotune_log || [])[0];
    E.ovAuto.replaceChildren(UI.tag(T("auto-tune ") + (auto && auto.value ? T("on") : T("off")), auto && auto.value ? "ok" : null),
      last ? T` last: ${last.key} ${fmtVal(last.from)} → ${fmtVal(last.to)}${last.undo ? T(" (undone)") : ""} ${fmtRel(last.at)}` : "");
    const sug = d.suggestions || [];
    E.ovApplyAll.hidden = !sug.some(x => x.safe && x.key);
    E.ovSugg.replaceChildren(...(sug.length ? sug.map(x => {
      const btn = x.key ? UI.btn(T("Apply"), { kind: "primary", sm: true }) : null;
      if (btn) btn.onclick = () => saveChanges({ [x.key]: x.value }, btn);
      return h("div", { class: "advice__item advice__item--" + (["bad", "warn", "info"].includes(x.severity) ? x.severity : "info") },
        h("div", { class: "advice__text" }, h("b", null, TS(x.title)),
          x.key ? h("code", { class: "mono" }, `${x.key}: ${fmtVal(x.current)} → ${fmtVal(x.value)}`) : null,
          x.safe ? UI.tag(T("safe"), "ok", T("auto-tune may apply it")) : null,
          h("p", { class: "note" }, TS(x.reason))), btn);
    }) : [UI.note(T("Nothing to suggest: the configuration fits this machine and the load."))]));
    const f = d.forecast;
    if (!f) { E.ovFc.replaceChildren(UI.note(d.advisor_error ? T("The forecast could not be computed (see the log).") : T("No data yet."))); return; }
    const sc = f.scans, ix = f.indexing, dk = f.disk, mm = f.memory, cpu = f.cpu;
    E.ovFc.replaceChildren(
      UI.figure(T("Health scans"), `${fmtNum(sc.done_h)}/h`, T`${fmtNum(sc.needed_h)}/h needed · ${fmtNum(sc.overdue)} overdue (${fmtDec(sc.overdue_pct)} %) · ` +
        (sc.catch_up_h != null ? T`up to date in ≈ ${fmtH(sc.catch_up_h)}` : T`backlog grows ≈ ${fmtNum(sc.growing_h)}/h`), sc.catch_up_h == null && sc.overdue ? "warn" : null),
      UI.figure(T("Indexing"), ix.per_h != null ? `${fmtNum(ix.per_h)}/h` : "—", T`≈ ${fmtNum(ix.per_day)} per day · ≈ ${fmtNum(ix.in_30d)} torrents in 30 days`),
      UI.figure(T("Disk"), dk.free != null ? fmtBytes(dk.free) + T(" free") : "—", T`data ${fmtBytes(dk.data || 0)} (${fmtBytes(dk.bytes_per_torrent || 0)}/torrent)` +
        (dk.days_left != null ? T` · full in ≈ ${fmtDec(dk.days_left)} d` : ""), dk.days_left != null && dk.days_left < 30 ? "bad" : null),
      UI.figure(T("Memory"), mm.anon_mb != null ? T`${fmtNum(mm.anon_mb)} MB` : "—", T`budget ${fmtNum(mm.budget_mb)} MB` +
        (mm.slope_mb_day != null ? T` · trend ${mm.slope_mb_day >= 0 ? "+" : ""}${fmtDec(mm.slope_mb_day)} MB/day` : "") +
        (mm.days_to_budget != null ? T` · 75 % of the budget in ≈ ${fmtDec(mm.days_to_budget)} d` : "")),
      UI.figure(T("CPU"), cpu.pct != null ? fmtDec(cpu.pct) + " %" : "—", T`of ${fmtDec(cpu.cores)} core(s) · crawler loop ${cpu.loop_ms != null ? fmtDec(cpu.loop_ms) : "—"} ms`));
    const sca = d.scaling;
    if (!sca) return;
    E.ovScale.replaceChildren(
      UI.table([["", null, "is-left"], T("Workers"), T("Probes"), T("Attempts/s"), T("Connections"), T("Re-scan slots"), [T("Scan capacity/h"), T("Slots × measured scans per slot and hour")], [T("Up to date in"), T("Backlog ÷ (capacity − needed)")]],
        sca.rows.map(r => h("tr", { class: r.label === "now" ? "is-highlight" : "" },
          h("th", { class: "is-left is-key" }, r.label === "now" ? T("Current settings") : TS(r.label)), h("td", null, fmtNum(r.workers || 1)), h("td", null, fmtNum(r.max_probes)), h("td", null, fmtNum(r.connection_speed)),
          h("td", null, fmtNum(r.connections_limit)), h("td", null, fmtNum(r.rescan_slots)), h("td", null, fmtNum(r.scans_h)),
          h("td", { class: r.catch_up_h == null && sc.overdue ? "is-bad" : "" }, r.catch_up_h == null ? (sc.overdue ? T("never (grows)") : "—") : fmtH(r.catch_up_h)))), "tbl--stack"),
      UI.note(T`Re-scan share now ${fmtDec(sca.share * 100)} % · ≈ ${fmtDec(sca.per_slot_h)} scans per slot and hour (measured) · memory budget ${fmtNum(sca.budget_mb)} MB · needed ${fmtNum(sc.needed_h)} scans/h.`));
  }

  /* ---------------------------------------------------------------- system: CPU and memory of the service and of each worker (5.16) */
  const RANGES = [[900, T("15 min")], [3600, "1 h"], [21600, "6 h"], [86400, "24 h"], [604800, "7 d"], [2592000, "30 d"]];
  const SYS = { data: null, cards: [], seq: 0, range: +(store.get("admRange") || 3600) };
  const SYS_DEFS = () => [
    { id: "cpu", kind: "line", title: T("CPU of every process (% of one core)"), fmt: v => fmtDec(v) + " %", series: [{ key: "cpu", name: T("CPU"), c: "var(--c1)" }] },
    { id: "mem", kind: "line", title: T("Program memory, workers included"), fmt: v => fmtNum(v) + T(" MB"), series: [{ key: "mem_mb", name: T("Memory"), c: "var(--c4)" }] },
    { id: "loop", kind: "line", title: T("Crawler loop and store dispatch (ms)"), fmt: v => fmtDec(v) + T(" ms"),
      series: [{ key: "loop_ms", name: T("Loop (slowest worker)"), c: "var(--c3)" }, { key: "dispatch_ms", name: T("Store dispatch"), c: "var(--c2)" }] },
  ];
  function growth(m) {                             // worker processes' growth over the last hour (~0 once warmed up)
    if (m.workers_mb_h == null) return "";
    return T` (${m.workers_mb_h > 0 ? "+" : ""}${fmtDec(m.workers_mb_h)} MB/h` + (m.kb_per_probe != null ? T`, ${fmtDec(m.kb_per_probe)} KB kept per probe` : "") + ")";
  }
  function memFigure(m) {
    if (!m || m.rss_mb == null) return UI.figure(T("Program memory"), "—", T("not available on this system"));
    const mb = x => fmtBytes((x || 0) * 1048576), cg = m.cgroup, g = m.guard;
    const main = m.rss_anon_mb != null ? m.rss_anon_mb : m.rss_mb;
    const total = g && g.anon_mb != null ? g.anon_mb : main + (m.workers_mb || 0);
    const budget = g ? (g.effective_mb || g.budget_mb) : null;
    const note = (g ? T`budget ${mb(budget)}${g.effective_mb && g.effective_mb < g.budget_mb ? T` (set ${mb(g.budget_mb)}, capped below the limit)` : ""}` +
        `${g.level !== "normal" ? T(" · guard: ") + (LEVELS[g.level] || g.level).toUpperCase() : ""} · ` : "") +
      T`main ${mb(main)}` + (m.workers_mb ? T` · workers ${mb(m.workers_mb)}` : "") + growth(m) +
      (cg && cg.total_mb != null ? T` · the container shows ${mb(cg.total_mb)} (${mb(cg.page_cache_mb)} = file cache, freed when needed` +
        (cg.limit_mb ? T`; hard limit ${mb(cg.limit_mb)})` : ")") : "");
    return UI.figure(T("Program memory"), mb(total), note, g && g.level !== "normal" ? "warn" : null);
  }
  function buildSystem() {
    E.sysFigs = h("div", { class: "fig-grid" }, T("Loading…"));
    E.sysWorkers = h("div", null, T("Loading…"));
    const range = UI.seg(RANGES, SYS.range, v => { SYS.range = +v; store.set("admRange", v); loadSystem(true); }, T("Time range"));
    SYS.cards = SYS_DEFS().map(def => makeCard(def, () => SYS.data));
    return [card({ title: T("CPU and memory"), sub: T("Of the whole service: only seen here, the public Stats page does not show them") }, E.sysFigs),
      card({ title: T("Crawler processes"), id: "adm-workers" }, E.sysWorkers),
      card({ title: T("Over time"), tools: range }, h("div", { class: "chart-grid" }, SYS.cards.map(c => c.el)))];
  }
  async function loadSystem(force) {
    const seq = ++SYS.seq;
    let d;
    try { d = await req("GET", "/api/admin/system?seconds=" + SYS.range); }
    catch (e) { if (e.status !== 401 && seq === SYS.seq) E.sysFigs.replaceChildren(errBox(e)); return; }
    if (seq !== SYS.seq) return;                         // another range was chosen meanwhile
    const lv = d.live || {};
    SYS.data = { st: null, hist: d.history || [] };
    E.sysFigs.replaceChildren(
      lv.cpu == null ? UI.figure(T("CPU"), "—", T("not measured yet")) : UI.figure(T("CPU"), fmtDec(lv.cpu_pct) + " %",
        T`of ${fmtDec(lv.cpu_cores)} core${lv.cpu_cores === 1 ? "" : "s"} · ${fmtDec(lv.cpu)} % of one core` +
        (lv.cpu_brake != null && lv.cpu_brake < 1 ? T` · CPU brake: probes at ${Math.round(lv.cpu_brake * 100)} %` : ""), lv.cpu_brake < 1 ? "warn" : null),
      memFigure(d.memory),
      UI.figure(T("Crawler loop"), lv.loop_ms != null ? fmtDec(lv.loop_ms) + T(" ms") : "—", T`slowest worker · store dispatch ${lv.dispatch_ms != null ? fmtDec(lv.dispatch_ms) : "—"} ms`));
    E.sysWorkers.replaceChildren(loadTable(lv));
    for (const c of SYS.cards) c.paint(!!force);
  }
  function loadTable(lv) {
    const ws = lv.workers || [];
    if (!ws.length) return UI.empty(T("No crawler process yet"), T("They start a few seconds after the service."));
    const diag = w => w.diag ? Object.keys(w.diag).sort().map(k => `${k}=${w.diag[k]}`).join(" ") : "";
    return h("div", { class: "stack" },
      h("div", { class: "chips" },
        UI.tag(T`${lv.workers_alive}/${lv.workers_total} running`, lv.workers_alive === lv.workers_total ? "ok" : "bad"),
        lv.memory_level ? UI.tag(T("memory guard active"), "warn") : null,
        lv.trim_freed_mb ? UI.tag(T`malloc trims gave back ${fmtNum(lv.trim_freed_mb)} MB`) : null,
        lv.cpu_balance != null && ws.length > 1 ? UI.tag(lv.cpu_balance ? T("probes balanced by CPU") : T("even probe shares"), null,
          T("Settings → Worker balance: the probes move towards the workers with less CPU, a small step every few minutes")) : null),
      UI.table([T("Worker"), [T("State"), null, "is-left"], T("Probes"), [T("Share"), T("Part of the probes (and of the connection budget) this worker gets: even, or moved by the CPU balance")], T("CPU"), T("Loop"),
        [T("Memory / cap"), T("Hover a worker's memory for the sizes of its structures")], ["MB/h", T("Growth over the last hour (shown after 10 min): ~0 once warmed up")]],
        ws.map(w => h("tr", { class: w.alive ? "" : "is-bad" },
          h("th", { class: "is-left is-key" }, T`${w.i} · port ${w.port}`), workerState(w), h("td", null, fmtNum(w.probes || 0)),
          h("td", null, w.share != null ? fmtDec(w.share * 100) + " %" : "—"),
          h("td", { class: (w.cpu || 0) > 85 ? "is-warn" : "" }, w.cpu != null ? fmtDec(w.cpu) + " %" : "—"),
          h("td", { title: w.cpu_brake < 1 ? T("CPU brake active") : "" }, w.loop_ms != null ? fmtDec(w.loop_ms) + T(" ms") + (w.cpu_brake < 1 ? " ⚠" : "") : "—"),
          h("td", { class: w.recycles ? "is-warn" : "", title: (w.recycles ? T`Recycled ${w.recycles} time(s) for memory: a leak to report\n` : "") + diag(w) },
            (w.mem_mb != null ? fmtNum(w.mem_mb) + (w.cap_mb ? " / " + fmtNum(w.cap_mb) : "") + T(" MB") : "—") + (w.recycles ? T` · ${w.recycles} recycle(s)` : "")),
          h("td", { class: (w.mb_h || 0) > 20 ? "is-warn" : "" }, w.mb_h != null ? (w.mb_h > 0 ? "+" : "") + fmtDec(w.mb_h) : "—"))), "tbl--stack"));
  }

  function restartBanner(d) {
    const b = UI.btn(T("Restart service"), { kind: "primary", sm: true, disabled: !d.systemd,
      title: d.systemd ? T("Flushes everything and restarts (≈ 10-60 s without the web)") : T("Not running under systemd: restart it yourself") });
    b.onclick = async () => {
      if (!confirm(T("Restart the service now? The web is unavailable for a few seconds."))) return;
      busy(b, true, T("Restarting…"));
      try { await req("POST", "/api/admin/restart"); toast(T("Restarting… the page reloads in 20 s.")); setTimeout(() => location.reload(), 20000); }
      catch (e) { toast(TS(e.message), true); busy(b, false); }
    };
    return h("div", { class: "alert alert--warn alert--action" }, icon("refresh", 16),
      h("div", null, T`Saved, applies after a restart: ${(d.pending_restart || []).join(", ")}. Ports also need install.sh to open the firewall.`), b);
  }

  /* ---------------------------------------------------------------- settings */
  function buildSettings() {
    E.setNotes = h("div");
    E.setBox = h("div", null, T("Loading…"));
    E.setSave = UI.btn(T("Save changes"), { kind: "primary", type: "submit", disabled: true });
    E.setUndo = UI.btn(T("Discard"), { kind: "ghost", disabled: true, onclick: () => { CFG.dirty = false; renderSettings(CFG.data); } });
    E.dirty = h("span", { class: "note" });
    E.setFind = h("input", { type: "search", placeholder: T("Find a setting…"), "aria-label": T("Find a setting") });
    E.setFind.oninput = filterSettings;
    E.setNone = UI.note(T("No setting matches."));
    const form = h("form", { class: "stack" }, E.setNone, E.setBox, E.setBar = h("div", { class: "savebar" }, E.dirty, h("span", { class: "spacer" }), E.setUndo, E.setSave));
    form.onsubmit = e => {
      e.preventDefault();
      const ch = {};
      for (const [k, el] of Object.entries(CFG.inputs)) {
        const r = CFG.data.settings.find(x => x.key === k);
        const v = el.type === "checkbox" ? el.checked : el.type === "number" ? (el.value === "" ? null : Number(el.value)) : el.value.trim();
        if (v !== null && v !== r.value) ch[k] = v;
      }
      if (Object.keys(ch).length) saveChanges(ch, E.setSave);
    };
    // a field with a bad value hidden by the filter could not be shown by the browser: show everything again
    form.addEventListener("invalid", () => { if (E.setFind.value) { E.setFind.value = ""; filterSettings(); } }, true);
    E.autoLog = h("div");
    E.pw = { cur: h("input", { type: "password", autocomplete: "current-password", placeholder: T("Current password"), "aria-label": T("Current password") }),
             nw: h("input", { type: "password", autocomplete: "new-password", placeholder: T("New password (10+ characters)"), "aria-label": T("New password"), minlength: "10" }),
             rep: h("input", { type: "password", autocomplete: "new-password", placeholder: T("Repeat it"), "aria-label": T("Repeat the new password") }) };
    const pwBtn = UI.btn(T("Change password"), { kind: "ghost", type: "submit" });
    const pwForm = h("form", { class: "inline-form" }, E.pw.cur, E.pw.nw, E.pw.rep, pwBtn);
    pwForm.onsubmit = async e => {
      e.preventDefault();
      if (E.pw.nw.value !== E.pw.rep.value) { toast(T("The new passwords do not match"), true); return; }
      busy(pwBtn, true, "…");
      try { await req("POST", "/api/admin/password", { current: E.pw.cur.value, new: E.pw.nw.value }); toast(T("Password changed: other sessions were signed out.")); pwForm.reset(); loadConfig(); loadStatus(); }
      catch (err) { toast(TS(err.message), true); } finally { busy(pwBtn, false); }
    };
    E.pwNote = h("span", { class: "note" });
    return [
      card({ title: T("Settings"), tools: E.setFind },
        UI.help(null, T("Every install.sh option is here. Saved values go to data/settings.json and win over the options of the systemd unit: "),
          T("the service applies them when it starts and install.sh uses them as its defaults (and writes its final answers back). "),
          h("b", null, T("live")), T(" = applied at once · "), h("b", null, T("restart")), T(" = after restarting the service · "),
          h("b", null, T("installer")), T(" = the next time install.sh runs. \"reset\" goes back to the unit's value.")),
        E.setNotes, form),
      card({ title: T("Auto-tune log") }, E.autoLog),
      card({ title: T("Admin password"), tools: E.pwNote }, pwForm)];
  }
  /* shows only the settings whose name, key, help or section has every word written in "Find a setting" */
  function filterSettings() {
    const words = E.setFind.value.toLowerCase().split(/\s+/).filter(Boolean);
    let any = false;
    for (const g of E.setBox.querySelectorAll(".setgroup")) {
      const title = g.querySelector("legend").textContent.toLowerCase(), rows = [...g.querySelectorAll(".setting")];
      const has = el => { const t = title + " " + el.textContent.toLowerCase(); return words.every(w => t.includes(w)); };
      rows.forEach(el => el.hidden = !has(el));
      g.hidden = rows.length ? rows.every(el => el.hidden) : !has(g);
      any = any || !g.hidden;
    }
    E.setNone.hidden = any;
  }

  function renderSettings(d) {
    E.setNotes.replaceChildren(...(d.pending_restart || []).length ? [restartBanner(d)] : []);
    const sugg = {}; (d.suggestions || []).forEach(x => { if (x.key) sugg[x.key] = x; });
    CFG.inputs = {};
    const valueOf = el => el.type === "checkbox" ? el.checked : el.type === "number" ? Number(el.value) : el.value.trim();
    const mark = () => {
      const n = Object.entries(CFG.inputs).filter(([k, el]) => valueOf(el) !== d.settings.find(x => x.key === k).value).length;
      CFG.dirty = n > 0; E.setBar.classList.toggle("is-dirty", CFG.dirty); E.setSave.disabled = E.setUndo.disabled = !n;
      E.dirty.textContent = n ? T`${n} unsaved change${n > 1 ? "s" : ""}` : "";
    };
    const input = r => {
      let el;
      if (r.type === "list") return h("button", { type: "button", class: "linkish", onclick: () => showSub("trackers") }, T`${(r.value || []).length} in use · edit in Trackers`);
      if (r.type === "bool") el = h("input", { type: "checkbox", "aria-label": TS(r.label), checked: !!r.value });
      else if (r.choices) { el = h("select", { "aria-label": TS(r.label) }, ...r.choices.map(c => h("option", { value: c }, c))); el.value = r.value == null ? r.choices[0] : String(r.value); }
      else if (r.type === "str") el = h("input", { type: "text", value: r.value == null ? "" : String(r.value), "aria-label": TS(r.label), size: "14" });
      else el = h("input", { type: "number", value: r.value == null ? "" : String(r.value), min: String(r.min), max: String(r.max),
                             step: r.type === "float" ? (r.max > 1 ? "0.5" : "0.01") : "1", "aria-label": TS(r.label) });
      el.oninput = el.onchange = mark;
      CFG.inputs[r.key] = el;
      return r.type === "bool" ? h("label", { class: "toggle toggle--bare" }, el, h("span", { class: "toggle__track", "aria-hidden": "true" })) : el;
    };
    const row = r => {
      const [tone, tip] = APPLY[r.apply] || ["", ""];
      const sg = sugg[r.key];
      const use = sg ? h("button", { type: "button", class: "linkish", title: TS(sg.reason) }, T("use suggested ") + fmtVal(sg.value)) : null;
      if (use) use.onclick = () => { const el = CFG.inputs[r.key]; if (el.type === "checkbox") el.checked = !!sg.value; else el.value = String(sg.value); mark(); };
      const reset = r.source === "panel" ? h("button", { type: "button", class: "linkish", title: T("Forget the panel value: back to the unit's") }, T("reset")) : null;
      if (reset) reset.onclick = async () => { try { renderConfig(await req("POST", "/api/admin/config/reset", { keys: [r.key] })); toast(T`${TS(r.label)}: back to the unit's value`); } catch (e) { toast(TS(e.message), true); } };
      return h("div", { class: "setting" },
        h("span", { class: "setting__label" }, TS(r.label)), h("div", { class: "setting__control" }, input(r)),
        r.help ? h("span", { class: "setting__help" }, TS(r.help)) : null,
        h("div", { class: "setting__meta" },
          UI.tag(T(r.apply), tone, tip), r.pending ? UI.tag(T("pending"), "warn", T("saved; the service still runs with ") + fmtVal(r.running)) : null,
          h("span", { class: "setting__src setting__src--" + r.source }, SOURCES[r.source] || r.source, r.source === "panel" && r.unit_value != null ? T` (unit ${fmtVal(r.unit_value)})` : ""),
          reset, use, h("span", { class: "setting__key mono" }, r.key + (r.env ? " · " + r.env : ""))));
    };
    const groups = d.groups.map(g => h("fieldset", { class: "setgroup" }, h("legend", null, TS(g)), d.settings.filter(r => r.group === g).map(row)));
    const info = d.info || {};
    groups.push(h("fieldset", { class: "setgroup" }, h("legend", null, T("Installer only (run install.sh to change)")),
      h("dl", { class: "facts" }, [[T("Install directory"), info.install_dir], [T("Data directory"), info.data_dir], [T("Service user"), info.service_user], [T("Version"), info.version],
        [T("Firewall"), T("asked by install.sh")]].map(([l, v]) => [h("dt", null, l), h("dd", { class: "mono" }, v || "—")]))));
    E.setBox.replaceChildren(h("div", { class: "setgrid" }, groups));
    filterSettings();
    mark();
    const log = d.autotune_log || [];
    E.autoLog.replaceChildren(log.length ? UI.table([T("When"), T("Setting"), T("From"), T("To"), T("Why")],
      log.map(e => h("tr", { class: e.undo ? "is-muted" : "" }, h("td", null, fmtRel(e.at)), h("td", { class: "mono" }, e.key),
        h("td", null, fmtVal(e.from)), h("td", null, fmtVal(e.to)), h("td", null, (e.undo ? T("undone: ") : "") + TS(e.reason)))), "tbl--left tbl--stack")
      : UI.note(T("Auto-tune has not changed anything yet (it is off by default: \"Auto-tune\" in Automation).")));
    E.pwNote.textContent = d.panel_password ? T("set from this panel") : T("from the service options (TS_ADMIN_PASSWORD)");
  }
  function renderConfig(d) { CFG.data = d; renderOverview(d); if (!CFG.dirty) renderSettings(d); }
  async function loadConfig() {
    loadDisk();
    try { renderConfig(await req("GET", "/api/admin/config")); }
    catch (e) { if (e.status !== 401) E.ovSugg.replaceChildren(errBox(e)); }
  }
  async function saveChanges(ch, btn) {
    if (btn) busy(btn, true, T("Saving…"));
    try {
      const r = await req("POST", "/api/admin/config", { changes: ch });
      CFG.dirty = false;
      renderConfig(r);
      const parts = [];
      if (r.applied.length) parts.push(T("applied now: ") + r.applied.join(", "));
      if (r.restart.length) parts.push(T("after a restart: ") + r.restart.join(", "));
      if (r.installer.length) parts.push(T("by install.sh: ") + r.installer.join(", "));
      toast(T("Saved · ") + parts.join(" · "));
    } catch (e) { toast(TS(e.message), true); }
    finally { if (btn) busy(btn, false); }
  }

  /* ---------------------------------------------------------------- AI moderation */
  const AI = { cfg: null, cats: [], state: "hidden", cat: "", min: 0, max: 100, q: "", sort: "score", page: 1, sel: new Set(), seq: 0 };
  const AI_STATES = [["hidden", T("Hidden by the AI")], ["allowed", T("Shown again by you")], ["manual", T("Hidden by you")], ["visible", T("Analysed, visible")], ["all", T("Everything analysed")]];
  const STATE_TAG = { hidden: ["warn", T("hidden by AI")], allowed: ["ok", T("shown (your decision)")], manual: ["warn", T("hidden by you")], visible: ["ok", T("visible")] };
  const catLabel = k => TS((AI.cats.find(c => c.key === k) || { label: k }).label);
  const scoreTag = s => UI.tag(s + " %", s >= 85 ? "bad" : s >= 50 ? "warn" : "ok", T("Confidence that it is NSFW / harmful"));

  function buildAI() {
    const f = E.ai = {};
    f.status = h("div", { class: "toolbar" }, T("Loading…"));
    f.warn = h("div", { class: "stack", hidden: true });
    f.enabled = UI.toggle([h("b", null, T("AI moderation on")), T(" — analyses new torrents and hides those above the threshold. Off: nothing stays hidden by the AI (scores are kept).")], false, null, "toggle--block");
    f.endpoint = h("input", { type: "url", placeholder: "http://127.0.0.1:8091", "aria-label": T("Model endpoint") });
    f.profile = UI.select([["qwen3guard", T("Qwen3Guard-Gen (recommended)")], ["llamaguard3", T("Llama Guard 3")], ["chat", T("Any chat model (JSON answer)")]], null, null, T("Model type"));
    f.model = h("input", { type: "text", placeholder: T("Ollama: e.g. llama-guard3:1b · llama-server: empty"), "aria-label": T("Model name") });
    f.api = UI.select([["auto", T("Auto-detect")], ["ollama", T("Ollama (native API, with probabilities)")], ["openai", T("OpenAI-compatible (llama.cpp, vLLM…)")]], null, null, T("Server API"));
    f.key = h("input", { type: "password", placeholder: T("(none)"), autocomplete: "off", "aria-label": T("API key") });
    f.thr = h("input", { type: "range", min: "50", max: "100", step: "1", "aria-label": T("Threshold") });
    f.thrNum = h("b", { class: "accent-text" });
    f.thr.oninput = () => f.thrNum.textContent = f.thr.value + " %";
    f.catsBox = h("div", { class: "toolbar" });
    f.files = h("input", { type: "number", min: "0", max: "20", "aria-label": T("File names sent") });
    f.rate = h("input", { type: "number", min: "0.05", max: "50", step: "0.05", "aria-label": T("Requests per second") });
    f.cw = h("input", { type: "number", min: "0", max: "1", step: "0.05", "aria-label": T("Weight of controversial") });
    f.timeout = h("input", { type: "number", min: "10", max: "3600", step: "10", "aria-label": T("Timeout per request") });
    f.backlog = UI.toggle(T("Also analyse what was indexed before (newest first)"), false);
    f.save = UI.btn(T("Save"), { kind: "primary", type: "submit" });
    const form = h("form", { class: "form-grid form-grid--wide" },
      h("div", { class: "field field--wide" }, f.enabled),
      UI.field(T("Model endpoint"), f.endpoint, T("OpenAI-compatible server (llama.cpp llama-server, Ollama, LAN machine or hosted API)")),
      UI.field(T("Model type"), f.profile), UI.field(T("Model name"), f.model), UI.field(T("API key"), f.key),
      UI.field(T("Server API"), f.api, T("Ollama gives probabilities only through its own API (version 0.12 or newer)")),
      h("div", { class: "field field--wide" }, h("span", { class: "field__label" }, T("Hide from "), f.thrNum, T(" confidence")), f.thr,
        h("span", { class: "field__hint" }, T("Lower = hides more (more false positives). The change applies at once to everything already analysed."))),
      h("div", { class: "field field--wide" }, h("span", { class: "field__label" }, T("Act on these categories")), f.catsBox,
        h("span", { class: "field__hint" }, T("Only these are asked to the model. Qwen3Guard has no separate “minors” category (it comes as sexual / illegal); Llama Guard 3 does. Changing them only affects new analyses: use “Re-analyse everything”."))),
      UI.field(T("File names sent"), f.files, T("besides the name (0 = name only)")),
      UI.field(T("Max requests / s"), f.rate, T("limits the CPU of the model server")),
      UI.field(T("“Controversial” counts as"), f.cw, T("0-1 of an “unsafe” answer")),
      UI.field(T("Timeout per request (s)"), f.timeout, T("how long to wait for one answer before retrying (slow model: 600)")),
      h("div", { class: "field field--wide" }, f.backlog),
      h("div", { class: "field--wide toolbar toolbar--end" }, f.save));
    form.onsubmit = e => { e.preventDefault(); saveAI(); };

    f.testIn = h("input", { type: "text", placeholder: T("A torrent name, or an infohash of an indexed torrent…"), "aria-label": T("Text to test") });
    f.testBtn = UI.btn(T("Test now"), { kind: "ghost", type: "submit" });
    f.testOut = h("div", { class: "subpanel", hidden: true });
    const tform = h("form", { class: "inline-form" }, f.testIn, f.testBtn);
    tform.onsubmit = e => { e.preventDefault(); testAI(); };

    f.hist = h("div", { class: "histo" });
    f.reBtn = UI.btn(T("Re-analyse everything"), { kind: "ghost", sm: true });
    f.reBtn.onclick = async () => {
      if (!confirm(T("Forget every AI score and analyse everything again?\nYour show/hide decisions are kept. With many torrents this takes hours of model CPU."))) return;
      busy(f.reBtn, true, "…");
      try { await req("POST", "/api/admin/ai/reanalyse-all"); toast(T("Everything will be analysed again (newest first).")); loadAI(); }
      catch (e) { toast(TS(e.message), true); } finally { busy(f.reBtn, false); }
    };
    f.state = UI.select(AI_STATES, AI.state, v => { AI.state = v; AI.page = 1; loadAIList(); }, T("State"));
    f.cat = h("select", { "aria-label": T("Category") }); f.cat.onchange = () => { AI.cat = f.cat.value; AI.page = 1; loadAIList(); };
    f.min = h("input", { type: "number", min: "0", max: "100", value: "0", class: "input--xs", "aria-label": T("Minimum confidence") });
    f.max = h("input", { type: "number", min: "0", max: "100", value: "100", class: "input--xs", "aria-label": T("Maximum confidence") });
    const rng = () => { AI.min = +f.min.value || 0; AI.max = f.max.value === "" ? 100 : +f.max.value; AI.page = 1; loadAIList(); };
    f.min.onchange = rng; f.max.onchange = rng;
    f.q = h("input", { type: "search", placeholder: T("Filter by name or infohash…"), "aria-label": T("Filter") });
    let qT; f.q.oninput = () => { clearTimeout(qT); qT = setTimeout(() => { AI.q = f.q.value.trim(); AI.page = 1; loadAIList(); }, 350); };
    const sort = UI.select([["score", T("Highest confidence")], ["seeders", T("Most seeders")], ["date", T("Recently indexed")], ["size", T("Size")], ["name", T("Name")]],
      AI.sort, v => { AI.sort = v; AI.page = 1; loadAIList(); }, T("Order"));
    f.sum = h("p", { class: "note" });
    f.all = h("input", { type: "checkbox", "aria-label": T("Select the whole page") });
    f.all.onchange = () => { f.list.querySelectorAll("input.ai-pick").forEach(i => { i.checked = f.all.checked; i.onchange(); }); };
    const bulk = (action, label, kind) => UI.btn(label, { kind: kind || "ghost", sm: true, onclick: () => aiAction([...AI.sel], action) });
    f.bulk = h("div", { class: "bulkbar" }, h("label", { class: "check" }, f.all, h("span", null, T("Whole page"))),
      f.selN = h("span", { class: "note" }, ""), h("span", { class: "spacer" }),
      bulk("allow", T("Show again"), "primary"), bulk("hide", T("Hide")), bulk("reset", T("Back to AI verdict")), bulk("reanalyse", T("Re-analyse")));
    f.list = h("div", { class: "cards" });
    f.pager = h("nav", { class: "pager" });

    return [card({ title: T("AI moderation"), sub: T("NSFW / harmful content") },
      UI.help(null, T("A safety model reads the name and first file names of each torrent and gives a confidence that it is NSFW or harmful. "),
        T("Above the threshold the torrent is "), h("b", null, T("hidden")), T(" like with a rule: not deleted, you can show it again at any time. "),
        T("The model runs in its own server (llama.cpp), so this service uses no extra RAM.")),
      f.warn, f.status, form),
    column(card({ title: T("Try it") }, tform, f.testOut),
      card({ title: T("Analysed torrents"), id: "adm-ai", tools: f.reBtn }, f.hist,
      h("div", { class: "toolbar" }, f.state, f.cat, h("span", { class: "note" }, T("confidence")), f.min, h("span", { class: "note" }, "–"), f.max, f.q, sort),
      f.sum, f.bulk, f.list, f.pager))];
  }
  function aiForm() {
    const f = E.ai;
    return { enabled: f.enabled.input.checked, endpoint: f.endpoint.value.trim(), profile: f.profile.value, model: f.model.value.trim(),
             api_key: f.key.value, api: f.api.value, threshold: +f.thr.value, files: +f.files.value, max_rate: +f.rate.value,
             controversial_weight: +f.cw.value, timeout: +f.timeout.value, backlog: f.backlog.input.checked,
             act_on: [...f.catsBox.querySelectorAll("input:checked")].map(i => i.value) };
  }
  function fillAIForm(c) {
    const f = E.ai;
    f.enabled.input.checked = c.enabled; f.endpoint.value = c.endpoint; f.profile.value = c.profile; f.model.value = c.model;
    f.key.value = c.api_key; f.api.value = c.api || "auto"; f.thr.value = c.threshold; f.thrNum.textContent = c.threshold + " %"; f.files.value = c.files;
    f.rate.value = c.max_rate; f.cw.value = c.controversial_weight; f.timeout.value = c.timeout; f.backlog.input.checked = c.backlog;
    f.catsBox.replaceChildren(...AI.cats.map(k => h("label", { class: "check" }, h("input", { type: "checkbox", value: k.key, checked: c.act_on.includes(k.key) }), h("span", null, TS(k.label)))));
    f.cat.replaceChildren(h("option", { value: "" }, T("All categories")), ...AI.cats.map(k => h("option", { value: k.key }, TS(k.label))));
    f.cat.value = AI.cat;
  }
  async function loadAI(refillForm) {
    if (!E.ai) return;
    let s;
    try { s = await req("GET", "/api/admin/ai"); }
    catch (e) { E.ai.status.replaceChildren(e.status === 404 ? T("Not available in this mode.") : errBox(e)); return; }
    AI.cats = s.categories;
    if (refillForm || !AI.cfg) fillAIForm(s.config);
    AI.cfg = s.config;
    const f = E.ai;
    const st = { off: ["", T("off")], idle: ["ok", T("up to date")], working: ["ok", T("analysing")] }[s.state] || ["", s.state];
    const err = s.last_error && s.last_error_at > (s.last_ok_at || 0) && s.last_error_at >= (s.saved_at || 0) && s.error_endpoint === s.config.endpoint;
    f.status.replaceChildren(UI.tag(err ? T("error") : st[1], err ? "bad" : st[0]),
      h("span", { class: "note" }, T`${fmtNum(s.analysed)} analysed · ${fmtNum(s.pending)} pending · `, h("b", null, fmtNum(s.hidden)), T(" hidden by the AI · "),
        T`${fmtNum(s.allowed)} shown again by you · ${fmtNum(s.manual)} hidden by you` + (s.avg_ms ? T` · ${Math.round(s.avg_ms)} ms per torrent` : "") + (s.errors ? T` · ${fmtNum(s.errors)} errors` : "")));
    const warns = [];
    if (err) warns.push(TS(s.last_error) + " (" + fmtRel(s.last_error_at) + ")" + (s.backoff_until > Date.now() / 1000 ? T` — retrying in ${Math.ceil(s.backoff_until - Date.now() / 1000)} s` : ""));
    if (s.logprobs === false && s.config.profile !== "chat") warns.push(s.api === "ollama"
      ? T("Ollama did not return probabilities (logprobs): it needs Ollama 0.12 or newer, and a proxy in between must forward the logprobs / top_logprobs fields of /api/generate and its answer. Meanwhile the confidence is only 0 %, the “controversial” weight or 100 %.")
      : T("The model server does not return probabilities (logprobs): the confidence is only 0 %, the “controversial” weight or 100 %. llama.cpp's llama-server returns them; for Ollama choose “Server API: Ollama” (a proxy in between must forward /api/generate)."));
    f.warn.hidden = !warns.length; f.warn.replaceChildren(...warns.map(w => UI.alert("warn", w)));
    const hist = s.histogram || [], max = Math.max(1, ...hist);
    f.hist.replaceChildren(h("span", { class: "note" }, T("Confidence of what was analysed")),
      h("span", { class: "histo__bars" }, hist.map((n, i) => h("button", { type: "button", class: "histo__bar" + (i >= 9 ? " is-hot" : ""), title: `${i * 10}–${i * 10 + 9 + (i === 9 ? 1 : 0)} %: ${fmtNum(n)}`,
        onclick: () => { f.min.value = i * 10; f.max.value = i === 9 ? 100 : i * 10 + 9; f.state.value = AI.state = "all"; f.min.onchange(); } },
        h("i", { style: `height:${Math.max(2, Math.round(28 * n / max))}px` })))));
  }
  async function saveAI() {
    const f = E.ai;
    busy(f.save, true, T("Saving…"));
    try { const r = await req("POST", "/api/admin/ai/config", aiForm()); fillAIForm(r.config); AI.cfg = r.config; toast(T("AI settings saved.")); loadAI(); loadAIList(); loadStatus(); }
    catch (e) { toast(TS(e.message), true); } finally { busy(f.save, false); }
  }
  async function testAI() {
    const f = E.ai, v = f.testIn.value.trim();
    if (!v) { f.testIn.focus(); return; }
    busy(f.testBtn, true, T`Asking the model… (up to ${f.timeout.value} s)`);
    const body = /^[0-9a-fA-F]{40}$/.test(v) ? { ih: v } : { text: v };
    try {
      const r = await req("POST", "/api/admin/ai/test", { ...body, config: aiForm() });
      f.testOut.hidden = false;
      f.testOut.replaceChildren(
        h("div", { class: "toolbar" }, scoreTag(r.score), r.would_hide ? UI.tag(T("would be hidden"), "warn") : UI.tag(T("would stay visible"), "ok"),
          ...r.cats.map(c => UI.tag(catLabel(c))),
          h("span", { class: "note" }, T`${r.ms} ms · ${r.api === "ollama" ? T("Ollama API") : r.api === "openai" ? T("OpenAI-compatible API") : ""}` + (r.logprobs ? T(" · with probabilities") : T(" · NO probabilities (logprobs)")))),
        h("p", { class: "mono note" }, T("Model answer: ") + r.raw),
        h("details", { class: "disclosure" }, h("summary", null, T("Text sent")), h("pre", { class: "prose-box mono" }, r.text)));
    } catch (e) { f.testOut.hidden = false; f.testOut.replaceChildren(errBox(e)); }
    finally { busy(f.testBtn, false); }
  }
  async function loadAIList() {
    if (!E.ai) return;
    const f = E.ai, my = ++AI.seq;
    const p = new URLSearchParams({ state: AI.state, min: AI.min, max: AI.max, sort: AI.sort, page: AI.page, per_page: 20 });
    if (AI.cat) p.set("cat", AI.cat);
    if (AI.q) p.set("q", AI.q);
    let d;
    try { d = await req("GET", "/api/admin/ai/items?" + p); } catch (e) { if (e.status !== 404) f.list.replaceChildren(errBox(e)); return; }
    if (my !== AI.seq) return;
    AI.sel.clear(); f.all.checked = false; f.selN.textContent = "";
    f.sum.textContent = plural(d.total, "torrent") + (d.truncated ? T(" (name filter applied to the 200,000 highest scores)") : "");
    f.bulk.hidden = !d.results.length;
    f.list.replaceChildren(...(d.results.length ? d.results.map(aiCard) : [UI.empty(AI.cfg && !AI.cfg.enabled && AI.state === "hidden" ? T("AI moderation is off") : T("Nothing with these filters"),
      AI.cfg && !AI.cfg.enabled && AI.state === "hidden" ? T("Nothing is hidden by it.") : null)]));
    UI.pager(f.pager, d.page, d.pages, pg => { AI.page = pg; loadAIList(); $("#adm-ai").scrollIntoView({ block: "start" }); });
  }
  function aiCard(t) {
    const pick = h("input", { type: "checkbox", class: "ai-pick", "aria-label": T("Select") });
    pick.onchange = () => { pick.checked ? AI.sel.add(t.ih) : AI.sel.delete(t.ih); E.ai.selN.textContent = AI.sel.size ? T`${AI.sel.size} selected` : ""; };
    const act = (action, label, kind) => UI.btn(label, { kind: kind || "ghost", sm: true, onclick: () => aiAction([t.ih], action) });
    const tag = STATE_TAG[t.state] || ["", t.state];
    const copy = UI.btn(T("Copy infohash"), { kind: "quiet", sm: true, onclick: () => copyText(t.ih, copy) });
    return h("article", { class: "item" },
      h("div", { class: "item__head" }, pick, h("a", { class: "tlink", href: "/torrent/" + t.ih, target: "_blank", rel: "noopener", title: T("Torrent page (hidden ones: visible only to you)") }, t.name)),
      h("div", { class: "item__meta" },
        t.analysed ? scoreTag(t.score) : UI.tag(T("not analysed")), UI.tag(tag[1], tag[0]), ...t.cats.map(c => UI.tag(catLabel(c))),
        t.error ? UI.tag(T("model error"), "warn", T("The model gave an unexpected answer for this one")) : null,
        UI.seedsInline(t), h("span", null, T("Size "), h("b", null, fmtBytes(t.size))), UI.tag(TS(t.category)),
        h("span", { title: fmtDateTime(t.indexed_at) }, T("Indexed "), fmtRel(t.indexed_at))),
      h("div", { class: "item__actions" },
        t.state === "allowed" ? act("reset", T("Back to AI verdict")) : act("allow", T("Show again"), t.state === "hidden" || t.state === "manual" ? "primary" : ""),
        t.state === "manual" ? act("reset", T("Back to AI verdict")) : t.state !== "hidden" ? act("hide", T("Hide")) : null,
        act("reanalyse", T("Re-analyse")), copy));
  }
  async function aiAction(ihs, action) {
    if (!ihs.length) { toast(T("Select some torrents first."), true); return; }
    try {
      const r = await req("POST", "/api/admin/ai/items", { ihs, action });
      toast({ allow: T("Shown again"), hide: T("Hidden"), reset: T("Back to the AI's verdict"), reanalyse: T("Will be analysed again") }[action] + `: ${plural(r.changed, "torrent")}.`);
      loadAI(); loadAIList(); loadStatus();
    } catch (e) { toast(TS(e.message), true); }
  }

  /* ---------------------------------------------------------------- rules: selects shared by Hidden and Peers */
  function setRule(id) { A.rule = id; A.hpage = 1; E.ruleSel1.value = id; E.ruleSel2.value = id; loadHidden(); loadPeers(); }
  function fillRuleSelects() {
    for (const s of [E.ruleSel1, E.ruleSel2]) {
      s.replaceChildren(h("option", { value: "" }, T("All rules")), ...A.rules.map(r => h("option", { value: r.id }, `${r.term} (${fmtNum(r.count)})${r.enabled ? "" : T(" — paused")}`)));
      s.value = A.byId[A.rule] ? A.rule : "";
    }
    if (!A.byId[A.rule]) A.rule = "";
  }

  /* ---------------------------------------------------------------- status + trackers */
  async function loadStatus() {
    try {
      const s = await req("GET", "/api/admin/status");
      const p = s.peers || {};
      E.pwdWarn.hidden = !s.default_password;
      E.status.textContent = T`${fmtNum(s.hidden)} of ${fmtNum(s.torrents)} torrents hidden · ` +
        (p.enabled ? T`${fmtNum(p.entries)} peers stored (${fmtNum(p.ips)} distinct IPs in ${fmtNum(p.torrents)} torrents, retention ${p.ttl_days} d)` : T("peer logging DISABLED (--no-peers)")) +
        (s.forced_pending ? T` · ${fmtNum(s.forced_pending)} requested probes queued` : "") +
        (s.rules_pass.pending ? T` · hide rules: ${passText(s.rules_pass)}` : "");
    } catch {}
  }
  /* ---------------------------------------------------------------- trackers (setting "trackers", edited here) */
  const TRK = { data: null, draft: [], dirty: false, tests: {}, deleted: new Set() };   // deleted: rows hidden until reload
  function buildTrackers() {
    E.trNotes = h("div", { class: "stack" });
    E.trBox = h("div", { class: "note" }, T("Loading…"));
    E.trUrl = h("input", { type: "url", placeholder: "udp://tracker.example:1337/announce", "aria-label": T("Tracker URL to add"), size: "40", maxlength: "200" });
    const addForm = h("form", { class: "inline-form" }, E.trUrl, UI.btn(T("Add"), { kind: "ghost", type: "submit", icon: "plus" }));
    addForm.onsubmit = e => {
      e.preventDefault();
      const u = E.trUrl.value.trim();
      if (!/^(udp|https?):\/\/[^\s/]+/i.test(u)) { toast(T("A tracker URL starts with udp://, http:// or https://"), true); return; }
      if (TRK.draft.includes(u)) { toast(T("Already in the list"), true); return; }
      if (TRK.data && TRK.draft.length >= TRK.data.max) { toast(T`At most ${TRK.data.max} trackers`, true); return; }
      TRK.draft.push(u); TRK.deleted.delete(u); E.trUrl.value = ""; trMark(); renderTrackers();
    };
    E.trSilent = UI.btn(T("Remove the silent ones"), { kind: "ghost", sm: true, title: T("Takes out of the list the trackers in use that gave no answer in the last 24 h"), onclick: () => {
      const silent = (TRK.data.rows || []).filter(r => r.silent && TRK.draft.includes(r.url)).map(r => r.url);
      if (!silent.length) { toast(T("Every tracker in use answered in the last 24 h (or was added less than a day ago)")); return; }
      if (TRK.draft.length - silent.length < 1) { toast(T("None of them answers: keep at least one (or set Batch scrape packets / s to 0)"), true); return; }
      if (!confirm(T`Take ${silent.length} tracker(s) out of the list?\n\n${silent.join("\n")}\n\nNothing is saved until you click Save.`)) return;
      TRK.draft = TRK.draft.filter(u => !silent.includes(u)); trMark(); renderTrackers();
    } });
    E.trSave = UI.btn(T("Save list"), { kind: "primary", disabled: true, onclick: async () => {
      busy(E.trSave, true, T("Saving…"));
      try { await req("POST", "/api/admin/config", { changes: { trackers: TRK.draft } }); TRK.dirty = false; toast(T("Trackers saved · applied now")); await loadTrackers(); }
      catch (e) { toast(TS(e.message), true); } finally { busy(E.trSave, false); trMark(); }
    } });
    E.trUndo = UI.btn(T("Discard"), { kind: "ghost", disabled: true, onclick: () => { TRK.draft = [...TRK.data.in_use]; TRK.deleted.clear(); trMark(); renderTrackers(); } });
    E.trReset = UI.btn(T("Back to the unit's list"), { kind: "quiet", sm: true, title: T("Forget the list saved here: --tracker, data/trackers.txt or the built-in list"), onclick: async () => {
      if (!confirm(T("Forget the list saved in the panel and go back to the unit's (--tracker, data/trackers.txt or the built-in list)?"))) return;
      try { await req("POST", "/api/admin/config/reset", { keys: ["trackers"] }); TRK.dirty = false; toast(T("Trackers: back to the unit's list")); await loadTrackers(); }
      catch (e) { toast(TS(e.message), true); }
    } });
    E.trDirty = h("span", { class: "note" });
    return [card({ title: T("Trackers"), id: "adm-trackers", tools: E.trSilent },
      UI.help(null, T("Health scans ask the DHT (BEP 33 estimate and the peers it gives). Trackers are used by the batch scrape "),
        T("(70 torrents per UDP packet) and in magnet links, and by every scan only with "), h("b", null, T("Ask trackers in every scan")), T(" (Settings → Health scans). "),
        T("A tracker that fails rests 10 min, then 1 h, then 6 h, so the silent ones cost almost nothing; one answer brings it back. "),
        h("b", null, T("Answering")), T(" = an answer in the last 24 h. "), h("b", null, T("Test")), T(" asks it about one indexed torrent now. "),
        h("b", null, T("Delete")), T(" takes a tracker out of the list and out of this table (it comes back only if you add it again). "),
        T("A tracker that refuses big scrapes (\u201cExceeded maximum number of torrents\u201d) is sent smaller packets: "), h("b", null, T("Per packet")), ". ",
        T("Changes apply at once when saved; nothing changes until you click Save.")),
      E.trNotes, addForm, E.trBox,
      E.trBar = h("div", { class: "savebar" }, E.trDirty, E.trReset, h("span", { class: "spacer" }), E.trUndo, E.trSave))];
  }
  function trMark() {
    const cur = TRK.data ? TRK.data.in_use : [];
    TRK.dirty = TRK.draft.join("\n") !== cur.join("\n");
    E.trBar.classList.toggle("is-dirty", TRK.dirty);
    E.trSave.disabled = E.trUndo.disabled = !TRK.dirty;
    E.trDirty.textContent = TRK.dirty ? T`${TRK.draft.length} trackers in the list · unsaved changes` : "";
  }
  async function loadTrackers() {
    try {
      TRK.data = await req("GET", "/api/admin/trackers");
      if (!TRK.dirty) TRK.draft = [...TRK.data.in_use];
      trMark(); renderTrackers();
    } catch (e) { if (e.status !== 401) E.trBox.replaceChildren(errBox(e)); }
  }
  async function testTracker(url, btn) {
    busy(btn, true, "…");
    try { TRK.tests[url] = await req("POST", "/api/admin/trackers/test", { url }); }
    catch (e) { TRK.tests[url] = { ok: false, error: e.message }; }
    finally { busy(btn, false); renderTrackers(); }
  }
  function renderTrackers() {
    const d = TRK.data;
    if (!d) return;
    E.trReset.hidden = d.source !== "panel";
    E.trNotes.replaceChildren(...[
      d.source === "panel" ? UI.note(T`List saved in this panel (${d.in_use.length} trackers).`) : UI.note(T`List of the service options (--tracker, data/trackers.txt or the built-in list): ${d.in_use.length} trackers. Saving here makes a panel list.`),
      !d.batch_on ? UI.alert("warn", T("The batch scrape is off (Batch scrape packets / s = 0, or --no-trackers): trackers are only used in magnet links"), d.probe_trackers ? T(" and in every scan.") : ".") : null,
      d.batch_on && !d.batch_answering && (d.rows || []).some(r => r.batch && (r.batch.ok + r.batch.err) > 0)
        ? UI.alert("bad", T("No tracker answered the batch scrape in the last 24 h: check that the server can get out over UDP (firewall/router).")) : null,
    ].filter(Boolean));
    const byUrl = Object.fromEntries((d.rows || []).map(r => [r.url, r]));
    const urls = [...TRK.draft, ...(d.rows || []).map(r => r.url).filter(u => !TRK.draft.includes(u) && !TRK.deleted.has(u))];
    if (!urls.length) { E.trBox.replaceChildren(UI.empty(T("No trackers"), T("Add one above."))); return; }
    const status = (r, inUse) => {
      if (!r) return UI.tag(T("new"), "accent", T("Not asked yet (saved lists are used within a minute)"));
      if (r.answering) return UI.tag(T("answering"), "ok", T("Answered ") + fmtRel(r.last_ok));
      if (r.batch && r.batch.resting) return UI.tag(T("resting"), "warn", T("Failed several times: resting until ") + new Date(r.batch.rest_until * 1000).toLocaleTimeString(locale()));
      if (r.silent) return UI.tag(T("silent"), "bad", T("No answer in the last 24 h"));
      return inUse ? UI.tag(T("waiting"), "", T("No answer yet")) : UI.tag(T("not in use"), "", T("Seen in .torrent files asked by scans"));
    };
    E.trBox.replaceChildren(UI.table([[T("In use"), T("Uncheck to take it out of the list (then Save)")], [T("Tracker"), null, "is-left"], T("Status"), T("Last answer"),
      [T("Batch OK / failed"), T("Batch scrape rounds that got an answer / did not")],
      [T("Per packet"), T("Torrents asked per batch scrape packet: 70, fewer for a tracker that refused big scrapes")],
      [T("Scans OK / failed"), T("Scrapes from health scans (only with Ask trackers in every scan)")],
      [T("Last error"), null, "is-left"], [T("Test"), T("One scrape now")], ["", T("Delete")]],
      urls.slice(0, 80).map(u => {
        const r = byUrl[u], inUse = TRK.draft.includes(u), b = (r && r.batch) || null, p = (r && r.probe) || null, t = TRK.tests[u];
        const tg = h("input", { type: "checkbox", checked: inUse, "aria-label": T("Use ") + u });
        tg.onchange = () => {
          if (tg.checked) { if (!TRK.draft.includes(u)) TRK.draft.push(u); }
          else TRK.draft = TRK.draft.filter(x => x !== u);
          trMark(); renderTrackers();
        };
        const test = UI.btn(T("Test"), { kind: "ghost", sm: true });
        test.onclick = () => testTracker(u, test);
        const del = UI.btn(T("Delete"), { kind: "danger", sm: true, title: T("Take it out of the list and out of this table (then Save)") });
        del.onclick = () => {
          if (inUse && TRK.draft.length <= 1) { toast(T("Keep at least one tracker (or set Batch scrape packets / s to 0)"), true); return; }
          TRK.draft = TRK.draft.filter(x => x !== u); TRK.deleted.add(u); trMark(); renderTrackers();
        };
        return h("tr", { class: inUse ? "" : "is-muted" },
          h("td", null, h("label", { class: "toggle toggle--bare" }, tg, h("span", { class: "toggle__track", "aria-hidden": "true" }))),
          h("td", { class: "is-left is-key mono" }, u),
          h("td", null, status(r, inUse)),
          h("td", null, r && r.last_ok ? fmtRel(r.last_ok) : "—"),
          h("td", null, b ? `${fmtNum(b.ok)} / ${fmtNum(b.err)}` : "—"),
          h("td", { class: b && b.batch != null && b.batch < 70 ? "is-bad" : null }, b && b.batch != null ? fmtNum(b.batch) : "—"),
          h("td", null, p ? `${fmtNum(p.scrape_ok)} / ${fmtNum(p.scrape_fail)}` : "—"),
          h("td", { class: "is-left is-bad", title: (r && TS(r.last_error)) || "" }, r && r.last_error ? TS(r.last_error).slice(0, 50) : "—"),
          h("td", { class: "is-left" }, test, t ? h("span", { class: "note " + (t.ok ? "is-ok" : "is-bad") },
            " " + (t.ok ? T`ok · ${fmtNum(t.ms)} ms · ${fmtNum(t.seeders)} seeders` : (TS(t.error) || T("failed")).slice(0, 60))) : null),
          h("td", null, del));
      }), "tbl--left tbl--stack-wide"));
  }

  /* ---------------------------------------------------------------- rules */
  const passText = p => T`${fmtNum(p.pending)} past torrents left to check, about ${p.eta_s < 90 ? Math.max(p.eta_s, 1) + " s" : p.eta_s < 5400 ? Math.round(p.eta_s / 60) + T(" min") : fmtDec(p.eta_s / 3600) + " h"}`;
  async function loadRules() {
    const r = await req("GET", "/api/admin/rules");
    A.rules = r.rules; A.byId = Object.fromEntries(r.rules.map(x => [x.id, x]));
    fillRuleSelects();
    if (!r.rules.length) { E.rulesBox.replaceChildren(UI.empty(T("No rules yet"), T("Search shows everything indexed."))); return; }
    const p = r.rules_pass;
    E.rulesBox.replaceChildren(...[p.pending ? UI.note(T`Checking in the background: ${passText(p)} (one rule at a time; Settings → Hide rules sets the pace). New torrents are already filtered.`) : null, UI.table([T("Term"), T("Where"), T("Match"), T("Hidden"), T("Created"), T("Status"), ""], r.rules.map(rule => {
      const toggle = UI.btn(rule.enabled ? T("Pause") : T("Enable"), { kind: "ghost", sm: true });
      toggle.onclick = async () => {
        busy(toggle, true, T("Applying…"));
        try { await req("PATCH", "/api/admin/rules/" + rule.id, { enabled: !rule.enabled }); await refreshAll(); }
        catch (e) { toast(TS(e.message), true); busy(toggle, false); }
      };
      const del = UI.btn(T("Delete"), { kind: "danger", sm: true });
      del.onclick = async () => {
        if (!confirm(T`Delete the rule “${rule.term}”?\nThe ${rule.count} torrents it hides will show up in search again (unless another rule covers them).`)) return;
        busy(del, true, "…");
        try { await req("DELETE", "/api/admin/rules/" + rule.id); if (A.rule === rule.id) A.rule = ""; await refreshAll(); }
        catch (e) { toast(TS(e.message), true); busy(del, false); }
      };
      const see = UI.btn(T("Show hidden"), { kind: "quiet", sm: true, onclick: () => { setRule(rule.id); showSub("hidden", true); } });
      return h("tr", { class: rule.enabled ? "" : "is-muted" },
        h("td", { class: "is-key" }, h("code", { class: "mono" }, rule.term)), h("td", null, lbl(SCOPES, rule.scope)), h("td", null, lbl(MODES, rule.mode)),
        h("td", null, h("b", null, fmtNum(rule.count)), rule.enabled || !rule.matches ? null : h("span", { class: "note" }, T` (${fmtNum(rule.matches)} if enabled)`)),
        h("td", { title: fmtDateTime(rule.created) }, fmtRel(rule.created)),
        h("td", null, rule.enabled ? UI.tag(T("active"), "ok") : UI.tag(T("paused"), "warn"),
          rule.slow ? UI.tag(T("too slow: stopped"), "bad", T("The expression took too long on some torrent and is no longer applied. Delete it and write a simpler one")) : null,
          rule.progress < 1 ? h("span", { class: "note", title: T("Torrents indexed before the rule, checked in the background, newest first, one rule at a time") },
            rule.state === "waiting" ? T(" waiting its turn") : T` ${Math.floor(rule.progress * 100)} % checked`) : null),
        h("td", null, h("div", { class: "toolbar toolbar--end" }, see, toggle, del)));
    }), "tbl--left tbl--stack")].filter(Boolean));
  }
  const ruleBody = () => ({ term: E.term.value.trim(), scope: E.scope.value, mode: E.mode.value });
  async function previewRule() {
    const b = ruleBody();
    if (!b.term) { E.term.focus(); return; }
    busy(E.prevBtn, true, T("Computing…"));
    try {
      const r = await req("POST", "/api/admin/rules/preview", b);
      E.preview.hidden = false;
      E.preview.replaceChildren(
        h("p", null, h("b", null, fmtNum(r.count)), r.partial ? T` of the newest ${fmtNum(r.scanned)} torrents checked match (about ${fmtNum(r.estimate)} in all)` : T(" torrents match") + (r.already_hidden ? T` (${fmtNum(r.already_hidden)} were already hidden)` : "") + (r.count ? T(". Those with most seeders:") : ".")),
        r.sample.length ? h("ul", { class: "plain" }, r.sample.map(x => h("li", null, h("a", { class: "tlink", href: "/torrent/" + x.ih, target: "_blank", rel: "noopener" }, x.name), h("span", { class: "note" }, T` · ${fmtNum(x.seeders)} seeders`)))) : null);
    } catch (e) { E.preview.hidden = false; E.preview.replaceChildren(errBox(e)); }
    finally { busy(E.prevBtn, false); }
  }
  async function addRule() {
    const b = ruleBody();
    if (!b.term) { E.term.focus(); return; }
    busy(E.addBtn, true, T("Applying…"));
    try {
      const r = await req("POST", "/api/admin/rules", b);
      E.term.value = ""; E.preview.hidden = true;
      toast(T`Rule “${r.rule.term}” created: ${fmtNum(r.rule.count)} torrents hidden` + (r.rule.progress < 1 ? T` so far; ${passText(r.rules_pass)}.` : "."));
      A.rule = r.rule.id; A.hpage = 1;
      await refreshAll();
    } catch (e) { toast(TS(e.message), true); }
    finally { busy(E.addBtn, false); }
  }

  /* ---------------------------------------------------------------- hidden */
  let hSeq = 0;
  async function loadHidden() {
    const my = ++hSeq;
    const p = new URLSearchParams({ page: A.hpage, per_page: 15, sort: A.hsort });
    if (A.rule) p.set("rule", A.rule);
    if (A.hq) p.set("q", A.hq);
    let d;
    try { d = await req("GET", "/api/admin/hidden?" + p); } catch (e) { E.hlist.replaceChildren(errBox(e)); return; }
    if (my !== hSeq) return;
    E.hsum.textContent = d.total ? T`${fmtNum(d.total)} hidden torrents${A.rule ? T(" by “") + ruleName(A.rule) + "”" : ""}${A.hq ? T(" matching the filter") : ""}` : "";
    E.refreshBtn.hidden = !d.total;
    E.hlist.replaceChildren(...(d.results.length ? d.results.map(hiddenCard) : [UI.empty(A.rules.length ? T("Nothing hidden with this filter") : T("Nothing hidden"), A.rules.length ? null : T("Create a rule to hide content."))]));
    UI.pager(E.hpager, d.page, d.pages, pg => { A.hpage = pg; loadHidden(); $("#adm-hidden").scrollIntoView({ block: "start" }); });
  }
  function hiddenCard(t) {
    const peersSlot = h("div", { class: "subpanel", hidden: true });
    const peersBtn = UI.btn(T`Show peers (${fmtNum(t.known_peers)})`, { kind: "ghost", sm: true });
    peersBtn.onclick = async () => {
      if (!peersSlot.hidden) { peersSlot.hidden = true; peersBtn.replaceChildren(T`Show peers (${fmtNum(t.known_peers)})`); return; }
      peersSlot.hidden = false; peersBtn.replaceChildren(T("Close peer list"));
      peersSlot.replaceChildren(UI.note(T("Loading…")));
      try {
        const r = await req("GET", "/api/admin/torrent/" + t.ih);
        const ips = r.peers.map(p => p.ip);
        peersSlot.replaceChildren(peerTable(r.peers, searchIp),
          ips.length ? h("div", { class: "toolbar" }, UI.btn(T("Search these peers in other torrents"), { kind: "primary", sm: true, onclick: () => searchPeers({ ips: ips.join(" ") }, T("peers of “") + t.name + "”") })) : null);
      } catch (e) { peersSlot.replaceChildren(errBox(e)); }
    };
    const probe = UI.btn(T("Probe peers now"), { kind: "ghost", sm: true, title: T("Reconnect to its swarm now to update seeders/peers") });
    probe.onclick = async () => {
      busy(probe, true, "…");
      try { const r = await req("POST", "/api/admin/refresh", { ihs: [t.ih] }); toast(r.queued ? T("Queued: the crawler will probe it as soon as it has a free slot.") : T("It was already queued.")); loadStatus(); }
      catch (e) { toast(TS(e.message), true); } finally { busy(probe, false); }
    };
    const copy = UI.btn(T("Copy infohash"), { kind: "quiet", sm: true, onclick: () => copyText(t.ih, copy) });
    const why = (t.matches || []).map(m => h("div", { class: "why" },
      UI.tag("“" + ruleName(m.rule) + "”", "code"), m.in_name ? h("span", { class: "note" }, T("in the name")) : null,
      m.files.length ? h("ul", { class: "why__files" },
        m.files.map(f => h("li", { title: f.path }, h("span", null, spanNodes(f.path, f.spans)), h("i", null, fmtBytes(f.size)))),
        m.files_more ? h("li", { class: "muted" }, T("… and more files")) : null) : null));
    const nameSpans = (t.matches || []).flatMap(m => m.name_spans || []);
    return h("article", { class: "item" },
      h("div", { class: "item__head" }, h("a", { class: "tlink", href: "/torrent/" + t.ih, target: "_blank", rel: "noopener", title: T("Torrent page (visible only to you)") }, spanNodes(t.name, nameSpans))),
      h("div", { class: "item__meta" },
        UI.seedsInline(t), h("span", null, T("Leechers "), h("b", null, fmtNum(t.peers))), h("span", null, T("Peers with known IP "), h("b", null, fmtNum(t.known_peers))),
        h("span", null, T("Size "), h("b", null, fmtBytes(t.size))), UI.tag(TS(t.category)),
        ["dead", "quiet", "weak"].includes(t.state) ? UI.state(t.state) : null,
        h("span", { title: fmtDateTime(t.indexed_at) }, T("Indexed "), fmtRel(t.indexed_at))),
      why, h("div", { class: "item__actions" }, peersBtn, probe, copy), peersSlot);
  }

  /* ---------------------------------------------------------------- peers of hidden content */
  let pSeq = 0;
  async function loadPeers() {
    const my = ++pSeq;
    const p = new URLSearchParams();
    if (A.rule) p.set("rule", A.rule);
    if (A.pSeeds) p.set("seeds", "1");
    if (A.pElse) p.set("elsewhere", "1");
    let d;
    try { d = await req("GET", "/api/admin/peers?" + p); } catch (e) { E.pbox.replaceChildren(errBox(e)); return; }
    if (my !== pSeq) return;
    if (!d.peers_enabled) { E.psum.textContent = ""; E.pbox.replaceChildren(UI.alert("warn", T("Peer logging is disabled (--no-peers)."))); return; }
    E.psum.textContent = d.torrents ? T`${fmtNum(d.total)} IPs in ${fmtNum(d.torrents_with_peers)} of ${fmtNum(d.torrents)} hidden torrents with recorded peers` + (d.truncated ? T(" · showing 2,000") : "") : "";
    if (!d.results.length) {
      E.pbox.replaceChildren(UI.empty(!d.torrents ? T("Nothing is hidden") : d.torrents_with_peers ? T("No peer matches these filters") : T("No peers seen yet"),
        !d.torrents || d.torrents_with_peers ? null : T("They are recorded every time the crawler probes these torrents (at each re-scan: Settings → Re-scan intervals). Use \"Probe peers now\" in Hidden to probe them right away.")));
      return;
    }
    E.pbox.replaceChildren(UI.table(["IP", T("Ports"), T("Role"), T("In hidden"), T("Elsewhere"), T("Client"), T("Source"), T("Last seen")], d.results.map(r => h("tr", null,
      h("td", { class: "is-key" }, h("button", { type: "button", class: "iplink", title: T("Search this IP in other torrents"), onclick: () => searchIp(r.ip) }, r.ip)),
      h("td", { class: "mono" }, r.ports.join(", ") || "—"),
      h("td", null, UI.role(r.role)),
      h("td", { title: T`seeder in ${r.seed_in}` }, fmtNum(r.in_set), r.seed_in ? h("span", { class: "muted" }, T` (${fmtNum(r.seed_in)} as seeder)`) : null),
      h("td", null, r.elsewhere ? h("button", { type: "button", class: "iplink iplink--strong", title: T("See which other torrents it is in"), onclick: () => searchIp(r.ip) }, fmtNum(r.elsewhere) + " →") : h("span", { class: "muted" }, "0")),
      h("td", null, r.clients.join(", ") || "—"), h("td", { class: "muted" }, srcText(r.src)),
      h("td", { title: fmtDateTime(r.last) }, fmtRel(r.last)))), "tbl--left tbl--tall tbl--stack"));
  }

  /* ---------------------------------------------------------------- peer search */
  function searchIp(ip) { if (curSub() !== "peers") showSub("peers", true); E.ips.value = ip; searchPeers({ ips: ip }, null); }
  let sSeq = 0;
  async function searchPeers(body, label) {
    const my = ++sSeq;
    if (body.ips !== undefined && label) E.ips.value = body.ips.split(/\s+/).length > 50 ? "" : body.ips;
    if (curSub() !== "peers") showSub("peers", true);
    E.searchCard.scrollIntoView({ behavior: "smooth", block: "start" });
    E.ssum.textContent = T("Searching…"); E.sres.replaceChildren();
    let d;
    try { d = await req("POST", "/api/admin/peer-search", { ...body, seeds: E.sSeeds, include_hidden: E.sHidden }); }
    catch (e) { E.ssum.textContent = ""; E.sres.replaceChildren(UI.alert("bad", TS(e.message) + (e.data && e.data.invalid && e.data.invalid.length ? T(" — invalid: ") + e.data.invalid.join(", ") : ""))); return; }
    if (my !== sSeq) return;
    E.ssum.textContent = T`${label ? label[0].toUpperCase() + label.slice(1) + ": " : ""}${fmtNum(d.searched)} IPs/networks searched · ${fmtNum(d.ips_with_hits)} appear in ${fmtNum(d.total)} ${E.sHidden ? "" : T("non-hidden ")}torrents` +
      (d.invalid && d.invalid.length ? T` · invalid: ${d.invalid.join(", ")}` : "") + (d.truncated ? T(" · showing 500") : "");
    if (!d.results.length) {
      E.sres.replaceChildren(UI.empty(E.sHidden ? T("Those IPs do not appear in any torrent") : T("Those IPs do not appear in any torrent outside already hidden content")));
      return;
    }
    const resCard = t => {
      const copy = UI.btn(T("Copy infohash"), { kind: "quiet", sm: true, onclick: () => copyText(t.ih, copy) });
      return h("article", { class: "item" },
        h("div", { class: "item__head" }, h("a", { class: "tlink", href: "/torrent/" + t.ih, target: "_blank", rel: "noopener" }, t.name)),
        h("div", { class: "item__meta" },
          h("span", null, h("b", null, fmtNum(t.match_count)), T` matching peer${t.match_count === 1 ? "" : "s"}`, t.match_seeds ? T` (${fmtNum(t.match_seeds)} as seeder)` : ""),
          t.hidden_by.length ? UI.tag(T("hidden"), "warn", T("Already hidden by: ") + t.hidden_by.map(ruleName).join(", ")) : UI.tag(T("visible in search"), "ok"),
          UI.seedsInline(t), h("span", null, T("Leechers ✓ "), h("b", null, fmtNum(t.peers))),
          h("span", null, T("Size "), h("b", null, fmtBytes(t.size))), UI.tag(TS(t.category))),
        h("div", { class: "chips" }, t.matched.map(m => h("button", { type: "button", class: "chip-ip" + (m.role === 1 ? " is-seed" : ""), title: T`${T(ROLE_LABEL[m.role])} · seen ${fmtRel(m.last)} · click: search this IP`, onclick: () => searchIp(m.ip) }, m.ip, m.role === 1 ? " ⬆" : "")),
          t.match_count > t.matched.length ? h("span", { class: "note" }, T` … and ${t.match_count - t.matched.length} more`) : null),
        h("div", { class: "item__actions" },
          UI.btn(T("Hide this…"), { kind: "ghost", sm: true, title: T("Prepares a rule with this torrent's name"),
            onclick: () => { E.term.value = t.name; E.mode.value = "substring"; E.scope.value = "name"; showSub("rules"); E.term.focus(); } }), copy));
    };
    const PAGE = 30;
    let shown = 0;
    const more = UI.btn("", { kind: "ghost", cls: "more-btn" });
    const showMore = () => {
      const next = d.results.slice(shown, shown + PAGE);
      shown += next.length;
      more.before(...next.map(resCard));
      more.hidden = shown >= d.results.length;
      more.replaceChildren(T`Show ${Math.min(PAGE, d.results.length - shown)} more (${fmtNum(d.results.length - shown)} left)`);
    };
    more.onclick = showMore;
    E.sres.replaceChildren(more);
    showMore();
  }

  async function refreshAll() {
    try { await loadRules(); } catch { return; }          // rule names are needed by every list
    loadStatus();
    const sub = curSub();
    showSub(sub, true);
    if (sub !== "rules") loadSub(sub);
  }
  window.unsavedChanges = () => CFG.dirty || TRK.dirty;          // asked by the language selector, which reloads the page
  window.onAdminTab = () => {
    build(); refreshAll();
    let ip = null;
    try { ip = sessionStorage.getItem("admSearchIp"); sessionStorage.removeItem("admSearchIp"); } catch {}
    if (ip) setTimeout(() => { showSub("peers", true); searchIp(ip); }, 300);
  };
  // refreshed by the global auto-refresh selector in the header (off by default), not by a fixed timer: only the
  // visible sub-tab (and never a settings form being edited)
  window.onAdminRefresh = () => {
    loadStatus();
    const sub = curSub();
    if ((sub === "settings" && CFG.dirty) || (sub === "trackers" && TRK.dirty)) return;
    if (sub === "overview" || sub === "system" || sub === "settings" || sub === "trackers" || sub === "rules") loadSub(sub);
    else if (sub === "ai") loadAI();
  };
})();
