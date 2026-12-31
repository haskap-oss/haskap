# tests/entries/test_native_helpers.py
# Purpose: haskap-helper (harness/platform/shared/sandbox-helpers), the native form of the per-tool-call helpers in a
#   jail, against the Python scripts it stands in for (adapters/_shared/injail/: the reference),
#   byte for byte: each helper is run both ways on the same inputs (thousands of generated hook
#   payloads, argument lists, environments, transcripts and answers of a fake risk service and
#   meter), and its standard output, standard error, exit status, every request it sent and
#   every file it left, and for the helpers that become a command the command's whole start
#   (argv, environment bytes in order, working directory, ignored and blocked signals,
#   no_new_privs, open descriptors, and whether it can read a process outside its Landlock
#   domain) must be the same. Where Python dies of an uncaught exception, only the traceback's
#   last line is compared (the binary prints that line, not the frames before it).
#   What waits in front of Haskap's MCP servers in a jail answers as they do, and holds no Python until
#   a tool of theirs is called.
#   Also: the binary acts only for unchanged scripts (an edited copy runs the Python), the
#   runners' lookup (helper_bin) finds and binds it, and no file beside the scripts shadows a
#   module they import.
# Used by: pytest (needs a built haskap-helper: cargo build --release in harness/platform/shared/sandbox-helpers; skipped
#   without one, an error under HASKAP_HELPERS=native).

from __future__ import annotations

import concurrent.futures
import contextlib
import json
import os
import random
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

from adapters._shared.injail import helper_bin
from harness.runtime import winsock_unix
from tests.support import helper_backend

ROOT = Path(helper_bin.ROOT)
SHARED = Path(helper_bin.HERE)
PYTHON = "/usr/bin/python3"
BINARY = helper_bin.built()
SEED = 20261210

pytestmark = pytest.mark.skipif(BINARY is None, reason="no current haskap-helper is built "
                                                       "(cargo build --release in harness/platform/shared/sandbox-helpers)")


# The Python reference runs as the scripts are run in a jail, whatever switch the session has.
@pytest.fixture(autouse=True)
def _unswitched(monkeypatch):
    monkeypatch.setattr(subprocess.Popen, "__init__", helper_backend._ORIGINAL)


# ------------------------------------------------------------------------- fakes and running


# A Unix socket service standing in for the run's risk service, the meter or the sign-in hold:
# it records each request line it is sent and answers it with ``answer`` (bytes; None: closes
# at once; "hold": keeps the connection open, unanswered, until closed).
class Fake:
    def __init__(self, path: str, answer=b'{"allowed": true}\n') -> None:
        self.path, self.answer, self.got = path, answer, []
        self.sock = winsock_unix.unix_listen(path, 64)
        self.held: list = []
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(conn,), daemon=True).start()

    def _one(self, conn) -> None:
        conn.settimeout(30)
        data = b""
        try:
            while b"\n" not in data:
                chunk = conn.recv(65536)
                if not chunk:
                    break
                data += chunk
        except OSError:
            pass
        self.got.append(data)
        try:
            if self.answer == "hold":
                self.held.append(conn)
                return
            if self.answer is not None:
                conn.sendall(self.answer)
        except OSError:
            pass
        conn.close()

    # Stops it: shut down first, which (unlike close alone) wakes the accept its thread waits in.
    def close(self) -> None:
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()
        for c in self.held:
            c.close()


# Returns: (returncode, stdout, stderr) of ``argv`` with environment ``env`` (a dict, or a list
#   of raw entries, given exactly by an execve of their own) and ``stdin``.
def run(argv, env, stdin=b"", cwd=None, timeout=200):
    if isinstance(env, list):
        argv = [PYTHON, "-I", "-c", RAW_EXEC, json.dumps([os.fsdecode(a) for a in argv]),
                json.dumps([os.fsdecode(e) for e in env])]
        env = {}
    p = subprocess.run(argv, env=env, input=stdin, capture_output=True, timeout=timeout, cwd=cwd,
                       check=False)
    return p.returncode, p.stdout, p.stderr


# Starts argv[0] with exactly the environment entries given (duplicates and all), by execve,
# with no signal blocked (a threaded test process's spawn can leave some blocked, which the
# command would inherit either way).
RAW_EXEC = r"""
import ctypes, json, os, signal, sys
signal.pthread_sigmask(signal.SIG_SETMASK, [])
argv = [os.fsencode(a) for a in json.loads(sys.argv[1])]
env = [os.fsencode(e) for e in json.loads(sys.argv[2])]
A = (ctypes.c_char_p * (len(argv) + 1))(*argv, None)
E = (ctypes.c_char_p * (len(env) + 1))(*env, None)
ctypes.CDLL(None).execve(argv[0], A, E)
raise SystemExit("execve failed")
"""


# Returns: ``stderr`` as compared: a Python traceback reduced to its last line, and without the
#   dynamic loader's complaints about an LD_PRELOAD it cannot load (Python is a dynamic program
#   and ld.so says so once more for it; the binary is static and loads nothing:
#   docs/reference/architecture.md, In-jail helpers).
def comparable(stderr: bytes) -> bytes:
    stderr = b"".join(line for line in stderr.splitlines(keepends=True)
                      if not line.startswith(b"ERROR: ld.so: "))
    if b"Traceback (most recent call last):" in stderr:
        head, _, tail = stderr.partition(b"Traceback (most recent call last):")
        stderr = head + tail.rstrip(b"\n").rsplit(b"\n", 1)[-1] + b"\n"
    # (Python 3.14's RecursionError names the stack it used, which no other process can match.)
    if stderr.startswith(b"RecursionError: "):
        stderr = b"RecursionError\n"
    return stderr


# Returns: (the Python script's outcome, the binary's) for helper ``name`` run with ``args``,
#   each with a fresh copy of ``setup(folder)``'s fakes: setup returns (env, fakes) for a folder
#   of its own; the outcome includes what each fake was sent and ``after(folder)``'s report.
def both(name, args, setup, stdin=b"", after=None, cwd=None):
    out = []
    for argv0 in ([PYTHON, "-I"], [BINARY]):
        folder = tempfile.mkdtemp(prefix="nh")
        try:
            env, fakes = setup(folder)
            got = run([*argv0, str(SHARED / name), *args], env, stdin,
                      cwd=cwd(folder) if callable(cwd) else cwd)
            time.sleep(0.01) if fakes else None
            sent = [list(f.got) for f in fakes]
            for f in fakes:
                f.close()
            report = after(folder) if after else None
            out.append((got[0], got[1], comparable(got[2]), sent, report))
        finally:
            shutil.rmtree(folder, ignore_errors=True)
    return out


# Asserts every case of ``cases`` (each a callable returning both()'s pair) is the same both
#   ways, running them four at a time; names the first that is not.
def all_same(cases, label):
    def one(i):
        py, native = cases[i]()
        return i, py, native

    bad = []
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        for i, py, native in pool.map(one, range(len(cases))):
            if py != native:
                bad.append((i, py, native))
    assert not bad, f"{label}: {len(bad)} of {len(cases)} differ; first: case {bad[0][0]}\n" \
                    f"python: {bad[0][1]!r}\nnative: {bad[0][2]!r}"


# ------------------------------------------------------------------------- generated inputs

ODD = ["", " ", "ls -la", "echo 'a b' \"c\"", "rm -rf /", "a\nb\r\nc\td", "\x00\x01\x1f\x7f",
       "é ü ß 中文 русский", "🦀🚀", "\u2028\u2029\u00a0\u3000", "\ud800", "\udcff", "\ud83d\ude00",
       "\ud83d", "'\"\\", "$(whoami) `id` ;&|<>", "-c", "--", "*?[", "\\u0041",
       "x" * 300, "\ufeff", "\U0010ffff", "\x85\x1c"]
NUMBERS = [0, 1, -1, 2 ** 70, 1.5, -0.0, 1e16, 1e15, 1e-5, 1e-4, 123456789.123456789, 1e300,
           float("nan"), float("inf"), float("-inf"), True, False, None, 10 ** 4299]


