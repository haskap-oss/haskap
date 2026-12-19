# tests/infra/test_cleanup_ownership.py
# Purpose: Checks that the test tooling's cleanup (tests/support/testroot.py, tests/support/ui_leaks.py,
#   scripts/run_tests.py) signals only processes it can show are its own: never one found by its
#   command line, never a pid or group number taken over, never one that has ended.
# Used by: pytest (scripts/run_tests.py collects it).
# Every process here is one this test started. The kernel gives out pids on its own, so a pid taken
#   over is shown by a Popen whose pid names another process of the test's, or by a record with an
#   earlier start time. The runner checks start scripts/run_tests.py on tiny suites of their own, each
#   with its own temp base and cache, as tests/infra/test_test_infra.py does.

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from harness.runtime import run_control
from tests.support import testroot, ui_leaks

SIGKILL = getattr(signal, "SIGKILL", signal.SIGTERM)   # Windows has none: its SIGTERM ends a process at once

ROOT = Path(__file__).resolve().parents[2]
RUNNER = ROOT / "scripts" / "run_tests.py"
CONFTEST = "from tests.support.rootplugin import *  # noqa: F401,F403\n"
SLEEP = [sys.executable, "-c", "import time; time.sleep(300)"]
# Windows: no zombie, process group, pidfd or /proc to check a pid by. A Popen holds its
#   process's handle until it is reaped, so testroot acts only on one not yet reaped, and each
#   run_tests worker's kill-on-close job ends whatever its tests leave: the runner checks below.
LINUX_IDENTITY = pytest.mark.skipif(
    sys.platform == "win32",
    reason="checks pidfd, process group and /proc identity, which Windows lacks; a worker's job "
           "ends its leftovers there (test_a_passing_run_ends_children_and_grandchildren_of_every_kind)")


# Per test: an empty temp base in tmp_path, separate from the surrounding run's root.
@pytest.fixture
def base(tmp_path):
    path = tmp_path / "base"
    path.mkdir()
    return path


# Fixture: identities of processes the test started that are not its children; each still
#   running as itself is sent SIGKILL after the test (run_control.send: never a pid taken over).
@pytest.fixture
def strays():
    idents: list = []
    yield idents
    for ident in idents:
        if ident is not None:
            run_control.send(ident, SIGKILL)


# Records every signal other than 0 sent through os.kill, os.killpg or signal.pidfd_send_signal
#   from now on (the calls still go through).
# Returns: the list the signals are appended to.
def _spy(monkeypatch) -> list:
    sent: list = []
    for mod, name in ((os, "kill"), (os, "killpg"), (signal, "pidfd_send_signal")):
        real = getattr(mod, name, None)
        if real is None:                    # Windows has no killpg or pidfd_send_signal
            continue

        # The real call, recorded when it sends a signal.
        def call(target, sig, *rest, _real=real, _name=name):
            if sig:
                sent.append((_name, target, sig))
            return _real(target, sig, *rest)

        monkeypatch.setattr(mod, name, call)
    return sent


# Returns: the command line of process pid, or b"" when it cannot be read.
def _cmdline(pid: int) -> bytes:
    try:
        return Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return b""


# Returns: True when pid runs with start time start (not ended, not a zombie).
def _runs(pid: int, start: int | None = None) -> bool:
    ident = testroot.identity(pid)
    return ident is not None and (start is None or ident["start"] == start)


# Waits up to seconds for every (pid, start) in procs to end.
# Returns: the pids still running as themselves.
def _wait_gone(procs: list[tuple[int, int]], seconds: float = 15.0) -> list[int]:
    stop = time.monotonic() + seconds
    while time.monotonic() < stop and any(_runs(p, s) for p, s in procs):
        time.sleep(0.1)
    return [p for p, s in procs if _runs(p, s)]


# Returns: the current environment without the run's root, queue, worker and browser variables,
#   pointed at a base and cache in tmp_path.
def _env(tmp_path: Path) -> dict:
    env = {k: v for k, v in os.environ.items()
           if k not in (testroot.ENV_ROOT, "HASKAP_TEST_QUEUE", "HASKAP_TEST_WORKER", "HASKAP_BROWSER_TESTS")}
    return {**env, testroot.ENV_BASE: str(tmp_path / "base"), "HASKAP_TEST_CACHE": str(tmp_path / "cache"),
            "PYTHONUNBUFFERED": "1"}


