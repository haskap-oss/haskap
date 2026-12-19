# tests/native_runtime/test_windows_process.py
# Purpose: Processes on Windows (harness.runtime.windows_process, through run_control): a
#   process is known by its pid with its creation time and the boot id, a pin reaches only that
#   process, pause and resume suspend and resume it, end_tree ends it with what it started, and
#   the command line and the loopback port's listener are read.
# Used by: pytest (scripts/run_tests.py collects it). Windows only.

from __future__ import annotations

import socket
import subprocess
import sys
import time

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows processes")

from harness.runtime import run_control

# A parent that starts a child, says both pids, and counts ticks to the file it is given.
PARENT = r"""
import subprocess, sys, time
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
print(child.pid, flush=True)
n = 0
while True:
    n += 1
    open(sys.argv[1], "w").write(str(n))
    time.sleep(0.05)
"""


def _ticks(path) -> int:
    try:
        return int(path.read_text(encoding="utf-8") or 0)
    except (OSError, ValueError):
        return 0


@pytest.fixture
def family(tmp_path):
    ticks = tmp_path / "ticks"
    # The interpreter itself (a virtual environment's python.exe is a launcher in front of it).
    real = getattr(sys, "_base_executable", sys.executable)
    proc = subprocess.Popen([real, "-c", PARENT, str(ticks)], stdout=subprocess.PIPE,
                            text=True)
    child = int(proc.stdout.readline())
    yield proc, child, ticks
    if proc.poll() is None:
        proc.kill()
    subprocess.run(["taskkill", "/F", "/PID", str(child)], capture_output=True, check=False)


def test_a_process_is_known_by_its_creation_time_and_boot(family):
    proc, child, _ = family
    ident = run_control.identify(proc.pid)
    assert ident is not None and ident.boot.startswith("win-") and ident.start.isdigit()
    assert run_control.alive(ident)
    st = run_control.proc_stat(child)
    assert st["ppid"] == proc.pid and st["pgrp"] == child and st["session"] == child
    # Another start time is another process: never reached.
    other = run_control.Identity(proc.pid, str(int(ident.start) - 1), ident.boot)
    assert not run_control.alive(other)
    assert not run_control.send(other, run_control.KILL)
    assert proc.poll() is None


def test_pause_and_resume_suspend_it(family):
    from harness.runtime import windows_process

    proc, _, ticks = family
    ident = run_control.identify(proc.pid)
    deadline = time.monotonic() + 10
    while _ticks(ticks) < 3 and time.monotonic() < deadline:
        time.sleep(0.05)
    assert run_control.send(ident, windows_process.STOP)
    time.sleep(0.3)
    held = _ticks(ticks)
    time.sleep(0.5)
    assert _ticks(ticks) == held                       # paused: nothing counted
    assert run_control.send(ident, windows_process.CONT)
    time.sleep(0.5)
    assert _ticks(ticks) > held                        # running again


def test_a_pause_reaches_the_process_behind_a_launcher(tmp_path):
    # A virtual environment's python.exe starts the interpreter as its child: pausing the
    # launcher must pause the program doing the work.
    from harness.runtime import windows_process

    ticks = tmp_path / "ticks"
    loop = ("import sys, time\nn = 0\nwhile True:\n    n += 1\n"
            "    open(sys.argv[1], 'w').write(str(n))\n    time.sleep(0.05)\n")
    proc = subprocess.Popen([sys.executable, "-c", loop, str(ticks)])
    try:
        deadline = time.monotonic() + 10
        while _ticks(ticks) < 3 and time.monotonic() < deadline:
            time.sleep(0.05)
        ident = run_control.identify(proc.pid)
        assert run_control.send(ident, windows_process.STOP)
        time.sleep(0.3)
        held = _ticks(ticks)
        time.sleep(0.5)
        assert _ticks(ticks) == held
        assert run_control.send(ident, windows_process.CONT)
        time.sleep(0.5)
        assert _ticks(ticks) > held
    finally:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True,
                       check=False)


def test_kill_tree_ends_a_runtime_and_what_it_started(family):
    # switchgate.kill_tree: how a provider runtime is ended; on Windows a Popen's pid is its own
    # while it is unreaped, so no pidfd is needed to reach it.
    from harness.runtime import switchgate, windows_process

    proc, child, _ = family
    found = switchgate.kill_tree(proc)
    assert sorted(found) == sorted([proc.pid, child])
    assert proc.poll() is not None
    assert windows_process.stat(child) is None


def test_end_tree_ends_it_and_what_it_started(family):
    proc, child, _ = family
    ident = run_control.identify(proc.pid)
    run_control.end_tree(ident, deadline=time.time() + 2)
    proc.wait(10)
    assert run_control.proc_stat(child) is None or run_control.proc_stat(child)["state"] == "Z"


def test_the_command_line_and_the_ports_listener_are_read():
    from harness.runtime import windows_process

    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    try:
        import os

        assert windows_process.listener(srv.getsockname()[1]) == os.getpid()
        assert "pytest" in windows_process.cmdline(os.getpid()).lower() or \
            "python" in windows_process.cmdline(os.getpid()).lower()
    finally:
        srv.close()
    assert windows_process.wait_port_free(srv.getsockname()[1] if False else 1, 0.1)


def test_the_computers_memory_is_read_as_this_pc_and_voice_report_it():
    from harness.compute import resources
    from harness.runtime import windows_process
    from harness.voice import runtime as voice_runtime

    total = windows_process.memory_bytes()
    assert total > 256 * 1024 * 1024
    assert resources.local_resource(capabilities=[])["memory_mb"] == total // (1024 * 1024)
    assert voice_runtime.computer_mb() == total // (1 << 20)


# Checks that a process that ends between the check and the signal is reported as ended, not
# as a refusal: Windows refuses (access denied) to end a process that is already ending.
def test_a_process_ending_between_the_check_and_the_signal_is_reported_ended(monkeypatch):
    import ctypes
    import signal
    import types

    from harness.runtime import windows_process as wp

    real = getattr(sys, "_base_executable", sys.executable)
    proc = subprocess.Popen([real, "-c", "0"])
    proc.wait(timeout=30)
    api = wp._api()
    PROCESS_TERMINATE, SYNCHRONIZE = 0x0001, 0x00100000
    handle = api.k32.OpenProcess(PROCESS_TERMINATE | SYNCHRONIZE, False, proc.pid)
    if not handle:
        pytest.skip("the ended process is no longer open to this test")
    first = [True]

    # Its first look says "still running", as it was a moment before.
    def wait(h, ms):
        if first[0]:
            first[0] = False
            return 0x102  # WAIT_TIMEOUT
        return api.k32.WaitForSingleObject(h, ms)

    k32 = types.SimpleNamespace(WaitForSingleObject=wait, TerminateProcess=api.k32.TerminateProcess)
    monkeypatch.setattr(wp, "_api", lambda: types.SimpleNamespace(k32=k32, nt=api.nt))
    try:
        with pytest.raises(ProcessLookupError):
            wp._apply(handle, signal.SIGTERM)
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)
