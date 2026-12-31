# harness/host/step_time.py
# Purpose: How long a plan's steps take: what one entry point usually takes (the person's past
#   runs of it, else the minutes its manifest's measured usage records), what one step of a plan
#   should take (Haskap's own estimate of the work, corrected by how far its earlier estimates
#   were off on this computer), how long a whole workflow takes with its routes running at the same
#   time, and how long is left of one that runs. Read from the runs' own records only: nothing is
#   sent anywhere and no model is asked.
# Used by: harness.haskap_agents.planner (propose_task: a step that would take long is split into
#   routes, or says why it stays whole), harness.haskap_agents.driving (a step that takes far longer
#   than expected is looked in on), harness.ui.plan_runs (the plan card's times),
#   harness.ui.host_runs and harness.ui.step_details (a run's times), tests/host/test_step_time.py.
#
# An estimate is a node's "minutes" (harness.host.workflow), which a run keeps in its own
# workflow.json: so every finished step tells how far off its estimate was (pace).

from __future__ import annotations

import statistics
import time
from pathlib import Path

from harness.host import estimate, replan  # noqa: F401 - the callers read a run's lines through it
from harness.platform import native

# A step expected to take this long or longer is split into routes, unless it cannot be.
LONG_MINUTES = 30
# The longest estimate taken (a day).
MAX_MINUTES = 24 * 60
# A running step is looked in on once it has taken this many times what was expected, and at least
# this much longer.
OVER = 2.0
OVER_SECONDS = 600.0
# How many finished steps with an estimate correct the next one: of the same entry point, else of
# any. Fewer say nothing yet. What they correct by is held between these.
PACE_SAME, PACE_ANY = 3, 6
PACE_MOST = 20
PACE_BOUNDS = (0.2, 5.0)
# How long the past runs' times are kept before they are read again, and the most runs read.
PAST_TTL_S = 30.0
MAX_PAST = 300

_native = native.part("step_time")
# The records runs_by_node goes by.
RUNS = ("adapter_started", "adapter_finished")


# What was read of the past runs, held in Rust (harness/platform/shared/native/src/host/step_time.rs).
class _Past:
    # Has them read anew the next time.
    def clear(self) -> None:
        _native.forget()


_PAST = _Past()


# Returns: Epoch seconds of ISO time ``iso``, or None.
def epoch(iso) -> float | None:
    return _native.epoch(str(iso))


# Returns: Each step's entry runs in run records ``audit``, by its node, oldest first: [{"start",
#   "end", "status", "entry", "entry_point", "model", "machine", "grants"}].
def runs_by_node(audit: list[dict]) -> dict[str, list[dict]]:
    return _native.runs_by_node(audit)


# ------------------------------------------------------------------ what past runs took

# Returns: The entry runs past run ``folder`` completed itself (estimate.carried): [{"entry", "entry_point", "model",
#   "seconds", "guess" (what its step was expected to take, in seconds; None without an estimate, and
#   for a step's second time)}].
def _times_of(folder: Path) -> list[dict]:
    return [dict(zip(("entry", "entry_point", "model", "seconds", "guess"), t, strict=True))
            for t in _native.times(folder)]


# Returns: ``entry``'s ``entry_point`` in the past runs under ``root``, but for run ``skip``, as the Rust takes it.
def _of(root: Path, skip: str, entry: str, entry_point: str) -> dict:
    return {"root": root, "skip": skip, "entry": entry, "entry_point": entry_point, "every": PAST_TTL_S,
            "most": MAX_PAST}


def _family(model: str) -> str:
    from harness.review.families import model_family

    return model_family(model)


# Returns: How long ``entry``'s ``entry_point`` usually takes on ``model``: {"seconds" (the
#   median), "basis", "runs"} from your past runs under ``root`` (other than run ``skip``; the
#   same model first, then any), else from the minutes its manifest's measured usage records
#   (the same model, then family, then any); None when neither knows.
def usual(root: Path | None, skip: str, entry: str, entry_point: str, model: str,
          manifest=None) -> dict | None:
    took = None if root is None else _native.usual(_of(root, skip, entry, entry_point), model)
    if took is not None:
        return {"seconds": round(took[0], 1), "basis": "your runs", "runs": took[1]}
    if manifest is not None:
        timed = [u for u in manifest.usage if u.entry_point == entry_point and u.minutes]
        fam = _family(model) if model else ""
        pick = [u for u in timed if u.model == model] or [
            u for u in timed if fam and _family(u.model) == fam] or timed
        if pick:
            mid = statistics.median((u.minutes[0] + u.minutes[1]) / 2 for u in pick)
            return {"seconds": round(mid * 60, 1), "basis": "Haskap's tests",
                    "runs": sum(u.runs for u in pick)}
    return None


# ------------------------------------------------------------------ what a plan's step should take

