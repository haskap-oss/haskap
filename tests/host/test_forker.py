# tests/host/test_forker.py
# Purpose: Checks that runs forked from one process that has Haskap loaded (harness.host.forker) are
#   what they would be as programs of their own (session, folder, environment, output, command line,
#   exit code), and share its memory: the most each may hold to itself is held here, so that a change
#   which makes every run bigger is seen. Also: a process that is gone, or whose code has changed, is
#   replaced; a run outlives the window that started it; and what cannot be forked is left to the
#   caller. It can be started ahead of the first run, where memory is free.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.host import check_ahead, forker
from harness.runtime.run_env import subprocess_env
from harness.ui import host_runs

ROOT = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="runs are forked on Linux alone")

# The most memory a run that has not begun its work may hold that no other run shares, in MB. (It is
# 4 or 5; one started as a program holds about 60.)
MOST_MB = 12
# The most the process holds while it waits for the first run, in MB. (It is about 60.)
MOST_AHEAD_MB = 90


@pytest.fixture(autouse=True)
def _none_left():
    forker._drop()
    yield
    forker._drop()


def _argv(*args: str) -> list[str]:
    return [sys.executable, "-m", "harness.cli", "host", *args]


# Starts run ``argv``, its output to ``out``. Returns: it.
def _spawn(argv, out: Path, cwd=None, **env):
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        return forker.spawn(argv, cwd=str(cwd or Path.cwd()), env={**subprocess_env(), **env}, out=fd)
    finally:
        os.close(fd)


# A run that goes no further than to open its workflow until something is written to it (a pipe).
def _held(tmp_path: Path, name: str = "wf"):
    pipe = tmp_path / name
    os.mkfifo(pipe)
    p = _spawn(_argv("run", str(pipe), "--model", "openai/x", "--run-id", name), tmp_path / f"{name}.log")
    assert p is not None
    end = time.monotonic() + 20
    # (Opening it to write without waiting works once the run has it open.)
    while time.monotonic() < end:
        try:
            return p, os.open(pipe, os.O_WRONLY | os.O_NONBLOCK)
        except OSError:
            time.sleep(0.02)
    raise AssertionError("the run never opened its workflow: " + (tmp_path / f"{name}.log").read_text())


# Returns: How much memory process ``pid`` holds that no other process shares, in MB.
def _own_mb(pid: int) -> float:
    rows = [ln.split() for ln in Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines()]
    return sum(int(r[1]) for r in rows if r[0] in ("Private_Dirty:", "Private_Clean:")) / 1024


def test_a_forked_run_is_what_it_would_be_as_a_program(tmp_path):
    p = _spawn(_argv("status", "nope", "--runs-root", str(tmp_path)), tmp_path / "out")
    assert p.wait(30) == 2 and p.poll() == 2
    assert (tmp_path / "out").read_text() == "no host run nope\n"
    first = forker._NOW["proc"].pid
    p, w = _held(tmp_path)
    assert forker._NOW["proc"].pid == first and p.poll() is None
    assert Path(f"/proc/{p.pid}/cmdline").read_bytes().rstrip(b"\0").split(b"\0") == [os.fsencode(a) for a in p.args]
    assert host_runs._drives(p.pid, "wf") and not host_runs._drives(p.pid, "other")
    assert os.getsid(p.pid) == p.pid and os.readlink(f"/proc/{p.pid}/cwd") == os.getcwd()
    assert Path(f"/proc/{first}/cmdline").read_bytes().rstrip(b"\0").split(b"\0")[1:] == [b"-m", b"harness.host.forker"]
    with pytest.raises(subprocess.TimeoutExpired):
        p.wait(0.05)
    os.write(w, b"[]")
    os.close(w)
    assert p.wait(30) == 2 and "does not hold a workflow" in (tmp_path / "wf.log").read_text()
    # One ended from outside says by what.
    p, w = _held(tmp_path, "two")
    p.terminate()
    assert p.wait(30) == -15
    os.close(w)


