// adapters/qwen_code_adapter/preload/haskap_chats.mjs
// Purpose: Haskap's code in Qwen Code's own processes, loaded before it by Node's --import
//   (NODE_OPTIONS, surfaces.chats): a chat is whole in its file as soon as its lines are written.
//   Qwen Code writes each line of a chat and waits until the disk has it before it writes the next,
//   and it gives the lines still waiting 2 seconds when it ends. On a slow or busy disk the last ones,
//   the answer among them, were lost without a word. Here a line counts as written once the system has
//   it (every program then reads it, and it stays when Qwen Code ends or is stopped), and the disk is
//   asked for it behind that, one file at a time, several lines at once.
//   Only what its chat writer does is changed (jsonl-utils.ts writeLine: a Buffer appended to
//   chats/<id>.jsonl, {flush: true} and nothing else); all else is Node's as it is. The next line is
//   written only after the one before, as it was, so the lines keep their order. A line that cannot be
//   written fails as it did; one the disk then refuses has the next line of its file, written too, fail.
// Used by: adapters/qwen_code_adapter/surfaces.py (chats), for the versions that write so. Node's own
//   modules only.

import fs from "node:fs";

const CHAT = /(?:^|[\\/])chats[\\/][^\\/]+\.jsonl$/;
const append = fs.promises.appendFile;
const open = fs.promises.open;
// The files with lines the disk has yet to be asked for, and why it refused a file's.
const waiting = new Set(), refused = new Map();
let asking = false;

// Asks the disk for the files of ``waiting``, one after the other, until there are none.
async function ask() {
	asking = true;
	for (const file of waiting) {
		waiting.delete(file);
		let handle;
		try {
			handle = await open(file, "r+");
		} catch {
			continue;       // (Moved or removed meanwhile.)
		}
		try {
			await handle.sync();
		} catch (e) {
			refused.set(file, e);
		}
		await handle.close().catch(() => {});
	}
	asking = false;
}

async function line(file, data) {
	await append(file, data);
	waiting.add(file);
	if (!asking) ask();
	// (Qwen Code writes no more of a chat once a line failed: this one is in the file, as it was.)
	const why = refused.get(file);
	if (why) {
		refused.delete(file);
		throw why;
	}
}

fs.promises.appendFile = function appendFile(file, data, options, ...more) {
	const chat = typeof file === "string" && CHAT.test(file) && Buffer.isBuffer(data)
		&& options?.flush === true && Object.keys(options).length === 1 && !more.length;
	return chat ? line(file, data) : append.call(this, file, data, options, ...more);
};
