# adapters/ralph_orchestrator_adapter/kept_by_project.py
# Purpose: Ralph's state of a project (its .ralph folder, moved out of the working copy once a run ends), which a later run
#   goes on from ("resume: on", its terminal and its dashboard), kept under the project's name
#   (adapters/_shared/project_home.py): TURNS, one folder a run, its state in STATE. Its agents can write anywhere in it,
#   and Ralph reads some of it as orders: the hat collections and settings a command may name, its bot's chat, the loops
#   and merges waiting to be started, and its requests to stop or start again. So before a run goes on in one, only its
#   record of the work is left in it (only_data): plan, progress, tasks, memories, notes, events and logs.
# Used by: harness.entries.pack_kept, adapters/ralph_orchestrator_adapter/runner.py, tests/entries/test_kept_by_name.py.

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from adapters._shared import project_home
from adapters.ralph_orchestrator_adapter.shim.haskap_ralph_state import (
    EVENTS,
    EVENTS_FILE,
    FOLDERS,
    is_data,
)
from harness.runtime import anchored

ENTRY, TURNS, STATE = "ralph-orchestrator", "loops", "ralph"
BY_PROJECT = (TURNS,)
# The folders (haskap_ralph_state.py) with work in them, not only what Ralph said as it ran; and the list, beside its state, of the files there
# that are the project's own (shim/haskap_ralph_build.py).
WORK = FOLDERS - {"debug", "diagnostics", "tui-exports"}
PROJECTS = "project-files.json"
# What Ralph writes as each loop ends, also of one whose agents did nothing.
SAID = {"agent/summary.md", "agent/handoff.md"}
# What an agent says as the loop is done, whether it did anything or not (shim/haskap_ralph_build.py COMPLETE).
DONE = "LOOP_COMPLETE"
# How much is looked at for some work: names, how deep in folders, bytes, and lines of its events; the longest of them.
NAMES, DEEP, MOST, LINES, LONGEST = 20_000, 8, 32 << 20, 100_000, 1 << 20
# Its note, beside its state, of a run's working copy while Ralph's state is in that (shim/haskap_ralph_build.py State), and the
# longest one read, in bytes.
OPEN, NOTE = "open.json", 4 << 20


# Takes out of turn ``turn``, which the run about to start holds, all that is no record of the work.
# Errors: OSError when it cannot be looked at.
def only_data(turn: Path) -> None:
    anchored.swept(turn, STATE, lambda name, st: not is_data(name, st.st_mode))
    # (It names the file its events are read from and written to.)
    said = anchored.read_bytes(turn, f"{STATE}/{EVENTS}", 400)
    if said is not None and not EVENTS_FILE.fullmatch(said):
        anchored.remove(turn, f"{STATE}/{EVENTS}")


# Returns: The work in the state of turn ``turn``: the plans, notes, tasks and memories of Ralph's with something in them, by
#   their size, that are not the project's own files, and how many steps its agents reported in each file of events.
# Errors: OSError when it cannot be looked at.
def work(turn: Path) -> project_home.Work:
    try:
        said = json.loads(anchored.read_bytes(turn, PROJECTS, NOTE) or b"[]")
    except (ValueError, RecursionError):
        said = []
    return _work(turn, STATE, said)


# Returns: The same of the state that a run stopped in working copy ``copy`` left there; ``mine``: what the note of its turn
#   says is the project's own. What cannot be looked at may be work.
def work_in(copy: Path, mine) -> project_home.Work:
    return _work(copy, ".ralph", mine)


def _work(root: Path, state: str, said) -> project_home.Work:
    look, out = project_home.Look(root, NAMES, MOST, LINES), {}
    mine = {x for x in said if isinstance(x, str)} if isinstance(said, list) else set()
    for folder in sorted(WORK):
        for rel, size in look.files(f"{state}/{folder}", DEEP):
            name = rel.removeprefix(f"{state}/")
            if name not in mine | SAID and look.read(rel, 4096).strip():
                out[name] = size
    for name in look.names_in(state):
        if name.startswith("events") and (n := sum(map(_reported, look.lines(look.read(f"{state}/{name}"), b'"topic"')))):
            out[name] = n
    return project_home.Work(out, look.whole)


# Returns: Whether ``line`` of a file of events is what an agent reported of its work: Ralph's own say the iteration they are of.
def _reported(line: bytes) -> bool:
    try:
        row = json.loads(line) if len(line) <= LONGEST else None
    except (ValueError, RecursionError):
        return False
    return isinstance(row, dict) and "iteration" not in row and row.get("topic") not in (None, DONE)


# Returns: (the turn in ``place`` of a run that was stopped while Ralph's state was in the working copy ``copy`` (copy_mark),
#   where it still is, "" for none; what its note says is the project's own there).
def stopped_in(place: Path, copy: str) -> tuple[str, list]:
    for name in reversed(project_home.turns(place)):
        try:
            doc = json.loads(anchored.read_bytes(place, f"{name}/{OPEN}", NOTE) or b"{}")
        except (OSError, ValueError, RecursionError):
            continue
        if isinstance(doc, dict) and doc.get("of") == copy:
            return name, doc.get("mine") or []
    return "", []


# Returns: What tells working copy ``copy`` from every other.
def copy_mark(copy: Path) -> str:
    return hashlib.sha256(os.fsencode(copy)).hexdigest()


KIND = project_home.Kind(STATE, only_data, work)
