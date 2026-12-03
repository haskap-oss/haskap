// adapters/copilot_cli_adapter/shim/haskap_extension_hooks.mjs
// Purpose: Haskap's check on the code a GitHub Copilot CLI extension runs, in the extension's
//   own process (each extension is a process of its own: the pinned binary started again as
//   `copilot <its package>/preloads/extension_bootstrap.mjs`, which imports the extension's
//   file; Haskap's bootstrap stands in that file's place and imports this first:
//   haskap_extension_bootstrap.mjs):
//   * Node's own module hooks (module.registerHooks, for import and require alike) show every
//     module the process loads from outside Copilot CLI's pinned package (its own code and the
//     SDK it gives extensions, @microsoft/copilot-sdk) and Haskap's own folder to Haskap's
//     safety check (the run's risk service, through injail/code_check.py) before it runs: the
//     extension's file (.github/extensions/<name>/extension.mjs, a plugin's, one of its user
//     folder's or a session's), every file it imports or requires, a data: module. The bytes
//     checked are the bytes Node runs (the hook returns them as the module's source), so
//     nothing can be swapped in between. A file longer than the check reads at once is shown
//     in overlapping parts, each checked. A native addon (.node) or WebAssembly module is shown
//     by its path and sha256 (its machine code is not read);
//   * a file refused, or unreadable, is not loaded: its import throws, so Copilot CLI's own
//     bootstrap reports the extension failed to load and exits, and Copilot CLI goes on without
//     it, as for any extension that fails to load. What was checked, and refused, is said on
//     its standard error and kept in Haskap's list (the spec's "record"), which the run's
//     outcome names;
//   * every worker thread the process starts (worker_threads.Worker) imports this module first
//     too (`--import`, its own address with the spec), as module hooks hold for one thread
//     only, so a worker's modules are checked the same way.
//   Its spec, a JSON file Haskap writes for the run (read-only), is named in this module's own
//   address (`?spec=<path>`): {"check": code_check.py, "risk_socket", "trusted": [folders whose
//   code is not checked], "record"}.
// Used by: haskap_extension_bootstrap.mjs (and, through `--import`, every worker thread of an
//   extension's process). Node's own modules only.

import { spawnSync } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import { registerHooks, syncBuiltinESMExports } from "node:module";
import path from "node:path";
import { fileURLToPath } from "node:url";
import workerThreads from "node:worker_threads";

const SELF = import.meta.url;
const specFile = new URL(SELF).searchParams.get("spec") || "";
let spec = {};
try {
	spec = JSON.parse(fs.readFileSync(specFile, "utf8")) || {};
} catch {
	spec = {};
}
// Haskap's check refuses a longer command line (harness.runtime.risk_checker.MAX_COMMAND_CHARS),
// and what each part of a longer file overlaps the one before by, so that no short pattern is
// cut in two unseen.
const MAX_SHOWN = 16000;
const OVERLAP = 2000;
// How long one part's check may take (its answer can wait for the person's approval).
const ASK_TIMEOUT_MS = 600000;

const real = (p) => {
	try {
		return fs.realpathSync(p);
	} catch {
		return path.resolve(p);
	}
};
const trusted = (spec.trusted || []).map(real);
const isTrusted = (f) => trusted.some((r) => f === r || f.startsWith(r + path.sep));
const sha256 = (bytes) => crypto.createHash("sha256").update(bytes).digest("hex");
// The extension this process runs: its folder's name (Copilot CLI's EXTENSION_PATH).
const extensionPath = process.env.EXTENSION_PATH || "";
const extension = extensionPath ? path.basename(path.dirname(extensionPath)) : "";

// Returns: How ``file`` is named to the person and the check: relative to the working folder
//   when it is there, its path otherwise.
function named(file) {
	const cwd = process.cwd();
	return file.startsWith(cwd + path.sep) ? path.relative(cwd, file) : file;
}

// Writes one row of what was checked (or refused) to Haskap's list of it (best effort).
function noted(row) {
	if (!spec.record) return;
	try {
		fs.appendFileSync(spec.record, JSON.stringify({ extension, ...row }) + "\n");
	} catch {
		// (The list is the person's account of the run; the check itself is below.)
	}
}

// Returns: ``text`` in a heredoc ``node`` reads (an end word no line of it is).
function heredoc(text, module) {
	let end = "HASKAP_COPILOT_EXTENSION";
	while (text.split("\n").includes(end)) end += "_";
	return `node${module ? " --input-type=module" : ""} <<'${end}'\n${text}\n${end}`;
}

