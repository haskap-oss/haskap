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
from pathlib import Path

from harness.runtime import anchored

ENTRY, RUNS = "shinka-evolve", "evolutions"
BY_PROJECT = (RUNS,)
SCORED, SEVERAL = ".scored", "several"
# What of a task folder ShinkaEvolve is not given (shim/haskap_shinka_run.py), and the best program it writes there.
LEFT_OUT, BEST = (".git", "results*", "__pycache__"), "evolved.*"
FILES = 1_000_000


# Returns: What tells task folder ``folder`` as it is now from itself changed.
def state(folder: Path) -> str:
    from harness.platform import native

    def counts(rel: str) -> bool:
        return not fnmatch.fnmatch(rel, BEST) and not any(
            fnmatch.fnmatch(part, out) for part in rel.split("/") for out in LEFT_OUT)

    said = native.part("kept_copies").snapshot(Path(folder), FILES)
    return hashlib.sha256(json.dumps(sorted((rel, of) for rel, of in said.items() if counts(rel))).encode(
        "utf-8", "surrogatepass")).hexdigest()


# Notes that the run ``name`` in ``place`` scores programs with the task folder in state ``now``; ``again``: it goes on from
#   what is there. Returns: Whether all its scores are of that state.
def scored(place: Path, name: str, now: str, again: bool) -> bool:
    try:
        had = (anchored.read_bytes(place, f"{name}{SCORED}", 100) or b"").decode("ascii", "replace") if again else now
    except OSError:
        had = ""
    anchored.put_bytes(place, f"{name}{SCORED}", (now if had == now else SEVERAL).encode(), mode=0o600)
    return had == now
