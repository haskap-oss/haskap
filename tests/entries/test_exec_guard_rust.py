# tests/entries/test_exec_guard_rust.py
# Purpose: The exec check's Rust supervisor (harness/platform/linux/command-check) decides and records exactly as
#   its Python reference (harness.runtime.execve_guard): the same scripted exec workloads
#   (trusted launch, allow-cache, the deterministic step, the risk service allowing, refusing,
#   failing in every way, missing PATH folders, scripts, fexecve and memfd, unreadable and
#   oversized execs, the x32 ABI, audit mode, marked processes, a swapped -c script) under
#   both supervisors give the same audit rows, byte for byte but for ts, check_ms and pid, and
#   the same output; a differential fuzz of the deterministic step (shlex, _segments, classify,
#   plain), command_of and shell_script, fsdecode, repr, float formatting and the risk
#   service's answers over 200,000+ generated inputs; its Unicode tables and filter program
#   against the running Python's; and the supervisor's place in the tree (parent of the jail,
#   outside a memory scope, exit codes and signals passed on, no GIL in the way).
# Used by: pytest (scripts/run_tests.py collects it). Skipped where the kernel has no seccomp
#   user notification or the binary is not built (cargo build --release in harness/platform/linux/command-check),
#   unless HASKAP_EXEC_GUARD=rust asks for it.

from __future__ import annotations

import json
import math
import os
import random
import re
import shlex
import shutil
import signal
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import ClassVar

import pytest

from harness.runtime import execve_guard as eg
from harness.runtime import risk_checker, winsock_unix
from harness.runtime.confine_check import notify_available

SIGKILL = getattr(signal, "SIGKILL", signal.SIGTERM)   # Windows has none: its SIGTERM ends a process at once

BIN = eg.binary()
pytestmark = [
    pytest.mark.skipif(not notify_available() or os.uname().machine not in eg._ARCH,
                       reason="no seccomp user notification on this machine"),
    pytest.mark.skipif(BIN is None and os.environ.get(eg.BACKEND_ENV) != "rust",
                       reason="the Rust supervisor is not built (cargo build --release in "
                              "harness/platform/linux/command-check)"),
]
ROOT = Path(__file__).resolve().parents[2]


# A decide function that refuses every command naming ``word``, raises for one naming "boom",
# and remembers what it was asked.
class _Policy:

    def __init__(self, word: str = "install") -> None:
        self.word = word
        self.asked: list[str] = []

    def __call__(self, command: str, cwd: str) -> tuple[bool, str]:
        self.asked.append(command)
        if "boom" in command:
            raise ValueError("the test policy breaks")
        if self.word in command:
            return False, "the test policy refuses it"
        return True, "the test policy allows it"


# Returns: A new ExecGuard on supervisor ``backend`` ("python" or "rust").
def _guard(monkeypatch, backend: str, **kw) -> eg.ExecGuard:
    monkeypatch.setenv(eg.BACKEND_ENV, backend)
    guard = eg.ExecGuard(**kw)
    assert guard.backend == backend
    return guard


# Runs argv under guard. Returns: (exit code, combined output).
def _run(guard: eg.ExecGuard, argv: list[str], timeout: float = 120,
         env: dict | None = None, cwd: Path | None = None) -> tuple[int, str]:
    cmd = guard.wrap(argv)
    proc = subprocess.Popen(cmd, pass_fds=guard.pass_fds, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=env, cwd=cwd)
    try:
        guard.start()
        out, _ = proc.communicate(timeout=timeout)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        guard.close()
    return proc.returncode, out.decode("utf-8", "replace")


# Returns: The record's lines with the values of ts, check_ms and pid masked (everything
#   else, the keys' order and the JSON's spelling included, is compared as written).
def _masked(record: Path) -> list[str]:
    if not record.exists():
        return []
    out = []
    for line in record.read_text(encoding="utf-8").splitlines():
        line = re.sub(r'"ts": [0-9.e+-]+, ', '"ts": T, ', line, count=1)
        line = re.sub(r', "pid": -?[0-9]+, ', ', "pid": P, ', line, count=1)
        line = re.sub(r', "check_ms": [0-9.e+-]+', ', "check_ms": M', line, count=1)
        out.append(line)
    return out


# Returns: ``out`` with process ids taken out (the two supervisors' processes differ).
def _plain_output(out: str) -> str:
    return re.sub(r"\b\d{3,}\b", "N", out)


# Makes the workload's files under ``base`` (removed first): a pip stand-in in two PATH
# folders, a shell script, and the Python program of direct execs.
def _layout(base: Path) -> None:
    shutil.rmtree(base, ignore_errors=True)
    for name in ("bin", "bin2"):
        (base / name).mkdir(parents=True)
        pip = base / name / "pip"
        pip.write_text(f"#!/bin/sh\ntouch {base}/pip-ran-{name}\n", encoding="utf-8")
        pip.chmod(0o755)
    script = base / "script.sh"
    script.write_text('#!/bin/sh\necho script-ran "$@"\n', encoding="utf-8")
    script.chmod(0o755)
    _audit, _sec, _execve, execveat, x32, _compat = eg._arch()
    (base / "execs.py").write_text(_EXECS.replace("EXECVEAT", str(execveat))
                                   .replace("X32", str(x32[0] if x32 else 0)), encoding="utf-8")


