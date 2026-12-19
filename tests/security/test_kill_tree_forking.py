# tests/security/test_kill_tree_forking.py
# Purpose: Checks that switchgate.kill_tree leaves nothing of a process tree running when the process starts new children while it is being killed (a turn starting its sandbox as the UI closes).
# Used by: pytest (scripts/run_tests.py collects it).
#
# The parent starts children in their own sessions (as bubblewrap is started) as fast as it can.
# A child started between a scan of the tree and the parent's death would be orphaned and live
# on; kill_tree stops the tree before it scans it, so none is. Every process here carries a mark
# of this test's own in its environment, and only processes with that mark are ever signalled.

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

from harness.runtime import switchgate

SIGKILL = getattr(signal, "SIGKILL", signal.SIGTERM)   # Windows has none: its SIGTERM ends a process at once

# The parent: starts sleeping children in new sessions, one after another, until killed. Each
# child carries the mark in its command line too (Windows lets no process read another's
# environment).
FORKER = ("import os, subprocess, sys\n"
          "while True:\n"
          "    subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)',\n"
          "                      os.environ['W4_KILL_TREE_MARK']], start_new_session=True)\n")


# Returns: the running processes whose environment holds mark (not zombies); on Windows those
#   whose command line holds it.
def _marked(mark: str) -> list[int]:
    if sys.platform == "win32":
        from harness.runtime import windows_process
        return [p for p in windows_process.pids()
                if mark in windows_process.cmdline(p) and not switchgate._gone(p)]
    want, out = f"W4_KILL_TREE_MARK={mark}".encode(), []
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            env = Path(f"/proc/{name}/environ").read_bytes().split(b"\0")
        except OSError:
            continue
        if want in env and not switchgate._gone(int(name)):
            out.append(int(name))
    return out


# Returns: how many processes descend from pid (on Windows the parent may be a virtual
#   environment's launcher, whose one child is the interpreter that starts the rest).
def _tree_size(pid: int) -> int:
    kids, todo, seen = switchgate._children(), [pid], set()
    while todo:
        for k in kids.get(todo.pop(), []):
            if k not in seen:
                seen.add(k)
                todo.append(k)
    return len(seen)


# Kills what still carries mark, each only while it is still the process the scan saw.
def _clean(mark: str) -> None:
    for pid in _marked(mark):
        switchgate._kill_same(pid, switchgate._start_time(pid))


# A parent starting children as fast as it can, killed while it does so: every child it started
# is ended with it, none is left running in its own session.
def test_children_started_while_the_tree_is_killed_end_with_it():
    mark = uuid.uuid4().hex
    env = {**os.environ, "W4_KILL_TREE_MARK": mark}
    proc = subprocess.Popen([sys.executable, "-c", FORKER], env=env, start_new_session=True)
    try:
        deadline = time.monotonic() + 30
        while _tree_size(proc.pid) < 5 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert _tree_size(proc.pid) > 1, "the parent started no child"
        switchgate.kill_tree(proc, wait=5.0)
        assert proc.returncode is not None
        time.sleep(0.3)
        left = _marked(mark)
        assert left == [], f"{len(left)} children outlived the tree"
    finally:
        if proc.poll() is None:
            proc.send_signal(SIGKILL)
            proc.wait()
        _clean(mark)
