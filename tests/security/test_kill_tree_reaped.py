# tests/security/test_kill_tree_reaped.py
# Purpose: Checks that switchgate.kill_tree never signals a pid its process no
#   longer holds, and still ends a live process tree.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Once a process was reaped (the UI's child reaper does that promptly) its pid
# may be another process's, so only its own process group is ended.

from __future__ import annotations

import os
import subprocess
import sys
import time

from harness.runtime import switchgate


# A reaped process whose pid now appears to own a child: kill_tree returns no
# pids and calls os.kill on nothing (os.kill and os.killpg are stubbed).
def test_a_reaped_process_s_pid_and_its_tree_are_left_alone(monkeypatch):
    proc = subprocess.Popen([sys.executable, "-c", "pass"], start_new_session=True)
    proc.wait(timeout=30)
    # As if the pid now belonged to another process, with a child of its own.
    stranger_child = proc.pid + 1
    monkeypatch.setattr(switchgate, "_children", lambda: {proc.pid: [stranger_child]})
    killed: list[int] = []
    monkeypatch.setattr(os, "kill", lambda pid, sig: killed.append(pid))
    monkeypatch.setattr(os, "killpg", lambda pgid, sig: None, raising=False)   # none on Windows
    assert switchgate.kill_tree(proc, wait=0.1) == []
    assert killed == []


# A live process with a sleeping child: kill_tree ends both, reports both pids,
# and the parent is reaped.
def test_a_running_process_and_its_children_are_still_ended():
    script = ("import subprocess, sys, time\n"
              "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
              "time.sleep(60)")
    proc = subprocess.Popen([sys.executable, "-c", script], start_new_session=True)
    try:
        deadline = time.monotonic() + 10
        while not switchgate._children().get(proc.pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        child = switchgate._children()[proc.pid][0]
        pids = switchgate.kill_tree(proc, wait=5.0)
        assert proc.pid in pids and child in pids
        assert proc.returncode is not None
        assert switchgate._gone(child)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
