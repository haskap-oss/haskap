# tests/security/test_check_leftovers.py
# Purpose: Checks that untrusted.run ends what a run of the candidate's code
#   leaves running, including processes in sessions of their own.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A process the suite starts in a session of its own (a server launched with
# setsid, a daemon) is not in the command's process group. If it survived the
# check it would hold its port, write into a tree about to be deleted, and,
# when it keeps the output pipe open, keep the call waiting until its timeout.
# The tests use real processes.

from __future__ import annotations

import os
import signal
import subprocess
import time

import pytest

from harness.runtime import confine, untrusted

pytestmark = pytest.mark.skipif(confine.abi() < 1, reason="no Landlock here")

DAEMON = ("setsid sh -c 'echo $$ > daemon.pid; exec sleep 600' & "
          "while [ ! -s daemon.pid ]; do sleep 0.05; done; echo started")


# Returns True when the pid exists and is not a zombie.
def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # A zombie is gone for every purpose here.
    with open(f"/proc/{pid}/stat", encoding="utf-8") as f:
        return f.read().split(") ", 1)[1][0] != "Z"


# Returns the daemon's pid that the DAEMON script wrote to daemon.pid.
def _pid(tmp_path) -> int:
    return int((tmp_path / "daemon.pid").read_text(encoding="utf-8").strip())


# A setsid daemon left by a command that exits 0 is ended within 5 s, and the
# call returns in under 30 s although the daemon held the output pipe.
def test_a_process_in_its_own_session_does_not_outlive_the_check(tmp_path):
    began = time.monotonic()
    done = untrusted.run(DAEMON, kind=untrusted.TESTS, cwd=tmp_path, timeout=60)
    took = time.monotonic() - began
    assert done.returncode == 0 and "started" in done.stdout
    # The daemon holds the output pipe: the call must not wait for the timeout.
    assert took < 30, f"the check took {took:.1f}s: a leftover held its output open"
    pid = _pid(tmp_path)
    deadline = time.monotonic() + 5
    while _alive(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not _alive(pid), "the setsid'd process outlived the check"


# On a 3 s timeout the call raises TimeoutExpired with the output printed so
# far, returns within 30 s, and the setsid daemon is ended.
def test_a_timeout_stops_the_leftovers_and_keeps_what_was_printed(tmp_path):
    began = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired) as caught:
        untrusted.run(DAEMON + "; echo still-going; sleep 600", kind=untrusted.TESTS,
                      cwd=tmp_path, timeout=3)
    assert time.monotonic() - began < 30
    assert "still-going" in (caught.value.stdout or "")
    pid = _pid(tmp_path)
    time.sleep(0.2)
    assert not _alive(pid)


# A stop or a cancelled stage (SIGALRM raising an exception in the caller)
# arrives while the check runs: the exception propagates and the setsid daemon
# is ended.
def test_an_interrupted_caller_leaves_nothing_running(tmp_path):
    # The exception the alarm handler raises.
    class Stopped(Exception):
        pass

    # SIGALRM handler: raises Stopped.
    def stop(*_a):
        raise Stopped

    previous = signal.signal(signal.SIGALRM, stop)
    signal.setitimer(signal.ITIMER_REAL, 2.0)
    try:
        with pytest.raises(Stopped):
            untrusted.run(DAEMON + "; sleep 600", kind=untrusted.TESTS, cwd=tmp_path, timeout=120)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
    pid = _pid(tmp_path)
    time.sleep(0.2)
    assert not _alive(pid)
