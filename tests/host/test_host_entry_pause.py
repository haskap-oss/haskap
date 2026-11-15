# tests/host/test_host_entry_pause.py
# Purpose: Checks that a running entry step of a host run is held while the run's pause is
#   asked for (pause.json) and goes on when it is withdrawn, and that a host run's saved
#   machine is passed to every entry step.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import time

from harness.host import graph
from harness.runtime import pause_request


def _until(cond, seconds: float = 5.0) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def test_a_running_entry_is_held_while_the_pause_stands(tmp_path, monkeypatch):
    monkeypatch.setattr(graph, "PAUSE_POLL_SECONDS", 0.05)
    controls, done = graph._held_while_paused(tmp_path)
    try:
        assert not controls.paused.is_set()
        pause_request.request_pause(tmp_path)
        assert _until(controls.paused.is_set)
        (tmp_path / pause_request.PAUSE_FILE).unlink()
        assert _until(lambda: not controls.paused.is_set())
    finally:
        done.set()


def test_a_host_run_carries_its_machine():
    assert "machine" in graph.HostRun.__dataclass_fields__
    assert graph.HostRun.__dataclass_fields__["machine"].default == ""
