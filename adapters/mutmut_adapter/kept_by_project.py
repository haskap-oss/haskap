# adapters/mutmut_adapter/kept_by_project.py
# Purpose: mutmut's results of a project, kept under the project's name (adapters/_shared/project_home.py), so its next run
#   tests again only what changed and "apply" and "browse" find the mutants it listed. Kept are its records alone: what
#   came of each mutant (a .meta file for each source file, by the digest of each function) and its tests' times and what
#   each covers (STATS). The mutated code itself, which the tests import and "apply" writes from, is never kept: a test of
#   an earlier run could have changed it, and the code may be another by now; mutmut makes it anew from the source
#   (shim/haskap_mutmut.py). The records are read for their form, both ways, as the tests can write there.
#   Two runs at once each work with their own; as one ends its records take the place of those kept, which still say what
#   came of a mutant this run did not test, where the function is the same.
# Used by: harness.entries.pack_kept, adapters/mutmut_adapter/runner.py, tests/entries/test_kept_by_name.py.

from __future__ import annotations

import json
import os
from pathlib import Path

from harness.runtime import anchored, file_lock

ENTRY, RESULTS = "mutmut", "mutants"
BY_PROJECT = (RESULTS,)
META, STATS, LOCK = ".meta", "mutmut-stats.json", "results.lock"
# The longest record that is read, in bytes, how many there may be, and how deep in folders.
MOST, FILES, DEEP = 64 << 20, 50_000, 40
CODES = "exit_code_by_key"


def _number(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def _texts(x) -> bool:
    return isinstance(x, list) and all(isinstance(t, str) for t in x)


def _maybe(kind):
    return lambda x: x is None or isinstance(x, kind) and not isinstance(x, bool)


def _named(of):
    return lambda x: isinstance(x, dict) and all(of(v) for v in x.values())


# What mutmut 3.8.1 writes in a record (mutation/data.py, stats.py): a check of each of its parts, and those it needs.
_META = {CODES: _named(_maybe(int)), "hash_by_function_name": _named(lambda x: isinstance(x, str)),
         "type_check_error_by_key": _named(_maybe(str)), "durations_by_key": _named(_number),
         "estimated_durations_by_key": _named(_number)}
_STATS = {"tests_by_mangled_function_name": _named(_texts), "duration_by_test": _named(_number),
          "stats_time": _maybe((int, float)),
          "function_hashes": _named(lambda x: isinstance(x, str)), "function_dependencies": _named(_texts),
          "config_fingerprint": lambda x: isinstance(x, dict), "watched_file_hashes": lambda x: isinstance(x, dict),
          "git_commit": _maybe(str)}


# Returns: The record ``rel`` of those in folder ``at`` of ``root``, None for one that is missing or not as mutmut writes it.
def _record(root: Path, at: str, rel: str) -> dict | None:
    try:
        data = anchored.read_bytes(root, f"{at}/{rel}", MOST + 1)
        doc = json.loads(data) if data is not None and len(data) <= MOST else None
    except (OSError, ValueError, RecursionError):
        return None
    form = _STATS if rel == STATS else _META
    return doc if isinstance(doc, dict) and set(doc) == set(form) and all(f(doc[k]) for k, f in form.items()) else None


# Returns: The places of the records in folder ``at`` of ``root``, no link gone through.
def records(root: Path, at: str) -> list[str]:
    from harness.entries import pack_kept

    out, todo = [], [("", 0)]
    while todo and len(out) < FILES:
        rel, deep = todo.pop()
        for name in sorted(pack_kept.names(root, f"{at}/{rel}".rstrip("/"))):
            one = f"{rel}/{name}" if rel else name
            if one == STATS or name.endswith(META):
                out.append(one)
            elif deep < DEEP:       # (A file has no names in it.)
                todo.append((one, deep + 1))
    return out


# Puts the records in ``kept``, the project's folder, in the mutants folder of ``project``, a run's own copy of the project,
#   for each source file that is there. Returns: how many files' there were.
def given(kept: Path, project: Path) -> int:
    n = 0
    for rel in records(kept.parent, kept.name):
        if rel != STATS and not (project / rel.removesuffix(META)).is_file():
            continue
        doc = _record(kept.parent, kept.name, rel)
        if doc is not None:
            anchored.put_bytes(project, f"{RESULTS}/{rel}", json.dumps(doc).encode())
            n += rel != STATS
    return n


# Keeps the records of the run that worked in ``project``, a folder in ``scratch``, in ``kept``, in place of those there.
# Errors: OSError when they cannot be written.
def brought(scratch: Path, project: str, kept: Path) -> None:
    fd = anchored.lock_file(kept, LOCK)
    try:
        file_lock.flock(fd, file_lock.LOCK_EX)
        for rel in records(scratch, f"{project}/{RESULTS}"):
            doc = _record(scratch, f"{project}/{RESULTS}", rel)
            if doc is None:
                continue
            had = _record(kept.parent, kept.name, rel) if rel != STATS else None
            if had is not None:
                _also(doc, had)
            anchored.put_bytes(kept, rel, json.dumps(doc).encode(), mode=0o600)
    finally:
        os.close(fd)


# Has record ``doc`` say what ``had``, an earlier one of the same source file, says of each mutant it has no result of, where
#   its function is the same in both.
def _also(doc: dict, had: dict) -> None:
    names, before = doc["hash_by_function_name"], had["hash_by_function_name"]
    for key, code in doc[CODES].items():
        # (src.calc.x_add__mutmut_1: a mutant of function x_add.)
        function = key.partition("__mutmut_")[0].rpartition(".")[2]
        if code is None and had[CODES].get(key) is not None and names.get(function, "") == before.get(function):
            doc[CODES][key] = had[CODES][key]
            for part in ("durations_by_key", "estimated_durations_by_key", "type_check_error_by_key"):
                if key in had[part]:
                    doc[part][key] = had[part][key]