# Started in a project's folder, no run takes a file of that project for a module of its own: neither forked nor as a
# program by itself.
@pytest.mark.parametrize("how", ["forked", "program"])
def test_a_run_takes_nothing_of_the_folder_it_starts_in_for_python_s_own(tmp_path, monkeypatch, how):
    project, ran = tmp_path / "project", tmp_path / "ran"
    (project / "harness").mkdir(parents=True)
    for name in ("json.py", "yaml.py", "typing.py", "harness/__init__.py"):
        (project / name).write_text(f"open({str(ran)!r}, 'a').write({name!r})\nraise ImportError('the project')\n")
    monkeypatch.chdir(project)
    argv = host_runs._host_argv(SimpleNamespace(host_runs_root=tmp_path / "runs"), "status", "nope")
    env = {**subprocess_env(), "PYTHONPATH": str(ROOT)}
    if how == "forked":
        p = _spawn(argv, tmp_path / "out", project, PYTHONPATH=str(ROOT))
        assert p is not None
        assert p.wait(30) == 2
    else:
        with open(tmp_path / "out", "w") as out:
            assert subprocess.run(argv, cwd=project, env=env, stdout=out, stderr=out, check=False).returncode == 2
    assert (tmp_path / "out").read_text() == "no host run nope\n" and not ran.exists()


def test_runs_beside_each_other_share_what_they_have_loaded(tmp_path):
    runs = [_held(tmp_path, f"r{i}") for i in range(4)]
    try:
        own = [round(_own_mb(p.pid), 1) for p, _w in runs]
        # (More: load what it needs in harness.host.forker.MODULES, or only where it is used.)
        assert max(own) <= MOST_MB, own
        os.mkfifo(tmp_path / "r9")
        alone = subprocess.Popen(_argv("run", str(tmp_path / "r9"), "--model", "openai/x"), env=subprocess_env())
        time.sleep(3)
        try:
            assert _own_mb(alone.pid) > 3 * max(own)
        finally:
            alone.kill()
            alone.wait()
    finally:
        for p, w in runs:
            p.kill()
            p.wait(10)
            os.close(w)


# Another environment, one that was killed, and one whose code has changed each get a new process.
def test_a_process_that_does_not_fit_is_replaced(tmp_path):
    def pid(**env) -> int:
        assert _spawn(_argv("status", "nope", "--runs-root", str(tmp_path)), tmp_path / "out", **env).wait(30) == 2
        return forker._NOW["proc"].pid

    first = pid()
    assert pid() == first
    second = pid(HASKAP_LANGUAGE_TEST="x")
    assert second != first
    os.kill(second, 9)
    third = pid(HASKAP_LANGUAGE_TEST="x")
    assert third != second
    mine = Path(forker.__file__)
    was = mine.stat()
    os.utime(mine, ns=(was.st_atime_ns, was.st_mtime_ns + 1))
    try:
        assert pid(HASKAP_LANGUAGE_TEST="x") != third
    finally:
        os.utime(mine, ns=(was.st_atime_ns, was.st_mtime_ns))


# The window that started it ends: the run goes on, and the process they were forked from after it.
def test_a_run_outlives_its_window(tmp_path):
    pipe = tmp_path / "wf"
    os.mkfifo(pipe)
    code = ("import os, sys; from harness.host import forker; from harness.runtime.run_env import subprocess_env;"
            f"p = forker.spawn({_argv('run', str(pipe), '--model', 'openai/x')!r}, cwd=os.getcwd(), env=subprocess_env(), "
            f"out=os.open({str(tmp_path / 'log')!r}, os.O_WRONLY | os.O_CREAT, 0o600));"
            "print(p.pid, forker._NOW['proc'].pid)")
    said = subprocess.run([sys.executable, "-c", code], env=subprocess_env(), capture_output=True, text=True,
                          timeout=60, check=True).stdout.split()
    run, parent = map(int, said)
    time.sleep(0.3)
    assert os.path.exists(f"/proc/{run}") and os.path.exists(f"/proc/{parent}")
    with pipe.open("w") as fh:
        fh.write("[]")
    end = time.monotonic() + 20
    while time.monotonic() < end and (os.path.exists(f"/proc/{run}") or os.path.exists(f"/proc/{parent}")):
        time.sleep(0.05)
    assert not os.path.exists(f"/proc/{run}") and not os.path.exists(f"/proc/{parent}")
    assert "does not hold a workflow" in (tmp_path / "log").read_text()


def test_what_cannot_be_forked_is_left_to_the_caller(tmp_path, monkeypatch):
    out = tmp_path / "out"
    assert _spawn(["/bin/echo", "hi"], out) is None
    assert _spawn(_argv("run", "x" * forker.LINE_BYTES), out) is None
    monkeypatch.setattr(sys, "platform", "darwin")
    assert _spawn(_argv("status", "nope"), out) is None
    assert not out.read_text() and not forker._NOW


