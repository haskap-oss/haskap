# harness/record/work_plan.py
# Purpose: Computes a resume's work plan: one decision, and why, for each call it would make.
# Used by: harness.cli, harness.record.resume_preview, harness.subscription.request_limit,
#   harness.ui.{resume_words,scope_view}.
# The one selection the preview shows and the resumed run is held to. Decisions:
# take_up (finished in a run of the lineage and still the same call: its answer is used,
# no request); take_up_then_continue (taken up, then its own thread goes on once for the
# search its task needs or a correction: requests); ask_again (made again, with the
# reason); new (work no run of the lineage did). A taken-up call after a call that sends
# may itself be asked again if the new answer differs (`may_ask_again`): the plan's known
# uncertainty, allowed by it and said in the preview.
# `compute` is what `harness resume-preview` shows and what `harness resume` records
# (`resume_plan_approved`) and harness.subscription.request_limit holds the run to; both
# compute it from the same records. A resume started from the page passes the digest of
# the plan the person saw (`--approved-plan`); harness.cli computes the plan again and
# refuses to start when the digest differs. When the plan cannot be computed, a resume
# started with an approved plan (or an approved larger resume) is refused; any other
# runs without a plan, under the request limit given or the default one. With rest_open the plan also
# holds the rest of the workflow from the last round the lineage reached (last_round,
# passed). The estimate is of model
# requests (each call's own request bound, and what the lineage recorded for the role);
# requests are counted by Haskap, a provider's token or percent quota is not known here.

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

TAKE_UP = "take_up"
TAKE_UP_THEN_CONTINUE = "take_up_then_continue"
ASK_AGAIN = "ask_again"
NEW = "new"
# The decisions that send requests.
SENDS = (TAKE_UP_THEN_CONTINUE, ASK_AGAIN, NEW)
# How likely a call that may be asked again is, for the expected figure: no
# recording says, so even odds.
MAY_LIKELIHOOD = 0.5
# Roles a run may end with again whatever it decides: the escalation summary
# is written again when the run escalates with other facts.
_ENDING_ROLES = ("escalation",)
ROLE_WORDS = {"rnd_compare": "Research", "test_engineer": "Test engineer", "builder": "Builder",
              "security_reviewer": "Security reviewer",
              "architecture_reviewer": "Architecture reviewer", "synthesizer": "Coordinator",
              "browser_acceptance": "Browser acceptance", "visual_inspector": "Visual inspector",
              "dependency_check": "Dependency check", "escalation": "Escalation summary",
              "documentation": "Documentation", "planner": "Task planner", "helper": "Helper"}


# Returns: The display name of a role.
def role_words(role: str) -> str:
    return ROLE_WORDS.get(role, str(role or "").replace("_", " ").capitalize())


# Returns: One plan item for call `c`: role, round, conversation_id, decision, reason, its
#   from_run when set, and any non-empty extra fields.
def _item(c: dict, decision: str, reason: str, **more) -> dict:
    out = {"role": c.get("role"), "round": c.get("round"),
           "conversation_id": c.get("conversation_id") or "", "decision": decision,
           "reason": reason}
    if c.get("from_run"):
        out["from_run"] = c["from_run"]
    out.update({k: v for k, v in more.items() if v not in (None, "", False)})
    return out


# Where a call comes in the workflow: before the rounds, in a round (by
# round, then by its place in it), at the gate. A taken-up call after one made
# again may read differently; one before it cannot (the lineage lists calls by
# run, not in the workflow's order).
_BEFORE = {"planner": 0, "rnd_compare": 1, "test_engineer": 2}
_IN_ROUND = {"builder": 0, "documentation": 1, "browser_acceptance": 2, "visual_inspector": 3,
             "security_reviewer": 5, "architecture_reviewer": 6, "synthesizer": 7}
_AT_GATE = {"dependency_check": 0, "escalation": 1}


