# tests/execution/test_terminal_stop.py
# Purpose: A stop ends an agent's terminal command and everything it started, at once, and the
#   terminal call the conversation waited on returns.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Real: the confined terminal (harness.agents.confined_terminal: confine.py, its connection
# supervisor, the shell), the SDK's command loop, the process trees, the signals. No model and
# no run sandbox: the end-to-end case (Stop in Chrome on a run) is
# tests/journeys/test_cancel_restart_journey.py.

from __future__ import annotations

import base64
import contextlib
import contextvars
import os
import signal
import sys
import threading
import time
from pathlib import Path

import pytest

from harness.agents import confined_terminal as ct
from harness.agents.confined_tools import CONFINED_SHELL
from harness.runtime import confine, run_control
from tests.support import procs

pytestmark = pytest.mark.skipif(confine.abi() < 6, reason="Landlock ABI below 6 here")

# The command's program: "parent" starts "child" and waits in the foreground; "child"
# double-forks a "grandchild" that calls setsid (in no session of the terminal's) and ignores
# SIGTERM. Each carries the test's mark and its tag on its command line.
TREE = """
import os, signal, subprocess, sys, time
boot = sys.orig_argv[sys.orig_argv.index("-c") + 1]
mark, tag = sys.argv[1], sys.argv[2]
me = lambda t: [sys.executable, "-c", boot, mark, t]
if tag == "parent":
    subprocess.Popen(me("child"))
    time.sleep(900)
elif tag == "child":
    if os.fork() == 0:
        os.setsid()
        if os.fork() == 0:
            os.execv(sys.executable, me("grandchild"))
        os._exit(0)
    os.wait()
    time.sleep(900)
else:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    time.sleep(900)
"""


# Returns: {tag: (pid, start time)} of the live processes carrying mark.
def _marked(mark: str) -> dict[str, tuple[int, str]]:
    out = {}
    for pid, argv in procs.commands().items():
        if mark in argv and argv.index(mark) + 1 < len(argv):
            st = run_control.proc_stat(pid) or {}
            if st.get("state") not in (None, "Z", "X"):
                out[argv[argv.index(mark) + 1]] = (pid, str(st.get("start")))
    return out


# Returns: the tags of found whose process still runs as itself.
def _left(found: dict) -> list[str]:
    return [t for t, (pid, start) in found.items()
            if str((run_control.proc_stat(pid) or {}).get("start")) == start
            and (run_control.proc_stat(pid) or {}).get("state") not in ("Z", "X")]


# A confined terminal running TREE in the foreground with a ten-minute limit (as an agent sets
# one for a long suite), the call made in a thread as the SDK makes it.
# Yields: (executor, the call's thread, {tag: (pid, start)} once all three run).
@contextlib.contextmanager
def _running_tree(tmp_path: Path, mark: str):
    from openhands.tools.terminal.definition import TerminalAction

    env = {"PATH": os.environ["PATH"], "TERM": "xterm", "HOME": str(tmp_path),
           confine.ENV_NET: "none", confine.ENV_WRITE: str(tmp_path),
           "HASKAP_CONFINE_PYTHON": sys.executable, "HASKAP_CONFINE_PY": str(confine.CONFINE_PY),
           "HASKAP_CONFINE_SHELL": "/bin/bash"}
    ex = ct.ConfinedTerminalExecutor(str(tmp_path), shell_path=str(CONFINED_SHELL), env=env)
    b64 = base64.b64encode(TREE.encode()).decode()
    action = TerminalAction(command=f"python3 -c \"import base64; exec(base64.b64decode('{b64}'))"
                                    f"\" {mark} parent", timeout=600)
    from harness.runtime import terminal_net

    # Made in its call's scope (as sdk_stages makes every call), on a thread given a copy of
    # it, as the SDK runs a tool call.
    scope = terminal_net.recording(tmp_path / "call-run", "builder")
    scope.__enter__()
    ctx = contextvars.copy_context()
    call = threading.Thread(target=lambda: ctx.run(ex, action), daemon=True)
    found: dict = {}
    try:
        call.start()
        deadline = time.monotonic() + 60
        while len(found := _marked(mark)) < 3:
            assert time.monotonic() < deadline, f"the tree never came up: {found}"
            time.sleep(0.05)
        yield ex, call, found
    finally:
        with contextlib.suppress(Exception):
            ex.close()
        scope.__exit__(None, None, None)
        for pid, start in _marked(mark).values():
            with contextlib.suppress(OSError):
                if str((run_control.proc_stat(pid) or {}).get("start")) == start:
                    os.kill(pid, signal.SIGKILL)


# Waits up to `within` seconds for the call to return and every process of found to end.
# Returns: (the call still running, the tags left).
def _ends(call: threading.Thread, found: dict, within: float) -> tuple[bool, list[str]]:
    end = time.monotonic() + within
    while time.monotonic() < end and (call.is_alive() or _left(found)):
        time.sleep(0.05)
    return call.is_alive(), _left(found)


# The SDK interrupts the tool when the conversation's task is cancelled (a stop): the command's
# whole tree ends, the setsid grandchild that ignores SIGTERM included, and the call the
# conversation waited on returns within seconds instead of at its ten-minute limit.
def test_an_interrupt_ends_the_commands_whole_tree_and_its_call(tmp_path):
    mark = f"term-stop-i-{os.getpid()}-{time.time_ns()}"
    with _running_tree(tmp_path, mark) as (ex, call, found):
        ex.interrupt()
        running, left = _ends(call, found, 10)
        assert not left, f"left running after the interrupt: {left}"
        assert not running, "the terminal call still waits on its command"


# Closing the terminal while its command runs (a role ending) ends the whole tree too: the
# grandchild in a session of its own is not left to the closing of the terminal's group.
def test_closing_a_terminal_whose_command_runs_ends_everything_it_started(tmp_path):
    mark = f"term-stop-c-{os.getpid()}-{time.time_ns()}"
    with _running_tree(tmp_path, mark) as (ex, call, found):
        ex.close()
        running, left = _ends(call, found, 10)
        assert not left, f"left running after close: {left}"
        assert not running, "the terminal call still waits on its command"
