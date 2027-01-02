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
    ENDS,
    EVENTS,
    EVENTS_FILE,
    FOLDERS,
    WORDS,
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
#   their size, that are not the project's own files, and how many steps its agents reported in each file of events:
#   not that the loop is done, which an agent says whether it did anything or not.
# Errors: OSError when it cannot be looked at.
def work(turn: Path) -> project_home.Work:
    def said(name: str):
        try:
            return json.loads(anchored.read_bytes(turn, name, NOTE) or b"[]")
        except (ValueError, RecursionError):
            return []

    return _work(turn, STATE, said(PROJECTS), said(WORDS))


# Returns: The same of the state that a run stopped in working copy ``copy`` left there, by the ``note`` of its turn (stopped_in).
#   What cannot be looked at may be work.
def work_in(copy: Path, note: dict) -> project_home.Work:
    return _work(copy, ".ralph", note.get("mine"), note.get("ends"))


def _work(root: Path, state: str, mine, ends) -> project_home.Work:
    look, out = project_home.Look(root, NAMES, MOST, LINES), {}
    mine, ends = ({x for x in said if isinstance(x, str)} if isinstance(said, list) else set() for said in (mine, ends))
    ends |= ENDS
    for folder in sorted(WORK):
        for rel, size in look.files(f"{state}/{folder}", DEEP):
            name = rel.removeprefix(f"{state}/")
            if name not in mine | SAID and look.read(rel, 4096).strip():
                out[name] = size
    for name in look.names_in(state):
        if name.startswith("events") and (
                n := sum(_reported(x, ends) for x in look.lines(look.read(f"{state}/{name}"), b'"topic"'))):
            out[name] = n
    return project_home.Work(out, look.whole)


# Returns: Whether ``line`` of a file of events is what an agent reported of its work: none of the words ``ends``, and Ralph's own
#   say the iteration they are of.
def _reported(line: bytes, ends: set[str]) -> bool:
    try:
        row = json.loads(line) if len(line) <= LONGEST else None
    except (ValueError, RecursionError):
        return False
    return isinstance(row, dict) and "iteration" not in row and isinstance(row.get("topic"), str) and row["topic"] not in ends


# Returns: (the turn in ``place`` of a run that was stopped while Ralph's state was in the working copy ``copy`` (copy_mark),
#   where it still is, "" for none; its note: what is the project's own there ("mine"), what its loop ends on ("ends")).
def stopped_in(place: Path, copy: str) -> tuple[str, dict]:
    for name in reversed(project_home.turns(place)):
        try:
            doc = json.loads(anchored.read_bytes(place, f"{name}/{OPEN}", NOTE) or b"{}")
        except (OSError, ValueError, RecursionError):
            continue
        if isinstance(doc, dict) and doc.get("of") == copy:
            return name, doc
    return "", {}


# Returns: What tells working copy ``copy`` from every other.
def copy_mark(copy: Path) -> str:
    return hashlib.sha256(os.fsencode(copy)).hexdigest()


KIND = project_home.Kind(STATE, only_data, work)