# Returns: An item's sort key in workflow order: before the rounds, by round and place in
#   it, then at the gate.
def _order(it: dict) -> tuple:
    role, rnd = str(it.get("role") or ""), it.get("round")
    if rnd is None and role in _AT_GATE:
        return (2, 0, _AT_GATE[role])
    if rnd is None:
        return (0, 0, _BEFORE.get(role, 9))
    return (1, int(rnd), _IN_ROUND.get(role, 9))


# Returns: The last round a run of the lineage reached among a plan's items (a call in it,
#   finished or not), or None when no item is in a round: where the rest of the workflow
#   starts.
def last_round(items: list[dict]) -> int | None:
    rounds = []
    for it in items:
        try:
            rounds.append(int(it["round"]))
        except (KeyError, TypeError, ValueError):
            continue
    return max(rounds) if rounds else None


# Returns: True when a new call of `role` in round `rnd` is in the part of the workflow
#   the lineage had already passed, so not in the rest of the workflow a plan with
#   rest_open allows: a round before `last` (last_round), or a role that comes before the
#   rounds (_BEFORE) once they began. A call in the last round or a later one (a round the
#   gate sends back included), at the gate, or of a role with no known place, is the rest.
def passed(role: str, rnd, last: int | None) -> bool:
    if last is None:
        return False
    if rnd is None:
        return str(role or "") in _BEFORE
    try:
        return int(rnd) < last
    except (TypeError, ValueError):
        return False


# Returns: True when the rest of the workflow is the resume's work too: a loop run, or a run
#   whose last outcome is missing or resumable.
def _rest_open(report: dict, audit_loop: bool) -> bool:
    from harness.record.statuses import RESUMABLE, RESUMABLE_WITH_APPROVAL

    if audit_loop:
        return True
    ended = (report.get("ended") or {}).get("ticket_outcome")
    return ended is None or ended in RESUMABLE | RESUMABLE_WITH_APPROVAL


# Builds the plan from a preview report (harness.record.resume_preview.preview).
# Inputs: loop marks a loop run; bounds, recorded and search_per_call feed the estimate.
# Returns: {"items", "rest_open", "estimate", "uncertainty", "sha256"}. Items come from the
#   finished calls' verdicts (a not-checked call is a take_up that may be asked again), then
#   from calls left unfinished (recover is a take_up; ask_again, continue and
#   take_up_then_continue are ask_again; other actions are left out); take_up items
#   after the first sending item, at risk, or of an ending role are marked may_ask_again;
#   without rest_open, a conditional escalation item is added unless one is planned.
def from_report(report: dict, *, loop: bool = False, bounds: dict | None = None,
                recorded: dict | None = None, search_per_call: dict | None = None) -> dict:
    items: list[dict] = []
    seen: set[str] = set()
    for c in report.get("finished") or []:
        v = c.get("verdict")
        conv = str(c.get("conversation_id") or "")
        seen.add(conv)
        why = str(c.get("by") or "")
        if v == TAKE_UP:
            it = _item(c, TAKE_UP, f"finished, the same call now (found by {why})")
        elif v == TAKE_UP_THEN_CONTINUE:
            it = _item(c, TAKE_UP_THEN_CONTINUE, why)
        elif v == ASK_AGAIN:
            it = _item(c, ASK_AGAIN, why)
        elif v == "not_checked":
            it = _item(c, TAKE_UP, "finished; whether it is the same call now could not be "
                       f"checked ({why})", may_ask_again=f"not checked: {why}")
        else:
            continue
        items.append(it)
    for c in report.get("calls") or []:
        conv = str(c.get("conversation_id") or "")
        if conv in seen or c.get("origin_status") == "completed":
            continue
        seen.add(conv)
        a = c.get("action")
        detail = str(c.get("detail") or "")
        if a == "recover":
            items.append(_item(c, TAKE_UP, "it ended without an answer; the answer is taken from "
                               "its runtime's own record, with no request"))
        elif a in ("ask_again", "continue", "take_up_then_continue"):
            it = _item(c, ASK_AGAIN, ("it ended without an answer; its own session goes on"
                                      if a == "continue" else
                                      "it ended without an answer, so it is asked again")
                       + (f" ({detail.rstrip('.')})" if detail else ""))
            items.append(it)
    # What follows a call made again may read differently: said, and allowed.
    at_risk = {str(c.get("conversation_id") or "") for c in report.get("at_risk") or []}
    sends = [it for it in items if it["decision"] in SENDS]
    if sends:
        first = min(sends, key=_order)
        for it in items:
            if it["decision"] == TAKE_UP and not it.get("may_ask_again") \
                    and _order(it) > _order(first):
                it["may_ask_again"] = (f"its input may change if {role_words(first['role'])}"
                                       " answers differently")
    for it in items:
        if it["decision"] == TAKE_UP and it["conversation_id"] in at_risk \
                and not it.get("may_ask_again"):
            it["may_ask_again"] = "a check it was given is computed again"
        if it["decision"] == TAKE_UP and it.get("role") in _ENDING_ROLES \
                and not it.get("may_ask_again"):
            it["may_ask_again"] = "written again if the run escalates with other facts"
    rest_open = _rest_open(report, loop)
    if not rest_open and not any(it.get("role") in _ENDING_ROLES for it in items):
        items.append({"role": "escalation", "round": None, "conversation_id": "",
                      "decision": NEW, "reason": "only if the run escalates",
                      "may_ask_again": "only if the run escalates"})
    plan = {"items": items, "rest_open": rest_open}
    plan["estimate"] = estimate(items, rest_open=rest_open, bounds=bounds or {},
                                recorded=recorded or {}, search_per_call=search_per_call or {})
    plan["uncertainty"] = uncertainty(items, rest_open=rest_open)
    plan["sha256"] = digest(plan)
    return plan


