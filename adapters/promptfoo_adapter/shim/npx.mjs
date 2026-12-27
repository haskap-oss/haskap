#!/usr/bin/env node
// adapters/promptfoo_adapter/shim/npx.mjs
// Purpose: The `npx` of its agent mode's shell: `npx promptfoo ...` and `npx promptfoo@latest ...`,
//   as promptfoo's skills write it, run the pinned promptfoo (shim/promptfoo.mjs) with nothing
//   fetched. Anything else, another version of promptfoo too, is the computer's own npx, unchanged,
//   where it has one.
// Used by: the promptfoo entry's agent mode (manifest pack.adapter_tools),
//   tests/entries/test_promptfoo_skills.py.
import { spawnSync } from "node:child_process";
import { existsSync, realpathSync } from "node:fs";
import { delimiter, join } from "node:path";

const FLAGS = new Set(["-y", "--yes", "-q", "--quiet", "--prefer-offline", "--offline", "--no"]);
const HERE = new Set(["promptfoo", "promptfoo@latest", "promptfoo@0.125.1"]);

const argv = process.argv.slice(2);
let i = 0;
while (FLAGS.has(argv[i])) i++;
const given = HERE.has(argv[i]) ? argv.slice(i + 1) : null;
if (given) {
  const r = spawnSync(process.execPath, [join(import.meta.dirname, "promptfoo.mjs"), ...given],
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
  process.stderr.write(`npx: ${argv[i] || "that"} is not here; npx promptfoo is 0.125.1\n`);
  process.exit(127);
}
const r = spawnSync(other, argv, { stdio: "inherit", shell: process.platform === "win32",
  env: { ...process.env, PATH: rest.join(delimiter) } });
process.exit(r.status === null ? 1 : r.status);
