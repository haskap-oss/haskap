# harness/ui/composition.py
# Purpose: Reads what each workflow of a composed run did and handed on, for the run page.
# Used by: harness.ui.context_view, harness.ui.execution, harness.ui.process_graph,
#   harness.ui.troubleshooting.
#
# The workflows of one composed run (harness.loop.handoff) as the run page says them,
# read from the run's own records only. A composed plan runs Research and preparation
# once (when it has it), then each loop in order, each from what the one before handed
# it (loop_handoff, recorded before the later loop starts); only the last loop's
# verdict runs the shared reviews, browser and visual checks, the dependency check and
# Haskap's final checks. An earlier loop that did not complete with a verified artifact
# stops the chain, and what did not start is on the record with why.
# plan_of: the approved plan's workflows in order. read: what each workflow did, what was handed between them, the final verdict
# each loop's records hold, and a hand-off Haskap could not carry (a defect); a resumed
# run reads the runs it continues too. handed_label, handoff_words, handoff_state: one
# hand-off in words. latest_docs: the latest readable run state of each loop.
# Nothing here asks a model, starts a tool or writes a record.

from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

# The roles whose checks are the final verdict's own (the shared checks a
# composed plan runs on its final candidate only).
SERVICE_ROLES = ("browser_acceptance", "visual_inspector")
# A run's ending that is a pause (the chain goes on when it is resumed).
_PAUSED = ("paused_by_owner", "paused_limit", "paused_budget", "escalated_request_bound",
           "escalated_deadline", "paused_scope")


# Returns v as a string ("" for None).
def _s(v: Any) -> str:
    return "" if v is None else str(v)


# Returns a blueprint's display name (context_view._blueprint_name; the agent steps as the
#   run's parameters params name them, composed.name_of), or "" for no id.
def _name(bid: str, params: Any = None) -> str:
    from harness.ui.context_view import _blueprint_name
    from harness.workflow import composed

    if bid == composed.COMPONENT:
        return composed.name_of(params)
    return _blueprint_name(bid) if bid else ""


# Lists the approved plan's workflows in order from the saved definition's
# stack.plan.phases.
# Returns: [{"blueprint", "name", "kind", "final", "composed", "handoff"}]: each loop
#   ("kind" loop, "final" None and "composed" False for a plan compiled before
#   hand-offs), and each research phase that hands its plan on ("kind" research, with
#   "hands"). [] when there is no plan.
def plan_of(workflow: Mapping | None) -> list[dict]:
    stack = (workflow or {}).get("stack") if isinstance(workflow, Mapping) else None
    plan = stack.get("plan") if isinstance(stack, Mapping) else None
    params = (workflow or {}).get("parameters") if isinstance(workflow, Mapping) else None
    out: list[dict] = []
    for ph in (plan or {}).get("phases") or [] if isinstance(plan, Mapping) else []:
        if not isinstance(ph, Mapping):
            continue
        bid = _s(ph.get("blueprint"))
        if ph.get("kind") == "loop":
            composed = "final" in ph
            out.append({"blueprint": bid, "name": _name(bid, params), "kind": "loop",
                        "final": bool(ph.get("final")) if composed else None,
                        "composed": composed,
                        "handoff": dict(ph.get("handoff") or {}) if composed else {}})
        elif ph.get("hands"):
            out.append({"blueprint": bid, "name": _name(bid, params), "kind": "research",
                        "final": False, "composed": True, "handoff": {},
                        "hands": [_s(x) for x in ph.get("hands") or ()]})
    return out


