# tests/host/test_check_ahead.py
# Purpose: Checks that an agent's program whose daily check is due is checked while the person types
#   (harness.host.check_ahead), once, after what runs need is loaded, and not where memory is short, the computer is
#   busy or a run is at work.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import os
import threading
from pathlib import Path

import pytest

from harness.host import check_ahead, forker
from harness.runtime import toolchains
from harness.tool_search import worker

MB = 1024 * 1024
DUE = {Path("/one"): 400 * MB, Path("/two"): 300 * MB}


# A quiet computer with enough memory and two programs due. Returns: what was done, in order.
@pytest.fixture
def quiet(monkeypatch):
    done = []
    monkeypatch.setattr(toolchains, "due", lambda: dict(DUE))
    monkeypatch.setattr(toolchains, "file_sha256", lambda path, ahead: done.append((str(path), ahead)))
    monkeypatch.setattr(forker, "loaded", lambda seconds: done.append("loaded"))
    monkeypatch.setattr(forker, "at_work", lambda: False)
    monkeypatch.setattr(worker, "available_mb", lambda: forker.AHEAD_FREE_MB + 400)
    monkeypatch.setattr(check_ahead, "_busy", lambda: False)
    return done


def _ended() -> bool:
    thread = check_ahead.begin()
    if thread is not None:
        thread.join(10)
    return thread is not None


def test_what_is_due_is_checked_once_all_is_loaded(quiet, monkeypatch):
    assert _ended() and quiet == ["loaded", ("/one", True), ("/two", True)]
    # (One that cannot be read is left to the run.)
    monkeypatch.setattr(toolchains, "file_sha256", lambda path, ahead: (_ for _ in ()).throw(OSError("gone")))
    assert _ended() and _ended()
    monkeypatch.setattr(toolchains, "due", dict)
    assert not _ended()


def test_never_twice_at_once(quiet, monkeypatch):
    go = threading.Event()
    monkeypatch.setattr(forker, "loaded", lambda seconds: go.wait(10))
    first = check_ahead.begin()
    assert first is not None and check_ahead.begin() is None
    go.set()
    first.join(10)
    assert len(quiet) == 2 and _ended()


@pytest.mark.parametrize("against", ["memory", "unknown", "busy", "run", "run later"])
def test_it_is_left_to_the_run_where_it_is_in_the_way(quiet, monkeypatch, against):
    if against == "memory":
        # (Enough for the smaller one.)
        monkeypatch.setattr(worker, "available_mb", lambda: forker.AHEAD_FREE_MB + 399)
    elif against == "unknown":
        monkeypatch.setattr(worker, "available_mb", lambda: None)
    elif against == "busy":
        monkeypatch.setattr(check_ahead, "_busy", lambda: True)
    else:
        monkeypatch.setattr(forker, "at_work", lambda: True)
    _ended()
    assert [x for x in quiet if x != "loaded"] == ([("/two", True)] if against == "memory" else [])


def test_what_counts_as_busy(monkeypatch):
    monkeypatch.setattr(check_ahead, "DISK_BUSY", 1000)
    monkeypatch.setattr(os, "cpu_count", lambda: 4)
    monkeypatch.setattr(os, "getloadavg", lambda: (3.9, 0, 0))
    assert not check_ahead._busy()
    monkeypatch.setattr(os, "getloadavg", lambda: (4.0, 0, 0))
    assert check_ahead._busy()
    monkeypatch.setattr(os, "getloadavg", lambda: (0.0, 0, 0))
    monkeypatch.setattr(forker, "at_work", lambda: True)
    assert check_ahead._busy()
    monkeypatch.setattr(forker, "at_work", lambda: False)
    monkeypatch.setattr(check_ahead, "DISK_BUSY", 0)
    assert check_ahead._busy() == os.path.exists("/proc/pressure/io")
