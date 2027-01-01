# harness/entries/homes.py
# Purpose: The home a catalog entry keeps across its runs (manifest sandbox.home): what an agent
#   that grows with use learns (Hermes Agent's memory and the skills it writes), held by Haskap
#   under its data root, one folder per entry, never inside the checkout's tracked files or a
#   working copy. The broker names it itself and binds it read-write into the entry's jail (and
#   brings it back from a machine with the run's other writable places); the entry's adapter
#   decides what of its own state lives there. It is private to the person: what an agent learned
#   is theirs, and a tool may refuse a folder other people on the computer could change (Codex
#   Security does), as a new one is on a system whose usual umask lets the group write (Ubuntu).
#   Beside a home there may be a folder of what Haskap itself put there for the entry (programs: the
#   programs its processes run, or what a run could turn on the next one): some versions gave each run
#   the whole home to write, and none gives it that one. Only a folder in its OPEN may be given to a
#   run, by the plan of that run (given), but for the entries in WHOLE; the broker refuses the rest.
# Used by: harness.entries.broker (the folder it adds to an entry's writable places), harness.entries.setup,
#   adapters/hermes_agent_adapter/runner.py, adapters/duckdb_adapter/page_home.py,
#   tests/entries/test_hermes_agent_adapter.py.

from __future__ import annotations

import os
import stat
from pathlib import Path

from harness import paths
from harness.runtime import anchored, file_lock
from harness.ui.words import Said

# The folder under Haskap's data root that holds every entry's home.
FOLDER = anchored.KEPT_HOMES
# What the name of the folder of a home's programs ends with (programs).
PROGRAMS = ".programs"
# In the folder beside a home (programs): what of it a run may be given; and the entries whose runs may be
# given any of it, as their runner says (Hermes Agent's: adapters/hermes_agent_adapter/added.py).
OPEN = "open"
# There too: what is finished and waits to be put in the home, by the next run when Haskap was stopped before it
# could (Hermes Agent's history: adapters/hermes_agent_adapter/sessions.py).
READY = "history.ready"
# And the folder of what runs that ended left to be added to it, once that can be read.
WAITING = "waiting"
WHOLE = frozenset({"hermes-agent"})


# The disk the person moved a home to, with a link in its place, is not there now.
class HomeAway(Said, OSError, ValueError):
    pass


# Errors: HomeAway when home ``home``, which entry ``name`` keeps, is on a disk that is not there now.
def there(home: Path, name: str) -> None:
    if home.is_symlink() and not home.is_dir():
        raise HomeAway("What {name} keeps is in {folder}, which is not there now: connect its disk first.",
                       name=name, folder=os.path.realpath(home))


# Makes folder ``p`` when missing, private to the person; one made before is made private too.
def _private(p: Path) -> None:
    file_lock.mkdir_private(p, parents=True, exist_ok=True)
    if os.name == "posix" and stat.S_IMODE(p.stat().st_mode) & 0o077:
        p.chmod(0o700)


# Returns: The name of entry ``entry_id`` as the catalog has it.
def _name(entry_id: str) -> str:
    from harness.entries import registry

    try:
        entry = registry.get(entry_id)
    except ValueError:
        entry = None
    return entry.manifest.name if entry is not None else entry_id


# Returns: Entry ``entry_id``'s home (<data root>/entry-homes/<id>), made when missing.
# Errors: HomeAway (there).
def home(entry_id: str) -> Path:
    # (An id that ends as the name of another home's programs does would be given them to write.)
    if not entry_id or "/" in entry_id or entry_id.startswith(".") or entry_id.lower().endswith(PROGRAMS):
        raise ValueError(f"not an entry id: {entry_id!r}")
    p = paths.data_dir() / FOLDER / entry_id
    _private(p.parent)
    if p.is_symlink():
        there(p, _name(entry_id))
    _private(p)
    return p


# Returns: The folder beside home ``home`` for what no run of any version may have written: programs an entry's own
#   processes run, and what Haskap notes of them (adapters/hermes_agent_adapter/added.py), or what its next run
#   obeys (adapters/duckdb_adapter/page_home.py). Not made here.
def programs(home: Path) -> Path:
    return Path(home).with_name(f"{Path(home).name}{PROGRAMS}")


# Makes that folder of home ``home``, with its OPEN. Returns: The folder.
def closed(home: Path) -> Path:
    beside = programs(home)
    _private(beside)
    _private(beside / OPEN)
    return beside


# Returns: What of that folder of entry ``entry_id``'s home a run may be given, when its plan names it: beside the
#   home as Haskap names it, also when the person moved the home itself, with a link in its place.
def given(entry_id: str) -> list[Path]:
    beside = programs(home(entry_id))
    if beside.is_symlink() or not beside.is_dir():
        return []
    if entry_id in WHOLE:
        return [beside]
    top = beside / OPEN
    return sorted(p for p in top.iterdir() if p.is_dir() and not p.is_symlink()) \
        if top.is_dir() and not top.is_symlink() else []
