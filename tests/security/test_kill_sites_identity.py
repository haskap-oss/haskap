# tests/security/test_kill_sites_identity.py
# Purpose: Checks that the places that end a process tree (switchgate.kill_tree,
#   untrusted._stop, install.stop, run_control.Tree's session rule) never signal a process
#   that took the pid or the process group or session number of the one they end.
# Used by: pytest (scripts/run_tests.py collects it).
# Every process signalled here is one this test started. The kernel gives out pids on its
# own, so a reused pid is shown by a Popen-like object naming another process of the test's
# (one that is not this process's child, or with an earlier start time).

from __future__ import annotations

import os
import secrets
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness import install
from harness.runtime import run_control, switchgate, untrusted

SIGKILL = getattr(signal, "SIGKILL", signal.SIGTERM)   # Windows has none: its SIGTERM ends a process at once

# Prints the pid of a child it starts in its own process group (a sleeping one), then sleeps.
GROUP = ("import subprocess, sys, time\n"
         "k = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
         "print(k.pid, flush=True)\n"
         "time.sleep(120)\n")
# Starts GROUP in a session of its own, prints its pid and ends: GROUP is left to another
# parent, so it is not this test's child.
ORPHAN = ("import subprocess, sys\n"
          "g = subprocess.Popen([sys.executable, '-c', sys.argv[1]], start_new_session=True)\n"
          "print(g.pid, flush=True)\n")
# In its own session: starts a sleeping child in that session, prints the child's pid, ends.
DAEMON = ("import subprocess, sys\n"
          "k = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
          "print(k.pid, flush=True)\n")


# Returns: True when pid runs (not ended, not a zombie).
def _runs(pid: int) -> bool:
    st = run_control.proc_stat(pid)
    return st is not None and st["state"] not in ("Z", "X")


# Fixture: a list of identities the test started; each still running is SIGKILLed after it.
@pytest.fixture
def mine():
    idents: list = []
    yield idents
    for ident in idents:
        if ident is not None:
            run_control.send(ident, SIGKILL)


# Starts a group leader with a child in its group, both no child of this process.
# Returns: (leader pid, child pid), their identities kept in mine.
def _stranger(mine) -> tuple[int, int]:
    p = subprocess.Popen([sys.executable, "-c", ORPHAN, GROUP], stdout=subprocess.PIPE, text=True)
    leader = int(p.stdout.readline())
    kid = int(p.stdout.readline())
    p.wait(timeout=30)
    p.stdout.close()
    mine += [run_control.identify(leader), run_control.identify(kid)]
    assert run_control.proc_stat(leader)["ppid"] != os.getpid()
    return leader, kid


# A Popen-like object for pid: returncode as given, wait returning at once.
def _popen(pid: int, returncode) -> SimpleNamespace:
    return SimpleNamespace(pid=pid, returncode=returncode, wait=lambda timeout=None: 0)


# kill_tree on a proc whose pid (and group number) another process holds now: reaped (its
# returncode set), or reaped by someone else a moment ago (returncode not set yet). Neither
# that process nor its group is signalled.
def test_kill_tree_leaves_a_reused_pid_and_group_alone(mine):
    leader, kid = _stranger(mine)
    assert switchgate.kill_tree(_popen(leader, 0), wait=0.1) == []
    assert switchgate.kill_tree(_popen(leader, None), wait=0.1) == []
    time.sleep(0.3)
    assert _runs(leader) and _runs(kid), "another process group was signalled"


# kill_tree still ends a live runtime and its group, a child that left its group too.
def test_kill_tree_still_ends_its_own_tree():
    code = ("import os, subprocess, sys, time\n"
            "a = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
            "b = subprocess.Popen([sys.executable, '-c', 'import os, time; os.setsid(); "
            "time.sleep(120)'])\n"
            "print(a.pid, b.pid, flush=True)\n"
            "time.sleep(120)\n")
    proc = subprocess.Popen([sys.executable, "-c", code], start_new_session=True,
                            stdout=subprocess.PIPE, text=True)
    kids = [int(x) for x in proc.stdout.readline().split()]
    time.sleep(0.2)
    pids = switchgate.kill_tree(proc, wait=5.0)
    proc.stdout.close()
    assert proc.pid in pids and proc.returncode is not None
    assert not any(_runs(k) for k in kids)


# untrusted._stop on a reaped check whose group number another group holds now: without a
# pin nothing is signalled.
def test_untrusted_stop_signals_its_own_group_only(mine):
    leader, kid = _stranger(mine)
    untrusted._stop(_popen(leader, 0), "t" * 24)
    time.sleep(0.3)
    assert _runs(leader) and _runs(kid), "another process group was signalled"


# untrusted._stop with the pin taken at a check's start: the group it left behind is ended after
# it was reaped, and another group is not.
@pytest.mark.skipif(sys.platform == "win32",
                    reason="a reaped check's group is reached through the pidfd taken at its start "
                           "(Linux, macOS); Windows has no groups: a check's jail job ends what it "
                           "started when it ends (JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE, "
                           "tests/platform/windows/test_windows_sandbox.py)")
def test_untrusted_stop_ends_the_group_a_reaped_check_left(mine):
    leader, kid = _stranger(mine)
    code = ("import signal, subprocess, sys\n"
            "k = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
            "print(k.pid, flush=True)\n")
    check = subprocess.Popen([sys.executable, "-c", code], start_new_session=True,
                             stdout=subprocess.PIPE, text=True)
    pin, _ = run_control.pin_child(check)
    left = int(check.stdout.readline())
    mine.append(run_control.identify(left))
    check.wait(timeout=30)
    check.stdout.close()
    try:
        untrusted._stop(check, "t" * 24, pin)
    finally:
        os.close(pin)
    deadline = time.monotonic() + 5
    while _runs(left) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not _runs(left), "the check's leftover outlived it"
    assert _runs(leader) and _runs(kid)