# Returns what a hand-off actually carried, in a few words ("Candidate <id> (<commit
# prefix>)", "Plan (N approaches)", "Sourced report (N verified claims)", other artifact
# names), joined by "and".
def handed_label(h: Mapping) -> str:
    carried = h.get("carried") if isinstance(h.get("carried"), Mapping) else {}
    parts = []
    for a in h.get("artifacts") or ():
        kind = _s(a.get("artifact") if isinstance(a, Mapping) else a)
        if kind == "candidate" and h.get("candidate_id"):
            parts.append(f"Candidate {h['candidate_id']}"
                         + (f" ({_s(h.get('commit'))[:12]})" if h.get("commit") else ""))
        elif kind == "plan":
            n = len(carried.get("approaches") or ())
            parts.append(f"Plan ({n} approach{'es' if n != 1 else ''})" if n else "Plan")
        elif kind == "report":
            n = carried.get("claims")
            parts.append(f"Sourced report ({n} verified claim{'s' if n != 1 else ''})"
                         if isinstance(n, int) else "Sourced report")
        elif kind:
            parts.append(" ".join(kind.split("-")).capitalize())
    return " and ".join(parts)


# Returns handed_label for a hand-off as a later loop's run state holds it
# (harness.loop.handoff.payload).
def payload_label(h: Mapping) -> str:
    c = h.get("candidate") if isinstance(h.get("candidate"), Mapping) else {}
    plan = h.get("plan") if isinstance(h.get("plan"), Mapping) else {}
    report = h.get("report") if isinstance(h.get("report"), Mapping) else {}
    return handed_label({"artifacts": h.get("artifacts") or (),
                         "candidate_id": c.get("candidate_id"), "commit": c.get("commit"),
                         "carried": {"approaches": [a for a in plan.get("approaches") or ()],
                                     **({"claims": len(report.get("claims") or ())}
                                        if report else {})}})


# Returns one Activity line for a loop_handoff record: what was handed (its own words or
# built ones) and, on a resumed run, where it was taken up from; or why the chain
# stopped.
def handoff_words(h: Mapping) -> str:
    outcome = _s(h.get("outcome"))
    if outcome == "handed":
        said = _s(h.get("words")) or (f"Handed {handed_label(h).lower() or 'its work'} from "
                                      f"{_name(_s(h.get('from_blueprint')))} to "
                                      f"{_name(_s(h.get('to_blueprint')))}")
        said = said.rstrip(".")
        if h.get("taken_up_from"):
            said += f" (taken up from {h['taken_up_from']}: not made again)"
        return said + "."
    return _s(h.get("reason")).strip() or (f"{_name(_s(h.get('to_blueprint')))} did not start: "
                                           f"{_name(_s(h.get('from_blueprint')))} did not complete.")


# Returns the Activity row's state for a loop_handoff: "done" when handed, else
# "warning" (a stopped chain).
def handoff_state(h: Mapping) -> str:
    return "done" if _s(h.get("outcome")) == "handed" else "warning"


# A failed final check named as the run page says it (index.html FINAL_CHECK);
# a ``required_check:<name>`` is its name in words.
_GATE_WORDS = {"reviewer_consensus": "a reviewer blocked", "reviewer_coverage": "a review missing",
               "verdict_freshness": "a review of another version",
               "denylist_paths": "a protected path changed",
               "protected_files": "a protected input changed",
               "max_diff_files": "too many files", "max_diff_lines": "too many lines"}


# Returns a verdict pass's final checks in words: passed, failed (with the failed checks
# named), or recorded as passed but not passing under the current rules; "" when no
# gate was recorded.
def _gate_words(v: dict) -> str:
    if v["gate"] is None:
        return ""
    if v["gate"]:
        return "final checks passed"
    named = [_GATE_WORDS.get(f, " ".join(f.removeprefix("required_check:").split("_")))
             for f in v.get("fails") or ()]
    if v.get("regate"):
        return ("final checks recorded as passed, re-assessed under current rules as not passed"
                + (f" ({', '.join(named)})" if named else ""))
    return "final checks failed" + (f" ({', '.join(named)})" if named else "")


