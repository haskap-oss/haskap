#!/usr/bin/env node
// adapters/playwright_test_adapter/shim/npx.mjs
// Purpose: The `npx` of a run: `npx playwright ...` (and `npx --no-install playwright`,
//   `playwright-cli`), as Playwright's skills and agents write it, runs the pinned Playwright
//   (shim/playwright.mjs) with nothing fetched. Anything else, another version of Playwright too,
//   is the computer's own npx, unchanged, where it has one.
// Used by: the playwright-test pack (manifest pack.adapter_tools),
//   tests/entries/test_playwright_test_browsers.py.
import { spawnSync } from "node:child_process";
import { existsSync, realpathSync } from "node:fs";
import { delimiter, join } from "node:path";

const FLAGS = new Set(["-y", "--yes", "-q", "--quiet", "--prefer-offline", "--offline", "--no",
  "--no-install"]);
// Each package npx may be asked for here, and what the pinned Playwright is called with for it.
const HERE = new Map([["playwright", []], ["playwright-cli", ["cli"]], ["@playwright/cli", ["cli"]]]
  .flatMap(([name, first]) => ["", "@latest"].map((v) => [name + v, first])));
HERE.set("playwright@1.64.1", []);

const argv = process.argv.slice(2);
let i = 0;
while (FLAGS.has(argv[i])) i++;
const given = HERE.has(argv[i]) ? [...HERE.get(argv[i]), ...argv.slice(i + 1)] : null;
if (given) {
  const r = spawnSync(process.execPath, [join(import.meta.dirname, "playwright.mjs"), ...given],
    { stdio: "inherit" });
  process.exit(r.status === null ? 1 : r.status);
}
// The next npx on PATH, this one left out.
const own = realpathSync(process.argv[1]);
const rest = (process.env.PATH || "").split(delimiter).filter((d) => {
  const f = join(d, "npx");
  return d && !(existsSync(f) && realpathSync(f) === own);
});
const names = process.platform === "win32" ? ["npx.cmd", "npx.exe"] : ["npx"];
const other = rest.flatMap((d) => names.map((n) => join(d, n))).find((f) => existsSync(f));
if (!other) {
  process.stderr.write(`npx: ${argv[i] || "that"} is not here; npx playwright is 1.64.1\n`);
  process.exit(127);
}
const r = spawnSync(other, argv, { stdio: "inherit", shell: process.platform === "win32",
  env: { ...process.env, PATH: rest.join(delimiter) } });
process.exit(r.status === null ? 1 : r.status);