# Returns: (how many times longer than estimated the person's steps took, from how many): the
#   median over the newest finished steps with an estimate, of the same entry point when there are
#   PACE_SAME of them, else of any when there are PACE_ANY; (1.0, 0) when there are too few.
def pace(root: Path | None, skip: str, entry: str, entry_point: str) -> tuple[float, int]:
    if root is None:
        return 1.0, 0
    off = _native.pace(_of(root, skip, entry, entry_point), PACE_SAME, PACE_ANY, PACE_MOST)
    if off is None:
        return 1.0, 0
    low, high = PACE_BOUNDS
    return min(high, max(low, off[0])), off[1]


# Returns: How long a step should take: {"seconds", "basis", "runs"}: Haskap's own estimate
#   ``minutes`` of it, corrected by the person's pace ("basis": "Haskap's estimate"; "runs": the
#   finished steps that corrected it), else what its entry point usually takes (usual); None when
#   nothing is known.
def expected(root: Path | None, skip: str, entry: str, entry_point: str, model: str,
             minutes: float | None = None, manifest=None) -> dict | None:
    if not minutes:
        return usual(root, skip, entry, entry_point, model, manifest)
    by, runs = pace(root, skip, entry, entry_point)
    return {"seconds": round(minutes * 60 * by, 1), "basis": "Haskap's estimate", "runs": runs}


# Returns: expected() of workflow node ``n`` (as data) on ``model``; its manifest is looked up.
def of_node(n: dict, root: Path | None, skip: str = "", model: str = "") -> dict | None:
    from harness.entries import registry

    entry = str(n.get("agent") if n.get("type") == "agent" else n.get("entry") or "")
    try:
        e = registry.get(entry)
    except ValueError:
        e = None
    m = e.manifest if e is not None else None
    point = str(n.get("entry_point") or "") or (m.entry_points[0].id if m and m.entry_points else "")
    return expected(root, skip, entry, point, str(n.get("model") or "") or model,
                    n.get("minutes"), m)


# ------------------------------------------------------------------ a whole workflow

# Returns: How long workflow ``wf`` (as data) takes from its start when each step takes
#   ``seconds`` ({node id: seconds}; one left out takes none): steps one after another, routes at the
#   same time, so the longest of them (``beside``: or all of them, sum). An agent that leads a team
#   works for as long as its members do, at least. Each step is counted once (a loop's first round).
def total(wf: dict, seconds: dict[str, float], beside=max) -> float:
    return replan.total(wf, seconds, in_a_row=beside is sum)


# Returns: What workflow ``wf`` should take: {"seconds" (with its routes at the same time),
#   "in_a_row" (its steps one after another), "unknown" (how many steps nothing is known of),
#   "steps": {node id: expected()}}; None when nothing is known of any.
def of_workflow(wf: dict, root: Path | None, model: str = "") -> dict | None:
    work = [n for n in wf.get("nodes") or [] if n.get("type") in replan.WORK]
    steps = {n["id"]: got for n in work if (got := of_node(n, root, model=model))}
    if not steps:
        return None
    each = {k: v["seconds"] for k, v in steps.items()}
    return {"seconds": round(total(wf, each), 1), "in_a_row": round(total(wf, each, sum), 1),
            "unknown": len(work) - len(steps), "steps": steps}


# Returns: How long is left of a run of workflow ``wf`` whose steps stand as ``stages`` say
#   ([{"id", "type", "state", "began"}]: harness.ui.host_runs.stages_of): {"seconds", "at_least"
#   (a step still to end is of unknown length, or has taken longer than expected already)}; None when
#   nothing is known of what is left. ``run_id`` is the run, left out of its own past.
def left(wf: dict, stages: list[dict], root: Path | None, run_id: str = "", model: str = "",
         now: float | None = None) -> dict | None:
    now = time.time() if now is None else now
    nodes = {str(n.get("id")): n for n in wf.get("nodes") or [] if isinstance(n, dict)}
    each: dict[str, float] = {}
    more = False
    for s in stages:
        n = nodes.get(str(s.get("id"))) or {}
        if n.get("type") not in replan.WORK or s.get("state") not in ("planned", "running"):
            continue
        got = of_node(n, root, run_id, model)
        if got is None:
            more = True
            continue
        began = epoch(s.get("began")) if s.get("state") == "running" else None
        still = got["seconds"] - (now - began if began is not None else 0.0)
        more = more or still <= 0
        each[str(s["id"])] = max(0.0, still)
    seconds = total(wf, each)
    return {"seconds": round(seconds, 1), "at_least": more} if seconds > 0 else None


# Returns: ``seconds`` as Haskap's model is told it ("about 25 min", "about 1 h 30 min").
def words(seconds: float) -> str:
    m = max(1, round(seconds / 60))
    return f"about {m} min" if m < 60 else f"about {m // 60} h" + (f" {m % 60} min" if m % 60 else "")
