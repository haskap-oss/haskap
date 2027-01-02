# tests/entries/test_qwen_chats.py
# Purpose: Checks that a chat of Qwen Code is whole in its file also on a slow disk
#   (adapters/qwen_code_adapter/preload/haskap_chats.mjs): its lines are there in their order when it ends,
#   also of several chats at once; a line that cannot be written fails as it does without it, one the disk
#   refuses afterwards fails the next, which is written too; nothing else it writes is changed; it is loaded
#   for the versions looked at alone. And with the pinned program in its jail, that the next run has the answer.
# Used by: pytest (scripts/run_tests.py collects it). Skipped where Node, bubblewrap or Qwen Code is missing.

from __future__ import annotations

import dataclasses
import json
import shutil
import subprocess
import sys

import pytest

from adapters.qwen_code_adapter import surfaces
from harness.entries import registry
from harness.entries import run as entry_run
from tests.entries import test_projects_apart as apart

_home = apart._home
node = pytest.mark.skipif(not (sys.platform.startswith("linux") and shutil.which("node")),
                          reason="Node is missing here, or this is not Linux")
# A disk that takes ``ms`` for each request to have a file on it, and refuses one named "bad".
SLOW = """
import fs from "node:fs";
const { dirname } = await import("node:path"), { fileURLToPath } = await import("node:url");
const at = dirname(fileURLToPath(import.meta.url)) + "/any", open = fs.promises.open;
fs.writeFileSync(at, "");
const any = await open(at, "r+"), kind = Object.getPrototypeOf(any), sync = kind.sync;
await any.close();
kind.sync = async function () {
	await new Promise((done) => setTimeout(done, %d));
	if (fs.readlinkSync(`/proc/self/fd/${this.fd}`).endsWith("bad.jsonl")) {
		throw Object.assign(new Error("the disk refused it"), { code: "EIO" });
	}
	return sync.call(this);
};
"""
# Writes as jsonl-utils.ts writeLine does: a file's next line when the one before is written.
WRITE = """
import fs from "node:fs";
const tails = new Map();
const line = (file, value) => {
	const next = (tails.get(file) ?? Promise.resolve()).then(() => fs.promises.appendFile(
		file, Buffer.from(JSON.stringify(value) + "\\n", "utf8"), { flush: true }));
	tails.set(file, next.catch(() => {}));
	return next;
};
const ended = () => Promise.race([Promise.all(tails.values()), new Promise((r) => setTimeout(r, 2000))]);
"""


# Returns: What ``script`` prints, after WRITE in ``at`` (its chats folder there), its disk slow by ``ms``;
#   ``chats``: with Haskap's code.
def _script(at, script: str, ms: int = 700, chats: bool = True) -> str:
    (at / "chats").mkdir(exist_ok=True)
    (at / "slow.mjs").write_text(SLOW % ms, encoding="utf-8")
    (at / "write.mjs").write_text(WRITE + script, encoding="utf-8")
    loads = [f"--import={(at / 'slow.mjs').as_uri()}", *([f"--import={surfaces.CHATS.as_uri()}"] if chats else [])]
    return subprocess.run(["node", *loads, "write.mjs"], cwd=at, capture_output=True, text=True, check=True,
                          timeout=60).stdout.strip()


def _lines(file) -> list:
    return [json.loads(x) for x in file.read_text(encoding="utf-8").splitlines()]


@node
@pytest.mark.parametrize("chats", [True, False])
def test_every_line_is_there_when_it_ends(tmp_path, chats):
    _script(tmp_path, """
for (let n = 0; n < 40; n++) for (const chat of "abc") line(`chats/${chat}.jsonl`, [chat, n]);
await ended();
process.exit(0);
""", chats=chats)
    for chat in "abc":
        got = _lines(tmp_path / "chats" / f"{chat}.jsonl")
        # (Without it Qwen Code ends before they are written: what this is for.)
        assert got == [[chat, n] for n in range(40)] if chats else len(got) < 10


