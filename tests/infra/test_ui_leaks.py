# tests/infra/test_ui_leaks.py
# Purpose: Checks that a test's UI does not outlive it with work running
#   (tests.support.ui_leaks): closing the UI starts no further Task Planner turn, and the
#   guard stops what a closed UI left running.
# Used by: pytest (scripts/run_tests.py collects it).
# A Task Planner turn whose thread had not yet started its child process when the test ended
#   could otherwise start it during the next test, with that test's environment.

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from tests.support import ui_leaks


# Checks that closing the UI while a turn thread is still before its spawn ends the thread,
#   starts no turn process afterwards, and leaves nothing for the guard to find.
def test_closing_the_ui_starts_no_turn_after_it(journey, tmp_path):
    state = journey["state"]
    clone = tmp_path / "target"
    subprocess.run(["git", "clone", "-q", str(journey["bare"]), str(clone)], check=True,
                   capture_output=True)
    state.target_override = clone
    # The turn thread is slow to reach its child (the load that showed this):
    # it is still before the spawn when the UI is closed.
    reached, real_blocker = threading.Event(), state.planner_blocker

    # Signals that the turn thread reached the blocker, waits 3 seconds, then calls the real
    #   planner blocker.
    # Returns: the real blocker's result.
    def slow_blocker(session):
        reached.set()
        time.sleep(3)
        return real_blocker(session)

    state.planner_blocker = slow_blocker
    spawned, real_argv = [], state.cli_argv
    state.cli_argv = lambda *a, **kw: spawned.append(time.monotonic()) or real_argv(*a, **kw)
    code, view = state.open_conversation("Count the last partial page.", "", "req-leak-1")
    assert code == 202, view
    assert reached.wait(10)
    thread = state._turns[view["session_id"]]
    journey["httpd"].shutdown()
    closed = time.monotonic()
    journey["httpd"].server_close()
    thread.join(15)
    assert not thread.is_alive(), "the turn thread ended with the UI"
    assert not [t for t in spawned if t > closed], "no turn process was started after the UI closed"
    assert not ui_leaks.check(), "nothing left running"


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


# Checks that a process started while a registered UI was open carries its mark, and that
#   after the UI closes the guard reports it, kills it and forgets the UI.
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
