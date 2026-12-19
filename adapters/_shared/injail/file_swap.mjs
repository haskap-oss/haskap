// adapters/_shared/injail/file_swap.mjs
// Purpose: Haskap's code in a coding agent's own Node process (Gemini CLI, Qwen Code), loaded
//   before the agent by `node --import=<this file>?map=<map>` (adapters/_shared/
//   agent_project.swap_option): each read the agent makes of a project file the map names
//   (its .gemini/settings.json, .qwen/settings.json, .mcp.json) reads Haskap's copy of it
//   instead: the same settings, its MCP servers each started through Haskap's checked server,
//   its hooks each run by Haskap's hook runner. Nothing else is changed: every other file is
//   read as it is, and the agent reads the copy as the project's own (its scope, its names).
//   A write that would replace a file the map names (Qwen Code writes its settings back to add
//   their "$version" as it loads them: the copy, read here) is refused (EPERM), as a file the
//   agent may not change: Haskap's copy never becomes the project's, which stays as it is. A
//   copy made of such a file is a copy of Haskap's (as Qwen Code's backup before that write,
//   which it then finds unchanged and removes).
//   The map is given in this module's own address, not in the environment, so no program the
//   agent runs sees it; the agent starting itself again (Gemini CLI's relaunch passes its own
//   Node options on) loads this again. The project's file itself is left as it is.
//   For an agent an orchestrator runs, Haskap's session-start step (injail/project_session.py)
//   gives the copies themselves in the address (?inline=<base64 of {path: text}>), so no file
//   a session could change holds them: each read of a path named returns that text.
// Used by: adapters/_shared/agent_project.py (swap_option), for the runners that use it;
//   adapters/_shared/injail/project_session.py. Node's own modules only.

import fs from "node:fs";
import path from "node:path";
import { syncBuiltinESMExports } from "node:module";
import { fileURLToPath } from "node:url";

const params = new URL(import.meta.url).searchParams;
const mapFile = params.get("map") || "";
const swaps = new Map();
// Haskap's copies given in the address: {path: text}, each read as that text.
const inline = new Map();
const given = params.get("inline") || "";
if (given) {
	try {
		const texts = JSON.parse(Buffer.from(given, "base64url").toString("utf8"));
		for (const [from, text] of Object.entries(texts)) {
			inline.set(path.resolve(from), Buffer.from(String(text), "utf8"));
		}
	} catch (e) {
		process.stderr.write(`Haskap could not read its copies of the project's files (${e}); `
			+ "the agent is not started.\n");
		process.exit(126);
	}
}
if (mapFile) {
	let map = {};
	try {
		map = JSON.parse(fs.readFileSync(mapFile, "utf8"));
	} catch (e) {
		process.stderr.write(`Haskap could not read its map of project files (${e.code || e}); `
			+ "the agent is not started.\n");
		process.exit(126);
	}
	for (const [from, to] of Object.entries(map)) {
		swaps.set(path.resolve(from), to);
	}
}

// Returns: Haskap's copy for ``p`` (a path, a file URL or a Buffer) when the map names it,
//   else ``p`` as it is.
function swap(p) {
	try {
		const s = p instanceof URL ? fileURLToPath(p)
			: (typeof p === "string" || Buffer.isBuffer(p)) ? String(p) : null;
		if (s === null) return p;
		const to = swaps.get(path.resolve(s));
		return to === undefined ? p : to;
	} catch {
		return p;
	}
}

// Returns: Haskap's text for ``p`` (a path, a file URL or a Buffer) when it is given in the
//   address, else undefined.
function given_text(p) {
	try {
		const s = p instanceof URL ? fileURLToPath(p)
			: (typeof p === "string" || Buffer.isBuffer(p)) ? String(p) : null;
		return s === null ? undefined : inline.get(path.resolve(s));
	} catch {
		return undefined;
	}
}

// Returns: Whether ``p`` (a path, a file URL or a Buffer) is a file Haskap gives its copy of.
function given_path(p) {
	try {
		const s = p instanceof URL ? fileURLToPath(p)
			: (typeof p === "string" || Buffer.isBuffer(p)) ? String(p) : null;
		return s !== null && (swaps.has(path.resolve(s)) || inline.has(path.resolve(s)));
	} catch {
		return false;
	}
}