# install.stop: the UI found on the port ended and its pid is another process's by the time
# it is signalled: that process is left alone. The UI itself is still sent SIGTERM.
def test_install_stop_signals_only_the_checked_ui(mine, monkeypatch):
    leader, _ = _stranger(mine)
    monkeypatch.setattr(install, "running", lambda port: {"pid": leader, "port": port})
    monkeypatch.setattr(install, "is_haskap_ui", lambda pid, port, root=None: False)
    monkeypatch.setattr(install, "listener", lambda port: None)
    install.stop(1, wait=0.2)
    time.sleep(0.3)
    assert _runs(leader), "a process that is not the UI was signalled"

    ui = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    try:
        monkeypatch.setattr(install, "running", lambda port: {"pid": ui.pid, "port": port})
        monkeypatch.setattr(install, "is_haskap_ui", lambda pid, port, root=None: pid == ui.pid)
        monkeypatch.setattr(install, "_holds_port", lambda pid, port: pid == ui.pid)
        install.stop(1, wait=0.2)
        # (Windows ends a process for any signal, with exit code 128 + the signal, as a shell
        # reports a signalled process: harness.platform.windows.windows_process.)
        assert ui.wait(timeout=10) == (128 + signal.SIGTERM if sys.platform == "win32"
                                       else -signal.SIGTERM)
    finally:
        if ui.poll() is None:
            ui.kill()
            ui.wait()


# Tree: a root that ended long ago whose pid a daemon's session leader took and left (its
# session member runs on, no process at that pid). The member is not gathered nor killed.
@pytest.mark.skipif(sys.platform == "win32",
                    reason="Windows has no sessions: there a run's tree is found by descent and "
                           "creation time alone (tests/platform/windows/test_windows_process.py)")
def test_a_session_number_another_session_took_is_not_the_runs(mine):
    x = subprocess.Popen([sys.executable, "-c", DAEMON], start_new_session=True,
                         stdout=subprocess.PIPE, text=True)
    start = run_control.proc_stat(x.pid)["start"]
    member = int(x.stdout.readline())
    mine.append(run_control.identify(member))
    x.wait(timeout=30)
    x.stdout.close()
    assert run_control.proc_stat(member)["session"] == x.pid
    assert run_control.proc_stat(x.pid) is None
    # The run that had this pid before: an earlier start time.
    root = run_control.Identity(x.pid, str(int(start) - 5), run_control.boot_id(), "")
    run_control.end_tree(root, deadline=0, term=False)
    time.sleep(0.3)
    assert _runs(member), "another session's process was killed"


# Tree: a run's root ended (killed, reaped) leaving its session: one process carrying its
# token and one without it. A Tree started afresh (a UI taking over) ends both: the token
# carrier shows the session number is still the run's.
@pytest.mark.skipif(sys.platform == "win32",
                    reason="Windows has no sessions, and a run's token is a receipt its process "
                           "writes there (run_control._native_receipt), not read from its "
                           "environment as /proc/<pid>/environ gives it on Linux")
def test_a_crashed_runs_session_is_still_ended(mine):
    token = secrets.token_hex(16)
    code = ("import os, subprocess, sys\n"
            "env = {k: v for k, v in os.environ.items() if k != sys.argv[1]}\n"
            "a = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
            "b = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'], env=env)\n"
            "print(a.pid, b.pid, flush=True)\n"
            "import time; time.sleep(120)\n")
    root = subprocess.Popen([sys.executable, "-c", code, run_control.TOKEN_ENV],
                            start_new_session=True, stdout=subprocess.PIPE, text=True,
                            env={**os.environ, run_control.TOKEN_ENV: token})
    kids = [int(x) for x in root.stdout.readline().split()]
    ident = run_control.identify(root.pid, token)
    mine += [run_control.identify(k) for k in kids]
    assert ident is not None and not run_control.carries(kids[1], token)
    root.kill()
    root.wait(timeout=10)
    root.stdout.close()
    run_control.end_tree(ident, deadline=0, term=False)
    deadline = time.monotonic() + 5
    while any(_runs(k) for k in kids) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not any(_runs(k) for k in kids), "the crashed run's session outlived it"


# The kernel keeps 15 bytes of a program's name, so a name in another script can end in the middle
# of a letter. Such a process is there like any other.
@pytest.mark.skipif(sys.platform != "linux", reason="reads /proc")
def test_a_process_whose_name_is_cut_inside_a_letter_is_seen(tmp_path):
    from harness.local_llm import server
    from harness.runtime import run_control
    from harness.tool_search import worker

    program = tmp_path / "aсервер-моделей"
    program.write_text("#!/bin/sh\nread line\n", encoding="utf-8")
    program.chmod(0o700)
    proc = subprocess.Popen([str(program)], stdin=subprocess.PIPE)
    try:
        with pytest.raises(UnicodeDecodeError):
            Path(f"/proc/{proc.pid}/comm").read_text(encoding="utf-8")
        assert run_control.proc_stat(proc.pid)["start"] == worker._start_time(proc.pid) != ""
        assert server._alive(proc.pid)
    finally:
        proc.communicate(b"\n", timeout=10)
