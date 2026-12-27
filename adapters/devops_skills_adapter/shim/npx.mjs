#!/usr/bin/env node
// adapters/devops_skills_adapter/shim/npx.mjs
// Purpose: The `npx` its host, its plugins' hooks and its commands run: `npx protect-mcp@0.32.4 ...`
//   (protect-mcp's and review-agent-governance's hooks/evaluate.sh and sign.sh) and `npx
//   @veritasacta/verify@0.11.1 ...` (their audit commands, signed-audit-trails) run the copies pinned
//   in the pack's installation (node-packages/, by the lockfile's integrity hashes), with nothing
//   fetched. Anything else is npm's own npx, unchanged.
// Used by: the devops-skills pack (manifest pack.adapter_tools), tests/entries/test_devops_skills_pack.py.
import { existsSync } from "node:fs";
import { dirname, join } from "node:path";
import { spawnSync } from "node:child_process";

// The pack's installation (manifest pack.env).
const root = process.env.DEVOPS_SKILLS_INSTALL || "";
// package: [its pinned version, {command: its program in node-packages/node_modules}]; the first
// command is the one `npx <package>` runs.
const PINNED = {
  "protect-mcp": ["0.32.4", { "protect-mcp": "protect-mcp/dist/cli.js" }],
  "@veritasacta/verify": ["0.11.1", { "verify": "@veritasacta/verify/cli.js",
    "verify-artifact": "@veritasacta/verify/cli.js" }],
};
const FLAGS = new Set(["-y", "--yes", "-q", "--quiet", "--prefer-offline", "--offline", "--no"]);

// Returns: [the pinned program, its arguments] an npx line names, or null for npm's own npx.
function pinned(argv) {
  let spec = "";
  let i = 0;
  for (; i < argv.length; i++) {
    const a = argv[i];
    if (a === "--") { i++; break; }
    if (a === "-p" || a === "--package") { if (spec) return null; spec = argv[++i] || ""; continue; }
    if (a.startsWith("--package=")) { if (spec) return null; spec = a.slice(10); continue; }
    if (FLAGS.has(a)) continue;
    if (a.startsWith("-")) return null;
    break;
  }
  let command = "";
  if (spec) command = argv[i++] || "";
  else spec = argv[i++] || "";
  const at = spec.lastIndexOf("@");
  const [version, programs] = PINNED[at > 0 ? spec.slice(0, at) : spec] || [];
  if (!version || !["", "latest", version].includes(at > 0 ? spec.slice(at + 1) : "")) return null;
  const file = programs[command || Object.keys(programs)[0]];
  return file ? [join(root, "node-packages", "node_modules", file), argv.slice(i)] : null;
}

const argv = process.argv.slice(2);
const found = pinned(argv);
// npm beside the Node this runs on: lib/node_modules on Linux and macOS, bin's own on Windows.
const at = dirname(process.execPath);
const npm = [join(at, "..", "lib", "node_modules", "npm"), join(at, "node_modules", "npm")]
  .find((d) => existsSync(d)) || "";
if (!found && !npm) {
  process.stderr.write("npx: npm is not in this installation\n");
  process.exit(127);
}
const run = found ? [found[0], ...found[1]] : [join(npm, "bin", "npx-cli.js"), ...argv];
const r = spawnSync(process.execPath, run, { stdio: "inherit" });
process.exit(r.status === null ? 1 : r.status);