# Writes a suite directory tmp_path/name with the rootplugin conftest and test_<name>.py holding body.
# Returns: the suite directory.
def _suite(tmp_path: Path, name: str, body: str) -> Path:
    where = tmp_path / name
    where.mkdir()
    (where / "conftest.py").write_text(CONFTEST, encoding="utf-8")
    (where / f"test_{name}.py").write_text(body, encoding="utf-8")
    return where


# Returns: scripts/run_tests.py started on args with two workers in a new session, output captured.
def _runner(tmp_path: Path, *args: str) -> subprocess.Popen:
    return subprocess.Popen([sys.executable, str(RUNNER), "-n", "2", "-q", *args], cwd=ROOT,
                            env=_env(tmp_path), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            start_new_session=True)


# Waits up to 60 seconds for a suite's test to write its JSON file at path.
# Returns: what it wrote.
def _wait_for(path: Path, runner: subprocess.Popen) -> object:
    stop = time.monotonic() + 60
    while not path.exists() and time.monotonic() < stop and runner.poll() is None:
        time.sleep(0.1)
    assert path.exists(), runner.stdout.read() if runner.poll() is not None else "the test never started"
    return json.loads(path.read_text(encoding="utf-8"))


# Test code that starts `sleep 300` processes of every kind a test leaves (a plain child, one in a
#   session of its own with a child of its own, a grandchild that left for a session of its own, and
#   one started outside subprocess.Popen with an empty environment, unrecorded and unmarked, in the
#   worker's group) and writes their [pid, start] pairs to the JSON file `out`.
def _leaver(out: Path) -> str:
    if sys.platform == "win32":
        return _windows_leaver(out)
    return (
        "import json, os, subprocess, time\n"
        "from tests.support import testroot\n"
        "def started():\n"
        "    plain = subprocess.Popen(['sleep', '300'])\n"
        "    group = subprocess.Popen(['sh', '-c', 'sleep 300 & echo $!; exec sleep 300'],\n"
        "                             start_new_session=True, stdout=subprocess.PIPE, text=True)\n"
        "    grandchild = int(group.stdout.readline())\n"
        "    daemon = subprocess.Popen(['sh', '-c', 'setsid sleep 300 </dev/null >/dev/null 2>&1 & echo $!'],\n"
        "                              stdout=subprocess.PIPE, text=True)\n"
        "    left = int(daemon.stdout.readline()); daemon.wait()\n"
        "    bare = os.spawnve(os.P_NOWAIT, '/bin/sleep', ['sleep', '300'], {})\n"
        "    pids = [plain.pid, group.pid, grandchild, left, bare]\n"
        "    time.sleep(0.3)\n"
        "    return [[p, testroot.identity(p)['start']] for p in pids]\n"
        "def write(pairs):\n"
        f"    tmp = {str(out)!r} + '.tmp'\n"
        "    open(tmp, 'w').write(json.dumps(pairs))\n"
        f"    os.rename(tmp, {str(out)!r})\n")


