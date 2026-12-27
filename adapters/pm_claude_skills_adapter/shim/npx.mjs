#!/usr/bin/env node
// adapters/pm_claude_skills_adapter/shim/npx.mjs
// Purpose: The `npx` of a run: `npx pm-claude-skills ...`, as the library's skills, commands and
//   documents write it, runs its pinned CLI (shim/pm_claude_skills.mjs) with nothing fetched.
//   Anything else is npm's own npx, unchanged.
// Used by: the pm-claude-skills pack (manifest pack.adapter_tools),
//   tests/entries/test_pm_claude_skills.py.
import { spawnSync } from "node:child_process";
import { existsSync } from "node:fs";
import { dirname, join } from "node:path";

const FLAGS = new Set(["-y", "--yes", "-q", "--quiet", "--prefer-offline", "--offline", "--no"]);
const PACKAGE = /^pm-claude-skills(@[\w.^~-]+)?$/;

// Returns: The CLI's arguments when npx line ``argv`` names its package, else null.
function mine(argv) {
  let i = 0;
  while (FLAGS.has(argv[i])) i++;
  return PACKAGE.test(argv[i] || "") ? argv.slice(i + 1) : null;
}

const argv = process.argv.slice(2);
const given = mine(argv);
const at = dirname(process.execPath);
// npm beside the Node this runs on: lib/node_modules on Linux and macOS, bin's own on Windows.
const npm = [join(at, "..", "lib", "node_modules", "npm"), join(at, "node_modules", "npm")]
  .find((d) => existsSync(d)) || "";
if (!given && !npm) {
  process.stderr.write("npx: npm is not in this installation\n");
  process.exit(127);
}
const run = given ? [join(import.meta.dirname, "pm_claude_skills.mjs"), ...given]
  : [join(npm, "bin", "npx-cli.js"), ...argv];
const r = spawnSync(process.execPath, run, { stdio: "inherit" });
process.exit(r.status === null ? 1 : r.status);
