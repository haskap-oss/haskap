// adapters/roo_cli_adapter/shim/haskap_roo_preload.mjs
// Purpose: Haskap's code in Roo Code CLI's own Node process, loaded before Roo Code (its
//   NODE_OPTIONS --import, set by adapters/roo_cli_adapter/runner.py), for a project that has
//   MCP servers or custom tools of its own, and for every run of its own (own_runs.py):
//   * its custom tools: Roo Code loads the .ts and .js files of ~/.roo/tools and
//     <project>/.roo/tools into this process (its customTools experiment, which the CLI turns
//     on). Haskap copied the project's .roo/tools into its own read-only ~/.roo/tools before the
//     run (the project's own is covered by an empty read-only folder), and listed each file
//     with its sha256 (HASKAP_ROO_TOOLS, also read-only). Before Roo Code starts, each code file
//     of the copy (but its node_modules) is read, its bytes compared with the list, and shown
//     to Haskap's safety check (the run's risk service, HASKAP_RISK_SOCKET) as the program it
//     is; one refused, changed or unreadable, or no answer, and Roo Code does not start (exit
//     126, saying why). The folder its .ts tools are built into ($TMPDIR/dynamic-tools-cache)
//     is emptied first;
//   * everything a custom tool then loads as code: Node's own module hooks (module.registerHooks,
//     for import and require alike) show every module this process loads from outside Roo
//     Code's pinned installation and Haskap's own folder to Haskap's check before it runs: what
//     a tool imports or requires from the copy's or the project's node_modules (resolved by
//     Node's own resolver), the bundle Roo Code builds for a .ts tool (read when Node loads it,
//     wherever it came from), a data: module. The bytes checked are the bytes Node runs (the
//     hook returns them as the module's source), so nothing can be swapped in between. A file
//     refused, or unreadable, is not loaded (its import fails; Roo Code then does without the
//     tool that needed it, as it does for a tool that fails to load), said on its standard error
//     and in Haskap's list of what loaded (HASKAP_ROO_LOADED). A file longer than Haskap's check
//     reads at once is shown in overlapping parts, each checked. A native addon (.node) is
//     shown by its path and sha256 (its machine code is not read);
//   * where a tool's imports are found: Roo Code loads the copy, so an import Node finds
//     nothing for beside the copy is looked for as it would be beside the project's own
//     .roo/tools (its .roo/node_modules, its node_modules, its other files), and a package not
//     in the copy's own node_modules is looked for there first, as Node would from the
//     project's folder;
//   * the bundler Roo Code runs for a .ts tool (`node <esbuild-wasm's esbuild> ...`, the
//     project's own esbuild-wasm, as its release ships none where it looks): started through
//     Haskap's checked shell (HASKAP_ROO_SHELL: its command line checked, run without the grant,
//     in a Landlock domain of its own) instead of directly, with Roo Code's own arguments;
//     the folders Roo Code gives it to find a tool's imports in (NODE_PATH, its nodePaths) are
//     named in that command line, so the check sees them (the checked shell starts its line
//     with no NODE_PATH of its environment: confine.LOADER_ENV);
//   * a project's MCP servers (.roo/mcp.json, read-only in its jail): Roo Code reads that file
//     itself and starts each server directly. Every read of it in this process
//     (HASKAP_ROO_PROJECT_MCP) reads Haskap's copy instead (HASKAP_ROO_PROJECT_MCP_FROM,
//     read-only: the same servers, each started through Haskap's checked server, which checks
//     its command line first and runs it without the grant, in a Landlock domain of its own,
//     each program it starts checked at exec).
//   * its commands in its terminal (HASKAP_ROO_COMMAND_SHELL, its own runs): run by Haskap's
//     checked shell, whichever shell Roo Code would take.
//   Its variables, and its own option in NODE_OPTIONS, are then taken out of this process's
//   environment, so no program Roo Code starts loads this file or sees them (the options the
//   jail adds there on Windows, which every Node program in it needs, are kept).
//   On Windows, where Node reaches no Unix socket (its `path` is a named pipe there), the check
//   is asked by the system Python (HASKAP_PYTHON running injail/code_check.py from
//   HASKAP_INJAIL, synchronously), the same question and answer; and a file is named to the
//   person with forward slashes, as on Linux.
// Used by: adapters/roo_cli_adapter/runner.py (NODE_OPTIONS=--import=<this file>). Node's own
//   modules only.