# Returns: A random JSON-able value, nested up to ``depth``.
def value(r: random.Random, depth: int = 2):
    k = r.random()
    if k < 0.45 or depth <= 0:
        return r.choice(ODD) if r.random() < 0.7 else r.choice(NUMBERS)
    if k < 0.75:
        return [value(r, depth - 1) for _ in range(r.randint(0, 4))]
    return {r.choice(["command", "code", "a", "", "é", "\ud800", "op"]): value(r, depth - 1)
            for _ in range(r.randint(0, 3))}


# Returns: ``obj`` as JSON text bytes, written one of several ways (ASCII or not, compact or
#   not; lone surrogates as bytes Python's own surrogatepass would write).
def dumped(r: random.Random, obj) -> bytes:
    text = json.dumps(obj, ensure_ascii=r.random() < 0.6,
                      separators=r.choice([None, (",", ":")]))
    return text.encode("utf-8", "surrogatepass")


# Returns: ``data`` maybe broken one of the ways a payload can be (truncated, a BOM, a byte that
#   is not UTF-8, trailing text, a control character).
def broken(r: random.Random, data: bytes) -> bytes:
    k = r.random()
    if k < 0.75:
        return data
    return r.choice([
        lambda: data[:r.randint(0, max(0, len(data) - 1))],
        lambda: b"\xef\xbb\xbf" + data,
        lambda: data + b"\xff",
        lambda: data[:3] + b"\xc3" + data[3:],
        lambda: data + b" x",
        lambda: data + b"\n\n  ",
        lambda: data.replace(b'"', b'"\x01', 1),
        lambda: b"  ",
        lambda: b"",
        lambda: b"NaN",
        lambda: b"[" * 40000 + b"]" * 40000,
        lambda: b"[" * 70000,
        lambda: b'{"tool_name": "Bash", "tool_input": {"command": ' + b"1" * 4301 + b"}}",
        lambda: b'{"tool_name": "Bash", "tool_input": {"command": ' + b"1" * 4300 + b"}}",
        lambda: b'{"tool_name": "Bash", "tool_input": {"command": "\\ud83d\\u0041"}}',
        lambda: b'{"tool_name": "Bash", "tool_input": {"command": "\\x"}}',
        lambda: b'{"tool_name": "Bash", "a": 1, "a": 2, "tool_input": {"command": "x"}, '
                b'"tool_input": {"command": "y"}}',
    ])()


ANSWERS = [b'{"allowed": true}\n', b'{"allowed": false, "reason": "no"}\n',
           b'{"allowed": true, "note": "a note \\u00e9 \\ud800"}\n',
           b'{"allowed": true, "reason": "x", "note": ""}\n',
           b'{"allowed": false, "reason": null}\n', b'{"allowed": false, "reason": 5}\n',
           b'{"allowed": false, "reason": ["a", {"b": 1.0}], "note": "n"}\n',
           b'{"allowed": false, "reason": "\\ud800 \xc3\xa9 \\n tab\\t"}\n',
           b'{"allowed": "yes"}\n', b"[]\n", b"not json\n", b"\n", b"",
           b'{"allowed": true}', b'{"allowed": true}\nmore\n', None,
           b'\xef\xbb\xbf{"allowed": false, "reason": "bom"}\n',
           '{"allowed": false, "reason": "utf16"}\n'.encode("utf-16"),
           '{"allowed": false, "reason": "utf16le"}'.encode("utf-16-le") + b"\n",
           '{"allowed": false, "reason": "u32"}'.encode("utf-32-be") + b"\n",
           b'{"allowed": false, "reason": "\xff"}\n', b"x" * 70000,
           b'{"allowed": true, "note": ' + b"[" * 60000 + b"]" * 60000 + b"}\n",
           b'{"allowed": false, "reason": ' + b"[" * 50000 + b"]" * 50000 + b"}\n",
           b'{"allowed": true, "note": 1e999}\n', b'{"allowed": true, "note": NaN}\n',
           b'{"allowed": false, "reason": -0}\n', b'{"allowed": false, "reason": 1e16}\n']

CODE_TOOLS = [('{"exec_python": "code", "godot": {"arg": "script", "language": "gdscript"}, '
               '"client_manage": {"ops": ["status"]}, "blender": {"arg": "code", "language": '
               '"python", "ops": ["run", "eval"]}, "bad": {"arg": "code"}, "weird": 5}'),
              '["exec_python"]', '{"exec_python": ["code"]}', "{", '"exec_python"']
TOOLS = ["Bash", "Read", "terminal", "process_manage", "exec_python", "godot", "client_manage",
         "blender", "bad", "weird", "", "bash", "Bäsh", "🦀", 5, None, ["Bash"], {"x": 1}, True]


# Returns: The generated cases of the PreToolUse hook: (stdin, environment entries, answer).
def hook_cases(n: int) -> list:
    r = random.Random(SEED)
    out = []
    for i in range(n):
        event = {}
        if r.random() < 0.95:
            event["tool_name"] = r.choice(TOOLS)
        k = r.random()
        if k < 0.6:
            ti = {"command": value(r, 2) if r.random() < 0.5 else r.choice(ODD)}
            for key in ("code", "script", "data", "op"):
                if r.random() < 0.3:
                    ti[key] = r.choice(["status", "run", "eval", "x"]) if key == "op" \
                        else value(r, 1)
            event["tool_input"] = ti
        elif k < 0.8:
            event["tool_input"] = r.choice([None, [], "str", 5, {}, {"command": None}])
        for key in ("cwd", "working_dir"):
            if r.random() < 0.4:
                event[key] = r.choice(["/x/y", "", None, 5, ["a"], "é\ud800"])
        if r.random() < 0.05:
            event["tool_input"] = {"command": "x" * r.choice([100_000, 1_000_000])}
        if r.random() < 0.03:
            event = r.choice([[], "s", 5, None, [event]])
        stdin = broken(r, dumped(r, event))
        env = {"PATH": "/usr/bin:/bin"}
        lang = r.choice(["C.UTF-8"] * 6 + ["en_US.UTF-8", None, "C", "xx_YY.UTF-8", "POSIX"])
        if lang:
            env["LANG"] = lang
        if r.random() < 0.05:
            env["LC_ALL"] = r.choice(["C", "C.UTF-8", ""])
        if r.random() < 0.5:
            env["HASKAP_CODE_TOOLS"] = r.choice(CODE_TOOLS)
        if r.random() < 0.3:
            env["HASKAP_SHELL_TOOLS"] = r.choice(['["Bash", "terminal"]', '"Bash"',
                                                  '{"Bash": 1}', "5", "x", "[]", ""])
        if r.random() < 0.3:
            env["HASKAP_INPUT_TOOLS"] = r.choice(['{"process_manage": "data"}',
                                                  '{"process_manage": ["x"]}', "[]", "{"])
        if r.random() < 0.4:
            env["HASKAP_HOOK_NOTES"] = r.choice(["1", "0", "1 "])
        if r.random() < 0.2:
            env["HASKAP_HOOK_DENY_JSON"] = r.choice(["1", "true"])
        risk = r.choice(["fake"] * 8 + ["unset", "empty", "missing", "file", "long", "dir"])
        answer = r.choice(ANSWERS)
        signin = r.choice([None, None, "fake", "missing"])
        out.append((stdin, env, risk, answer, signin))
    return out


# Returns: (environment, fakes) for a hook case in ``folder``.
def hook_setup(env, risk, answer, signin, folder):
    env = dict(env)
    fakes = []
    path = os.path.join(folder, "r.sock")
    if risk == "fake":
        fakes.append(Fake(path, answer))
        env["HASKAP_RISK_SOCKET"] = path
    elif risk == "empty":
        env["HASKAP_RISK_SOCKET"] = ""
    elif risk == "missing":
        env["HASKAP_RISK_SOCKET"] = path
    elif risk == "file":
        Path(path).write_text("", encoding="utf-8")
        env["HASKAP_RISK_SOCKET"] = path
    elif risk == "dir":
        env["HASKAP_RISK_SOCKET"] = folder
    elif risk == "long":
        env["HASKAP_RISK_SOCKET"] = "/tmp/" + "x" * 120
    if signin in ("fake", "hold"):
        s = os.path.join(folder, "s.sock")
        fakes.append(Fake(s, b"x" if signin == "fake" else "hold"))
        env["HASKAP_SIGNIN_SOCKET"] = s
    elif signin == "missing":
        env["HASKAP_SIGNIN_SOCKET"] = os.path.join(folder, "none.sock")
    return env, fakes


