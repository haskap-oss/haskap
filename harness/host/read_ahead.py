# harness/host/read_ahead.py
# Purpose: Has the system read the files Haskap, or a run, needs all at once, before they are loaded one after another: on
#   a hard disk that has not read them since the computer was switched on, loading them takes less than half as long.
#   Which they are is what the last load used: a list for each of the two, in Haskap's state folder, where no run can write.
# Used by: harness.cli (ui) and harness.ui.server for Haskap itself (WINDOW), harness.host.forker (RUN),
#   tests/host/test_read_ahead.py.
#
# Only files of Haskap's own code and of its Python are ever asked for, whatever a list names. Without a list, or with
# one that cannot be used, nothing is read ahead and everything loads as it did.

from __future__ import annotations

import contextlib
import mmap
import os
import sys
from collections.abc import Iterable
from pathlib import Path
from types import ModuleType

from harness import paths
from harness.platform import native

WINDOW, RUN = "read-ahead-window.json", "read-ahead-run.json"


# Returns: The folders files may be read ahead from: Haskap's code, its Python environment and Python's own library.
def _roots() -> list[str]:
    return [str(paths.harness_root()), sys.prefix, os.path.dirname(os.__file__)]


# Asks the system for what the last load of ``which`` (WINDOW or RUN) used; it waits until it is known where that lies, not
#   until it is read.
# Returns: How many files it asked for.
def ask(which: str) -> int:
    # (Without the library Haskap does not start either, and says so where it is first needed.)
    with contextlib.suppress(OSError, ImportError):
        return native.part("read_ahead").ask(str(paths.state_dir() / which), _roots())
    return 0


# Keeps which files this process has loaded, and ``more`` it has read, for the next time (ask).
# Returns: Whether the list was written: not when it names the same ones already, or cannot be.
def keep(which: str, more: Iterable[Path] = ()) -> bool:
    # (As its loader noted it: asking a module itself would load one that is left for later, harness.runtime.late_parts.)
    notes = [vars(m).get("__spec__") for m in list(sys.modules.values()) if isinstance(m, ModuleType)]
    files = [f for n in notes if isinstance(f := getattr(n, "cached", None) or getattr(n, "origin", None), str)]
    with contextlib.suppress(OSError):
        place = paths.state_dir() / which
        place.parent.mkdir(parents=True, exist_ok=True)
        return native.part("read_ahead").keep(str(place), _roots(), [*files, *map(str, more)], mmap.PAGESIZE)
    return False
