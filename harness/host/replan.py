# harness/host/replan.py
# Purpose: Changes a run's plan part way: from its workflow (haskap-host/1, as data), the step that
#   just ended and what was to come next, a new workflow and the step the run now goes to. A step can
#   be put in, left out, done again, split into routes that run at the same time, or told to do
#   something else. What has run is never changed: a
#   finished step's results stay, and only a step still to run is left out or changed (doing one
#   again runs it once more, with why added to its task).
# Used by: harness.ui.run_changes (a change Haskap proposes while it drives a run, applied by the
#   approval mode or the person), tests/host/test_replan.py.
#
# A change: {"kind": "add", "node" (a host workflow node, as data), "after" (a step still to run;
# "" or one that has run: right now)} | {"kind": "drop", "step"} | {"kind": "redo", "step" (one that has run),
# "note"} | {"kind": "change", "step", "does"?, "model"?} | {"kind": "split", "step" (one still to
# run), "routes": [{"title", "nodes" (its steps, in order)}]}. The goal, the checks at the end and the
# person's decision are no step's, so no change reaches them. After a step of a route whose others
# still run (``path``), only that route's own steps can change.

from __future__ import annotations

from harness.host import workflow as hw
from harness.platform import native

_native = native.part("replan")
KINDS = ("add", "drop", "redo", "change", "split")
# The nodes that do the plan's work (a check, a decision and an end are not the plan's steps).
WORK = ("entry", "agent", "extracted")


class ReplanError(ValueError):
    """A change that cannot be made, in plain words."""


# Returns: The step (or end) workflow ``wf`` goes on to from ``nid`` when it went well.
def onward(wf: dict, nid: str) -> str:
    return _native.onward(wf, nid)


# Returns: ``wf``'s steps still to run after those that have run, in the order they
#   would run from ``nxt``: their ids.
def remaining(wf: dict, nxt: str) -> list[str]:
    return _native.remaining(wf, nxt)


# Returns: How long workflow ``wf`` takes from its start when each step takes ``seconds``, its routes at the same time
#   or, ``in_a_row``, one after another (harness.host.step_time.total).
def total(wf: dict, seconds: dict[str, float], *, in_a_row: bool = False) -> float:
    return _native.total(wf, seconds, in_a_row)


# Returns: The routes and teams each step of ``wf`` is in (harness.host.workflow.routes_of); none for one that is
#   no workflow.
def _routes(wf: dict) -> dict:
    try:
        return hw.routes_of(hw.HostWorkflow.model_validate(wf))
    except ValueError:
        return {}


# Returns: The ids of the steps of the route ``path`` names ([its routes node, its id]) in ``wf``.
def route_steps(wf: dict, path) -> list[str]:
    parsed = hw.HostWorkflow.model_validate(wf)
    node = parsed.node(path[0])
    route = next((r for r in hw.parts_of(node) if r.id == path[1]), None) if node else None
    return hw.route_nodes(parsed, route.start) if route is not None else []


# Makes ``changes`` (in order) to workflow ``wf`` after step ``at`` ended, ``trail`` the nodes that
#   have run and ``nxt`` the one the run was going to; ``path`` names the route it is a step of,
#   when the others of that route's node still run (``trail``: this route's own).
# Returns: (the new workflow, as data, checked; the node the run goes to now).
# Errors: ReplanError for a change that cannot be made, naming why.
def replan(wf: dict, *, at: str, nxt: str, trail: list[str], changes: list[dict], path=()
           ) -> tuple[dict, str]:
    own = route_steps(wf, path) if path else None
    bounds = {"routes": hw.MAX_ROUTES, "steps": hw.HARD_MAX_STEPS, "usual_steps": hw.DEFAULT_MAX_STEPS}
    refused, made = _native.replan(wf, at, nxt, list(trail), list(changes), own, bounds, _routes)
    if refused is not None:
        raise ReplanError(refused)
    out, route = made
    try:
        return hw.parse(out).dump(), route
    except hw.HostWorkflowError as exc:
        raise ReplanError("; ".join(exc.problems)) from None


__all__ = ("KINDS", "WORK", "ReplanError", "onward", "remaining", "replan", "route_steps",
           "total")