// Returns: The parts ``text`` is shown to Haskap's check in, each with ``head`` (its first
//   line, given the part's number and their count) no longer than the check reads: the whole
//   text when it fits, else overlapping parts.
export function parts(text, head, module = true) {
	const whole = head(0, 1) + heredoc(text, module);
	if (whole.length <= MAX_SHOWN) return [whole];
	const room = MAX_SHOWN - head(99999, 99999).length - 64;
	const step = room - OVERLAP;
	const count = Math.ceil(Math.max(text.length - OVERLAP, 1) / step);
	const out = [];
	for (let i = 0; i < count; i++) {
		out.push(head(i + 1, count) + heredoc(text.slice(i * step, i * step + room), module));
	}
	return out;
}

// Returns: Haskap's answer ({allowed, reason}) about ``commands``; every failure a refusal.
function ask(commands) {
	if (!spec.check) return { allowed: false, reason: "Haskap's safety check is not reachable" };
	const r = spawnSync("/usr/bin/python3", ["-I", spec.check], {
		input: JSON.stringify({ commands, cwd: process.cwd() }),
		env: { HASKAP_RISK_SOCKET: spec.risk_socket || "" },
		timeout: ASK_TIMEOUT_MS * Math.max(commands.length, 1), encoding: "utf8",
	});
	try {
		const a = JSON.parse(String(r.stdout || "").trim().split("\n").pop() || "{}");
		return typeof a.allowed === "boolean" ? a : { allowed: false, reason: "no answer" };
	} catch {
		return { allowed: false, reason: `no answer (${r.error ? r.error.code || r.error : "none"})` };
	}
}

// Haskap's answers by sha256: each code is asked about once in this thread.
const answers = new Map();

// Returns: Haskap's answer about ``text`` (its bytes' sha256 ``sha``) loaded as ``label``
//   (recorded, and said when refused).
function verdict(label, text, sha, module, what) {
	let a = answers.get(sha);
	if (a === undefined) {
		a = ask(parts(text, (i, n) =>
			`# ${what} of GitHub Copilot CLI's extension ${extension || "(unnamed)"}: ${label}`
			+ `${n > 1 ? ` (part ${i} of ${n})` : ""}, loaded into its extension process\n`,
		module));
		a = { allowed: !!a.allowed, reason: a.reason || "" };
		answers.set(sha, a);
		noted({ file: label, sha256: sha, allowed: a.allowed, reason: a.reason });
		if (!a.allowed) {
			process.stderr.write(`Haskap's safety check refused ${label}, so GitHub Copilot CLI's `
				+ `extension ${extension} does not run it: ${a.reason || "no reason given"}.\n`);
		}
	}
	return a;
}

registerHooks({
	load(url, context, nextLoad) {
		if (url.startsWith("node:")) return nextLoad(url, context);
		let file = "";
		if (url.startsWith("file:")) {
			try {
				file = real(fileURLToPath(url));
			} catch {
				file = "";
			}
			if (file && isTrusted(file)) return nextLoad(url, context);
		}
		const result = nextLoad(url, context);
		if (result.format === "builtin" || result.format === "json") return result;
		const label = file ? named(file) : url.slice(0, 200);
		let bytes;
		try {
			bytes = result.source != null ? Buffer.from(result.source) : fs.readFileSync(file);
		} catch (e) {
			const why = `Haskap could not read ${label} (${e.code || e}), so it was not loaded`;
			process.stderr.write(why + "\n");
			noted({ file: label, allowed: false, reason: why });
			throw new Error(why);
		}
		const sha = sha256(bytes);
		const binary = result.format === "addon" || result.format === "wasm"
			|| file.endsWith(".node") || file.endsWith(".wasm");
		const answer = binary
			? verdict(label, `# its machine code not read: ${label} (sha256 ${sha})`, sha, false,
				result.format === "wasm" ? "A WebAssembly module" : "A native addon")
			: verdict(label, bytes.toString("utf8"), sha, result.format === "module", "Code");
		if (!answer.allowed) {
			throw new Error(`Haskap's safety check refused ${label}: `
				+ `${answer.reason || "no reason given"}`);
		}
		// The bytes checked are the ones Node runs.
		return binary ? result : { ...result, source: bytes, shortCircuit: true };
	},
});

// Every worker thread imports this module first (its own address, with the spec).
const Worker = workerThreads.Worker;
class CheckedWorker extends Worker {
	constructor(filename, options = {}) {
		const given = Array.isArray(options && options.execArgv) ? options.execArgv : [];
		super(filename, { ...(options || {}), execArgv: [...given, `--import=${SELF}`] });
	}
}
workerThreads.Worker = CheckedWorker;
syncBuiltinESMExports();
