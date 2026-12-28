"use strict";
/* core.js — loaded first by every page (index.html, torrent.html).
   DOM builder, formats, API, theme, version, the ONE auto-refresh, the health vocabulary, and the design system:
   icons, components (UI.*), layers (drawers), the shared SVG line chart (plot) and bars.
   Torrent names, file names and tracker messages are UNTRUSTED: everything is built with h()/textContent, never innerHTML. */
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const SVGNS = "http://www.w3.org/2000/svg";

function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "checked") el.checked = !!v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const k of kids.flat(Infinity)) if (k != null && k !== false) el.append(k.nodeType ? k : document.createTextNode(String(k)));
  return el;
}
function svg(tag, attrs, ...kids) {
  const el = document.createElementNS(SVGNS, tag);
  for (const [k, v] of Object.entries(attrs || {})) if (v != null) el.setAttribute(k, v);
  for (const k of kids.flat(Infinity)) if (k != null) el.append(k.nodeType ? k : document.createTextNode(String(k)));
  return el;
}

/* ---------------------------------------------------------------- formats */
const LOCALES = { en: "en-GB", es: "es-ES" };
const NF = {}, CF = {};
for (const [k, l] of Object.entries(LOCALES)) {
  NF[k] = new Intl.NumberFormat(l); CF[k] = new Intl.NumberFormat(l, { notation: "compact", maximumFractionDigits: 1 });
}
const locale = () => LOCALES[lang()];            // i18n.js: the visitor's language (the admin panel is in English)
const decimals = s => lang() === "es" ? s.replace(".", ",") : s;
const fmtNum = n => NF[lang()].format(Math.round(n || 0));
const fmtCompact = n => (n || 0) < 10000 ? fmtNum(n) : CF[lang()].format(n);
const fmtDec = n => n == null ? "—" : n === 0 ? "0" : (n >= 100 ? fmtNum(n) : decimals(n.toFixed(n >= 10 ? 1 : 2)));
const fmtPct = (a, b) => b ? fmtDec(a / b * 100) + " %" : "—";
function fmtBytes(b) {
  b = b || 0;
  const u = ["B", "KB", "MB", "GB", "TB", "PB", "EB"];
  let i = 0;
  while (b >= 1024 && i < u.length - 1) { b /= 1024; i++; }
  return (i === 0 ? Math.round(b) : decimals(b.toFixed(b < 10 ? 2 : 1))) + " " + u[i];
}
const fmtRate = b => fmtBytes(b) + "/s";
function fmtDate(t) { return t ? new Date(t * 1000).toLocaleDateString(locale(), { year: "numeric", month: "short", day: "numeric" }) : "—"; }
function fmtDateTime(t) { return t ? new Date(t * 1000).toLocaleString(locale(), { year: "numeric", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "—"; }
function fmtTime(t, secs) { return new Date(t * 1000).toLocaleTimeString(locale(), secs ? { hour: "2-digit", minute: "2-digit", second: "2-digit" } : { hour: "2-digit", minute: "2-digit" }); }
function fmtAxis(t, span) {                      // x-axis label for the span a chart covers
  const d = new Date(t * 1000);
  if (span < 900) return fmtTime(t, true);
  if (span <= 2 * 86400) return fmtTime(t, false);
  if (span <= 14 * 86400) return d.toLocaleDateString(locale(), { day: "2-digit", month: "short" }) + " " + d.toLocaleTimeString(locale(), { hour: "2-digit", minute: "2-digit" });
  return d.toLocaleDateString(locale(), { day: "2-digit", month: "short" });
}
function fmtDur(s) {
  const d = Math.floor(s / 86400), hh = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60);
  return d ? `${d} d ${hh} h` : hh ? T`${hh} h ${m} min` : T`${m} min`;
}
function fmtAgo(t) {                             // "2 h", "3 d", "now": compact relative time
  if (!t) return "—";
  const s = Math.max(0, Date.now() / 1000 - t);
  return s < 90 ? T("now") : s < 3600 ? Math.round(s / 60) + T(" min") : s < 86400 ? Math.round(s / 3600) + " h" : s < 86400 * 400 ? Math.round(s / 86400) + " d" : fmtDate(t);
}
function fmtRel(t) {                             // "5 min ago" (or "in 3 h" for a future time)
  if (!t) return "—";
  const d = t - Date.now() / 1000;
  if (d >= 90) return T`in ${fmtAgo(Date.now() / 1000 - d)}`;
  const s = Math.max(0, -d);
  if (s < 90) return T("just now");
  if (s < 3600) return T`${Math.round(s / 60)} min ago`;
  if (s < 86400) return T`${Math.round(s / 3600)} h ago`;
  if (s < 86400 * 45) return T`${Math.round(s / 86400)} d ago`;
  return fmtDate(t);
}
const plural = (n, one) => `${fmtNum(n)} ${T(n === 1 ? one : one + "s")}`;

async function api(path) {
  const r = await fetch(path);
  if (!r.ok) {
    const e = new Error(path + " → " + r.status); e.status = r.status;
    try { e.data = await r.json(); } catch {}          // e.g. 410 with a tombstone (torrent page)
    throw e;
  }
  return r.json();
}
const store = { get(k) { try { return localStorage.getItem(k); } catch { return null; } },
                set(k, v) { try { localStorage.setItem(k, v); } catch {} } };

/* ---------------------------------------------------------------- icons (24 × 24 stroke paths) */
const ICONS = {
  chip: ["M7 7h10v10H7z", "M10 3v4M14 3v4M10 17v4M14 17v4M3 10h4M3 14h4M17 10h4M17 14h4"],
  search: ["M4 11a7 7 0 1 0 14 0a7 7 0 1 0-14 0", "M20 20l-4.2-4.2"],
  magnet: ["M6 3h4v8a2 2 0 0 0 4 0V3h4v8a6 6 0 0 1-12 0z", "M6 7h4M14 7h4"],
  copy: ["M9 9h10a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1H9a1 1 0 0 1-1-1V10a1 1 0 0 1 1-1z", "M16 9V5a1 1 0 0 0-1-1H5a1 1 0 0 0-1 1v10a1 1 0 0 0 1 1h3"],
  refresh: ["M20 12a8 8 0 1 1-2.34-5.66", "M20 4v4.5h-4.5"],
  moon: ["M20 14.5A8 8 0 1 1 9.5 4a6.5 6.5 0 0 0 10.5 10.5z"],
  sun: ["M8 12a4 4 0 1 0 8 0a4 4 0 1 0-8 0", "M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"],
  sliders: ["M4 6h9M17 6h3M4 12h3M11 12h9M4 18h11M19 18h1", "M15 4v4M9 10v4M17 16v4"],
  down: ["M6 9l6 6 6-6"], right: ["M9 6l6 6-6 6"], left: ["M15 6l-6 6 6 6"], up: ["M6 15l6-6 6 6"],
  close: ["M6 6l12 12M18 6L6 18"],
  back: ["M19 12H5M11 18l-6-6 6-6"],
  arrow: ["M5 12h14M13 6l6 6-6 6"],
  check: ["M5 12.5l4.5 4.5L19 7"],
  warn: ["M12 4l9 16H3z", "M12 10v4M12 17v.01"],
  info: ["M3 12a9 9 0 1 0 18 0a9 9 0 1 0-18 0", "M12 11v5M12 8v.01"],
  folder: ["M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"],
  file: ["M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z", "M14 3v5h5"],
  external: ["M14 4h6v6", "M20 4l-9 9", "M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5"],
  logout: ["M15 4h3a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2h-3", "M10 17l-5-5 5-5", "M5 12h11"],
  pulse: ["M3 12h4l3-7 4 14 3-7h4"],
  sparkle: ["M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8z"],
  plus: ["M12 5v14", "M5 12h14"],
  Video: ["M4 6h11a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1z", "M16 10l5-3v10l-5-3"],
  Audio: ["M9 18V5l11-2v13", "M3 18a3 3 0 1 0 6 0a3 3 0 1 0-6 0", "M14 16a3 3 0 1 0 6 0a3 3 0 1 0-6 0"],
  Images: ["M4 5h16a1 1 0 0 1 1 1v12a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1z", "M3 16l5-5 4 4 3-3 6 6", "M14.5 8.5v.01"],
  Documents: ["M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z", "M14 3v5h5", "M9 13h6M9 17h6"],
  Software: ["M8 8l-4 4 4 4", "M16 8l4 4-4 4", "M14 5l-4 14"],
  Archives: ["M4 8h16v12H4z", "M3 4h18v4H3z", "M10 12h4"],
  Data: ["M4 6c0-1.7 3.6-3 8-3s8 1.3 8 3-3.6 3-8 3-8-1.3-8-3z", "M4 6v12c0 1.7 3.6 3 8 3s8-1.3 8-3V6", "M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3"],
  Other: ["M5 12v.01M12 12v.01M19 12v.01"],
};
function icon(name, size = 16, cls) {
  const el = svg("svg", { viewBox: "0 0 24 24", width: size, height: size, class: "ico" + (cls ? " " + cls : ""), "aria-hidden": "true", focusable: "false",
    fill: "none", stroke: "currentColor", "stroke-width": name === "Other" ? 3 : 1.8, "stroke-linecap": "round", "stroke-linejoin": "round" });
  for (const d of ICONS[name] || ICONS.Other) el.append(svg("path", { d }));
  return el;
}

/* ---------------------------------------------------------------- health vocabulary (records.health_state on the server) */
// Only what the crawler REACHED by connecting counts as real; the DHT estimate (BEP 33) and trackers' figures are claims.
const STATE_ORDER = ["alive", "weak", "claimed", "quiet", "dead", "unknown"];
const STATE_LABEL = { alive: N("Alive"), weak: N("Leechers only"), claimed: N("Unconfirmed"), quiet: N("No activity"), dead: N("Dead"), unknown: N("Not measured") };
const STATE_HELP = {
  alive: N("The crawler has recently connected to at least one seeder (complete torrent)."),
  weak: N("No seeder reached, but the crawler connected to leechers."),
  claimed: N("The DHT estimate (BEP 33) or trackers report seeders/peers, but the crawler could not reach any of them: stale, unreachable (NAT, uTP/encryption only) or inflated figures."),
  quiet: N("Scanned, nobody reached and nobody claims a swarm, but it showed some sign of life in the last 7 days (or the last scans are too few)."),
  dead: N("No sign of life for 7 days or more (nobody reached, no DHT address or sighting, no claimed swarm) and the last 3 scans reached nobody. After 60 days it is removed."),
  unknown: N("Not measured yet."),
};
const SRC_LONG = { announce: N("announce_peer (a node announced it to us)"), get_peers: N("get_peers (a node looked for it)"), bep51: N("BEP 51 sampling") };
const ROLE_LABEL = { "1": N("Seeder"), "0": N("Leecher"), "-1": N("Unknown role") };
const ROLE_HELP = {
  "1": N("Seen with the complete torrent (full bitfield / have_all) when connecting."),
  "0": N("Connected, without the complete torrent."),
  "-1": N("We only know it is in the swarm (DHT or announce), not whether it has the complete torrent."),
};
const PEER_SRC = { c: "connected", d: "DHT get_peers", a: "announce_peer", x: N("peer exchange (PEX)") };
const srcText = src => (src || "").split("").map(c => T(PEER_SRC[c]) || c).join(" + ");

function claimTitle(r) {
  return T`Reached by connecting: ${fmtNum(r.seeders)} seeders · ${fmtNum(r.peers)} leechers` +
    (r.conf_at ? ` (${fmtRel(r.conf_at)})` : T(" (never connected)")) +
    (r.claimed_seeders != null ? T` · DHT / trackers claim ${fmtNum(r.claimed_seeders)} seeders` + (r.claimed_peers != null ? T` / ${fmtNum(r.claimed_peers)} leechers` : "") : "");
}
function scanText(r) {                           // last periodic health scan + next one
  const now = Date.now() / 1000;
  if (!r.checked_at) return { text: T("never"), cls: "never", title: T("Never scanned: only its metadata was fetched. It is in the scan queue.") };
  const over = r.next_check_at && r.next_check_at <= now;
  return { text: fmtAgo(r.checked_at), cls: over ? "over" : "", title: T`Last health scan ${fmtDateTime(r.checked_at)} (${fmtRel(r.checked_at)})` +
    (r.next_check_at ? (over ? T` · OVERDUE since ${fmtRel(r.next_check_at)}: waiting for a free slot` : T` · next around ${fmtDateTime(r.next_check_at)}`) : "") };
}
// [[text, highlighted], …] (from the server) -> nodes with <mark>
function hlNodes(segs) { return (segs || []).map(([t, on]) => on ? h("mark", null, t) : t); }
// text with highlighted spans [[a, b], …] (indexes into the text, computed on the server)
function spanNodes(text, spans) {
  if (!spans || !spans.length) return [text];
  const out = []; let pos = 0;
  for (const [a, b] of [...spans].sort((x, y) => x[0] - y[0])) {
    if (a < pos) continue;
    if (a > pos) out.push(text.slice(pos, a));
    out.push(h("mark", null, text.slice(a, b))); pos = b;
  }
  if (pos < text.length) out.push(text.slice(pos));
  return out;
}
const DHT_ESTIMATE = "dht:bep33";                // the DHT's own estimate, stored like a tracker's scrape (5.2)
const trShort = host => host === DHT_ESTIMATE ? T("DHT estimate") : (host || "?").replace(/^tracker\./, "");
const hostOf = u => { try { return new URL(String(u).replace(/^udp:/, "http:")).hostname; } catch { return u; } };

/* ---------------------------------------------------------------- buttons: temporary label, busy state */
function flash(btn, text, ms = 1200) {
  if (!btn._kids) btn._kids = [...btn.childNodes];
  btn.replaceChildren(text);
  clearTimeout(btn._flash);
  btn._flash = setTimeout(() => { btn.replaceChildren(...btn._kids); btn._kids = null; }, ms);
}
function busy(btn, on, text) {
  if (on) { if (!btn._kids) btn._kids = [...btn.childNodes]; btn.replaceChildren(text); btn.disabled = true; }
  else { if (btn._kids) btn.replaceChildren(...btn._kids); btn._kids = null; btn.disabled = false; }
}
function copyText(text, btn) {
  const done = () => { if (btn) flash(btn, T("Copied")); };
  const fallback = () => {
    const ta = h("textarea", { style: "position:fixed;opacity:0" }); ta.value = text;
    document.body.append(ta); ta.select();
    try { document.execCommand("copy"); done(); } catch {}
    ta.remove();
  };
  if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(text).then(done, fallback);
  else fallback();
}

/* ---------------------------------------------------------------- layers: drawers / mobile rail share one scrim */
const Layers = (() => {
  let scrim = null, open = null;
  function hide() {
    if (open) { open.classList.remove("is-open"); if (open._onClose) open._onClose(); }
    open = null;
    if (scrim) scrim.classList.remove("is-on");
    document.documentElement.classList.remove("has-layer");
  }
  function show(el) {
    if (!scrim) { scrim = h("div", { class: "scrim", onclick: hide }); document.body.append(scrim); }
    if (open && open !== el) open.classList.remove("is-open");
    open = el; el.classList.add("is-open"); scrim.classList.add("is-on");
    document.documentElement.classList.add("has-layer");
    const f = el.querySelector("[data-autofocus], button, input, select"); if (f) setTimeout(() => f.focus({ preventScroll: true }), 30);
  }
  addEventListener("keydown", e => { if (e.key === "Escape" && open) hide(); });
  return { show, hide, toggle(el) { open === el ? hide() : show(el); }, get current() { return open; } };
})();

/* ---------------------------------------------------------------- components */
const UI = {
  btn(label, o = {}) {
    const cls = ["btn", o.kind ? "btn--" + o.kind : "", o.sm ? "btn--sm" : "", label ? "" : "btn--icon", o.cls || ""].filter(Boolean).join(" ");
    const kids = [o.icon ? icon(o.icon, o.sm ? 14 : 16) : null, label ? h("span", null, label) : null, o.after ? icon(o.after, o.sm ? 14 : 16) : null];
    const common = { class: cls, title: o.title, "aria-label": o.aria || (!label ? o.title : null), id: o.id };
    if (o.href) return h("a", { ...common, href: o.href, target: o.target, rel: o.target ? "noopener" : null, onclick: o.onclick }, kids);
    return h("button", { ...common, type: o.type || "button", disabled: o.disabled, onclick: o.onclick }, kids);
  },
  tag(text, tone, title) { return h("span", { class: "tag" + (tone ? " tag--" + tone : ""), title }, text); },
  state(s, short) { return h("span", { class: "state state--" + s, title: T(STATE_HELP[s]) || null }, h("i", { "aria-hidden": "true" }), short ? null : (T(STATE_LABEL[s]) || s)); },
  role(role) { return h("span", { class: "tag " + (role === 1 ? "tag--ok" : role === 0 ? "tag--accent" : ""), title: T(ROLE_HELP[role]) }, role === 1 ? T("Seeder") : role === 0 ? T("Leecher") : "?"); },
  panel(o, ...body) {
    const head = o.title || o.tools ? h("header", { class: "panel__head" },
      h("div", { class: "panel__heading" }, o.kicker ? h("p", { class: "kicker" }, o.kicker) : null, h(o.h || "h2", { class: "panel__title" }, o.title),
        o.sub ? h("p", { class: "panel__sub" }, o.sub) : null),
      o.tools ? h("div", { class: "panel__tools" }, o.tools) : null) : null;
    return h(o.tag || "section", { class: "panel" + (o.cls ? " " + o.cls : ""), id: o.id }, head, body);
  },
  figure(label, value, note, tone, title) {
    return h("div", { class: "figure" + (tone ? " is-" + tone : ""), title },
      h("div", { class: "figure__label" }, label), h("div", { class: "figure__value" }, value), note ? h("div", { class: "figure__note" }, note) : null);
  },
  field(label, control, hint, wide) {
    return h("label", { class: "field" + (wide ? " field--wide" : "") }, h("span", { class: "field__label" }, label), control, hint ? h("span", { class: "field__hint" }, hint) : null);
  },
  select(opts, value, onchange, aria, cls) {
    const s = h("select", { "aria-label": aria, class: cls }, opts.map(([v, l]) => h("option", { value: v }, l)));
    if (value != null) s.value = String(value);
    if (onchange) s.onchange = () => onchange(s.value);
    return s;
  },
  toggle(label, checked, onchange, cls) {
    const i = h("input", { type: "checkbox", checked });
    if (onchange) i.onchange = () => onchange(i.checked);
    const el = h("label", { class: "toggle" + (cls ? " " + cls : "") }, i, h("span", { class: "toggle__track", "aria-hidden": "true" }), h("span", { class: "toggle__label" }, label));
    el.input = i;
    return el;
  },
  seg(opts, value, onchange, aria) {
    const box = h("div", { class: "seg", role: "group", "aria-label": aria });
    const btns = opts.map(([v, l, title]) => h("button", { type: "button", title, "data-v": v, onclick: () => { box.set(v); onchange(v); } }, l));
    box.append(...btns);
    box.set = v => btns.forEach(b => b.classList.toggle("is-on", b.dataset.v === String(v)));
    box.btn = v => btns.find(b => b.dataset.v === String(v));
    box.set(value);
    return box;
  },
  help(summary, ...kids) {
    return h("details", { class: "disclosure" }, h("summary", null, icon("info", 14), summary || T("How it works")), h("div", { class: "disclosure__body" }, kids));
  },
  alert(tone, ...kids) { return h("div", { class: "alert alert--" + tone, role: tone === "bad" ? "alert" : null }, icon(tone === "info" ? "info" : "warn", 16), h("div", null, kids)); },
  empty(title, text) { return h("div", { class: "empty" }, h("p", { class: "empty__title" }, title), text ? h("p", { class: "empty__text" }, text) : null); },
  note(...kids) { return h("p", { class: "note" }, kids); },
  // "tbl--stack" / "tbl--stack-wide": where the table does not fit, each row becomes a block of labelled values (no sideways scroll)
  table(head, body, cls) {
    if (cls && cls.includes("tbl--stack"))
      for (const tr of body) [...tr.children].forEach((td, i) => td.dataset.label = Array.isArray(head[i]) ? head[i][0] : head[i]);
    return h("div", { class: "tbl-wrap" + (cls && cls.includes("tbl--tall") ? " tbl-wrap--tall" : "") }, h("table", { class: "tbl" + (cls ? " " + cls : "") },
      head ? h("thead", null, h("tr", null, head.map(c => Array.isArray(c) ? h("th", { title: c[1], class: c[2] }, c[0]) : h("th", null, c)))) : null,
      h("tbody", null, body)));
  },
  pager(box, cur, pages, go) {
    box.replaceChildren();
    if (pages <= 1) return;
    const b = (p, label, o = {}) => h("button", { type: "button", class: "pager__btn" + (p === cur && !o.nav ? " is-current" : ""), disabled: o.disabled,
      "aria-current": p === cur && !o.nav ? "page" : null, "aria-label": o.aria, onclick: () => go(p) }, label);
    box.append(b(cur - 1, [icon("left", 14), h("span", { class: "pager__word" }, T("Prev"))], { nav: true, disabled: cur === 1, aria: T("Previous page") }));
    const from = Math.max(1, cur - 2), to = Math.min(pages, cur + 2);
    if (from > 1) box.append(b(1, "1"), from > 2 ? h("span", { class: "pager__gap" }, "…") : null);
    for (let p = from; p <= to; p++) box.append(b(p, fmtNum(p)));
    if (to < pages) box.append(to < pages - 1 ? h("span", { class: "pager__gap" }, "…") : null, b(pages, fmtNum(pages)));
    box.append(b(cur + 1, [h("span", { class: "pager__word" }, T("Next")), icon("right", 14)], { nav: true, disabled: cur === pages, aria: T("Next page") }));
  },
  toast(text, bad) {
    let host = $("#toasts");
    if (!host) { host = h("div", { id: "toasts", class: "toasts", "aria-live": "polite" }); document.body.append(host); }
    const t = h("div", { class: "toast" + (bad ? " toast--bad" : "") }, icon(bad ? "warn" : "check", 16), h("span", null, text));
    host.append(t); setTimeout(() => { t.classList.add("is-leaving"); setTimeout(() => t.remove(), 300); }, 3800);
  },
  drawer(title, body, foot, side) {             // returns the <aside>; Layers.show(el) opens it
    const el = h("aside", { class: "drawer drawer--" + (side || "right"), "aria-label": title },
      h("header", { class: "drawer__head" }, h("h2", null, title), UI.btn("", { icon: "close", title: T("Close"), kind: "quiet", onclick: () => Layers.hide() })),
      h("div", { class: "drawer__body" }, body), foot ? h("footer", { class: "drawer__foot" }, foot) : null);
    document.body.append(el);
    return el;
  },
  // seeders / leechers CONFIRMED by connecting, with the trackers' claim when it is higher
  meter(r) {
    const s = r.seeders || 0, p = r.peers || 0, claim = r.claimed_seeders || 0;
    const share = s + p ? s / (s + p) * 100 : 0;
    return h("div", { class: "meter" + (s ? " is-seeded" : p ? " is-leech" : ""), title: claimTitle(r) },
      h("div", { class: "meter__nums" },
        h("span", { class: "meter__s" }, h("b", null, fmtNum(s)), h("small", null, T("seed"))),
        h("span", { class: "meter__p" }, h("b", null, fmtNum(p)), h("small", null, T("leech")))),
      h("div", { class: "meter__bar", "aria-hidden": "true" }, h("i", { style: `width:${s + p ? Math.max(share, 4).toFixed(1) : 0}%` })),
      claim > s ? h("div", { class: "meter__claim", title: T("DHT estimate (BEP 33) or trackers: unverified") }, icon("warn", 12), T`claimed ${fmtCompact(claim)}`) : null);
  },
  seedsInline(r) {                               // compact "Seeders ✓ 12 (trackers: 40)" for cards
    return h("span", { class: "seeds-inline" + (r.seeders ? " is-ok" : ""), title: claimTitle(r) }, T("Seeders "), h("b", null, fmtNum(r.seeders)),
      r.claimed_seeders > r.seeders ? h("span", { class: "muted", title: T("DHT estimate (BEP 33) or trackers: unverified") }, T` (claimed: ${fmtNum(r.claimed_seeders)})`) : null);
  },
  bars(rows, fmt, opts = {}) {
    if (!rows.length) return UI.empty(T("No data yet"));
    const f = fmt || fmtNum, max = Math.max(...rows.map(r => r.v), fmt ? 0.001 : 1);
    return h("div", { class: "bars" + (opts.wideLabel ? " bars--wide" : "") }, rows.map(r => h("div", { class: "bars__row", title: r.extra ? `${r.name}: ${f(r.v)} (${r.extra})` : `${r.name}: ${f(r.v)}` },
      h("span", { class: "bars__label" }, r.name),
      h("span", { class: "bars__track" }, h("i", { style: `width:${Math.max(r.v / max * 100, r.v ? 1 : 0).toFixed(1)}%` + (r.color ? `;background:${r.color}` : "") })),
      h("span", { class: "bars__value" }, r.label != null ? r.label : f(r.v)))));
  },
};

/* "Sources" of the latest health measurement: what the crawler saw by connecting, the DHT estimate and each tracker's claim */
function sourcesList(hd) {
  if (!hd) return null;
  const items = hd.tr.map(t => t.s != null
    ? h("li", { class: "src", title: (t.h === DHT_ESTIMATE ? T("DHT estimate (BEP 33, Bloom filters from the nodes that store the swarm)") : t.h) + T`: reports ${t.s} seeders / ${t.l} leechers` + (t.r != null ? T`; returned ${t.r} addresses on announce` : "") },
        h("span", { class: "src__name" }, trShort(t.h)), h("span", { class: "src__val" }, fmtNum(t.s), " / ", fmtNum(t.l)))
    : h("li", { class: "src src--bad", title: `${t.h}: ${t.e || T("no response")}` }, h("span", { class: "src__name" }, trShort(t.h)), h("span", { class: "src__val" }, T("no answer"))));
  items.unshift(h("li", { class: "src src--conn" + (hd.cs ? " is-ok" : ""), title: T("What the crawler saw by CONNECTING in that probe: confirmed seeders (full bitfield) and leechers. It is the only verified figure; the DHT estimate and tracker figures are what they claim.") },
    h("span", { class: "src__name" }, icon("check", 12), T("connected")), h("span", { class: "src__val" }, fmtNum(hd.cs), " / ", fmtNum(hd.cp))));
  if (hd.dht) items.push(h("li", { class: "src", title: T("Addresses returned by the DHT (unverified)") }, h("span", { class: "src__name" }, T("DHT")), h("span", { class: "src__val" }, fmtNum(hd.dht) + T(" addr"))));
  return h("div", { class: "sources" }, h("p", { class: "sources__head" }, T("Seeders / leechers by source · measured "), fmtRel(hd.at)), h("ul", { class: "sources__list" }, items));
}

/* peers of a torrent (admin panel, torrent page seen as admin). onIp(ip): click on an IP */
function peerTable(rows, onIp) {
  if (!rows || !rows.length) return UI.empty(T("No peers seen yet"), T("They are recorded every time the crawler probes the torrent (when indexing it and when refreshing its health)."));
  const seeds = rows.filter(r => r.role === 1).length, leech = rows.filter(r => r.role === 0).length;
  return h("div", { class: "stack" },
    UI.note(T`${plural(rows.length, "peer")} · ${fmtNum(seeds)} seeders · ${fmtNum(leech)} leechers · ${fmtNum(rows.length - seeds - leech)} with unknown role`),
    UI.table([T("IP"), T("Port"), T("Role"), T("Client"), T("Source"), T("First seen"), T("Last seen")], rows.map(r => h("tr", null,
      h("td", { class: "is-key" }, onIp ? h("button", { type: "button", class: "iplink", title: T("Search this IP in other torrents"), onclick: () => onIp(r.ip) }, r.ip) : h("span", { class: "mono" }, r.ip)),
      h("td", { class: "mono" }, r.port || "—"), h("td", null, UI.role(r.role)), h("td", null, r.client || "—"),
      h("td", { class: "muted" }, srcText(r.src)), h("td", { title: fmtDateTime(r.first) }, fmtRel(r.first)), h("td", { title: fmtDateTime(r.last) }, fmtRel(r.last)))), "tbl--left tbl--tall tbl--stack"));
}

/* ---------------------------------------------------------------- shared line chart
   plot({ts, arrs, series:[{name, c, dashed, area, dots}], fmt, ticks, min, max, title, height, gap, dotTitle})
   - lines break at missing values and at time gaps > gap; hover shows a crosshair + tooltip with every series */
function tipEl() {
  let t = $("#tooltip");
  if (!t) { t = h("div", { id: "tooltip", class: "tooltip", hidden: true, role: "status" }); document.body.append(t); }
  return t;
}
function plot(o) {
  const { ts, arrs, series, fmt } = o;
  const W = o.width || 560, H = o.height || 190, mg = { r: 8, t: 10, b: 24 };
  mg.l = Math.max(40, Math.max(...o.ticks.map(t => fmt(t).length)) * 6.3 + 14);
  const iw = W - mg.l - mg.r, ih = H - mg.t - mg.b, t0 = ts[0], t1 = ts[ts.length - 1], gap = o.gap || Infinity;
  const X = t => mg.l + (t - t0) / Math.max(t1 - t0, 1) * iw;
  const Y = v => mg.t + ih - (v - o.min) / ((o.max - o.min) || 1) * ih;
  const el = svg("svg", { viewBox: `0 0 ${W} ${H}`, class: "plot", role: "img", "aria-label": o.title });
  for (const v of o.ticks) el.append(svg("line", { class: "plot__grid", x1: mg.l, x2: W - mg.r, y1: Y(v), y2: Y(v) }),
    svg("text", { class: "plot__label", x: mg.l - 8, y: Y(v) + 3.5, "text-anchor": "end" }, fmt(v)));
  const nx = W < 420 ? 2 : 4;
  for (let i = 0; i <= nx; i++) {
    const t = t0 + (t1 - t0) * i / nx;
    el.append(svg("text", { class: "plot__label", x: X(t), y: H - 6, "text-anchor": i === 0 ? "start" : i === nx ? "end" : "middle" }, (o.xfmt || fmtAxis)(t, t1 - t0)));
  }
  const base = mg.t + ih;                        // areas fill down to the bottom of the plot
  series.forEach((s, k) => {
    const segs = []; let cur = null, prev = -1;
    for (let i = 0; i < ts.length; i++) {
      const v = arrs[k][i];
      if (v == null) { cur = null; prev = -1; continue; }
      if (!cur || prev < 0 || ts[i] - ts[prev] > gap) { cur = []; segs.push(cur); }
      cur.push([X(ts[i]), Y(v)]); prev = i;
    }
    const line = segs.map(sg => sg.map(([x, y], i) => (i ? "L" : "M") + x.toFixed(1) + " " + y.toFixed(1)).join("") + (sg.length === 1 ? "l0.01 0" : "")).join("");
    if (s.area) el.append(svg("path", { class: "plot__area", fill: s.c,
      d: segs.filter(sg => sg.length > 1).map(sg => `M${sg[0][0].toFixed(1)} ${base.toFixed(1)}` + sg.map(([x, y]) => `L${x.toFixed(1)} ${y.toFixed(1)}`).join("") + `L${sg[sg.length - 1][0].toFixed(1)} ${base.toFixed(1)}Z`).join("") }));
    el.append(svg("path", { class: "plot__line" + (s.dashed ? " plot__line--dashed" : ""), stroke: s.c, d: line }));
    if (s.dots) for (let i = 0; i < ts.length; i++) if (arrs[k][i] != null) el.append(svg("circle", { class: "plot__dot", cx: X(ts[i]), cy: Y(arrs[k][i]), r: 3.2, fill: s.c }));
  });
  const cross = svg("line", { class: "plot__cross", y1: mg.t, y2: mg.t + ih, visibility: "hidden" });
  const dots = series.map(s => svg("circle", { class: "plot__hover", r: 4.5, fill: s.c, visibility: "hidden" }));
  const hit = svg("rect", { x: mg.l, y: mg.t, width: iw, height: ih, fill: "transparent" });
  el.append(cross, ...dots, hit);
  const tip = tipEl();
  const move = ev => {
    const box = el.getBoundingClientRect(), px = (ev.clientX - box.left) / box.width * W;
    let best = -1, bd = Infinity;
    ts.forEach((t, i) => { if (arrs.some(a => a[i] != null)) { const d = Math.abs(X(t) - px); if (d < bd) { bd = d; best = i; } } });
    if (best < 0) return;
    const x = X(ts[best]);
    cross.setAttribute("x1", x); cross.setAttribute("x2", x); cross.setAttribute("visibility", "visible");
    series.forEach((s, k) => {
      const v = arrs[k][best];
      dots[k].setAttribute("visibility", v == null ? "hidden" : "visible");
      if (v != null) { dots[k].setAttribute("cx", x); dots[k].setAttribute("cy", Y(v)); }
    });
    tip.replaceChildren(h("div", { class: "tooltip__time" }, new Date(ts[best] * 1000).toLocaleString(locale())),
      ...series.map((s, k) => h("div", { class: "tooltip__row" }, h("span", null, h("i", { style: `background:${s.c}` }), s.name), h("b", null, arrs[k][best] == null ? "—" : fmt(arrs[k][best])))));
    tip.hidden = false;
    tip.style.left = Math.min(ev.clientX + 14, innerWidth - tip.offsetWidth - 8) + "px";
    tip.style.top = Math.min(ev.clientY + 14, innerHeight - tip.offsetHeight - 8) + "px";
  };
  hit.addEventListener("mousemove", move);
  hit.addEventListener("mouseleave", () => { tip.hidden = true; cross.setAttribute("visibility", "hidden"); dots.forEach(d => d.setAttribute("visibility", "hidden")); });
  return el;
}
function legend(series) {
  return h("div", { class: "legend" }, series.map(s => h("span", { class: s.dashed ? "is-dashed" : null }, h("i", { style: `background:${s.c}` }), s.name)));
}

/* ---------------------------------------------------------------- autocomplete on any search input */
function attachSuggest(input, box, onPick) {
  let t, seq = 0, items = [], idx = -1;
  const close = () => { box.hidden = true; items = []; idx = -1; input.setAttribute("aria-expanded", "false"); };
  const pick = i => { const v = items[i].text; close(); onPick(v); };
  const paint = () => {
    box.replaceChildren(...items.map((it, i) => h("div", { class: "suggest__item" + (i === idx ? " is-active" : ""), role: "option", "aria-selected": String(i === idx),
      onmousedown: e => { e.preventDefault(); pick(i); } }, icon("search", 14), h("span", null, it.text), h("i", null, fmtNum(it.count)))));
    box.hidden = !items.length; input.setAttribute("aria-expanded", String(!!items.length));
  };
  input.setAttribute("aria-autocomplete", "list");
  input.addEventListener("input", () => {
    clearTimeout(t);
    t = setTimeout(async () => {
      const v = input.value, my = ++seq;
      if (v.trim().length < 2 || v.endsWith(" ")) return close();
      try { const r = await api("/api/suggest?q=" + encodeURIComponent(v)); if (my === seq) { items = r; idx = -1; paint(); } } catch { close(); }
    }, 130);
  });
  input.addEventListener("keydown", e => {
    if (!items.length) return;
    if (e.key === "ArrowDown") { idx = (idx + 1) % items.length; paint(); e.preventDefault(); }
    else if (e.key === "ArrowUp") { idx = (idx - 1 + items.length) % items.length; paint(); e.preventDefault(); }
    else if (e.key === "Enter" && idx >= 0) { e.preventDefault(); pick(idx); }
    else if (e.key === "Escape") close();
  });
  input.addEventListener("blur", () => setTimeout(close, 120));
  return { close, get open() { return items.length > 0; } };
}

/* ---------------------------------------------------------------- page chrome: header height, theme, version */
(function chrome() {
  const top = $(".masthead");
  if (top && window.ResizeObserver)
    new ResizeObserver(() => document.documentElement.style.setProperty("--mast-h", top.offsetHeight + "px")).observe(top);
  const t = store.get("theme");
  if (t) document.documentElement.dataset.theme = t;
  const btn = $("#theme-btn");
  const dark = () => (document.documentElement.dataset.theme || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light")) === "dark";
  const paint = () => { if (btn) { btn.replaceChildren(icon(dark() ? "sun" : "moon", 18)); btn.title = dark() ? T("Light theme") : T("Dark theme"); } };
  if (btn) btn.onclick = () => { const next = dark() ? "light" : "dark"; document.documentElement.dataset.theme = next; store.set("theme", next); paint(); };
  paint();
  const rb = $("#refresh-now"); if (rb) rb.replaceChildren(icon("refresh", 16));
  for (const el of $$("[data-icon]")) el.prepend(icon(el.dataset.icon, +(el.dataset.size || 16)));
})();

/* ---------------------------------------------------------------- auto-refresh: ONE selector in the header, off by default */
const autoRefresh = (() => {
  const sel = $("#auto-refresh"), btn = $("#refresh-now");
  let timer = null, handler = null, busyNow = false, last = 0;
  const every = () => { const v = +(store.get("autoRefresh") || 0); return [0, 10, 30, 60, 300].includes(v) ? v : 0; };
  function stamp() {
    if (btn) btn.title = T("Refresh now") + (last ? T` · updated ${new Date(last).toLocaleTimeString(locale())}` : "");
    if (sel) sel.title = every() ? T`Auto-refresh every ${sel.selectedOptions[0].text.replace(/^Auto: /, "")}` : T("Auto-refresh is off: data only changes when you click refresh");
  }
  async function run(manual) {
    if (!handler || busyNow) return;
    busyNow = true; if (btn) btn.classList.add("is-spinning");
    try { await handler({ manual: !!manual }); last = Date.now(); } catch {}
    finally { busyNow = false; if (btn) btn.classList.remove("is-spinning"); stamp(); }
  }
  function arm() {
    clearInterval(timer); timer = null;
    const s = every();
    if (sel) sel.value = String(s);
    document.documentElement.classList.toggle("auto-on", s > 0);
    if (s > 0 && handler) timer = setInterval(() => { if (!document.hidden) run(false); }, s * 1000);
    stamp();
  }
  if (sel) sel.onchange = () => { store.set("autoRefresh", sel.value); arm(); if (every()) run(false); };
  if (btn) btn.onclick = () => run(true);
  document.addEventListener("visibilitychange", () => { if (!document.hidden && every() && last && Date.now() - last > every() * 1000) run(false); });
  return { set(fn) { handler = fn; arm(); }, run, every, touch() { last = Date.now(); stamp(); } };
})();

/* ---------------------------------------------------------------- running version (number only) */
let APP_VERSION = null;
(async function showVersion() {
  const els = $$("[data-version]"); if (!els.length) return;
  try { APP_VERSION = await api("/api/version"); for (const el of els) el.textContent = "v" + APP_VERSION.version; } catch {}
})();
