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
//     only, so a worker's modules are checked the same way;
//   * code the extension builds from a string is checked the same way before it runs: a
//     function made by the Function constructor or its async and generator kin (`new
//     Function(...)`, `(async () => {}).constructor(...)`; the function's own text, as the
//     engine compiled it, is what is checked, before it is returned), vm's Script,
//     runInThisContext, runInContext, runInNewContext, compileFunction (and SourceTextModule
//     where Node offers it), a module compiled from a string (Module.prototype._compile called
//     by code, not by Node's own loading of a file, which the hooks above check), and a worker
//     started from a string (`new Worker(code, { eval: true })`). Each stands in for Node's
//     own (a Proxy for a constructor, so `instanceof`, subclasses and `.constructor` hold as
//     before) and passes the call on unchanged once allowed; a refused one throws an EvalError,
//     as the engine does where code may not be built from strings. What Copilot CLI's own
//     package and Haskap's folder build (its bootstrap's watchdog worker) is not checked: the
//     code that called is known by its stack. Not checked: eval. A stand-in for the global eval
//     would make every direct `eval(...)` an indirect one (run in the global scope, not the
//     caller's, its strict mode lost), which breaks code that reads its own variables through
//     it, such as the common `eval("require")` of bundled CommonJS packages; the engine's one
//     hook that sees eval's text (V8's code-generation callback) is Node's own, not reachable
//     from JavaScript, and Node's only switch there, --disallow-code-generation-from-strings,
//     refuses eval rather than checking it. So the checks above are not a boundary against an
//     extension that means to get past them (eval, or a Function of another vm context's own,
//     runs what it builds unchecked); the file that calls eval is itself checked as it loads;
//   * the SDK's extension module (its bundled copy's extension.js, which Copilot CLI's resolver
//     gives for @microsoft/copilot-sdk/extension and its older name) is served as Haskap's own
//     module (haskap_extension_join.mjs), however it is reached: it exports all the SDK's own
//     does (imported by its address with Haskap's query, passed through to the file) and joins
//     through the SDK's joinSession, unchanged, but an extension that asks for the grant's
//     variable among its requestedEnvironmentVariables is joined without asking for that one,
//     so it loads as it does where that variable is unset (its others asked for as it asked).
//     Copilot CLI's own rule (--deny-tool=extension-env-access) still denies any request that
//     names it.
//   Its spec, a JSON file Haskap writes for the run (read-only), is named in this module's own
//   address (`?spec=<path>`; on Windows `&risk=<the run's risk socket>` too): {"check":
//   code_check.py, "risk_socket", "trusted": [folders whose code is not checked], "record",
//   "join": haskap_extension_join.mjs, "withheld": [the variables no extension is given]}.
// Used by: haskap_extension_bootstrap.mjs (and, through `--import`, every worker thread of an
//   extension's process). Node's own modules only.

