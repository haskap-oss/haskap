// adapters/qwen_code_adapter/preload/haskap_programs.mjs
// Purpose: Haskap's code in Qwen Code's own processes in its ``commands`` and ``channel`` entry
//   points and in every run that has the person's own set-up, loaded before it by Node's --import
//   (NODE_OPTIONS, set by the adapter's runner). That set-up and what Qwen Code writes in it (a tool
//   server added with `qwen mcp add`, an extension's, a status line) name programs as they please,
//   so every program Qwen Code starts through Node goes through Haskap's:
//   * its own program again (`qwen review run` starts `qwen --prompt ...`): as it is, with the run's
//     grant and this file, and with this process's own connection whatever the caller gave. One
//     that gives an option Haskap decides (SPEC "refused") is a program like any other;
//   * Haskap's own tool servers (the system's python, isolated, on a script of Haskap's): as they are;
//   * a line for a shell (`sh -c`): Haskap's bash, which checks it (injail/gemini_shell.py);
//   * git and gh: Haskap's, confined and without the grant (github.py);
//   * a program of Qwen Code's own package (its ripgrep): as it is, without the grant;
//   * a program Haskap wrote for this run ("written": sealed folders): as it is;
//   * any other: Haskap's checked server (injail/checked_server.py): checked first, then confined,
//     without the grant, its own programs checked as they start.
//   Its shell tool's terminals (node-pty) start the bash its PATH has, Haskap's already.
//   HASKAP_QWEN_PROGRAMS: {"package": its folder, "entries": [other files that start it],
//   "server", "bash", "git", "gh", "own": [folders of Haskap's tools], "written": [folders], "refused": [options]}.
// Used by: adapters/qwen_code_adapter/runner.py. Node's own modules only.

import child from "node:child_process";
import fs from "node:fs";
import { syncBuiltinESMExports } from "node:module";
import path from "node:path";

const SPEC = JSON.parse(process.env.HASKAP_QWEN_PROGRAMS || "{}");
// What would load code into a program of Haskap's before its check.
const LOADS = /^(?:LD_\w*|DYLD_\w*|BASH_FUNC_.*|BASH_ENV|ENV|SHELLOPTS|BASHOPTS|PS4|PROMPT_COMMAND|GCONV_PATH|PYTHON\w*|NODE_\w*)$/;
// What a process of its own is given as this one has it: its connection and Haskap's settings.
const OURS = /^(?:HASKAP_\w*|NODE_\w*|OPENAI_\w*|QWEN_CODE_SYSTEM_\w*|PATH|SHELL)$/;
const held = Object.fromEntries(Object.entries(process.env).filter(([k]) => OURS.test(k)));
const secret = new Set(["HASKAP_QWEN_PROGRAMS", ...(process.env.HASKAP_CLIENT_ONLY || "").split(",")]);
const given = Object.fromEntries(Object.entries(held)
	.filter(([k]) => k.startsWith("HASKAP_") && !secret.has(k)));

const within = (file, folder) => file === folder || file.startsWith(folder + path.sep);
// Returns: The file ``name`` really is, "" for none.
function real(name) {
	try {
		return fs.realpathSync(name);
	} catch {
		return "";
	}
}
const NODE = real(process.execPath);
// The grants themselves, which no program but its own is given under any name.
const grants = [...secret].map((k) => process.env[k]).filter((v) => v && v.length >= 16 && v !== process.env.HASKAP_QWEN_PROGRAMS);
const without = (text) => grants.reduce((t, g) => t.replaceAll(g, ""), String(text));
const quoted = (words) => words.map((w) => `'${String(w).replace(/'/g, "'\\''")}'`).join(" ");

// Returns: Whether node's arguments ``args`` start Qwen Code's own program, with no option of Node's
//   that loads other code and none Haskap decides.
function ownProgram(args) {
	let at = 0;
	while (/^--(?:expose-gc|max-old-space-size=\d+)$/.test(args[at] || "")) at++;
	const entry = args[at] ? real(args[at]) : "";
	if (!entry || !(within(entry, SPEC.package) || SPEC.entries.includes(entry))) return false;
	const end = args.indexOf("--", at + 1);
	return !args.slice(at + 1, end < 0 ? undefined : end)
		.some((a) => SPEC.refused.includes(String(a).split("=", 1)[0]));
}

