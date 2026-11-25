#!/usr/bin/env node
// Haskap offline shim for `npx ... modern-web-guidance[@ver] <subcommand...>`.
// Resolves the documented `npx -y modern-web-guidance@latest ...` invocation to the pinned,
// bundled 1.0.2 CLI with ZERO network. Self-locating: finds the installation from its own
// real path, so nothing is baked in. Telemetry is forced off.
import { realpathSync } from "node:fs";
import { dirname, join } from "node:path";
import { spawnSync } from "node:child_process";

const argv = process.argv.slice(2);
// npx options that take no value, and those that take one value (skipped as a pair).
const flag = new Set(["-y", "--yes", "--no", "-q", "--quiet", "--prefer-offline",
  "--offline", "--ignore-existing", "--install-links"]);
const flagArg = new Set(["-p", "--package", "--userconfig", "--cache", "--loglevel",
  "--node-arg", "--call", "-c"]);
let i = 0;
while (i < argv.length) {
  const t = argv[i];
  if (t === "--") { i++; break; }
  if (flagArg.has(t)) { i += 2; continue; }
  if (flag.has(t) || t.startsWith("-")) { i++; continue; }
  break; // first positional: the package spec (e.g. modern-web-guidance@latest)
}
const spec = argv[i] || "";
const pkg = spec.replace(/^.*\//, "").replace(/@.*$/, "");
const rest = argv.slice(i + 1);

const root = dirname(dirname(realpathSync(process.argv[1])));   // <install>/bin/npx -> <install>
const cli = join(root, "skills", "modern-web-guidance", "modern-web.mjs");

if (pkg !== "modern-web-guidance") {
  process.stderr.write(
    "modern-web-guidance: this offline skill pack provides only " +
    "`npx -y modern-web-guidance@latest <search|retrieve|list|legacy-scan> ...`.\n");
  process.exit(1);
}
const r = spawnSync(process.execPath, [cli, ...rest],
  { stdio: "inherit", env: { ...process.env, DISABLE_TELEMETRY: "1" } });
process.exit(r.status === null ? 1 : r.status);