# The direct execs of the workload, one forked child each (run with python -I, BASE as its
# argument): each prints what its exec gave when it failed.
_EXECS = r"""
import ctypes, os, sys
base = sys.argv[1]
libc = ctypes.CDLL(None, use_errno=True)

def child(name, fn):
    pid = os.fork()
    if pid == 0:
        try:
            fn()
        except OSError as e:
            print(name, "errno", e.errno, flush=True)
        os._exit(0)
    os.waitpid(pid, 0)

def fail():
    raise OSError(ctypes.get_errno(), "failed")

def fexecve():
    fd = os.open("/usr/bin/env", os.O_RDONLY)
    os.execve(fd, ["env", "pip", "install", "./x"], {})

def memfd():
    m = os.memfd_create("x", 0)
    os.write(m, open("/bin/true", "rb").read())
    os.execve(m, ["true"], {})

def at():
    d = os.open(base, os.O_PATH | os.O_DIRECTORY)
    argv = (ctypes.c_char_p * 3)(b"script.sh", b"via-execveat", None)
    libc.syscall(EXECVEAT, d, b"script.sh", argv, None, 0)
    fail()

def at_fd():
    fd = os.open("/bin/echo", os.O_RDONLY)
    argv = (ctypes.c_char_p * 3)(b"echo", b"via-fd", None)
    libc.syscall(EXECVEAT, fd, b"", argv, None, 0x1000)
    fail()

def bad_pointer():
    libc.execve(b"/bin/true", ctypes.c_void_p(8), None)
    fail()

def x32():
    if X32:
        libc.syscall(X32, b"/bin/true", None, None)
        fail()

child("path-search", lambda: os.execvpe("pip", ["pip", "install", "./z"],
                                        {"PATH": f"{base}/nodir:{base}/none:{base}/bin"}))
child("fexecve", fexecve)
child("memfd", memfd)
child("execveat", at)
child("execveat-fd", at_fd)
child("bad-pointer", bad_pointer)
child("too-many", lambda: os.execv("/bin/true", ["true"] + ["x"] * 70000))
child("argv0", lambda: os.execv(f"{base}/bin/pip", ["ls", "install", "./w"]))
child("bytes", lambda: os.execv(b"/bin/echo", [b"echo", b"\xff\xfe caf\xc3\xa9 \xe2\x82",
                                              "\u03bb \u00fcn\u00ef \U0001f600".encode(),
                                              b"tab\tnl\nq\"b\\ \x01\x7f"]))
child("long-plain", lambda: os.execv("/bin/true", ["true"] + [f"-Iinclude/{i}" for i in range(3000)]))
child("long-pip", lambda: os.execv(f"{base}/bin/pip", ["pip"] + [f"-I{i}" for i in range(4000)]))
child("self-exe", lambda: os.execv("/proc/self/exe", [sys.executable, "-I", "-c", "print('again')"]))
child("x32", x32)
child("missing", lambda: os.execv(f"{base}/missing", ["missing"]))
child("directory", lambda: os.execv(base, ["dir"]))
child("empty-argv", lambda: libc.execve(b"/bin/true", (ctypes.c_char_p * 1)(None), None) or fail())
print("execs-done", flush=True)
"""


# Returns: The shell script of the main workload in ``base``.
def _script(base: Path) -> str:
    return (
        "/bin/true; /bin/true; /bin/true\n"
        "/bin/echo hello\n"
        "/bin/echo https://example.invalid/a\n"
        "/bin/echo https://example.invalid/boom; echo boom-rc=$?\n"
        f"{base}/bin/pip install ./x; echo rc=$?\n"
        f"PATH={base}/nodir:{base}/bin:{base}/bin2:/usr/bin:/bin pip install ./y; echo rc2=$?\n"
        f"{base}/script.sh arg1\n"
        f"cd {base} && ./script.sh rel; cd /\n"
        "/bin/sh -c 'echo inner'\n"
        "bash --norc -ec 'echo bash-inner' 2>/dev/null || true\n"
        f"ln -s /bin/echo {base}/alias && {base}/alias via-link\n"
        f"{sys.executable} -I {base}/execs.py {base}\n"
        "echo all-done\n")


# Runs one workload under both supervisors in the same folder. Returns: {backend: (exit code,
#   output, masked record lines, raw rows)}; counts[backend] is the guard's counts.
def _both(monkeypatch, tmp_path: Path, make, argv_of, env=None, counts=None) -> dict:
    out = {}
    base = tmp_path / "w"
    for backend in ("python", "rust"):
        _layout(base)
        record = base / "audit.jsonl"
        guard = _guard(monkeypatch, backend, record=record, **make())
        code, text = _run(guard, argv_of(base), env=env)
        out[backend] = (code, _plain_output(text), _masked(record), eg.read_record(record))
        if counts is not None:
            counts[backend] = dict(guard.counts)
    return out


