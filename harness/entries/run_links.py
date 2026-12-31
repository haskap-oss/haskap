# harness/entries/run_links.py
# Purpose: The links an entry's program leaves in its run's own folders (its scratch, its outputs), where Haskap
#   and the adapters write and read by name. While they do, no link of the program's leads out of there: each is
#   taken away, before a step that was cut off (or waited for its allowance) runs again in the folders it had, and
#   once its program has ended. What was taken is kept beside the scratch, where no sandbox reaches it, and
#   given back when the step goes on: right before its program starts, when Haskap has written all it writes.
#   So its environment still has its interpreter, and its link into the working copy still leads there.
# Used by: harness.entries.run, tests/entries/test_run_entry.py.
#
# Not given back: a link to what only the sandbox had (its own /tmp and /run, new at every start, so the link
# would lead to nothing), one out of what the step is given now, and one whose place something else has taken.

from __future__ import annotations

import contextlib
import json
import os
from collections.abc import Iterable
from pathlib import Path

from harness.platform import native
from harness.runtime import anchored

_RULES = native.part("run_links")

# The most links kept for a step: their record stays in memory for a moment.
MOST = 20_000
# How often links given back are looked at again (one can lead through another) before all of them go.
ROUNDS = 8


# Returns: The record of the links taken from the run whose scratch is ``scratch``.
def record(scratch: Path) -> Path:
    scratch = Path(scratch)
    return Path(os.path.realpath(scratch.parent)) / f"{scratch.name}.links.json"


# Returns: What the record says: {"scratch/<path>" or "outputs/<path>": where it led}.
def _kept(scratch: Path) -> dict[str, str]:
    try:
        rows = json.loads(anchored.read_bytes(record(scratch).parent, record(scratch).name) or b"{}")
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in rows.items() if isinstance(v, str)} if isinstance(rows, dict) else {}


# Returns: The links in ``scratch`` now, for take's ``known``. Errors: OSError.
def now(scratch: Path):
    return _RULES.now(scratch)


# Takes from each folder of ``of`` (``scratch``, ``outputs``, or both) every pipe, and every link that leads out of
#   all of them, but those of ``known`` that are as they were; the links are added to the record.
# Errors: OSError when one could not be taken away: nothing may be written or read there by name then.
def take(scratch: Path, outputs: Path, of: Iterable[Path], known=None) -> None:
    of = [Path(p) for p in of]
    tops = {"scratch": Path(scratch), "outputs": Path(outputs)}
    rows = {}
    for path, to in _RULES.cut(of, of, known):
        name = next(n for n, top in tops.items() if top in of and path.is_relative_to(top))
        if to is not None:
            rows[f"{name}/{path.relative_to(tops[name]).as_posix()}"] = os.fspath(to)
    if rows:
        rows = dict(list({**_kept(scratch), **rows}.items())[-MOST:])
        anchored.put_bytes(record(scratch).parent, record(scratch).name, json.dumps(rows).encode(), mode=0o600)


# Puts back each link of the record that leads into one of ``places`` (what this start's sandbox is given) or to a
#   program of the system's, where nothing is now and no folder on the way is a link; the record is then done with.
def give_back(scratch: Path, outputs: Path, places: Iterable[Path]) -> None:
    rows, tops = _kept(scratch), {"scratch": Path(scratch), "outputs": Path(outputs)}
    made: dict[Path, tuple[Path, str]] = {}
    for at, to in rows.items():
        name, _, rel = at.partition("/")
        with contextlib.suppress(OSError, ValueError, KeyError), anchored.parent_of(tops[name], rel) as (d, last):
            anchored.symlink_at(d, last, to)
            made[tops[name] / rel] = (tops[name], rel)
    places = [Path(p) for p in places]
    for left in range(ROUNDS, 0, -1):
        out = _RULES.astray(list(made), places)
        if not out:
            break
        for path in out if left > 1 else list(made):
            anchored.unlink(*made.pop(path))
    with contextlib.suppress(OSError):
        record(scratch).unlink(missing_ok=True)
