# tests/installation/test_restart_busy.py
# Purpose: Checks that install.busy, which decides whether ./setup.sh --restart stops a running
#   UI, counts only real runs and conversations and not the UI's long-lived idle service helper,
#   the Kimi Code server, which lingers up to IDLE_SECONDS after a sign-in or a usage read.
# Used by: pytest (scripts/run_tests.py collects it).
# A stand-in "UI" the test starts (a Python process with two sleeping children) stands in for
#   the UI and its children; one child is recorded as the Kimi Code server, the way kimi_server
#   records it. The state folders are the test's own (tests/conftest.py).

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time

import pytest

from harness import install
from harness.runtime import run_control
from harness.subscription import kimi_server
from tests.support import testroot

SIGKILL = getattr(signal, "SIGKILL", signal.SIGTERM)   # Windows has none: its SIGTERM ends a process at once
# The stand-in UI's interpreter: on Windows a virtual environment's python.exe is a launcher
# that starts the real one as its child, which would be the UI's only child (the script needs
# only the standard library).
UI_PYTHON = getattr(sys, "_base_executable", "") or sys.executable

PARENT = ("import subprocess, sys, time\n"
          "a = subprocess.Popen(['sleep', '300'])\n"
          "b = subprocess.Popen(['sleep', '300'])\n"
          "print(a.pid, b.pid, flush=True)\n"
          "time.sleep(300)\n")


# Records child as the UI (ui_pid) Kimi Code server, with its real start time, the way
#   kimi_server does when it starts the server.
def _record_helper(ui_pid: int, child: int) -> None:
    kimi_server._save_record({
        "version": 1, "pid": child, "start_time": kimi_server._start_time(child),
        "boot": run_control.boot_id(), "owner": ui_pid, "port": testroot.free_port(),
        "started_at": time.time()})


# The idle Kimi Code server does not make the UI busy, but any other live child (a run or a
#   conversation turn) does.
@pytest.fixture(params=["proc", "ps"])
def process_table(request, monkeypatch):
    # Linux reads /proc; where there is none (macOS) ps -A is read instead.
    if request.param == "ps":
        if shutil.which("ps") is None:
            pytest.skip("no ps here")
        real = os.path.isdir
        monkeypatch.setattr(install.os.path, "isdir",
                            lambda p: False if str(p) == "/proc/self" else real(p))
    return request.param


def test_busy_ignores_the_idle_kimi_server_but_counts_a_real_child(process_table):
    parent = subprocess.Popen([UI_PYTHON, "-c", PARENT], stdout=subprocess.PIPE, text=True,
                              start_new_session=True)
    helper = other = 0
    try:
        helper, other = (int(x) for x in parent.stdout.readline().split())
        # Two live children and no helper record: a run or conversation is under way.
        assert install.busy(parent.pid) is True
        # One child recorded as the idle Kimi Code server: still busy, the other child counts.
        _record_helper(parent.pid, helper)
        assert install.busy(parent.pid) is True
        # Only the Kimi Code server is left live (the other child ended, now a zombie): not busy.
        os.kill(other, SIGKILL)
        time.sleep(0.3)
        assert install.busy(parent.pid) is False
    finally:
        for pid in (helper, other):
            if pid:
                with contextlib.suppress(OSError):
                    os.kill(pid, SIGKILL)
        parent.kill()
        parent.wait()
        parent.stdout.close()


# The tool search's worker (kept loaded between searches) is an idle helper too, recorded as
#   harness.tool_search.worker records it: a UI whose only live children are it and the Kimi
#   Code server is not busy, so an upgrade replaces it; a record of another UI's worker, or of a
#   process that has since ended, counts for nothing.
def test_busy_ignores_the_idle_tool_search_worker(process_table):
    from harness.tool_search import worker

    parent = subprocess.Popen([UI_PYTHON, "-c", PARENT], stdout=subprocess.PIPE, text=True,
                              start_new_session=True)
    search = kimi = 0
    try:
        search, kimi = (int(x) for x in parent.stdout.readline().split())
        _record_helper(parent.pid, kimi)
        assert install.busy(parent.pid) is True
        worker.Worker._record(search)
        rec = json.loads(worker.record_path().read_text())
        # (Written by this test process: owned by the stand-in UI instead.)
        worker.record_path().write_text(json.dumps({**rec, "owner": parent.pid}))
        assert worker.idle_helper(parent.pid) == search and worker.idle_helper(1) is None
        assert install.busy(parent.pid) is False
        worker.Worker._record(None, search)
        assert not worker.record_path().exists() and install.busy(parent.pid) is True
    finally:
        for pid in (search, kimi):
            if pid:
                with contextlib.suppress(OSError):
                    os.kill(pid, SIGKILL)
        parent.kill()
        parent.wait()
        parent.stdout.close()