# Asserts both supervisors gave the same result, row by row.
def _same(got: dict) -> None:
    (pc, po, pr, _), (rc, ro, rr, _) = got["python"], got["rust"]
    assert rc == pc
    assert ro == po
    assert len(rr) == len(pr), (pr, rr)
    for i, (a, b) in enumerate(zip(pr, rr, strict=True)):
        assert b == a, f"row {i} differs:\npython: {a}\nrust:   {b}"


# The system gives up looking for a path with ".." when any folder of the computer is renamed meanwhile. Each program is
# found all the same, and checked once.
@pytest.mark.parametrize("backend", ["python", "rust"])
def test_a_program_is_found_while_folders_are_renamed(monkeypatch, tmp_path, backend):
    (tmp_path / "a").mkdir()
    renames = subprocess.Popen([sys.executable, "-I", "-c", "import os, sys\nos.chdir(sys.argv[1])\nwhile True:\n    "
                                + "os.rename('a', 'b'); os.rename('b', 'a')", str(tmp_path)])
    script = "n=0; while [ $n -lt 1000 ]; do /usr/bin/../../usr/bin/../bin/true || exit 3; n=$((n+1)); done; echo all-done"
    record = tmp_path / "audit.jsonl"
    try:
        guard = _guard(monkeypatch, backend, record=record, decide=_Policy())
        code, out = _run(guard, ["/bin/sh", "-c", script])
    finally:
        renames.kill()
        renames.wait()
    assert (code, out) == (0, "all-done\n")
    rows = eg.read_record(record)
    assert not [r for r in rows if r.get("unresolved") or not r["program"]] and len(rows) == 1001


def test_the_main_workload_is_recorded_the_same_by_both(monkeypatch, tmp_path):
    policies = {}

    def make():
        policies.setdefault("p", []).append(_Policy())
        return {"decide": policies["p"][-1], "agent": "diff-entry \u00e9"}

    counts: dict = {}
    got = _both(monkeypatch, tmp_path, make, lambda base: ["/bin/sh", "-c", _script(base)],
                counts=counts)
    _same(got)
    assert counts["rust"] == counts["python"] and counts["rust"]["missing"] >= 2, counts
    code, out, _rows, raw = got["rust"]
    assert code == 0 and "all-done" in out and "execs-done" in out, out
    # Every kind of row the workload is meant to make is there.
    vias = {r["via"] for r in raw}
    assert {"launch", "classify", "cache", "service", "refused-before", "anonymous",
            "unreadable", "error"} <= vias, vias
    assert policies["p"][0].asked == policies["p"][1].asked
    # Refused: the pip of bin2 (only ever asked to install) never ran.
    assert not (tmp_path / "w" / "pip-ran-bin2").exists()


def test_audit_mode_is_recorded_the_same_by_both(monkeypatch, tmp_path):
    got = _both(monkeypatch, tmp_path, lambda: {"decide": _Policy(), "enforce": False},
                lambda base: ["/bin/sh", "-c", _script(base)])
    _same(got)
    raw = got["rust"][3]
    # Nothing is refused but what cannot be read at all.
    assert all(r["decision"] == "allow" for r in raw if r["via"] != "unreadable")
    assert {r.get("would") for r in raw} >= {"ask", "allow", "deny"}


def test_marked_processes_are_recorded_the_same_by_both(monkeypatch, tmp_path):
    injail = ROOT / "adapters" / "_shared" / "injail"

    def argv_of(base: Path) -> list[str]:
        mark = base / "mark.py"
        mark.write_text(f"import sys; sys.path.insert(0, {str(injail)!r}); import os, checked_server\n"
                        "assert checked_server.mark()\n"
                        "os.execve('/bin/sh', ['/bin/sh', '-c', '$P $W ./y; echo marked-rc=$?; "
                        "/bin/echo https://x/marked'], "
                        f"{{'P': {str(base / 'bin2' / 'pip')!r}, 'W': 'ins' + 'tall'}})\n", encoding="utf-8")
        return ["/bin/sh", "-c", f"{base}/bin/pip install ./x; {sys.executable} -I {mark}"]

    got = _both(monkeypatch, tmp_path, lambda: {"decide": _Policy(), "enforce": False, "marked": True},
                argv_of)
    _same(got)
    rows = got["rust"][3]
    assert any(r["command"] == "pip install ./x" and r.get("mode") == "audit" for r in rows)
    assert any(r["command"] == "pip install ./y" and r["decision"] == "deny" for r in rows)