# Returns the final candidate's acceptance criteria in words (from its latest
# completeness record in the pass): how many were covered and which were failing or not
# shown met; "" when none is recorded.
def _criteria_words(v: dict) -> str:
    c = v.get("criteria")
    if not c or not c.get("total"):
        return ""
    blocking = [_s(x) for x in c.get("blocking") or ()]
    other = [_s(x) for x in c.get("incomplete") or () if _s(x) not in blocking]
    why = "; ".join(w for w in (f"{', '.join(blocking)} failing" if blocking else "",
                                f"{', '.join(other)} not shown met" if other else "") if w)
    return (f"{c.get('covered', 0)} of {c['total']} acceptance criteria covered"
            + (f" ({why})" if why else ""))


# Returns the verdict in one short line for the graph's verdict card: the final checks
# and the criteria, joined by " · ".
def verdict_headline(v: dict) -> str:
    return " · ".join(w for w in (_gate_words(v), _criteria_words(v)) if w)


# Returns the parts of the final verdict a loop's records hold, in words: reviews, service
# checks, criteria, the dependency check and the final checks.
def _verdict_words(v: dict) -> list[str]:
    out = []
    rv = v["reviews"]
    if rv:
        passed = sum(1 for x in rv if x == "pass")
        out.append(f"{len(rv)} review{'s' if len(rv) != 1 else ''}"
                   + (" passed" if passed == len(rv) else f" ({passed} passed)"))
    from harness.ui import reader

    for role, outcome in v["checks"]:
        out.append(f"{reader.ROLE_NAME.get(role, role)}: {outcome or 'recorded'}")
    if _criteria_words(v):
        out.append(_criteria_words(v))
    if v["deps"]:
        out.append(v["deps"])
    if v["gate"] is not None:
        out.append(_gate_words(v))
    return out


# Returns a check's outcome in the verdict's words: as recorded, or as the current rules
# read it with what was recorded (harness.record.reassess.now) when that changed it.
def _now_outcome(r: Mapping, run_dir: Path | None) -> str:
    from harness.record import reassess

    n = reassess.now(r, run_dir) if run_dir is not None else None
    if n is None or not n.get("outcome_changed"):
        return _s(r.get("outcome"))
    return (f"{reassess.word(n['outcome'])} (re-assessed under current rules; recorded at the "
            f"time as {reassess.word(n['recorded']['outcome'])})")


# Returns the required checks the gate record at row passed that do not pass under the
# current rules (reassess.gate_now); [] when that gate is not the one re-assessed or
# run_dir is None.
def _now_fails(run_dir: Path | None, row: int) -> list[str]:
    from harness.record import reassess

    g = reassess.gate_now(run_dir) if run_dir is not None else None
    return [c["check"] for c in g["changed"]] if g and g["row"] == row else []


# Returns an empty pass through a loop's verdict state.
def _pass() -> dict:
    return {"reviews": [], "checks": [], "deps": "", "gate": None, "fails": [], "criteria": None,
            "run": "", "round": None, "candidate_id": ""}


