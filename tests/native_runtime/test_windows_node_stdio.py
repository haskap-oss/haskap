# tests/native_runtime/test_windows_node_stdio.py
# Purpose: Checks that Node starts programs with pipes inside Haskap's Windows jail
#   (harness/runtime/windows_node_stdio.cjs, loaded through the NODE_OPTIONS
#   windows_jail.WinJail.rewrite_env gives every jailed program). Without it Node's first
#   spawn with a pipe never returns there: an AppContainer may create named pipes only under
#   "\\.\pipe\LOCAL\", and libuv retries its own pipe names without end.
# Used by: pytest (scripts/run_tests.py collects it).
# Real processes: the pinned Node in a real AppContainer of this PC, starting the Python
# running these tests; skipped off Windows, without the sandbox, or without the pinned Node.

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from harness.runtime import jail, toolchains, windows_jail

pytestmark = pytest.mark.skipif(sys.platform != "win32" or bool(windows_jail.problem()),
                                reason="Windows' sandbox")

# Each way Node starts a program, with what it must give back (ESM, as the Kimi Code CLI
# imports child_process).
SCRIPT = r"""
import { spawn, exec, execFile, spawnSync, execSync, execFileSync } from 'node:child_process';
const PY = process.argv[2];
const ECHO = "import sys; d=sys.stdin.buffer.read(); sys.stdout.buffer.write(d.upper()); sys.stderr.write('E'+str(len(d)))";
const out = {};
const run = (name, fn) => new Promise(res => {
  const t = setTimeout(() => { out[name] = 'timeout'; res(); }, 20000);
  fn(v => { clearTimeout(t); out[name] = v; res(); });
});
await run('stdin_to_end', done => {
  const p = spawn(PY, ['-c', ECHO]); let o = '', e = '';
  p.stdout.on('data', d => o += d); p.stderr.on('data', d => e += d);
  p.on('close', code => done({code, o, e}));
  p.stdin.end('héllo');
});
// What is written last, right before the end, reaches a child that reads slowly too.
await run('stdin_in_two_writes', done => {
  const SLOW = "import sys,time; time.sleep(0.5); a=sys.stdin.buffer.readline(); b=sys.stdin.buffer.read(); print(len(a), len(b))";
  const p = spawn(PY, ['-c', SLOW]); let o = '';
  p.stdout.on('data', d => o += d); p.on('close', code => done({code, o: o.trim()}));
  p.stdin.write('first\n'); p.stdin.end('x'.repeat(200000));
});
await run('large_output', done => {
  const p = spawn(PY, ['-c', "import sys; sys.stdout.write('x'*3000000)"]); let n = 0;
  p.stdout.on('data', d => n += d.length); p.on('close', code => done({code, n}));
});
await run('unread_output_still_closes', done => {
  const p = spawn(PY, ['-c', "print('hi')"]); p.on('close', code => done(code));
});
await run('missing_program', done => {
  const p = spawn('C:\\nonexistent\\x.exe', []); p.on('error', e => done(e.code));
});
// A pipe past the first three carries both ways (Chrome's DevTools pipe: commands on fd 3,
// answers on fd 4), written to before the child has connected.
await run('extra_pipes_both_ways', done => {
  const CHILD = "const fs=require('fs');const b=Buffer.alloc(64);" +
    "const n=fs.readSync(3,b,0,64,null);fs.writeSync(4,'pong '+b.subarray(0,n));";
  const p = spawn(process.execPath, ['-e', CHILD], {stdio: ['ignore', 'pipe', 'pipe', 'pipe', 'pipe']});
  let got = '';
  p.stdio[4].on('data', d => got += d);
  p.stdio[3].write('ping');
  p.on('close', code => done({code, got}));
});
await run('exec', done => exec('echo exec-ok', (e, so) => done(so.trim())));
await run('execFile_exit', done => execFile(PY, ['-c', 'import sys; sys.exit(3)'], e => done(e && e.code)));
const r = spawnSync(PY, ['-c', ECHO], {input: 'abc', encoding: 'utf8'});
out.spawnSync = {s: r.status, o: r.stdout, e: r.stderr};
out.execSync = execSync('echo sync-ok', {encoding: 'utf8'}).trim();
out.execFileSync = execFileSync(PY, ['-c', 'print(7)']).toString().trim();
try { execFileSync(PY, ['-c', 'import sys; sys.stderr.write("bad"); sys.exit(2)'], {stdio: 'pipe'}); }
catch (e) { out.execFileSync_fail = [e.status, e.message.endsWith('\nbad')]; }
console.log(JSON.stringify(out));
"""


