#!/usr/bin/env node
// adapters/pm_claude_skills_adapter/shim/serve.mjs
// Purpose: Its `serve` command in a run: its own server (org/server.mjs of its pinned source), with
//   its playground, its API, your own skills and its review sessions. Its playground is built first,
//   as its release is (web/build-skills.mjs writes the skills it shows), in a copy in the run's
//   scratch, since its library is read-only. In that copy its analytics are off, by its own switch
//   (web/nav.js: ANALYTICS_CODE), and its service worker is not put in the person's browser: it
//   would stay at this address after the run and answer for the next app opened there.
//   Your own skills are read from private-skills/ where it is started (--private: another folder),
//   and its review sessions are kept for later runs. `serve --bundle` is not this: it runs as it is.
// Used by: shim/pm_claude_skills.mjs (`pm-claude-skills serve`), ../runner.py (entry point
//   ``library``), tests/entries/test_pm_claude_skills.py.
//
//   node serve.mjs [--port N] [--private DIR] [--sessions-data DIR]
import { spawn, spawnSync } from "node:child_process";
import { cpSync, mkdtempSync, readFileSync, readdirSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

// The folder your own skills are in unless --private names another (its own is in its library).
const PRIVATE = "private-skills";
// What is copied: its server's folder is where its file really is, and its build writes in web/.
const COPIED = ["org", "web"];
// What is changed in the copy of web/nav.js.
const CHANGES = [
  ["var ANALYTICS_CODE = 'mohitagw';", "var ANALYTICS_CODE = '';"],
  ["if (!('serviceWorker' in navigator) ||", "if (true || !('serviceWorker' in navigator) ||"],
];

// Returns: A folder with its library, its playground built, that its server serves.
export function build(source) {
  const root = mkdtempSync(join(process.env.TMPDIR || tmpdir(), "pm-skills-serve-"));
  for (const name of readdirSync(source)) {
    if (COPIED.includes(name)) cpSync(join(source, name), join(root, name), { recursive: true });
    else symlinkSync(join(source, name), join(root, name));
  }
  const nav = join(root, "web", "nav.js");
  let text = readFileSync(nav, "utf8");
  for (const [was, is] of CHANGES) {
    if (!text.includes(was)) throw new Error("its playground is not the pinned one");
    text = text.replace(was, is);
  }
  writeFileSync(nav, text);
  const made = spawnSync(process.execPath, [join(root, "web", "build-skills.mjs")],
    { stdio: ["ignore", "ignore", "pipe"], encoding: "utf8" });
  if (made.status !== 0) throw new Error(`its playground could not be built: ${made.stderr}`);
  return root;
}

// Runs its server with ``args`` until it ends, and ends with it.
export function serve(source, args) {
  const root = build(source);
  const kept = process.env.PM_SKILLS_HOME;
  const more = kept && !args.includes("--sessions-data") ? ["--sessions-data", join(kept, "sessions")] : [];
  if (!args.includes("--private")) more.push("--private", PRIVATE);
  const child = spawn(process.execPath, [join(root, "org", "server.mjs"), ...args, ...more],
    { stdio: "inherit" });
  for (const s of ["SIGTERM", "SIGINT"]) process.on(s, () => child.kill(s));
  child.on("exit", (code) => process.exit(code || 0));
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  serve(process.env.PM_SKILLS_SOURCE, process.argv.slice(2));
}