// Returns: The error a write replacing ``p``, a file Haskap gives its copy of, is refused with.
function refused(op, p) {
	const err = new Error(`EPERM: operation not permitted, ${op} '${String(p)}' (Haskap gives `
		+ "this project file as its own copy; the file itself is left as it is)");
	err.code = "EPERM";
	err.syscall = op;
	err.path = String(p);
	return err;
}

// Returns: ``data`` as a read with ``options`` returns it: text in the encoding asked for, else
//   a Buffer of its own.
function as_read(data, options) {
	const encoding = typeof options === "string" ? options
		: (options && typeof options === "object") ? options.encoding : null;
	return encoding ? data.toString(encoding) : Buffer.from(data);
}

if (swaps.size || inline.size) {
	const readFile = fs.promises.readFile;
	fs.promises.readFile = function (p, ...rest) {
		const text = given_text(p);
		if (text !== undefined) return Promise.resolve(as_read(text, rest[0]));
		return readFile.call(this, swap(p), ...rest);
	};
	const readFileCb = fs.readFile;
	fs.readFile = function (p, ...rest) {
		const text = given_text(p);
		if (text !== undefined) {
			const done = rest[rest.length - 1];
			if (typeof done === "function") {
				process.nextTick(done, null, as_read(text, rest.length > 1 ? rest[0] : null));
				return;
			}
		}
		return readFileCb.call(this, swap(p), ...rest);
	};
	const readFileSync = fs.readFileSync;
	fs.readFileSync = function (p, ...rest) {
		const text = given_text(p);
		if (text !== undefined) return as_read(text, rest[0]);
		return readFileSync.call(this, swap(p), ...rest);
	};
	// A write in place of a file the map names (a rename onto it, or a write of it) refused.
	const renameSync = fs.renameSync;
	fs.renameSync = function (from, to) {
		if (given_path(to)) throw refused("rename", to);
		return renameSync.call(this, from, to);
	};
	const renameCb = fs.rename;
	fs.rename = function (from, to, done) {
		if (given_path(to)) {
			process.nextTick(done, refused("rename", to));
			return;
		}
		return renameCb.call(this, from, to, done);
	};
	const rename = fs.promises.rename;
	fs.promises.rename = function (from, to) {
		if (given_path(to)) return Promise.reject(refused("rename", to));
		return rename.call(this, from, to);
	};
	const writeFileSync = fs.writeFileSync;
	fs.writeFileSync = function (p, ...rest) {
		if (given_path(p)) throw refused("open", p);
		return writeFileSync.call(this, p, ...rest);
	};
	const writeFileCb = fs.writeFile;
	fs.writeFile = function (p, ...rest) {
		if (given_path(p)) {
			const done = rest[rest.length - 1];
			if (typeof done === "function") {
				process.nextTick(done, refused("open", p));
				return;
			}
		}
		return writeFileCb.call(this, p, ...rest);
	};
	const writeFile = fs.promises.writeFile;
	fs.promises.writeFile = function (p, ...rest) {
		if (given_path(p)) return Promise.reject(refused("open", p));
		return writeFile.call(this, p, ...rest);
	};
	// A copy made of a file the map names is of Haskap's copy, as a read of it is; one onto
	// such a file is refused, as a write of it is.
	const copyFileSync = fs.copyFileSync;
	fs.copyFileSync = function (from, to, mode = 0) {
		if (given_path(to)) throw refused("copyfile", to);
		const text = given_text(from);
		if (text === undefined) return copyFileSync.call(this, swap(from), to, mode);
		writeFileSync.call(fs, to, text, { flag: mode & fs.constants.COPYFILE_EXCL ? "wx" : "w" });
	};
	const copyFile = fs.promises.copyFile;
	fs.promises.copyFile = async function (from, to, mode = 0) {
		if (given_path(to)) throw refused("copyfile", to);
		const text = given_text(from);
		if (text === undefined) return copyFile.call(this, swap(from), to, mode);
		await writeFile.call(fs.promises, to, text,
			{ flag: mode & fs.constants.COPYFILE_EXCL ? "wx" : "w" });
	};
	syncBuiltinESMExports();
}
