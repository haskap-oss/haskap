#!/usr/bin/env node
// adapters/claude_seo_adapter/shim/npx.mjs
// Haskap's npx for claude-seo: its scripts/unlighthouse_run.py runs `npx --yes --package
// unlighthouse@0.13.5 unlighthouse-ci ...`, its skills name `npx lighthouse@latest <url>`, and its
// Ahrefs and Firecrawl extensions start `npx --yes --package=@ahrefs/mcp@0.0.11 mcp` and
// `npx -y firecrawl-mcp@3.11.0`: each of those runs the copy pinned in this installation
// (node-packages/, by the lockfile's integrity hashes), with nothing fetched. Anything else is npm's
// own npx, unchanged (npm is in node/lib/node_modules, or on Windows, where Node's zip is unpacked
// into node/bin, in node/bin/node_modules). Lighthouse finds its browser by CHROME_PATH: the pinned
// one (bin/chrome) unless the caller names another. Self-locating: <install>/bin/npx -> <install>.
import { realpathSync } from "node:fs";
import { dirname, join } from "node:path";
import { spawnSync } from "node:child_process";

const root = dirname(dirname(realpathSync(process.argv[1])));
const modules = join(root, "node-packages", "node_modules");
// package: [the pinned version, {command: its program in node-packages/node_modules}]; the first
// command is the one `npx <package>` runs.
const PINNED = {
  "unlighthouse": ["0.13.5", { "unlighthouse": "unlighthouse/bin/unlighthouse.cjs",
    "unlighthouse-ci": "unlighthouse/bin/unlighthouse-ci.cjs" }],
  "lighthouse": ["13.9.0", { "lighthouse": "lighthouse/cli/index.js" }],
  "@ahrefs/mcp": ["0.0.11", { "mcp": "@ahrefs/mcp/build/index.js" }],
  "firecrawl-mcp": ["3.11.0", { "firecrawl-mcp": "firecrawl-mcp/dist/index.js" }],
};
const argv = process.argv.slice(2);
// npx's flags that take no value; with --call (-c) or any other flag it is npm's own npx.
const flags = new Set(["-y", "--yes", "-q", "--quiet", "--prefer-offline", "--offline"]);

// Returns: [the package spec, the command it names or "", the command's arguments] of an npx line
//   for one package, or null for a line only npm's own npx reads.
function parsed(args) {
  let spec = "";
  let i = 0;
  for (; i < args.length; i++) {
    const a = args[i];
    if (a === "--") { i++; break; }
    if (a === "-p" || a === "--package") { if (spec) return null; spec = args[++i] || ""; continue; }
    if (a.startsWith("--package=")) { if (spec) return null; spec = a.slice(10); continue; }
    if (flags.has(a)) continue;
    if (a.startsWith("-")) return null;
    break;
  }
  if (spec) return [spec, args[i] || "", args.slice(i + 1)];
  return args[i] ? [args[i], "", args.slice(i + 1)] : null;
}

// Returns: The pinned program of ``spec``'s package for ``command``, or "" when it is not pinned here.
function program(spec, command) {
  const at = spec.lastIndexOf("@");
  const pinned = PINNED[at > 0 ? spec.slice(0, at) : spec];
  if (!pinned || !["", "latest", pinned[0]].includes(at > 0 ? spec.slice(at + 1) : "")) return "";
  return pinned[1][command || Object.keys(pinned[1])[0]] || "";
}

const line = parsed(argv);
const found = line ? program(line[0], line[1]) : "";
const npm = process.platform === "win32" ? join(root, "node", "bin", "node_modules", "npm")
  : join(root, "node", "lib", "node_modules", "npm");
const env = { CHROME_PATH: process.env.PUPPETEER_EXECUTABLE_PATH || join(root, "bin", "chrome"),
  ...process.env };
const r = spawnSync(process.execPath, found ? [join(modules, found), ...line[2]]
  : [join(npm, "bin", "npx-cli.js"), ...argv], { stdio: "inherit", ...(found ? { env } : {}) });
process.exit(r.status === null ? 1 : r.status);
