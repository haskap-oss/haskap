#!/usr/bin/env node
// Haskap's npx for Agent Skills: its accessibility audit (skills/accessibility-engineering/
// scripts/audit-a11y.sh) runs `npx --yes @axe-core/cli@4.13.0 ...` and `npx --yes pa11y@9.1.1 ...`,
// and its browser testing skill names `npx -y chrome-devtools-mcp@latest`: each of those runs the
// copy pinned in this installation (node-packages/, by the lockfile's integrity hashes), offline.
// Anything else is npm's own npx, unchanged (in node/lib/node_modules, or on Windows, where Node's
// zip is unpacked into node/bin, node/bin/node_modules). Self-locating: <install>/bin/npx ->
// <install>.
import { realpathSync } from "node:fs";
import { dirname, join } from "node:path";
import { spawnSync } from "node:child_process";

const root = dirname(dirname(realpathSync(process.argv[1])));
const modules = join(root, "node-packages", "node_modules");
// name: [the pinned version, its program in node-packages/node_modules].
const PINNED = {
  "@axe-core/cli": ["4.13.0", "@axe-core/cli/dist/src/bin/cli.js"],
  "pa11y": ["9.1.1", "pa11y/bin/pa11y.js"],
  "chrome-devtools-mcp": ["1.16.0",
    "chrome-devtools-mcp/out/Default/gen/src/bin/chrome-devtools-mcp.js"],
};
const argv = process.argv.slice(2);
// npx's flags that take no value; with --package, -p or --call (-c) it is npm's own npx.
const flags = new Set(["-y", "--yes", "--no", "-q", "--quiet", "--prefer-offline", "--offline",
  "--ignore-existing", "--install-links"]);
let i = 0;
let own = false;
while (i < argv.length) {
  const a = argv[i];
  if (a === "--") { i++; break; }
  if (["-p", "--package", "-c", "--call"].includes(a.split("=")[0])) { own = true; break; }
  if (flags.has(a) || a.startsWith("--")) { i++; continue; }
  break;
}
const spec = own ? "" : (argv[i] || "");
const at = spec.lastIndexOf("@");
const name = at > 0 ? spec.slice(0, at) : spec;
const version = at > 0 ? spec.slice(at + 1) : "";
const pinned = PINNED[name];
let r;
if (pinned && ["", "latest", pinned[0]].includes(version)) {
  r = spawnSync(process.execPath, [join(modules, pinned[1]), ...argv.slice(i + 1)],
    { stdio: "inherit" });
} else {
  const npm = process.platform === "win32" ? join(root, "node", "bin", "node_modules", "npm")
    : join(root, "node", "lib", "node_modules", "npm");
  r = spawnSync(process.execPath, [join(npm, "bin", "npx-cli.js"), ...argv],
    { stdio: "inherit" });
}
process.exit(r.status === null ? 1 : r.status);
