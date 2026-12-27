// adapters/opencode_adapter/preload/haskap_preload.js
// Purpose: Haskap's code in OpenCode's own process (a compiled Bun program), loaded before
//   OpenCode by Bun's preload variable (BUN_INSPECT_PRELOAD, which the pinned build honours:
//   its own bunfig and BUN_OPTIONS are off; set by adapters/opencode_adapter/runner.py for a
//   run given the working copy's own plugins), in both of its processes: `opencode run` and
//   the `serve` process it starts, which loads the plugins. A plugin is code OpenCode imports
//   into its own process (packages/plugin/src/source.bun.ts: a plain import() of its file), so
//   it is checked as it loads, as Roo Code CLI's custom tools are:
//   * before OpenCode starts (in its serve process): each plugin Haskap gives (HASKAP_OC_PLUGINS
//     "entries": a project plugin file or folder, given in place, its folder read-only to the
//     run) and every file of its import graph (its imports and requires, relative ones and
//     packages alike, found as Bun finds them: Bun.Transpiler's scan and Bun.resolveSync), each
//     code file read and shown to Haskap's safety check (the run's risk service, through
//     injail/code_check.py) as the program it is; one longer than the check reads at once in
//     overlapping parts, each checked; a native addon (.node) by its path and sha256. A file
//     allowed is then loaded by Bun itself, as it is;
//   * every other file of code this process loads from outside OpenCode's own program, Haskap's
//     folders and those checked files (a Bun.plugin onLoad hook, for import and require alike:
//     a file a plugin imports by a name only known as it runs, or one written since) is shown to
//     the check as it loads, and the bytes checked are the bytes Bun runs (the hook returns
//     them as the module's source): TypeScript and ES modules as they are, CommonJS through
//     Node's own module wrapper (its exports given as an object's, so an import of it has its
//     named exports and a default). A file refused, or unreadable, is not loaded: its import
//     throws, and OpenCode does without the plugin that needed it, as it does for a plugin that
//     fails to load. What loaded or was refused is said on standard error and kept in Haskap's
//     list of it (HASKAP_OC_PLUGINS "record"), which the outcome names. With "recheck" (a
//     hosted session's plugins, or packages Haskap installed: folders the run can write), the
//     files checked before it starts are checked again as they load, so the bytes checked are
//     always the bytes run (an unchanged file's answer is kept, not asked for again);
//   * in OpenCode's own runs ("programs"), every program its serve process starts is started
//     through Haskap's confined or checked shell, and so is one its page's terminals open (its
//     server's /api/pty names any program: bun-pty, a native library, starts it), without the
//     variables that would load code into Haskap's own programs.
//   In its serve process its variables are then taken out of the environment, so no program
//   OpenCode starts loads this file or sees them; `opencode run` keeps them for its serve
//   process.
// Used by: adapters/opencode_adapter/runner.py and injail/project_session.py (a hosted
//   session's), BUN_INSPECT_PRELOAD=<this file>. Bun's and
//   Node's own modules only.

import crypto from "node:crypto";
import * as child from "node:child_process";
import fs from "node:fs";
import Module, { isBuiltin } from "node:module";
import path from "node:path";