# Reads what the workflows of a composed run did and handed each other.
# Inputs: raw is this run's audit if already read; workflow is its saved definition
#   (read from the run when None). Without a saved plan, the workflows come from the
#   hand-off and loop start records. Records of the whole lineage are read (context_view.lineage).
# Returns: None for a run of one workflow with no hand-off; else {"composed",
#   "phases" (each workflow with "state", "outcome", "verdict", "verdict_headline",
#   "earlier_verdicts", "handed_in", "handed_out", ...), "handoffs" (the latest record
#   of each boundary), "stopped" (the chain's stop or None), "defect", "defect_at",
#   "defect_blocked"}. A loop's verdict is its latest pass through a judging state;
#   earlier passes are kept apart in "earlier_verdicts".
def read(run_dir: Path, raw: list[dict] | None = None, *,
         workflow: Mapping | None = None) -> dict | None:
    from harness.ui import context_view as cv
    from harness.ui import reader

    run_dir = Path(run_dir)
    runs = cv.lineage(run_dir, raw)
    if workflow is None:
        workflow = reader.reader_workflow(run_dir)
    plan = plan_of(workflow)
    params = workflow.get("parameters") if isinstance(workflow, Mapping) else None
    recs = [(d.name, i, r) for d, rows in runs for i, r in enumerate(rows) if isinstance(r, dict)]
    dirs = {d.name: d for d, _rows in runs}
    handed = [(run, i, r) for run, i, r in recs if r.get("event") == "loop_handoff"]
    if len(plan) < 2 and not handed:
        return None
    if not plan:
        # No saved plan (an older or partial record): the workflows as recorded.
        from harness.loop import handoff as ho

        seen: list[str] = []
        for _run, _i, r in recs:
            for bid in ((_s(r.get("from_blueprint")), _s(r.get("to_blueprint")))
                        if r.get("event") == "loop_handoff" else
                        (_s(r.get("blueprint")),) if r.get("event") == "loop_started" else ()):
                if bid and bid not in seen:
                    seen.append(bid)
        plan = [{"blueprint": b, "name": _name(b, params),
                 "kind": "research" if b in ho.RESEARCH_PHASES else "loop",
                 "final": None, "composed": True, "handoff": {}} for b in seen]
    started: set[str] = set()
    ended: dict[str, dict] = {}
    iterations: dict[str, int] = {}
    verdict = {p["blueprint"]: _pass() for p in plan}
    # Each loop's earlier passes through its verdict (an earlier revision, or
    # the same candidate judged again by a later run): kept apart from the
    # final one, each with the run and round it was recorded in.
    earlier: dict[str, list[dict]] = {p["blueprint"]: [] for p in plan}
    approaches = False
    last_status = ""
    cur = ""
    # Each loop's verdict states: the final verdict is the latest pass through
    # one, on the final candidate only (an earlier revision's reviews and
    # checks stay with that revision, in Activity and the cards' details).
    judges = {_s(ph.get("blueprint")): {str(k) for k, v in ((ph.get("loop") or {}).get("states") or {}).items()
                                        if isinstance(v, Mapping) and v.get("action") == "judge"}
              for ph in ((((workflow or {}).get("stack") or {}).get("plan") or {}).get("phases") or [])
              if isinstance(ph, Mapping) and isinstance(ph.get("loop"), Mapping)} \
        if isinstance(workflow, Mapping) else {}
    judging: dict[str, bool] = {}
    for run, _i, r in recs:
        ev = r.get("event")
        bid = _s(r.get("blueprint"))
        if ev == "run_start":
            cur, last_status = "", ""
        elif ev == "loop_started":
            cur = bid
            started.add(bid)
        elif ev == "loop_decision":
            cur = bid or cur
            started.add(cur)
            iterations[cur] = max(iterations.get(cur, 0), int(r.get("iteration") or 0))
            judging[cur] = _s(r.get("to_state")) in judges.get(cur, {"final"})
            if cur in verdict and judging[cur]:
                prev = verdict[cur]
                if prev["run"]:
                    earlier[cur].append({"run": prev["run"], "round": prev["round"],
                                         "candidate_id": prev["candidate_id"],
                                         "words": _verdict_words(prev)})
                verdict[cur] = _pass()
        elif ev == "loop_outcome":
            ended[bid] = r
            iterations[bid] = max(iterations.get(bid, 0), int(r.get("iterations") or 0))
        elif ev == "loop_handoff":
            cur = ""
        elif ev == "approaches":
            approaches = True
        elif ev == "ticket_outcome":
            last_status = _s(r.get("status"))
        elif cur in verdict and judging.get(cur):
            # Recorded inside its verdict state (a paused run's closing
            # records of stages it never reached are not its verdict).
            v = verdict[cur]
            if ev in ("verdict", "specialist_checked", "dependency_check", "gate", "completeness") \
                    or (ev == "stage_skipped" and _s(r.get("stage")) == "dependency_check"):
                v["run"] = run
                v["round"] = r.get("round") if r.get("round") is not None else v["round"]
                # The candidate as its reviews name it (a check may name the loop's id).
                if r.get("candidate_id") and (ev in ("verdict", "completeness") or not v["candidate_id"]):
                    v["candidate_id"] = _s(r.get("candidate_id"))
            if ev == "verdict":
                v["reviews"].append(_s(r.get("verdict")))
            elif ev == "specialist_checked" and _s(r.get("role")) in SERVICE_ROLES:
                v["checks"].append((_s(r.get("role")), _now_outcome(r, dirs.get(run))))
            elif ev == "dependency_check":
                v["deps"] = ("dependency check approved" if r.get("approved")
                             else "dependency check refused")
            elif ev == "stage_skipped" and _s(r.get("stage")) == "dependency_check":
                v["deps"] = "dependency check not needed (no dependency manifest changed)"
            elif ev == "gate":
                fails = [_s(f) for f in r.get("failures") or () if f != "human_approval"]
                v["regate"] = bool(_now_fails(dirs.get(run), _i))
                fails += _now_fails(dirs.get(run), _i)
                v["gate"] = (bool(r.get("passed")) or not fails) and not v["regate"]
                v["fails"] = [] if v["gate"] else fails
            elif ev == "completeness" and r.get("total"):
                v["criteria"] = {k: r.get(k) for k in ("covered", "total", "blocking", "incomplete")}
    # Hand-offs: the latest record of each boundary (a resumed run records the
    # one it took up again, with where from).
    bounds: dict[tuple[str, str], dict] = {}
    for run, i, r in handed:
        key = (_s(r.get("from_blueprint")), _s(r.get("to_blueprint")))
        bounds[key] = {
            "outcome": _s(r.get("outcome")), "from": key[0], "to": key[1],
            "from_name": _name(key[0], params), "to_name": _name(key[1], params),
            "label": handed_label(r) if r.get("outcome") == "handed" else "",
            "words": handoff_words(r), "reason": _s(r.get("reason")),
            "taken_up_from": _s(r.get("taken_up_from")),
            "candidate_id": _s(r.get("candidate_id")), "commit": _s(r.get("commit")),
            "upstream_outcome": _s(r.get("upstream_outcome")),
            "not_started": [_s(x) for x in r.get("not_started") or ()],
            "defect": bool(r.get("defect")),
            "run": run, "at": _s(r.get("ts"))}
    handoffs = list(bounds.values())
    stop = next((h for h in reversed(handoffs) if h["outcome"] == "stopped"
                 and not h["defect"]), None)
    not_started = set(stop["not_started"]) if stop else set()
    # A hand-off Haskap could not carry (the engine's defect, recorded as a
    # stopped hand-off with what it could not carry; never a silent start from
    # the run's base).
    broken = next((h for h in reversed(handoffs) if h["outcome"] == "stopped" and h["defect"]), None)
    defect = ""
    if broken is not None and broken["upstream_outcome"] not in ("", "completed"):
        # The earlier loop itself was blocked by a Haskap defect (its stall
        # diagnosis, or Haskap's own fault): Haskap's, never the work's.
        defect = broken["reason"].removeprefix("Haskap defect: ").strip() or (
            f"{broken['from_name']} was blocked by a Haskap defect, not by its work.")
    elif broken is not None:
        defect = (f"Haskap could not hand {broken['from_name']}'s work to {broken['to_name']} "
                  "(a Haskap defect): the run stopped there rather than start it from the run's "
                  "base. " + broken["reason"].removeprefix("Haskap defect: ")).strip()
    if broken is not None:
        not_started |= set(broken["not_started"]) or {broken["to"]}
    over = bool(last_status)
    phases = []
    for p in plan:
        bid = p["blueprint"]
        o = ended.get(bid)
        row = {**p, "iterations": iterations.get(bid, 0), "outcome": None, "reason": "",
               "verdict": _verdict_words(verdict[bid]) if bid in verdict else [],
               "verdict_headline": verdict_headline(verdict[bid]) if bid in verdict else "",
               "earlier_verdicts": earlier.get(bid, []),
               "handed_in": next((h["label"] for h in handoffs
                                  if h["to"] == bid and h["outcome"] == "handed"), ""),
               "handed_out": next((h["label"] for h in handoffs
                                   if h["from"] == bid and h["outcome"] == "handed"), "")}
        if p["kind"] == "research":
            ran = approaches or any(h["from"] == bid for h in handoffs)
            row["state"] = "completed" if ran else "not_started" if over else "planned"
        elif o is not None:
            kind, status = _s(o.get("kind")), _s(o.get("status"))
            row["state"] = "handed_on" if status == "handed_on" else "ended"
            row["outcome"] = {"kind": kind, "status": status,
                              "words": cv.outcome_words(kind, bid, status),
                              "detail": _s(o.get("detail"))}
        elif bid in started:
            row["state"] = ("paused" if last_status in _PAUSED else "stopped" if over
                            else "running")
        elif bid in not_started:
            row["state"] = "not_started"
            row["reason"] = defect or (stop or {}).get("reason", "")
        else:
            row["state"] = "not_started" if over else "planned"
            if over:
                row["reason"] = ("The run ended before it started."
                                 if last_status not in _PAUSED else
                                 "The run paused before it; it starts when the run is resumed.")
        phases.append(row)
    return {"composed": any(p["composed"] for p in plan) or bool(handed),
            "phases": phases, "handoffs": handoffs,
            "stopped": ({"by": stop["from"], "name": stop["from_name"],
                         "outcome": stop["upstream_outcome"],
                         "outcome_words": cv.outcome_words(stop["upstream_outcome"], stop["from"])
                         if stop["upstream_outcome"] else "",
                         "not_started": [_name(x, params) for x in stop["not_started"]],
                         "reason": stop["reason"], "at": stop["at"]} if stop else None),
            "defect": defect, "defect_at": broken["at"] if broken is not None else "",
            # The defect blocked the earlier loop itself (not the carry).
            "defect_blocked": broken is not None
            and broken["upstream_outcome"] not in ("", "completed")}