# Returns: The plan's identity: SHA-256 of each item's role, round, conversation, decision
#   and may_ask_again flag, and rest_open (not its wording).
def digest(plan: dict) -> str:
    rows = [[it.get("role"), it.get("round"), it.get("conversation_id"), it.get("decision"),
             bool(it.get("may_ask_again"))] for it in plan.get("items") or []]
    blob = json.dumps({"items": rows, "rest_open": bool(plan.get("rest_open"))},
                      sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()


# Estimates the planned model requests per role and in total, as a range.
# Returns: {"label": "estimate", per_role, requests_low (one per call that sends),
#   requests_high (each call's request bound plus one nudge; None when a role's bound is
#   unknown), requests_expected, requests_extra, requests_extra_high, rest_of_workflow,
#   basis}. Never a provider cost.
def estimate(items: list[dict], *, rest_open: bool, bounds: dict, recorded: dict,
             search_per_call: dict) -> dict:
    per: dict[str, dict] = {}
    for it in items:
        role = str(it.get("role") or "")
        row = per.setdefault(role, {"role": role, "words": role_words(role), "calls": 0,
                                    "may": 0, "taken_up": 0, "bound": bounds.get(role),
                                    "recorded": recorded.get(role), "searches": 0})
        if it["decision"] in SENDS and not it.get("may_ask_again"):
            row["calls"] += 1
            row["searches"] += int(search_per_call.get(role) or 0)
        elif it["decision"] in SENDS or it.get("may_ask_again"):
            row["may"] += 1
        else:
            row["taken_up"] += 1
    low = high = 0
    expected = extra = extra_hi = 0.0
    for row in per.values():
        b = row["bound"]
        per_hi = (int(b) + 1) if b else None
        row["requests_per_call"] = [1, per_hi]
        low += row["calls"]
        # Expected: each planned call at its kind's recorded requests, one that
        # may be asked again at even odds (harness.workflow.estimate).
        expected += (row["calls"] + MAY_LIKELIHOOD * row["may"]) * _per_call(row["role"])
        if per_hi is not None:
            # A call that may be asked again: at most twice what the role's
            # calls used before, where the lineage recorded it.
            rec = row.get("recorded")
            may_hi = min(per_hi, 2 * int(rec[1])) if rec else per_hi
            high += per_hi * row["calls"] + may_hi * row["may"]
    # What a resume sends on top of its workflow's rest when the rest runs:
    # a taken-up call that goes on, and a new call.
    for it in items:
        if it["decision"] in (TAKE_UP_THEN_CONTINUE, NEW) and not it.get("may_ask_again"):
            extra += _per_call(str(it.get("role") or ""))
            b = bounds.get(str(it.get("role") or ""))
            extra_hi += (int(b) + 1) if b else 0
    known = all(r["bound"] for r in per.values() if r["calls"] or r["may"])
    return {"label": "estimate", "per_role": sorted(per.values(), key=lambda r: r["role"]),
            "requests_low": low, "requests_high": high if known else None,
            "requests_expected": math.ceil(expected - 1e-9),
            "requests_extra": math.ceil(extra - 1e-9), "requests_extra_high": int(extra_hi),
            "rest_of_workflow": rest_open,
            "basis": ("at least one request per planned call, at most each call's own request "
                      "bound (plus one answer-only nudge); a call that may be asked again at most "
                      "twice what that role's calls used before; requests are counted by "
                      "Haskap, a provider's token or percent quota is not known here")}


# Returns: The expected requests per call of a role (harness.workflow.estimate.per_call).
def _per_call(role: str) -> float:
    from harness.workflow import estimate

    return estimate.per_call(role)


# Returns: The plan's known uncertainty in sentences: each taken-up call that may be asked
#   again, and what happens after the planned calls.
def uncertainty(items: list[dict], *, rest_open: bool) -> list[str]:
    out = []
    for it in items:
        if it.get("may_ask_again") and it["decision"] == TAKE_UP:
            out.append(f"{role_words(it['role'])}"
                       + (f" (round {it['round']})" if it.get("round") is not None else "")
                       + f" may be asked again: {it['may_ask_again']}.")
    if rest_open:
        out.append("Then the rest of the workflow runs from where the run stopped: its calls "
                   "are made as the workflow makes them, each within its own request limit and "
                   "all within the resume's request limit. New work in a round before the one "
                   "where the run stopped, or before the rounds once they began, pauses the "
                   "run before it is sent and asks you first.")
    else:
        out.append("If a planned call's answer means more work (a new round, another check), "
                   "the run pauses before sending it and asks you first.")
    return out


# Returns: (fewest, most) requests each role's calls used across the lineage, from
#   `plan_call` records; unreadable runs are skipped.
def _recorded(run_dir: Path) -> dict:
    from harness.record import lineage
    from harness.record.jsonl import read_jsonl

    got: dict[str, list[int]] = {}
    for d in lineage.dirs(run_dir):
        try:
            rows = read_jsonl(d / "audit.jsonl")
        except Exception:  # noqa: BLE001,S112 - an unreadable run tells nothing
            continue
        for e in rows:
            if e.get("event") == "plan_call" and int(e.get("requests") or 0) > 0:
                got.setdefault(str(e.get("role")), []).append(int(e["requests"]))
    return {r: [min(v), max(v)] for r, v in got.items()}


# Returns: Each planned role's request bound per call as this version applies it
#   (harness.subscription.plan_role.request_bound); {} when it cannot be computed.
def _bounds(run_dir: Path, report: dict, config_path: Path | None, definition: dict | None) -> dict:
    roles = {str(it.get("role")) for it in report.get("finished") or []}
    roles |= {str(c.get("role")) for c in report.get("calls") or []}
    roles |= {"escalation", "browser_acceptance"}
    try:
        from harness.record import resume_preview
        from harness.record.jsonl import read_jsonl
        from harness.subscription import plan_role
        from harness.workflow import definition as wf

        audit = list(read_jsonl(Path(run_dir) / "audit.jsonl"))
        start = next(e for e in audit if e.get("event") == "run_start")
        config = resume_preview._config(start, config_path)
        if definition is not None:
            config = wf.compile_config(definition, config, config_path)
        return {r: plan_role.request_bound(config, r)[0] for r in roles if r}
    except Exception:  # noqa: BLE001 - unknown bounds: the estimate says so
        return {}


# Computes the plan of resuming run_dir from the preview's own computation (computed here,
#   without the ticket check, when `report` is not given). Read only.
# Returns: from_report's plan.
def compute(run_dir: Path, *, config_path: Path, state_dir: Path | None = None,
            report: dict | None = None) -> dict:
    from harness.record import resume_preview
    from harness.subscription import search_cap

    run_dir = Path(run_dir)
    if report is None:
        report = resume_preview.preview(run_dir, config_path=config_path, state_dir=state_dir,
                                        check_ticket=False)
    audit = resume_preview._audit(run_dir)
    loop = any(e.get("event") in resume_preview._LOOP_EVENTS for e in audit)
    from harness.workflow import definition as wf

    definition = wf.load_saved(run_dir)
    return from_report(report, loop=loop,
                       bounds=_bounds(run_dir, report, config_path, definition),
                       recorded=_recorded(run_dir), search_per_call=dict(search_cap.PER_CALL))


# Returns: The plan as plain lines for the preview text and the page, with the request
#   limit (a dict from the preview, an int, or None).
def render(plan: dict, limit: int | None = None) -> list[str]:
    items = plan.get("items") or []
    reused = [it for it in items if it["decision"] == TAKE_UP]
    rerun = [it for it in items if it["decision"] in SENDS]
    lines = [(f"work plan (plan {str(plan.get('sha256'))[:12]}): {len(reused)} finished call(s) "
              f"reused, {len(rerun)} call(s) to make")]
    for it in rerun:
        lines.append(f"  {it['decision'].upper()}: {role_words(it['role'])}"
                     + (f" round {it['round']}" if it.get("round") is not None else "")
                     + f" -- {it['reason']}")
    est = plan.get("estimate") or {}
    for r in est.get("per_role") or []:
        if not (r["calls"] or r["may"]):
            continue
        lo, hi = r["requests_per_call"]
        lines.append(f"  estimate: {r['words']}: {r['calls']} call(s)"
                     + (f" (+{r['may']} that may be asked again)" if r["may"] else "")
                     + f", {lo}-{hi if hi else '?'} model requests per call"
                     + (f" (recorded before: {r['recorded'][0]}-{r['recorded'][1]})"
                        if r.get("recorded") else "")
                     + (f", up to {r['searches']} web search(es)" if r.get("searches") else ""))
    hi = est.get("requests_high")
    exp = est.get("requests_expected")
    lines.append("  estimate: " + (f"about {exp} model requests expected; " if exp is not None
                                   else "") +
                 f"{est.get('requests_low', 0)}-{hi if hi is not None else '?'} in all at the "
                 "fewest and the most (an estimate: each call at one request and at its own "
                 "request bound; "
                 "requests are counted by Haskap, a provider's quota in tokens or percent is not "
                 "known here)")
    for u in plan.get("uncertainty") or []:
        lines.append(f"  uncertain: {u}")
    if isinstance(limit, dict):
        # The resume's limit as the preview has it (harness.subscription.request_budget).
        lines.append("  " + str(limit.get("line") or f"Request limit: {limit.get('limit')}")
                     + " -- hard: the run pauses before sending past it")
        return lines
    lines.append("  request limit: " + (
        f"{limit} model requests for this resume (hard: the run pauses before sending past it)"
        if limit else "none set for this resume (each call's own request bound applies; set one "
        "with --request-limit N)"))
    return lines


__all__ = ("ASK_AGAIN", "NEW", "SENDS", "TAKE_UP", "TAKE_UP_THEN_CONTINUE", "compute",
           "digest", "estimate", "from_report", "render", "role_words")
