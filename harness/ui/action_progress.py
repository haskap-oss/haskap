# harness/ui/action_progress.py
# Purpose: The stage list of the last approved Git operation or of the last revision a person asked
#   for, from their durable records and the liveness of the process doing the work (the publish
#   lock or the publisher child, a revision run's heartbeat and process), for the Approve tab's
#   stage indicator.
# Used by: harness.ui.server (UIState.action_progress: GET /api/run/<id>/action-progress and the
#   live view's action_progress).
#
# Every stage shown has a record or is the step the work is at now: an approval is never said
# to be accepted before its authorization is recorded, a stage is "done" only when a record says
# it ended (or a later stage of the same sequence started), and a process that is gone reads as
# stopped, never as an endless "working". Nothing here asks GitHub, a model or a process; the
# caller gives what it read.

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import datetime

from harness.github.record import (
    EXPIRED_WORDS,
    FINISHES,
    auth_outcome,
    ended_by,
    expired,
    state_words,
)

# The stages of each Git operation, in the order its publisher carries them out
# (harness.github.stages.execute): only the stages the operation has.
PUBLICATION_STAGES = {
    "prepare_commit": ("authorized", "validate", "prepare", "done"),
    "push_branch": ("authorized", "validate", "prepare", "check_repository", "push", "done"),
    "direct_commit": ("authorized", "validate", "prepare", "check_repository", "push", "done"),
    "push_revision": ("authorized", "validate", "prepare", "check_repository", "push", "done"),
    "open_pr": ("authorized", "validate", "prepare", "check_repository", "push", "open_pr",
                "done"),
    "mark_ready": ("authorized", "check_pr", "mark_ready", "done"),
    "merge_pr": ("authorized", "check_pr", "merge", "done"),
}
# The stage of each journal step name (harness.github.stages._Journal; "verify" is the step
# before the first one recorded, as a failure names it).
_STEP_STAGE = {"verify": "validate", "start": "validate", "starting": "validate",
               "prepare": "prepare", "check_repository": "check_repository",
               "create_base": "push", "push": "push", "open_pr": "open_pr",
               "check_pr": "check_pr", "mark_ready": "mark_ready", "merge": "merge",
               "delete_branch": "merge"}
# The record that ends a stage of the operation's own Git work.
_EVENT_STAGE = {"commit_prepared": "prepare", "pushed": "push", "pr_opened": "open_pr",
                "pr_marked_ready": "mark_ready", "merged": "merge"}

# The revision stages, in order (harness.record.revision journal, then the revision run's audit
# log). "clarify" is shown only while a clarification is asked for.
REVISION_STAGES = ("feedback", "facts", "clarify", "planning", "revising", "checks", "review",
                   "ready")
REVISION_LABELS = {"feedback": "Feedback received", "facts": "Reviewing existing work",
                   "clarify": "Waiting for clarification", "planning": "Planning changes",
                   "revising": "Revising candidate", "checks": "Running checks",
                   "review": "Review independently", "ready": "Ready for your review"}
# The revision phase (UIState.revision_view) that waits for the person's answer in a
# clarification conversation (journal: revision_clarifying, then revision_clarified).
CLARIFY_PHASES = frozenset({"clarifying"})
# How long, in seconds, a living process may record nothing before the page says it is quiet
# (still working): a builder or a check can take minutes between two records.
QUIET_AFTER = 90.0
# The checks of a revision run that are its own checks; an evidence re-run is part of review.
_CHECKS = frozenset({"tests", "efficacy", "acceptance_tests", "app_launch"})


# Returns: The label of publication stage sid for authorization auth.
def _pub_label(sid: str, auth: Mapping) -> str:
    op = str(auth.get("operation") or "")
    if sid == "push":
        return {"push_revision": "Updating the branch",
                "direct_commit": "Pushing to " + str(auth.get("base") or "the default branch")
                }.get(op, "Publishing branch")
    if sid == "open_pr":
        return ("Creating draft pull request" if auth.get("draft", True) is not False
                else "Creating pull request")
    return {"authorized": "Approval recorded", "validate": "Validating candidate",
            "prepare": "Preparing commit", "check_repository": "Checking the repository",
            "check_pr": "Checking the pull request", "mark_ready": "Marking ready for review",
            "merge": "Merging", "done": "Completed"}[sid]


