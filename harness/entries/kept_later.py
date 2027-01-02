# harness/entries/kept_later.py
# Purpose: What a run would have left for the entry's next one (Runner.keep), kept as that next one begins, where Haskap
#   itself was killed, or the computer went off, before the run was over: each run notes as its program starts what its
#   adapter needs to know of it, and takes the note back when it is over.
# Used by: harness.entries.run, tests/entries/test_kept_later.py.

from __future__ import annotations

import contextlib
import os
import time
from pathlib import Path

from harness.entries import left_over, run_links
from harness.entries.contract import RunContext

KIND = "runs-to-keep"
# {a run's own folder: its note}, of the runs of this process.
_HELD: dict[str, left_over.Note] = {}


# The program of run ``ctx`` is about to start, here. (Nothing secret is noted: its grant ends with Haskap.)
def begins(ctx: RunContext, runner) -> None:
    if not callable(getattr(runner, "keep", None)) or ctx.compute != "local":
        return
    what = {"entry": ctx.entry.id, "point": ctx.entry_point.id, "install_dir": str(ctx.install_dir), "workspace": str(ctx.workspace),
            "outputs_dir": str(ctx.outputs_dir), "scratch": str(ctx.scratch), "inputs": {k: str(p) for k, p in ctx.inputs.items()},
            "connection": ctx.connection, "model": ctx.model, "pack": ctx.pack, "project": ctx.project,
            "project_before": list(ctx.project_before), "at": time.time(),
            "capabilities": None if ctx.capabilities is None else sorted(ctx.capabilities)}
    with contextlib.suppress(OSError):
        _HELD[os.path.realpath(ctx.scratch)] = left_over.note(KIND, what)


# The run in ``scratch`` is over: what it left is kept, or said not to be.
def over(scratch: Path) -> None:
    if (one := _HELD.pop(os.path.realpath(scratch), None)) is not None:
        one.done()


# Before a run of ``entry`` is prepared: has ``keep`` (runner, ctx -> (words, whether it is still at it)) put away what those
#   of its runs left that were cut off, each once, then ``ended`` (runner, ctx) clear up after them.
# Returns: What the person is told of each.
def before(entry, runner, keep, ended) -> list[str]:
    told = []
    for one in left_over.gone(KIND) if callable(getattr(runner, "keep", None)) else ():
        if one.what.get("entry") != entry.id or one.path in {n.path for n in _HELD.values()}:
            continue
        ctx = _context(entry, one.what)
        if ctx is None or not ctx.scratch.is_dir():
            one.done()
            continue
        try:
            # (Nobody did when its program ended. No keep goes through a link that Haskap made there.)
            run_links.take(ctx.scratch, ctx.outputs_dir, [ctx.scratch, ctx.outputs_dir])
            words, late = keep(runner, ctx)
        except OSError as exc:
            words, late = f"What it left may not be kept: {exc}", False
        ended(runner, ctx, wait=not late)
        one.done()
        if words:
            told.append(f"A run of {entry.manifest.name}{_when(one.what)} was cut off when Haskap ended. {words}")
    return told


# Returns: The run that the note ``what`` is of, as its adapter is told of one; None for one that cannot be read.
def _context(entry, what: dict):
    point = next((p for p in entry.manifest.entry_points if p.id == what.get("point")), None)
    if point is None:
        return None
    try:
        return RunContext(
            entry=entry, entry_point=point, **{k: Path(what[k]) for k in ("install_dir", "workspace", "outputs_dir", "scratch")},
            inputs={str(k): Path(p) for k, p in what["inputs"].items()}, connection=str(what["connection"]), model=str(what["model"]),
            proxy_port=0, proxy_token="", pack=str(what["pack"]), project=str(what["project"]),
            project_before=tuple(map(str, what["project_before"])),
            capabilities=None if what["capabilities"] is None else frozenset(what["capabilities"]))
    except (KeyError, TypeError, AttributeError):
        return None


def _when(what: dict) -> str:
    try:
        return time.strftime(" of %Y-%m-%d %H:%M", time.localtime(float(what["at"])))
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return ""
