# tests/journeys/test_child_reaping.py
# Purpose: Checks that children the UI starts (runs and publishers) are reaped by
#   harness.runtime.child_reaper when they exit, not when a page polls them.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The tests start real children through the UI's own spawn (the scripted UI of
# tests/support/standin.py, which the demo also uses) and inspect them only
# through /proc, which reaps nothing. Covered: a run that finishes, fails or
# crashes; a stopped run; several at once with some still working; and whole
# journeys (a run, then publishing it) one after another. None may leave a
# zombie or an open descriptor, and a child still working is left untouched.

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SETTLE = 15.0          # seconds a child that ended may take to be reaped


# Reads /proc/<pid>/stat without reaping anything.
# Returns: (state letter, parent pid), or None once the process is gone.
def _stat(pid: int) -> tuple[str, int] | None:
    try:
        text = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    fields = text.rsplit(")", 1)[1].split()
    return fields[0], int(fields[1])


# Returns: True while pid is still a child of this process (running or a zombie), that
#   is, not yet reaped.
def _ours(pid: int) -> bool:
    st = _stat(pid)
    return st is not None and st[1] == os.getpid()


# Returns: True when pid is a zombie child of this process.
def _zombie(pid: int) -> bool:
    st = _stat(pid)
    return st is not None and st[1] == os.getpid() and st[0] == "Z"


# Returns: True when this process holds a descriptor for path (the child's stderr file).
# The UI gives children a file for stderr, not a pipe: a pipe the UI read broke the run
# once the UI was gone.
def _held(path) -> bool:
    for fd in os.listdir("/proc/self/fd"):
        try:
            if os.readlink(f"/proc/self/fd/{fd}") == str(path):
                return True
        except OSError:
            continue
    return False


# Waits up to timeout seconds until no pid in pids is still our child and no path in
# inodes is held open.
# Returns: True when that state is reached, False on timeout.
def _settled(pids, inodes=(), timeout: float = SETTLE) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not any(_ours(p) for p in pids) and not any(_held(i) for i in inodes):
            return True
        time.sleep(0.1)
    return False


# Starts a Python child the way the UI starts a run (state.spawn_run) and registers it
# in state.started under run_id.
# Returns: (the Popen object, the path of its stderr file).
def _start(state, run_id: str, code: str, *args: str):
    from harness.ui.server import StartedRun

    proc, tail = state.spawn_run([sys.executable, "-c", code, *args])
    assert proc.stderr is None and not _held(tail.path)
    with state._lock:
        state.started[run_id] = StartedRun(run_id=run_id, process=proc, stderr=tail)
    return proc, tail.path


QUICK = "import time; time.sleep(0.5)"
FAILS = "import sys, time; time.sleep(0.5); sys.stderr.write('worker failed: boom\\n'); sys.exit(3)"
CRASHES = "import os, signal, time; time.sleep(0.5); os.kill(os.getpid(), signal.SIGSEGV)"
HOLDS = ("import os, sys, time\n"
         "while not os.path.exists(sys.argv[1]):\n"
         "    time.sleep(0.05)\n")


# Children that finish, fail or crash are reaped with no poll() call and their exit
# codes and stderr stay readable, while three still-working children are untouched until
# released.
def test_ended_children_are_reaped_while_others_keep_working(journey, tmp_path):
    state = journey["state"]
    release = tmp_path / "release"
    ended = {name: _start(state, f"run-reaping-{name}", code)
             for name, code in (("done", QUICK), ("failed", FAILS), ("crashed", CRASHES))}
    working = [_start(state, f"run-reaping-hold-{i}", HOLDS, str(release)) for i in range(3)]

    # Nothing here polls them: the reaper alone. The ended ones are gone and
    # nothing of theirs held open; the working ones still run, untouched.
    assert _settled([p.pid for p, _ in ended.values()], [i for _, i in ended.values()]), \
        {n: _stat(p.pid) for n, (p, _) in ended.items()}
    for proc, inode in working:
        assert _stat(proc.pid) is not None and _stat(proc.pid)[0] != "Z", _stat(proc.pid)
        assert not _held(inode)
    # What each ended with is still known to the page.
    codes = {n: state.process_state(f"run-reaping-{n}") for n in ended}
    assert {n: c["exit_code"] for n, c in codes.items()} == {"done": 0, "failed": 3, "crashed": -11}
    assert "worker failed: boom" in codes["failed"]["stderr"]
    assert all(state.process_state(f"run-reaping-hold-{i}")["exited"] is False for i in range(3))

    release.write_text("go")
    assert _settled([p.pid for p, _ in working], [i for _, i in working]), \
        [_stat(p.pid) for p, _ in working]
    assert all(state.process_state(f"run-reaping-hold-{i}")["exit_code"] == 0 for i in range(3))


# stop_run() ends one run, which is reaped with exit code -15, while the run beside it
# keeps working.
def test_a_stopped_run_is_reaped_and_the_one_beside_it_keeps_working(journey, tmp_path):
    state = journey["state"]
    release = tmp_path / "release"
    stopped, stopped_pipe = _start(state, "run-reaping-stop", HOLDS, str(release))
    other, other_pipe = _start(state, "run-reaping-other", HOLDS, str(release))
    time.sleep(0.5)
    assert state.stop_run("run-reaping-stop")["stopped"] is True
    assert _settled([stopped.pid], [stopped_pipe]), _stat(stopped.pid)
    assert state.process_state("run-reaping-stop")["exit_code"] == -15
    assert _stat(other.pid) is not None and _stat(other.pid)[0] != "Z"
    assert not _held(other_pipe)
    release.write_text("go")
    assert _settled([other.pid], [other_pipe]), _stat(other.pid)


# Function-scoped fixture: the scripts/demo_walkthrough.py module.
# Side effects: Adds scripts/ to sys.path.
@pytest.fixture
def demo():
    sys.path.insert(0, str(ROOT / "scripts"))
    import demo_walkthrough

    return demo_walkthrough


# The demo's own lane twice (a conversation, its run to the end, then publishing to the
# stand-in GitHub) leaves no run or publisher child unreaped, with nothing here waiting
# for them.
def test_journeys_one_after_another_leave_no_child_behind(journey, demo):
    from harness.github import auth
    from harness.ui import reader
    from tests.support import standin

    state = journey["state"]
    auth.save_token(standin.TOKEN)
    assert state.github_select(standin.FULL)["ok"]
    for n in range(2):
        conv = demo._conversation(state, f"Count a partial last page, journey {n}", f"req-reaping-j{n}")
        run_id = demo._run(state, conv, f"req-reaping-j{n}", builders=1)
        run = state.started[run_id].process
        from tests.support.github_world import authorize_draft_pr

        assert authorize_draft_pr(state, run_id, standin.FULL).get("started")
        publisher = state.publishing[run_id]
        demo._wait(lambda d=state.runs_root / run_id: reader.publication_of(d).get("state")
                   == "published", "the publication", timeout=300)
        assert _settled([run.pid, publisher.pid], timeout=60), (_stat(run.pid), _stat(publisher.pid))
        assert run.stderr is None
    assert not [r.process.pid for r in state.started.values() if _zombie(r.process.pid)]
