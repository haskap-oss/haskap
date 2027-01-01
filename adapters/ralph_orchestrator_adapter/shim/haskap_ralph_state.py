# adapters/ralph_orchestrator_adapter/shim/haskap_ralph_state.py
# Purpose: What a later run is given of Ralph's state, by name: FOLDERS, and files (FILES), its record of the work. The rest
#   Ralph would read as orders (../kept_by_project.py, which takes it out of a state Haskap kept). The state a run stopped in
#   its working copy left there is brought out of it in the next run's jail, before Ralph starts, and the rest taken out of it
#   there (only_data).
# Used by: haskap_ralph_build.py, adapters/ralph_orchestrator_adapter/kept_by_project.py.

from __future__ import annotations

import os
import re
import shutil
import stat
from pathlib import Path

FOLDERS = {"agent", "debug", "diagnostics", "feature", "planning-sessions", "research", "review", "reviews", "specs",
           "tasks", "tui-exports"}
FILES = re.compile(r"current-events|current-loop-id|history\.jsonl|events(-[A-Za-z0-9_-]+)?\.jsonl|[A-Za-z0-9_-]+\.md")
# The file that names the one its events are read from and written to, and what it may say.
EVENTS, EVENTS_FILE = "current-events", re.compile(rb"\s*\.ralph/events(-[A-Za-z0-9_-]+)?\.jsonl\s*")

# What an agent says when a loop is done: Ralph's own word, and those of its built-in hat collections that have another (presets/).
COMPLETE = "LOOP_COMPLETE"
BUILT_IN = {"debug": "DEBUG_COMPLETE", "research": "RESEARCH_COMPLETE", "review": "REVIEW_COMPLETE", "merge-loop": "MERGE_COMPLETE"}
ENDS = frozenset({COMPLETE, *BUILT_IN.values()})
# Beside a kept state, the words of its loops that are none of those, or are (haskap_ralph_build.py State).
WORDS = "closing-words.json"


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


# Gives back the rights to read, write and go into ``top`` and what is in it where an agent took them away, so that the state
#   can be moved, read and taken out of the way again. No link is followed. Errors: ValueError, for the person, where that
#   cannot be done.
def readable(top: Path) -> None:
    todo = [top] if top.is_dir() and not top.is_symlink() else []
    while todo:
        folder = todo.pop()
        try:
            _given(folder, 0o700, 0o700)
            with os.scandir(folder) as all_:
                for e in all_:
                    if e.is_dir(follow_symlinks=False):
                        todo.append(Path(e.path))
                    elif e.is_file(follow_symlinks=False):
                        _given(Path(e.path), 0o400, 0o600)
        except OSError as exc:
            raise ValueError(f"Ralph's state of an earlier run cannot be read: nobody has the rights to {exc.filename or folder}, "
                             f"and they cannot be given back here ({exc.strerror}). Run chmod -R u+rwX on it, or remove it, "
                             "then run this again") from exc


# Gives ``path`` the rights ``more`` where it lacks one of ``needs``.
def _given(path: Path, needs: int, more: int) -> None:
    mode = stat.S_IMODE(path.lstat().st_mode)
    if mode & needs != needs:
        path.chmod(mode | more)
