# harness/ui/resume_words.py
# Purpose: Says what a resume of a run would do, in the run page's words, from the resume preview's computation.
# Used by: harness.ui.server.
#
# The page says what a resume will do from the same computation as "harness
# resume-preview" (harness.record.resume_needs over harness.record.resume_preview),
# not from the conversation store alone: that could say a finished call is answered
# from the records while the preview, which checks whether each call is still the same
# call to this build and whether the saved workflow still runs, says it is asked again
# or that the resume does not start. "starts" and "refusals" say whether "harness
# resume" would start and why not; "lines" list the finished calls taken up (not asked
# or paid for again), those asked again and why, recovered answers, and recorded checks
# computed again. Read only; results are cached per (run, configuration file).

from __future__ import annotations

import threading
from pathlib import Path

# One entry per (run folder, config path): the records' stamp it was
# computed for and the words. A live run's records change often; keying on
# the stamp too would keep one entry per change.
_CACHE: dict[tuple, tuple[tuple, dict]] = {}
_LOCK = threading.Lock()
_ROLE_WORD = {"rnd_compare": "research", "test_engineer": "test engineer", "builder": "builder",
              "security_reviewer": "security reviewer", "architecture_reviewer": "architecture reviewer",
              "synthesizer": "coordinator", "browser_acceptance": "browser acceptance",
              "visual_inspector": "visual inspection", "dependency_check": "dependency check",
              "escalation": "escalation summary", "planner": "planner", "spec": "Task Planner",
              "evaluator": "evaluator", "documentation": "documentation"}


# Returns a role's words for the page, the role id itself when unknown, or "a call".
def _role(r: str | None) -> str:
    return _ROLE_WORD.get(str(r or ""), str(r or "a call"))


# Returns words(...) of the run's resume preview (resume_needs.report for config_path).
# Returns: the words dict, or {"error": <text up to 300 characters>} when the report
#   raised or reported an error, or cannot be put in words (a malformed plan row); errors
#   are not cached.
# Side effects: Caches the result per (run_dir, config_path) until the records' stamp changes.
def summary(run_dir: Path, config_path: Path) -> dict:
    run_dir = Path(run_dir)
    from harness.record.resume_needs import records_stamp

    key, stamp = (str(run_dir), str(config_path)), records_stamp(run_dir)
    with _LOCK:
        hit = _CACHE.get(key)
        if hit is not None and hit[0] == stamp:
            return hit[1]
    try:
        # The same computation (and cache) the resume's start checks read
        # (harness.record.resume_needs).
        from harness.record import resume_needs

        rep = resume_needs.report(run_dir, Path(config_path))
    except Exception as exc:  # noqa: BLE001 - said as not computed, never a failed page
        return {"error": f"what a resume would do could not be computed: {exc}"[:300]}
    if rep.get("error"):
        return {"error": rep["error"]}
    try:
        out = words(rep)
    except (KeyError, TypeError, ValueError) as exc:
        return {"error": f"what a resume would do could not be put in words ({exc!r})"[:300]}
    with _LOCK:
        _CACHE[key] = (stamp, out)
    return out