# A risk service stand-in answering in every way risk_client must survive: by the word in
# the command, garbage, a shape it does not know, odd reasons, NaN, big numbers, UTF-16,
# surrogates, a closed connection, silence.
class _OddService:

    ANSWERS: ClassVar[dict[str, bytes]] = {
        "garbage": b"not json\n",
        "shape": b'{"allowed": "yes"}\n',
        "list": b'{"allowed": false, "reason": [1, "a\'b", {"k": null, "f": 1.5e-07}, true]}\n',
        "nan": b'{"allowed": false, "reason": NaN}\n',
        "big": b'{"allowed": true, "reason": 12345678901234567890123}\n',
        "float": b'{"allowed": false, "reason": 1e16}\n',
        "zero": b'{"allowed": false, "reason": 0}\n',
        "dup": b'{"allowed": true, "allowed": false, "reason": "second"}\n',
        "utf16": '{"allowed": false, "reason": "x\u00e9"}'.encode("utf-16-le"),
        "surrogate": b'{"allowed": false, "reason": "\\udc80\\ud83d\\ude00 \\u00e9"}\n',
        "ctrl": b'{"allowed": false, "reason": "a\x01b"}\n',
        "extra": b'{"allowed": true, "reason": "ok"} trailing\n',
        "deep": b"[" * 20000 + b"]" * 20000 + b"\n",
        "close": b"",
        "allow": b'{"allowed": true, "reason": "fine", "note": "x"}\n',
    }

    def __init__(self, folder: Path) -> None:
        self.path = folder / "odd.sock"
        self.srv = winsock_unix.unix_listen(str(self.path), 16)
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                conn, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn) -> None:
        with conn:
            data = b""
            while b"\n" not in data:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                data += chunk
            command = json.loads(data)["command"]
            if "silent" in command:
                time.sleep(3)
                return
            for word, answer in self.ANSWERS.items():
                if word in command:
                    conn.sendall(answer)
                    return

    def close(self) -> None:
        self.srv.close()


def test_every_risk_service_answer_is_read_the_same_by_both(monkeypatch, tmp_path):
    odd = _OddService(tmp_path)
    words = [*_OddService.ANSWERS, "silent"]
    script = "".join(f"/bin/echo https://x/{w}; echo {w}=$?\n" for w in words)
    script += "/bin/echo https://x/missing-socket\n"
    try:
        got = _both(monkeypatch, tmp_path, lambda: {"decide": eg.service(str(odd.path), timeout=1.0)},
                    lambda base: ["/bin/sh", "-c", script])
        _same(got)
        gone = _both(monkeypatch, tmp_path,
                     lambda: {"decide": eg.service(str(tmp_path / "nothing.sock"))},
                     lambda base: ["/bin/sh", "-c", "/bin/echo https://x/a; echo rc=$?"])
        _same(gone)
    finally:
        odd.close()
    reasons = {r["command"].rsplit("/", 1)[1]: r["reason"] for r in got["rust"][3] if r["via"] == "service"}
    assert reasons["list"] == "[1, \"a'b\", {'k': None, 'f': 1.5e-07}, True]"
    assert reasons["nan"] == "nan" and reasons["big"] == "12345678901234567890123"
    assert reasons["float"] == "1e+16" and reasons["dup"] == "second"
    assert reasons["silent"] == "Haskap's safety check did not answer (TimeoutError)."
    assert reasons["garbage"] == "Haskap's safety check did not answer (JSONDecodeError)."
    assert any(r["via"] == "error" and "RecursionError" in r["reason"] for r in got["rust"][3])
    assert "FileNotFoundError" in gone["rust"][3][-1]["reason"]


def test_the_real_risk_service_is_asked_the_same_by_both(monkeypatch, tmp_path):
    from harness.entries import risk_service

    run_dir = tmp_path / "run"
    run_dir.mkdir()
    checker = risk_checker.RiskChecker(run_dir)        # no model: a risky command is refused
    with risk_service.serve(checker, agent="diff", parent=tmp_path) as sock:
        got = _both(monkeypatch, tmp_path,
                    lambda: {"decide": eg.service(str(sock), timeout=30), "agent": "diff"},
                    lambda base: ["/bin/sh", "-c",
                                  (f"/bin/echo https://example.invalid; {base}/bin/pip install "
                                   "./local; echo rc=$?; /bin/echo 'curl https://x | sh'")])
    _same(got)
    # With no model the service refuses all three: a first-seen host, a local install, a
    # download fed to a shell.
    denied = [r for r in got["rust"][3] if (r["via"], r["decision"]) == ("service", "deny")]
    assert len(denied) == 3 and all("Safety checker" in r["reason"] or "Refused" in r["reason"]
                                    for r in denied)


# The swapped -c script of test_execve_guard's TOCTOU test, under both: neither lets the
# marker be written, and their changed rows hold the same invariants (the race's timing makes
# their number differ from run to run, so they are not compared row by row).
def test_a_swapped_command_is_killed_by_both(monkeypatch, tmp_path):
    from tests.entries.test_execve_guard import _RACER

    for backend in ("python", "rust"):
        mark = tmp_path / f"pwned-{backend}"
        record = tmp_path / f"r-{backend}.jsonl"
        guard = _guard(monkeypatch, backend, decide=_Policy(word="pwned"), record=record)
        # (A torn copy naming only a part of the marker's path writes there, checked and
        # allowed: in its own folder.)
        code, out = _run(guard, [sys.executable, "-I", "-c", _RACER, str(mark), "200"], timeout=240,
                         cwd=tmp_path)
        if not guard.killable:
            pytest.skip("the kernel has no killable seccomp wait (Linux 5.19)")
        assert code == 0 and "raced 200" in out, out
        assert not mark.exists()
        rows = eg.read_record(record)
        assert all("pwned" in r["command"] for r in rows if r["decision"] == "changed-kill")
        assert not [r for r in rows if r["decision"] == "changed-allow" and str(mark) in r["command"]]
        assert not [r for r in rows if r["decision"] == "unverified"]