# ------------------------------------------------------------------------- the PreToolUse hook


def test_the_hook_is_the_same_on_thousands_of_generated_payloads():
    cases = []
    for stdin, env, risk, answer, signin in hook_cases(3000):
        def case(stdin=stdin, env=env, risk=risk, answer=answer, signin=signin):
            return both("pretooluse_hook.py", [str(SHARED)],
                        lambda f: hook_setup(env, risk, answer, signin, f), stdin)
        cases.append(case)
    all_same(cases, "pretooluse_hook")


# Payloads that reach the risk service (a shell tool's, an input tool's or a code tool's call,
# well formed, with the tools' variables well formed), each command a generated value and each
# answer one of the fake's: what is asked and what is answered, both ways.
def test_the_hook_asks_and_answers_the_same_on_generated_commands():
    r = random.Random(SEED + 5)
    cases = []
    for i in range(2000):
        tool = r.choice(["Bash"] * 5 + ["terminal", "process_manage", "exec_python", "godot",
                                        "blender", "client_manage"])
        ti = {"command": r.choice([r.choice(ODD), value(r, 3), "".join(
            r.choice(ODD) for _ in range(r.randint(1, 5)))])}
        ti.update({"code": value(r, 2), "script": r.choice(ODD + [None, 5, ["a"]]),
                   "data": r.choice(ODD + [None, "", 0]), "op": r.choice(["run", "eval", 5])})
        event = {"tool_name": tool, "tool_input": ti}
        if r.random() < 0.7:
            event[r.choice(["cwd", "working_dir"])] = r.choice(["/w", "/é \ud800", "", 0, [1]])
        stdin = dumped(r, event)
        env = {"LANG": r.choice(["C.UTF-8", "C.UTF-8", "en_US.UTF-8"]),
               "HASKAP_SHELL_TOOLS": '["Bash", "terminal"]',
               "HASKAP_INPUT_TOOLS": '{"process_manage": "data"}',
               "HASKAP_CODE_TOOLS": CODE_TOOLS[0]}
        if r.random() < 0.5:
            env["HASKAP_HOOK_NOTES"] = "1"
        if r.random() < 0.3:
            env["HASKAP_HOOK_DENY_JSON"] = "1"
        answer = r.choice(ANSWERS)

        def case(stdin=stdin, env=env, answer=answer):
            return both("pretooluse_hook.py", [str(SHARED)],
                        lambda f: hook_setup(env, "fake", answer, None, f), stdin)
        cases.append(case)
    all_same(cases, "pretooluse_hook asked")


