# harness/entries/homes.py
# Purpose: The home a catalog entry keeps across its runs (manifest sandbox.home): what an agent
#   that grows with use learns (Hermes Agent's memory and the skills it writes), held by Haskap
#   under its data root, one folder per entry, never inside the checkout's tracked files or a
#   working copy. The broker names it itself and binds it read-write into the entry's jail (and
#   brings it back from a machine with the run's other writable places); the entry's adapter
#   decides what of its own state lives there.
# Used by: harness.entries.broker (the folder it adds to an entry's writable places),
#   adapters/hermes_agent_adapter/runner.py, tests/entries/test_hermes_agent_adapter.py.

from __future__ import annotations

from pathlib import Path

from harness import paths

# The folder under Haskap's data root that holds every entry's home.
FOLDER = "entry-homes"


# Returns: Entry ``entry_id``'s home (<data root>/entry-homes/<id>), made when missing.
def home(entry_id: str) -> Path:
    if not entry_id or "/" in entry_id or entry_id.startswith("."):
        raise ValueError(f"not an entry id: {entry_id!r}")
    p = paths.data_dir() / FOLDER / entry_id
    p.mkdir(parents=True, exist_ok=True)
    return p
