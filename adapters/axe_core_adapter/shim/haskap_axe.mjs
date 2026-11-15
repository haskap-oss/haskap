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
// Each page in LIST is a file of the root folder, opened as a file (file://), or a public
// web address (http:// or https://). Without --web, nothing is fetched from the network: a
// request off this computer is refused. With --web (the entry's public-web way out,
// harness.runtime.netjail), a page and what it loads may come from the public web, every
// connection checked, counted and recorded by Haskap's gate. Exit codes: 0 every page was
// checked; 2 some could not be; 3 none could; 4 there was no page to check.

import { readFileSync, writeFileSync } from "node:fs";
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
        page.on("request", r => (r.url().startsWith("file:") || r.url().startsWith("data:")
          ? r.continue() : r.abort()));
      }
      const address = /^https?:\/\//.test(rel) ? rel : pathToFileURL(resolve(args.root, rel)).href;
      await page.goto(address, { waitUntil: "load", timeout: PAGE_MS });
      await page.addScriptTag({ path: args.axe });
      const got = await page.evaluate(async () => await window.axe.run(document));
      checked.push({ page: rel, url: got.url, violations: got.violations.length,
        passes: got.passes.length, incomplete: got.incomplete.length,
        engine: got.testEngine, results: got.violations });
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
}
writeFileSync(join(args.out, "axe-results.json"), JSON.stringify({ pages: checked }, null, 1));
writeFileSync(join(args.out, "findings.sarif.json"), JSON.stringify({
  version: "2.1.0", $schema: "https://json.schemastore.org/sarif-2.1.0.json",
  runs: [{ tool: { driver: { name: "axe-core", informationUri: "https://github.com/dequelabs/axe-core",
    version: checked.find(c => c.engine)?.engine?.version || "", rules: [...rules.values()] } },
  results }],
}, null, 1));
exit(failed === 0 ? 0 : failed < pages.length ? 2 : 3);