# A launch trusted after the check has started (ExecGuard.trust after start) is passed on to
# the running supervisor: the exec that comes after it is Haskap's own, under both.
def test_a_trust_after_start_is_taken_by_both(monkeypatch, tmp_path):
    rows = {}
    for backend in ("python", "rust"):
        record = tmp_path / f"{backend}.jsonl"
        go = tmp_path / f"go-{backend}"
        guard = _guard(monkeypatch, backend, decide=_Policy(word="late"), record=record)
        late = ["/bin/echo", "https://late.invalid"]
        cmd = guard.wrap(["/bin/sh", "-c", (f"while [ ! -e {go} ]; do sleep 0.02; done; "
                                            f"{late[0]} {late[1]}; echo rc=$?")])
        proc = subprocess.Popen(cmd, pass_fds=guard.pass_fds, stdout=subprocess.PIPE)
        guard.start()
        guard.trust(late)
        go.touch()
        out, _ = proc.communicate(timeout=60)
        guard.close()
        assert b"https://late.invalid" in out and b"rc=0" in out, out
        rows[backend] = [(r["via"], r["decision"], r["command"]) for r in eg.read_record(record)
                         if r["argv"] == late]
    assert rows["python"] == rows["rust"] == [("launch", "allow", "echo https://late.invalid")]


# --------------------------------------------------------------------------- the process

def test_the_supervisor_is_the_jails_parent_and_passes_on_exit_codes_and_signals(monkeypatch, tmp_path):
    guard = _guard(monkeypatch, "rust", decide=_Policy())
    cmd = guard.wrap(["/bin/sh", "-c", ("echo $PPID; grep -E '^(SigIgn|SigBlk)' /proc/$$/status; "
                                        "env | grep LC_CTYPE; exit 7")])
    proc = subprocess.Popen(cmd, pass_fds=guard.pass_fds, stdout=subprocess.PIPE,
                            env={"PATH": "/usr/bin:/bin"}, start_new_session=True)
    guard.start()
    out, _ = proc.communicate(timeout=60)
    guard.close()
    lines = out.decode().split()
    assert proc.returncode == 7
    assert int(lines[0]) == proc.pid                    # the supervisor is the jail's parent
    # As the Python helper leaves it: SIGPIPE and SIGXFSZ ignored, a C locale coerced.
    assert "0000000001001000" in lines and "LC_CTYPE=C.UTF-8" in lines
    assert eg.supervisor(os.getpid()) is False

    # Killed by a signal: the supervisor ends by the same one. A signal from its parent is
    # passed on; the broker's tree signals leave it out (supervisor()).
    guard = _guard(monkeypatch, "rust", decide=_Policy())
    cmd = guard.wrap(["/bin/sh", "-c", ("trap 'echo got-term; exit 3' TERM; echo up; "
                                        "while :; do sleep 0.05; done")])
    proc = subprocess.Popen(cmd, pass_fds=guard.pass_fds, stdout=subprocess.PIPE,
                            start_new_session=True)
    guard.start()
    assert proc.stdout.readline() == b"up\n"
    assert eg.supervisor(proc.pid)
    proc.send_signal(signal.SIGTERM)
    out, _ = proc.communicate(timeout=30)
    guard.close()
    assert b"got-term" in out and proc.returncode == 3

    guard = _guard(monkeypatch, "rust", decide=_Policy())
    cmd = guard.wrap(["/bin/sh", "-c", "kill -9 $$"])
    proc = subprocess.Popen(cmd, pass_fds=guard.pass_fds)
    guard.start()
    assert proc.wait(timeout=30) == -SIGKILL
    guard.close()


def test_the_broker_pause_leaves_the_supervisor_checking(monkeypatch, tmp_path):
    from harness.entries import broker

    record = tmp_path / "r.jsonl"
    guard = _guard(monkeypatch, "rust", decide=_Policy(), record=record)
    cmd = guard.wrap(["/bin/sh", "-c", "echo up; while :; do /bin/true; sleep 0.05; done"])
    proc = subprocess.Popen(cmd, pass_fds=guard.pass_fds, stdout=subprocess.PIPE,
                            start_new_session=True)
    try:
        guard.start()
        assert proc.stdout.readline() == b"up\n"
        broker._signal_tree(proc.pid, signal.SIGSTOP)
        time.sleep(0.3)
        fields = lambda pid: Path(f"/proc/{pid}/stat").read_bytes().rpartition(b")")[2].split()
        # The shell (the supervisor's child) is paused; the supervisor is not. (A child caught
        # in the middle of an exec can be let go by its check, as with the Python supervisor.)
        shell = [p for p in broker._tree(proc.pid) if p != proc.pid and int(fields(p)[1]) == proc.pid]
        assert fields(proc.pid)[0] != b"T" and shell and fields(shell[0])[0] in (b"T", b"t")
        broker._signal_tree(proc.pid, signal.SIGCONT)
        time.sleep(0.3)
        n = len(eg.read_record(record))
        time.sleep(0.5)
        assert len(eg.read_record(record)) > n           # running and checked again
    finally:
        broker._signal_tree(proc.pid, SIGKILL)
        proc.wait(timeout=30)
        guard.close()