// Returns: [the program, its arguments, its environment] ``file`` is started as instead.
function through(file, args, env) {
	const f = String(file), base = path.basename(f);
	let words = args.map(String);
	const cleaned = () => ({
		...Object.fromEntries(Object.entries(env)
			.filter(([k]) => !LOADS.test(k) && !k.startsWith("HASKAP_") && !secret.has(k))
			.map(([k, v]) => [k, without(v)])),
		...given,
	});
	if (f.includes("/") && real(f) === NODE && ownProgram(words)) {
		// (Its stand-in of a model runs a program of the project inside itself: no grant for it.)
		if (words.includes("mock-provider")) return [f, words, cleaned()];
		const theirs = Object.fromEntries(Object.entries(env)
			.filter(([k]) => !LOADS.test(k) && !OURS.test(k)));
		return [f, words, { ...theirs, ...held }];
	}
	if (f === "/usr/bin/python3" && words[0] === "-I"
		&& SPEC.own.some((d) => within(path.resolve(words[1] || ""), d))) {
		// (Its environment is the one Qwen Code was given for it: a grant of its own.)
		const theirs = Object.fromEntries(Object.entries(env).filter(([k]) => !LOADS.test(k)));
		return [f, words, { ...theirs, ...given }];
	}
	words = words.map(without);
	if (SPEC.written.some((d) => within(path.resolve(f), d)) || f === SPEC.bash || f === SPEC.git || f === SPEC.server) return [f, words, cleaned()];
	// (Its own ripgrep, unless it is told a program to start.)
	if (f.includes("/") && real(f) !== NODE && within(real(f), SPEC.package)
		&& !words.some((a) => /^--(?:pre|hostname-bin)(?:=|$)/.test(a))) return [f, words, cleaned()];
	// (A shell on a script is a program like any other.)
	if (/^(?:ba)?sh$/.test(base) && /^-l?c$/.test(words[0]) && /^(?:(?:\/usr)?\/bin\/)?\w+$/.test(f)) return [SPEC.bash, words, cleaned()];
	if (f === "git" || f === "/usr/bin/git") return [SPEC.git, words, cleaned()];
	if (f === "gh") return [SPEC.gh, words, cleaned()];
	return [SPEC.server, ["-c", quoted([f, ...words])], cleaned()];
}

// (Every program started beside this one: spawn, exec, execFile and fork end here.)
const start = child.ChildProcess.prototype.spawn;
child.ChildProcess.prototype.spawn = function (options) {
	const env = Object.fromEntries((options.envPairs || []).map((p) => {
		const at = p.indexOf("=", 1);
		return [p.slice(0, at), p.slice(at + 1)];
	}));
	const [file, args, theirs] = through(options.file, (options.args || []).slice(1), env);
	return start.call(this, {
		...options, file, args: [file, ...args],
		envPairs: Object.entries(theirs).map(([k, v]) => `${k}=${v}`),
	});
};
// (And those it waits for. A line for a shell is ["/bin/sh", "-c", line].)
const { spawnSync, execFileSync } = child;
// Returns: ``call``'s arguments for (file, args, options) through Haskap's.
function waited(file, args, options) {
	const { shell, ...rest } = options || {};
	const [f, a] = shell
		? [typeof shell === "string" ? shell : "/bin/sh", ["-c", [file, ...args].join(" ")]] : [file, args];
	const [f2, a2, env] = through(f, a, { ...(rest.env || process.env) });
	return [f2, a2, { ...rest, env }];
}
const list = (args, options) => (Array.isArray(args) ? [args, options] : [[], args ?? options]);
child.spawnSync = (file, args, options) => spawnSync(...waited(file, ...list(args, options)));
child.execFileSync = (file, args, options) => execFileSync(...waited(file, ...list(args, options)));
child.execSync = (line, options) =>
	execFileSync(...waited(line, [], { ...options, shell: options?.shell || true }));
syncBuiltinESMExports();