# Its folder argument: absent (the script's own), another folder with the same risk_client, one
# without (Python's import fails), an empty one (the current folder); and arguments that are not
# UTF-8.
def test_the_hook_is_the_same_whatever_folder_it_is_given(tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    shutil.copy(SHARED / "risk_client.py", other)
    empty = tmp_path / "empty"
    empty.mkdir()
    changed = tmp_path / "changed"
    changed.mkdir()
    (changed / "risk_client.py").write_text(
        (SHARED / "risk_client.py").read_text(encoding="utf-8") + "\n# changed\n", encoding="utf-8")
    payload = b'{"tool_name": "Bash", "tool_input": {"command": "ls"}}'
    cases = []
    for args in ([], [str(other)], [str(empty)], [str(changed)], [""], [os.fsencode("/x\xff")]):
        for answer in (b'{"allowed": true}\n', b'{"allowed": false, "reason": "r"}\n'):
            def case(args=args, answer=answer):
                return both("pretooluse_hook.py", args,
                            lambda f: hook_setup({"LANG": "C.UTF-8"}, "fake", answer, None, f),
                            payload)
            cases.append(case)
    all_same(cases, "pretooluse_hook folders")


# Standard input, output or error closed, as a host may start a hook.
def test_the_hook_is_the_same_with_a_stream_closed():
    for closed in ("0<&-", "1>&-", "2>&-", "1>&- 2>&-"):
        got = []
        for argv0 in (f"{PYTHON} -I", BINARY):
            folder = tempfile.mkdtemp(prefix="nh")
            env, fakes = hook_setup({"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}, "fake",
                                    b'{"allowed": false, "reason": "\\ud800r"}\n', None, folder)
            line = (f"echo '{{\"tool_name\": \"Bash\", \"tool_input\": {{\"command\": \"x\"}}}}' "
                    f"| {argv0} {SHARED}/pretooluse_hook.py {SHARED} {closed}")
            if closed.startswith("0"):
                line = f"{argv0} {SHARED}/pretooluse_hook.py {SHARED} {closed}"
            got.append((run(["/bin/sh", "-c", line], env), [f.got for f in fakes]))
            for f in fakes:
                f.close()
            shutil.rmtree(folder, ignore_errors=True)
        assert got[0] == got[1], closed


# A risk service that never answers: both give up after risk_client's 90 seconds the same way;
# a sign-in hold that never answers after 2.
@pytest.mark.slow
def test_the_hook_times_out_as_python_does():
    payload = b'{"tool_name": "Bash", "tool_input": {"command": "ls"}}'
    cases = [lambda: both("pretooluse_hook.py", [str(SHARED)],
                          lambda f: hook_setup({"LANG": "C.UTF-8"}, "fake", "hold", None, f),
                          payload),
             lambda: both("checked_shell.py", ["-c", "true"],
                          lambda f: hook_setup({"LANG": "C.UTF-8"}, "fake", "hold", None, f)),
             lambda: both("hook_check.py", [str(SHARED), "--", "true"],
                          lambda f: hook_setup({"LANG": "C.UTF-8", "TMPDIR": f}, "fake", "hold",
                                               None, f))]
    all_same(cases, "timeouts")
    started = time.monotonic()
    py, native = both("pretooluse_hook.py", [str(SHARED)],
                      lambda f: hook_setup({"LANG": "C.UTF-8"}, "fake", b'{"allowed": true}\n',
                                           "hold", f), payload)
    assert py == native and time.monotonic() - started < 60


# ------------------------------------------------------------------------- the meter hook

LINES = [
    {"type": "assistant", "message": {"id": "m1", "model": "claude-x", "usage": {
        "input_tokens": 5, "output_tokens": 7, "cache_read_input_tokens": 1.5}}},
    {"type": "assistant", "message": {"id": "m1", "model": "claude-x", "usage": {
        "input_tokens": 6, "output_tokens": 9}}},
    {"type": "assistant", "message": {"id": "m2", "model": "z-model", "usage": "bad"}},
    {"type": "assistant", "message": {"model": 5, "usage": {"a": [1, {"b": None}]}},
     "requestId": "req-1"},
    {"type": "assistant", "message": {"id": "", "usage": {}}, "requestId": "", "uuid": "u-1"},
    {"type": "assistant", "message": {"id": None}, "requestId": None},
    {"type": "assistant", "message": {"id": 0, "model": "é\ud800"}, "uuid": 0},
    {"type": "assistant", "message": {"id": ["x"], "model": "Ω"}},
    {"type": "assistant", "message": "not a dict"},
    {"type": "user", "message": {"id": "u"}},
    {"type": "assistant"},
    {"message": {"id": "nt"}},
    {"type": "assistant", "message": {"id": "big", "usage": {"n": 10 ** 40, "f": 1e300,
                                                              "nan": float("nan")}}},
    {"type": "assistant", "message": {"id": "\U0001f980", "usage": {"\u00e9": "\u2028"}}},
]
RAW_LINES = [b"not json", b"", b"[]", b"5", b'"s"', b"null", b"\xff\xfe broken",
             (b'{"type": "assistant", "message": {"id": "cr"}}\r{"type": "assistant", '
              b'"message": {"id": "cr2"}}'), b'{"type": "assistant",\r "message": {"id": "x"}}',
             b"\xef\xbb\xbf" + b'{"type": "assistant", "message": {"id": "bom"}}',
             b'{"type": "assistant", "message": {"id": "nest", "usage": ' + b"[" * 3000
             + b"]" * 3000 + b"}}", b"[" * 70000]


# Returns: The text of a generated transcript (``plain``: its lines all objects, so a tally
#   reaches the meter).
def transcript(r: random.Random, plain: bool = False) -> bytes:
    rows = []
    for _ in range(r.randint(0, 12)):
        if plain and r.random() < 0.9:
            rows.append(json.dumps(r.choice(LINES), ensure_ascii=r.random() < 0.5)
                        .encode("utf-8", "surrogatepass"))
        elif plain:
            rows.append(r.choice([b"not json", b"", b"\xff\xfe broken", RAW_LINES[7],
                                  RAW_LINES[8], RAW_LINES[9], RAW_LINES[10]]))
        elif r.random() < 0.75:
            rows.append(json.dumps(r.choice(LINES), ensure_ascii=r.random() < 0.5)
                        .encode("utf-8", "surrogatepass"))
        else:
            rows.append(r.choice(RAW_LINES[:-1] if r.random() < 0.9 else RAW_LINES))
    sep = r.choice([b"\n", b"\r\n", b"\r"])
    return sep.join(rows) + (sep if r.random() < 0.5 else b"")


# Returns: The generated cases of the meter hook: a function writing the session's files in a
#   folder and returning its standard input (``plain``: an event and transcripts that reach the
#   meter, mostly).
def meter_cases(n: int, plain: bool = False) -> list:
    r = random.Random(SEED + (7 if plain else 1))
    out = []
    for i in range(n):
        seed = r.random()

        def case(folder, seed=seed):
            q = random.Random(seed)
            stem_name = q.choice(["sess", "s*ess", "s?x", "s[1]", ".hidden", "sé\udcff", "a b"])
            base = Path(folder) / q.choice(["p", "p*q", "dir[x]"])
            base.mkdir(parents=True, exist_ok=True)
            main = base / f"{stem_name}.jsonl"
            if q.random() < (0.97 if plain else 0.9):
                main.write_bytes(transcript(q, plain))
            sub = base / stem_name / "subagents"
            if q.random() < 0.7:
                sub.mkdir(parents=True, exist_ok=True)
                for name in q.sample(["a.jsonl", "b.jsonl", ".h.jsonl", "c.txt", "z.jsonl",
                                      "d\udcff.jsonl", "é.jsonl", "dir.jsonl"], q.randint(0, 5)):
                    if name == "dir.jsonl":
                        (sub / name).mkdir(exist_ok=True)
                    else:
                        (sub / os.fsdecode(os.fsencode(name))).write_bytes(transcript(q, plain))
            event = {}
            if plain:
                event = {"session_id": q.choice(["abc-123_x", "a b/c\u00e9\u0661", "s\ud800"]),
                         "transcript_path": os.fsdecode(main)}
                if q.random() < 0.4:
                    event["agent_transcript_path"] = os.fsdecode(sub / "a.jsonl")
                return dumped(q, event)
            if q.random() < 0.9:
                event["session_id"] = q.choice(["abc-123_x", "", "a b/c\u00e9\u0661", 5, None,
                                                ["s1"], "s\ud800"])
            if q.random() < 0.9:
                event["transcript_path"] = q.choice([
                    os.fsdecode(main), os.fsdecode(main), str(base / "missing.jsonl"), "",
                    os.fsdecode(main).replace("/", "//"), str(main)[:-6], "rel.jsonl",
                    os.fsdecode(main) + "\x00", 5])
            if q.random() < 0.4:
                event["agent_transcript_path"] = q.choice([
                    os.fsdecode(sub / "a.jsonl"), os.fsdecode(main), "/nonexistent",
                    os.fsdecode(sub).replace("/", "//") + "/a.jsonl"])
            stdin = broken(q, dumped(q, event)) if q.random() < 0.9 else dumped(q, event)
            return stdin

        out.append(case)
    return out


@pytest.mark.parametrize("plain", [False, True], ids=["any", "tallied"])
def test_the_meter_hook_is_the_same_on_generated_sessions(plain):
    cases = []
    for make in meter_cases(700, plain):
        def case(make=make):
            out = []
            for argv0 in ([PYTHON, "-I"], [BINARY]):
                folder = tempfile.mkdtemp(prefix="nh")
                try:
                    stdin = make(folder)
                    meter = Fake(os.path.join(folder, "m.sock"), b'{"ok": true}\n')
                    got = run([*argv0, str(SHARED / "meter_hook.py"), meter.path],
                              {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}, stdin, cwd=folder)
                    meter.close()
                    sent = [g.replace(folder.encode(), b"<F>") for g in meter.got]
                    out.append((got, sent))
                finally:
                    shutil.rmtree(folder, ignore_errors=True)
            return out
        cases.append(case)
    all_same(cases, "meter_hook")


# No socket argument, a meter that is not there or does not answer, standard input that is not
# UTF-8 in a strict locale: nothing printed, exit 0, both ways.
def test_the_meter_hook_is_the_same_when_it_cannot_send(tmp_path):
    t = tmp_path / "t.jsonl"
    t.write_text(json.dumps(LINES[0]) + "\n", encoding="utf-8")
    event = json.dumps({"session_id": "s", "transcript_path": str(t)}).encode()
    cases = []
    for args, answer, stdin, lang in (([], b"", event, "C.UTF-8"),
                                      (["missing"], b"", event, "C.UTF-8"),
                                      (["fake"], None, event, "C.UTF-8"),
                                      (["fake"], b"{}\n", event + b"\xff", "en_US.UTF-8"),
                                      (["fake"], b"{}\n", event + b"\xff", "C.UTF-8")):
        def case(args=args, answer=answer, stdin=stdin, lang=lang):
            def setup(folder):
                fakes = []
                a = list(args)
                if a == ["fake"]:
                    fakes.append(Fake(os.path.join(folder, "m.sock"), answer))
                    a = [fakes[0].path]
                setup.args = a
                return {"LANG": lang}, fakes
            out = []
            for argv0 in ([PYTHON, "-I"], [BINARY]):
                folder = tempfile.mkdtemp(prefix="nh")
                env, fakes = setup(folder)
                got = run([*argv0, str(SHARED / "meter_hook.py"), *setup.args], env, stdin)
                out.append((got, [f.got for f in fakes]))
                for f in fakes:
                    f.close()
                shutil.rmtree(folder, ignore_errors=True)
            return out
        cases.append(case)
    all_same(cases, "meter_hook failures")


# ------------------------------------------------------------------------- the command's start

PROBE = r"""#!/bin/sh
# The whole start of the command a helper became (its tools by path: PATH is the case's).
echo "argv:"; /usr/bin/od -An -tx1 -v /proc/$$/cmdline | /usr/bin/tr -d ' \n'; echo
echo "env:"; /usr/bin/od -An -tx1 -v /proc/$$/environ | /usr/bin/tr -d ' \n'; echo
echo "cwd: $(pwd -P)"
# (Read by the shell's own builtins: dash blocks every signal while it forks a command, so a
# grep it started could read its status mid-fork and see them all blocked.)
while IFS= read -r line; do case $line in SigIgn:*|SigBlk:*|NoNewPrivs:*) echo "$line" ;; esac; done < /proc/$$/status
# (Listed by the shell itself: a command it started for this could look before the shell had
# closed its own end of their pipe, and see one file more.)
echo "fds:"; for f in /proc/$$/fd/*; do echo "${f##*/}"; done
if /usr/bin/cat "/proc/$OUTSIDE/environ" > /dev/null 2>&1; then echo "outside: readable"; else echo "outside: refused"; fi
"""


_PROBE: list = []


# Returns: The probe's path (one for the session, so both runs of a case name the same program;
#   ``folder`` is the case's own). The outside process's pid is its environment's OUTSIDE.
def probe(folder: str) -> str:
    if not _PROBE:
        p = os.path.join(tempfile.mkdtemp(prefix="nhp"), "probe")
        Path(p).write_text(PROBE, encoding="utf-8")
        os.chmod(p, 0o755)
        _PROBE.append(p)
    return _PROBE[0]


# Returns: Environment entries for an exec helper, generated: the grant's and the routes'
#   variables, loaders, odd names and values (duplicates and an entry without "=" in some).
def exec_env(r: random.Random, folder: str) -> list:
    env = [b"PATH=" + r.choice([b"/usr/bin:/bin", b"", b"/nonexistent:/usr/bin", b":/bin",
                                folder.encode() + b":/usr/bin"]),
           b"OUTSIDE=" + str(os.getpid()).encode()]
    if r.random() < 0.85:
        env.append(b"LANG=" + r.choice([b"C.UTF-8", b"en_US.UTF-8", b"C", b"xx.UTF-8"]))
    if r.random() < 0.1:
        env.append(b"LC_ALL=" + r.choice([b"C", b"", b"C.UTF-8"]))
    if r.random() < 0.1:
        env.append(b"LC_CTYPE=" + r.choice([b"C", b"POSIX", b""]))
    pool = [b"SECRET=s1", b"ANTHROPIC_AUTH_TOKEN=tok", b"OTHER=o", b"HASKAP_TOOL__ANTHROPIC_API_KEY=k",
            b"HASKAP_TOOL__OTHER=routed", b"HASKAP_TOOL__=empty", b"HASKAP_TOOL__HASKAP_TOOL__X=xx",
            b"HASKAP_TOOL__X=x1", b"BASH_ENV=/tmp/evil", b"LD_PRELOAD=/x.so", b"PYTHONPATH=/p",
            b"IFS=,", b"BASH_FUNC_x%%=() { :; }", b"HASKAP_CONFINED=99", b"V=\xff\xfe",
            b"\xc3\xa9=accent", b"EQ=a=b=c", b"NOEQ", b"=leading", b"SECRET=dup",
            b"HASKAP_CLIENT_ONLY=" + r.choice([b"SECRET", b" SECRET , ANTHROPIC_AUTH_TOKEN ",
                                              b"\xc2\xa0SECRET\xe3\x80\x80", b",,", b"",
                                              b"SECRET,HASKAP_TOOL__OTHER", b"\xff"])]
    env += r.sample(pool, r.randint(0, len(pool)))
    r.shuffle(env)
    if r.random() < 0.15:
        env = [e for e in env if not e.startswith(b"=")]
    return env


# Returns: ``data`` with the case's own folder (named apart for each run) named <F>, also
#   where the probe wrote it in hex.
def hidden(data: bytes, folder: str) -> bytes:
    return data.replace(folder.encode().hex().encode(), b"<FH>").replace(folder.encode(), b"<F>")


# Returns: What ``folder`` holds: each path in it and its mode.
def files_of(folder: str) -> list:
    out = []
    for d, dirs, files in os.walk(folder):
        for n in sorted(dirs + files):
            p = os.path.join(d, n)
            st = os.lstat(p)
            out.append((os.path.relpath(p, folder), oct(st.st_mode)))
    return sorted(out)


def test_the_tool_shell_starts_the_same_command_on_generated_arguments_and_environments():
    r = random.Random(SEED + 2)
    cases = []
    for i in range(400):
        seed = r.random()

        def case(seed=seed):
            out = []
            for argv0 in ([PYTHON, "-I"], [BINARY]):
                folder = tempfile.mkdtemp(prefix="nh")
                try:
                    p = probe(folder)
                    shutil.copy(p, os.path.join(folder, "relprobe"))
                    q2 = random.Random(seed)
                    args = q2.choice([
                        [], [f"exec {p}"], [f"exec {p} 'a b' \"c\""], ["-c", f"exec {p} x"],
                        ["-lc", f"exec {p}"], ["--norc", "-c", f"exec {p}"], [p], [p, "a", "é"],
                        [p, os.fsdecode(b"\xff")], ["relprobe", "x"], ["nonexistent", "x"],
                        ["", "x"], ["./relprobe"], ["sh", "-c", f"exec {p} $0", "zero"],
                        [f"{folder}/missing"], ["-c"]])
                    env = exec_env(q2, folder)
                    got = run([*argv0, str(SHARED / "tool_shell.py"), *args], env,
                              stdin=b"" if args else f"exec {p}\n".encode(), cwd=folder)
                    out.append((got[0], hidden(got[1], folder),
                                hidden(comparable(got[2]), folder)))
                finally:
                    shutil.rmtree(folder, ignore_errors=True)
            return out
        cases.append(case)
    all_same(cases, "tool_shell")


# Past Landlock's 16 nested domains the kernel refuses another (E2BIG): the tool shell says it
# is not confined and still runs the command, both ways.
def test_the_tool_shell_says_so_when_the_kernel_refuses_another_domain(tmp_path):
    from adapters._shared.injail import confine

    if confine.abi() < confine.MIN_ABI:
        pytest.skip("no Landlock here")
    p = probe(str(tmp_path))
    got = []
    for n, argv0 in enumerate((f"{PYTHON} -I", BINARY)):
        below = p
        for k in range(17):
            step = tmp_path / f"s{n}-{k}"
            step.write_text(f"#!/bin/sh\nexec {argv0} {SHARED}/tool_shell.py {below}\n", encoding="utf-8")
            step.chmod(0o755)
            below = step
        got.append(run([str(below)], {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
                                      "OUTSIDE": str(os.getpid())}))
    got = [(c, o.replace(str(tmp_path).encode().hex().encode(), b"<FH>"), e)
           for c, o, e in got]
    assert got[0][0] == got[1][0] and got[0][2] == got[1][2]
    assert b"tool_shell: not confined ([Errno 7] landlock_restrict_self)" in got[0][2]


def test_the_checked_shell_is_the_same_on_generated_invocations_and_answers():
    r = random.Random(SEED + 3)
    cases = []
    for i in range(500):
        seed = r.random()

        def case(seed=seed):
            out = []
            for argv0 in ([PYTHON, "-I"], [BINARY]):
                folder = tempfile.mkdtemp(prefix="nh")
                try:
                    q = random.Random(seed)
                    p = probe(folder)
                    line = q.choice([f"exec {p}", f'exec {p} "$@"', "exit 3", "echo hi; exit 0",
                                     f"exec {p} \"$0\" \"$1\"", "é"])
                    args = q.choice([
                        ["-c", line], ["-lc", line], ["-cl", line], ["-l", "-c", line],
                        ["--login", "-c", line], ["--noprofile", "--norc", "-c", line],
                        ["-c", line, "zero", "a b", "'q'", "é", ""], ["--", "-c", line], [],
                        ["-x", "-c", line], ["-c"], ["script.sh"], ["-", "x"], ["-lc"],
                        ["--rcfile", "x", "-c", line], ["-cc", line, os.fsdecode(b"\xfe")],
                        ["-l"], ["-ll", "-c", line]])
                    answer = q.choice(ANSWERS)
                    risk = q.choice(["fake"] * 8 + ["unset", "missing"])
                    env = exec_env(q, folder)
                    fakes = []
                    path = os.path.join(folder, "r.sock")
                    if risk == "fake":
                        fakes.append(Fake(path, answer))
                    if risk != "unset":
                        env.append(b"HASKAP_RISK_SOCKET=" + path.encode())
                    got = run([*argv0, str(SHARED / "checked_shell.py"), *args], env, cwd=folder)
                    for f in fakes:
                        f.close()
                    out.append((got[0], hidden(got[1], folder), hidden(comparable(got[2]), folder),
                                [g.replace(folder.encode(), b"<F>") for f in fakes for g in f.got]))
                finally:
                    shutil.rmtree(folder, ignore_errors=True)
            return out
        cases.append(case)
    all_same(cases, "checked_shell")


# A line of Claude Code's own shell, as it writes one (its command quoted for eval), and lines that only
# look like one or are not quite what a shell reads.
#   Returns: the line. ``p``: a program the line runs.
def claude_line(q: random.Random, p: str) -> str:
    command = q.choice([f"exec {p}", f"exec {p} 'a b'", "echo \"$HOME\" | cat; exit 5", "exit 3", "", "é"])
    quoted = q.choice([shlex.quote, lambda c: "'" + c.replace("'", "'\"'\"'") + "'",
                       lambda c: '"' + re.sub(r'(["\\$`])', r"\\\1", c) + '"',
                       lambda c: "'" + c])(command)
    return q.choice(["", "source /dev/null || true "]) + q.choice(["&& eval ", "&& eval  ", "&& eval", ""]) \
        + quoted + q.choice([" < /dev/null", " ; true", ""]) \
        + q.choice([" && pwd -P >| /dev/null", " && pwd -P >| /dev/null\n", " && pwd -P >| /a b", ""])


# What each shell line of Claude Code's own runs goes through: its commands and the lines Haskap did not
# give are asked about, those it gave run at once, and what runs starts the same, both ways.
@pytest.mark.skipif(sys.platform != "linux", reason="Linux alone")
def test_claude_codes_shell_lines_are_the_same_on_generated_lines_and_answers():
    script = helper_bin.references()["claude_shell.py"]
    r = random.Random(SEED + 5)
    cases = []
    for i in range(700):
        seed = r.random()

        def case(seed=seed):
            out = []
            for argv0 in ([PYTHON, "-I"], [BINARY]):
                folder = tempfile.mkdtemp(prefix="nh")
                try:
                    q = random.Random(seed)
                    p = probe(folder)
                    line = q.choice([
                        claude_line(q, p), claude_line(q, p), claude_line(q, p), f"{p} 'a b' c", f"{p}",
                        f"{p} x; exit 4", f"{p} # said", f'{p} "$HOME"', f"{p} é > /dev/null", "'open", ""])
                    lines = q.choice([[[p, "a b", "c"], [p]], [[p]], [], [["é", ""]]])
                    programs = q.choice([[], [p], ["/other"]])
                    trusted = q.choice([{"lines": lines, "programs": programs}] * 8 + [
                        {"lines": [[1]], "programs": []}, {"lines": lines}, [], {"lines": {}, "programs": p}])
                    Path(folder, "trusted.json").write_text(json.dumps(trusted), encoding="utf-8")
                    args = q.choice([[line]] * 9 + [["-c", line], [], [p, "x y"]])
                    if q.random() < 0.05:
                        Path(folder, "trusted.json").write_bytes(q.choice([b"", b"{", b"\xff", b"\xef\xbb\xbf{}"]))
                    env = exec_env(q, folder)
                    fakes = []
                    path = os.path.join(folder, "r.sock")
                    risk = q.choice(["fake"] * 8 + ["unset", "missing"])
                    if risk == "fake":
                        fakes.append(Fake(path, q.choice([b'{"allowed": true}\n', *ANSWERS])))
                    if risk != "unset":
                        env.append(b"HASKAP_RISK_SOCKET=" + path.encode())
                    where = q.choice([str(SHARED)] * 9 + [folder])
                    got = run([*argv0, script, where, os.path.join(folder, "trusted.json"), *args], env,
                              cwd=folder)
                    for f in fakes:
                        f.close()
                    out.append((got[0], hidden(got[1], folder), hidden(comparable(got[2]), folder),
                                [g.replace(folder.encode(), b"<F>") for f in fakes for g in f.got]))
                finally:
                    shutil.rmtree(folder, ignore_errors=True)
            return out
        cases.append(case)
    all_same(cases, "claude_shell")


# An interactive shell asked for in a terminal says so there and waits for Enter (or Ctrl-C,
# Python's KeyboardInterrupt): both ways the same words, the same wait, the same status.
@pytest.mark.parametrize("key", [b"\n", b"\x03"], ids=["enter", "ctrl-c"])
def test_the_checked_shell_waits_for_enter_in_a_terminal_the_same_way(key):
    import pty

    got = []
    for argv0 in ([PYTHON, "-I"], [BINARY]):
        pid, fd = pty.fork()
        if pid == 0:
            os.execve(argv0[0], [*argv0, str(SHARED / "checked_shell.py")],
                      {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})
        text = b""
        while b"go back" not in text:
            text += os.read(fd, 4096)
        time.sleep(0.2)
        os.write(fd, key)
        try:
            while True:
                chunk = os.read(fd, 4096)
                if not chunk:
                    break
                text += chunk
        except OSError:
            pass
        _, status = os.waitpid(pid, 0)
        got.append((text, os.waitstatus_to_exitcode(status)))
    assert got[0] == got[1] and got[0][1] == 126


# Removes, before a run, the mark a case without a TMPDIR of its own would find in /tmp (the
#   other run's). Returns: its path, or None.
def forget_mark(env: list, args: list):
    import hashlib

    if any(e.startswith(b"TMPDIR=") and len(e) > 7 for e in env) or len(args) < 3:
        return None
    root = next((e[len(b"CLAUDE_PLUGIN_ROOT="):] for e in env
                 if e.startswith(b"CLAUDE_PLUGIN_ROOT=")), b"").decode("utf-8", "surrogateescape")
    shown = args[2].replace("${CLAUDE_PLUGIN_ROOT:-.}", root or ".") \
        .replace("${CLAUDE_PLUGIN_ROOT}", root)
    try:
        digest = hashlib.sha256(shown.encode()).hexdigest()
    except UnicodeEncodeError:
        return None
    mark = Path("/tmp/haskap-hook-checks") / digest
    mark.unlink(missing_ok=True)
    return mark


# Held from forget_mark to the end of a run whose mark is in the shared /tmp (no TMPDIR of its
# own): the cases run four at a time, and another case of the same command could otherwise
# leave its mark there between this one's forgetting and its run.
_SHARED_TMP = threading.Lock()


def test_hook_check_is_the_same_on_generated_hooks_and_marks():
    r = random.Random(SEED + 4)
    cases = []
    for i in range(400):
        seed = r.random()

        def case(seed=seed):
            out = []
            for argv0 in ([PYTHON, "-I"], [BINARY]):
                folder = tempfile.mkdtemp(prefix="nh")
                try:
                    q = random.Random(seed)
                    p = probe(folder)
                    command = q.choice([f"exec {p}", "${CLAUDE_PLUGIN_ROOT}/x.sh",
                                        "${CLAUDE_PLUGIN_ROOT:-.}/y ${CLAUDE_PLUGIN_ROOT}",
                                        "exit 4", "echo é", os.fsdecode(b"exit \xff"), ""])
                    args = q.choice([[str(SHARED), "--", command], [str(SHARED), "--"],
                                     [str(SHARED), "-x", command], [], [str(SHARED)],
                                     [str(SHARED), "--", command, "extra"],
                                     [folder, "--", command]])
                    env = exec_env(q, folder)
                    tmp = q.choice(["mine", "unset", "empty", "file", "nested"])
                    if tmp == "mine":
                        env.append(b"TMPDIR=" + folder.encode())
                    elif tmp == "empty":
                        env.append(b"TMPDIR=")
                    elif tmp == "file":
                        Path(folder, "f").write_text("", encoding="utf-8")
                        env.append(b"TMPDIR=" + folder.encode() + b"/f")
                    elif tmp == "nested":
                        env.append(b"TMPDIR=" + folder.encode() + b"/a/b/./")
                    if q.random() < 0.5:
                        env.append(b"CLAUDE_PLUGIN_ROOT=" + q.choice([b"/plug", b"", b"/p\xc3\xa9"]))
                    if q.random() < 0.3 and tmp == "mine":
                        Path(folder, "haskap-hook-checks").mkdir()
                        if q.random() < 0.5:
                            import hashlib
                            shown = command.replace("${CLAUDE_PLUGIN_ROOT:-.}", ".")\
                                .replace("${CLAUDE_PLUGIN_ROOT}", "")
                            Path(folder, "haskap-hook-checks", hashlib.sha256(
                                shown.encode("utf-8", "surrogateescape")).hexdigest()).touch()
                    answer = q.choice(ANSWERS)
                    fakes = [Fake(os.path.join(folder, "r.sock"), answer)]
                    env.append(b"HASKAP_RISK_SOCKET=" + fakes[0].path.encode())
                    own_tmp = any(e.startswith(b"TMPDIR=") and len(e) > 7 for e in env)
                    with contextlib.nullcontext() if own_tmp else _SHARED_TMP:
                        shared_mark = forget_mark(env, args)
                        got = run([*argv0, str(SHARED / "hook_check.py"), *args], env,
                                  stdin=b'{"hook": "input"}', cwd=folder)
                        if shared_mark:
                            shared_mark.unlink(missing_ok=True)
                    fakes[0].close()
                    marks = [x for x in files_of(folder)
                             if x[0].startswith(("haskap-hook-checks", "a"))]
                    out.append((got[0], hidden(got[1], folder), hidden(comparable(got[2]), folder),
                                [g.replace(folder.encode(), b"<F>") for g in fakes[0].got],
                                marks))
                finally:
                    shutil.rmtree(folder, ignore_errors=True)
            return out
        cases.append(case)
    all_same(cases, "hook_check")


# ------------------------------------------------------------------------- the binary's guards


# ------------------------------------------------------------- what waits in front of an MCP server

MCP = {"web": ("haskap_web_mcp.py", [], {}), "web-search": ("haskap_web_mcp.py", [], {"HASKAP_SEARCH_URL": "http://127.0.0.1:9/s"}),
       "ask": ("haskap_ask_mcp.py", [], {}), "team": ("haskap_ask_mcp.py", ["--team"], {})}


# The answers to what a client asks first, a tool that fails and anything odd are the script's, byte
# for byte, whether they come in one piece or a byte at a time.
@pytest.mark.skipif(sys.platform != "linux", reason="Linux alone")
@pytest.mark.parametrize("which", MCP)
def test_an_mcp_server_answers_the_same(which):
    name, args, more = MCP[which]
    env = {"PATH": "/usr/bin:/bin", "HASKAP_FETCH_URL": "http://127.0.0.1:9/f", **more}
    first = ['{"jsonrpc":"2.0","id":"probe","method":"server/discover","params":{}}', '{"id":2,"method":"é \\u0007\\"/x"}',
             '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{}}}',
             '{"jsonrpc":"2.0","method":"notifications/initialized"}', "", "   ",
             '{"id":"a\\u00e9\\ud83d\\ude00","method":"tools/list"}', '{"id":1.50,"method":"ping","x":[1,{"y":null}]}',
             '{"id":[1,"b"],"method":"initialize","params":{"protocolVersion":7}}', '{"id":0,"method":"initialize"}']
    after = ['{"id":3,"method":"resources/list"}', '{"id":4,"method":"tools/list"}']
    odd = [[], ["not json"], ["[1]"], ['{"id":5}'], ['{"id":6,"method":["ping"]}'],
           ['{"id":7,"method":"ping"}\r'], ['{"id":8,"method":"tools/list","params":3}']]
    if which.startswith("web"):
        odd += [['{"id":9,"method":"tools/call","params":{"name":"fetch","arguments":{"url":"https://a.example"}}}'],
                ['{"id":9,"method":"tools/call","params":{"name":"no"}}']]

    def said(argv, data: bytes, slowly: bool) -> tuple:
        p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        if slowly:
            for b in data:
                p.stdin.write(bytes([b]))
                p.stdin.flush()
            data = b""
        out, err = p.communicate(data, timeout=60)
        return p.returncode, out, err

    for k, more_lines in enumerate(odd):
        data = "\n".join([*first, *more_lines, *(after if more_lines else [])]).encode() + (b"" if k % 2 else b"\n")
        py = said([PYTHON, "-I", str(SHARED / name), *args], data, False)
        assert py[0] == 0 and py[1].count(b"\n") >= 5, py
        assert said([BINARY, str(SHARED / name), *args], data, k < 2) == py, more_lines


# Until a tool is called no Python runs and next to no memory is held; at the first call the script
# takes over, and ends with the program in front of it.
@pytest.mark.skipif(sys.platform != "linux", reason="Linux alone")
def test_an_mcp_server_nobody_calls_holds_no_python():
    def children(pid: int) -> list[int]:
        return [int(x) for x in Path(f"/proc/{pid}/task/{pid}/children").read_text().split()]

    p = subprocess.Popen([BINARY, str(SHARED / "haskap_web_mcp.py")], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         env={"PATH": "/usr/bin:/bin", "HASKAP_FETCH_URL": "http://127.0.0.1:9/f"})
    try:
        # (What Claude Code asks first, which no server of Haskap's knows.)
        p.stdin.write(b'{"id":"p","method":"server/discover","params":{}}\n{"id":1,"method":"tools/list"}\n')
        p.stdin.flush()
        assert b"no method server/discover" in p.stdout.readline()
        assert b"save_as" in p.stdout.readline()
        held = sum(int(ln.split()[1]) for ln in Path(f"/proc/{p.pid}/smaps_rollup").read_text().splitlines()
                   if ln.startswith("Private_Dirty"))
        assert held < 512 and children(p.pid) == [], held
        p.stdin.write(b'{"id":2,"method":"tools/call","params":{"name":"fetch","arguments":{"url":"https://a.example"}}}\n')
        p.stdin.flush()
        assert b"could not be reached" in p.stdout.readline()
        [script] = children(p.pid)
        p.kill()
        p.wait(10)
        end = time.monotonic() + 10
        while os.path.exists(f"/proc/{script}") and time.monotonic() < end:
            time.sleep(0.02)
        assert not os.path.exists(f"/proc/{script}")
    finally:
        p.kill()
        p.wait()


# The tools it lists are the scripts' (gen_tools.py writes them).
def test_the_tools_it_lists_are_the_scripts():
    here = ROOT / "harness" / "platform" / "shared" / "sandbox-helpers"
    was = (here / "src" / "mcp_tools.rs").read_bytes()
    code = ("import runpy, sys, builtins, io; real = open; out = io.StringIO(); out.close = lambda: None;"
            "builtins.open = lambda p, m='r', **k: out if 'w' in m else real(p, m, **k);"
            f"m = runpy.run_path({str(here / 'gen_tools.py')!r}); m['main'](); sys.stdout.write(out.getvalue())")
    made = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, check=True, timeout=60).stdout
    assert made == was, "run python3 harness/platform/shared/sandbox-helpers/gen_tools.py"


# A script that is not the one the binary was built from (or a module it imports, beside it) is
# run by Python: an edited copy's own words reach the output.
def test_an_edited_script_is_run_by_python(tmp_path):
    for name, extra in (("pretooluse_hook.py", []), ("tool_shell.py", ["true"])):
        copy = tmp_path / name
        copy.write_text((SHARED / name).read_text(encoding="utf-8").replace(
            "def main", "print('EDITED', flush=True)\n\n\ndef main", 1), encoding="utf-8")
        for other in ("risk_client.py", "confine.py", "unix_client.py"):
            shutil.copy(SHARED / other, tmp_path)
        got = subprocess.run([BINARY, str(copy), *extra], input=b"{}", capture_output=True,
                             timeout=60, check=False, env={"PATH": "/usr/bin:/bin"})
        assert got.stdout.startswith(b"EDITED"), got
    (tmp_path / "confine.py").write_text("raise SystemExit('CONFINE CHANGED')\n", encoding="utf-8")
    got = subprocess.run([BINARY, str(tmp_path / "tool_shell.py"), "true"], capture_output=True,
                         timeout=60, check=False)
    assert b"CONFINE CHANGED" in got.stderr


# The runners' lookup: the binary for this folder's helpers, the scripts for any other folder's;
# its references are these scripts; the broker binds it beside the helpers' folder.
def test_the_lookup_chooses_the_binary_only_for_these_scripts(tmp_path, monkeypatch):
    monkeypatch.delenv("HASKAP_HELPERS", raising=False)
    assert helper_bin.argv(SHARED / "pretooluse_hook.py", "x")[0] == BINARY
    assert helper_bin.argv(tmp_path / "pretooluse_hook.py")[:2] == [PYTHON, "-I"]
    assert helper_bin.argv(SHARED / "checked_server.py")[:2] == [PYTHON, "-I"]
    assert helper_bin.command(SHARED / "meter_hook.py", "/run/m.sock").startswith(BINARY + " ")
    shell = helper_bin.program(SHARED / "tool_shell.py", tmp_path / "ts")
    assert shell == str(tmp_path / "ts" / "tool_shell.py")
    assert subprocess.run([shell, "printf %s $HASKAP_CONFINED"], capture_output=True,
                          check=True, timeout=30).stdout.decode().isdigit()
    monkeypatch.setenv("HASKAP_HELPERS", "python")
    assert helper_bin.command(SHARED / "meter_hook.py", "/s").startswith("/usr/bin/python3 -I ")
    assert helper_bin.program(SHARED / "tool_shell.py", tmp_path / "py") == \
        str(SHARED / "tool_shell.py")
    out = subprocess.run([BINARY, "--references"], capture_output=True, check=True,
                         timeout=30).stdout.decode()
    import hashlib
    paths = helper_bin.references()
    for line in out.splitlines():
        name, digest = line.split()
        assert hashlib.sha256(Path(paths[name]).read_bytes()).hexdigest() == digest, name
    assert sorted(paths) == sorted(line.split()[0] for line in out.splitlines())


# In a jail that binds only the helpers' folder (nested_claude.py's, Bernstein's shim), the
# relay beside the harness is not there: the binary is still chosen for the helpers that are.
def test_the_binary_is_chosen_where_only_the_helpers_folder_is(monkeypatch, tmp_path):
    monkeypatch.delenv("HASKAP_HELPERS", raising=False)
    real = helper_bin.references
    monkeypatch.setattr(helper_bin, "references", lambda: {
        **real(), "netjail_forward.py": str(tmp_path / "absent" / "netjail_forward.py")})
    helper_bin._usable.cache_clear()
    try:
        assert helper_bin.binary(SHARED / "pretooluse_hook.py") == BINARY
        # A script that is here but not the one it was built from: the scripts, as before.
        (tmp_path / "netjail_forward.py").write_text("# changed\n")
        monkeypatch.setattr(helper_bin, "references", lambda: {
            **real(), "netjail_forward.py": str(tmp_path / "netjail_forward.py")})
        helper_bin._usable.cache_clear()
        assert helper_bin.binary(SHARED / "pretooluse_hook.py") is None
    finally:
        helper_bin._usable.cache_clear()


# The broker binds the binary read-only, at its own path, into a jail that has the helpers'
# folder (and only then), so the commands built for it start there; not under
# HASKAP_HELPERS=python, whose commands do not name it.
@pytest.mark.skipif(not os.path.exists("/usr/bin/bwrap"), reason="no bubblewrap")
def test_the_broker_binds_the_binary_beside_the_helpers_folder(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from harness.entries import broker, install, registry

    inst, ws, ptmp = tmp_path / "inst", tmp_path / "run" / "ws", tmp_path / "ptmp"
    for d in (inst, ws, ptmp):
        d.mkdir(parents=True)
    fake = SimpleNamespace(id="x", source_dir=None, adapter_dir=tmp_path,
                           manifest=SimpleNamespace(name="X", sandbox=SimpleNamespace(signin="")))
    monkeypatch.setattr(registry, "get", lambda i, base=None: fake)
    monkeypatch.setattr(install, "installed", lambda e: inst)
    monkeypatch.setattr(install, "interpreter_root", lambda p: None)
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[tmp_path / "run"])

    def bound(ro, choice):
        monkeypatch.setenv("HASKAP_HELPERS", choice)
        req = {"op": "launch", "entry": "x", "plan": {
            "argv": ["/bin/true"], "env": {}, "chdir": str(ws), "ro": ro, "rw": [str(ws)]}}
        cmd, _env, _tok = b.command(req)
        real = os.path.realpath(BINARY)
        return any(cmd[i:i + 3] == ["--ro-bind", real, BINARY] for i in range(len(cmd)))

    assert bound([str(SHARED)], "native")
    assert not bound([], "native")
    assert not bound([str(SHARED)], "python")


# Python puts the script's folder first on sys.path: no file there may stand in for a module the
# helpers import, or the scripts would not be what the binary was checked against.
def test_nothing_beside_the_helpers_shadows_a_module_they_import():
    used = {"json", "os", "sys", "shlex", "socket", "glob", "hashlib", "ctypes", "struct",
            "__future__", "risk_client", "confine", "codecs", "re", "fnmatch", "contextlib",
            "itertools", "stat", "posixpath", "genericpath", "encodings", "io", "abc", "types"}
    names = {p.stem for p in SHARED.iterdir()} | {p.name for p in SHARED.iterdir() if p.is_dir()}
    assert not (names & used) - {"risk_client", "confine"}


# A jail's root may be another C library's (a container image, a machine): the binary is
# static, for this machine.
def test_the_binary_is_a_static_program_for_this_machine():
    assert helper_bin._static_here(BINARY)


# ------------------------------------------------------------------------- a whole run


# Returns: Whether the pinned Claude Code and its entry are installed and jails work here.
def _claude_ready() -> bool:
    from tests.entries.test_claude_code_machine import _ready

    return _ready()


# A whole claude-code run through Haskap's broker, in its jail on a machine that is this
# computer (LocalTransport: every tree it binds shipped there, the binary too), on the Claude plan through the proxy to a stand-in for
# Anthropic that asks for one Bash command: the PreToolUse hook (asking the run's risk service)
# and the tool shell (CLAUDE_CODE_SHELL_PREFIX) run as haskap-helper inside the jail (its meter
# hook too, after the call), as the run's own settings name it. Under HASKAP_HELPERS=python,
# the same run through the scripts.
@pytest.mark.slow
@pytest.mark.skipif(not _claude_ready(), reason="the pinned Claude Code is not installed here, "
                                                "or no sandbox")
def test_a_whole_claude_code_run_starts_its_helpers_natively_in_its_jail(tmp_path, monkeypatch):
    from http.server import ThreadingHTTPServer

    from adapters._shared.injail import confine
    from harness.entries import broker
    from harness.entries import run as entry_run
    from harness.entries.remote import LocalTransport
    from harness.runtime import proxy, risk_checker
    from harness.subscription import claude_code as cc
    from tests.entries import test_claude_code_machine as m

    asked: list = []

    class Checker:
        async def check(self, action, **kw):
            asked.append(action.command)
            return risk_checker.Decision(True, "fine")

    ws, out, scratch = tmp_path / "ws", tmp_path / "out", tmp_path / "scratch"
    ws.mkdir()
    line = (f'printf "%s\\n" "$HASKAP_CONFINED" > {ws}/confined.txt; '
            f"grep NoNewPrivs /proc/self/status >> {ws}/confined.txt")

    # Anthropic's stand-in: one Bash call, then "done".
    class Stand(m.Anthropic):
        def do_POST(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            doc = json.loads(raw or b"{}")
            if self.path.startswith("/v1/messages/count_tokens"):
                return self._send(b'{"input_tokens": 12}', "application/json")
            first = not m._has_tool_result(doc)
            block = ({"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": {}}
                     if first else {"type": "text", "text": ""})
            delta = ({"type": "input_json_delta",
                      "partial_json": json.dumps({"command": line, "description": "probe"})}
                     if first else {"type": "text_delta", "text": "done"})
            self._send(m._events(doc.get("model", ""), [
                ("content_block_start", {"type": "content_block_start", "index": 0,
                                         "content_block": block}),
                ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                         "delta": delta}),
                ("content_block_stop", {"type": "content_block_stop", "index": 0})],
                "tool_use" if first else "end_turn"), "text/event-stream")

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Stand)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setitem(proxy.UPSTREAM, "claude-code", f"http://127.0.0.1:{srv.server_address[1]}")
    monkeypatch.setattr("harness.machines.placement.any_ready", lambda: "")
    monkeypatch.setattr(cc, "auth_status", lambda *a, **k: {
        "loggedIn": True, "authMethod": cc.SUBSCRIPTION_METHOD, "apiKeySource": None})
    m._signed_in(monkeypatch, tmp_path)
    task = tmp_path / "task.md"
    task.write_text("Run the probe, then say done.", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxn-", dir="/tmp"))
    rroot = Path(tempfile.mkdtemp(prefix="hxr-", dir="/tmp"))
    transport = LocalTransport()
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path],
                      machines=lambda _mid: transport, remote_root=str(rroot)).start()
    try:
        with proxy.Proxy({}, generations={}) as p:
            outcome = entry_run.run_entry(
                "claude-code", "change", proxy_state=p.state,
                proxy_port=int(p.base_url.rsplit(":", 1)[1]), provider="claude-code",
                workspace=ws, outputs_dir=out, scratch=scratch, inputs={"task": task},
                connection="claude_sub", model="claude-code/anthropic/claude-haiku-5-5",
                checker=Checker(), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp,
                machine="m1")
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
        shutil.rmtree(rroot, ignore_errors=True)
    assert outcome.status == "completed", outcome
    # The hook reached the risk service from inside the jail with the command the model gave.
    # (A hook its jail could not start exits 127, which Claude Code passes over: nothing would
    # have been asked, and the command, through a prefix that cannot start, not run.)
    assert asked == [line], asked
    # The command ran through the native tool shell: confined (its Landlock ABI, no_new_privs).
    seen = (ws / "confined.txt").read_text(encoding="utf-8").split("\n")
    abi = confine.abi()
    assert seen[0] == str(abi if abi >= confine.MIN_ABI else 0), seen
    assert seen[1].split() == ["NoNewPrivs:", "1" if abi >= confine.MIN_ABI else "0"], seen