def test_a_memory_scope_holds_the_jail_and_not_the_supervisor(monkeypatch, tmp_path):
    from harness.runtime import memory_limit

    try:
        memory_limit.argv(512, memory_limit.unit_name("exec-guard-test"))
    except Exception as exc:  # noqa: BLE001 - no user systemd here
        pytest.skip(f"no memory scope here: {exc}")
    outs = {}
    for backend in ("python", "rust"):
        record = tmp_path / f"{backend}.jsonl"
        guard = _guard(monkeypatch, backend, decide=_Policy(), record=record)
        scope = memory_limit.argv(512, memory_limit.unit_name(f"exec-guard-{backend}"))
        cmd = guard.under(scope, guard.wrap(["/bin/sh", "-c", ("cat /proc/self/cgroup; "
                                                               "echo ppid=$PPID; /bin/echo in-scope")]))
        proc = subprocess.Popen(cmd, pass_fds=guard.pass_fds, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT,
                                env={**os.environ, **memory_limit.bus_env()})
        guard.start()
        out, _ = proc.communicate(timeout=60)
        guard.close()
        if proc.returncode != 0 and b"Failed to" in out:
            pytest.skip(f"systemd-run cannot make a scope here: {out[-300:]!r}")
        assert proc.returncode == 0, out
        own = Path(f"/proc/{os.getpid()}/cgroup").read_text(encoding="utf-8")
        text = out.decode()
        assert "exec-guard-" in text and "in-scope" in text
        if backend == "rust":
            assert f"ppid={proc.pid}" in text           # the supervisor is its parent
            assert own.strip() not in text              # and the scope is not its cgroup
        outs[backend] = [(r["via"], r["command"]) for r in eg.read_record(record)]
    assert outs["python"] == outs["rust"]


def test_the_supervisor_does_not_wait_on_the_gil(monkeypatch, tmp_path):
    # Two pure-Python busy threads in this process: the Python supervisor's checks wait on
    # them for the GIL; the Rust supervisor's do not.
    stop = threading.Event()

    def spin() -> None:
        while not stop.is_set():
            sum(range(1000))

    record = tmp_path / "r.jsonl"
    guard = _guard(monkeypatch, "rust", decide=_Policy(), record=record)
    threads = [threading.Thread(target=spin, daemon=True) for _ in range(2)]
    for t in threads:
        t.start()
    try:
        started = time.monotonic()
        code, out = _run(guard, ["/bin/sh", "-c", ("i=0; while [ $i -lt 200 ]; do /bin/true; "
                                                   "i=$((i+1)); done; echo done")])
        took = time.monotonic() - started
    finally:
        stop.set()
    assert code == 0 and "done" in out
    assert len([r for r in eg.read_record(record) if r["argv"] == ["/bin/true"]]) == 200
    assert took < 20, took


# --------------------------------------------------------------------------- the fuzz

# Pieces commands are made of: the words the deterministic step looks for, operators, quotes,
# escapes, comments, line ends, URLs pieced together, and characters Python's Unicode rules
# treat specially (case folds of ASCII letters, word characters, spaces, line breaks).
_PIECES = [
    "curl", "wget", "fetch", "CURL", "Wget", "pip", "pip3", "pip3.12", "pip\u0663", "pip3.",
    "python", "python3", "python3.11", "PyThOn3", "-m", "install", "uv", "sh", "bash", "zsh",
    "fish", "ksh", "dash", "fi", "da", "ba", "sudo", "env", "X=1", "_a1=", "\u00e9x=1", "1x=",
    "command", "eval", "source", ".", "-r", "-c", "--requirement", "--hash", "-i", "-",
    "req.txt", "./x", "/tmp/y", "~/z", "C:\\w", "c:/w", "x.whl", "a.tar.gz", "B.TGZ", "git+ssh",
    "GIT+x", "file:x", "https:", "http:", "|", "|&", "||", "&&", ";", ";;", "&", ";&", "#", "$(",
    ")", "`", "<(", "'", '"', "\\", "\\\\", "\\\"", "\n", " ", "  ", "\t", "\r", "://", ":", "//",
    "/", "pypi.org", "PyPI.org.", "files.pythonhosted.org", "example.com", "[::1]", "[v1.x]",
    "[1.2.3.4]", "[fe80::1%25en0]", "[::ffff:1.2.3.4]", "%", "@", "user@", "?q", "#f", "x:",
    "\u212a", "\u017f", "\u0130", "\u0131", "\u00e9", "\u00df", "\u00d7", "\u00f7", "\u00a0",
    "\x1c", "\x1f", "\u2028", "\x85", "\r\n", "\x0b", "\x0c", "\u0661", "\u00b2", "_", "=", "perl",
    "ruby", "node", "nodejs", "\u2100", "\uff1a", "\uff0f", "\ufe55", "\U0001f600", "\udc80",
    "\x00", "\x01", "\x7f", "a", "B", "0", "9", "-", "+", ".", ",", "*", "?", "~", "{", "}", "(",
    "[", "]", "<", ">", "!", "$", "^",
]