const env = process.env;
let spec = {};
try {
	spec = JSON.parse(env.HASKAP_OC_PLUGINS || "{}") || {};
} catch {
	spec = {};
}
const serving = process.argv.includes("serve");
// The programs OpenCode itself starts (own_runs.programs: git, ripgrep, a formatter, a check that
// one is there), each through Haskap's own: git confined and without the grant ("confined"), any
// other checked first too ("checked"). One in OpenCode's or Haskap's folders ("free") starts as it
// is: its ripgrep, and the checked shell and server that shells and tool servers start in.
if (serving && spec.programs) {
	const { confined, checked, free } = spec.programs;
	const line = (words) => words.map((w) => `'${String(w).replace(/'/g, "'\\''")}'`).join(" ");
	const own = (f) => free.some((d) => f === d || f.startsWith(d + "/"));
	const through = (file, args) => {
		const f = String(file);
		// (A server added in its page may name these too: ripgrep with a program of its own to start, or
		// Python on a script that is not Haskap's, is checked as any other.)
		const starts = args.some((a) => /^--(?:pre|hostname-bin)(?:=|$)/.test(String(a)));
		if (f === process.execPath || (own(f) && !starts)) return [file, args];
		if (/^\/usr\/bin\/python3$/.test(f) && args[0] === "-I" && own(String(args[1]))) return [file, args];
		return [f === "git" || f === "/usr/bin/git" ? confined : checked, ["-c", line([f, ...args])]];
	};
	// Returns: `env` for a program started so: without what would load code into Haskap's own program
	// before its check, and Haskap's variables (which name the check, and what is kept from commands) as
	// this process has them, whatever the caller gave.
	const LOADS = /^(?:LD_\w*|DYLD_\w*|BASH_FUNC_.*|BASH_ENV|ENV|SHELLOPTS|BASHOPTS|PS4|PROMPT_COMMAND|GCONV_PATH|PYTHON\w*)$/;
	const ours = (e) => Object.entries(e).filter(([k]) => k.startsWith("HASKAP_"));
	const secret = ["HASKAP_OC_PLUGINS", ...(env.HASKAP_CLIENT_ONLY || "").split(",")];
	const held = Object.fromEntries(ours(env).filter(([k]) => !secret.includes(k)));
	const clean = (e) => ({
		...Object.fromEntries(Object.entries(e).filter(([k]) => !LOADS.test(k) && !k.startsWith("HASKAP_"))),
		...held,
	});
	for (const name of ["spawn", "spawnSync", "execFile", "execFileSync"]) {
		const real_ = child.default[name];
		child.default[name] = function (file, args, ...rest) {
			const given = Array.isArray(args) ? args : [];
			const options = Array.isArray(args) ? rest : [args, ...rest];
			// (With a shell of its own the line is one string: OpenCode uses none.)
			const [f, a] = options[0]?.shell ? [file, given] : through(file, given);
			if (f !== file && options[0]?.env) options[0] = { ...options[0], env: clean(options[0].env) };
			return real_.call(this, f, a, ...options);
		};
	}
	Module.syncBuiltinESMExports?.();
	// (bun-pty's library takes a command line, a folder and "NAME=value" words, each ended by NUL.)
	const ffi = import.meta.require("bun:ffi");
	const open = ffi.dlopen;
	const words = (given) => Buffer.from(given.buffer ?? given, given.byteOffset, given.byteLength).toString("utf8").replace(/\0+$/, "");
	const dlopen = (file, symbols) => {
		const lib = open(file, symbols);
		const start = lib.symbols.bun_pty_spawn;
		if (!start) return lib;
		const bun_pty_spawn = (line_, cwd, vars, ...size) => {
			const given = words(line_);
			const first = /^(?:'([^']*)'|"([^"]*)"|(\S+))/.exec(given);
			const f = first ? (first[1] ?? first[2] ?? first[3]) : "";
			const kept = Object.entries(clean(Object.fromEntries(words(vars).split("\0").map((v) => {
				const at = v.indexOf("=", 1);
				return [v.slice(0, at), v.slice(at + 1)];
			})))).map(([k, v]) => `${k}=${v}`).join("\0");
			const checkedLine = f === env.SHELL && own(f) ? given : line([checked, "-c", given]);
			return start(Buffer.from(checkedLine + "\0"), cwd, Buffer.from(kept + "\0\0"), ...size);
		};
		return { ...lib, close: () => lib.close(), symbols: { ...lib.symbols, bun_pty_spawn } };
	};
	ffi.dlopen = dlopen;
	for (const name of ["spawn", "spawnSync"]) {
		const real_ = Bun[name];
		Bun[name] = (first, second) => {
			const many = Array.isArray(first);
			const cmd = many ? first : first.cmd;
			const [f, a] = through(cmd[0], cmd.slice(1));
			const own_ = many ? second : first;
			if (f !== cmd[0] && own_?.env) {
				if (many) second = { ...second, env: clean(own_.env) };
				else first = { ...first, env: clean(own_.env) };
			}
			return many ? real_([f, ...a], second) : real_({ ...first, cmd: [f, ...a] });
		};
	}
}
if (serving) {
	delete env.BUN_INSPECT_PRELOAD;
	delete env.HASKAP_OC_PLUGINS;
}
const CHECK = spec.check || "";
const RECORD = spec.record || "";
// Whether the files checked before OpenCode starts are checked again as they load (a hosted
// session's plugins, or packages Haskap installed, in folders the run can write): the bytes
// checked are then always the bytes run, a file changed since its check checked anew.
const RECHECK = !!spec.recheck;
// Haskap's check refuses a longer command line (harness.runtime.risk_checker.MAX_COMMAND_CHARS),
// and what each part of a longer file overlaps the one before by.
const MAX_SHOWN = 16000;
const OVERLAP = 2000;
// How long one file's check may take (its answer can wait for the person's approval).
const ASK_TIMEOUT_MS = 600000;
const CODE = /\.(?:[cm]?[jt]sx?)$/;
// The packages OpenCode gives a plugin itself (packages/plugin/src/runtime.ts), which it refuses
// from a plugin's own node_modules: left to it.
const FOREIGN = /[\\/]node_modules[\\/](?:@opencode[\\/]plugin|effect)[\\/]/;
const OWN_SPEC = /^(?:@opencode\/plugin|effect)(?:\/|$)/;