@node
def test_a_line_that_cannot_be_written_fails_as_before(tmp_path):
    (tmp_path / "chats").mkdir()
    (tmp_path / "chats" / "full.jsonl").symlink_to("/dev/full")
    script = """
const said = async (file, value) => line(file, value).then(() => "written", (e) => e.code);
console.log(await said("chats/full.jsonl", 1), await said("none/chats/a.jsonl", 1));
"""
    assert _script(tmp_path, script) == _script(tmp_path, script, chats=False) == "ENOSPC ENOENT"


@node
def test_what_the_disk_refuses_fails_the_next_line(tmp_path):
    assert _script(tmp_path, """
const said = async (value) => line("chats/bad.jsonl", value).then(() => "written", (e) => e.code);
console.log(await said(1));
await new Promise((r) => setTimeout(r, 300));
console.log(await said(2));
""", ms=50).split() == ["written", "EIO"]
    assert _lines(tmp_path / "chats" / "bad.jsonl") == [1, 2]


@node
def test_nothing_else_it_writes_is_changed(tmp_path):
    assert _script(tmp_path, """
const took = async (...given) => {
	const from = Date.now();
	await fs.promises.appendFile(...given);
	return Date.now() - from >= 300;
};
const bytes = Buffer.from("1\\n");
console.log(await took("chats/a.jsonl", bytes, { flush: true }), await took("other.jsonl", bytes, { flush: true }),
	await took("chats/a.json", bytes, { flush: true }), await took("chats/a.jsonl", "1\\n", { flush: true }),
	await took("chats/a.jsonl", bytes, { flush: true, mode: 0o600 }));
""", ms=300) == "false true true true true"


def test_it_is_loaded_for_the_versions_looked_at_alone(tmp_path):
    def given(version) -> dict:
        (tmp_path / "package.json").write_text(json.dumps({"version": version}), encoding="utf-8")
        env = {"HASKAP_CLIENT_ONLY": "KEY", "NODE_OPTIONS": "--first"}
        surfaces.chats(tmp_path, env)
        return env

    for version in surfaces.CHATS_OF:
        assert given(version) == {"HASKAP_CLIENT_ONLY": "KEY,NODE_OPTIONS",
                                  "NODE_OPTIONS": f"--first --import={surfaces.CHATS.as_uri()}"}
    without = {"HASKAP_CLIENT_ONLY": "KEY", "NODE_OPTIONS": "--first"}
    assert given("99.0.0") == given(None) == without
    (tmp_path / "package.json").unlink()
    surfaces.chats(tmp_path, env := dict(without))
    assert env == without


def test_the_pinned_version_is_one_looked_at():
    # (A newer one: look at its writeLine, then name it in surfaces.CHATS_OF.)
    package = json.loads((surfaces.HERE / "package.json").read_text(encoding="utf-8"))
    assert package["dependencies"]["@qwen-code/qwen-code"] in surfaces.CHATS_OF


def test_the_next_run_has_the_answer_also_on_a_slow_disk(tmp_path, monkeypatch):
    go = apart._run("qwen-code", tmp_path)
    theirs = entry_run.load_runner(registry.get("qwen-code"))
    prepare = theirs.prepare

    def slow(ctx):
        plan, at = prepare(ctx), ctx.scratch / "slow.mjs"
        at.write_text(SLOW % 1200, encoding="utf-8")
        assert surfaces.CHATS.as_uri() in plan.env["NODE_OPTIONS"]
        return dataclasses.replace(plan, env={
            **plan.env, "NODE_OPTIONS": f"--import={at.as_uri()} {plan.env['NODE_OPTIONS']}"})

    monkeypatch.setattr(theirs, "prepare", slow)
    monkeypatch.setattr(entry_run, "load_runner", lambda _entry: theirs)
    go("a", apart.ONE, "SECRETWORDS\n", "", "SECRETANSWER")
    monkeypatch.setattr(theirs, "prepare", prepare)
    said, _line = go("b", apart.ONE, apart._task("qwen", "--continue"), "", "Fine.")
    assert "SECRETWORDS" in said and "SECRETANSWER" in said
