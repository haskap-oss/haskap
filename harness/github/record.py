# harness/github/record.py
# Purpose: Reads and writes a run's publication record (no network, no git).
# Used by: harness.cli, harness.ui.server, harness.ui.reader, harness.ui.story,
#   harness.github.publish, harness.github.stages, harness.github.drafts,
#   harness.record.truthful, harness.runtime.newer_base.
#
# Split from publish so the UI's reader can say where a publication stands
# without importing anything that calls GitHub.
#
# The record and its lock are kept by run id under Haskap's state directory
# (harness.paths.publications_root(): <state>/publications), not in the run
# directory. The run directory is writable inside the run's sandbox: a record
# there could be forged to read "published" with a link of the run's choosing,
# a planted symlink would turn the publisher's append into a write to any file
# the user owns, and a process holding the lock would keep every approval
# "busy". The sandbox hides the state directory from every agent
# (harness.runtime.sandbox.hide_haskap_places()). Files here are opened with
# O_NOFOLLOW and must be regular files.

from __future__ import annotations

import contextlib
import fcntl
import os
import re
import stat
from collections.abc import Iterator, Sequence
from pathlib import Path

from harness.record.statuses import PUBLISHABLE  # noqa: F401 - re-exported

PUBLICATION = "publication.jsonl"
LOCK = "publication.lock"