# Windows: what _leaver starts, in Windows' kinds: a plain child, one in a process group of its
#   own with a child of its own, a grandchild detached from its parent's console, and one started
#   outside subprocess.Popen (CreateProcess itself; os.spawnve with an environment ends the
#   caller with an access violation there) with nearly no environment, unrecorded and unmarked.
#   Python sleepers: Windows has no sleep program.
def _windows_leaver(out: Path) -> str:
    return (
        "import _winapi, json, os, subprocess, sys, time\n"
        "from tests.support import testroot\n"
        "SLEEP = [sys.executable, '-c', 'import time; time.sleep(300)']\n"
        "SPAWN = 'import subprocess; p = subprocess.Popen({!r}, creationflags={}); print(p.pid, flush=True)'\n"
        "def started():\n"
        "    plain = subprocess.Popen(SLEEP)\n"
        "    group = subprocess.Popen([sys.executable, '-c', SPAWN.format(SLEEP, 0) + '; p.wait()'],\n"
        "                             creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,\n"
        "                             stdout=subprocess.PIPE, text=True)\n"
        "    grandchild = int(group.stdout.readline())\n"
        "    flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP\n"
        "    daemon = subprocess.Popen([sys.executable, '-c', SPAWN.format(SLEEP, flags)],\n"
        "                              stdout=subprocess.PIPE, text=True)\n"
        "    left = int(daemon.stdout.readline()); daemon.wait()\n"
        "    _h, _t, bare, _i = _winapi.CreateProcess(sys.executable, subprocess.list2cmdline(SLEEP),\n"
        "                                             None, None, False, 0,\n"
        "                                             {'SYSTEMROOT': os.environ['SYSTEMROOT']},\n"
        "                                             None, None)\n"
        "    pids = [plain.pid, group.pid, grandchild, left, bare]\n"
        "    time.sleep(0.3)\n"
        "    return [[p, testroot.identity(p)['start']] for p in pids]\n"
        "def write(pairs):\n"
        f"    tmp = {str(out)!r} + '.tmp'\n"
        "    open(tmp, 'w').write(json.dumps(pairs))\n"
        f"    os.rename(tmp, {str(out)!r})\n")


# ------------------------------------------------------------------ testroot


# Checks that processes that ended before cleanup get no signal at all: a recorded one that was
#   reaped, a recorded zombie, a tracked group leader that was reaped and an untracked child
#   that was reaped.
@LINUX_IDENTITY
def test_a_process_that_ended_before_cleanup_gets_no_signal(base, monkeypatch):
    root = testroot.create_root(base)
    gone = subprocess.Popen(SLEEP, start_new_session=True)
    zombie = subprocess.Popen(SLEEP)
    leader = testroot.track(subprocess.Popen(SLEEP, start_new_session=True), "test", group=True)
    try:
        assert testroot.register_process(gone.pid, "test", root)
        assert testroot.register_process(zombie.pid, "test", root)
        for p in (gone, zombie, leader):
            p.kill()
        gone.wait()
        leader.wait()
        stop = time.monotonic() + 10
        while (run_control.proc_stat(zombie.pid) or {}).get("state") != "Z" and time.monotonic() < stop:
            time.sleep(0.02)
        assert run_control.proc_stat(zombie.pid)["state"] == "Z"
        sent = _spy(monkeypatch)
        assert testroot.stop_recorded(root, grace=0.5) == []
        testroot.stop_process(leader, 0.5, group=True)
        testroot.stop_process(gone, 0.5)
        assert not testroot.signal_child(zombie, signal.SIGTERM)
        assert not testroot.signal_child(gone, signal.SIGTERM)
        assert sent == [], f"an ended process was signalled: {sent}"
    finally:
        zombie.wait()
        testroot.remove_root(root, mine=True)


# Checks that a child's pid and the group number it led, taken over by another process after the
#   child was reaped, never reach that process: stop_process and signal_child go through the pidfd
#   taken while the child was this process's (track's, or none for a child reaped untracked).
def test_a_pid_and_group_number_taken_over_after_reaping_are_left_alone(monkeypatch):
    other = subprocess.Popen(SLEEP, start_new_session=True)         # took the number
    try:
        tracked = testroot.track(subprocess.Popen(SLEEP, start_new_session=True), "test", group=True)
        untracked = subprocess.Popen(SLEEP, start_new_session=True)
        for p in (tracked, untracked):
            p.kill()
            p.wait()
            p.pid = other.pid                     # the reaped child's pid now names `other`
        sent = _spy(monkeypatch)
        for p in (tracked, untracked):
            testroot.stop_process(p, 0.5, group=True)
            assert not testroot.signal_child(p, SIGKILL)
        testroot.stop_tracked("test", grace=0.5)
        assert other.poll() is None and sent == [], f"the process that took the pid was signalled: {sent}"
    finally:
        other.kill()
        other.wait()


