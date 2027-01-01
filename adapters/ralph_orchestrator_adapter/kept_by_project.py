# adapters/ralph_orchestrator_adapter/kept_by_project.py
# Purpose: Ralph's state of a project (its .ralph folder, moved out of the working copy once a run ends), which a later run
#   goes on from ("resume: on", its terminal and its dashboard), kept under the project's name
#   (adapters/_shared/project_home.py): TURNS, one folder a run, its state in STATE. Its agents can write anywhere in it,
#   and Ralph reads some of it as orders: the hat collections and settings a command may name, its bot's chat, the loops
#   and merges waiting to be started, and its requests to stop or start again. So before a run goes on in one, only its
#   record of the work is left in it (only_data): plan, progress, tasks, memories, notes, events and logs.
# Used by: harness.entries.pack_kept, adapters/ralph_orchestrator_adapter/runner.py, tests/entries/test_kept_by_name.py.

from __future__ import annotations

import re
import stat
from pathlib import Path

from harness.runtime import anchored

ENTRY, TURNS, STATE = "ralph-orchestrator", "loops", "ralph"
EVENTS = "current-events"
BY_PROJECT = (TURNS,)
# What a later run is given of its state, by name: folders, and files.
FOLDERS = {"agent", "debug", "diagnostics", "feature", "planning-sessions", "research", "review", "reviews", "specs",
           "tasks", "tui-exports"}
FILES = re.compile(r"current-events|current-loop-id|history\.jsonl|events(-[A-Za-z0-9_-]+)?\.jsonl|[A-Za-z0-9_-]+\.md")


# Takes out of turn ``turn``, which the run about to start holds, all that is no record of the work.
# Errors: OSError when it cannot be looked at.
def only_data(turn: Path) -> None:
    anchored.swept(turn, STATE, lambda name, st: not (
        stat.S_ISDIR(st.st_mode) and name in FOLDERS or stat.S_ISREG(st.st_mode) and FILES.fullmatch(name)))
    # (It names the file its events are read from and written to.)
    said = anchored.read_bytes(turn, f"{STATE}/{EVENTS}", 400)
    if said is not None and not re.fullmatch(rb"\s*\.ralph/events(-[A-Za-z0-9_-]+)?\.jsonl\s*", said):
        anchored.remove(turn, f"{STATE}/{EVENTS}")