# Returns: What the publication is doing at stage sid, as one short sentence naming that stage:
#   "Approval recorded." then "Approval recorded. Validating candidate." and "Approval recorded.
#   Preparing commit." until the commit is prepared, then "Checking the repository.",
#   "Publishing branch." (or to the default branch, or updating the published branch),
#   "Opening pull request."; a pull request's own steps name it.
def _pub_doing(sid: str, auth: Mapping) -> str:
    n = auth.get("pr_number")
    pr = f"pull request #{n}" if n else "the pull request"
    op = str(auth.get("operation") or "")
    if op in ("mark_ready", "merge_pr") and sid in ("authorized", "validate", "check_pr"):
        return f"Approval recorded. Checking {pr}."
    if sid == "push":
        return {"direct_commit": f"Publishing to {auth.get('base') or 'the default branch'}.",
                "push_revision": "Updating the branch."}.get(op, "Publishing branch.")
    return {"authorized": "Approval recorded.",
            "validate": "Approval recorded. Validating candidate.",
            "prepare": "Approval recorded. Preparing commit.",
            "check_repository": "Checking the repository.",
            "open_pr": ("Opening draft pull request." if auth.get("draft", True) is not False
                        else "Opening pull request."),
            "mark_ready": f"Marking {pr} ready for review.",
            "merge": f"Merging {pr}."}.get(sid, "A Git operation is running.")


# Returns: The progress of the run's last authorization in records (publication journal), or
#   None when there is none, or a later decision ended it before it started.
# Inputs: alive says the publisher is running now (the publish lock held, or the publisher
#   process this UI started still running); exited is the exit code of a publisher this UI
#   started that ended without recording a result (else None); now is a POSIX time for tests.
def publication(records: Sequence[dict], *, alive: bool, exited: int | None = None,
                now: float | None = None) -> dict | None:
    auths = [r for r in records if r.get("event") == "authorized"]
    if not auths:
        return None
    auth = auths[-1]
    op = str(auth.get("operation") or "")
    plan = PUBLICATION_STAGES.get(op)
    if plan is None:
        return None
    aid = auth.get("auth_id")
    at = max(i for i, r in enumerate(records) if r is auth)
    mine = [r for r in records[at + 1:] if r.get("auth_id") == aid]
    if ended_by(records, auth) is not None and not mine:
        return None
    start: dict[str, str] = {"authorized": str(auth.get("ts") or "")}
    end: dict[str, str] = {"authorized": str(auth.get("ts") or "")}
    failed_at, failed_rec = "", None
    for r in mine:
        ev = r.get("event")
        if ev == "step":
            sid = _STEP_STAGE.get(str(r.get("step") or ""))
            if sid not in plan:
                continue
            if r.get("phase") == "start":
                start.setdefault(sid, str(r.get("ts") or ""))
                end.pop(sid, None)
                failed_at, failed_rec = "", None
            elif r.get("phase") == "done":
                end[sid] = str(r.get("ts") or "")
        elif ev in _EVENT_STAGE and _EVENT_STAGE[ev] in plan:
            end[_EVENT_STAGE[ev]] = str(r.get("ts") or "")
        elif ev == "failed":
            sid = _STEP_STAGE.get(str(r.get("step") or ""), "")
            failed_at = sid if sid in plan else ""
            failed_rec = r
        if ev == FINISHES.get(op):
            end["done"] = str(r.get("ts") or "")
    outcome = auth_outcome(records, auth)
    if outcome == "failed" and alive:
        # Try again resumed it: its publisher runs again from the step that failed.
        outcome = "pending"
        failed_at, failed_rec = "", None
    reached = [s for s in plan if s in start or s in end]
    furthest = plan.index(reached[-1]) if reached else 0
    # The step it is at: the furthest one started and not ended, else the one after the
    # furthest ended (validation, before any step is recorded).
    cur = plan[furthest] if plan[furthest] not in end else plan[min(furthest + 1, len(plan) - 1)]
    if outcome == "failed":
        cur = failed_at or cur
        if failed_at:
            # (A failure inside a later step than any recorded start, e.g. "verify".)
            furthest = max(furthest, plan.index(failed_at))
    last_ts = str((mine[-1] if mine else auth).get("ts") or "")
    out = {"kind": "publication", "operation": op, "started_at": str(auth.get("ts") or ""),
           "heartbeat_at": "", "last_record_at": last_ts, "alive": bool(alive),
           "quiet": False, "waiting_for": None, "requests": None, "ref": {"auth_id": aid}}
    if outcome == "done":
        cur = "done"
    ci = plan.index(cur)
    stages = []
    for i, sid in enumerate(plan):
        if outcome == "done" or i < ci:
            st = "done"
            ts = end.get(sid) or (start.get(plan[i + 1], "") if i + 1 < len(plan) else "")
        elif i == ci:
            st, ts = "active", start.get(sid) or (end.get(plan[i - 1], "") if i else "")
        else:
            st, ts = "pending", ""
        stages.append({"id": sid, "label": _pub_label(sid, auth), "state": st, "at": ts})
    stage_started = stages[ci]["at"] if outcome != "done" else ""
    if outcome == "done":
        pr = next((r for r in reversed(records) if r.get("event") in ("pr_opened", "merged",
                                                                       "pr_marked_ready")
                   and r.get("number")), {})
        gs = {"prepare_commit": "commit_prepared_locally", "push_branch": "published_to_branch",
              "direct_commit": "published_to_branch", "push_revision": "published_to_branch",
              "mark_ready": "pr_ready_for_review", "merge_pr": "merged"}.get(op)
        branch = auth.get("base") if op == "direct_commit" else auth.get("head_branch")
        if op == "open_pr":
            # The number GitHub gave when it opened the pull request (its pr_opened record).
            opened = next((r for r in reversed(mine) if r.get("event") == "pr_opened"), pr)
            words = ((("Draft pull request" if opened.get("draft", True) else "Pull request")
                      + f" #{opened['number']} opened") if opened.get("number") else
                     "Pull request opened")
        else:
            words = state_words({"git_state": gs, "pr_number": pr.get("number") or auth.get(
                "pr_number"), "branch": branch})
        out.update(state="done", words=words.rstrip(".") + ".")
    elif outcome == "failed":
        stages[ci]["state"] = "failed"
        err = str((failed_rec or {}).get("error") or "").strip().rstrip(".")
        out.update(state="failed", words=f"{stages[ci]['label']} did not finish"
                   + (f": {err}." if err else "."), waiting_for="authorization")
    elif alive:
        out.update(state="working", words=_pub_doing(cur, auth),
                   quiet=_age(last_ts, now) > QUIET_AFTER)
    elif exited is not None or (not mine and expired(records, auth, now)):
        # Never started, or its process ended before recording anything.
        if exited is None:
            stages[ci]["state"] = "pending"
            out.update(state="failed", words=EXPIRED_WORDS, waiting_for="authorization")
        else:
            stages[ci]["state"] = "paused"
            out.update(state="stopped", words=f"Publishing stopped: the publisher exited "
                       f"(code {exited}) before recording a result. Try again.")
    elif not mine and _age(auth.get("ts"), now) <= 30.0:
        # Just authorized: its publisher is starting (harness.github.record.START_GRACE); the
        # words name the stage shown active.
        out.update(state="working", words=_pub_doing(cur, auth))
    else:
        stages[ci]["state"] = "paused"
        out.update(state="stopped", words=f"Publishing stopped during "
                   f"{stages[ci]['label'].lower()}: its process ended without finishing. "
                   "Try again resumes it; the steps already done are reused.")
    done = [s["id"] for s in stages if s["state"] == "done"]
    out.update(stages=stages, current=cur, last_done=done[-1] if done else "",
               stage_started_at=stage_started)
    return out