# Checks that stop_process still ends what a tracked group leader left in its group after the
#   leader itself ended and was reaped: a child and a grandchild (the group is reached through the
#   leader's pidfd).
@LINUX_IDENTITY
def test_a_tracked_leaders_children_and_grandchildren_are_ended_after_it_is_reaped():
    leader = testroot.track(subprocess.Popen(
        ["sh", "-c", "sh -c 'sleep 300 & echo $!; wait' & echo $!; sleep 0.2; exit 0"],
        start_new_session=True, stdout=subprocess.PIPE, text=True), "test", group=True)
    kids = [int(leader.stdout.readline()) for _ in range(2)]
    leader.wait()
    left = [(p, testroot.identity(p)["start"]) for p in kids]
    assert all(_runs(p, s) for p, s in left), "the child and grandchild outlive their leader"
    testroot.stop_process(leader, 2.0, group=True)
    leader.stdout.close()
    assert _wait_gone(left, 10) == []


# Checks that a process whose command line names the root, but which the run cannot show to be
#   its own, is left alone. First a recorded group leader that ended and whose pid and group
#   number a look-alike took (the look-alike's command line names the root, its start time is
#   later than the record's); then a member of a gone leader's group that names the root on its
#   command line but carries no mark in its environment. Both survive every cleanup of the root,
#   the worker's and the run's, and removing the root.
@LINUX_IDENTITY
def test_a_similar_command_line_is_never_a_reason_to_stop_a_process(base, strays):
    root = testroot.create_root(base)
    plain_env = {k: v for k, v in os.environ.items() if k != testroot.ENV_ROOT}
    lookalike = subprocess.Popen([*SLEEP, str(root), f"{testroot.ENV_ROOT}={root}"],
                                 start_new_session=True, env=plain_env)
    try:
        ident = testroot.identity(lookalike.pid)
        # The leader the run recorded: the same pid and group number, an earlier start time.
        entry = {**ident, "start": ident["start"] - 7, "cmd": "0" * 16, "leader": True,
                 "boot": run_control.boot_id(), "by": os.getpid(), "label": "leader", "head": "sh"}
        (root / "procs.jsonl").write_text(json.dumps(entry) + "\n", encoding="utf-8")
        assert testroot.stop_recorded(root, by=os.getpid(), grace=0.5) == []
        assert testroot.stop_recorded(root, grace=0.5) == []

        leader = subprocess.Popen(
            ["sh", "-c", f"exec {sys.executable} -c 'import time; time.sleep(300)' {root} & echo $!; exec sleep 300"],
            start_new_session=True, stdout=subprocess.PIPE, text=True, env=plain_env)
        member = int(leader.stdout.readline())
        strays.append(run_control.identify(member))
        assert testroot.register_process(leader.pid, "leader", root)
        leader.kill()
        leader.wait()
        stop = time.monotonic() + 5              # (empty while its exec finishes)
        while str(root).encode() not in _cmdline(member) and time.monotonic() < stop:
            time.sleep(0.02)
        assert str(root).encode() in _cmdline(member), "its command line names the root"
        assert testroot.stop_recorded(root, by=os.getpid(), grace=0.5) == []
        assert testroot.stop_recorded(root, grace=0.5) == []
        assert testroot.remove_root(root, mine=True)
        assert lookalike.poll() is None and _runs(member), "neither is the root's to stop"
    finally:
        lookalike.kill()
        lookalike.wait()


# Checks that ui_leaks stops a process that carries the closed UI's mark and leaves one that
#   carries another UI's mark or none, though both run the same command.
@pytest.mark.skipif(sys.platform == "win32",
                    reason="ui_leaks finds a marked process by its /proc environment, which Windows "
                           "lacks; a worker's job ends what a UI leaves there")
def test_ui_leaks_stops_only_what_carries_the_uis_mark():
    mark = "a" * 32
    marked = subprocess.Popen(SLEEP, env={**os.environ, ui_leaks.MARK: mark})
    other = subprocess.Popen(SLEEP, env={**os.environ, ui_leaks.MARK: "b" * 32})
    bare = subprocess.Popen(SLEEP, env={k: v for k, v in os.environ.items() if k != ui_leaks.MARK})
    try:
        stop = time.monotonic() + 5
        while marked.pid not in ui_leaks.marked(mark) and time.monotonic() < stop:
            time.sleep(0.02)
        for pid in (marked.pid, other.pid, bare.pid):
            ui_leaks._kill_marked(pid, mark)
        assert marked.wait(timeout=10) == -SIGKILL
        assert other.poll() is None and bare.poll() is None
    finally:
        for p in (marked, other, bare):
            p.kill()
            p.wait()