const sha256 = (bytes) => crypto.createHash("sha256").update(bytes).digest("hex");
const real = (p) => {
	try {
		return fs.realpathSync(p);
	} catch {
		return path.resolve(p);
	}
};
const trusted = (spec.trusted || []).map(real);
// The system Python, which runs Haskap's check (on Windows the one Haskap names).
const PYTHON = spec.python || "/usr/bin/python3";
const isTrusted = (f) => f.startsWith("/$bunfs/") || /^B:[\\/]~BUN[\\/]/.test(f)
	|| trusted.some((r) => f === r || f.startsWith(r + path.sep));

// Returns: How ``file`` is named to the person and the check: relative to the working folder
//   when it is there (written with "/" on every system, Windows too), its path otherwise.
function named(file) {
	const cwd = process.cwd();
	return file.startsWith(cwd + path.sep)
		? path.relative(cwd, file).split(path.sep).join("/") : file;
}

// Writes one row of what loaded (or was refused) to Haskap's list of it (best effort).
function noted(row) {
	if (!RECORD) return;
	try {
		fs.appendFileSync(RECORD, JSON.stringify(row) + "\n");
	} catch {
		// (The list is the person's account of the run; the check itself is below.)
	}
}

// Returns: ``text`` in a heredoc ``node`` reads (an end word no line of it is).
function heredoc(text) {
	let end = "HASKAP_OPENCODE_CODE";
	while (text.split("\n").includes(end)) end += "_";
	return `node --input-type=module <<'${end}'\n${text}\n${end}`;
}

// Returns: The parts ``text`` is shown to the check in, each with ``head`` (its first line,
//   given the part's number and their count): the whole text when it fits, else overlapping
//   parts.
function parts(text, head) {
	const whole = head(0, 1) + heredoc(text);
	if (whole.length <= MAX_SHOWN) return [whole];
	const room = MAX_SHOWN - head(99999, 99999).length - 64;
	const step = room - OVERLAP;
	const count = Math.ceil(Math.max(text.length - OVERLAP, 1) / step);
	const out = [];
	for (let i = 0; i < count; i++) {
		out.push(head(i + 1, count) + heredoc(text.slice(i * step, i * step + room)));
	}
	return out;
}

// Returns: Haskap's answer ({allowed, reason}) about ``commands`` (the parts of one file, as
//   shown), waiting for it; every failure is a refusal.
function ask(commands) {
	if (!CHECK) return { allowed: false, reason: "Haskap's safety check is not reachable" };
	try {
		const r = Bun.spawnSync([PYTHON, "-I", CHECK], {
			stdin: Buffer.from(JSON.stringify({ commands, cwd: process.cwd() })),
			stdout: "pipe", stderr: "inherit",
			env: { HASKAP_RISK_SOCKET: env.HASKAP_RISK_SOCKET || "",
				...(env.SystemRoot ? { SystemRoot: env.SystemRoot } : {}) },
			timeout: ASK_TIMEOUT_MS * Math.max(commands.length, 1),
		});
		const a = JSON.parse(r.stdout.toString("utf8").trim().split("\n").pop() || "{}");
		return typeof a.allowed === "boolean" ? a : { allowed: false, reason: "no answer" };
	} catch (e) {
		return { allowed: false, reason: `the check could not be asked (${e.code || e})` };
	}
}

// Haskap's answers by sha256: each file's code is asked about once.
const answers = new Map();

// Returns: Haskap's answer about ``file``'s ``bytes``, shown as ``what``.
function verdict(file, bytes, what) {
	const sha = sha256(bytes);
	if (answers.has(sha)) return { ...answers.get(sha), sha };
	let answer;
	if (file.endsWith(".node")) {
		answer = ask([`# ${what}: a native addon, loaded into OpenCode's own process\n`
			+ `node -e 'process.dlopen(module, ${JSON.stringify(file)})'  # sha256 ${sha}`]);
	} else {
		answer = ask(parts(bytes.toString("utf8"), (i, n) =>
			`# ${what}${n > 1 ? ` (part ${i} of ${n})` : ""}, loaded into OpenCode's own `
			+ "process\n"));
	}
	answer = { allowed: !!answer.allowed, reason: answer.reason || "" };
	answers.set(sha, answer);
	return { ...answer, sha };
}

// Returns: The Bun loader for ``file``'s extension.
function loaderOf(file) {
	if (/\.[cm]?ts$/.test(file)) return "ts";
	if (file.endsWith(".tsx")) return "tsx";
	if (file.endsWith(".jsx")) return "jsx";
	return "js";
}