import { spawnSync } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { Worker, MessageChannel, receiveMessageOnPort } from "node:worker_threads";
import { createRequire, isBuiltin, registerHooks, syncBuiltinESMExports } from "node:module";
import { fileURLToPath, pathToFileURL } from "node:url";

const env = process.env;
const projectMcp = env.HASKAP_ROO_PROJECT_MCP || "";
const servedMcp = env.HASKAP_ROO_PROJECT_MCP_FROM || "";
const toolsRecord = env.HASKAP_ROO_TOOLS || "";
const trustedRoots = (env.HASKAP_ROO_TRUSTED || "").split(path.delimiter).filter(Boolean);
const checkedShell = env.HASKAP_ROO_SHELL || "";
const commandShell = env.HASKAP_ROO_COMMAND_SHELL || "";
const projectTools = env.HASKAP_ROO_PROJECT_TOOLS || "";
const copiedTools = env.HASKAP_ROO_COPY || "";
const loadedRecord = env.HASKAP_ROO_LOADED || "";
const WINDOWS = process.platform === "win32";
const python = env.HASKAP_PYTHON || "";
const injail = env.HASKAP_INJAIL || "";
for (const name of ["HASKAP_ROO_PROJECT_MCP", "HASKAP_ROO_PROJECT_MCP_FROM", "HASKAP_ROO_TOOLS",
                    "HASKAP_ROO_TRUSTED", "HASKAP_ROO_SHELL", "HASKAP_ROO_PROJECT_TOOLS",
                    "HASKAP_ROO_COPY", "HASKAP_ROO_LOADED", "HASKAP_ROO_COMMAND_SHELL",
                    "HASKAP_PYTHON", "HASKAP_INJAIL"]) {
	delete env[name];
}
// Returns: ``options`` (NODE_OPTIONS) without the option that loads this file.
export function withoutOwnOption(options) {
	return String(options || "")
		.replace(/--import=("[^"]*haskap_roo_preload\.mjs"|\S*haskap_roo_preload\.mjs)/g, "").trim();
}
{
	const rest = withoutOwnOption(env.NODE_OPTIONS);
	if (rest) env.NODE_OPTIONS = rest;
	else delete env.NODE_OPTIONS;
}
// Haskap's check refuses a longer command line (harness.runtime.risk_checker.MAX_COMMAND_CHARS).
const MAX_SHOWN = 16000;
// What each part of a longer file overlaps the one before by, so that no short pattern is
// cut in two unseen.
const OVERLAP = 2000;
const REFUSED = 126;
// How long one check may take (its answer can wait for the person's approval).
const ASK_TIMEOUT_MS = 600000;

// Stops before Roo Code starts, saying why: on its standard error, and as an error event of
// its own JSON output (its stream-json events, which its adapter reads).
function refuse(why) {
	const said = `Haskap did not start Roo Code: ${why}`;
	process.stderr.write(said + "\n");
	fs.writeSync(1, JSON.stringify({ type: "error", content: said }) + "\n");
	process.exit(REFUSED);
}

// The asker: a thread of Haskap's own that talks to the risk service, so that a check can be
// made synchronously (Node's module hooks are synchronous): this thread posts the question
// and waits on a shared flag until the answer is posted back.
const ASKER = `
const net = require("node:net");
const { workerData } = require("node:worker_threads");
const { port, flag, where } = workerData;
port.on("message", ({ command, cwd }) => {
	let data = "", done = false;
	const finish = (answer) => {
		if (done) return;
		done = true;
		sock.destroy();
		port.postMessage(answer);
		Atomics.store(flag, 0, 1);
		Atomics.notify(flag, 0);
	};
	if (!where) {
		done = true;
		port.postMessage({ allowed: false, reason: "Haskap's safety check is not reachable" });
		Atomics.store(flag, 0, 1);
		Atomics.notify(flag, 0);
		return;
	}
	const sock = net.createConnection(where, () => {
		sock.write(JSON.stringify({ command, cwd }) + "\\n");
	});
	sock.setTimeout(${ASK_TIMEOUT_MS}, () => finish({ allowed: false, reason: "no answer in time" }));
	sock.on("data", (chunk) => {
		data += chunk.toString("utf8");
		if (data.includes("\\n")) {
			try {
				const a = JSON.parse(data.split("\\n", 1)[0]);
				finish(typeof a.allowed === "boolean" ? a
					: { allowed: false, reason: "an answer in a shape it does not know" });
			} catch {
				finish({ allowed: false, reason: "an answer it could not read" });
			}
		}
	});
	sock.on("error", (e) => finish({ allowed: false, reason: "no answer (" + (e.code || e) + ")" }));
	sock.on("end", () => finish({ allowed: false, reason: "no answer" }));
});
`;
let asker = null;

// Returns: Haskap's answer ({allowed, reason}) about ``command`` run in ``cwd`` asked by the
//   system Python (Windows: injail/code_check.py, one JSON object in, one line out), waiting
//   for it; never throws (every failure is a refusal).
function askByPython(command, cwd) {
	if (!python || !injail) {
		return { allowed: false, reason: "Haskap's safety check is not reachable" };
	}
	const r = spawnSync(python, ["-I", path.join(injail, "code_check.py")], {
		input: JSON.stringify({ commands: [command], cwd }),
		env: { ...(env.SystemRoot ? { SystemRoot: env.SystemRoot } : {}),
			HASKAP_RISK_SOCKET: env.HASKAP_RISK_SOCKET || "" },
		windowsHide: true, timeout: ASK_TIMEOUT_MS + 5000, maxBuffer: 1024 * 1024,
	});
	try {
		const a = JSON.parse(String(r.stdout || "").trim().split("\n").pop() || "{}");
		if (typeof a.allowed === "boolean") return a;
	} catch {
		// (Below: no answer it could read.)
	}
	return { allowed: false, reason: r.error ? `no answer (${r.error.code || r.error})`
		: "no answer it could read" };
}

// Returns: Haskap's answer ({allowed, reason}) about ``command`` run in ``cwd``, waiting for
//   it; never throws (every failure is a refusal).
function ask(command, cwd) {
	if (WINDOWS) return askByPython(command, cwd);
	try {
		if (asker === null) {
			const { port1, port2 } = new MessageChannel();
			const flag = new Int32Array(new SharedArrayBuffer(4));
			const worker = new Worker(ASKER, {
				eval: true, env: {}, transferList: [port2],
				workerData: { port: port2, flag, where: env.HASKAP_RISK_SOCKET || "" },
			});
			worker.unref();
			port1.unref();
			asker = { port: port1, flag, worker };
		}
		Atomics.store(asker.flag, 0, 0);
		asker.port.postMessage({ command, cwd });
		// (The thread posts to the port it was given; this side reads its pair.)
		if (Atomics.wait(asker.flag, 0, 0, ASK_TIMEOUT_MS + 5000) === "timed-out") {
			return { allowed: false, reason: "no answer in time" };
		}
		const got = receiveMessageOnPort(asker.port);
		const a = got && got.message;
		return a && typeof a.allowed === "boolean" ? a
			: { allowed: false, reason: "no answer" };
	} catch (e) {
		return { allowed: false, reason: `the check could not be asked (${e.code || e})` };
	}
}

// Returns: ``text`` in a heredoc ``node`` reads (an end word no line of it is).
function heredoc(text, module) {
	let end = "HASKAP_ROO_TOOL";
	while (text.split("\n").includes(end)) end += "_";
	return `node${module ? " --input-type=module" : ""} <<'${end}'\n${text}\n${end}`;
}

// Returns: The command line a custom tool's file is shown to Haskap's check as: the program it
//   is, run by Node in Roo Code's own process.
export function shown(rel, text) {
	return `# Roo Code custom tool ${rel}, loaded into Roo Code's own process\n`
		+ heredoc(text, true);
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

// Code that was checked and allowed, by sha256: each is asked about once.
const allowedSha = new Set();

// Returns: Haskap's answer about code ``text`` (sha256 ``sha``) shown with ``head``; the first
//   refusal of any of its parts.
function checkCode(text, sha, head, module = true) {
	if (allowedSha.has(sha)) return { allowed: true, reason: "checked before" };
	for (const command of parts(text, head, module)) {
		const answer = ask(command, process.cwd());
		if (!answer.allowed) return answer;
	}
	allowedSha.add(sha);
	return { allowed: true, reason: "" };
}

const sha256 = (bytes) => crypto.createHash("sha256").update(bytes).digest("hex");

// A bundle's inline source map (esbuild's --sourcemap=inline, as Roo Code builds a .ts tool):
// its last line, a comment holding only base64, which runs nothing.
const SOURCE_MAP = /\n\/\/# sourceMappingURL=data:application\/json;(?:charset=utf-8;)?base64,[A-Za-z0-9+/=]*\n?$/;

// Returns: ``text`` as it is shown to the check: without its inline source map, which is said.
export function withoutSourceMap(text) {
	return SOURCE_MAP.test(text)
		? text.replace(SOURCE_MAP, "\n// (its inline source map, a base64 comment, left out)\n")
		: text;
}

if (toolsRecord) {
	let record;
	try {
		record = JSON.parse(fs.readFileSync(toolsRecord, "utf8"));
	} catch (e) {
		refuse(`the list of the project's custom tools could not be read (${e.code || e})`);
	}
	for (const f of record.files || []) {
		if (!f.check) continue;
		let bytes;
		try {
			bytes = fs.readFileSync(f.path);
		} catch (e) {
			refuse(`its custom tool ${f.rel} could not be read (${e.code || e})`);
		}
		if (sha256(bytes) !== f.sha256) {
			refuse(`its custom tool ${f.rel} is not the copy Haskap made`);
		}
		const text = bytes.toString("utf8");
		const answer = checkCode(text, f.sha256, (i, n) =>
			`# Roo Code custom tool ${f.rel}${n > 1 ? ` (part ${i} of ${n})` : ""}, loaded into `
			+ "Roo Code's own process\n");
		if (!answer.allowed) {
			refuse(`Haskap's safety check refused its custom tool ${f.rel}: `
				+ `${answer.reason || "no reason given"}`);
		}
		process.stderr.write(`Haskap checked the project's custom tool ${f.rel} `
			+ `(sha256 ${f.sha256}).\n`);
	}
	// Its .ts tools' bundles are built anew, never taken from before (and each is checked
	// as it loads, below).
	fs.rmSync(path.join(os.tmpdir(), "dynamic-tools-cache"), { recursive: true, force: true });
}

// Returns: Whether ``file`` (a real path) is in one of the folders whose code is not checked
//   as it loads: Roo Code's pinned installation and Haskap's own.
const trustedReal = trustedRoots.map((r) => {
	try {
		return fs.realpathSync(r);
	} catch {
		return path.resolve(r);
	}
});
function trusted(file) {
	return trustedReal.some((r) => file === r || file.startsWith(r + path.sep));
}

// Returns: How ``file`` is named to the person and the check: relative to the project when it
//   is there (with forward slashes), its path otherwise.
function named(file) {
	const cwd = process.cwd();
	const posix = (rel) => rel.split(path.sep).join("/");
	if (copiedTools && (file + path.sep).startsWith(path.resolve(copiedTools) + path.sep)) {
		return ".roo/tools/" + posix(path.relative(path.resolve(copiedTools), file));
	}
	return file.startsWith(cwd + path.sep) ? posix(path.relative(cwd, file)) : file;
}

// Writes one row of what loaded (or was refused) to Haskap's list of it (best effort).
function noted(row) {
	if (!loadedRecord) return;
	try {
		fs.appendFileSync(loadedRecord, JSON.stringify(row) + "\n");
	} catch {
		// (The list is the person's account of the run; the check itself is above.)
	}
}

// Returns: The package name a bare ``specifier`` names ("" for a relative, absolute, URL,
//   builtin or package-imports specifier).
function packageOf(specifier) {
	if (!specifier || specifier.startsWith(".") || specifier.startsWith("/")
			|| specifier.startsWith("#") || /^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(specifier)
			|| isBuiltin(specifier)) {
		return "";
	}
	const bits = specifier.split("/");
	return specifier.startsWith("@") ? bits.slice(0, 2).join("/") : bits[0];
}

if (toolsRecord && trustedRoots.length) {
	const copyRoot = copiedTools ? path.resolve(copiedTools) : "";
	const projectRoot = projectTools ? path.resolve(projectTools) : "";
	let copyReal = copyRoot;
	try {
		copyReal = copyRoot ? fs.realpathSync(copyRoot) : "";
	} catch {
		// (Not there: no tool loads from it.)
	}
	// Returns: ``parentURL`` (a module in the copy) as the same module beside the project's own
	//   .roo/tools, or null.
	const asProject = (parentURL) => {
		if (!copyReal || !projectRoot || !parentURL || !parentURL.startsWith("file:")) return null;
		let p;
		try {
			p = fileURLToPath(parentURL);
		} catch {
			return null;
		}
		if (p !== copyReal && !p.startsWith(copyReal + path.sep)) return null;
		return pathToFileURL(path.join(projectRoot, path.relative(copyReal, p))).href;
	};
	// Returns: Whether package ``name`` is in a node_modules folder of the copy at or above the
	//   folder of ``parentURL`` (where Node looks first from the project's own .roo/tools too).
	const inCopy = (name, parentURL) => {
		let dir = path.dirname(fileURLToPath(parentURL));
		while (dir === copyReal || dir.startsWith(copyReal + path.sep)) {
			if (fs.existsSync(path.join(dir, "node_modules", name))) return true;
			if (dir === copyReal) break;
			dir = path.dirname(dir);
		}
		return false;
	};
	registerHooks({
		resolve(specifier, context, nextResolve) {
			const mapped = asProject(context.parentURL);
			if (mapped === null) return nextResolve(specifier, context);
			const name = packageOf(specifier);
			if (name && !inCopy(name, context.parentURL)) {
				// A package the copy does not hold: looked for from the project's .roo/tools,
				// as Node would look for it there (its .roo/node_modules, its node_modules...).
				try {
					return nextResolve(specifier, { ...context, parentURL: mapped });
				} catch {
					return nextResolve(specifier, context);
				}
			}
			try {
				return nextResolve(specifier, context);
			} catch (e) {
				if (e && (e.code === "ERR_MODULE_NOT_FOUND" || e.code === "MODULE_NOT_FOUND")) {
					return nextResolve(specifier, { ...context, parentURL: mapped });
				}
				throw e;
			}
		},
		load(url, context, nextLoad) {
			if (url.startsWith("node:")) return nextLoad(url, context);
			let file = "";
			if (url.startsWith("file:")) {
				try {
					file = fileURLToPath(url);
					file = fs.realpathSync(file);
				} catch {
					// (Checked by the name it was asked by.)
				}
				if (file && trusted(file)) return nextLoad(url, context);
			}
			const result = nextLoad(url, context);
			if (result.format === "builtin" || result.format === "json") return result;
			const label = file ? named(file) : url.slice(0, 200);
			let bytes;
			try {
				bytes = result.source != null ? Buffer.from(result.source)
					: fs.readFileSync(file);
			} catch (e) {
				const why = `Haskap could not read ${label} (${e.code || e}), so it was not loaded`;
				process.stderr.write(why + "\n");
				noted({ file: label, allowed: false, reason: why });
				throw new Error(why);
			}
			const sha = sha256(bytes);
			const addon = result.format === "addon" || file.endsWith(".node");
			const answer = addon
				? checkCode(`# a native addon, its machine code not read: ${label} (sha256 ${sha})`,
					sha, () => "# A native addon a Roo Code custom tool loads into Roo Code's "
						+ "own process\n", false)
				: checkCode(withoutSourceMap(bytes.toString("utf8")), sha, (i, n) =>
					`# Code a Roo Code custom tool loads into Roo Code's own process: ${label}`
					+ `${n > 1 ? ` (part ${i} of ${n})` : ""}\n`, result.format === "module");
			if (!answer.allowed) {
				const why = `Haskap's safety check refused ${label}, which a custom tool loads: `
					+ `${answer.reason || "no reason given"}`;
				process.stderr.write(why + "\n");
				noted({ file: label, sha256: sha, allowed: false, reason: answer.reason || "" });
				throw new Error(why);
			}
			noted({ file: label, sha256: sha, allowed: true });
			// The bytes checked are the ones Node runs.
			return addon ? result : { ...result, source: bytes, shortCircuit: true };
		},
	});
}

if (commandShell) {
	// Its terminal does not pass on the shell its command line names (apps/cli/src/ui/hooks/
	// useExtensionHost.ts), so it would run each command in the system's own: every program this
	// process starts by a shell is started by Haskap's checked one.
	const cp = createRequire(import.meta.url)("node:child_process");
	for (const name of ["spawn", "spawnSync"]) {
		const start = cp[name];
		cp[name] = function (file, args, options) {
			const given = Array.isArray(args) ? options : args;
			if (!given?.shell || given.shell === commandShell) return start.apply(this, arguments);
			return start.call(this, file, Array.isArray(args) ? args : [],
				{ ...given, shell: commandShell });
		};
	}
	syncBuiltinESMExports();
}

// Returns: ``s`` quoted for a POSIX shell.
const quote = (s) => /^[A-Za-z0-9_@%+=:,./-]+$/.test(s) ? s : `'${String(s).replace(/'/g, `'\\''`)}'`;

if (toolsRecord && checkedShell) {
	// The bundler Roo Code runs for a .ts tool (packages/core custom-tools/esbuild-runner.ts:
	// `execa(process.execPath, [<esbuild-wasm's bin/esbuild>, <tool>, --outfile=<its
	// dynamic-tools-cache bundle>, ...])`) is started through Haskap's checked shell.
	const cp = createRequire(import.meta.url)("node:child_process");
	const cache = path.sep + "dynamic-tools-cache" + path.sep;
	const isBundler = (file, args) => file === process.execPath && Array.isArray(args)
		&& args.length > 2 && path.basename(String(args[0])) === "esbuild"
		&& args.some((a) => typeof a === "string" && a.startsWith("--outfile=")
			&& a.includes(cache));
	const spawn = cp.spawn;
	cp.spawn = function (file, args, options) {
		if (isBundler(file, args)) {
			// Its NODE_PATH (esbuild reads it to resolve a tool's imports) in the line itself.
			const nodePath = options && options.env && options.env.NODE_PATH;
			const line = (nodePath ? `NODE_PATH=${quote(nodePath)} ` : "")
				+ [file, ...args].map(quote).join(" ");
			return spawn.call(this, checkedShell, ["-c", line], options);
		}
		return spawn.apply(this, arguments);
	};
	syncBuiltinESMExports();
}

if (projectMcp && servedMcp) {
	const targets = new Set([path.resolve(projectMcp)]);
	try {
		targets.add(fs.realpathSync(projectMcp));
	} catch {
		// (Not there: nothing more to match.)
	}
	const swap = (p) => {
		try {
			const s = p instanceof URL ? fileURLToPath(p)
				: (typeof p === "string" || Buffer.isBuffer(p)) ? String(p) : null;
			return s !== null && targets.has(path.resolve(s)) ? servedMcp : p;
		} catch {
			return p;
		}
	};
	const readFile = fs.promises.readFile;
	fs.promises.readFile = function (p, ...rest) {
		return readFile.call(this, swap(p), ...rest);
	};
	const readFileCb = fs.readFile;
	fs.readFile = function (p, ...rest) {
		return readFileCb.call(this, swap(p), ...rest);
	};
	const readFileSync = fs.readFileSync;
	fs.readFileSync = function (p, ...rest) {
		return readFileSync.call(this, swap(p), ...rest);
	};
	syncBuiltinESMExports();
}
