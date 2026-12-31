# harness/entries/homes.py
# Purpose: The home a catalog entry keeps across its runs (manifest sandbox.home): what an agent
#   that grows with use learns (Hermes Agent's memory and the skills it writes), held by Haskap
#   under its data root, one folder per entry, never inside the checkout's tracked files or a
#   working copy. The broker names it itself and binds it read-write into the entry's jail (and
#   brings it back from a machine with the run's other writable places); the entry's adapter
#   decides what of its own state lives there. It is private to the person: what an agent learned
#   is theirs, and a tool may refuse a folder other people on the computer could change (Codex
#   Security does), as a new one is on a system whose usual umask lets the group write (Ubuntu).
#   Beside it an entry may have a folder apart (apart), for what its runs must not reach: its adapter
#   reads and writes there itself, and only a folder in its OPEN may be given to a run, by the plan of
#   that run (the broker refuses the rest). Versions before it know nothing of it.
# Used by: harness.entries.broker (the folder it adds to an entry's writable places), harness.entries.setup,
#   adapters/hermes_agent_adapter/runner.py, adapters/duckdb_adapter/page_home.py,
#   tests/entries/test_hermes_agent_adapter.py.

from __future__ import annotations

import os
import stat
from pathlib import Path

from harness import paths
from harness.runtime import file_lock

# The folder under Haskap's data root that holds every entry's home.
FOLDER = "entry-homes"
# And the one that holds the folders apart, with the name of what of one a run may be given.
APART, OPEN = "entry-apart", "open"


# Makes folder ``p`` when missing, private to the person; one made before is made private too.
def _private(p: Path) -> None:
    file_lock.mkdir_private(p, parents=True, exist_ok=True)
    if os.name == "posix" and stat.S_IMODE(p.stat().st_mode) & 0o077:
        p.chmod(0o700)


def _made(folder: str, entry_id: str) -> Path:
    if not entry_id or "/" in entry_id or entry_id.startswith("."):
        raise ValueError(f"not an entry id: {entry_id!r}")
    p = paths.data_dir() / folder / entry_id
    _private(p.parent)
    _private(p)
    return p


# Returns: Entry ``entry_id``'s home (<data root>/entry-homes/<id>), made when missing.
def home(entry_id: str) -> Path:
    return _made(FOLDER, entry_id)


# Returns: Entry ``entry_id``'s folder apart (<data root>/entry-apart/<id>), made when missing.
def apart(entry_id: str) -> Path:
    return _made(APART, entry_id)


# Returns: The folders of entry ``entry_id``'s folder apart that a run of it may be given.
def opened(entry_id: str) -> list[Path]:
    top = paths.data_dir() / APART / entry_id / OPEN
    return sorted(p for p in top.iterdir() if p.is_dir() and not p.is_symlink()) if top.is_dir() else []
