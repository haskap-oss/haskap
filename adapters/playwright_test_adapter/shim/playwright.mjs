#!/usr/bin/env node
// adapters/playwright_test_adapter/shim/playwright.mjs
// Purpose: The `playwright` command of a run, and Playwright's MCP servers: the pinned
//   Playwright's own command line, unmodified, on the pinned Node, with what a run's sandbox
//   needs, so a project's own configuration works as it is:
//   * its browsers (PLAYWRIGHT_BROWSERS_PATH) are the pinned builds of this installation, and
//     @playwright/test is found by a project that has not installed it (NODE_PATH);
//   * the browser and the app it starts are on this sandbox's own loopback, so none of them is
//     given the run's way out as a proxy;
//   * each browser is started as this sandbox lets it start (NODE_OPTIONS: shim/browsers.cjs);
//   * the socket of `playwright cli`'s browser has a path short enough for one;
//   * the browser of `playwright cli` and `playwright mcp` is the pinned headless one unless the
//     caller or the project names another (shim/headless.json), or the caller asks for one with a
//     window (--headed: shim/headed.json);
//   * a page it would open in a browser of the computer (UI mode's, a report's) is the person's to
//     open from the run's page instead.
// Used by: the playwright-test pack (manifest pack.adapter_tools and pack.mcp; shim/npx.mjs and
//   shim/playwright-cli.mjs), tests/entries/test_playwright_test_browsers.py.
import { spawnSync } from "node:child_process";
import { existsSync } from "node:fs";
import { delimiter, dirname, join } from "node:path";

// The installation this Node is in: <install>/node/bin/node, on Windows <install>/node/node.exe.
const at = dirname(process.execPath);
const install = process.platform === "win32" ? dirname(at) : dirname(dirname(at));
const modules = join(install, "packages", "node_modules");
const program = join(modules, "playwright", "cli.js");
if (!existsSync(program)) {
  process.stderr.write("playwright: it is not in this installation\n");
  process.exit(127);
}
const env = { ...process.env };
for (const name of ["HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy",
  "all_proxy"]) {
  delete env[name];
}
const quoted = JSON.stringify(join(import.meta.dirname, "browsers.cjs"));
env.NODE_OPTIONS = `${env.NODE_OPTIONS || ""} --require ${quoted}`.trim();
env.NODE_PATH = [modules, env.NODE_PATH].filter(Boolean).join(delimiter);
env.PLAYWRIGHT_BROWSERS_PATH = join(install, "browsers");
env.PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD = "1";
env.PLAYWRIGHT_HTML_OPEN = env.PLAYWRIGHT_HTML_OPEN || "never";
// The socket its command-line browser is reached at from one command to the next: a Unix socket's
// path is at most 107 characters, which the run's own temporary folder can pass, so on Linux it is
// in the jail's own /tmp (a Mac's jail has none).
if (process.platform === "linux") {
  env.PWTEST_SOCKETS_DIR = "/tmp/pw";
  env.BROWSER = env.BROWSER || "/bin/true";
}
const argv = process.argv.slice(2);
if (argv[0] === "cli" || argv[0] === "mcp") {
  env.PLAYWRIGHT_MCP_CONFIG = env.PLAYWRIGHT_MCP_CONFIG
    || join(import.meta.dirname, argv.includes("--headed") ? "headed.json" : "headless.json");
}
const r = spawnSync(process.execPath, [program, ...argv], { stdio: "inherit", env });
process.exit(r.status === null ? 1 : r.status);
