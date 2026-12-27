#!/usr/bin/env node
// adapters/playwright_test_adapter/shim/playwright-cli.mjs
// Purpose: The `playwright-cli` command its skill names (a package of its own upstream, a call of
//   Playwright's `cli` command): the pinned Playwright's `playwright cli`.
// Used by: the playwright-test pack (manifest pack.adapter_tools),
//   tests/entries/test_playwright_test_browsers.py.
import { spawnSync } from "node:child_process";
import { join } from "node:path";

const r = spawnSync(process.execPath, [join(import.meta.dirname, "playwright.mjs"), "cli",
  ...process.argv.slice(2)], { stdio: "inherit" });
process.exit(r.status === null ? 1 : r.status);