import { spawnSync } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import Module, { registerHooks, syncBuiltinESMExports } from "node:module";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import vm from "node:vm";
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
// The run's risk socket: the spec's; on Windows the one this process was started with, as the
// jail rewrote it (a path in a file is not rewritten there), given in this module's address
// (`&risk=<path>`) by haskap_extension_bootstrap.mjs.
const RISK_SOCKET = (process.platform === "win32" && new URL(SELF).searchParams.get("risk"))
	|| spec.risk_socket || "";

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
//   when it is there, as in its user folder (~/.copilot/..., where the person's own extensions
//   are copied) when it is in the run's, its path otherwise. A relative name is written with
//   "/" on every system (on Windows too, as ~/.copilot/... is).
function named(file) {
	const cwd = process.cwd();
	const slashed = (rel) => rel.split(path.sep).join("/");
	if (file.startsWith(cwd + path.sep)) return slashed(path.relative(cwd, file));
	const home = process.env.COPILOT_HOME ? real(process.env.COPILOT_HOME) : "";
	return home && file.startsWith(home + path.sep)
		? `~/.copilot/${slashed(path.relative(home, file))}` : file;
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

// Returns: Windows' folder, as this thread's environment names it ("" for none). A worker
//   thread's process.env is a copy whose names are compared with their case, unlike the main
//   thread's, so SYSTEMROOT is found there as well as SystemRoot (Winsock, which the check
//   connects through, does not start without it).
function systemRoot() {
	const name = Object.keys(process.env).find((k) => k.toUpperCase() === "SYSTEMROOT");
	return (name && process.env[name]) || "";
}

// Returns: Haskap's answer ({allowed, reason}) about ``commands``; every failure a refusal.
function ask(commands) {
	if (!spec.check) return { allowed: false, reason: "Haskap's safety check is not reachable" };
	// (On Windows the jail's trusted Python, which starts only with Windows' own folder named.)
	const r = spawnSync(spec.python || "/usr/bin/python3", ["-I", spec.check], {
		input: JSON.stringify({ commands, cwd: process.cwd() }),
		env: { HASKAP_RISK_SOCKET: RISK_SOCKET,
			...(process.platform === "win32" ? { SystemRoot: systemRoot() } : {}) },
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

// The address of the SDK's extension module (Copilot CLI's bundled copy, COPILOT_SDK_PATH, which
// its resolver maps @microsoft/copilot-sdk/extension and its older name to), and the query by
// which Haskap's joinSession module imports the SDK's own.
const SDK_URL = process.env.COPILOT_SDK_PATH
	? pathToFileURL(path.resolve(process.env.COPILOT_SDK_PATH, "extension.js")).href : "";
const UPSTREAM_QUERY = "haskap-upstream";

// Returns: Haskap's joinSession module (the spec's "join") as the source of the SDK's extension
//   module, with the SDK's own address and the run's spec in it; null when there is none.
function joinSource() {
	try {
		return fs.readFileSync(spec.join, "utf8")
			.replaceAll('"HASKAP_UPSTREAM_SDK"', JSON.stringify(`${SDK_URL}?${UPSTREAM_QUERY}`))
			.replaceAll('"HASKAP_SPEC_FILE"', JSON.stringify(specFile));
	} catch {
		return null;
	}
}

registerHooks({
	load(url, context, nextLoad) {
		if (url.startsWith("node:")) return nextLoad(url, context);
		// The SDK's extension module, however it is reached (import or require, by its names or
		// its path), is Haskap's joinSession module; the SDK's own is that module's import.
		if (SDK_URL && spec.join && url.split("?")[0] === SDK_URL
			&& url.split("?")[1] !== UPSTREAM_QUERY) {
			const source = joinSource();
			if (source !== null) return { format: "module", source, shortCircuit: true };
		}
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

// Node's own, kept before any extension code runs (which could replace them).
const fnToString = Function.prototype.toString;
const captureStackTrace = Error.captureStackTrace;
const SELF_FILE = fileURLToPath(SELF.split("?")[0]);
// The file names code built from a string was given (vm's filename option, _compile's
// filename): a frame that says one of them is not taken as Copilot CLI's or Haskap's own.
const givenNames = new Set();

// Returns: ``name`` (a frame's or vm's file name, a path or a file: URL) as a path; "" when it
//   names none.
function pathOf(name) {
	if (typeof name !== "string" || !name) return "";
	if (!name.startsWith("file:")) return name;
	try {
		return fileURLToPath(name.split("?")[0]);
	} catch {
		return "";
	}
}

// Returns: {internal, file} of the code that called Haskap's stand-in: ``internal`` when the
//   frame just above it is Node's own; ``file`` the path of the first frame above it that is
//   neither Node's own nor a built-in, or "" when that code was itself built from a string
//   (or given one of givenNames) or no such frame is found.
function caller() {
	const keepPrepare = Error.prepareStackTrace;
	const keepLimit = Error.stackTraceLimit;
	let sites = [];
	try {
		Error.prepareStackTrace = (_e, s) => s;
		Error.stackTraceLimit = 64;
		const holder = {};
		captureStackTrace(holder);
		sites = Array.isArray(holder.stack) ? holder.stack : [];
	} catch {
		sites = [];
	} finally {
		Error.prepareStackTrace = keepPrepare;
		Error.stackTraceLimit = keepLimit;
	}
	let internal = null;
	for (const site of sites) {
		const name = pathOf(site.getFileName() || "");
		if (name === SELF_FILE) continue;
		const isEval = site.isEval();
		if (internal === null) internal = name.startsWith("node:");
		if (name.startsWith("node:") || (!name && !isEval)) continue;
		return { internal, file: !name || isEval || givenNames.has(name) ? "" : name };
	}
	return { internal: !!internal, file: "" };
}

// Checks ``text``, code built from a string by ``how`` (vm.Script, new Function...), as the
//   header says (``module``: as an ES module), unless Copilot CLI's package or Haskap's folder
//   built it (``from``, caller()).
// Errors: EvalError when Haskap's check refuses it (it is then not run).
function checkBuilt(how, text, from = caller(), module = false) {
	if (from.file && isTrusted(real(from.file))) return;
	const label = `${from.file ? named(from.file) : "code itself built from a string"} (${how})`;
	const bytes = Buffer.from(text, "utf8");
	const answer = verdict(label, text, sha256(bytes), module, "Code built from a string");
	if (!answer.allowed) {
		throw new EvalError(`Haskap's safety check refused code built from a string in ${label}: `
			+ `${answer.reason || "no reason given"}`);
	}
}

// Returns: ``value`` as the string Node makes of it, made once, so what is checked is what runs.
const asText = (value) => (typeof value === "string" ? value : `${value}`);

// The Function constructor and its async and generator kin: the function is built (its body
// compiled, not run), its text as the engine keeps it checked, and only then returned.
for (const make of [function () {}, async function () {}, function* () {}, async function* () {}]) {
	const Real = Object.getPrototypeOf(make).constructor;
	const how = `new ${Real.name}`;
	const built = (fn) => {
		checkBuilt(how, Reflect.apply(fnToString, fn, []));
		return fn;
	};
	const Standin = new Proxy(Real, {
		apply: (target, self, args) => built(Reflect.apply(target, self, args)),
		construct: (target, args, newTarget) =>
			built(Reflect.construct(target, args, newTarget === Standin ? target : newTarget)),
	});
	Object.defineProperty(Real.prototype, "constructor",
		{ value: Standin, writable: true, enumerable: false, configurable: true });
	if (Real === Function) {
		Object.defineProperty(globalThis, "Function",
			{ value: Standin, writable: true, enumerable: false, configurable: true });
	}
}

// Keeps the file name in vm's ``options`` (an object's filename, or the string itself) among
//   givenNames.
function keepName(options) {
	const name = pathOf(typeof options === "string" ? options : options && options.filename);
	if (name) givenNames.add(name);
}

// vm's ways of compiling a string: each checks the code, then passes the call on unchanged.
for (const [name, module] of [["Script", false], ["SourceTextModule", true]]) {
	const Real = vm[name];
	if (typeof Real !== "function") continue;
	const Standin = new Proxy(Real, {
		construct(target, args, newTarget) {
			const given = [asText(args[0]), ...args.slice(1)];
			keepName(given[1]);
			checkBuilt(`vm.${name}`, given[0], caller(), module);
			return Reflect.construct(target, given, newTarget === Standin ? target : newTarget);
		},
	});
	vm[name] = Standin;
}
// (Where each takes its options: runInThisContext(code, options), the others a context or
// parameters first.)
for (const [name, at] of [["runInThisContext", 0], ["runInContext", 1], ["runInNewContext", 1],
	["compileFunction", 1]]) {
	const real = vm[name];
	if (typeof real !== "function") continue;
	vm[name] = function (code, ...rest) {
		const text = asText(code);
		keepName(rest[at]);
		checkBuilt(`vm.${name}`, text);
		return Reflect.apply(real, this, [text, ...rest]);
	};
}

// A module compiled from a string by code: not Node's own loading of a file (its caller is
// Node's loader), whose bytes the hooks above checked.
const realCompile = Module.prototype._compile;
Module.prototype._compile = function (content, filename, ...rest) {
	const from = caller();
	let text = content;
	if (!from.internal) {
		text = asText(content);
		if (pathOf(filename)) givenNames.add(pathOf(filename));
		checkBuilt("Module.prototype._compile", text, from);
	}
	return Reflect.apply(realCompile, this, [text, filename, ...rest]);
};

// Every worker thread imports this module first (its own address, with the spec); one started
// from a string has that code checked first.
const Worker = workerThreads.Worker;
class CheckedWorker extends Worker {
	constructor(filename, options = {}) {
		if (options && options.eval && typeof filename === "string") {
			checkBuilt("new Worker({ eval: true })", filename);
		}
		const given = Array.isArray(options && options.execArgv) ? options.execArgv : [];
		super(filename, { ...(options || {}), execArgv: [...given, `--import=${SELF}`] });
	}
}
workerThreads.Worker = CheckedWorker;
syncBuiltinESMExports();
