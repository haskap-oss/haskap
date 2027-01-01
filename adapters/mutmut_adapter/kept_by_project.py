# adapters/mutmut_adapter/kept_by_project.py
# Purpose: mutmut's results of a project, kept under the project's name (adapters/_shared/project_home.py), so "apply" and
#   "browse" find the mutants its last score listed. A score itself begins anew each time: what came of a mutant says
#   something of the tests, the configuration and every other file as they were then, and mutmut goes on from a result as
#   long as the function alone is the same. So the results are of one state of the project, told by the content of all its
#   files (``state``, worked out here, never by the run), and "apply" and "browse" say of which (``told``). Kept are
#   mutmut's records alone: what came of each mutant (a .meta file for each source file, by the digest of each function)
#   and its tests' times and what each covers (STATS). The mutated code itself, which the tests import and "apply" writes
#   from, is never kept: a test of an earlier run could have changed it, and the code may be another by now; mutmut makes
#   it anew from the source (shim/haskap_mutmut.py). The records are read for their form, both ways, as the tests can
#   write there.
#   Each run that keeps some writes them in a folder of its own, which LAST then names, and the one before is taken away.
#   Of the same state, what an earlier run found of a mutant that this one did not test stays. They are read in Haskap's
#   own process, so what is read of them is bounded, one and all, and no lock is held meanwhile.
# Used by: harness.entries.pack_kept, adapters/mutmut_adapter/runner.py, tests/entries/test_kept_by_name.py.

from __future__ import annotations

import json
import os
import re
import secrets
import time
from datetime import UTC, datetime
from pathlib import Path

from harness.runtime import anchored, file_lock

ENTRY, RESULTS = "mutmut", "mutants"
BY_PROJECT = (RESULTS,)
META, STATS, LOCK = ".meta", "mutmut-stats.json", "results.lock"
# Which folder holds the results, of which state of the project, and when the score ended.
LAST, FOLDER = "last.json", re.compile(r"[0-9a-f]{16}")
# The most files that are looked at to tell a state; a project with more has none that is known again.
STATE_FILES = 1_000_000
# How long a folder that LAST does not name may be one another run is writing, in seconds.
WRITING_S = 24 * 3600
# The longest record that is read, in bytes (read, one is some 20 times as large at most), and the one of all tests; how
# much is read of all of them; how many there may be, how many names are looked at for them, and how deep in folders.
MOST, MOST_STATS, ALL = 4 << 20, 16 << 20, 256 << 20
FILES, NAMES, DEEP = 50_000, 500_000, 40
# How often the results are put together again when another run kept some meanwhile.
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


# Returns: What tells the project in ``workspace`` as it is now from itself with any file added, changed or gone.
def state(workspace: Path) -> str:
    from harness.platform import native

    return native.part("kept_copies").mark(Path(workspace), STATE_FILES)


# Returns: (the folder in ``kept`` that holds the results, the state they are of, when their score ended), None for none.
def _last(kept: Path) -> tuple[str, str, str] | None:
    try:
        doc = json.loads(anchored.read_bytes(kept, LAST, 4096) or b"null")
        folder, of, at = (doc[k] for k in ("folder", "state", "at"))
        datetime.fromisoformat(at)
    except (OSError, ValueError, TypeError, KeyError):
        return None
    return (folder, of, at) if isinstance(folder, str) and FOLDER.fullmatch(folder) and isinstance(of, str) else None


# Returns: What "apply" and "browse" say of the results in ``kept`` they go by, on a project that is in state ``now``.
def told(kept: Path, now: str) -> str:
    had = _last(kept)
    if had is None:
        return ""
    return f"The results are of the score of {datetime.fromisoformat(had[2]).astimezone(UTC):%Y-%m-%d %H:%M} UTC" + (
        "." if had[1] == now else "; the project has changed since.")


