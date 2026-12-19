# tests/subscriptions/test_codex_close.py
# Purpose: Checks that closing the Codex runtime (AppServer.close) returns only once its whole
#   process tree has ended, also when the runtime does not end on its input closing.
# Used by: pytest (scripts/run_tests.py collects it).
# The runtime's process stands in for the sandbox: it ignores its input and has a child in a
# session of its own, as bwrap's pid 1 is (``--new-session``), so killing the process group alone
# would leave that child running after close returned.

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from harness.subscription.codex_runtime import AppServer

# Starts a child in a new session that waits forever, prints its pid, then waits forever itself,
# never reading its input.
TREE = """import os, signal, sys, time
pid = os.fork()
if pid == 0:
    os.setsid()
    while True:
        time.sleep(60)
print(pid, flush=True)
while True:
    time.sleep(60)
"""
# Windows' form (no fork, no sessions): the child in a process group of its own.
TREE_WINDOWS = """import subprocess, sys, time
c = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"], creationflags=0x200)
print(c.pid, flush=True)
while True:
    time.sleep(60)
"""


# Whether `pid` still runs (exists and is not a zombie).
def _running(pid: int) -> bool:
    if sys.platform == "win32":
        from harness.runtime import windows_process

        got = windows_process.stat(pid)
        return got is not None and got["state"] != "Z"
    try:
        return Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rsplit(")", 1)[1].split()[0] not in "ZX"
    except OSError:
        return False


# Checks that close kills a runtime that outlives its closed input, with the child in its own
# session, and that none of the tree runs the moment close returns.
def test_close_returns_once_the_whole_tree_has_ended(tmp_path):
    tree = TREE_WINDOWS if sys.platform == "win32" else TREE
    p = subprocess.Popen([sys.executable, "-c", tree], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, text=True, start_new_session=True)
    child = int(p.stdout.readline())
    rt = AppServer(token="t", base_url="http://127.0.0.1:9", home=tmp_path, workdir=tmp_path)
    rt.proc = p
    try:
        assert _running(p.pid) and _running(child)
        rt.close()
        assert p.returncode is not None
        assert not _running(child), f"the runtime's child {child} still runs after close"
    finally:
        for pid in (p.pid, child):
            if _running(pid):
                subprocess.run(["taskkill", "/F", "/PID", str(pid)] if sys.platform == "win32"
                               else ["kill", "-9", str(pid)], check=False, capture_output=True)
        p.stdout.close()
