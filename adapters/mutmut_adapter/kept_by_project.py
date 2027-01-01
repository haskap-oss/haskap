# adapters/mutmut_adapter/kept_by_project.py
# Purpose: mutmut's results of a project, kept under the project's name (adapters/_shared/project_home.py), so its next run
#   tests again only what changed and "apply" and "browse" find the mutants it listed. Kept are its records alone: what
#   came of each mutant (a .meta file for each source file, by the digest of each function) and its tests' times and what
#   each covers (STATS). The mutated code itself, which the tests import and "apply" writes from, is never kept: a test of
#   an earlier run could have changed it, and the code may be another by now; mutmut makes it anew from the source
#   (shim/haskap_mutmut.py). The records are read for their form, both ways, as the tests can write there.
#   Two runs at once each work with their own; as one ends its records take the place of those kept, which still say what
#   came of a mutant this run did not test, where the function is the same. They are read in Haskap's own process, so what
#   is read of them is bounded, one and all, and no lock is held meanwhile.
# Used by: harness.entries.pack_kept, adapters/mutmut_adapter/runner.py, tests/entries/test_kept_by_name.py.

from __future__ import annotations

import json
import os
from pathlib import Path

from harness.runtime import anchored, file_lock

ENTRY, RESULTS = "mutmut", "mutants"
BY_PROJECT = (RESULTS,)
META, STATS, LOCK = ".meta", "mutmut-stats.json", "results.lock"
# The longest record that is read, in bytes (read, one is some 20 times as large at most), and the one of all tests; how
# much is read of all of them; how many there may be, how many names are looked at for them, and how deep in folders.
MOST, MOST_STATS, ALL = 4 << 20, 16 << 20, 256 << 20
FILES, NAMES, DEEP = 50_000, 500_000, 40
# How often a record is put together again when another run wrote the kept one meanwhile.
TRIES = 20
CODES, TIMES = "exit_code_by_key", ("durations_by_key", "estimated_durations_by_key", "type_check_error_by_key")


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


# What may still be read of a run's records, or of those kept, in bytes.
class _Left:

    def __init__(self) -> None:
        self.bytes = ALL


# Returns: The record ``rel`` of those in folder ``at`` of ``root``, None for one that is missing, not as mutmut writes it,
#   too large, one file with another name too, or past what ``left`` allows.
def _record(root: Path, at: str, rel: str, left: _Left) -> dict | None:
    most = MOST_STATS if rel == STATS else MOST
    try:
        with anchored.opened(root, f"{at}/{rel}") as f:
            st = os.fstat(f.fileno())
            if st.st_nlink != 1 or st.st_size > min(most, left.bytes):
                return None
            left.bytes -= st.st_size
            data = f.read(st.st_size + 1)
        doc = json.loads(data) if len(data) <= st.st_size else None
    except (OSError, ValueError, RecursionError):
        return None
    form = _STATS if rel == STATS else _META
    return doc if isinstance(doc, dict) and set(doc) == set(form) and all(f(doc[k]) for k, f in form.items()) else None


# Returns: The places of the records in folder ``at`` of ``root``, no link gone through.
def records(root: Path, at: str) -> list[str]:
    from harness.entries import pack_kept

    out, todo, seen = [], [("", 0)], 0
    while todo and len(out) < FILES and seen < NAMES:
        rel, deep = todo.pop()
        for name in sorted(pack_kept.names(root, f"{at}/{rel}".rstrip("/"))):
            seen += 1
            one = f"{rel}/{name}" if rel else name
            if one == STATS or name.endswith(META):
                out.append(one)
            elif deep < DEEP:       # (A file has no names in it.)
                todo.append((one, deep + 1))
    return out[:FILES]


# Puts the records in ``kept``, the project's folder, in the mutants folder of ``project``, a run's own copy of the project,
#   for each source file that is there. Returns: how many files' there were.
def given(kept: Path, project: Path) -> int:
    n, left = 0, _Left()
    for rel in records(kept.parent, kept.name):
        if rel != STATS and not (project / rel.removesuffix(META)).is_file():
            continue
        doc = _record(kept.parent, kept.name, rel, left)
        if doc is not None:
            anchored.put_bytes(project, f"{RESULTS}/{rel}", json.dumps(doc).encode())
            n += rel != STATS
    return n


# Keeps the records of the run that worked in ``project``, a folder in ``scratch``, in ``kept``, in place of those there.
# Errors: OSError when they cannot be written.
def brought(scratch: Path, project: str, kept: Path) -> None:
    left, before = _Left(), _Left()
    for rel in records(scratch, f"{project}/{RESULTS}"):
        doc = _record(scratch, f"{project}/{RESULTS}", rel, left)
        if doc is not None:
            _keep(kept, rel, doc, before)


# Keeps record ``doc`` as ``rel`` in ``kept``, with what the one there says of the mutants it has no result of. Where that
#   one is past what ``left`` allows, or the two together are more than is read of one, it stays as it is.
def _keep(kept: Path, rel: str, doc: dict, left: _Left) -> None:
    for _ in range(TRIES):
        # (Read and put together with no lock held; it is written only while the one read is still there.)
        was = _mark(kept, rel)
        if was and rel != STATS and was[1] > left.bytes:
            return
        had = _record(kept.parent, kept.name, rel, left) if was and rel != STATS else None
        data = json.dumps(_also(doc, had) if had is not None else doc).encode()
        if len(data) > (MOST_STATS if rel == STATS else MOST):
            return
        fd = anchored.lock_file(kept, LOCK)
        try:
            file_lock.flock(fd, file_lock.LOCK_EX)
            if _mark(kept, rel) == was:
                anchored.put_bytes(kept, rel, data, mode=0o600)
                return
        finally:
            os.close(fd)


# Returns: Which file is at ``rel`` in ``kept`` now (each one written is a new one), None for none.
def _mark(kept: Path, rel: str) -> tuple | None:
    try:
        with anchored.parent_of(kept, rel) as (d, name):
            st = anchored.lstat_at(d, name)
    except OSError:
        return None
    return st.st_ino, st.st_size, st.st_mtime_ns


# Returns: Record ``doc`` with what ``had``, an earlier one of the same source file, says of each mutant it has no result of,
#   where its function is the same in both.
def _also(doc: dict, had: dict) -> dict:
    out = {**doc, **{part: dict(doc[part]) for part in (CODES, *TIMES)}}
    names, before = doc["hash_by_function_name"], had["hash_by_function_name"]
    for key, code in doc[CODES].items():
        # (src.calc.x_add__mutmut_1: a mutant of function x_add.)
        function = key.partition("__mutmut_")[0].rpartition(".")[2]
        if code is None and had[CODES].get(key) is not None and names.get(function, "") == before.get(function):
            out[CODES][key] = had[CODES][key]
            for part in TIMES:
                if key in had[part]:
                    out[part][key] = had[part][key]
    return out