# The run ids the harness makes (and `harness publish` accepts).
RUN_ID = re.compile(r"(?!\.+$)[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
# What a PR link must look like before the page makes it a link.
_PR_URL = re.compile(r"https://[A-Za-z0-9.-]+(?::\d+)?/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull/\d+")


# What a failed publish can do next. A retry is offered only where one can
# succeed (after the recovery sentence's action, if it names one).
RETRYABLE = frozenset({"integrity_pending", "network", "rate_limit", "api", "git", "busy",
                       "permission",
                       "branch_taken", "base_missing", "auth", "interrupted", "internal",
                       # GitHub was disconnected: approve again once reconnected.
                       "disconnected",
                       # A pull request GitHub did not open after the push, a merge
                       # GitHub has not yet worked out, a merge whose checks are
                       # still running: the same authorization can be resumed.
                       "pr_create_failed", "mergeable_unknown", "checks_incomplete"})
# A push GitHub refused (a branch rule, a hook, a branch that moved): the same
# authorization would be refused again, so it is never carried out again.
REFUSED_PUSH = frozenset({"protected", "push_rejected", "branch_diverged"})
# The next step of a failed publish (next_step, and the run page's phase action), one
# vocabulary for every view: "resume" (Try again: the same authorization, its done
# steps reused), "approve_again" (a new authorization: another branch, action or
# decision), "reload" (read the change again), "decide_stale_base" (a fresh decision
# about a moved base), "open_compare" (open the pull request by hand) and
# "run_again" (this candidate can no longer be published). Failures not listed are
# "resume" when RETRYABLE, else "run_again".
NEXT_STEP = {
    "stale_view": "reload",
    # The candidate changed after it was approved: read it again before approving.
    "candidate_changed": "reload",
    "stale_base": "decide_stale_base",
    "draft_unsupported": "open_compare",
    # Acceptance criteria not covered and not accepted as such: the approval
    # is offered again, with its "Accept as incomplete".
    "incomplete": "approve_again",
    # A new branch name that exists on GitHub: another name is a new authorization.
    "branch_taken": "approve_again",
    # An approval that did not start in time (expired()): approving again is a new one.
    "expired": "approve_again",
    # Another GitHub account is connected than the commit's approved author: approving
    # again makes the commit as the connected account.
    "identity_changed": "approve_again",
    **{kind: "approve_again" for kind in REFUSED_PUSH},
}


from harness.paths import publications_root


# Returns: The run's publication directory (created 0700 with create).
# Errors: Raises ValueError for a string that is not a run id (RUN_ID), so no
#   path can be built from one.
def record_dir(run_id: str, *, create: bool = False) -> Path:
    if not RUN_ID.fullmatch(run_id or ""):
        raise ValueError(f"not a run id: {run_id!r}")
    d = publications_root() / run_id
    if create:
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
    return d


# Opens path without following a symlink (O_NOFOLLOW, O_CLOEXEC; created 0600
# when flags say so).
# Returns: The file descriptor.
# Errors: Raises OSError when it is not a regular file, and the os.open errors.
def _open(path: Path, flags: int) -> int:
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise OSError(f"{path} is not a regular file")
    return fd


# Returns: The complete records of the run's publication.jsonl, read through
#   harness.record.jsonl with an 8 MiB cap.
# Errors: ValueError through record_dir() for an invalid run id.
def read_publication(run_id: str) -> list[dict]:
    from harness.record.jsonl import read

    return read(record_dir(run_id) / PUBLICATION, cap=8 << 20).records


# Appends line (one JSON record with its newline) to the run's publication
# record, creating its directory and file as needed.
def append(run_id: str, line: str) -> None:
    fd = _open(record_dir(run_id, create=True) / PUBLICATION,
               os.O_WRONLY | os.O_APPEND | os.O_CREAT)
    with os.fdopen(fd, "a", encoding="utf-8") as fh:
        fh.write(line)


# The event that finishes each Git operation of an authorization
# (harness.github.stages).
FINISHES = {"prepare_commit": "commit_prepared", "push_branch": "pushed",
            "direct_commit": "pushed", "open_pr": "pr_opened", "merge_pr": "merged",
            "mark_ready": "pr_marked_ready", "push_revision": "pushed"}

# The operations one decision stands for. A later authorization, or a decline, in
# the same group ends an earlier authorization of it that has not finished
# (harness.github.stages.invalid()).
GROUP = {"prepare_commit": "prepare", "push_branch": "publish", "open_pr": "publish",
         "direct_commit": "publish", "push_revision": "publish", "mark_ready": "mark_ready",
         "merge_pr": "merge"}

# The person's decisions about the run's candidate, in the order the record holds them:
# an authorization of one Git operation, a decline of one ("not now"), a request for
# changes (the candidate is revised in a new run), a rejection (no further attempt) and
# the approval of a candidate whose project has no GitHub origin (approved_locally:
# nothing is published; harness.github.stages.approve_local).
DECISIONS = ("authorized", "declined", "changes_requested", "rejected", "approved_locally")
# The records that change what the Approve tab offers: a page that read the record
# before one of them was appended is stale (decision_seq()).
_SEQ_EVENTS = frozenset({*DECISIONS, "revision_started", "commit_prepared", "pushed",
                         "pr_opened", "pr_marked_ready", "merged", "failed", "base_created",
                         "branch_deleted"})


# Returns: The decision sequence of records: how many records that change what can be
#   decided they hold (_SEQ_EVENTS). A request that names the sequence it was made at is
#   refused when this has moved since (harness.github.stages, kind "stale_view").
def decision_seq(records: Sequence[dict]) -> int:
    return sum(1 for r in records if r.get("event") in _SEQ_EVENTS)


# Returns: The decision recorded after authorization auth that ends it before it
#   finished: a decline of its group's operation, a change request or a rejection;
#   None when it finished (auth_outcome() "done") or nothing ended it.
def ended_by(records: Sequence[dict], auth: dict) -> dict | None:
    if auth_outcome(records, auth) == "done":
        return None
    at = max((i for i, r in enumerate(records) if r is auth or (
        r.get("event") == "authorized" and r.get("auth_id") == auth.get("auth_id"))),
             default=-1)
    group = GROUP.get(str(auth.get("operation")))
    for r in records[at + 1:]:
        ev = r.get("event")
        if ev in ("changes_requested", "rejected") or (
                ev == "declined" and GROUP.get(str(r.get("operation"))) == group):
            return r
    return None


# Returns: How authorization auth stands in records: "done" when the event that
#   finishes its operation (FINISHES) is recorded with its auth_id, "failed"
#   when its last event is a failure, else "pending" (not started, or started
#   and not finished).
def auth_outcome(records: Sequence[dict], auth: dict) -> str:
    mine = [r for r in records if r.get("auth_id") == auth.get("auth_id")
            and r.get("event") != "authorized"]
    if any(r.get("event") == FINISHES.get(str(auth.get("operation"))) for r in mine):
        return "done"
    if mine and mine[-1].get("event") == "failed":
        return "failed"
    return "pending"


# Returns: The furthest Git state the record shows, from the record alone:
#   "merged" only when a merge is recorded (by Haskap, or as GitHub reported
#   it); for a pull request, the state GitHub last reported for it
#   (pr_observed, or pr_marked_ready after Haskap marked it ready) or
#   draft_pr_opened / pr_ready_for_review as opened; else
#   published_to_branch, commit_prepared_locally or none.
def git_state_of(records: Sequence[dict]) -> str:
    events = [r.get("event") for r in records]
    if "merged" in events:
        return "merged"
    if "pr_opened" in events:
        i = len(events) - 1 - events[::-1].index("pr_opened")
        seen = [r for r in records[i + 1:] if r.get("event") in ("pr_observed", "pr_marked_ready")
                and r.get("git_state")]
        if seen:
            return str(seen[-1]["git_state"])
        return "draft_pr_opened" if records[i].get("draft", True) else "pr_ready_for_review"
    if "pushed" in events:
        return "published_to_branch"
    if "commit_prepared" in events:
        return "commit_prepared_locally"
    return "none"


# How long an authorization with no step recorded reads as starting, not interrupted:
# the time its publisher takes to start and take the publish lock.
START_GRACE = 30.0


# Returns: True when ts (ISO 8601) is at most START_GRACE seconds old.
def _recent(ts) -> bool:
    from datetime import UTC, datetime

    try:
        return (datetime.now(UTC) - datetime.fromisoformat(str(ts))).total_seconds() \
            <= START_GRACE
    except (TypeError, ValueError):
        return False


# How long an authorization that has not started may still be carried out, in
# seconds: it was given for the candidate, branches and texts as the person saw
# them then. One that started (a step is recorded) stays resumable.
AUTH_VALID_FOR = 86400.0

# What the run page says of an expired authorization.
EXPIRED_WORDS = (f"This approval expired (not started within {int(AUTH_VALID_FOR // 3600)} "
                 "hours). Approve again.")


# Returns: True when authorization auth never started (no step is recorded with its
#   auth_id) and was recorded more than AUTH_VALID_FOR seconds before now (or its time
#   cannot be read).
def expired(records: Sequence[dict], auth: dict, now: float | None = None) -> bool:
    import time
    from datetime import datetime

    if any(r.get("event") == "step" and r.get("auth_id") == auth.get("auth_id")
           for r in records):
        return False
    try:
        age = (now or time.time()) - datetime.fromisoformat(str(auth.get("ts"))).timestamp()
    except ValueError:
        return True
    return age > AUTH_VALID_FOR


# The facts every reading of authorization auth's publication shares: the Git state, the
# authorization's id and operation, the final commit, the approver, and the branch and pull
# request the record shows.
def _common(records: Sequence[dict], auth: dict) -> dict:
    approved = next((r for r in reversed(records) if r.get("event") == "approved"), None)
    pr = next((r for r in reversed(records) if r.get("event") == "pr_opened"), None)
    pushed = next((r for r in reversed(records) if r.get("event") == "pushed"), None)
    prepared = next((r for r in reversed(records) if r.get("event") == "commit_prepared"), None)
    common = {"git_state": git_state_of(records), "auth_id": auth.get("auth_id"),
              "operation": auth.get("operation"),
              # Whether the pull request it opens is a draft (a pull request's own record,
              # below, says it once one is opened).
              **({"draft": auth.get("draft", True) is not False}
                 if auth.get("operation") == "open_pr" else {}),
              "final_commit": (prepared or {}).get("final_commit", ""),
              "approved_by": (approved or {}).get("approver", ""),
              "accepted_incomplete": list((approved or {}).get("incomplete_accepted") or [])}
    if pushed:
        common.update(repo=pushed.get("repo"), branch=pushed.get("branch"))
    if pr:
        url = pr.get("url") if _PR_URL.fullmatch(str(pr.get("url") or "")) else None
        common.update(pr_url=url, pr_number=pr.get("number"), repo=pr.get("repo"),
                      branch=pr.get("branch"), draft=pr.get("draft"))
    return common


# Returns: The state of what is done, by the record's Git work alone: "published" (a pull
#   request), "pushed" (a branch), "prepared" (a local commit) or "none".
def _done_state(records: Sequence[dict]) -> str:
    events = {r.get("event") for r in records}
    return ("published" if "pr_opened" in events else "pushed" if "pushed" in events else
            "prepared" if "commit_prepared" in events else "none")


# Summarises the record of a run published through authorizations
# (harness.github.stages): by its last authorization.
# Returns: publication_state()'s shape: "in_progress" while it runs; "failed"
#   (with auth_id) when it failed or stopped without finishing with no lock
#   held ("interrupted", resumable; an authorization with no step yet reads as
#   starting for START_GRACE seconds, and as "expired", approve_again, once
#   expired()); else "published" (a pull request, merged
#   or not), "pushed" (a branch, no pull request) or "prepared" (a local commit
#   only). Each with git_state. An authorization a later decision ended before it
#   started (ended_by(): a decline, a change request, a rejection; no step of it
#   recorded after that decision) is neither running nor failed: the state is what the
#   record shows done (_done_state()), with "ended_by" naming that decision.
def _staged_state(records: Sequence[dict], lock_present: bool) -> dict:
    auth = [r for r in records if r.get("event") == "authorized"][-1]
    common = _common(records, auth)
    stop = ended_by(records, auth)
    if stop is not None:
        at = next(i for i, r in enumerate(records) if r is stop)
        if not any(r.get("auth_id") == auth.get("auth_id") for r in records[at + 1:]):
            return {**common, "state": _done_state(records), "ended_by": stop.get("event")}
    pr = next((r for r in reversed(records) if r.get("event") == "pr_opened"), None)
    pushed = next((r for r in reversed(records) if r.get("event") == "pushed"), None)
    outcome = auth_outcome(records, auth)
    if outcome != "done" and not lock_present and expired(records, auth):
        # Never started and too old to start now: a new approval, not a Try again.
        return {**common, "state": "failed", "step": "start", "kind": "expired",
                "error": EXPIRED_WORDS, "recovery": "", "pushed_nothing": not pushed,
                "retryable": False, "next_step": "approve_again"}
    if outcome == "pending":
        mine = [r for r in records if r.get("auth_id") == auth.get("auth_id") and r.get("step")]
        step = mine[-1].get("step") if mine else "start"
        if lock_present or (not mine and _recent(auth.get("ts"))):
            # (Just authorized, its publisher not yet holding the lock: starting.)
            return {**common, "state": "in_progress", "step": step if mine else "starting"}
        return {**common, "state": "failed", "step": step, "kind": "interrupted",
                "error": f"publishing stopped during '{step}' without finishing",
                "recovery": "resume: the steps already done are reused, never repeated",
                "pushed_nothing": not pushed, "retryable": True, "next_step": "resume"}
    if outcome == "failed":
        last = [r for r in records if r.get("auth_id") == auth.get("auth_id")][-1]
        kind = last.get("kind") or ""
        out = {**common, "state": "failed", "step": last.get("step"), "error": last.get("error"),
               "recovery": last.get("recovery"), "kind": kind,
               "pushed_nothing": bool(last.get("pushed_nothing")),
               "retryable": kind in RETRYABLE,
               "next_step": NEXT_STEP.get(kind, "resume" if kind in RETRYABLE else "run_again")}
        if pushed and not pr:
            out["compare_url"] = (f"https://github.com/{pushed.get('repo')}/compare/"
                                  f"{pushed.get('branch')}?expand=1")
        return out
    return {**common, "state": _done_state(records)}


# The records that hold no publication by themselves: the person's decisions and the
# observations of a pull request. Git steps with no authorization are unsupported.
_NO_PUBLICATION = frozenset({*DECISIONS, "revision_started", "pr_observed"})
# What a publication record an unsupported development version made says.
UNSUPPORTED_RECORD = ("This publication record was made by an unsupported development version "
                      "and cannot be shown.")


# Summarises a run's publication records: the single reading of where its candidate
# stands, shared by every view (the run header, Activity, the Graph, the Approve tab) and
# by the checks of harness.github.stages.
# Inputs: lock_present says a publish process holds the lock now; lineage is the revision
#   run's progress as the run page reads it (UIState.revision_view: {"revision", "phase",
#   "words", ...}) or None; follow_up is where a revised candidate is published when an
#   earlier run of its lineage put the original on GitHub (harness.github.stages.
#   follow_up_of(): {"branch", "expected_remote_head", "pr_number", ...}) or None.
# Returns: {"state": "none" | "in_progress" | "published" | "pushed" | "prepared" |
#   "failed", "approval": approval_of()'s answer (for a record that is not empty), ...}: the pull request (its URL only
#   when it matches _PR_URL) and approver for published; for failed, the step, error,
#   recovery, kind, retryable and next_step, and the pushed branch and its compare URL when
#   a push happened. Records that stop mid-way with no lock held read as an "interrupted"
#   failure, which is retryable. Every answer but the empty record's has git_state
#   (git_state_of()). A record holding only decisions (a decline, a change request, a
#   rejection) and no authorization publishes nothing: state "none". "words" says the state
#   the same way in every view: state_words() for published, pushed and prepared,
#   working_words() in progress.
def publication_state(records: Sequence[dict], *, lock_present: bool = False,
                      lineage: dict | None = None, follow_up: dict | None = None) -> dict:
    records = list(records)
    if not records:
        out = {"state": "in_progress" if lock_present else "none"}
    elif any(r.get("event") == "authorized" for r in records):
        out = _staged_state(records, lock_present)
    else:
        steps = [r for r in records if r.get("event") not in _NO_PUBLICATION]
        out = _unsupported_state() if steps else {"state": "none"}
        out["git_state"] = git_state_of(records)
    if out.get("state") in ("published", "pushed", "prepared"):
        out["words"] = state_words(out)
    elif out.get("state") == "in_progress":
        out["words"] = working_words(out)
    if records:
        out["approval"] = approval_of(records, out, lock_present=lock_present, lineage=lineage,
                                      follow_up=follow_up)
    return out


# Returns: approval_of() for records, read through publication_state() (also for an empty
#   record, whose publication_state() answer has no "approval").
def approval_state(records: Sequence[dict], *, lock_present: bool = False,
                   lineage: dict | None = None, follow_up: dict | None = None) -> dict:
    pub = publication_state(records, lock_present=lock_present, lineage=lineage,
                            follow_up=follow_up)
    return pub.get("approval") or approval_of(records, pub, lock_present=lock_present,
                                              lineage=lineage, follow_up=follow_up)


# The approval states of a run's candidate (approval_of()).
APPROVAL_STATES = ("awaiting_approval", "changes_requested", "approved", "publishing",
                   "published", "failed", "rejected", "approved_locally")
# Git states after which the pull request takes no further change from this run.
_FINAL_GIT = frozenset({"merged"})
# Revision phases (UIState.revision_view) in which the revision ended without a revised
# candidate and is not under way: the change request is no longer open, and the original
# candidate is offered again (approve it as it is, or request changes again). "withdrawn": closed
# without changes after a clarification (the person returned to the review, or their answers
# did not say what to change).
REVISION_ENDED = frozenset({"failed", "stopped", "withdrawn", "no_change"})
# The revision phases that wait for the person: a larger budget ("needs_budget") or an
# answer in the clarification conversation ("clarifying"). The change request stays open
# (the revision goes on once they act), and the original candidate may still be approved as
# it is (which closes the request).
REVISION_WAITING = frozenset({"needs_budget", "clarifying"})


# Returns: The words that say what stays on GitHub after a decision, by pub's git_state
#   ("" when nothing of the run is on GitHub).
def kept_words(pub: dict) -> str:
    gs = str(pub.get("git_state") or "")
    if gs in ("", "none", "commit_prepared_locally"):
        return ""
    return (f"{state_words(pub)} on GitHub. It stays there: Haskap does not delete a branch, "
            "close a pull request or undo a push.")


# Returns: The approval state of the run's candidate, from its record (the decisions and
#   the Git work) and pub, the publication state publication_state() read from it:
#   {"state": one of APPROVAL_STATES, "words", "seq" (decision_seq()), "operation",
#   "auth_id", "git_state", "remote_effect" (something of this run is on GitHub),
#   "kept_on_github" (kept_words()), "declined" ({"operation", "ts"} when the last decision
#   is a decline, else None), "revision" (the last change request: {"number", "feedback",
#   "request_id", "requested_at", "candidate", "run_id" (the revision run, "" until one is
#   recorded), "phase", "words"}, else None), "rejected" ({"reason", "ts", "request_id"} or
#   None), "follow_up" (the follow_up given), "can" ({"approve", "request_changes"}: what a
#   request may do now)}. The states: "rejected" once the candidate is
#   rejected; "changes_requested" once changes were requested and nothing was authorized
#   after (the candidate is revised in a new run and not offered here), unless lineage (the
#   revision of that request, by its request_id) is in a REVISION_ENDED phase: then the
#   change request is closed and the state is what the Git work shows (awaiting_approval
#   when nothing was published), with the revision's own words (why it ended). In a
#   REVISION_WAITING phase the state stays "changes_requested" and can.approve is true.
#   An authorization recorded before the change request stays ended
#   (harness.github.stages.invalid()): approving again is a fresh authorization. "approved"
#   (an authorization recorded, its publisher not yet holding the lock); "publishing"
#   (the lock held); "failed"; "published" (prepared, pushed, a pull request);
#   "approved_locally" (approved with no GitHub origin, after any change request: nothing
#   published; request_changes stays possible); else "awaiting_approval".
def approval_of(records: Sequence[dict], pub: dict, *, lock_present: bool = False,
                lineage: dict | None = None, follow_up: dict | None = None) -> dict:
    gs = str(pub.get("git_state") or git_state_of(records))
    remote = gs not in ("", "none", "commit_prepared_locally")
    decisions = [r for r in records if r.get("event") in DECISIONS]
    last = decisions[-1] if decisions else {}
    rej = next((r for r in reversed(records) if r.get("event") == "rejected"), None)
    cr = next((i for i in range(len(records) - 1, -1, -1)
               if records[i].get("event") == "changes_requested"), None)
    open_cr = cr is not None and not any(r.get("event") in ("authorized", "approved_locally")
                                         for r in records[cr + 1:])
    # Approved with no GitHub origin (stages.approve_local), after any change request.
    at = next((i for i in range(len(records) - 1, -1, -1)
               if records[i].get("event") == "approved_locally"), None)
    local = records[at] if at is not None and (cr is None or at > cr) else None
    revision = None
    if cr is not None:
        c = records[cr]
        started = next((r for r in records[cr + 1:] if r.get("event") == "revision_started"),
                       None)
        # The revision's progress counts only for this request (not an earlier one's).
        mine = lineage if lineage and lineage.get("phase") and (
            not lineage.get("request_id") or lineage.get("request_id") == c.get("request_id")) \
            else None
        phase = str((mine or {}).get("phase") or ("started" if started else "requested"))
        revision = {"number": c.get("revision"), "feedback": c.get("feedback", ""),
                    "request_id": c.get("request_id", ""), "requested_at": c.get("ts", ""),
                    "candidate": {"candidate_id": c.get("candidate_id", ""),
                                  "commit": c.get("candidate_commit", ""),
                                  "tree": c.get("candidate_tree", "")},
                    "run_id": str((started or {}).get("revision_run_id") or ""),
                    "phase": phase, "open": open_cr and phase not in REVISION_ENDED}
        revision["words"] = _revision_words(revision, mine)
        if phase in REVISION_ENDED:
            open_cr = False
    state = pub.get("state")
    if rej is not None:
        ap = "rejected"
    elif open_cr:
        ap = "changes_requested"
    elif local is not None:
        ap = "approved_locally"
    elif state == "in_progress":
        ap = "publishing" if lock_present else "approved"
    elif state == "failed":
        ap = "failed"
    elif state in ("published", "pushed", "prepared"):
        ap = "published"
    else:
        ap = "awaiting_approval"
    declined = ({"operation": last.get("operation"), "ts": last.get("ts", "")}
                if last.get("event") == "declined" else None)
    kept = kept_words(pub) if remote else ""
    if ap == "rejected":
        words = "Rejected and stopped. Haskap does nothing more with this candidate."
    elif ap == "changes_requested":
        words = revision["words"] + " This candidate is not offered for publication again."
    elif ap == "approved_locally":
        words = ("Approved. Nothing is published: this project has no GitHub origin. The "
                 f"approved change is Haskap's candidate commit "
                 f"{str(local.get('candidate_commit') or '')[:12]}; download its patch to apply "
                 "it to your project.")
    elif ap == "approved":
        words = ("Approved: " + _DOING.get(str(pub.get("operation") or ""), "a Git operation")
                 + ". Starting…")
    elif ap == "publishing":
        words = str(pub.get("words") or working_words(pub))
    elif ap == "failed":
        err = str(pub.get("error") or "").strip()
        words = "Publishing stopped" + (f": {err}" if err else ".")
    elif ap == "published":
        words = str(pub.get("words") or state_words(pub))
    elif revision and not revision["open"] and revision["phase"] in REVISION_ENDED \
            and not any(r.get("event") == "authorized" for r in records[cr + 1:]):
        words = ""
    elif follow_up:
        words = ("The revised candidate awaits your approval. Approving pushes it to "
                 f"{follow_up.get('branch')} as a fast-forward of "
                 f"{str(follow_up.get('expected_remote_head') or '')[:12]}"
                 + (f", which updates pull request #{follow_up['pr_number']}"
                    if follow_up.get("pr_number") else "") + ".")
    else:
        words = "Awaiting your approval."
    if revision and revision["phase"] in REVISION_ENDED and not revision["open"] \
            and not any(r.get("event") == "authorized" for r in records[cr + 1:]):
        # The revision ended without a revised candidate: the original is offered again.
        words = (words + " " if words else "") + revision["words"]
    if declined and ap in ("awaiting_approval", "published"):
        words += (f" You declined {_DOING.get(str(declined['operation']), 'it')}; nothing was "
                  "sent to GitHub.")
    if kept and ap in ("rejected", "changes_requested"):
        words += " " + kept
    free = ap in ("awaiting_approval", "approved", "published", "failed", "approved_locally")
    return {"state": ap, "words": words, "seq": decision_seq(records),
            "operation": str(pub.get("operation") or ""), "auth_id": str(pub.get("auth_id") or ""),
            "git_state": gs, "remote_effect": remote, "kept_on_github": kept,
            "declined": declined, "revision": revision,
            "rejected": ({"reason": rej.get("reason", ""), "ts": rej.get("ts", ""),
                          "request_id": rej.get("request_id", "")} if rej else None),
            "follow_up": follow_up or None,
            "can": {"approve": ap in ("awaiting_approval", "published", "failed") or (
                        ap == "changes_requested" and revision["phase"] in REVISION_WAITING),
                    "request_changes": free and gs not in _FINAL_GIT}}


# Returns: What a change request's revision is doing, for the run page: by the revision
#   run's phase (lineage, when the page could read it), else by the record (a revision run
#   recorded or not).
def _revision_words(rev: dict, lineage: dict | None) -> str:
    from harness.record.revision import shown_number

    # The number a person is shown: the first revision asked for is Revision 1.
    n = shown_number(rev.get("number"))
    if lineage and rev.get("phase") in REVISION_ENDED | REVISION_WAITING:
        # The revision's own words say why (and what can be done next).
        said = " ".join(x for x in (str(lineage.get("words") or "").strip(),
                                    str(lineage.get("recovery") or "").strip()) if x)
        if rev.get("phase") == "withdrawn":
            return (f"The change request{f' (Revision {n})' if n else ''} was closed without "
                    "changes. " + (str(lineage.get("recovery") or "").strip()
                                   or "The candidate you reviewed is offered again."))
        if rev.get("phase") == "clarifying":
            return ((f"Changes requested (Revision {n}). " if n else "Changes requested. ")
                    + "Waiting for clarification: answer the question in the clarification "
                      "conversation, or return to the review without changes. You can also "
                      "approve the candidate you reviewed as it is.")
        if rev.get("phase") in REVISION_ENDED:
            return ((f"Revision {n} did not finish: " if n else "The revision did not finish: ")
                    + (said or "it ended before a revised candidate was ready.")
                    + " The candidate you reviewed is offered again.")
        return (f"Changes requested (Revision {n}). " if n else "Changes requested. ") + (
            said or "The revision waits for a larger budget.") + (
            " You can also approve the candidate you reviewed as it is.")
    head = f"Changes requested (Revision {n})." if n else "Changes requested."
    where = f" in run {rev['run_id']}" if rev.get("run_id") else ""
    said = {"requested": " The revision has not started yet.",
            "started": f" The revision continues{where}.",
            "planning": f" Haskap is revising the candidate{where}.",
            "revising": f" Haskap is revising the candidate{where}.",
            "reviewing": f" The revised candidate is being reviewed{where}.",
            "ready": f" The revised candidate awaits your approval{where}.",
            "planned": f" The revision is planned{where}.",
            "needs_budget": " The revision waits for a larger budget.",
            "clarifying": " Waiting for clarification.",
            "withdrawn": " The change request was closed without changes.",
            "failed": f" The revision{where} stopped before a revised candidate was ready.",
            "stopped": f" The revision{where} was stopped.",
            "no_change": f" The revision{where} found nothing to change."}
    return head + said.get(str(rev.get("phase")), f" The revision continues{where}.")


# publication_state() for a record that holds Git steps (approved, pushed, pr_opened, ...)
# and no authorization: a record an unsupported development version made. It is not read
# as a publication, never retried, and offers nothing but running the task again; the
# record is kept as it is.
def _unsupported_state() -> dict:
    return {"state": "failed", "kind": "unsupported_record", "step": "", "retryable": False,
            "pushed_nothing": False, "next_step": "run_again", "unsupported": True,
            "error": UNSUPPORTED_RECORD,
            "recovery": "Run the task again to get a candidate you can approve."}


# Returns: What a publication in progress is doing, for the run page: the
#   operation of its authorization as the record names it (a draft or a
#   ready-for-review pull request for open_pr); else that a Git operation runs, never an
#   operation the record does not name.
def working_words(pub: dict) -> str:
    op = str(pub.get("operation") or "")
    if op == "open_pr":
        return ("Opening the draft pull request…" if pub.get("draft", True) is not False
                else "Opening the pull request…")
    return {"prepare_commit": "Preparing the approved commit…",
            "push_branch": "Pushing the approved commit…",
            "push_revision": "Pushing the approved revision to the published branch…",
            "direct_commit": "Pushing the approved commit to the default branch…",
            "mark_ready": "Marking the pull request ready for review…",
            "merge_pr": "Merging the pull request…"}.get(op, "A Git operation is running…")


# The words of each Git state (git_state_of(), harness.github.stages.status()), shared by
# the run header, Activity, the Graph and the Approve tab so they say one state alike.
# Returns: The words for pub's git_state, naming its branch or pull request number
#   (pub's branch and pr_number); "" for none.
def state_words(pub: dict) -> str:
    gs = str(pub.get("git_state") or "")
    pr = f"pull request #{pub['pr_number']}" if pub.get("pr_number") else "the pull request"
    words = {"commit_prepared_locally": "commit prepared locally",
             "published_to_branch": "pushed to branch " + str(pub.get("branch") or "on GitHub"),
             "draft_pr_opened": f"draft {pr} opened",
             "pr_ready_for_review": f"{pr} ready for review",
             "checks_pending": f"{pr} open, checks pending",
             "changes_requested": f"{pr} open, changes requested",
             "ready_to_merge": f"{pr} ready to merge",
             "merged": f"{pr} merged",
             "closed_without_merge": f"{pr} closed without merge"}.get(gs, "")
    return words[:1].upper() + words[1:]


# Returns: What a finished publication says on the run page, by its git_state:
#   a merge GitHub reported, a pull request (draft or not) open, a branch with
#   no pull request, or a commit prepared on this computer only.
def done_words(pub: dict) -> str:
    gs = pub.get("git_state") or ""
    branch = pub.get("branch") or "its branch"
    return {"merged": "The pull request is merged on GitHub.",
            "closed_without_merge": "The pull request was closed on GitHub without merging.",
            "published_to_branch": f"The approved commit is on {branch} on GitHub. No pull "
                                   "request is open.",
            "commit_prepared_locally": "The approved commit is prepared on this computer. "
                                       "Nothing is pushed.",
            "pr_ready_for_review": "The pull request is open on GitHub, ready for review.",
            "checks_pending": "The pull request is open on GitHub; its checks are running.",
            "changes_requested": "The pull request is open on GitHub; a reviewer requested "
                                 "changes.",
            "ready_to_merge": "The pull request is open on GitHub and can be merged."}.get(
        gs, "The draft PR is open on GitHub.")


# What each operation is, inside a sentence about one of its steps.
_DOING = {"prepare_commit": "preparing the commit", "push_branch": "pushing the commit",
          "push_revision": "pushing the revision to the published branch",
          "direct_commit": "pushing the commit to the default branch",
          "open_pr": "opening the pull request", "mark_ready": "marking the pull request ready",
          "merge_pr": "merging the pull request"}
# Failures that are an error on the way (the network, GitHub, git, an interruption, a
# Haskap fault); every other recorded failure is a refusal: Haskap's checks or GitHub
# said no.
_ERRORS = frozenset({"network", "rate_limit", "api", "git", "busy", "interrupted", "internal",
                     "pr_create_failed", "mergeable_unknown", "checks_incomplete",
                     "integrity_pending", "disconnected", "exited"})


# Returns: Each Git step the publication record holds, in record order, as Activity
#   shows it: {"step", "ts", "state", "words", "error", "recovery", "pr_number",
#   "git_state", "operation"}. step is "prepared", "pushed", "pr_opened",
#   "marked_ready", "merged" or "observed" (a state GitHub reported that no earlier
#   step reached), said in state_words() (a push that found the branch already at
#   the commit pushed nothing and is not a step); "refused" or "failed" with the recorded
#   error; "retried" when an operation that failed is carried out again (the same
#   authorization resumed, or the same operation approved again); "declined",
#   "changes_requested", "revision_started", "rejected" (decisions: nothing sent);
#   "revision_pushed" (a revision pushed onto a branch an earlier run published). ts is
#   the record's own time, "" when the record has none (never a guess).
def journal_entries(records: Sequence[dict]) -> list[dict]:
    from harness.record.revision import shown_number

    ops = {r.get("auth_id"): str(r.get("operation") or "") for r in records
           if r.get("event") == "authorized"}
    out: list[dict] = []
    reached, pr_number = "", None
    failed_auth: set = set()      # authorizations whose last step failed
    failed_ops: set = set()       # operations whose last authorization failed

    # Appends one entry for record rec at the git state reached so far.
    def add(step, rec, state, words, op="", **extra):
        out.append({"step": step, "ts": str(rec.get("ts") or ""), "state": state,
                    "words": words, "error": "", "recovery": "", "pr_number": pr_number,
                    "git_state": reached, "operation": op, **extra})

    # Returns: What operation op is, inside a sentence ("publishing" for an unknown one).
    def doing(op):
        return _DOING.get(op, "publishing")

    for r in records:
        ev, aid = r.get("event"), r.get("auth_id")
        op = ops.get(aid, "") if aid else ""
        if ev == "authorized":
            if op in failed_ops:
                add("retried", r, "done", "Tried again: " + doing(op), op)
            failed_ops.discard(op)
            continue
        if ev == "step" and aid in failed_auth:
            failed_auth.discard(aid)
            failed_ops.discard(op)
            add("retried", r, "done", "Tried again: " + doing(op), op)
            continue
        gs = {"commit_prepared": "commit_prepared_locally", "pushed": "published_to_branch",
              "pr_marked_ready": "pr_ready_for_review", "merged": "merged"}.get(str(ev))
        if ev == "pr_opened":
            pr_number = r.get("number")
            gs = "draft_pr_opened" if r.get("draft", True) else "pr_ready_for_review"
        elif ev in ("pr_marked_ready", "merged", "pr_observed") and r.get("number"):
            pr_number = r.get("number")
        if ev == "pr_observed":
            gs = str(r.get("git_state") or "")
            if not gs or gs == reached:
                continue
        if ev == "pushed" and r.get("follow_up"):
            # A revision pushed onto the branch an earlier run of its lineage published.
            n = r.get("pr_number")
            add("revision_pushed", r, "done",
                f"Revised commit {str(r.get('tip') or '')[:12]} pushed to {r.get('branch')} as a "
                "fast-forward" + (f"; pull request #{n} now shows it" if n else ""), op)
            reached = reached or "published_to_branch"
            continue
        if ev == "pr_opened" and r.get("follow_up"):
            # The pull request the revision's push updated (not opened again).
            pr_number = r.get("number")
            reached = "draft_pr_opened" if r.get("draft", True) else "pr_ready_for_review"
            continue
        if ev == "pushed" and r.get("reused"):
            continue              # the branch already held the commit: nothing was pushed
        if gs:
            reached = gs
            words = state_words({"git_state": gs, "pr_number": pr_number,
                                 "branch": r.get("branch")})
            add({"commit_prepared": "prepared", "pushed": "pushed", "pr_opened": "pr_opened",
                 "pr_marked_ready": "marked_ready", "merged": "merged"}.get(str(ev), "observed"),
                r, "done", words, op, **({"commit": str(r.get("final_commit") or "")[:12]}
                                         if ev == "commit_prepared" else {}))
        elif ev == "failed":
            op = op or str(r.get("operation") or "")
            kind = str(r.get("kind") or "")
            refused = kind not in _ERRORS
            err = str(r.get("error") or "").strip()
            words = doing(op)[:1].upper() + doing(op)[1:] + (" was refused" if refused
                                                              else " failed")
            add("refused" if refused else "failed", r, "failed",
                words + (": " + err if err else ""), op)
            out[-1].update(error=err, recovery=str(r.get("recovery") or ""), kind=kind)
            if aid:
                failed_auth.add(aid)
                failed_ops.add(op)
        elif ev == "declined":
            op = str(r.get("operation") or "")
            failed_ops.discard(op)
            add("declined", r, "done", "Declined: " + doing(op), op)
        elif ev == "changes_requested":
            n = shown_number(r.get("revision"))
            add("changes_requested", r, "done",
                f"Changes requested{f' (Revision {n})' if n else ''}. Nothing was sent to "
                "GitHub.")
        elif ev == "revision_started":
            n = shown_number(r.get("revision"))
            add("revision_started", r, "done",
                f"Revision{f' {n}' if n else ''} started in run {r.get('revision_run_id')}")
        elif ev == "rejected":
            add("rejected", r, "done", "Rejected and stopped. Nothing was sent to GitHub.")
    return out


# Tries to take the run's publish lock: a kernel flock (exclusive) on the lock file,
# held for the life of the context and released by the kernel when the holder exits. The
# file is never removed. Only a publisher carrying out an authorization holds it
# (harness.github.stages.execute()); a holder means a publication is running.
# Inputs: wait is how long to keep trying, in seconds (0: once): lock_held() takes the
#   lock shared for an instant, which must not turn a publisher away.
# Returns: A context manager yielding True when the lock was taken, False when
#   it is already held.
@contextlib.contextmanager
def hold_lock(run_id: str, *, wait: float = 0.0) -> Iterator[bool]:
    with _flock(run_id, LOCK, fcntl.LOCK_EX, wait) as taken:
        yield taken


# How long a decision waits for another decision about the same run, in seconds.
DECISION_WAIT = 20.0
DECISION_LOCK = "decision.lock"


# Takes the run's decision lock (exclusive), which serialises every decision about the
# run's candidate (harness.github.stages: authorize, decline, request_changes, reject,
# note_revision, and execute's check that its authorization is still valid). A decision
# holding it is not a publication: readers ask lock_held(), which reads the publish lock
# only.
# Returns: A context manager yielding True when taken within wait seconds, else False.
@contextlib.contextmanager
def decision_lock(run_id: str, *, wait: float = DECISION_WAIT) -> Iterator[bool]:
    with _flock(run_id, DECISION_LOCK, fcntl.LOCK_EX, wait) as taken:
        yield taken


# Takes flock mode (non-blocking, tried again every 20 ms until wait seconds passed) on the
# run's lock file name, created 0600 with O_NOFOLLOW.
# Returns: A context manager yielding whether it was taken; released on exit.
@contextlib.contextmanager
def _flock(run_id: str, name: str, mode: int, wait: float) -> Iterator[bool]:
    import time

    fd = _open(record_dir(run_id, create=True) / name, os.O_RDWR | os.O_CREAT)
    try:
        until = time.monotonic() + max(0.0, wait)
        while True:
            try:
                fcntl.flock(fd, mode | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= until:
                    yield False
                    return
                time.sleep(0.02)
        try:
            yield True
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


# Returns: True when the run's publish lock is held now (a publisher holds it); False when
#   it is free, missing, or the run id is invalid. Asked with a shared lock taken for an
#   instant, so two readers never see each other as a publisher.
def lock_held(run_id: str) -> bool:
    try:
        path = record_dir(run_id) / LOCK
        if not path.exists():
            return False
        fd = _open(path, os.O_RDONLY)
    except (OSError, ValueError):
        return False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    except OSError:
        return False
    finally:
        os.close(fd)