# Returns: Seconds since ISO time ts (a large number when it cannot be read).
def _age(ts, now: float | None = None) -> float:
    import time

    try:
        return (now or time.time()) - datetime.fromisoformat(str(ts)).timestamp()
    except (TypeError, ValueError):
        return 1e12


# Returns: The stage of a revision run's audit record e, or "" when it says nothing about one.
def _run_stage(e: Mapping) -> str:
    ev = e.get("event")
    if ev in ("role_started", "role_ended"):
        stage = str(e.get("stage") or "")
        if stage in ("build", "test_design"):
            return "revising"
        if stage == "review":
            return "review"
        return ""
    if ev == "build":
        return "revising"
    if ev in ("check_started", "check_ended"):
        return "checks" if e.get("check") in _CHECKS else "review"
    if ev in ("verdict", "consensus", "candidate_selected", "gate", "evidence_rerun"):
        return "review"
    return ""


# Returns: The stages the revision run's audit rows reached: {stage: {"start", "end"}} for the
#   round it is in now, with the round number; a later round starts the revising again.
def _run_stages(rows: Sequence[Mapping]) -> tuple[dict[str, dict], int, str]:
    seen: dict[str, dict] = {}
    order = ("revising", "checks", "review")
    rnd, cur, outcome_ts = 1, "", ""
    for e in rows:
        ev = e.get("event")
        if ev == "round_start" and int(e.get("round") or 1) > rnd:
            rnd = int(e.get("round") or 1)
            seen = {k: v for k, v in seen.items() if k not in order}
            cur = ""
            continue
        if ev == "ticket_outcome":
            outcome_ts = str(e.get("ts") or "")
            continue
        sid = _run_stage(e)
        if not sid:
            continue
        ts = str(e.get("ts") or "")
        if sid != cur:
            if cur:
                seen[cur]["end"] = ts
            if sid in seen and order.index(sid) < order.index(cur or sid):
                # Back to an earlier stage in the same round (a builder sent back): the
                # later ones are pending again.
                for k in order[order.index(sid) + 1:]:
                    seen.pop(k, None)
            seen.setdefault(sid, {"start": ts, "end": ""})
            seen[sid]["end"] = ""
            cur = sid
    return seen, rnd, outcome_ts


