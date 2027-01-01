# adapters/ralph_orchestrator_adapter/shim/haskap_ralph_state.py
# Purpose: What a later run is given of Ralph's state, by name: FOLDERS, and files (FILES), its record of the work. The rest
#   Ralph would read as orders (../kept_by_project.py, which takes it out of a state Haskap kept). The state a run stopped in
#   its working copy left there is brought out of it in the next run's jail, before Ralph starts, and the rest taken out of it
#   there (only_data).
# Used by: haskap_ralph_build.py, adapters/ralph_orchestrator_adapter/kept_by_project.py.

from __future__ import annotations

import re
import shutil
import stat
from pathlib import Path

FOLDERS = {"agent", "debug", "diagnostics", "feature", "planning-sessions", "research", "review", "reviews", "specs",
           "tasks", "tui-exports"}
FILES = re.compile(r"current-events|current-loop-id|history\.jsonl|events(-[A-Za-z0-9_-]+)?\.jsonl|[A-Za-z0-9_-]+\.md")
# The file that names the one its events are read from and written to, and what it may say.
EVENTS, EVENTS_FILE = "current-events", re.compile(rb"\s*\.ralph/events(-[A-Za-z0-9_-]+)?\.jsonl\s*")


# Returns: Whether ``name``, of kind ``mode``, in Ralph's state is for a later run.
def is_data(name: str, mode: int) -> bool:
    return stat.S_ISDIR(mode) and name in FOLDERS or stat.S_ISREG(mode) and FILES.fullmatch(name) is not None


# Takes out of ``state``, which nothing works in, all that is not.
def only_data(state: Path) -> None:
    for p in state.iterdir():
        if not is_data(p.name, mode := p.lstat().st_mode):
            shutil.rmtree(p) if stat.S_ISDIR(mode) else p.unlink()
    said = state / EVENTS
    if said.exists() and (said.stat().st_size > 400 or not EVENTS_FILE.fullmatch(said.read_bytes())):
        said.unlink()