# ------------------------------------------------------------------ the runner


# Checks that a passing run leaves none of the processes its test started: a plain child, a group
#   leader in a session of its own and its child, a grandchild in a session of its own, and one
#   started outside subprocess.Popen with an empty environment in the worker's group (no record,
#   no mark: reached through the worker's pinned group).
def test_a_passing_run_ends_children_and_grandchildren_of_every_kind(tmp_path, base):
    out = tmp_path / "pids.json"
    suite = _suite(tmp_path, "s", _leaver(out) + "def test_leaves():\n    write(started())\n")
    p = _runner(tmp_path, str(suite))
    text, _ = p.communicate(timeout=180)
    assert p.returncode == 0, text
    pairs = [tuple(x) for x in json.loads(out.read_text(encoding="utf-8"))]
    assert _wait_gone(pairs, 10) == [], f"left running: {pairs}"
    assert list(base.iterdir()) == []


# Checks that two runs at once in roots of their own stop only their own processes: the run that
#   ends first leaves every process of the other running, and the other then ends its own.
def test_two_runs_at_once_stop_only_their_own_processes(tmp_path, base):
    go = tmp_path / "go"
    first = _suite(tmp_path, "first", _leaver(tmp_path / "first.json") + (
        "def test_waits():\n"
        "    write(started())\n"
        f"    while not os.path.exists({str(go)!r}):\n"
        "        time.sleep(0.1)\n"))
    second = _suite(tmp_path, "second", _leaver(tmp_path / "second.json")
                    + "def test_leaves():\n    write(started())\n")
    a = _runner(tmp_path, str(first))
    try:
        mine_a = [tuple(x) for x in _wait_for(tmp_path / "first.json", a)]
        b = _runner(tmp_path, str(second))
        text_b, _ = b.communicate(timeout=180)
        assert b.returncode == 0, text_b
        mine_b = [tuple(x) for x in json.loads((tmp_path / "second.json").read_text(encoding="utf-8"))]
        assert _wait_gone(mine_b, 10) == [], "the second run ended its own"
        assert all(_runs(pid, start) for pid, start in mine_a), "and none of the first run's"
        go.write_text("", encoding="utf-8")
        text_a, _ = a.communicate(timeout=180)
        assert a.returncode == 0, text_a
        assert _wait_gone(mine_a, 10) == []
        assert list(base.iterdir()) == []
    finally:
        go.write_text("", encoding="utf-8")
        if a.poll() is None:
            a.kill()
            a.wait()


# Checks that a run interrupted a second time while its workers are being stopped (a worker that
#   ignores Ctrl-C) still exits with 2 after removing its root and stopping every process its test
#   started.
@pytest.mark.skipif(sys.platform == "win32",
                    reason="Windows delivers no SIGTERM to another process: Popen.send_signal ends it "
                           "outright, and its worker's job with it")
def test_a_run_interrupted_again_while_it_stops_leaves_nothing(tmp_path, base):
    out = tmp_path / "pids.json"
    suite = _suite(tmp_path, "s", _leaver(out) + (
        "import signal\n"
        "def test_waits():\n"
        "    write(started())\n"
        "    signal.signal(signal.SIGINT, signal.SIG_IGN)\n"
        "    time.sleep(240)\n"))
    p = _runner(tmp_path, str(suite))
    try:
        pairs = [tuple(x) for x in _wait_for(out, p)]
        time.sleep(0.5)                          # the worker ignores SIGINT by now
        p.send_signal(signal.SIGTERM)
        time.sleep(1.0)                          # it waits for that worker
        p.send_signal(signal.SIGTERM)
        text, _ = p.communicate(timeout=120)
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()
    assert p.returncode == 2, text
    assert "interrupted" in text
    assert _wait_gone(pairs, 10) == [], f"left running: {pairs}"
    assert list(base.iterdir()) == []