# Checks that every way Node starts a program works in the jail: input to its end, in one
#   write or more, output
# of any size, 'close' after unread output, a missing program's error, pipes past the first
# three both ways, exec and execFile,
# and the synchronous calls with their input, output and failures.
def test_node_starts_programs_with_pipes_inside_the_jail(tmp_path):
    node = toolchains.node()
    if node is None:
        pytest.skip("the pinned Node is not installed")
    program = Path(node["bin"]) / "node.exe"
    work = tmp_path / "w"
    work.mkdir()
    (work / "t.mjs").write_text(SCRIPT, encoding="utf-8")
    layout = jail.JailSpec(chdir=work, mounts=(jail.ro(program.parent), jail.rw(work),
                                               ("--unshare-net",)))
    argv = jail.argv(layout, [str(program), str(work / "t.mjs"), sys.executable],
                     missing=RuntimeError("no sandbox"))
    env = {k: os.environ[k] for k in ("SystemRoot", "LOCALAPPDATA") if k in os.environ}
    p = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", timeout=180,
                       env=env, cwd=work, check=False)
    assert p.returncode == 0, p.stderr[-2000:]
    got = json.loads(p.stdout.strip().splitlines()[-1])
    assert got == {
        "stdin_to_end": {"code": 0, "o": "H\u00e9LLO", "e": "E6"},
        "stdin_in_two_writes": {"code": 0, "o": "6 200000"},
        "large_output": {"code": 0, "n": 3000000},
        "unread_output_still_closes": 0,
        "missing_program": "ENOENT",
        "extra_pipes_both_ways": {"code": 0, "got": "pong ping"},
        "exec": "exec-ok",
        "execFile_exit": 3,
        "spawnSync": {"s": 0, "o": "ABC", "e": "E3"},
        "execSync": "sync-ok",
        "execFileSync": "7",
        "execFileSync_fail": [2, True],
    }


# fork's IPC channel both ways (messages sent before the child is ready wait for it), the
# child's disconnect, a silent child's output beside its channel, and a child that sends its
# last message and ends.
FORK_SCRIPT = r"""
import { fork } from 'node:child_process';
import { writeFileSync } from 'node:fs';
writeFileSync('echo.cjs', "process.on('message', m => { if (m === 'bye') { process.disconnect(); return; } " +
  "process.send({echo: m}); }); process.send('ready');");
writeFileSync('once.cjs', "console.log('out'); process.send({last: process.connected});");
const out = {};
const run = (name, fn) => new Promise(res => {
  const t = setTimeout(() => { out[name] = 'timeout'; res(); }, 20000);
  fn(v => { clearTimeout(t); out[name] = v; res(); });
});
await run('round_trip', done => {
  const c = fork('./echo.cjs'); const got = [];
  c.on('message', m => { got.push(m); if (got.length === 3) c.send('bye'); });
  c.on('disconnect', () => got.push('disconnect'));
  c.on('close', code => done({code, got, connected: c.connected}));
  c.send({a: 1}); c.send('héllo');
});
await run('silent_last_message', done => {
  const c = fork('./once.cjs', [], {silent: true}); let o = ''; const got = [];
  c.stdout.on('data', d => o += d); c.on('message', m => got.push(m));
  c.on('close', code => done({code, o: o.trim(), got}));
});
console.log(JSON.stringify(out));
"""


# Checks that fork's IPC channel works in the jail, where libuv's own channel cannot be made:
# messages both ways, in order, the child's disconnect, and 'close' after the channel's end.
def test_fork_talks_with_its_child_inside_the_jail(tmp_path):
    node = toolchains.node()
    if node is None:
        pytest.skip("the pinned Node is not installed")
    program = Path(node["bin"]) / "node.exe"
    work = tmp_path / "w"
    work.mkdir()
    (work / "t.mjs").write_text(FORK_SCRIPT, encoding="utf-8")
    layout = jail.JailSpec(chdir=work, mounts=(jail.ro(program.parent), jail.rw(work),
                                               ("--unshare-net",)))
    argv = jail.argv(layout, [str(program), str(work / "t.mjs")],
                     missing=RuntimeError("no sandbox"))
    env = {k: os.environ[k] for k in ("SystemRoot", "LOCALAPPDATA") if k in os.environ}
    p = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", timeout=900,
                       env=env, cwd=work, check=False)
    assert p.returncode == 0, p.stderr[-2000:]
    got = json.loads(p.stdout.strip().splitlines()[-1])
    assert got == {
        "round_trip": {"code": 0, "connected": False, "got": [
            "ready", {"echo": {"a": 1}}, {"echo": "héllo"}, "disconnect"]},
        "silent_last_message": {"code": 0, "o": "out", "got": [{"last": True}]},
    }


