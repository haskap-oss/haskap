# harness/ui/standing.py
# Purpose: One model of where a run's candidate stands (recorded, assessed now, approval) for every page.
# Used by: harness.record.claims, harness.ui.reader, harness.ui.run_graph, harness.ui.server.
#
# Where a run's candidate stands, one model for every page, so no page draws a success
# mark from part of the facts while a check could not complete or the candidate cannot
# be approved. The facts are read once from the records as three separate things:
# "recorded" is the status the run recorded at the time, unmodified; "assessment" is
# that result under the current rules (harness.record.reassess): passed, not_passing
# (re-assessed, or its recorded final checks did not pass) or unverifiable (its evidence
# files are gone); "approval" is eligible, waiting (integrity not yet validated),
# blocked (with why), unavailable (nowhere to publish), historical (read-only) or
# published. "icon" and "tone" are the one mark the pages draw (page/status.js states;
# tones ok, warn, err, run or ""): never a success while the assessment is not a pass or
# the approval is blocked, waiting or historical. Only runs recorded as passing (a
# reader.PUBLISHABLE status) get a model.

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

RECORDED = {"awaiting_approval": "passed, waiting for your approval",
            "ready_for_pr": "passed, ready to publish"}
ASSESSMENT_LABEL = {"passed": "Passes under current rules",
                    "not_passing": "Re-assessed: not passing",
                    "gate_failed": "Final checks did not pass",
                    "unverifiable": "Validity can't be established"}
APPROVAL_LABEL = {"eligible": "Eligible for approval",
                  "waiting": "Waiting for integrity validation",
                  "blocked": "Approval blocked",
                  "unavailable": "No publishing destination",
                  "historical": "Historical record: read-only",
                  "published": "Approved and published"}
# Why approval is blocked, from ``reader.eligibility``'s state.
BLOCKED_BY = {"reassessed": "not passing under the current rules",
              "gate_failed": "the recorded final checks did not pass",
              "not_bound": "its recorded checks don't all match this candidate",
              "failed": "the integrity check failed",
              "indeterminate": "integrity evidence is incomplete"}
# Approval states under which a success mark may be drawn.
SUCCESS_APPROVAL = ("eligible", "published", "unavailable")


# Assesses a run's recorded pass under the current rules (harness.record.reassess.of_run).
# Inputs: gate_failures are the recorded final checks that did not pass; they count only
#   when reassess changed nothing.
# Returns: {"state", "label", "detail", "tone"}: "unverifiable" (warn) when every changed
#   check is unverifiable, "not_passing" when any changed or gate_failures is non-empty,
#   else "passed" (ok).
def assessment(run_dir: Path, gate_failures=()) -> dict:
    from harness.record import reassess

    got = reassess.of_run(Path(run_dir))
    changed = list((got.get("gate") or {}).get("changed") or ())
    if changed and all(c["outcome"] == "unverifiable" for c in changed):
        state, tone = "unverifiable", "warn"
    elif changed:
        state = "not_passing"
        tone = "err" if any(c["outcome"] == "failed" for c in changed) else "warn"
    elif gate_failures:
        state, tone = "not_passing", "err"
    else:
        return {"state": "passed", "label": ASSESSMENT_LABEL["passed"], "detail": "", "tone": "ok"}
    label = ASSESSMENT_LABEL["gate_failed" if not changed else state]
    detail = ("; ".join(c["words"] for c in changed) if changed else
              "The recorded final checks did not pass (" + ", ".join(gate_failures) + ").")
    return {"state": state, "label": label, "detail": detail, "tone": tone}


