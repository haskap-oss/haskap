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
import re
import stat
from pathlib import Path

from adapters._shared import project_home
from harness.runtime import anchored

ENTRY, TURNS, STATE = "ralph-orchestrator", "loops", "ralph"
EVENTS = "current-events"
BY_PROJECT = (TURNS,)
# What a later run is given of its state, by name: folders, and files.
FOLDERS = {"agent", "debug", "diagnostics", "feature", "planning-sessions", "research", "review", "reviews", "specs",
           "tasks", "tui-exports"}
FILES = re.compile(r"current-events|current-loop-id|history\.jsonl|events(-[A-Za-z0-9_-]+)?\.jsonl|[A-Za-z0-9_-]+\.md")

# Those of them with work in them, not only what Ralph said as it ran; and the list, beside its state, of the files there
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
    anchored.swept(turn, STATE, lambda name, st: not (
        stat.S_ISDIR(st.st_mode) and name in FOLDERS or stat.S_ISREG(st.st_mode) and FILES.fullmatch(name)))
    # (It names the file its events are read from and written to.)
    said = anchored.read_bytes(turn, f"{STATE}/{EVENTS}", 400)
    if said is not None and not re.fullmatch(rb"\s*\.ralph/events(-[A-Za-z0-9_-]+)?\.jsonl\s*", said):
        anchored.remove(turn, f"{STATE}/{EVENTS}")


# Returns: The work in the state of turn ``turn``: the plans, notes, tasks and memories of Ralph's with something in them, by
#   their size, that are not the project's own files, and how many steps its agents reported in each file of events.
# Errors: OSError when it cannot be looked at.
def work(turn: Path) -> project_home.Work:
    look, out = project_home.Look(turn, NAMES, MOST, LINES), {}
    try:
        said = json.loads(look.read(PROJECTS) or b"[]")
    except (ValueError, RecursionError):
        said = []
    mine = {x for x in said if isinstance(x, str)} if isinstance(said, list) else set()
    for folder in sorted(WORK):
        for rel, size in look.files(f"{STATE}/{folder}", DEEP):
            if rel.removeprefix(f"{STATE}/") not in mine | SAID and look.read(rel, 4096).strip():
                out[rel] = size
    for name in anchored.names_in(turn, STATE):
        if name.startswith("events") and (n := sum(map(_reported, look.lines(look.read(f"{STATE}/{name}"), b'"topic"')))):
            out[name] = n
    return project_home.Work(out, look.whole)


# Returns: Whether ``line`` of a file of events is what an agent reported of its work: Ralph's own say the iteration they are of.
def _reported(line: bytes) -> bool:
    try:
        row = json.loads(line) if len(line) <= LONGEST else None
    except (ValueError, RecursionError):
        return False
    return isinstance(row, dict) and "iteration" not in row and row.get("topic") not in (None, DONE)


# Returns: The turn in ``place`` of a run that was stopped while Ralph's state was in the working copy ``copy`` (copy_mark),
#   where it still is; "" for none.
def stopped_in(place: Path, copy: str) -> str:
    for name in reversed(project_home.turns(place)):
        try:
            doc = json.loads(anchored.read_bytes(place, f"{name}/{OPEN}", NOTE) or b"{}")
        except (OSError, ValueError, RecursionError):
            continue
        if isinstance(doc, dict) and doc.get("of") == copy:
            return name
    return ""


# Returns: What tells working copy ``copy`` from every other.
def copy_mark(copy: Path) -> str:
    return hashlib.sha256(os.fsencode(copy)).hexdigest()


KIND = project_home.Kind(STATE, only_data, work)
