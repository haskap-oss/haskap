// adapters/copilot_cli_adapter/shim/haskap_extension_bootstrap.mjs
// Purpose: Haskap's start of a GitHub Copilot CLI extension's process. The pinned Copilot CLI
//   runs each extension in a process of its own: itself started again, from its native runtime
//   (prebuilds/<platform>/runtime.node), as `copilot <its package>/preloads/
//   extension_bootstrap.mjs`, which its index.js imports (resolveBootstrapPath: the file of that
//   name in its own package's preloads folder) and which imports the extension's file
//   (EXTENSION_PATH), with the SDK it gives extensions resolved to its own copy
//   (COPILOT_SDK_PATH); none of the grant's variable (its provider's variables are left out
//   of an extension's environment), its NODE_OPTIONS ignored (a single-executable build that
//   reads none). Haskap's run reads a stub of Haskap's in that file's place (LaunchPlan
//   .swapped, written by adapters/copilot_cli_adapter/extensions.py), which calls start():
//   * first, the process starts itself again in a Landlock domain of its own (process.execve
//     into injail/tool_shell.py, which confines it and starts the same program again with the
//     same arguments: the same process, so Copilot CLI's own check that the extension's parent
//     is the CLI still holds), so neither the extension nor anything it starts can read the
//     CLI's environment or memory (the grant) through /proc; where the kernel cannot confine,
//     it goes on unconfined, as every command of the run does (the entry's Risk line). On
//     Windows (no Landlock, no /proc) it is not: there the CLI's process, which holds the
//     grant, is closed to every other process of the jail as it starts
//     (harness.runtime.windows_private), and Node has no execve there;
//   * then, in that domain: Haskap's variables are taken out of its environment, Haskap's
//     module hooks are installed (haskap_extension_hooks.mjs: every file it loads from outside
//     Copilot CLI's pinned package checked by Haskap's safety check before it runs, the bytes
//     checked the bytes run; a refused one not loaded), and Copilot CLI's own bootstrap runs,
//     unchanged (Haskap's copy of it, from the same package, beside its own SDK resolver), so
//     the extension loads and joins the session as it does without Haskap.
//   Its spec (a JSON file of the run's, read-only): {"launcher": [the confining launcher's
//   argv], "hooks": haskap_extension_hooks.mjs, "upstream": Copilot CLI's own bootstrap (the
//   copy), and the hooks' own keys}.
// Used by: the stub extensions.py writes for a run (`await start(<spec>)`). Node's own modules
//   only.

import fs from "node:fs";
import { pathToFileURL } from "node:url";

// Set before the process starts itself again in its own Landlock domain: the second start.
const STAGE = "HASKAP_COPILOT_EXTENSION_CONFINED";
const REFUSED = 126;

// Stops the extension's process before its code runs, saying why (Copilot CLI then reports
// the extension failed to load and goes on without it).
function refuse(why) {
	process.stderr.write(`Haskap did not start this GitHub Copilot CLI extension: ${why}\n`);
	process.exit(REFUSED);
}

// Starts the extension's process as the header says, with ``specFile`` the run's spec.
export async function start(specFile) {
	const env = process.env;
	let spec;
	try {
		spec = JSON.parse(fs.readFileSync(specFile, "utf8"));
	} catch (e) {
		refuse(`its spec could not be read (${e.code || e})`);
	}
	if (env[STAGE] !== "1" && process.platform !== "win32") {
		env[STAGE] = "1";
		try {
			// (Its argv as the CLI gave it: this program, then the bootstrap's path.)
			process.execve(spec.launcher[0],
				[...spec.launcher, process.execPath, ...process.argv.slice(2)], env);
		} catch (e) {
			refuse(`it could not be started in a Landlock domain of its own (${e.code || e})`);
		}
	}
	// (On Windows the run's risk socket as the jail rewrote it in this environment, which no
	// path in a file is, given to the hooks by their address before it is taken out.)
	const risk = process.platform === "win32" && env.HASKAP_RISK_SOCKET
		? `&risk=${encodeURIComponent(env.HASKAP_RISK_SOCKET)}` : "";
	for (const name of Object.keys(env)) {
		if (name.startsWith("HASKAP_")) delete env[name];
	}
	await import(`${pathToFileURL(spec.hooks).href}?spec=${encodeURIComponent(specFile)}${risk}`);
	await import(pathToFileURL(spec.upstream).href);
}
