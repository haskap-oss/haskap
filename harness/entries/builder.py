# harness/entries/builder.py
# Purpose: A catalog entry as a run's builder. A build state that names an entry has the
#   entry make the change, in the same worktree a builder would work in; everything around
#   the builder's turn stays Haskap's and unchanged: the worktree, the commit, the tests,
#   the regression check, the Build event, the reviews by another model family, the gate
#   and approval. Only the turn itself is the entry's (harness.agents.sdk_stages calls
#   ``build_turn`` where it would start the builder's conversation).
# Used by: harness.loop.calls (sets ENTRY_BUILD for a build that names an entry),
#   harness.agents.sdk_stages (the build stage), tests/entries.
#
# Importing this module imports nothing else of the catalog: an ordinary build only reads
# ENTRY_BUILD, so it never depends on the entries being present.

from __future__ import annotations

import asyncio
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path


# The entry a build's turn is made by, set around the build stage for a build state that
# names one.
@dataclass(frozen=True)
class EntryBuild:
    entry: str
    entry_point: str


ENTRY_BUILD: ContextVar[EntryBuild | None] = ContextVar("haskap_entry_build", default=None)


class EntryBuildFailed(RuntimeError):
    pass


# Runs the build's entry in ``workspace`` (the builder's worktree) with ``message`` (the
# builder's brief) as its task, on ``model`` (the builder's model: its route is the
# model's provider), recording on ``audit``. Cancelled (a Stop, an interrupt): the entry is
# stopped first, then the cancellation goes on.
# Returns: The builder's answer (BuilderOut): implemented when the entry completed; not
#   implemented, with why, when it failed or stopped. Whatever it changed is in the
#   worktree either way, for the build stage to commit and check.
# Errors: EntryBuildFailed when the entry could not be started at all.
async def build_turn(eb: EntryBuild, *, ticket, message: str, workspace: Path, model: str,
                     round_no: int, builder_id: str, run_dir: Path, audit, config):
    from harness import providers
    from harness.agents.schemas import BuilderOut
    from harness.entries import run as entry_run
    from harness.entries import step

    a = providers.adapter_of(model)
    route = a.id if a is not None else ""
    folder = Path(run_dir) / step.ENTRIES_DIR / f"{builder_id}-r{round_no}"
    controls = entry_run.Controls()
    fut = asyncio.ensure_future(asyncio.to_thread(
        step.run_in, run_dir=Path(run_dir), folder=folder, entry=eb.entry,
        entry_point=eb.entry_point, workspace=Path(workspace), task_text=message,
        route=route, model=model, config=config, ticket_id=ticket.id,
        state=f"build:{builder_id}:r{round_no}", record=audit.record, goal=ticket.problem,
        controls=controls, stage="build", builder_id=builder_id))
    try:
        rec = await asyncio.shield(fut)
    except asyncio.CancelledError:
        controls.stop.set()
        await asyncio.wait({fut})
        raise
    if rec.get("blocker"):
        raise EntryBuildFailed(str(rec.get("detail") or "the entry could not be started"))
    if rec["status"] == "completed":
        return BuilderOut(implemented=True,
                          what_changed=rec.get("detail") or f"Changes made by {eb.entry}.")
    return BuilderOut(implemented=False,
                      what_changed=f"{eb.entry} did not complete ({rec['status']}): "
                                   + str(rec.get("detail") or "")[:2000])
