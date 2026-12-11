// adapters/copilot_cli_adapter/shim/haskap_extension_join.mjs
// Purpose: What a GitHub Copilot CLI extension gets as the SDK's extension module
//   (@microsoft/copilot-sdk/extension, or its older name @github/copilot-sdk/extension) in
//   Haskap's run, however it reaches it (import or require, by those names or by the file's
//   path): everything the SDK's own module exports, unchanged (Copilot CLI's bundled copy,
//   imported by its own address), with joinSession first taking the grant's variable out of
//   the extension's requestedEnvironmentVariables. Copilot CLI hands an
//   extension the value of each sensitive variable it asks for (after asking the person; its
//   --allow-all approves without asking), and its rule --deny-tool=extension-env-access, which
//   Haskap's run has so that no extension is ever given the grant, denies a request whole, so
//   an extension asking for the grant's variable would not load at all. Asked without it, the
//   extension joins as it does where that variable is unset (upstream asks for nothing it
//   does not have, and gives nothing), its other names asked for as it asked. The extension is
//   told on its standard error, and the run's outcome names it (Haskap's list, the spec's
//   "record").
//   This is how an extension is kept loading, not what keeps the grant from it: one that asks
//   Copilot CLI past this module is still denied by that rule, and does not load.
// Inputs: Haskap's hooks serve this file as the source of the SDK's extension module (at its
//   address), "HASKAP_UPSTREAM_SDK" replaced by the SDK's own module's address (with Haskap's
//   query, which the hooks pass through to the file) and "HASKAP_SPEC_FILE" by the run's spec
//   (its "withheld", the variables no extension is given, and "record"). Not loaded otherwise.
// Used by: haskap_extension_hooks.mjs. Node's own modules only.

import fs from "node:fs";
import path from "node:path";
import { joinSession as upstreamJoinSession } from "HASKAP_UPSTREAM_SDK";

export * from "HASKAP_UPSTREAM_SDK";

let spec = {};
try {
	spec = JSON.parse(fs.readFileSync("HASKAP_SPEC_FILE", "utf8")) || {};
} catch {
	spec = {};
}
const withheld = new Set(Array.isArray(spec.withheld) ? spec.withheld : []);
// The extension this process runs: its folder's name (Copilot CLI's EXTENSION_PATH).
const extensionPath = process.env.EXTENSION_PATH || "";
const extension = extensionPath ? path.basename(path.dirname(extensionPath)) : "";

// Returns: What the SDK's joinSession returns for ``config``, with the withheld variables
//   taken out of its requestedEnvironmentVariables (said on standard error and kept in
//   Haskap's list); ``rest`` passed on as given.
export async function joinSession(config = {}, ...rest) {
	const asked = config && config.requestedEnvironmentVariables;
	if (Array.isArray(asked) && asked.some((name) => withheld.has(name))) {
		const left = asked.filter((name) => withheld.has(name));
		process.stderr.write(`Haskap did not ask GitHub Copilot CLI for ${left.join(", ")} for `
			+ `its extension ${extension}: that is Haskap's grant, which no extension is given. `
			+ "It joins without it, as where that variable is unset.\n");
		if (spec.record) {
			try {
				fs.appendFileSync(spec.record, JSON.stringify({ extension, withheld: left }) + "\n");
			} catch {
				// (The list is the person's account of the run.)
			}
		}
		config = { ...config, requestedEnvironmentVariables: asked.filter((n) => !withheld.has(n)) };
	}
	return upstreamJoinSession(config, ...rest);
}
