// adapters/pi_adapter/preload/haskap_pi_preload.mjs
// Purpose: Haskap's code in pi's own Node process, loaded before pi (`node --import=<this file>`,
//   set by adapters/pi_adapter/runner.py, or NODE_OPTIONS for a hosted pi: injail/
//   project_session.py), for a run given the project's own extensions (.pi/extensions, with the
//   task's `pi: --approve` line): an extension is JavaScript or TypeScript pi runs in its own
//   process, so each is checked as it loads, as Roo Code CLI's custom tools are:
//   * pi loads an extension, and everything it imports (its relative files and the packages of
//     the project's node_modules alike), through jiti, which reads each file, transpiles it and
//     runs it with Node's vm.runInThisContext (its dist/jiti.cjs): that function is Haskap's
//     here, so the code of every file it runs whose path is outside pi's pinned installation and
//     Haskap's own folders (HASKAP_PI_CHECK "trusted") is shown to Haskap's safety check (the
//     run's risk service, through injail/code_check.py) as the program it is, before it runs,
//     and the code checked is the code run; a file longer than the check reads at once is shown
//     in overlapping parts, each checked;
//   * every module Node itself loads from outside those folders (a data: module jiti falls back
//     to, a module an extension imports natively) is shown to the check the same way, by
//     Node's own module hooks (module.registerHooks), its source the bytes checked;
//   * a file refused, or unreadable, is not run: its load throws, and pi does without the
//     extension that needed it (it records a load error and goes on, as for any extension that
//     fails to load). What was checked, and refused, is said on standard error and kept in
//     Haskap's list (HASKAP_PI_CHECK "record"), which the outcome names.
//   Its variables (NODE_OPTIONS among them) are then taken out of this process's environment, so
//   no program pi starts loads this file or sees them.
//   On Windows the check is asked by the system Python (HASKAP_PYTHON, set by the runner there:
//   "/usr/bin/python3" names it only on the jail's own command line), with Windows' system
//   folder (SystemRoot), which Python starts with there.
// Used by: adapters/pi_adapter/runner.py, adapters/_shared/injail/project_session.py. Node's own
//   modules only.

import { spawnSync } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import { registerHooks, syncBuiltinESMExports } from "node:module";
import path from "node:path";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const env = process.env;
let spec = {};
try {
	spec = JSON.parse(env.HASKAP_PI_CHECK || "{}") || {};
} catch {
	spec = {};
}
delete env.HASKAP_PI_CHECK;
if ((env.NODE_OPTIONS || "").includes("haskap_pi_preload")) {
	// (Only Haskap's own option: the rest of NODE_OPTIONS is the orchestrator's, as it was.)
	const rest = env.NODE_OPTIONS.split(/\s+/).filter((o) => o && !o.includes("haskap_pi_preload"));
	if (rest.length) env.NODE_OPTIONS = rest.join(" ");
	else delete env.NODE_OPTIONS;
}
const CHECK = spec.check || "";
const RECORD = spec.record || "";
// Haskap's check refuses a longer command line (harness.runtime.risk_checker.MAX_COMMAND_CHARS),
// and what each part of a longer file overlaps the one before by.
const MAX_SHOWN = 16000;
const OVERLAP = 2000;
// The Python the check is asked by, and what it is given beside the risk socket.
const WINDOWS = process.platform === "win32";
const PYTHON = WINDOWS && env.HASKAP_PYTHON ? env.HASKAP_PYTHON : "/usr/bin/python3";
const PYTHON_ENV = WINDOWS && env.SystemRoot ? { SystemRoot: env.SystemRoot } : {};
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
// (A file in the project by its relative path, written with "/" on Windows too, as it is shown
// and said everywhere else.)
const named = (f) => {
	const cwd = process.cwd();
	const shown = f.startsWith(cwd + path.sep) ? path.relative(cwd, f) : f;
	return WINDOWS ? shown.split(path.sep).join("/") : shown;
};
const sha256 = (text) => crypto.createHash("sha256").update(text).digest("hex");

