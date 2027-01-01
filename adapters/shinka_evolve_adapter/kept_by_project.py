# adapters/shinka_evolve_adapter/kept_by_project.py
# Purpose: ShinkaEvolve's runs of a project (each one's programs, scores and database), kept under the project's name
#   (adapters/_shared/project_home.py): RUNS, a folder for each task folder of the project, a folder in it for each run,
#   which its viewer shows and a later run goes on from ("resume:"). A run is given its own alone. The programs a model
#   wrote could write in it, and ShinkaEvolve loads one file there as Python objects, in the process that has the run's
#   model grant: how well each model did. shim/haskap_shinka_run.py looks at that file first (plain_numbers).
#   Each program's score is of the evaluator as it was when it was scored, and ShinkaEvolve never scores one again: beside
#   each run is noted the state of the task folder its scores are of (SCORED), so that one that goes on with another says so.
# Used by: harness.entries.pack_kept, adapters/shinka_evolve_adapter/runner.py, tests/entries/test_kept_by_name.py.

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import stat
from pathlib import Path

from harness.runtime import anchored

ENTRY, RUNS = "shinka-evolve", "evolutions"
BY_PROJECT = (RUNS,)
SCORED, SEVERAL = ".scored", "several"
# What of a task folder ShinkaEvolve is not given (shim/haskap_shinka_run.py), and the best program it writes at the top there.
LEFT_OUT, BEST = (".git", "results*", "__pycache__"), "evolved.*"
FILES = 1_000_000


# Returns: What tells task folder ``folder`` as it is now from itself changed. ShinkaEvolve is given what a link in it leads to,
#   so that counts too: each place once, FILES in all, and only in that folder or ``workspace`` (its sandbox has no other).
def state(folder: Path, workspace: Path) -> str:
    from harness.platform import native

    roots = [Path(os.path.realpath(p)) for p in (folder, workspace)]
    said, links, seen, left = [], [], set(), FILES

    def counts(rel: str, top: bool) -> bool:
        return not (top and "/" not in rel and fnmatch.fnmatch(rel, BEST)) and not any(
            fnmatch.fnmatch(part, out) for part in rel.split("/") for out in LEFT_OUT)

    def look(at: Path, *where: str) -> None:
        nonlocal left
        found = native.part("kept_copies").snapshot(at, left)
        left -= len(found)
        seen.add(at)
        # (That does not tell of a link to a folder.)
        todo = [""]
        while todo and left > 0:
            left, rel = left - 1, todo.pop()
            try:
                with anchored.parent_of(at, f"{rel}x") as (d, _):
                    there = [(f"{rel}{name}", anchored.lstat_at(d, name).st_mode) for name in anchored.names_at(d)]
            except OSError:
                continue
            todo += [f"{p}/" for p, mode in there if stat.S_ISDIR(mode) and counts(p, False)]
            found.update((p, "link:") for p, mode in there if stat.S_ISLNK(mode) and p not in found)
        for rel, of in found.items():
            if counts(rel, at == roots[0]):
                said.append((*where, rel, of))
                if of.startswith("link:"):
                    links.append(at / rel)

    look(roots[0])
    while links and left > 0:
        left -= 1
        try:
            to = Path(os.path.realpath(links.pop(), strict=True))
        except OSError:         # (It leads nowhere, or to itself.)
            continue
        of = next((n for n, root in enumerate(roots) if to.is_relative_to(root)), None)
        if of is None or any(p in seen and counts(to.relative_to(p).as_posix(), p == roots[0]) for p in (to, *to.parents)):
            continue
        where = (str(of), to.relative_to(roots[of]).as_posix())
        if to.is_dir():
            look(to, *where)
            continue
        seen.add(to)
        try:
            said.append((*where, anchored.digest(roots[of], where[1])))
        except OSError:         # (A pipe, or none of the person's to read.)
            said.append((*where, "special"))
    return hashlib.sha256(json.dumps(sorted(said)).encode("utf-8", "surrogatepass")).hexdigest()


# Notes that the run ``name`` in ``place`` scores programs with the task folder in state ``now``; ``again``: it goes on from
#   what is there. Returns: Whether all its scores are of that state.
def scored(place: Path, name: str, now: str, again: bool) -> bool:
    try:
        had = (anchored.read_bytes(place, f"{name}{SCORED}", 100) or b"").decode("ascii", "replace") if again else now
    except OSError:
        had = ""
    anchored.put_bytes(place, f"{name}{SCORED}", (now if had == now else SEVERAL).encode(), mode=0o600)
    return had == now
