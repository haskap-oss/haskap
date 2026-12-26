// adapters/axe_core_adapter/shim/haskap_axe.mjs
// Purpose: Checks pages for accessibility with axe-core, unmodified: opens each page in the
//   pinned Chrome Headless Shell through Puppeteer (puppeteer-core, its pinned release: it
//   downloads no browser), injects axe-core's own axe.min.js and runs axe.run() as its
//   documentation shows, then writes what it found: axe's own results (axe-results.json) and
//   each violation as a SARIF 2.1.0 result (findings.sarif.json): one per rule and page, its
//   level from axe's impact (critical and serious: error; moderate: warning; minor: note),
//   located by its page and the first element's selector.
// Used by: adapters/axe_core_adapter/runner.py (run inside the entry's jail on the pinned Node:
//   node haskap_axe.mjs --pages LIST --root DIR --axe FILE --browser FILE --out DIR
//   [--web 1]).
//
// Each page in LIST is a file of the root folder, served by a static server of its own on this
// jail's loopback (so a page's root-relative links and assets load as on its site), or a public
// web address (http:// or https://). Without --web, nothing is fetched from the network: a
// request off this computer is refused. With --web (the entry's public-web way out,
// harness.platform.linux.netjail), a page and what it loads may come from the public web, every
// connection checked, counted and recorded by Haskap's gate. Exit codes: 0 every page was
// checked; 2 some could not be; 3 none could; 4 there was no page to check.

import { existsSync, readFileSync, statSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { extname, normalize, sep } from "node:path";
import { createRequire } from "node:module";
import { join, resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { argv, exit } from "node:process";

const args = {};
for (let i = 2; i < argv.length; i += 2) args[argv[i].replace(/^--/, "")] = argv[i + 1];
const require = createRequire(join(resolve(args.modules), "package.json"));
const puppeteer = require("puppeteer-core");
const LEVEL = { critical: "error", serious: "error", moderate: "warning", minor: "note" };
const PAGE_MS = 60000;

const pages = JSON.parse(readFileSync(args.pages, "utf8"));
if (!pages.length) exit(4);
// Says the step it is at, for the run's live graph (the manifest's signals).
const say = words => console.log(`Haskap: ${words}`);
say(`pages to check: ${pages.length}`);
// axe.run's own options and context (the task's): runOnly tags or rules, rules turned on or
// off, include and exclude selectors, resultTypes, iframes; its locale; and the project's own
// axe.configure() calls (configure: its rules and checks, a JSON object or a script).
const options = args.options ? JSON.parse(readFileSync(args.options, "utf8")) : {};
const TYPES = { ".html": "text/html", ".htm": "text/html", ".css": "text/css",
  ".js": "text/javascript", ".mjs": "text/javascript", ".json": "application/json",
  ".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
  ".gif": "image/gif", ".webp": "image/webp", ".ico": "image/x-icon", ".woff2": "font/woff2",
  ".woff": "font/woff", ".ttf": "font/ttf", ".txt": "text/plain" };
// The root folder served on loopback (only its own files: nothing outside it).
const root = resolve(args.root);
const server = createServer((req, res) => {
  const rel = normalize(decodeURIComponent((req.url || "/").split("?")[0])).replace(/^([/\\])+/, "");
  let file = resolve(root, rel);
  if (file !== root && !file.startsWith(root + sep)) { res.writeHead(403); res.end(); return; }
  if (existsSync(file) && statSync(file).isDirectory()) file = join(file, "index.html");
  if (!existsSync(file)) { res.writeHead(404); res.end(); return; }
  res.writeHead(200, { "content-type": TYPES[extname(file).toLowerCase()] || "application/octet-stream" });
  res.end(readFileSync(file));
});
await new Promise(ok => server.listen(0, "127.0.0.1", ok));
const SERVED = `http://127.0.0.1:${server.address().port}/`;
const browser = await puppeteer.launch({
  executablePath: args.browser, headless: "shell", pipe: true,
  // Chrome's own sandbox needs a user namespace the jail cannot give; the jail confines it.
  args: ["--no-sandbox", "--disable-gpu", "--no-first-run", "--no-default-browser-check"],
});
const checked = [];
const rules = new Map();
const results = [];
let failed = 0;
try {
  for (const rel of pages) {
    const page = await browser.newPage();
    try {
      if (!args.web) {
        // Only the page's own files: any request off this computer is refused.
        await page.setRequestInterception(true);
        page.on("request", r => (r.url().startsWith(SERVED) || r.url().startsWith("data:")
          ? r.continue() : r.abort()));
      }
      const address = /^https?:\/\//.test(rel) ? rel
        : SERVED + rel.split(sep).map(encodeURIComponent).join("/");
      say(`opening ${rel}`);
      await page.goto(address, { waitUntil: "load", timeout: PAGE_MS });
      await page.addScriptTag({ path: args.axe });
      // The project's own rules and checks, in the order the task names them: an object
      // given to axe.configure(), or a script of its own run after axe-core.
      for (const c of options.configure || []) {
        if (c.script) await page.addScriptTag({ path: c.script });
        else await page.evaluate((config) => window.axe.configure(config), c.config);
      }
      say(`running axe's rules on ${rel}`);
      const got = await page.evaluate(async (o) => {
        if (o.locale) window.axe.configure({ locale: o.locale });
        return await window.axe.run(o.context || document, o.run || {});
      }, options);
      checked.push({ page: rel, url: got.url, violations: got.violations.length,
        passes: got.passes.length, incomplete: got.incomplete.length,
        engine: got.testEngine, results: got.violations,
        // What axe could not decide alone: each to be reviewed by a person.
        needs_review: got.incomplete });
      for (const v of got.violations) {
        rules.set(v.id, { id: v.id, shortDescription: { text: v.help },
          helpUri: v.helpUrl, properties: { tags: v.tags } });
        const node = v.nodes[0] || {};
        results.push({
          ruleId: v.id, level: LEVEL[v.impact] || "warning",
          message: { text: `${v.help} (${v.nodes.length} element${v.nodes.length === 1 ? "" : "s"}` +
            (node.target ? `, first: ${node.target.join(" ")}` : "") + ")" },
          locations: [{ physicalLocation: { artifactLocation: { uri: rel } },
            logicalLocations: node.target ? [{ fullyQualifiedName: node.target.join(" ") }] : [] }],
          properties: { impact: v.impact, elements: v.nodes.length },
        });
      }
    } catch (err) {
      failed += 1;
      checked.push({ page: rel, error: String(err && err.message || err).slice(0, 400) });
    } finally {
      await page.close().catch(() => {});
    }
  }
} finally {
  await browser.close().catch(() => {});
  server.close();
}
writeFileSync(join(args.out, "axe-results.json"), JSON.stringify({ pages: checked }, null, 1));
writeFileSync(join(args.out, "findings.sarif.json"), JSON.stringify({
  version: "2.1.0", $schema: "https://json.schemastore.org/sarif-2.1.0.json",
  runs: [{ tool: { driver: { name: "axe-core", informationUri: "https://github.com/dequelabs/axe-core",
    version: checked.find(c => c.engine)?.engine?.version || "", rules: [...rules.values()] } },
  results }],
}, null, 1));
exit(failed === 0 ? 0 : failed < pages.length ? 2 : 3);
