#!/usr/bin/env node
/* README screenshots from the demo (synthetic data, no network).
   Needs: Node + Playwright with Chromium (npm i playwright && npx playwright install chromium) and the Python requirements.
   Run from the repository root:  node docs/screenshots.js  [--python path/to/python] [--wait 200]
   It starts `app.py --demo` on 127.0.0.1:8090 with a throw-away data dir, waits until the demo has indexed --wait torrents,
   writes docs/img/*.png (2x) and prints any console error of the pages. */
"use strict";
const { chromium, devices } = require("playwright");
const { spawn } = require("child_process");
const fs = require("fs"), os = require("os"), path = require("path");

const arg = (k, d) => { const i = process.argv.indexOf(k); return i > 0 ? process.argv[i + 1] : d; };
const ROOT = path.resolve(__dirname, ".."), OUT = path.join(ROOT, "docs", "img");
const PY = arg("--python", "python3"), WANT = +arg("--wait", 200), PORT = 8090, BASE = `http://127.0.0.1:${PORT}`;
const sleep = ms => new Promise(r => setTimeout(r, ms));

async function stats() {
  try { return await (await fetch(BASE + "/api/stats")).json(); } catch { return null; }
}

(async () => {
  fs.mkdirSync(OUT, { recursive: true });
  const data = fs.mkdtempSync(path.join(os.tmpdir(), "dhts-demo-"));
  const srv = spawn(PY, ["app.py", "--demo", "--port", String(PORT), "--data-dir", data], { cwd: ROOT, stdio: ["ignore", "ignore", "inherit"] });
  const errors = [];
  try {
    for (let t = 0; ; t += 5) {                      // wait for the demo to fill the catalogue (and the history)
      const st = await stats();
      const n = st && st.analytics && st.analytics.torrents;
      if (n >= WANT) break;
      if (t > 900) throw new Error("the demo did not reach " + WANT + " torrents");
      if (t % 30 === 0) console.log(`waiting for the demo: ${n || 0} / ${WANT} torrents`);
      await sleep(5000);
    }
    const browser = await chromium.launch();
    const shot = async (name, url, opts = {}) => {
      const ctx = await browser.newContext(opts.device ? { ...devices[opts.device], colorScheme: opts.scheme || "light" }
        : { viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2, colorScheme: opts.scheme || "light" });
      const page = await ctx.newPage();
      page.on("console", m => { if (m.type() === "error") errors.push(`${name}: ${m.text()}`); });
      page.on("pageerror", e => errors.push(`${name}: ${e.message}`));
      await page.goto(BASE + url, { waitUntil: "networkidle" });
      if (opts.before) await opts.before(page);
      await page.waitForTimeout(700);
      await page.screenshot({ path: path.join(OUT, name + ".png"), fullPage: !!opts.full });
      console.log("wrote docs/img/" + name + ".png");
      await ctx.close();
    };
    const top = await (await fetch(BASE + "/api/search?q=&sort=seeders&per_page=1&facets=0")).json();
    const ih = top.results && top.results[0] && top.results[0].ih;

    await shot("home", "/");
    await shot("browse", "/", { before: p => p.evaluate(() => scrollTo(0, document.querySelector(".cat-grid").getBoundingClientRect().top + scrollY - 180)) });
    await shot("results", "/?q=linux", { before: p => p.click(".hit .hit__toggle") });
    if (ih) await shot("torrent", "/torrent/" + ih);
    await shot("stats", "/#stats");
    await shot("dark", "/?q=open+movie", { scheme: "dark" });
    await shot("mobile", "/", { device: "iPhone 13" });
    await shot("admin", "/#admin", {
      before: async p => {
        await p.fill("#adm-login input[type=password]", "admin");
        await p.press("#adm-login input[type=password]", "Enter");
        await p.waitForSelector(".console", { timeout: 10000 });
        await p.waitForTimeout(1500);
      },
    });
    await browser.close();
  } finally {
    srv.kill("SIGTERM");
    await sleep(1500);
    fs.rmSync(data, { recursive: true, force: true });
  }
  if (errors.length) { console.log("console errors:\n  " + errors.join("\n  ")); process.exitCode = 1; }
  else console.log("no console errors");
})().catch(e => { console.error(e); process.exit(1); });
