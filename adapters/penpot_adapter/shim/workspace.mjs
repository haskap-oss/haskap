// adapters/penpot_adapter/shim/workspace.mjs
// Purpose: The browser that keeps the run's design file open in Penpot's workspace, as a
//   person's browser would (a service of Penpot's stack, run by Node in Penpot's own exporter
//   image with the Chromium and Playwright that image carries for Penpot's own exports, on
//   the stack's private network). Penpot's workspace starts its bundled MCP plugin for an
//   account with MCP turned on, and the plugin connects to Penpot's MCP server: that open
//   workspace is what Penpot's MCP tools act in. It leaves "connected" in the state folder
//   once the plugin says it is connected, and keeps the page open (and opens it again if it
//   is closed or crashes) until the stack is torn down.
// Used by: adapters/penpot_adapter/manifest.yaml (sandbox.stack.steps "workspace").
//
//   node workspace.mjs STATE_DIR

import { createRequire } from "node:module";
import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const STATE = process.argv[2];
const require = createRequire("/opt/penpot/exporter/package.json");
const { chromium } = require("playwright");
const session = JSON.parse(readFileSync(join(STATE, "session.json"), "utf8"));

// The exporter's own browser flags (exporter/src/app/browser.cljs).
const browser = await chromium.launch({
  args: ["--allow-insecure-localhost", "--font-render-hinting=none"] });
const ctx = await browser.newContext({ viewport: { width: 1920, height: 1080 } });
await ctx.addCookies([{ name: "auth-token", value: session.cookie, domain: "localhost",
                        path: "/", httpOnly: true }]);

async function open() {
  const page = await ctx.newPage();
  page.on("console", (m) => {
    const text = m.text();
    if (/MCP STATUS/.test(text)) {
      console.log(text.replace(/%c/g, "").slice(0, 200));
      if (/status="connected"/.test(text)) writeFileSync(join(STATE, "connected"), "yes\n");
    }
  });
  page.on("pageerror", (e) => console.log("page error:", String(e).slice(0, 300)));
  page.on("crash", () => { console.log("the page crashed; opening it again"); reopen(); });
  page.on("close", () => { if (!closing) reopen(); });
  await page.goto(session.url);
  return page;
}

let closing = false;
let opening = null;
function reopen() {
  if (closing || opening) return;
  opening = open().catch((e) => console.log("could not open it again:", String(e)))
    .finally(() => { opening = null; });
}

process.on("SIGTERM", async () => { closing = true; await browser.close(); process.exit(0); });
await open();
console.log("opened", session.url);
setInterval(() => {}, 1 << 30);