# Puts the records in ``kept``, the project's folder, in the mutants folder of ``project``, a run's own copy of the project,
#   for each source file that is there. Returns: how many files' there were.
def given(kept: Path, project: Path) -> int:
    for _ in range(TRIES):
        n, left, had = 0, _Left(), _last(kept)
        anchored.remove(project, RESULTS)
        for rel in records(kept, had[0]) if had is not None else ():
            if rel != STATS and not (project / rel.removesuffix(META)).is_file():
                continue
            doc = _record(kept, had[0], rel, left)
            if doc is not None:
                anchored.put_bytes(project, f"{RESULTS}/{rel}", json.dumps(doc).encode())
                n += rel != STATS
        if _last(kept) == had:
            return n
    return 0


# Keeps in ``kept`` the records of the run that worked in ``project``, a folder in ``scratch``, on the project in state ``of``.
#   ``scored``: it was a score, whose results take the place of those of another state once one mutant of it was tested;
#   else they are kept only where those there are of the same state.
# Errors: OSError when they cannot be written.
def brought(scratch: Path, project: str, kept: Path, of: str, scored: bool) -> None:
    for _ in range(TRIES):
        last = _last(kept)
        had = last if last is not None and last[1] == of else None
        if had is None and not scored:
            return
        folder = secrets.token_hex(8)
        try:
            if not _written(scratch, project, kept, folder, had[0] if had is not None else ""):
                return
            now = {"folder": folder, "state": of, "at": datetime.now(UTC).isoformat(timespec="seconds")
                   if scored or had is None else had[2]}
            if _told_as_last(kept, now, last):
                folder = ""
                return
        finally:
            if folder:
                anchored.remove(kept, folder)


# Writes the records the run left in folder ``folder`` of ``kept``, with what those in its folder ``had`` say of other mutants.
#   Returns: whether any mutant was tested.
def _written(scratch: Path, project: str, kept: Path, folder: str, had: str) -> bool:
    left, before, done, some = _Left(), _Left(), set(), False
    anchored.folder(kept, folder, mode=0o700)
    for rel in records(scratch, f"{project}/{RESULTS}"):
        doc = _record(scratch, f"{project}/{RESULTS}", rel, left)
        if doc is None:
            continue
        was = _record(kept, had, rel, before) if had and rel != STATS else None
        most, data = MOST_STATS if rel == STATS else MOST, json.dumps(doc).encode()
        if was is not None and len(both := json.dumps(_also(doc, was)).encode()) <= most:
            data = both
        if len(data) <= most:
            anchored.put_bytes(kept, f"{folder}/{rel}", data, mode=0o600)
            done.add(rel)
            some = some or rel != STATS and any(code is not None for code in doc[CODES].values())
    if some and had:
        for rel in records(kept, had):
            if rel not in done and (was := _record(kept, had, rel, before)) is not None:
                anchored.put_bytes(kept, f"{folder}/{rel}", json.dumps(was).encode(), mode=0o600)
    return some


# Has LAST say ``now``, and takes the folder of ``last``, what it said, away. Returns: False where it says something else by now.
def _told_as_last(kept: Path, now: dict, last: tuple | None) -> bool:
    fd = anchored.lock_file(kept, LOCK)
    try:
        file_lock.flock(fd, file_lock.LOCK_EX)
        if _last(kept) != last:
            return False
        anchored.put_bytes(kept, LAST, json.dumps(now).encode(), mode=0o600)
    finally:
        os.close(fd)
    for name in anchored.names_in(kept.parent, kept.name):
        if name in (LAST, LOCK, now["folder"]):
            continue
        try:
            with anchored.parent_of(kept, name) as (d, one):
                old = time.time() - anchored.lstat_at(d, one).st_mtime > WRITING_S
        except OSError:
            continue
        # (Another run may be writing its own.)
        if old or last is not None and name == last[0] or not FOLDER.fullmatch(name):
            anchored.remove(kept, name)
    return True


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
