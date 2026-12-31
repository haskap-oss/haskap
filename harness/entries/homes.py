# harness/entries/homes.py
# Purpose: The home a catalog entry keeps across its runs (manifest sandbox.home): what an agent
#   that grows with use learns (Hermes Agent's memory and the skills it writes), held by Haskap
#   under its data root, one folder per entry, never inside the checkout's tracked files or a
#   working copy. The broker names it itself and binds it read-write into the entry's jail (and
#   brings it back from a machine with the run's other writable places); the entry's adapter
#   decides what of its own state lives there. It is private to the person: what an agent learned
#   is theirs, and a tool may refuse a folder other people on the computer could change (Codex
#   Security does), as a new one is on a system whose usual umask lets the group write (Ubuntu).
#   Beside a home there may be a folder of the programs Haskap itself put there for the entry
#   (programs): some versions gave each run the whole home to write, and none gives it that one.
# Used by: harness.entries.broker (the folder it adds to an entry's writable places),
#   adapters/hermes_agent_adapter/runner.py, tests/entries/test_hermes_agent_adapter.py.

from __future__ import annotations

import os
import stat
from pathlib import Path

from harness import paths
from harness.runtime import anchored, file_lock

# The folder under Haskap's data root that holds every entry's home.
FOLDER = anchored.KEPT_HOMES
# What the name of the folder of a home's programs ends with (programs).
PROGRAMS = ".programs"
# The name there of a file that is whole, and only waits to be put in the home (Hermes Agent's session history).
WAITS = "history.ready"


# Makes folder ``p`` when missing, private to the person; one made before is made private too.
def _private(p: Path) -> None:
    file_lock.mkdir_private(p, parents=True, exist_ok=True)
    if os.name == "posix" and stat.S_IMODE(p.stat().st_mode) & 0o077:
        p.chmod(0o700)


# Returns: Entry ``entry_id``'s home (<data root>/entry-homes/<id>), made when missing.
def home(entry_id: str) -> Path:
    # (An id that ends as the name of another home's programs does would be given them to write.)
    if not entry_id or "/" in entry_id or entry_id.startswith(".") or entry_id.lower().endswith(PROGRAMS):
        raise ValueError(f"not an entry id: {entry_id!r}")
    p = paths.data_dir() / FOLDER / entry_id
    _private(p.parent)
    _private(p)
    return p


# Returns: The folder beside home ``home`` for what no run of any version may have written: programs an entry's own
#   processes run, and what Haskap notes of them (adapters/hermes_agent_adapter/added.py). Not made here.
def programs(home: Path) -> Path:
    return Path(home).with_name(f"{Path(home).name}{PROGRAMS}")