# Builds the standing model for one run from what its view or run row already read
# (phase, eligibility, publication, code) and its records.
# Returns: {"recorded", "assessment", "approval", "icon", "tone", "badge"}, or None when
#   status is not in reader.PUBLISHABLE. An eligible, waiting or unavailable approval
#   becomes "blocked" when the assessment is not a pass.
def of(run_dir: Path, *, status: str, phase: Mapping | None, eligibility: Mapping | None,
       publication: Mapping | None = None, code: Mapping | None = None) -> dict | None:
    from harness.ui import reader

    if status not in reader.PUBLISHABLE:
        return None
    run_dir = Path(run_dir)
    if code is None:
        code = (eligibility or {}).get("code") or reader.code_checks(run_dir)
    now = assessment(run_dir, list((code or {}).get("gate_failures") or ()))
    el = eligibility or {}
    ph = phase or {}
    reason = ""
    if (publication or {}).get("state") == "published":
        appr = "published"
    elif ph.get("phase") == "record":
        appr = "historical"
        note = reader.record_restriction(run_dir) or {}
        reason = str(note.get("reason") or "it cannot be approved, published or resumed")
    elif el.get("state") == "eligible":
        appr = "eligible"
    elif el.get("state") == "pending":
        appr = "waiting"
    elif el.get("state") == "no_destination":
        appr = "unavailable"
        reason = "this repository has no GitHub origin: approving publishes nothing"
    else:
        appr = "blocked"
        reason = BLOCKED_BY.get(str(el.get("state") or ""), "") or str(
            el.get("label") or "approval is not offered").rstrip(".")
    if now["state"] != "passed" and appr in ("eligible", "waiting", "unavailable"):
        # Never offered over a result that does not pass now (reader.eligibility
        # says the same; this is what every page draws from it).
        appr, reason = "blocked", BLOCKED_BY["reassessed"]
    approval = {"state": appr, "label": APPROVAL_LABEL[appr], "reason": reason}
    if appr == "historical":
        icon, tone = "record", ""
    elif now["state"] != "passed":
        icon, tone = ("failed", "err") if now["tone"] == "err" else ("warning", "warn")
    elif appr == "blocked":
        icon, tone = "failed", "err"
    elif appr == "waiting":
        icon, tone = "waiting", "run"
    else:
        icon, tone = "completed", "ok"
    out = {"recorded": {"status": status, "label": "Recorded at the time: " + RECORDED[status]},
           "assessment": now, "approval": approval, "icon": icon, "tone": tone,
           "badge": ({"label": now["label"], "tone": now["tone"]}
                     if now["state"] != "passed" or appr == "historical" else None)}
    return out


# Sets view["standing"] from of() for a reader.live_view result, in place.
# Returns: the same view.
def apply_view(view: dict, run_dir: Path) -> dict:
    view["standing"] = of(run_dir, status=str((view.get("outcome") or {}).get("status") or ""),
                          phase=view.get("phase"), eligibility=view.get("eligibility"),
                          publication=view.get("publication"))
    return view


# Builds the standing model wholly from the run's records (the Graph has no page view):
# its last ticket_outcome status, record restriction, code checks, integrity,
# eligibility for destination, and publication, as reader reads them.
# Returns: of()'s model, or None when the run's status is not publishable.
def of_run(run_dir: Path, *, destination: object) -> dict | None:
    from harness.ui import reader

    run_dir = Path(run_dir)
    outs = [e for e in reader._raw_audit(run_dir) if e.get("event") == "ticket_outcome"]
    status = str(outs[-1].get("status") or "") if outs else ""
    if status not in reader.PUBLISHABLE:
        return None
    held = (reader.record_restriction(run_dir) or {}).get("read_only")
    code = reader.code_checks(run_dir)
    el = None if held else reader.eligibility(status, integrity=reader.integrity_of(run_dir),
                                              destination=destination, code=code)
    return of(run_dir, status=status, phase={"phase": "record"} if held else {},
              eligibility=el, publication=reader.publication_of(run_dir), code=code)


# Sets graph["standing"] from of_run() for a run_graph.build result and, when there is a
# model, puts its recorded/assessment/approval labels on the "step:approve" node, in place.
# Returns: the same graph.
def apply_graph(graph: dict, run_dir: Path, *, destination: object) -> dict:
    model = of_run(run_dir, destination=destination)
    graph["standing"] = model
    if model is None:
        return graph
    for n in graph.get("nodes") or ():
        if n.get("id") == "step:approve":
            n["standing"] = {"recorded": model["recorded"]["label"],
                             "assessment": model["assessment"]["label"],
                             "approval": model["approval"]["label"]
                             + (f" ({model['approval']['reason']})" if model["approval"]["reason"]
                                else "")}
    return graph


__all__ = ("APPROVAL_LABEL", "ASSESSMENT_LABEL", "RECORDED", "apply_graph", "apply_view",
           "assessment", "of", "of_run")
