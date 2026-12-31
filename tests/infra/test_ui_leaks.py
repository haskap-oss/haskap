# tests/infra/test_ui_leaks.py
# Purpose: Checks that a test's UI does not outlive it with work running
#   (tests.support.ui_leaks): the guard stops what a closed UI left running.
# Used by: pytest (scripts/run_tests.py collects it).
# (That closing the UI started no further Haskap turn was checked here until that turn
#   went with `harness spec-turn`, M13 S5; that a closed window starts no Designer drafting
#   call is tests/ui/test_custom_routes.py's.)

from __future__ import annotations

import os
import subprocess
import sys
import threading
import types
from pathlib import Path

import pytest

from tests.support import ui_leaks


# Minimal stand-in for the UI state that ui_leaks.check inspects: a lock and empty turn,
#   process, run and publisher maps.
class _State:
    # Creates the lock and the empty maps.
    def __init__(self):
        self._lock = threading.Lock()
        self._turns, self._turn_procs, self.started, self.publishing = {}, {}, {}, {}


# Minimal stand-in for the UI's HTTP server; ui_leaks wraps its server_close to mark the UI
#   closed.
class _Server:
    # Does nothing.
    def server_close(self):
        pass

    # Returns: True: nothing is being answered.
    def finish(self, seconds):
        return True


# Checks that a process started while a registered UI was open carries its mark, and that
#   after the UI closes the guard reports it, kills it and forgets the UI.
@pytest.mark.skipif(sys.platform == "win32",
                    reason="the guard finds a marked process by its /proc environment, which Windows "
                           "lacks; there a worker's job ends it (test_the_guard_stops_a_run_a_closed_ui_left_going "
                           "checks the UI's own runs)")
def test_the_guard_finds_and_stops_what_a_closed_ui_left_running():
    state, server = _State(), _Server()
    mark = ui_leaks.register(server, state)
    assert os.environ.get(ui_leaks.MARK) == mark
    # Something the UI started (it carries the mark) that nobody stopped.
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        server.server_close()
        assert ui_leaks.MARK not in os.environ, "what starts after the UI closed is not its"
        found = ui_leaks.check()
        assert found and str(child.pid) in found[0], found
        assert child.wait(10) is not None, "the guard stopped it"
        assert ui_leaks.check() == [], "and forgot the UI"
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
    assert Path(f"/proc/{child.pid}").exists() is False or child.returncode is not None


# Checks that a run a closed UI left going is reported and stopped by the guard through the
#   UI's own state, with no mark to read: the way it finds one on Windows too.
def test_the_guard_stops_a_run_a_closed_ui_left_going():
    state, server = _State(), _Server()
    ui_leaks.register(server, state)
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    state.started["run-1"] = types.SimpleNamespace(process=child)
    try:
        server.server_close()
        found = ui_leaks.check()
        assert found and f"runs [{child.pid}]" in found[0], found
        assert child.wait(10) is not None, "the guard stopped it"
        assert ui_leaks.check() == [], "and forgot the UI"
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
