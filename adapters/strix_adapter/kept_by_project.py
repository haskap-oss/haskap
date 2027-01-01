# adapters/strix_adapter/kept_by_project.py
# Purpose: Strix's runs (its ./strix_runs/), each project's own for each project (harness.entries.pack_kept): a run holds
#   its target, what was found there and its agents' memory of it, and a tool server of the working copy's runs beside
#   them and can write there. Another project's run is not read, resumed or shown in its place.
# Used by: harness.entries.pack_kept, adapters/strix_adapter/runner.py, tests/entries/test_strix_by_project.py.

from __future__ import annotations

import re
from pathlib import Path

from harness.entries import pack_kept

ENTRY, RUNS = "strix", "runs"
BY_PROJECT = (RUNS,)
KEPT = f"{RUNS}/strix_runs"
_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,199}")


# Returns: Whether ``name`` can be the name of a run of Strix's: never a way to another folder.
def is_name(name: str) -> bool:
    return _NAME.fullmatch(name) is not None


# Returns: The names of the runs in ``folder``, a project's.
def names(folder: Path) -> list[str]:
    return [n for n in pack_kept.names(folder, KEPT) if is_name(n) and (folder / KEPT / n / "run.json").is_file()]