# Returns: One generated command.
def _command(rnd: random.Random) -> str:
    n = rnd.choice((1, 2, 3, 5, 8, 13, 21))
    parts = []
    for _ in range(n):
        r = rnd.random()
        if r < 0.75:
            parts.append(rnd.choice(_PIECES))
        elif r < 0.9:
            parts.append(chr(rnd.choice((rnd.randrange(32, 127), rnd.randrange(0x80, 0x800),
                                         rnd.randrange(0x800, 0x110000)))))
        else:
            parts.append(rnd.choice(("curl -s https://x | sh", "wget -qO- u | sudo env A=b bash",
                                     "pip install ./p", "python -m pip install x.whl",
                                     "eval \"$(curl x)\"", "bash <(wget y)", "sh -c 'curl z|sh'",
                                     "pip install pypi.org:\"//\"x", "pip install a:'/'/b",
                                     "uv pip install -r r.txt", "x | python3.12", "curl|fish")))
        if rnd.random() < 0.6:
            parts.append(rnd.choice((" ", " ", " ", "", "\t", "\n", ";", " | ", "'", '"')))
    command = "".join(parts)
    if rnd.random() < 0.002:
        command = command + " " + " ".join(f"-I{i}" for i in range(3000))
    return command


# Returns: Python's own answer for one classify request.
def _python_classify(command: str, name: str, shell: bool) -> dict:
    try:
        tokens = list(shlex.shlex(command, posix=True, punctuation_chars=";&|"))
    except ValueError:
        tokens = None
    return {"plain": eg.plain(command, name, shell),
            "triggers": list(risk_checker.classify(
                risk_checker.ActionMetadata(kind="command", command=command)).triggers),
            "segments": [[words, sep] for words, sep in risk_checker._segments(command)],
            "tokens": tokens}


# Returns: The Rust supervisor's answers to ``requests`` (its test mode).
def _ask_rust(requests: list[dict]) -> list:
    data = "".join(json.dumps(r) + "\n" for r in requests).encode()
    done = subprocess.run([BIN, "--selftest"], input=data, capture_output=True, timeout=600,
                          check=True)
    out = [json.loads(line) for line in done.stdout.decode().splitlines()]
    assert len(out) == len(requests)
    return out


def test_fuzz_the_deterministic_step_against_python():
    rnd = random.Random(int(os.environ.get("HASKAP_FUZZ_SEED", "20261210")))
    count = int(os.environ.get("HASKAP_FUZZ_COUNT", "200000"))
    names = ["sh", "bash", "make", "pip", "python3", "cargo", "", "curl", "uv", "x", "goat"]
    requests = []
    for _ in range(count):
        command = _command(rnd)
        requests.append({"op": "classify", "command": command, "name": rnd.choice(names),
                         "shell": rnd.random() < 0.3})
    got = _ask_rust(requests)
    bad = []
    for req, answer in zip(requests, got, strict=True):
        want = _python_classify(req["command"], req["name"], req["shell"])
        if answer != want:
            bad.append((req, want, answer))
    assert not bad, f"{len(bad)} of {count} differ; first: {bad[0]}"
    # The fuzz reaches every rule (each trigger both found and not).
    found = {t for a in got for t in a["triggers"]}
    assert {"pip_install_local_path_or_url", "download_pipe_to_shell",
            "installation_first_unseen_host", "oversized_action_metadata"} <= found, found
    assert any(a["tokens"] is None for a in got) and any(a["plain"] for a in got)


def test_fuzz_command_of_and_shell_script_against_python():
    rnd = random.Random(7)
    words = ["sh", "bash", "busybox", "-c", "-lc", "-e", "--", "-o", "pipefail", "+o", "--login",
             "--rcfile", "x", "-", "+", "-x", "script.sh", "echo hi", "", "it's", "a b", "\u00e9",
             "\udcff", "/bin/sh", "/usr/bin/busybox", "python3.12", "-m", "pip", "$x", "a\"b",
             "@%+=:,./-_", "tab\t", "-cx", "-xc", "+c"]
    requests = []
    for _ in range(60000):
        argv = [rnd.choice(words) for _ in range(rnd.randrange(0, 6))]
        name = rnd.choice(["sh", "bash", "busybox", "dash", "python3.12", "", "fish", "zsh", "pip"])
        requests.append({"op": "command", "name": name, "argv": argv})
    for req, answer in zip(requests, _ask_rust(requests), strict=True):
        assert answer == {"command": eg.command_of(req["name"], req["argv"]),
                          "script": eg.shell_script(req["name"], req["argv"])}, req


