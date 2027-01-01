# harness/host/check_ahead.py
# Purpose: Once a day Haskap reads an agent's whole program to check it against its publisher's digest before it runs (400
#   MB for Claude Code, several seconds on a slow disk). When that is due, or the computer was switched on since, it is done while the person types, not once
#   they have pressed the button. The check is the same, and a run judges what it found as before: nothing is said here.
# Used by: harness.ui.host_runs (ahead), tests/host/test_check_ahead.py.
#
# It is left to the run itself where it could be in anyone's way: with little memory free, on a busy computer, or while
# a run is at work. A run that starts meanwhile waits for what is found here rather than read it all once more
# (harness.runtime.toolchains.file_sha256).

from __future__ import annotations

import contextlib
import os
import threading

from harness.host import forker
from harness.runtime import toolchains

# The longest it waits until what runs need is loaded, which comes first.
LOAD_SECONDS = 60
# The part of the last ten seconds, in percent, in which something waited for the disk, from which on it is busy.
DISK_BUSY = 20
_ONE = threading.Lock()


# Checks the programs that are due, in a thread of its own, where nothing speaks against it.
# Returns: That thread, or None when nothing is done.
def begin() -> threading.Thread | None:
    if not _ONE.acquire(blocking=False):
        return None
    thread = None
    with contextlib.suppress(OSError, RuntimeError):
        # (Whether the computer is busy is asked before Haskap itself reads what runs need.)
        if (programs := toolchains.due()) and not _busy():
            thread = threading.Thread(target=_check, args=(programs,), name="check-ahead", daemon=True)
            thread.start()
            return thread
    _ONE.release()
    return None


# Checks ``programs`` ({path: size}) one after the other, as long as nothing speaks against it.
def _check(programs: dict) -> None:
    try:
        forker.loaded(LOAD_SECONDS)
        for path, size in programs.items():
            if _room(size) and not forker.at_work():
                with contextlib.suppress(OSError):
                    toolchains.file_sha256(path, ahead=True)
    finally:
        _ONE.release()


# Returns: Whether a program of ``size`` bytes can be read without pushing out what is in use.
def _room(size: int) -> bool:
    from harness.tool_search.worker import available_mb

    return (available_mb() or 0) >= forker.AHEAD_FREE_MB + size // (1024 * 1024)


# Returns: Whether the computer has other work: more programs at work than it has processors, or a disk others wait for.
def _busy() -> bool:
    if os.getloadavg()[0] >= (os.cpu_count() or 1) or forker.at_work():
        return True
    # (Its first line: "some avg10=0.12 avg60=0.10 avg300=0.05 total=123456".)
    with contextlib.suppress(OSError, ValueError, IndexError), open("/proc/pressure/io", encoding="ascii") as f:
        return float(f.readline().split("avg10=")[1].split()[0]) >= DISK_BUSY
    return False
