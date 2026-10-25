# harness/ui/scope_view.py
# Purpose: Describes a run paused before sending a call outside its approved scope, for "Approve the larger resume".
# Used by: harness.ui.reader.
#
# For a run that paused before sending (paused_scope, harness.subscription.request_limit):
# what it was about to do and why it stopped, for the run page's "Approve the larger
# resume". It also says whether that work would be repeated (a call a run of the
# lineage finished) or added, why the run needs it (the take-up record written before
# the pause), how many model requests the run used (its request ledger, read when the
# page asks), how many more model requests approving gives and the limit the resume
# would then have, and the checkpoint's state (for example that the run was already
# ended there with "Keep it stopped"). Read only.

from __future__ import annotations

from pathlib import Path


# Returns why the run needs the paused call, in words: the request limit sentence for a
# "limit" pause, else the detail of the latest matching resume_take_up "asked_again"
# audit entry (same role and round), else a sentence for repeated or for added work.
def _why_needed(audit: list[dict], call: dict, reason: str) -> str:
    if reason == "limit":
        return ("The work still to do needs more model requests than this run's limit "
                "allowed.")
    role, rnd = call.get("role"), call.get("round")
    said = next((e for e in reversed(audit) if e.get("event") == "resume_take_up"
                 and e.get("kind") == "asked_again" and e.get("agent_role") == role
                 and (rnd is None or e.get("round") in (rnd, None))), None)
    if said and said.get("detail"):
        return str(said["detail"])
    if call.get("finished_before") or call.get("send") == "continue":
        return ("This run could not take up the earlier answer as it is now, so the "
                "workflow would ask it again.")
    return ("The workflow went on past where the approved plan expected the run to end "
            "(an answer meant more work).")


# Builds the run page's scope panel for a paused_scope run.
# Inputs: reads the latest checkpoint (used only when its kind is resume_scope), its
#   state, the latest resume_plan_approved entry of audit.jsonl and the request ledgers
#   of the run and of the runs it continues.
# Returns: None unless status is "paused_scope"; else {"reason" ("limit" or "outside"),
#   "detail", "role", "role_words", "round", "used", "settled", "open", "left", "limit",
#   "work" ("repeated" or "added" for an outside call), "why_needed", "extra_requests",
#   "new_limit", "task", "total", "checkpoint_id", "state", "plan_sha256",
#   "approved_by", "planned_calls"}. "used", "settled", "open" and "left" are the
#   ledger's when the page is read (request_ledger.consumed, the count the Details line
#   shows too), never the count written at the pause: calls running then may settle
#   requests after it. A run with no ledger count gives the count at the pause as
#   "used". "detail" is the pause's sentence without an earlier record's counts
#   (request_limit.timeless). extra_requests is twice the limit (capped at
#   request_budget.ceiling()) for a limit pause, else the call's upper per-call
#   estimate; new_limit is None when unknown. "task" is the task's count, read now
#   (request_budget.task_count: "authorized", "used", "open", "left", "runs",
#   "unknown", "unbounded"); its "left" is the most a resume is given by default,
#   without approval. A limit pause's approval gives the resume new_limit requests of its own on
#   top of the task's "used"; "total" is the two together (None when "used" is not
#   known). An unreadable checkpoint, audit record or ledger gives empty values.
def view(run_dir: Path, status: str) -> dict | None:
    if status != "paused_scope":
        return None
    from harness.record import checkpoints
    from harness.record.jsonl import read_jsonl
    from harness.record.work_plan import role_words

    cp = None
    try:
        cp = checkpoints.latest(Path(run_dir))
        content = (cp or {}).get("content") or {}
    except Exception:  # noqa: BLE001 - a panel, never a reason the page fails
        content = {}
    if content.get("kind") != "resume_scope":
        content, cp = {}, None
    try:
        audit = list(read_jsonl(Path(run_dir) / "audit.jsonl"))
    except Exception:  # noqa: BLE001 - said without it
        audit = []
    approved = next((e for e in reversed(audit) if e.get("event") == "resume_plan_approved"),
                    {}) or {}
    call = content.get("call") or {}
    reason = content.get("reason") or ""
    limit = content.get("limit")
    # What approving gives (harness.cli._request_limit_setup computes the
    # same): for a limit pause, a resume with twice the limit, all of it more
    # requests (a resume counts its own); for a call outside the plan, that
    # call's own upper estimate on top of the plan's limit. Never above the
    # most a run can be given (Settings → Execution).
    per = None
    for r in (approved.get("estimate") or {}).get("per_role") or []:
        if r.get("role") == call.get("role"):
            per = (r.get("requests_per_call") or [1, None])[1]
    from harness.subscription import request_budget, request_ledger, request_limit

    try:
        counted = request_ledger.consumed(Path(run_dir))
    except Exception:  # noqa: BLE001 - said with the count at the pause
        counted = {}
    used = counted.get("requests")
    try:
        task = request_budget.task_count(Path(run_dir))
    except Exception:  # noqa: BLE001 - said without it
        task = {}
    top = request_budget.ceiling()
    if reason == "limit":
        extra = min(2 * int(limit or 0), top) or None
    else:
        extra = int(per or 0) or None
    state = ""
    if cp is not None:
        try:
            state = str((checkpoints.state_of(Path(run_dir), cp["checkpoint_id"]) or {})
                        .get("state") or "")
        except Exception:  # noqa: BLE001
            state = ""
    new_limit = ((extra if reason == "limit" else min(int(limit) + extra, top))
                 if isinstance(limit, int) and extra else None)
    task_used = task.get("used") if task and not task.get("unbounded") else None
    return {"reason": reason, "detail": request_limit.timeless(str(content.get("detail") or "")),
            "role": call.get("role") or "", "role_words": role_words(call.get("role") or ""),
            "round": call.get("round"), "used": content.get("used") if used is None else used,
            "settled": counted.get("settled"), "open": counted.get("open") or 0,
            "left": counted.get("left"), "limit": limit,
            "work": ("repeated" if call.get("finished_before") or call.get("send") == "continue"
                     else "added") if reason == "outside" else "",
            "why_needed": _why_needed(audit, call, reason),
            "extra_requests": extra,
            "new_limit": new_limit,
            "task": {k: task.get(k) for k in ("authorized", "used", "open", "left", "runs",
                                              "unknown", "unbounded")} if task else None,
            "total": task_used + new_limit
            if reason == "limit" and isinstance(task_used, int) and new_limit else None,
            "checkpoint_id": (cp or {}).get("checkpoint_id") or "",
            "state": state,
            "plan_sha256": approved.get("plan_sha256") or content.get("plan_sha256") or "",
            "approved_by": approved.get("approved_by") or "",
            "planned_calls": sum(1 for it in approved.get("items") or []
                                 if it.get("decision") in ("take_up_then_continue", "ask_again",
                                                           "new")
                                 and not it.get("may_ask_again"))}


__all__ = ("view",)
