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
SAID = {"agent/summary.md"}
# How many names are looked at for some work, how deep in folders, and how much of one file of events, in bytes.
NAMES, DEEP, MOST = 20_000, 8, 16 << 20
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


# Returns: Whether work is in the state of turn ``turn``: a plan, notes, tasks or memories of Ralph's with something in
#   them, that are not the project's own files, or a step an agent reported as done.
# Errors: OSError when it cannot be looked at.
def worked(turn: Path) -> bool:
    try:
        said = json.loads(anchored.read_bytes(turn, PROJECTS, 4 << 20) or b"[]")
    except ValueError:
        said = []
    mine = {x for x in said if isinstance(x, str)} if isinstance(said, list) else set()
    todo, seen = [(name, 0) for name in sorted(WORK)], 0
    while todo and seen < NAMES:
        at, deep = todo.pop()
        for name in anchored.names_in(turn, f"{STATE}/{at}"):
            seen += 1
            rel = f"{at}/{name}"
            with anchored.parent_of(turn, f"{STATE}/{rel}") as (d, last):
                st = anchored.lstat_at(d, last)
            if stat.S_ISDIR(st.st_mode) and deep < DEEP:
                todo.append((rel, deep + 1))
            elif stat.S_ISREG(st.st_mode) and rel not in mine | SAID and (anchored.read_bytes(turn, f"{STATE}/{rel}", 4096) or b"").strip():
                return True
    return any(_reported(turn, name) for name in anchored.names_in(turn, STATE) if name.startswith("events"))


# Returns: Whether an agent reported something in the file of events ``name`` of turn ``turn``: Ralph's own rows say the
#   iteration they are of.
def _reported(turn: Path, name: str) -> bool:
    for line in (anchored.read_bytes(turn, f"{STATE}/{name}", MOST) or b"").split(b"\n"):
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(row, dict) and "topic" in row and "iteration" not in row:
            return True
    return False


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


KIND = project_home.Kind(STATE, only_data, worked)