# Returns: The progress of revision request req (harness.record.revision.requests) as its
#   view (UIState.revision_view: phase, words, error, child_run_id, revision) says it, or None
#   for a closed or withdrawn request.
# Inputs: journal is the run's revision journal; rows the revision run's audit records ([]
#   before it has one); alive says the work is going on in a process now (the Task Planner's
#   turn while planning, the revision run's process after); heartbeat is the revision run's
#   heartbeat (harness.record.heartbeat.read) or None; requests is the revision run's
#   {"used", "limit"} or None; a living process whose newest record is older than quiet_after
#   seconds is still working, and said to be quiet ("quiet": true); now is a POSIX time for tests.
def revision(req: Mapping, view: Mapping, journal: Sequence[Mapping], rows: Sequence[Mapping],
             *, alive: bool, heartbeat: Mapping | None = None, requests: Mapping | None = None,
             quiet_after: float = QUIET_AFTER, now: float | None = None) -> dict | None:
    phase = str(view.get("phase") or req.get("phase") or "")
    if phase in ("closed", "withdrawn"):
        return None
    rid = req.get("request_id")
    n = view.get("revision") or req.get("revision")
    from harness.record.revision import shown_number

    # The number a person is shown (the first revision asked for is Revision 1).
    shown = shown_number(n)
    mine = [r for r in journal if r.get("request_id") == rid]

    # The time of the first (or last) record of event ev of this request, else "".
    def ts_of(ev, last=False):
        xs = [str(r.get("ts") or "") for r in mine if r.get("event") == ev]
        return (xs[-1] if last else xs[0]) if xs else ""

    asked = ts_of("revision_requested") or str(req.get("requested_at") or "")
    facts = next((str(r.get("ts") or "") for r in mine if r.get("event") in (
        "revision_requested", "revision_facts") and r.get("facts")), "")
    planning_at, planned_at = ts_of("revision_planning", last=True), ts_of("revision_planned")
    stopped_at = ts_of("revision_not_started", last=True)
    child = str(view.get("child_run_id") or req.get("run_id") or "")
    run, rnd, outcome_ts = _run_stages(rows) if child else ({}, 1, "")
    clarifying = phase in CLARIFY_PHASES
    st: dict[str, dict] = {"feedback": {"state": "done", "at": asked}}
    if facts:
        st["facts"] = {"state": "done", "at": facts}
    asked_at = ts_of("revision_clarifying", last=True)
    if clarifying:
        st["clarify"] = {"state": "paused", "at": asked_at}
    elif asked_at:
        # Clarified: the person answered in the clarification conversation.
        st["clarify"] = {"state": "done", "at": ts_of("revision_clarified", last=True) or asked_at}
    ended = phase in ("failed", "stopped", "no_change")
    waiting = None
    if planned_at or child:
        st["planning"] = {"state": "done", "at": planned_at}
    elif planning_at:
        st["planning"] = {"state": "failed" if ended else "active", "at": planning_at}
    elif phase == "needs_budget":
        st["planning"] = {"state": "paused", "at": stopped_at}
        waiting = "budget"
    for sid in ("revising", "checks", "review"):
        if sid in run:
            st[sid] = {"state": "active" if not run[sid]["end"] else "done",
                       "at": run[sid]["end"] or run[sid]["start"]}
    if not run and not ended and phase in ("started", "revising", "reviewing"):
        # The revision run started and has recorded no stage of its own yet: the stage its
        # phase names.
        st.setdefault("planning", {"state": "done", "at": planned_at})
        st["review" if phase == "reviewing" else "revising"] = {
            "state": "active", "at": ts_of("revision_started")}
    if phase == "ready":
        for v in st.values():
            v["state"] = "done"
        st["ready"] = {"state": "done", "at": outcome_ts}
        waiting = "authorization"
    active = [k for k in REVISION_STAGES if st.get(k, {}).get("state") in ("active", "failed",
                                                                          "paused")]
    cur = active[-1] if active else ""
    if cur:
        # Only the step it is at is active; the ones before it ended.
        for k in REVISION_STAGES[:REVISION_STAGES.index(cur)]:
            if k in st and st[k]["state"] == "active":
                st[k]["state"] = "done"
    if ended and child:
        # The revision run ended without a revised candidate: the stage it was at.
        last = max(run, key=("revising", "checks", "review").index) if run else "revising"
        st.setdefault(last, {"state": "", "at": ts_of("revision_started")})
        cur = last
        st[last]["state"] = {"failed": "failed", "no_change": "done"}.get(phase, "paused")
    beat_at = str((heartbeat or {}).get("ts") or "")
    # The newest record of the work: the revision run's, else the journal's.
    last_at = max([str(r.get("ts") or "") for r in rows] + [str(r.get("ts") or "")
                                                            for r in mine] + [""])
    # The view's words as sentences (an error it appends may start in lower case).
    said = re.sub(r"([.:] )([a-z])", lambda m: m.group(1) + m.group(2).upper(),
                  str(view.get("words") or ""))
    if phase == "ready":
        state, words = "done", f"Revision {shown} is ready for your review."
    elif phase == "failed":
        state, words = "failed", said or f"Revision {shown} did not finish."
    elif phase == "stopped":
        state, words = "stopped", said or f"Revision {shown} was stopped."
    elif phase == "no_change":
        state, words = "stopped", said or f"Revision {shown} found nothing to change."
    elif clarifying:
        state, words, waiting = "waiting", said or (
            "Waiting for your answer in the clarification conversation."), "clarification"
        cur = "clarify"
    elif phase == "needs_budget":
        state, words = "waiting", ("Waiting for you: the revision needs more model requests "
                                   "before it can start.")
    elif not alive and phase in ("started", "revising", "reviewing", "planning"):
        # A process that is gone is never an endless "working".
        state = "stopped"
        words = ("The revision's process is not running. Open the revision's run to resume it."
                 if child else "The Task Planner's turn is not running. Try again.")
        if cur:
            st[cur]["state"] = "paused"
    else:
        state = "working"
        words = {"facts": "Request received. Preparing the revision.",
                 "planning": "Request received. Preparing the revision: the Task Planner is "
                             "planning the changes.",
                 "revising": f"Revising the candidate (Revision {shown}"
                             + (f", round {rnd}" if rnd > 1 else "") + ").",
                 "checks": "Running checks on the revised candidate.",
                 "review": "Review independently of the revised candidate."}.get(
            cur, "Request received. Preparing the revision.")
        if phase == "planned" and not child:
            words = "The revision is planned. Its run starts next."
    # Stages still to come, while the revision can go on; none after it ended (a refusal
    # before planning shows no planning or builder stage).
    if state in ("working", "waiting"):
        for k in ("planning", "revising", "checks", "review", "ready"):
            st.setdefault(k, {"state": "pending", "at": ""})
    stages = [{"id": k, "label": "Clarified" if k == "clarify" and st[k]["state"] == "done"
               else REVISION_LABELS[k], "state": st[k]["state"],
               "at": st[k]["at"]} for k in REVISION_STAGES if k in st]
    done = [s["id"] for s in stages if s["state"] == "done"]
    if not cur and state == "working":
        cur = next((s["id"] for s in stages if s["state"] == "pending"), "")
        if cur:
            st_cur = next(s for s in stages if s["id"] == cur)
            st_cur["state"] = "active"
    stage_started = next((s["at"] for s in stages if s["id"] == cur), "")
    return {"kind": "revision", "operation": "", "stages": stages, "current": cur,
            "last_done": done[-1] if done else "", "started_at": asked,
            "stage_started_at": stage_started, "alive": bool(alive), "heartbeat_at": beat_at,
            "last_record_at": last_at,
            "quiet": state == "working" and _age(last_at, now) > quiet_after,
            "state": state, "words": words, "waiting_for": waiting,
            "requests": dict(requests) if requests else None,
            "ref": {"request_id": rid, "revision": n, "child_run_id": child}}
