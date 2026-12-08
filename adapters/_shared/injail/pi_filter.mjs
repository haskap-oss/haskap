// adapters/_shared/injail/pi_filter.mjs
// Purpose: What a pi package entry with filters loads from the package's folder, computed by
//   pi's own code: the pinned pi's DefaultPackageManager.collectPackageResources
//   (dist/core/package-manager.js, with its own minimatch, ignore and Node's globSync), the step
//   pi's settings take for a package entry with filters. So brace, bracket and extglob patterns,
//   manifest glob entries and ignore files come out exactly as pi has them.
// Usage: node pi_filter.mjs <package-manager.js path> <package folder> <filter JSON>
// Prints: {"extensions": [file], "skills": [file], "prompts": [file], "themes": [file]}, the
//   enabled files in pi's order. Reads only (no install, no settings written).
// Used by: injail/pi_filter.py (resolve_with_pi).

import { pathToFileURL } from "node:url";

const [, , managerPath, root, filterJson] = process.argv;
const { DefaultPackageManager } = await import(pathToFileURL(managerPath).href);
const filter = JSON.parse(filterJson);
// (Its settings are never read on this path: collectPackageResources takes the filter given.)
const pm = new DefaultPackageManager({ cwd: root, agentDir: root, settingsManager: undefined });
const acc = { extensions: new Map(), skills: new Map(), prompts: new Map(), themes: new Map() };
pm.collectPackageResources(root, acc, filter, { source: "local", scope: "project", origin: "package" });
const out = {};
for (const [kind, map] of Object.entries(acc)) {
	out[kind] = [...map].filter(([, v]) => v.enabled).map(([p]) => p);
}
process.stdout.write(JSON.stringify(out));