// Returns: The files ``entry`` (a plugin file, or a folder Bun resolves to its main file)
//   loads: it and every file of its import graph, as Bun resolves each import.
function graph(entry) {
	let start = entry;
	try {
		if (fs.statSync(entry).isDirectory()) start = Bun.resolveSync(entry, process.cwd());
	} catch {
		return [];
	}
	const seen = new Set();
	const stack = [real(start)];
	while (stack.length) {
		const file = stack.pop();
		if (seen.has(file) || isTrusted(file) || FOREIGN.test(file)) continue;
		seen.add(file);
		if (!CODE.test(file)) continue;
		let text = "";
		try {
			text = fs.readFileSync(file, "utf8");
		} catch {
			continue;
		}
		let imports = [];
		try {
			imports = new Bun.Transpiler({ loader: loaderOf(file) }).scanImports(text);
		} catch {
			imports = [];
		}
		for (const i of imports) {
			const s = i.path;
			if (!s || isBuiltin(s) || /^(?:node|bun):/.test(s) || OWN_SPEC.test(s)) continue;
			try {
				stack.push(real(Bun.resolveSync(s, path.dirname(file))));
			} catch {
				// (One Bun cannot find fails as OpenCode loads it, as without Haskap.)
			}
		}
	}
	return [...seen].filter((f) => CODE.test(f) || f.endsWith(".node"));
}

// The files checked and allowed before OpenCode starts: loaded by Bun itself.
const allowed = new Set();
if (serving) {
	for (const e of spec.entries || []) {
		const what = `OpenCode plugin ${e.rel}`;
		let refused = 0;
		for (const file of graph(e.path)) {
			let bytes;
			try {
				bytes = fs.readFileSync(file);
			} catch (err) {
				noted({ plugin: e.rel, file: named(file), allowed: false,
					reason: `unreadable (${err.code || err})` });
				refused++;
				continue;
			}
			const a = verdict(file, bytes, `${what}: ${named(file)}`);
			noted({ plugin: e.rel, file: named(file), sha256: a.sha, allowed: a.allowed,
				reason: a.reason });
			if (a.allowed) {
				allowed.add(file);
			} else {
				refused++;
				process.stderr.write(`Haskap's safety check refused ${named(file)} of the `
					+ `project's plugin ${e.rel}: ${a.reason || "no reason given"}.\n`);
			}
		}
		if (!refused) process.stderr.write(`Haskap checked the project's plugin ${e.rel}.\n`);
	}
}

const quote = (s) => s.replace(/[.*+?^${}()|[\]\\/]/g, "\\$&");
// Every file of code but OpenCode's own program, Haskap's folders, the packages OpenCode gives
// a plugin, and the files allowed above (those too with RECHECK: their answers are kept, so
// each is asked about again only when its bytes changed).
const skip = [
	"/\\$bunfs/", "B:[\\\\/]~BUN[\\\\/]",
	...trusted.map((r) => quote(r + path.sep)),
	...(RECHECK ? [] : [...allowed].map((f) => quote(f) + "$")),
];
const FILTER = new RegExp(`^(?!(?:${skip.join("|")}))(?!.*${FOREIGN.source}).*${CODE.source}`);

// Returns: What Bun loads for ``file`` (its checked ``text``): TypeScript and ES modules as
//   they are; CommonJS through Node's module wrapper, its exports given as an object's.
function contents(file, text) {
	const cjs = file.endsWith(".cjs") || file.endsWith(".cts") || (file.endsWith(".js")
		&& /\b(?:module\.exports|exports\.[\w$]+\s*=|require\s*\()/.test(text)
		&& !/^\s*(?:import\s[^(]|export\s)/m.test(text));
	if (!cjs) return { contents: text, loader: loaderOf(file) };
	const m = new Module(file, null);
	m.filename = file;
	m.paths = Module._nodeModulePaths(path.dirname(file));
	m._compile(text, file);
	m.loaded = true;
	const ex = m.exports;
	return { exports: ex && typeof ex === "object" ? { default: ex, ...ex } : { default: ex },
		loader: "object" };
}

Bun.plugin({
	name: "haskap-check",
	setup(build) {
		build.onLoad({ filter: FILTER }, (args) => {
			const file = args.path;
			let bytes;
			try {
				bytes = fs.readFileSync(file);
			} catch (e) {
				throw new Error(`Haskap could not read ${named(file)} to check it (${e.code || e})`);
			}
			const a = verdict(file, bytes, `a file loaded into OpenCode: ${named(file)}`);
			noted({ file: named(file), sha256: a.sha, allowed: a.allowed, reason: a.reason,
				as: "loaded" });
			if (!a.allowed) {
				process.stderr.write(`Haskap's safety check refused ${named(file)}: `
					+ `${a.reason || "no reason given"}.\n`);
				throw new Error(`Haskap's safety check refused ${named(file)}: `
					+ `${a.reason || "no reason given"}`);
			}
			return contents(file, bytes.toString("utf8"));
		});
	},
});
