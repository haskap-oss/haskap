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

import contextlib
import statistics
import threading
import time
from datetime import datetime
from pathlib import Path

from harness.host import estimate, replan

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

_LOCK = threading.Lock()
# Past run folder -> (its audit's size and time, its completed steps' times).
_TIMES: dict[str, tuple[tuple, list[dict]]] = {}
# Host runs folder -> (when read, every completed step's time under it, by run, newest first).
_PAST: dict[str, tuple[float, list[tuple[str, list[dict]]]]] = {}


# Returns: Epoch seconds of ISO time ``iso``, or None.
def epoch(iso) -> float | None:
    try:
        return datetime.fromisoformat(str(iso)).timestamp()
    except ValueError:
        return None


# Returns: Each step's entry runs in run records ``audit``, by its node, oldest first: [{"start",
#   "end", "status", "entry", "entry_point", "model", "machine", "grants"}].
def runs_by_node(audit: list[dict]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for r in audit:
        ev, node = r.get("event"), str(r.get("state") or "")
        if ev == "adapter_started":
            grants = [str(r.get("grant_id") or "")] + [
                str(c.get("grant_id") or "") for c in r.get("connections") or ()
                if isinstance(c, dict)]
            out.setdefault(node, []).append({
                "start": str(r.get("ts") or ""), "end": "", "status": "",
                "entry": str(r.get("entry_id") or ""),
                "entry_point": str(r.get("entry_point") or ""),
                "model": str(r.get("model") or ""), "machine": str(r.get("machine") or ""),
                "grants": [g for g in grants if g]})
        elif ev == "adapter_finished":
            run = next((x for x in reversed(out.get(node, [])) if not x["end"]), None)
            if run is not None:
                run["end"], run["status"] = str(r.get("ts") or ""), str(r.get("status") or "")
    return out


# ------------------------------------------------------------------ what past runs took

# Returns: The entry runs past run ``folder`` completed itself (estimate.carried): [{"entry", "entry_point", "model",
#   "seconds", "guess" (what its step was expected to take, in seconds; None without an estimate, and
#   for a step's second time)}], cached by its audit's size and time.
def _times_of(folder: Path) -> list[dict]:
    from harness.host import graph

    path = Path(folder) / "audit.jsonl"
    try:
        st = path.stat()
    except OSError:
        return []
    sig = (st.st_size, st.st_mtime_ns)
    with _LOCK:
        hit = _TIMES.get(str(folder))
    if hit is not None and hit[0] == sig:
        return hit[1]
    wf = graph.read_json(Path(folder) / graph.HOST_DIR / graph.WORKFLOW)
    guesses = {str(n.get("id")): n.get("minutes") for n in
               (wf.get("nodes") if isinstance(wf, dict) else None) or [] if isinstance(n, dict)}
    out = []
    for node, runs in runs_by_node(estimate._jsonl(
            path, estimate.carried(folder).get("audit.jsonl", 0))).items():
        for k, r in enumerate(runs):
            a, b = epoch(r["start"]), epoch(r["end"])
            if r["status"] == "completed" and a is not None and b is not None and b >= a:
                minutes = guesses.get(node) if k == 0 else None
                out.append({"entry": r["entry"], "entry_point": r["entry_point"],
                            "model": r["model"], "seconds": b - a,
                            "guess": float(minutes) * 60 if minutes else None})
    with _LOCK:
        _TIMES[str(folder)] = (sig, out)
    return out


# Returns: [(run id, its completed entry runs)] of the newest MAX_PAST runs under ``root``
#   (read again at most every PAST_TTL_S).
def _past(root: Path) -> list[tuple[str, list[dict]]]:
    key = str(root)
    with _LOCK:
        hit = _PAST.get(key)
    if hit is not None and time.monotonic() - hit[0] < PAST_TTL_S:
        return hit[1]
    found = []
    try:
        for d in Path(root).iterdir():
            if d.name.startswith(".") or d.is_symlink() or not d.is_dir():
                continue
            with contextlib.suppress(OSError):
                found.append(((d / "audit.jsonl").stat().st_mtime, d))
    except OSError:
        found = []
    found.sort(key=lambda x: x[0], reverse=True)
    out = [(d.name, _times_of(d)) for _t, d in found[:MAX_PAST]]
    with _LOCK:
        _PAST[key] = (time.monotonic(), out)
    return out


def _family(model: str) -> str:
    from harness.review.families import model_family

    return model_family(model)


# Returns: How long ``entry``'s ``entry_point`` usually takes on ``model``: {"seconds" (the
#   median), "basis", "runs"} from your past runs under ``root`` (other than run ``skip``; the
#   same model first, then any), else from the minutes its manifest's measured usage records
#   (the same model, then family, then any); None when neither knows.
def usual(root: Path | None, skip: str, entry: str, entry_point: str, model: str,
          manifest=None) -> dict | None:
    if root is not None:
        mine = [t for rid, ts in _past(root) if rid != skip for t in ts
                if t["entry"] == entry and t["entry_point"] == entry_point]
        pick = [t for t in mine if t["model"] == model] or mine
        if pick:
            return {"seconds": round(statistics.median(t["seconds"] for t in pick), 1),
                    "basis": "your runs", "runs": len(pick)}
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
    done = [t for rid, ts in _past(root) if rid != skip for t in ts if t["guess"]]
    same = [t for t in done if t["entry"] == entry and t["entry_point"] == entry_point]
    pick = same if len(same) >= PACE_SAME else done if len(done) >= PACE_ANY else []
    if not pick:
        return 1.0, 0
    pick = pick[:PACE_MOST]
    low, high = PACE_BOUNDS
    return (min(high, max(low, statistics.median(t["seconds"] / t["guess"] for t in pick))),
            len(pick))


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
    nodes = {str(n.get("id")): n for n in wf.get("nodes") or [] if isinstance(n, dict)}
    seen: set[str] = set()

    def walk(at: str) -> float:
        out = 0.0
        while at in nodes and at not in seen:
            seen.add(at)
            own, n = seconds.get(at, 0.0), nodes[at]
            inner = beside([0.0, *(walk(str(r["start"]))
                                   for r in n.get("routes") or n.get("team") or ())])
            out += max(own, inner) if n.get("team") else own + inner
            at = replan.onward(wf, at)
        return out

    return walk(str(wf.get("start") or ""))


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
