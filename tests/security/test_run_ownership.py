# tests/security/test_run_ownership.py
# Purpose: Checks that a process tree is gathered from durable evidence only
#   (harness.runtime.run_control.Tree): a member in a session another process made proves
#   nothing about that session, and a seed entry counts only with its own start time.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import subprocess
import sys

import pytest

from harness.runtime import run_control


# Returns: True when pid runs (not ended, not a zombie).
def _runs(pid: int) -> bool:
    st = run_control.proc_stat(pid)
    return st is not None and st["state"] not in ("Z", "X")


# Fixture: identities this test started; each still running is SIGKILLed afterwards (each
# verified by pid and start time first).
@pytest.fixture
def mine():
    idents: list = []
    yield idents
    for ident in idents:
        if ident is not None:
            run_control.send(run_control.Identity(ident.pid, ident.start, ident.boot), 9)


# Tree: a member of the run in a session another process made (the root not recorded as the
# leader of its own session) proves nothing about that session; a seed entry counts only with
# its own start time.
def test_a_session_is_gathered_only_when_the_root_led_its_own(mine):
    # (On Windows a virtual environment's python.exe starts the real interpreter as its child:
    # the kid is started as the interpreter itself, so it has no child of its own.)
    python = "sys._base_executable" if sys.platform == "win32" else "sys.executable"
    code = ("import subprocess, sys, time\n"
            f"k = subprocess.Popen([{python}, '-c', 'import time; time.sleep(300)'])\n"
            "print(k.pid, flush=True)\ntime.sleep(300)\n")
    leader = subprocess.Popen([sys.executable, "-c", code], start_new_session=True,
                              stdout=subprocess.PIPE, text=True)
    kid = int(leader.stdout.readline())
    mine += [run_control.identify(leader.pid), run_control.identify(kid)]
    start = run_control.proc_stat(leader.pid)["start"]
    root = run_control.Identity(2 ** 22 - 7, str(int(start) - 1), run_control.boot_id(), "")
    kid_start = run_control.proc_stat(kid)["start"]
    tree = run_control.Tree(root, {kid: kid_start})
    tree.gather()
    assert tree.members == {kid: kid_start}, "another session's leader was gathered"
    wrong = run_control.Tree(root, {kid: str(int(kid_start) + 1)}, leader=True)
    wrong.gather()
    assert wrong.members == {}
    assert _runs(leader.pid) and _runs(kid)
    leader.kill()
    leader.wait()