# Each way Node starts a program, with what the program (see.py, beside it) sees of
# HASKAP_GRANT_T (none, when HASKAP_CLIENT_ONLY names it) and of HASKAP_KEEP_T (kept), the
# agent's own environment passed whole or not at all.
SCRUB_SCRIPT = r"""
import { spawn, exec, execFile, spawnSync, execSync, execFileSync } from 'node:child_process';
const [PY, SEE] = process.argv.slice(2);
const out = {self: process.env.HASKAP_GRANT_T};
const env = {...process.env};
const run = (name, fn) => new Promise(res => fn(v => { out[name] = String(v).trim(); res(); }));
const read = (p, done) => { let o = ''; p.stdout.on('data', d => o += d); p.on('close', () => done(o)); };
await run('spawn', done => read(spawn(PY, [SEE]), done));
await run('spawn_env', done => read(spawn(PY, [SEE], {env}), done));
await run('execFile', done => execFile(PY, [SEE], {env}, (e, so) => done(e ? e.message : so)));
await run('exec', done => exec(`"${PY}" "${SEE}"`, (e, so) => done(e ? e.message : so)));
out.spawnSync = spawnSync(PY, [SEE], {env, encoding: 'utf8'}).stdout.trim();
out.execSync = execSync(`"${PY}" "${SEE}"`, {encoding: 'utf8'}).trim();
out.execFileSync = execFileSync(PY, [SEE]).toString().trim();
console.log(JSON.stringify(out));
"""


# Checks that the variables HASKAP_CLIENT_ONLY names stay with the agent's own Node and reach
# none of the programs it starts, by any of Node's ways, whatever environment it passes (any
# case of the name, as Windows names variables), and that every other variable reaches them.
def test_a_client_only_variable_reaches_no_program_node_starts_in_the_jail(tmp_path):
    node = toolchains.node()
    if node is None:
        pytest.skip("the pinned Node is not installed")
    program = Path(node["bin"]) / "node.exe"
    work = tmp_path / "w"
    work.mkdir()
    (work / "t.mjs").write_text(SCRUB_SCRIPT, encoding="utf-8")
    (work / "see.py").write_text(
        "import os\nprint(os.environ.get('HASKAP_GRANT_T', 'none') + '/'"
        " + os.environ.get('haskap_keep_t', 'none'))\n", encoding="utf-8")
    layout = jail.JailSpec(chdir=work, mounts=(jail.ro(program.parent), jail.rw(work),
                                               ("--unshare-net",)))
    argv = jail.argv(layout, [str(program), str(work / "t.mjs"), sys.executable,
                              str(work / "see.py")], missing=RuntimeError("no sandbox"))
    env = {k: os.environ[k] for k in ("SystemRoot", "LOCALAPPDATA") if k in os.environ}
    env.update({"HASKAP_GRANT_T": "hx-secret", "HASKAP_KEEP_T": "kept",
                "HASKAP_CLIENT_ONLY": "OTHER_T, haskap_grant_t"})
    p = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", timeout=180,
                       env=env, cwd=work, check=False)
    assert p.returncode == 0, p.stderr[-2000:]
    got = json.loads(p.stdout.strip().splitlines()[-1])
    seen = "none/kept"
    assert got == {"self": "hx-secret", "spawn": seen, "spawn_env": seen, "execFile": seen,
                   "exec": seen, "spawnSync": seen, "execSync": seen, "execFileSync": seen}


# Checks that every jailed program is given Node's stdio help and the flags Node needs there,
# once, after any NODE_OPTIONS of its own, and that the help is readable in the jail.
def test_every_jailed_program_gets_nodes_stdio_help_and_may_read_it(tmp_path):
    work = tmp_path / "w"
    work.mkdir()
    made = windows_jail.build(jail.JailSpec(chdir=work, mounts=(jail.rw(work),)), ["prog.exe"],
                              scratch_parent=str(tmp_path / "s"))
    try:
        opts = made.rewrite_env({})["NODE_OPTIONS"]
        assert opts == ("--preserve-symlinks --preserve-symlinks-main --require "
                        f'"{windows_jail.NODE_STDIO.as_posix()}"')
        assert "\\" not in opts
        again = made.rewrite_env({"NODE_OPTIONS": "--max-old-space-size=64"})["NODE_OPTIONS"]
        assert again == "--max-old-space-size=64 " + opts
        assert made.rewrite_env({"NODE_OPTIONS": opts})["NODE_OPTIONS"] == opts
        grants = {os.path.normcase(p): a for p, a in made.plan["grants"]}
        assert grants[os.path.normcase(os.path.realpath(windows_jail.NODE_STDIO))] == "read"
        # A home named as $HOME is the one a Windows program looks for too.
        assert made.rewrite_env({"HOME": "C:\\h"})["USERPROFILE"] == "C:\\h"
        assert made.rewrite_env({"HOME": "C:\\h", "USERPROFILE": "C:\\u"})["USERPROFILE"] == "C:\\u"
    finally:
        made.close()