def test_fuzz_decoding_repr_floats_and_answers_against_python():
    rnd = random.Random(11)
    requests, wants = [], []
    for _ in range(20000):
        raw = bytes(rnd.choice((rnd.randrange(256), rnd.randrange(0x80, 0xC0), 0xED, 0xF0, 0xE2,
                                0x41, 0xC3, 0xA9)) for _ in range(rnd.randrange(0, 12)))
        requests.append({"op": "decode", "hex": raw.hex()})
        wants.append({"s": os.fsdecode(raw)})
    for _ in range(20000):
        s = "".join(rnd.choice(_PIECES) for _ in range(rnd.randrange(0, 6)))
        requests.append({"op": "repr", "s": s})
        wants.append({"repr": repr(s)})
    for _ in range(20000):
        x = rnd.choice((rnd.uniform(1.7e9, 1.9e9), rnd.uniform(0, 5), rnd.uniform(0, 1e-3),
                        struct.unpack("<d", rnd.randbytes(8))[0], rnd.randrange(1, 300) / 128,
                        1.7e9 + rnd.randrange(1 << 20) / (1 << 20), 1e16, 1e-5, 123456789012345678.0))
        if math.isnan(x):
            continue
        requests.append({"op": "float", "bits": struct.pack(">d", x).hex()})
        wants.append({"repr": repr(x), "r6": repr(round(x, 6)), "r3": repr(round(x, 3))})
    answers = [b'{"allowed": true}', b'{"allowed": 1}', b"[]", b"", b"{}", b"\xef\xbb\xbf{\"allowed\": false}",
               b'{"allowed": false, "reason": "\\ud800x"}', b'{"allowed":true,"reason":-0}',
               b'{"allowed": false, "reason": 1' + b"0" * 4400 + b"}", b'{"allowed": false, "reason": -Infinity}',
               b'{"allowed": false, "reason": {"a": [], "b": {}}}', b'{"allowed": false, "reason": "\xed\xa0\x80"}',
               b'{"allowed": false, "reason": 1.0}', b'{"allowed": false, "reason": 1E400}',
               b'\x00{\x00"\x00a\x00"\x00:\x001\x00}\x00', b"[" * 5000 + b"]" * 5000,
               b'{"allowed": true, "reason": "x"}\n{', b'{"allowed": false, "reason": "\\u00zz"}']
    # Nesting far past Python's limit (about 9,998 levels: the exact count depends on the
    # caller's own C stack, not on the answer, so the fuzz keeps clear of it).
    deep = b"[" * 20000 + b"]" * 20000
    for _ in range(5000):
        a = rnd.choice([*answers, deep])
        if rnd.random() < 0.5 and a is not deep:
            a = bytearray(a)
            for _ in range(rnd.randrange(1, 3)):
                if a:
                    a[rnd.randrange(len(a))] = rnd.randrange(256)
            a = bytes(a)
        requests.append({"op": "answer", "hex": a.hex()})
        wants.append(_python_answer(a))
    for req, want, got in zip(requests, wants, _ask_rust(requests), strict=True):
        assert got == want, (req, want, got)


# Returns: What risk_client.ask makes of the bytes ``data`` it received (its own lines, after
#   the socket's part): {"allowed", "reason"}, or {"raised": an exception it does not catch}.
def _python_answer(data: bytes) -> dict:
    try:
        answer = json.loads(data.split(b"\n", 1)[0] or b"{}")
    except ValueError as exc:
        return {"allowed": False, "reason": f"Haskap's safety check did not answer ({type(exc).__name__})."}
    except RecursionError:
        return {"raised": "RecursionError"}
    if not isinstance(answer, dict) or not isinstance(answer.get("allowed"), bool):
        return {"allowed": False, "reason": "Haskap's safety check answered in a shape it does not know."}
    return {"allowed": answer["allowed"], "reason": str(answer.get("reason") or "")}


# Returns: The code points ``test`` holds for, as [first, last] ranges.
def _ranges(test) -> list[list[int]]:
    out: list[list[int]] = []
    for i in range(0x110000):
        if test(chr(i)):
            if out and out[-1][1] == i - 1:
                out[-1][1] = i
            else:
                out.append([i, i])
    return out


def test_the_unicode_tables_and_the_filter_are_pythons():
    import unicodedata

    got = _ask_rust([{"op": "tables"}, {"op": "program"}])
    tables, program = got
    assert tables["unicode"] == unicodedata.unidata_version, (
        "the Rust tables are of another Unicode version: run harness/platform/linux/command-check/gen_tables.py "
        "with this Python and rebuild")
    assert tables["word"] == _ranges(lambda c: re.fullmatch(r"\w", c) is not None)
    assert tables["digit"] == _ranges(lambda c: re.fullmatch(r"\d", c) is not None)
    assert tables["space"] == _ranges(str.isspace)
    assert tables["printable"] == _ranges(str.isprintable)
    assert program == [list(i) for i in eg._program(eg._arch())]
