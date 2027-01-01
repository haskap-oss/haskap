# harness/host/read_ahead.py
# Purpose: Has the system read the files a run needs all at once, before they are loaded one after another: on a hard
#   disk that has not read them since the computer was switched on, loading them takes less than half as long. Which
#   they are is what the last load used (LIST, in Haskap's state folder, where no run can write).
# Used by: harness.host.forker, tests/host/test_read_ahead.py.
#
# Only files of Haskap's own code and of its Python are ever asked for, whatever the list names. Without a list, or with
# one that cannot be used, nothing is read ahead and everything loads as it did.

from __future__ import annotations

import contextlib
import mmap
import os
import sys
from types import ModuleType

from harness import paths
from harness.platform import native

LIST = "read-ahead.json"


# Returns: The folders files may be read ahead from: Haskap's code, its Python environment and Python's own library.
def _roots() -> list[str]:
    return [str(paths.harness_root()), sys.prefix, os.path.dirname(os.__file__)]


# Asks the system for what the last load used; it waits until it is known where that lies, not until it is read.
# Returns: How many files it asked for.
def ask() -> int:
    with contextlib.suppress(OSError):
        return native.part("read_ahead").ask(str(paths.state_dir() / LIST), _roots())
    return 0


# Keeps which files this process has loaded, for the next time (ask).
# Returns: Whether the list was written: not when it names the same ones already, or cannot be.
def keep() -> bool:
    # (As its loader noted it: asking a module itself would load one that is left for later, harness.runtime.late_parts.)
    notes = [vars(m).get("__spec__") for m in list(sys.modules.values()) if isinstance(m, ModuleType)]
    files = [getattr(n, "cached", None) or getattr(n, "origin", None) for n in notes]
    with contextlib.suppress(OSError):
        place = paths.state_dir() / LIST
        place.parent.mkdir(parents=True, exist_ok=True)
        return native.part("read_ahead").keep(str(place), _roots(), [f for f in files if isinstance(f, str)], mmap.PAGESIZE)
    return False