// Writes one row of what was checked (or refused) to Haskap's list of it (best effort).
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
	let end = "HASKAP_PI_CODE";
	while (text.split("\n").includes(end)) end += "_";
	return `node <<'${end}'\n${text}\n${end}`;
}

// Returns: The parts ``text`` is shown to the check in, each with ``head``.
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

// Returns: Haskap's answer ({allowed, reason}) about ``commands``; every failure a refusal.
function ask(commands) {
	if (!CHECK) return { allowed: false, reason: "Haskap's safety check is not reachable" };
	const r = spawnSync(PYTHON, ["-I", CHECK], {
		input: JSON.stringify({ commands, cwd: process.cwd() }),
		env: { ...PYTHON_ENV, HASKAP_RISK_SOCKET: env.HASKAP_RISK_SOCKET || "" },
		windowsHide: true,
		timeout: ASK_TIMEOUT_MS * Math.max(commands.length, 1), encoding: "utf8",
	});
	try {
		const a = JSON.parse(String(r.stdout || "").trim().split("\n").pop() || "{}");
		return typeof a.allowed === "boolean" ? a : { allowed: false, reason: "no answer" };
	} catch {
		return { allowed: false, reason: `no answer (${r.error ? r.error.code || r.error : "none"})` };
	}
}

// Haskap's answers by sha256: each code is asked about once.
const answers = new Map();

// Returns: Haskap's answer about ``code`` run as ``file`` (recorded, and said when refused).
function verdict(file, code, how) {
	const sha = sha256(code);
	let a = answers.get(sha);
	if (a === undefined) {
		a = ask(parts(code, (i, n) => `# pi extension code ${named(file)}`
			+ `${n > 1 ? ` (part ${i} of ${n})` : ""}, ${how} in pi's own process\n`));
		a = { allowed: !!a.allowed, reason: a.reason || "" };
		answers.set(sha, a);
		noted({ file: named(file), sha256: sha, allowed: a.allowed, reason: a.reason });
		if (!a.allowed) {
			process.stderr.write(`Haskap's safety check refused ${named(file)}, so pi does not `
				+ `run it: ${a.reason || "no reason given"}.\n`);
		}
	}
	return a;
}

const refusal = (file, a) =>
	new Error(`Haskap's safety check refused ${named(file)}: ${a.reason || "no reason given"}`);

// jiti's way of running each file it loads.
const runInThisContext = vm.runInThisContext;
vm.runInThisContext = function (code, options, ...rest) {
	const file = typeof options === "string" ? options : options && options.filename;
	if (typeof file === "string" && file && !file.startsWith("node:")) {
		const where = file.startsWith("file:") ? fileURLToPath(file) : file;
		if (!isTrusted(real(where))) {
			const a = verdict(where, String(code), "run");
			if (!a.allowed) throw refusal(where, a);
		}
	}
	return runInThisContext.call(this, code, options, ...rest);
};
syncBuiltinESMExports();

// Node's own loads (import and require alike): those from outside the trusted folders checked.
registerHooks({
	load(url, context, nextLoad) {
		const result = nextLoad(url, context);
		let file = "";
		if (url.startsWith("file:")) {
			file = real(fileURLToPath(url));
			if (isTrusted(file)) return result;
		} else if (url.startsWith("data:")) {
			file = url.slice(0, 64) + "...";
		} else {
			return result;
		}
		if (result.format === "builtin") return result;
		if (file.endsWith(".node")) {
			// (A native addon: shown by its path and sha256, its machine code not read.)
			const a = verdict(file, `process.dlopen(module, ${JSON.stringify(file)})  // sha256 `
				+ crypto.createHash("sha256").update(fs.readFileSync(file)).digest("hex"),
			"loaded as a native addon");
			if (!a.allowed) throw refusal(file, a);
			return result;
		}
		const source = result.source;
		const code = source == null ? (file && !url.startsWith("data:")
			? fs.readFileSync(file, "utf8") : "") : (typeof source === "string" ? source
			: Buffer.from(source).toString("utf8"));
		const a = verdict(file, code, "loaded");
		if (!a.allowed) throw refusal(file, a);
		return result;
	},
});