# Says a resume preview report for the page.
# Inputs: rep is resume_needs.report's result; finished calls are judged by its
#   "finished" verdicts (take_up / ask_again) when present, else by "call_identities".
# Returns: {"starts", "refusals", "unrecoverable" (a refusal other than the working copy's),
#   "lines", "plan", "needs_routes", "no_route_needed",
#   "taken_up", "asked_again", "recovered", "computed_again", "continued",
#   "continues"}. A research identity that changed adds the research call to those asked again.
def words(rep: dict) -> dict:
    ids = [c for c in rep.get("call_identities") or [] if c.get("conversation_id")]
    finished = rep.get("finished")
    if finished is not None:
        # By the rule the resume applies: its text, else its place.
        same = [c for c in finished if c.get("verdict") == "take_up"]
        different = [c for c in finished if c.get("verdict") == "ask_again"]
    else:
        same = [c for c in ids if c.get("state") == "same call"]
        different = [c for c in ids if c.get("state") == "different call"]
    calls = rep.get("calls") or []
    recover = [c for c in calls if c.get("action") == "recover"]
    asked = [c for c in calls if c.get("action") == "ask_again"]
    # Taken up, then gone on with in its own thread (the delegation
    # correction).
    continued = [c for c in calls if c.get("action") == "take_up_then_continue"]
    research = rep.get("research_identity") or {}
    redone = [e for e in rep.get("evidence") or [] if not e.get("kept")]
    lines: list[str] = []
    refusals = list(rep.get("refusals") or [])
    if refusals:
        lines.append("A resume would not start: " + "; ".join(refusals).rstrip(".") + ".")
    if same:
        lines.append(f"{len(same)} finished " + ("call is the same call to this version and is"
                                                  if len(same) == 1 else
                                                  "calls are the same calls to this version and are")
                     + " taken up from this run's records: not asked or paid for again.")
    if research.get("state") == "different call" and not any(
            c.get("role") == "rnd_compare" for c in different):
        different = [*different, {"role": "rnd_compare"}]
    if different:
        lines.append(f"{len(different)} finished "
                     + ("call is a different call to this version (its task text or instructions"
                        if len(different) == 1 else
                        "calls are different calls to this version (their task text or instructions")
                     + " changed since): asked again, and paid again: "
                     + ", ".join(sorted({_role(c.get('role')) for c in different})) + ".")
    if recover:
        lines.append(f"{len(recover)} " + ("call the run ended without an answer is answered from its"
                                            if len(recover) == 1 else
                                            "calls the run ended without an answer are answered from their")
                     + " runtime's own record, with no request: "
                     + ", ".join(sorted({_role(c.get('role')) for c in recover})) + ".")
    if asked:
        lines.append(f"{len(asked)} " + ("call the run ended without an answer is" if len(asked) == 1
                                          else "calls the run ended without an answer are")
                     + " asked again: "
                     + ", ".join(sorted({_role(c.get('role')) for c in asked})) + ".")
    for c in continued:
        lines.append(f"{_role(c.get('role'))}: " + str(c.get("detail") or "").rstrip(".") + ".")
    if redone:
        lines.append(f"{len(redone)} recorded " + ("check is" if len(redone) == 1 else "checks are")
                     + " computed again: "
                     + "; ".join(f"{e.get('check')} ({e.get('why')})" for e in redone[:4]) + ".")
    # Which agents need a usable connection, and which need none because every
    # call they made is taken up (harness.record.resume_needs).
    needs = rep.get("route_needs") or {}
    lines += list(needs.get("lines") or [])
    # Refusals a person can fix on the run page (its working copy, located or restored)
    # leave it recoverable; any other means no resume of this run will start.
    copy_refusal = (rep.get("working_copy") or {}).get("refusal")
    return {"starts": not refusals, "refusals": refusals, "lines": lines,
            "unrecoverable": any(r != copy_refusal for r in refusals),
            "plan": plan_words(rep),
            "needs_routes": sorted(needs.get("needed") or {}),
            "no_route_needed": sorted(needs.get("settled") or {}),
            "taken_up": len(same), "asked_again": len(different) + len(asked),
            "recovered": len(recover), "computed_again": len(redone),
            "continued": len(continued), "continues": rep.get("continues") or ""}


# Says the resume's work plan (harness.record.work_plan) for the page.
# Returns: {"sha256", "reused", "reused_roles", "to_make", "per_role", "requests_low",
#   "requests_high", "rest_open", "uncertainty", and the request limit fields "limit",
#   "limit_by", "limit_default", "limit_basis", "limit_kind", "lineage_used",
#   "limit_approve_above", "limit_ceiling", "expected", "worst_case"}; None when the
#   report's plan has no items list. "to_make" holds the items that send a request and
#   are not marked may_ask_again.
# Errors: KeyError when a plan item or estimate row lacks a required key (not caught here).
def plan_words(rep: dict) -> dict | None:
    from harness.record import work_plan

    plan = rep.get("plan") or {}
    if plan.get("items") is None:
        return None
    items = plan["items"]
    est = plan.get("estimate") or {}
    reused = [it for it in items if it["decision"] == work_plan.TAKE_UP]
    rows = []
    for r in est.get("per_role") or []:
        if not (r["calls"] or r["may"]):
            continue
        lo, hi = r["requests_per_call"]
        rows.append({"role": r["role"], "words": r["words"], "calls": r["calls"], "may": r["may"],
                     "per_call": [lo, hi], "recorded": r.get("recorded"),
                     "searches": r.get("searches") or 0})
    limit = rep.get("request_limit") or {}
    return {"sha256": plan.get("sha256") or "", "reused": len(reused),
            # A take-up item with no role (the identity check itself failed, so
            # resume_preview gives one row for all) names no one.
            "reused_roles": sorted({work_plan.role_words(it["role"]) for it in reused}
                                   - {""}),
            "to_make": [{"role": it["role"], "words": work_plan.role_words(it["role"]),
                         "round": it.get("round"), "decision": it["decision"],
                         "reason": it["reason"]}
                        for it in items if it["decision"] in work_plan.SENDS
                        and not it.get("may_ask_again")],
            "per_role": rows, "requests_low": est.get("requests_low"),
            "requests_high": est.get("requests_high"), "rest_open": bool(plan.get("rest_open")),
            "uncertainty": list(plan.get("uncertainty") or []),
            "limit": limit.get("limit"), "limit_by": limit.get("by") or "",
            # The default and how it was reached (harness.subscription.request_budget):
            # one line on the page; above it needs "Approve the larger budget".
            "limit_default": limit.get("default"), "limit_basis": limit.get("basis") or "",
            "limit_kind": limit.get("kind") or "", "lineage_used": limit.get("lineage_used") or 0,
            "limit_approve_above": limit.get("approve_above"), "limit_ceiling": limit.get("ceiling"),
            # What the resume is expected to send, and at most.
            "expected": limit.get("expected"), "worst_case": limit.get("worst_case")}


__all__ = ("plan_words", "summary", "words")