# Started ahead, it is the one the next run is forked from, and it holds no more than MOST_AHEAD_MB; there is one at a
# time, none where memory is short or cannot be told, and it ends by itself when no run comes.
def test_it_is_started_ahead_of_a_run_where_memory_is_free(tmp_path, monkeypatch):
    from harness.tool_search import worker

    how = {"cwd": str(Path.cwd()), "env": subprocess_env()}
    for free in (None, 0, forker.AHEAD_FREE_MB - 1):
        monkeypatch.setattr(worker, "available_mb", lambda free=free: free)
        assert forker.ahead(**how) is False and not forker._NOW
    monkeypatch.setattr(worker, "available_mb", lambda: forker.AHEAD_FREE_MB)
    with forker._LOCK:
        assert forker.ahead(**how) is False and not forker._NOW
    assert forker.ahead(**how) is True and forker.ahead(**how) is False
    pid = forker._NOW["proc"].pid
    assert _spawn(_argv("status", "nope", "--runs-root", str(tmp_path)), tmp_path / "out").wait(30) == 2
    assert forker._NOW["proc"].pid == pid and _own_mb(pid) < MOST_AHEAD_MB


# The window hears when what runs need is loaded, and knows whether a run is at work.
def test_it_says_that_all_is_loaded(tmp_path):
    assert forker.ahead(cwd=str(Path.cwd()), env=subprocess_env()) is True
    begun = time.monotonic()
    forker.loaded(60)
    assert time.monotonic() - begun < 50 and _own_mb(forker._NOW["proc"].pid) > 20
    again = time.monotonic()
    forker.loaded(60)
    assert time.monotonic() - again < 1 and not forker.at_work()
    p, w = _held(tmp_path)
    assert forker.at_work()
    os.close(w)
    p.kill()
    p.wait(10)
    assert not forker.at_work()
    forker._drop()
    forker.loaded(60)
    assert time.monotonic() - again < 30


def test_started_ahead_it_ends_when_no_run_comes():
    ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    with ours, theirs:
        code = ("import socket, sys; from harness.host import forker; forker.IDLE_SECONDS = 0.2;"
                "sys.exit(0 if forker._serve(socket.socket(fileno=int(sys.argv[1]))) is None else 3)")
        assert subprocess.run([sys.executable, "-c", code, str(theirs.fileno())], pass_fds=(theirs.fileno(),),
                              cwd=ROOT, timeout=60, check=False).returncode == 0


# The page's word that a run may start soon starts it with what the run itself will have, one that goes on too; a run
# told to use custom entries has a process of its own only where there are some.
def test_the_page_says_a_run_may_start_soon(monkeypatch):
    from harness.custom_entries import registry

    asked, checked = [], []
    monkeypatch.setattr(forker, "ahead", lambda **how: asked.append(how))
    monkeypatch.setattr(check_ahead, "begin", lambda: checked.append(len(asked)))
    monkeypatch.setattr(registry, "on", lambda: False)
    monkeypatch.setattr(registry, "entries", lambda **_how: {})
    assert host_runs.ahead(SimpleNamespace()) == (200, {"ok": True})
    assert asked == [host_runs._where("start")] == [host_runs._where("resume")]
    assert registry.GOING not in asked[0]["env"]
    monkeypatch.setattr(registry, "entries", lambda **_how: {"custom-x": object()})
    assert host_runs._where("start") == asked[0] and host_runs._where("resume")["env"][registry.GOING] == "1"
    # (Where runs are started some other way there is nothing to load.)
    assert host_runs.ahead(SimpleNamespace(host_spawn=lambda *a, **k: None))[0] == 200 and len(asked) == 1
    assert checked == [1]


# The window closes: the process goes at once, but for a run that is still going.
def test_it_goes_with_its_window(tmp_path):
    forker.ahead(cwd=str(Path.cwd()), env=subprocess_env())
    proc = forker._NOW["proc"]
    forker.let_go()
    assert proc.wait(5) == -15 and not forker._NOW
    p, w = _held(tmp_path)
    proc = forker._NOW["proc"]
    forker.let_go()
    forker.let_go()
    time.sleep(0.3)
    assert p.poll() is None and proc.poll() is None
    os.write(w, b"[]")
    os.close(w)
    assert p.wait(30) == 2 and proc.wait(30) == 0


# A program a run starts is not told to do without plugins of its own.
def test_plugins_are_looked_for_again_once_a_run_is_loaded(monkeypatch):
    monkeypatch.delenv("PYDANTIC_DISABLE_PLUGINS", raising=False)
    with forker._no_plugins():
        assert os.environ["PYDANTIC_DISABLE_PLUGINS"] == "__all__"
    assert "PYDANTIC_DISABLE_PLUGINS" not in os.environ
    monkeypatch.setenv("PYDANTIC_DISABLE_PLUGINS", "one")
    with forker._no_plugins():
        assert os.environ["PYDANTIC_DISABLE_PLUGINS"] == "one"