# Returns: The latest readable run state of each loop of the run and of the runs it
#   continues (a version that cannot be read is passed over for an earlier one), in the
#   plan's order (``workflow.phase_index``).
def latest_docs(run_dir: Path) -> list[dict]:
    from harness.loop import state
    from harness.ui import context_view as cv

    run_dir = Path(run_dir)
    found: dict[str, dict] = {}
    for d, _rows in reversed(cv.lineage(run_dir)):
        try:
            index = state.versions(d)
        except (state.StateError, OSError):
            continue
        for v in reversed(index):
            try:
                doc = state.read(d, int(v.get("version") or 0))
            except (state.StateError, OSError, ValueError, TypeError, AttributeError):
                continue
            if not isinstance(doc, dict):
                continue
            wf = doc.get("workflow") if isinstance(doc.get("workflow"), dict) else {}
            bid = _s(wf.get("blueprint") or wf.get("phase"))
            if bid not in found:
                found[bid] = doc
    return sorted(found.values(), key=lambda doc: int(((doc.get("workflow") or {})
                                                       .get("phase_index")) or 0))


# Returns: A candidate's lineage, as the Review tab says it: "descends from c3-increment
#   (Long-horizon project)"; "" when no entry names a candidate.
def lineage_words(entries: Iterable[Mapping]) -> str:
    last = None
    for e in entries or ():
        if isinstance(e, Mapping) and e.get("candidate_id"):
            last = e
    if last is None:
        return ""
    return f"descends from {last['candidate_id']} ({_name(_s(last.get('blueprint')))})"
