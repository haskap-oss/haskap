# harness/github/stages.py
# Purpose: The user-controlled Git stages after review: prepare the final commit, push it, open a pull request, mark it ready, merge it.
# Used by: harness.cli (`harness publish --authorization`), harness.ui.server (the /api/run/<id>/git routes).
#
# The run leaves internal candidate commits on harness/... branches in its
# working copy. They are the run's working record (identity, diffs,
# evaluation, revisions, pause and resume), never the person's approval, and
# nothing here changes them. After review, each Git operation is a separate
# decision recorded as an authorization naming exactly what the person
# approved (authorize()): the repository, base branch, head branch, the
# candidate commit and tree, the final commit, the commit message, the pull
# request title, body and draft or ready, and the merge method. Marking a
# draft pull request ready for review is its own authorization too. execute()
# carries out one authorization and refuses anything that differs from it.
#
# What the code enforces:
#   * The final commit is made by `git commit-tree` from the reviewed
#     candidate's tree with the run's base as its parent, the approved message,
#     and the identity and time fixed in the authorization, so its id is known
#     before it exists (predicted_commit()) and must come out the same. Its tree
#     is checked with `git rev-parse <commit>^{tree}` against the candidate's.
#     The record keeps final commit -> candidate commit -> tree.
#   * The final commit's author and committer are the connected GitHub account
#     (harness.github.identity, the one resolver and validator: its public
#     email, else its noreply address; never made up, never from git config),
#     given to that one git command only. With no account nothing that makes or
#     pushes a commit is authorized ("no_identity"). The identity is fixed in
#     the authorization (identity, commit_author); carrying it out, from the UI
#     or `harness publish --authorization`, reads the connected account again
#     and refuses another one ("identity_changed") before any commit is made or
#     pushed, and reads every commit made back from the commit object. After
#     the push, GitHub's own link of the commit to the account is recorded
#     ("author_confirmed") only when GitHub reports it. No trailer is added to
#     the approved message. An empty repository's first commit is the empty
#     base ("Initial commit", no files) by the same identity
#     (repo_copy.empty_base_sha()): the run's own base when the run started
#     with that account, else made anew in the commit store, and the final
#     commit goes on top of it. Commits already on GitHub are never rewritten.
#   * It is kept in a commit store the harness owns (commit_store(): beside
#     the publication record, outside every agent-writable root) and pushed
#     from there by object id, never with a force flag or a "+" refspec, hooks
#     off (harness.runtime.host_git). A remote branch is created, updated only
#     by fast-forward from the head the person saw, or left alone.
#   * The repository is the run's own destination (its working copy's
#     origin, read as harness.github.publish reads it). The base is a branch GitHub
#     has, holding the run's base commit; the default branch is GitHub's own.
#   * A direct commit to the default branch is advanced: explicit
#     confirmation, the branch at the run's base, and a protection GitHub
#     shows as absent (or acknowledged as unknown). A refusal points to the
#     branch and pull request path.
#   * A merge is its own authorization: the pull request's head must be the
#     approved commit (also sent to GitHub as the merge's sha), it must be
#     open, not a draft, free of conflicts, its checks complete and passing,
#     its required reviews given, GitHub's mergeable_state not blocked,
#     behind, unstable or dirty, and the method not one the repository
#     disallows. An unknown mergeability is refused (retryable). Which checks
#     or reviews are required, and whether the branch rules allow the merge,
#     when GitHub does not show them, are refused ("precondition_unknown")
#     unless the authorization acknowledges exactly those unknowns
#     (acknowledge_unknown); only whether a method is allowed, when GitHub does
#     not show it, is left to GitHub's own check. No administrator bypass, no
#     automatic merge, no branch deleted unless the authorization says so.
#   * No operation for a candidate with a failed acceptance criterion
#     (publish.refuse_failed_criteria(), kind criterion_failed): checked when
#     an operation is authorized and again when it is carried out (before
#     the merge call too). Criteria left not covered need the person's
#     acceptance naming exactly them for every operation but merge_pr and
#     mark_ready (publish.refuse_unaccepted_incomplete()).
#   * Journaled and idempotent. Each step is appended to the run's
#     publication record before and after it (harness.github.record), under
#     the run's publish lock. Running an authorization again inspects what
#     exists (the stored commit, the remote branch, an open pull request on
#     the head) and reuses it, so a retry after a network failure, a restart
#     or a pull request that failed after its push completes the same
#     operation without a second commit or pull request.
#   * Valid once, for what it names. An authorization declined, replaced by a
#     later one of the same kind, or not started within AUTH_VALID_FOR, is
#     refused before anything is sent (refuse_invalid()). Nothing here
#     authorizes: every operation, from the UI or the terminal, is an
#     authorization recorded through authorize() and carried out by execute().

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from types import SimpleNamespace

from harness.github import branches, feedback
from harness.github import identity as git_identity
from harness.github.auth import git_auth_env, redact
from harness.github.cleanroom import MissingCandidate
from harness.github.client import GitHubClient, GitHubError, merge_methods
from harness.github.publish import (
    Candidate,
    Locations,
    PublishRefused,
    _append,
    _diff_in,
    _room,
    candidate_of,
    freshness,
    is_empty_base,
    refuse_failed_criteria,
    refuse_unaccepted_incomplete,
    require_integrity,
)
from harness.github.record import (
    AUTH_VALID_FOR,
    GROUP,
    approval_state,
    decision_lock,
    decision_seq,
    hold_lock,
    lock_held,
    publication_state,
    read_publication,
    record_dir,
)
from harness.github.record import auth_outcome as outcome_of
from harness.github.record import expired as record_expired
from harness.github.remote import GITHUB_WEB, git_url, repo_of
from harness.runtime import host_git
from harness.runtime.repo_copy import empty_base_commit, empty_base_sha

OPERATIONS = ("prepare_commit", "push_branch", "open_pr", "direct_commit", "mark_ready",
              "merge_pr", "push_revision")
MERGE_METHODS = ("merge", "squash", "rebase")
# Each merge method as GitHub's merge button names it (the sentence of a merge says both).
MERGE_WORDS = {"merge": "Create a merge commit", "squash": "Squash and merge",
               "rebase": "Rebase and merge"}
MAX_MESSAGE = 64 * 1024
MAX_TITLE = 256
MAX_BODY = 65536  # GitHub's limit on a pull request body
_SHA = re.compile(r"[0-9a-f]{40}")
STORE = "commits.git"

# The fields an authorization names. KEY_FIELDS decide whether two requests
# are the same decision (a repeated request reuses the first authorization,
# its commit time and so its final commit).
KEY_FIELDS = ("operation", "repo", "base", "head_branch", "branch_mode", "expected_remote_head",
              "candidate_commit", "candidate_tree", "candidate_id", "run_base_sha",
              "diff_sha256", "commit_message", "pr_title", "pr_body", "approved_text_sha256",
              "draft", "pr_number", "merge_method", "delete_branch", "accept_stale_base",
              "accept_incomplete", "first_base_commit", "confirm_direct",
              "acknowledge_unknown_protection", "acknowledge_unknown", "bound_final",
              "commit_author")


# Returns: A PublishRefused with kind and recovery.
def _refuse(message: str, kind: str, recovery: str = "") -> PublishRefused:
    return PublishRefused(message, kind=kind, recovery=recovery)


# Returns: sha256 hex of the three texts as JSON (sorted keys, no spaces, not
#   ASCII-escaped, UTF-8): the same digest harness.github.drafts gives them.
def text_sha256(commit_message: str, pr_title: str, pr_body: str) -> str:
    blob = json.dumps({"commit_message": commit_message, "pr_title": pr_title,
                       "pr_body": pr_body}, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


# Returns: The message the commit object holds for an approved message: the
#   text with surrounding blank space removed and one final newline.
def commit_message_of(text: str) -> str:
    return text.strip() + "\n"


# Returns: The id git gives the commit with this tree, parent, message (as
#   commit_message_of() makes it) and author and committer at epoch, UTC.
def predicted_commit(tree: str, parent: str, message: str, identity: dict, epoch: int) -> str:
    who = f"{identity['name']} <{identity['email']}> {int(epoch)} +0000"
    body = (f"tree {tree}\nparent {parent}\nauthor {who}\ncommitter {who}\n\n"
            f"{message}").encode()
    return hashlib.sha1(b"commit %d\0" % len(body) + body).hexdigest()


# Returns: sha256 hex of a dict as sorted, compact JSON.
def _digest(d: dict) -> str:
    return hashlib.sha256(json.dumps(d, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode()).hexdigest()


# --------------------------------------------------------------------------
# The commit store
# --------------------------------------------------------------------------

# Returns: The run's commit store, a bare repository the harness owns beside
#   its publication record (created when missing).
# Errors: Raises PublishRefused ("internal") when it cannot be created.
def commit_store(run_id: str) -> Path:
    store = record_dir(run_id, create=True) / STORE
    if not (store / "HEAD").is_file():
        out = host_git.run(store.parent, "init", "-q", "--bare", str(store))
        if out.returncode:
            raise _refuse(f"could not create the commit store: {out.stderr.strip()[:200]}",
                          "internal", "check the disk, then approve again")
    if store.is_symlink() or not store.is_dir():
        raise _refuse("the commit store is not a directory Haskap made", "internal",
                      "remove it from the publication record directory, then approve again")
    return store


# Returns: git rev-parse of spec in repo, or "" when it does not resolve.
def _rev(repo: Path, spec: str) -> str:
    out = host_git.run(repo, "rev-parse", "--verify", "--quiet", "--end-of-options", spec)
    return out.stdout.strip() if out.returncode == 0 else ""


# Returns: The facts of commit sha in the store, read from the commit object: its
#   tree, parents, message, author and committer ("Name <email>", without the
#   time); {} when the store does not hold it.
def stored_commit(run_id: str, sha: str) -> dict:
    if not _SHA.fullmatch(sha or ""):
        return {}
    store = record_dir(run_id) / STORE
    if not (store / "HEAD").is_file():
        return {}
    return git_identity.commit_facts(store, sha)


# --------------------------------------------------------------------------
# The record
# --------------------------------------------------------------------------

# Returns: The authorization auth_id from records (the last one recorded with
#   that id), or None.
def find_authorization(records: Sequence[dict], auth_id: str) -> dict | None:
    return next((r for r in reversed(records) if r.get("event") == "authorized"
                 and r.get("auth_id") == auth_id), None)


# Returns: (kind, why) when authorization auth may no longer be carried out:
#   "declined" (the person declined its group's operation after it), "superseded"
#   (a later authorization in its group was recorded, or changes were requested or the
#   candidate rejected after it) or "expired" (no step
#   started within AUTH_VALID_FOR seconds of it, or its time cannot be read:
#   harness.github.record.expired());
#   ("", "") when it may, and for one that is done (carrying it out again is a
#   no-op). (GROUP, from harness.github.record, names each operation's group.)
def invalid(records: Sequence[dict], auth: dict, now: float | None = None) -> tuple[str, str]:
    if outcome_of(records, auth) == "done":
        return "", ""
    at = max((i for i, r in enumerate(records) if r is auth or (
        r.get("event") == "authorized" and r.get("auth_id") == auth.get("auth_id"))),
             default=-1)
    group = GROUP.get(str(auth.get("operation")))
    for r in records[at + 1:]:
        if r.get("event") == "declined" and GROUP.get(str(r.get("operation"))) == group:
            return "declined", "you declined this operation after approving it"
        if r.get("event") == "changes_requested":
            return "superseded", "you requested changes to the candidate after approving it"
        if r.get("event") == "rejected":
            return "superseded", "you rejected the candidate after approving it"
        if r.get("event") == "authorized" and r.get("auth_id") != auth.get("auth_id") \
                and GROUP.get(str(r.get("operation"))) == group:
            return "superseded", (f"a later approval ({r.get('auth_id')}) replaced it")
    if record_expired(records, auth, now):
        return "expired", (f"it was approved more than {int(AUTH_VALID_FOR // 3600)} hours "
                           "ago and never started")
    return "", ""


# Returns: (kind, why) when a decision in records rules out carrying out any authorization of
#   the run's candidate, wherever it stands in records (also before the authorization, which
#   the server never records after it): "rejected" for a rejected candidate;
#   "changes_requested" when a run of the last change request's revision (the run its
#   "revision_started" names, or a later run that continues it) has its revised candidate
#   ready or is still at work (its heartbeat beating, not ended). ("", "") otherwise: a
#   revision that failed, stopped or found nothing to change leaves the original approvable.
def decided_against(run_dir: Path, records: Sequence[dict]) -> tuple[str, str]:
    from harness.github.record import RUN_ID
    from harness.record import heartbeat, lineage
    from harness.record.jsonl import read_tolerant
    from harness.record.operations import LOST_AFTER_SECONDS

    if any(r.get("event") == "rejected" for r in records):
        return "rejected", "you rejected this candidate"
    cr = max((i for i, r in enumerate(records) if r.get("event") == "changes_requested"),
             default=None)
    if cr is None:
        return "", ""
    started = next((r for r in records[cr + 1:] if r.get("event") == "revision_started"), {})
    first = str(started.get("revision_run_id") or "")
    if not RUN_ID.fullmatch(first):
        return "", ""
    todo, seen = [first], set()
    while todo and len(seen) < lineage.LIMIT:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        d = Path(run_dir).parent / name
        rows = [e for e in read_tolerant(d / "audit.jsonl").records if isinstance(e, dict)]
        outcomes = [e.get("status") for e in rows if e.get("event") == "ticket_outcome"]
        ended = any(e.get("event") == "run_end" for e in rows)
        beat = heartbeat.read(d)
        if (ended and outcomes[-1:] in (["awaiting_approval"], ["ready_for_pr"])) or (
                not ended and beat is not None and not beat["ended"]
                and beat["age"] < LOST_AFTER_SECONDS):
            return "changes_requested", ("you requested changes to this candidate; it is "
                                         f"revised in run {first}")
        todo.extend(lineage.successors(d))
    return "", ""


# Refuses carrying out an authorization that is no longer valid (invalid()).
# Errors: Raises PublishRefused with invalid()'s kind; nothing is recorded.
def refuse_invalid(records: Sequence[dict], auth: dict, now: float | None = None) -> None:
    kind, why = invalid(records, auth, now)
    if kind:
        raise _refuse(f"authorization {auth.get('auth_id')} can no longer be carried out: {why}",
                      kind, "nothing was sent; read the run's Approve tab and approve the "
                            "operation again")


# What to do instead of sending a refused push again, by its kind.
REFUSED_NEXT = {
    "protected": "choose another branch name or another action, then approve again",
    "push_rejected": "choose another branch name or another action, then approve again",
    "branch_diverged": "choose a new branch name, or read the branch again for a fresh review "
                       "of where it is now, then approve again"}


# What makes two authorizations the same push: the same commit to the same branch,
# expected at the same head.
SAME_PUSH = ("repo", "head_branch", "branch_mode", "expected_remote_head", "final_commit")


# Returns: The failure of a push GitHub refused (harness.github.record.REFUSED_PUSH) that
#   authorization auth would make again: an authorization recorded with the same push
#   (SAME_PUSH; push_branch, open_pr or direct_commit), auth itself included, whose last
#   record is that failure. None when there is none (or auth pushes nothing).
def refused_push(records: Sequence[dict], auth: dict) -> dict | None:
    from harness.github.record import REFUSED_PUSH

    pushes = ("push_branch", "open_pr", "direct_commit")
    if auth.get("operation") not in pushes or not auth.get("final_commit"):
        return None
    for r in reversed(records):
        if r.get("event") != "authorized" or r.get("operation") not in pushes or any(
                r.get(k) != auth.get(k) for k in SAME_PUSH):
            continue
        mine = [x for x in records if x.get("auth_id") == r.get("auth_id")
                and x.get("event") != "authorized"]
        last = mine[-1] if mine else {}
        if last.get("event") == "failed" and last.get("kind") in REFUSED_PUSH:
            return last
    return None


# Refuses carrying out again, or approving again, a push GitHub refused (refused_push()):
# it would be refused the same way.
# Errors: Raises PublishRefused ("already_refused") with the refusal and REFUSED_NEXT.
def refuse_refused_again(records: Sequence[dict], auth: dict) -> None:
    f = refused_push(records, auth)
    if f is not None:
        raise _refuse(f"this exact approval was refused before: {f.get('error') or ''}",
                      "already_refused", REFUSED_NEXT.get(str(f.get("kind")), ""))


# Returns: The last commit_prepared record whose final commit is sha, or None.
def _prepared(records: Sequence[dict], sha: str) -> dict | None:
    return next((r for r in reversed(records) if r.get("event") == "commit_prepared"
                 and r.get("final_commit") == sha), None)


# Returns: The pull request this run recorded opening last ({"number", "branch",
#   "repo", "base", "head_sha", ...}), with head_sha from its push when the
#   record (an older one) does not name it; None when none was opened.
def recorded_pr(records: Sequence[dict]) -> dict | None:
    pr = next((r for r in reversed(records) if r.get("event") == "pr_opened"), None)
    if pr is None:
        return None
    out = dict(pr)
    if not out.get("head_sha"):
        pushed = next((r for r in reversed(records) if r.get("event") == "pushed"
                       and r.get("branch") == pr.get("branch")), None)
        out["head_sha"] = (pushed or {}).get("tip", "")
    return out


# The steps of one authorization, appended to the run's publication record
# with its auth_id: a step's start before it and its result after.
class _Journal:
    # Stores the run and the authorization; no step yet.
    def __init__(self, run_id: str, auth_id: str) -> None:
        self.run_id, self.auth_id, self.step = run_id, auth_id, "verify"

    # Records that step starts.
    def start(self, step: str) -> None:
        self.step = step
        _append(self.run_id, {"event": "step", "auth_id": self.auth_id, "step": step,
                              "phase": "start"})

    # Records that step ended, with facts.
    def done(self, step: str, **facts) -> None:
        _append(self.run_id, {"event": "step", "auth_id": self.auth_id, "step": step,
                              "phase": "done", **facts})

    # Records an event of this authorization.
    def event(self, name: str, **fields) -> None:
        _append(self.run_id, {"event": name, "auth_id": self.auth_id, **fields})


# --------------------------------------------------------------------------
# Authorizing
# --------------------------------------------------------------------------

# Returns: value when it is a str, "" for None; else raises.
# Errors: Raises PublishRefused ("input") naming the field.
def _text(req: dict, name: str, cap: int) -> str:
    v = req.get(name)
    if v is None:
        return ""
    if not isinstance(v, str) or "\0" in v:
        raise _refuse(f"{name} must be text", "input", "reload the run and decide again")
    if len(v) > cap:
        raise _refuse(f"{name} is longer than {cap} characters", "input", "shorten it")
    return v


# Returns: req[name] when it is a bool, default when absent.
# Errors: Raises PublishRefused ("input") for any other value.
def _flag(req: dict, name: str, default: bool = False) -> bool:
    v = req.get(name, default)
    if not isinstance(v, bool):
        raise _refuse(f"{name} must be true or false", "input", "reload the run and decide again")
    return v


# Returns: The criteria ids a person accepted as not covered ("AC1,AC2"), sorted and
#   comma-separated; "" for none.
# Errors: Raises PublishRefused ("input") for anything but AC<n> ids separated by commas.
def _criteria_ids(value) -> str:
    text = str(value or "").replace(" ", "")
    if text and not re.fullmatch(r"AC\d{1,3}(,AC\d{1,3}){0,199}", text, flags=re.IGNORECASE):
        raise _refuse("the incomplete-criteria decision must name criteria (AC1,AC2)", "input",
                      "reload the run and decide again")
    return ",".join(sorted({x.upper() for x in text.split(",") if x}))


# The merge preconditions a person may acknowledge as unknown (preconditions()).
UNKNOWNS = ("required_checks", "required_reviews", "protection")


# Returns: The unknown merge preconditions acknowledged, sorted ([] for none).
# Errors: Raises PublishRefused ("input") for anything but a list of UNKNOWNS names.
def _unknowns(value) -> list[str]:
    if value in (None, ""):
        return []
    if not isinstance(value, list) or any(v not in UNKNOWNS for v in value):
        raise _refuse("acknowledge_unknown must list " + ", ".join(UNKNOWNS), "input",
                      "reload the run and decide again")
    return sorted(set(value))


# Returns: A 40-hex commit id from req[name], or "" when absent or empty.
# Errors: Raises PublishRefused ("input") for anything else.
def _sha_field(req: dict, name: str) -> str:
    v = req.get(name) or ""
    if v and (not isinstance(v, str) or not _SHA.fullmatch(v)):
        raise _refuse(f"{name} must be a commit id", "input", "reload the run and decide again")
    return v


# Refuses any authorization of a candidate the person rejected or asked changes for
# (harness.github.record.approval_of(): "rejected", "changes_requested" while the change
# request is open, read with lineage, the revision's progress as the run page reads it;
# one waiting for a larger budget still lets the original be approved).
# Errors: Raises PublishRefused with that state as its kind.
def _refuse_by_decision(records: Sequence[dict], lineage: dict | None = None) -> None:
    ap = approval_state(records, lineage=lineage)
    if ap["state"] == "rejected":
        raise _refuse("you rejected this candidate; nothing more is done with it", "rejected",
                      "start a new task for further work")
    if ap["state"] == "changes_requested" and not ap["can"]["approve"]:
        rev = ap.get("revision") or {}
        raise _refuse("you requested changes to this candidate, so it is not offered for "
                      "publication" + (f"; it is revised in run {rev['run_id']}"
                                       if rev.get("run_id") else ""),
                      "changes_requested", "approve the revised candidate in its own run")


# Fills the push_revision fields of authorization a: the branch and head an earlier run of
# the lineage published (follow, follow_up_of()), which the request must name exactly.
# Errors: Raises PublishRefused: "not_authorized" with nothing of the lineage on GitHub,
#   "pr_closed" for a merged or closed pull request, "follow_up_unsupported" for a direct
#   commit to the default branch, "approval_mismatch" for another branch or head.
def _check_revision_push(a: dict, req: dict, follow: dict | None) -> None:
    if not follow:
        raise _refuse("no earlier run of this lineage published anything to update",
                      "not_authorized", "publish this candidate with another operation")
    if not follow["open"]:
        raise _refuse(f"pull request #{follow['pr_number']} on {follow['branch']} is "
                      f"{follow['git_state'].replace('_', ' ')}; a revision is not pushed into "
                      "it", "pr_closed", "start a new task for further changes")
    if follow["direct"]:
        raise _refuse("the original was committed directly to the default branch; a revision "
                      "of it is not pushed there", "follow_up_unsupported",
                      "start a new task from the default branch")
    if follow.get("repo") and follow["repo"] != a["repo"]:
        raise _refuse(f"run {follow['run_id']} published to {follow['repo']}, not {a['repo']}",
                      "destination", "start a new task for this repository")
    head = _text(req, "head_branch", 300)
    exp = _sha_field(req, "expected_remote_head")
    if head != follow["branch"] or exp != follow["expected_remote_head"]:
        raise _refuse(f"run {follow['run_id']} published {str(follow['expected_remote_head'])[:12]} "
                      f"to {follow['branch']}; the request named "
                      f"{exp[:12] or 'nothing'} on {head or 'no branch'}", "approval_mismatch",
                      "reload the run and approve the revision push again")
    a.update(head_branch=head, branch_mode="existing", expected_remote_head=exp,
             pr_number=int(follow["pr_number"] or 0), follow_up_run=follow["run_id"])


# Checks a request against the run's record and the candidate as it is now, and
# builds the authorization it would record (nothing is written; no network).
# Inputs: req is the request body (the AUTH BODY of the git-ops interface);
#   viewer the connected GitHub account, for the final commit's identity
#   (git_identity.resolve()), or None; viewer_error why GitHub did not say who it is;
#   records the run's publication record; now the time (default: now).
# Returns: The authorization dict, with auth_id, final_commit, sentence and
#   auth_sha256.
# Errors: Raises PublishRefused: "input" for a malformed field, "not_authorized"
#   without confirm (or a direct commit without confirm_direct, a merge or
#   mark_ready with no pull request opened), "destination" for another
#   repository, "no_remote", "record_only" for a record that cannot be read,
#   "criterion_failed" for any failed criterion (every operation),
#   "incomplete", "missing_branch", "candidate_changed" when the candidate
#   commit or tree is not the one named, "tree_mismatch" and "drift" as publish
#   refuses them, "branch_invalid", "pr_not_draft"
#   (mark_ready), "approval_mismatch" (texts whose digest is not the approved
#   one, a final commit not prepared from these texts, a pull request or head
#   not the recorded ones, a sentence or sentence_sha256 that is not this
#   authorization's), "no_identity" for an operation that makes or pushes a
#   commit with no account to be its author, "identity_changed" when the
#   commit's author (a prepared commit's, or commit_author as the request names
#   it) is not the connected account, and candidate_of()'s refusals.
def check_request(run_dir: Path, req: dict, *, where: Locations, git_base: str = GITHUB_WEB,
                  viewer=None, records: Sequence[dict] | None = None,
                  authorized_by: str = "owner", now: float | None = None,
                  lineage: dict | None = None, viewer_error: str = "") -> dict:
    a = _check_request(run_dir, req, where=where, git_base=git_base, viewer=viewer,
                       records=records, authorized_by=authorized_by, now=now, lineage=lineage,
                       viewer_error=viewer_error)
    # The words the person read (the preview's sentence, echoed back, or its digest)
    # must be the words recorded.
    shown, digest = req.get("sentence"), req.get("sentence_sha256")
    if (shown is not None and shown != a["sentence"]) or (
            digest is not None and digest != sentence_sha256(a["sentence"])):
        raise _refuse("what you read is not what this approval would authorize: the sentence "
                      "differs (the candidate, the commit time or a decision changed)",
                      "approval_mismatch", "read the new sentence, then approve again")
    return a


# Returns: sha256 hex of an authorization's sentence (UTF-8).
def sentence_sha256(sentence: str) -> str:
    return hashlib.sha256(sentence.encode("utf-8")).hexdigest()


# check_request() without the sentence comparison.
def _check_request(run_dir: Path, req: dict, *, where: Locations, git_base: str = GITHUB_WEB,
                   viewer=None, records: Sequence[dict] | None = None,
                   authorized_by: str = "owner", now: float | None = None,
                   lineage: dict | None = None, viewer_error: str = "") -> dict:
    run_id = Path(run_dir).name
    records = list(read_publication(run_id) if records is None else records)
    op = req.get("operation")
    if op not in OPERATIONS:
        raise _refuse(f"no such operation: {op!r}", "input",
                      "choose one of " + ", ".join(OPERATIONS))
    if req.get("confirm") is not True:
        raise _refuse("an operation needs your explicit confirmation", "not_authorized",
                      "read what it does, then confirm it")
    # Every field is read before the run is: a malformed request is "input" whatever
    # the run's state.
    texts = {k: _text(req, k, cap) for k, cap in (("commit_message", MAX_MESSAGE),
                                                   ("pr_title", MAX_TITLE),
                                                   ("pr_body", MAX_BODY))}
    a = {"operation": op, "authorized_by": authorized_by,
         "edited_by_user": _flag(req, "edited_by_user"),
         "accept_incomplete": _criteria_ids(req.get("accept_incomplete")),
         "accept_stale_base": _sha_field(req, "accept_stale_base"),
         "first_base_commit": _flag(req, "first_base_commit"),
         "confirm_direct": _flag(req, "confirm_direct"),
         "acknowledge_unknown_protection": _flag(req, "acknowledge_unknown_protection"),
         "draft": _flag(req, "draft", True), "delete_branch": _flag(req, "delete_branch"),
         "acknowledge_unknown": _unknowns(req.get("acknowledge_unknown")),
         "merge_method": "", "pr_number": 0, "expected_remote_head": "",
         "branch_mode": "new", **texts}
    a["approved_text_sha256"] = text_sha256(texts["commit_message"], texts["pr_title"],
                                            texts["pr_body"])
    given = req.get("approved_text_sha256") or ""
    if given and given != a["approved_text_sha256"]:
        raise _refuse("the texts sent are not the texts you approved (their digest differs)",
                      "approval_mismatch", "reload the run, read the texts again and approve")
    _refuse_by_decision(records, lineage)
    follow = follow_up_of(Path(run_dir))
    base = _text(req, "base", 300)
    if op in ("merge_pr", "mark_ready") and not base:
        base = str((recorded_pr(records) or {}).get("base") or "")
    if op == "push_revision" and not base:
        base = str((follow or {}).get("base") or "")
    if branches.problem(base):
        raise _refuse(f"base branch: {branches.problem(base)}", "branch_invalid",
                      "choose the base branch again")
    a["base"] = base
    try:
        c = candidate_of(Path(run_dir), where)
    except GitHubError:
        raise
    except Exception as exc:  # noqa: BLE001 - a record that cannot be read approves nothing
        raise _refuse(f"this run's record cannot be read: {type(exc).__name__}: {exc}"[:400],
                      "record_only", "the run cannot be approved; run the task again") from None
    full = repo_of(c.origin_path, base=git_base)
    if not full:
        raise _refuse(f"{c.origin_path} has no GitHub origin", "no_remote",
                      "select the repository from GitHub and run the task again")
    if req.get("repo") != full:
        raise _refuse(f"the run publishes to {full}, and the request named "
                      f"{req.get('repo') or 'no repository'}", "destination",
                      "reload the run, check the repository, and decide again")
    a.update(repo=full, candidate_id=c.candidate_id, run_base_sha=c.base_sha,
             diff_sha256=c.diff_sha256)
    # Every operation, merge and mark_ready included: a failed criterion stops it.
    refuse_failed_criteria(c)
    if follow and follow["open"] and op in ("push_branch", "open_pr", "direct_commit"):
        # The original is on GitHub: the revision updates it, never a second branch or PR.
        raise _refuse(f"run {follow['run_id']} already published the original to "
                      f"{follow['branch']}"
                      + (f" (pull request #{follow['pr_number']})" if follow["pr_number"] else "")
                      + "; this revision is published by pushing it there as a fast-forward",
                      "follow_up_required", "approve Push revision instead")
    if op == "merge_pr":
        return _finish(_check_merge(a, req, c, records), records, now)
    if op == "mark_ready":
        return _finish(_check_ready(a, req, c, records), records, now)
    refuse_unaccepted_incomplete(c, a["accept_incomplete"])
    try:
        with _room(c) as (room, tip):
            d = _diff_in(room, c, tip)
            empty = is_empty_base(room, c.base_sha)
            base_author = git_identity.commit_facts(room, c.base_sha).get("author") if empty \
                else ""
    except MissingCandidate:
        raise _refuse(f"the candidate branch {c.branch} is no longer in the working copy",
                      "missing_branch", "it was pruned; run the task again") from None
    if req.get("candidate_commit") != d["tip"] or req.get("candidate_tree") != d["tree"]:
        raise _refuse(
            f"the candidate is {d['tip'][:12]} (tree {d['tree'][:12]}), not the "
            f"{str(req.get('candidate_commit') or 'nothing')[:12]} (tree "
            f"{str(req.get('candidate_tree') or 'nothing')[:12]}) you reviewed",
            "candidate_changed", "reload the run, review the candidate as it is now, and "
                                 "approve again")
    if d.get("mismatch"):
        raise _refuse(f"this is not the candidate the checks examined: {d['mismatch']}",
                      "tree_mismatch", "run the task again rather than publishing unchecked work")
    if not d["matches_run"]:
        raise _refuse("the diff in the working copy is not the diff the reviewers read", "drift",
                      "run the task again rather than publishing unreviewed work")
    a.update(candidate_commit=d["tip"], candidate_tree=d["tree"], empty_base=empty,
             files_changed=len(d.get("files") or []))
    # Every other operation makes or pushes a commit: its author is the connected account.
    who = git_identity.require(None, viewer, why=viewer_error)
    # The commit the final commit goes on: the run's base; for a run that started from an
    # empty repository without this account, the empty base by this account instead (the
    # same empty tree, so the same change), made in the commit store when it is carried out.
    on = (empty_base_sha(who) if empty and base_author != git_identity.author_of(who)
          else c.base_sha)
    if not texts["commit_message"].strip():
        raise _refuse("the commit needs a message", "input", "write or keep the drafted message")
    if op == "open_pr" and not texts["pr_title"].strip():
        raise _refuse("the pull request needs a title", "input", "write or keep the drafted title")
    if op == "push_revision":
        _check_revision_push(a, req, follow)
    elif op == "direct_commit":
        if not a["confirm_direct"]:
            raise _refuse("a direct commit to the default branch needs its own confirmation",
                          "not_authorized", "confirm it, or publish to a branch and open a "
                                            "pull request")
        a["head_branch"] = base
    elif op in ("push_branch", "open_pr") or (op == "prepare_commit" and req.get("head_branch")):
        head = _text(req, "head_branch", 300)
        why = branches.problem(head)
        if why:
            raise _refuse(f"feature branch: {why}", "branch_invalid", "choose another name")
        if head == base:
            raise _refuse("the feature branch cannot be the base branch", "branch_invalid",
                          "choose a new feature branch (a direct commit is a separate, "
                          "advanced choice)")
        mode = (req.get("branch_mode") or "new") if op != "prepare_commit" else "new"
        if mode not in ("new", "existing"):
            raise _refuse("branch_mode must be new or existing", "input", "decide again")
        a.update(head_branch=head, branch_mode=mode)
        if mode == "existing":
            a["expected_remote_head"] = _sha_field(req, "expected_remote_head")
            if not a["expected_remote_head"]:
                raise _refuse("an existing branch needs the head you saw on it", "input",
                              "check the branch again, then approve")
    else:
        a["head_branch"] = ""
    # Whether the repository is still empty is GitHub's answer, read when the operation is
    # carried out (execute): one whose default branch already holds the empty base needs no
    # first base commit, so nothing here asks for its approval.
    bound = _sha_field(req, "final_commit")
    if bound and op == "push_revision":
        raise _refuse("a revision push makes its own commit on the published head", "input",
                      "approve it without a prepared commit")
    prior = _prepared(records, bound) if bound else None
    if prior is not None and not git_identity.same(prior.get("identity"), who):
        if op != "prepare_commit":
            raise _refuse(f"commit {bound[:12]} was prepared as "
                          f"{git_identity.author_of(prior.get('identity')) or 'another author'}"
                          f", and GitHub is now connected as {git_identity.words(who)}",
                          "identity_changed",
                          "prepare the commit again (Prepare commit) to make it as the "
                          "connected account, or connect the account it names")
        # Preparing the commit again: a new commit by the connected account.
        bound = prior = ""
    a["bound_final"] = bound
    if bound:
        if prior is None:
            raise _refuse(f"no commit {bound[:12]} was prepared for this run",
                          "approval_mismatch", "reload the run and approve the prepared commit")
        if prior.get("message") != commit_message_of(texts["commit_message"]):
            raise _refuse(f"the message is not the one commit {bound[:12]} was prepared with",
                          "approval_mismatch", "prepare the commit again with the new message")
        if prior.get("tree") != d["tree"] or prior.get("candidate_commit") != d["tip"]:
            raise _refuse(f"commit {bound[:12]} was prepared from another candidate",
                          "approval_mismatch", "prepare the commit again")
        a.update(identity=who, commit_epoch=prior["commit_epoch"],
                 final_parent=prior["parent"], final_commit=bound)
    else:
        # The commit time a preview showed (commit_time) is kept when it is recent, so
        # the commit id the person read in the preview is the one made.
        t = int(now or time.time())
        shown = req.get("commit_time")
        if isinstance(shown, int) and not isinstance(shown, bool) and 0 <= t - shown <= 86400:
            t = shown
        a.update(identity=who, commit_epoch=t,
                 final_parent=a["expected_remote_head"] if op == "push_revision" else on)
    a["commit_author"] = git_identity.author_of(a["identity"])
    named = req.get("commit_author")
    if isinstance(named, str) and named and named != a["commit_author"]:
        # The author the Approve tab showed is not the one this approval would use.
        raise _refuse(f"the commit author you read ({named}) is not the author now "
                      f"({git_identity.words(a['identity'])})", "identity_changed",
                      "read the new author, then approve again")
    if op != "push_revision":
        _refuse_own_branch(a, records)
    return _finish(a, records, now)


# Refuses publishing to an existing branch whose head is a commit this run published
# (own_commits()) unless that is the commit authorization a publishes: a final commit's
# only parent is the run's base, so a different one is not a fast-forward of it. The
# same commit again is a no-op re-publish (the push is skipped, the branch reused).
# Errors: Raises PublishRefused "branch_diverged".
def _refuse_own_branch(a: dict, records: Sequence[dict]) -> None:
    held = a.get("expected_remote_head") or ""
    if a.get("branch_mode") != "existing" or held not in own_commits(records):
        return
    final = a.get("final_commit") or predicted_commit(
        a["candidate_tree"], a["final_parent"], commit_message_of(a["commit_message"]),
        a["identity"], a["commit_epoch"])
    if final != held:
        raise _refuse(f"this run already published {held[:12]} to {a['head_branch']}; the "
                      f"commit {final[:12]} approved now is not a fast-forward of it",
                      "branch_diverged", "publish the commit already on that branch again, or "
                                         "publish to a new branch")


# Returns: The final commits this run pushed (its "pushed" records).
def own_commits(records: Sequence[dict]) -> set[str]:
    return {str(r.get("tip")) for r in records if r.get("event") == "pushed" and r.get("tip")}


# Returns: The final commit this run prepared last (the one the Approve tab binds the next
#   operation to), or "".
def _current_final(records: Sequence[dict]) -> str:
    return next((str(r.get("final_commit") or "") for r in reversed(records)
                 if r.get("event") == "commit_prepared"), "")


# Returns: Why the existing branch at sha cannot take this run's next commit when sha is a
#   commit this run published that is not the one it prepared last ("" when it is that
#   one, or when this run did not publish sha). Agrees with _refuse_own_branch() for the
#   commit the Approve tab binds.
def _own_branch_why(sha: str, records: Sequence[dict]) -> str:
    if sha not in own_commits(records) or sha == _current_final(records):
        return ""
    return (f"this run published {sha[:12]} there earlier; the commit prepared now is not a "
            "fast-forward of it")


# Returns: The merge authorization fields for a, from the pull request this
#   run recorded opening.
# Errors: Raises PublishRefused: "not_authorized" when none was opened,
#   "approval_mismatch" when the request names another pull request or head,
#   "input" for a method that is not merge, squash or rebase.
def _check_merge(a: dict, req: dict, c: Candidate, records: Sequence[dict]) -> dict:
    pr = recorded_pr(records)
    if pr is None:
        raise _refuse("no pull request was opened for this run", "not_authorized",
                      "open a pull request first")
    if req.get("pr_number") != pr.get("number"):
        raise _refuse(f"this run opened #{pr.get('number')}, and the request named "
                      f"#{req.get('pr_number')}", "approval_mismatch", "reload the run")
    head = _sha_field(req, "final_commit")
    if not head or head != pr.get("head_sha"):
        raise _refuse(f"the pull request was opened with {str(pr.get('head_sha'))[:12]}, and "
                      f"the request named {head[:12] or 'nothing'}", "approval_mismatch",
                      "reload the run and read the pull request again")
    method = req.get("merge_method")
    if method not in MERGE_METHODS:
        raise _refuse("choose merge, squash or rebase", "input", "choose a merge method")
    stored = next((r for r in reversed(records) if r.get("event") in ("commit_prepared", "pushed")
                   and (r.get("final_commit") or r.get("tip")) == head), {})
    a.update(pr_number=pr["number"], head_branch=str(pr.get("branch") or ""),
             merge_method=method, final_commit=head, bound_final=head,
             candidate_commit=str(stored.get("candidate_commit") or c.commit or head),
             candidate_tree=str(stored.get("tree") or c.tree or ""),
             base=a["base"] or str(pr.get("base") or ""))
    return a


# Returns: The mark_ready authorization fields for a: the pull request this run
#   opened as a draft, at the head it was opened with.
# Errors: Raises PublishRefused: "not_authorized" when none was opened,
#   "approval_mismatch" for another pull request or head, "pr_not_draft" when the
#   record shows it was opened ready or already marked ready.
def _check_ready(a: dict, req: dict, c: Candidate, records: Sequence[dict]) -> dict:
    a = _check_merge(a, {**req, "merge_method": "merge"}, c, records)
    a["merge_method"] = ""
    pr = recorded_pr(records) or {}
    marked = any(r.get("event") == "pr_marked_ready" and r.get("number") == pr.get("number")
                 for r in records)
    if not pr.get("draft", True) or marked:
        raise _refuse(f"pull request #{pr.get('number')} is not a draft", "pr_not_draft",
                      "it is already ready for review")
    return a


# Completes authorization a: a repeated request returns the authorization
# recorded for the same decision (KEY_FIELDS) unchanged while it is valid
# (invalid()); the same decision made again after it was declined, superseded
# or expired is a new authorization (its id from "renewal", counted). Otherwise
# the final commit is predicted (when not bound), and auth_id, sentence and
# auth_sha256 are set.
# Returns: The authorization.
def _finish(a: dict, records: Sequence[dict], now: float | None) -> dict:
    a.setdefault("bound_final", "")
    for k in KEY_FIELDS:
        a.setdefault(k, "" if k not in ("draft", "delete_branch", "first_base_commit",
                                        "confirm_direct", "acknowledge_unknown_protection")
                     else False)
    key = {k: a[k] for k in KEY_FIELDS}
    renewal = 0
    while True:
        auth_id = _digest({**key, **({"renewal": renewal} if renewal else {})})[:16]
        prior = find_authorization(records, auth_id)
        if prior is None or not invalid(records, prior, now)[0]:
            break
        renewal += 1
    if renewal:
        a["renewal"] = renewal
    if prior is not None:
        refuse_refused_again(records, prior)
        return {**prior, "repeated": True}
    if a["operation"] not in ("merge_pr", "mark_ready") and not a.get("final_commit"):
        a["final_commit"] = predicted_commit(a["candidate_tree"], a["final_parent"],
                                             commit_message_of(a["commit_message"]),
                                             a["identity"], a["commit_epoch"])
    refuse_refused_again(records, a)
    a["auth_id"] = auth_id
    a["sentence"] = describe(a)
    a["sentence_sha256"] = sentence_sha256(a["sentence"])
    a["auth_sha256"] = _digest({k: v for k, v in a.items() if k != "auth_sha256"})
    return a


# Returns: The exact words of what authorization a lets Haskap do (_action_words()),
#   followed by every decision the person made with it: criteria accepted as not
#   verified, a moved base accepted, unknown merge preconditions (merge_pr) or an
#   unknown branch protection (direct_commit) acknowledged.
def describe(a: dict) -> str:
    out = [_action_words(a)]
    inc = [x for x in str(a.get("accept_incomplete") or "").split(",") if x]
    if inc:
        out.append(f"You accept {', '.join(inc)} as not independently verified.")
    if a.get("accept_stale_base"):
        out.append(f"You accept publishing although {a.get('base')} has moved to "
                   f"{a['accept_stale_base'][:12]}, past the base the checks ran on "
                   f"({str(a.get('run_base_sha'))[:12]}): the change was not tested together "
                   "with those commits.")
    if a.get("operation") == "merge_pr" and a.get("acknowledge_unknown"):
        out.append("You acknowledge that GitHub does not show "
                   + ", ".join(x.replace("_", " ") for x in a["acknowledge_unknown"])
                   + " for this pull request; the merge goes ahead without knowing "
                   + ("it." if len(a["acknowledge_unknown"]) == 1 else "them."))
    if a.get("operation") == "direct_commit" and a.get("acknowledge_unknown_protection"):
        out.append(f"You acknowledge that whether {a.get('base')} is protected on GitHub is "
                   "unknown.")
    return " ".join(out)


# Each action the Approve tab offers: (its name, what it does in one sentence, its button).
# "{base}" and "{pr}" are filled from the authorization (summary_of).
SUMMARY_WORDS = {
    "prepare_commit": ("Prepare commit",
                       "Creates a local commit. Nothing is pushed to GitHub.",
                       "Prepare commit"),
    "push_branch": ("Commit and push",
                    ("Publishes the approved commit to the selected branch. "
                     "No pull request is created."),
                    "Approve and push branch"),
    "draft_pr": ("Open draft pull request",
                 "Pushes the approved commit and opens a draft pull request. Nothing is merged.",
                 "Approve and open draft PR"),
    "ready_pr": ("Open pull request for review",
                 ("Pushes the approved commit and opens a pull request ready for review. "
                  "Nothing is merged."),
                 "Approve and open PR for review"),
    "direct_commit": ("Commit directly to {base}",
                      "Publishes the approved commit directly to {base}.",
                      "Approve and commit to {base}"),
    "push_revision": ("Update the pushed branch",
                      ("Pushes the approved commit to the published branch as a fast-forward. "
                       "Nothing is merged."),
                      "Approve and update the branch"),
    "mark_ready": ("Mark pull request ready for review",
                   "Marks draft pull request {pr} ready for review. Nothing is merged.",
                   "Approve and mark ready"),
    "merge_pr": ("Merge pull request", "Merges pull request {pr} into {base}.",
                 "Approve and merge"),
}


# Returns: The action id of authorization a (SUMMARY_WORDS): its operation, with open_pr
#   split into draft_pr and ready_pr.
def action_of(a: dict) -> str:
    op = str(a.get("operation") or "")
    if op == "open_pr":
        return "draft_pr" if a.get("draft", True) is not False else "ready_pr"
    return op


# Returns: The structured summary of authorization a, from its own fields only, so it cannot
#   say anything the bound sentence (describe()) does not: {"operation", "action",
#   "action_label", "consequence", "button", "repository", "from_branch" ("" for a direct
#   commit and for a commit prepared without a branch), "branch_mode",
#   "into_branch", "changes": {"files"}, "merge", "pr": {"title", "draft"} | None,
#   "accepts" (criteria accepted as not independently verified), "notes" (other decisions
#   the person makes with it), "strong_confirmation" (a direct commit), "technical"
#   (candidate commit, reviewed tree, final commit and parent, run base, author, committer,
#   email source, commit time, repository, branches, GitHub login, who authorized it, auth
#   id, sentence and its sha256; candidate_branch, current_base_head and integrity are ""
#   for the caller to fill)}.
# Inputs: files is the number of changed files when a does not hold files_changed.
def summary_of(a: dict, files: int | None = None) -> dict:
    act = action_of(a)
    base, head = str(a.get("base") or ""), str(a.get("head_branch") or "")
    pr = f"#{a['pr_number']}" if a.get("pr_number") else ""
    label, consequence, button = (w.format(base=base, pr=pr).replace("  ", " ")
                                  for w in SUMMARY_WORDS.get(act, (act, "", "Approve")))
    notes = []
    if a.get("empty_base") and a.get("first_base_commit"):
        notes.append(f"{base} is created first with one empty commit (no files).")
    if a.get("accept_stale_base"):
        notes.append(f"{base} moved to {str(a['accept_stale_base'])[:12]} after the checks ran; "
                     "the change was not tested with those commits.")
    if act in ("push_branch", "draft_pr", "ready_pr") and a.get("branch_mode") == "existing":
        notes.append(f"{head} already exists on GitHub; it is updated as a fast-forward."
                     if a.get("expected_remote_head") != a.get("final_commit") else
                     f"{head} already holds the approved commit; nothing is pushed.")
    if act == "direct_commit" and a.get("acknowledge_unknown_protection"):
        notes.append(f"Whether {base} is protected on GitHub is unknown.")
    if act == "merge_pr" and a.get("delete_branch"):
        notes.append(f"{head} is deleted after the merge.")
    identity = a.get("identity") or {}
    author = str(a.get("commit_author") or "")
    return {"operation": str(a.get("operation") or ""), "action": act, "action_label": label,
            "consequence": consequence, "button": button,
            "repository": str(a.get("repo") or ""),
            # A direct commit publishes to the base itself: no branch it comes from.
            "from_branch": "" if act == "direct_commit" else head,
            "branch_mode": str(a.get("branch_mode") or ""), "into_branch": base,
            "changes": {"files": int(a.get("files_changed") or files or 0)},
            "merge": (f"{MERGE_WORDS.get(str(a.get('merge_method')), 'Merge')}"
                      if act == "merge_pr" else "Not included"),
            "pr": ({"title": str(a.get("pr_title") or "").strip(),
                    "draft": a.get("draft", True) is not False}
                   if act in ("draft_pr", "ready_pr") else None),
            "accepts": [x for x in str(a.get("accept_incomplete") or "").split(",") if x],
            "notes": notes, "strong_confirmation": act == "direct_commit",
            "technical": {
                "candidate_commit": str(a.get("candidate_commit") or ""),
                "candidate_id": str(a.get("candidate_id") or ""), "candidate_branch": "",
                "reviewed_tree": str(a.get("candidate_tree") or ""),
                "final_commit": str(a.get("final_commit") or ""),
                "final_parent": str(a.get("final_parent") or ""),
                "run_base_commit": str(a.get("run_base_sha") or ""), "current_base_head": "",
                "author": author, "committer": author,
                "email_source": str(identity.get("source") or ""),
                "commit_time": a.get("commit_epoch"), "repository": str(a.get("repo") or ""),
                "head_branch": head, "base_branch": base,
                "github_login": str(identity.get("login") or ""),
                "authorized_by": str(a.get("authorized_by") or ""), "integrity": "",
                "auth_id": str(a.get("auth_id") or ""), "sentence": str(a.get("sentence") or ""),
                "sentence_sha256": str(a.get("sentence_sha256") or "")}}


# Returns: The words of the operation itself in authorization a. The commit is named
#   with its whole message: its subject alone when that is all of it, else the message
#   shown above it, by its number of lines and its subject. A commit already prepared
#   (bound_final) is pushed as "the prepared commit", never created again. An open_pr or
#   push_branch onto an existing branch that already holds the commit says nothing is pushed.
def _action_words(a: dict) -> str:
    final, tree = str(a.get("final_commit") or "")[:12], str(a.get("candidate_tree") or "")[:12]
    cand = str(a.get("candidate_commit") or "")[:12]
    lines = commit_message_of(a.get("commit_message") or "").strip().splitlines()
    subject = lines[0] if lines else ""
    message = (f"the message \"{subject}\"" if len(lines) < 2 else
               f"the full commit message shown above ({len(lines)} lines, beginning "
               f"\"{subject}\")")
    made = (f"commit {final} (tree {tree}, the tree of the reviewed candidate {cand}) with "
            f"{message}")
    first = (f" {a['repo']} has no commits, so first create {a['base']} holding Haskap's empty "
             f"base commit {str(a.get('final_parent'))[:12]} (no files)." if a.get("empty_base")
             and a.get("first_base_commit") else "")
    op = a["operation"]
    bound = bool(a.get("bound_final"))
    if op == "push_revision":
        return (f"Create {made} on top of {str(a.get('expected_remote_head'))[:12]}, the commit "
                f"already published to {a['head_branch']}, and push it to {a['head_branch']} on "
                f"{a['repo']} as a fast-forward (never a force push). "
                + (f"Pull request #{a['pr_number']} shows it after the push" if a.get("pr_number")
                   else "No pull request is opened")
                + "; nothing is merged, closed or reopened.")
    if op == "prepare_commit":
        return (f"Keep the prepared {made} on this computer." if bound else
                f"Create {made} on this computer.") + " Nothing is pushed."
    if op == "mark_ready":
        return f"Mark draft PR #{a['pr_number']} ready for review. Nothing is merged."
    if op == "merge_pr":
        return (f"Merge pull request #{a['pr_number']} on {a['repo']} into {a['base']} by "
                f"{a['merge_method']} (\"{MERGE_WORDS.get(a['merge_method'], '')}\" on GitHub), "
                f"only while its head is {final}. The branch "
                f"{a['head_branch']} is "
                f"{'deleted after the merge' if a['delete_branch'] else 'kept'}.")
    if op == "direct_commit":
        return ((f"Push the prepared {made}" if bound else f"Create {made} and push it")
                + f" directly to {a['base']}, the default branch of "
                f"{a['repo']}, as a fast-forward (never a force push).{first} No pull request "
                "is opened.")
    kind = "draft" if a.get("draft") else "ready-for-review"
    if a.get("branch_mode") == "existing" and a.get("final_commit") and \
            a.get("expected_remote_head") == a.get("final_commit"):
        # The branch already holds the approved commit (this run pushed it): reused.
        if op == "open_pr":
            return (f"Open a {kind} pull request from {a['head_branch']} (already pushed) into "
                    f"{a['base']} on {a['repo']}, titled \"{a['pr_title'].strip()}\". Its head "
                    f"is {'the prepared ' if bound else ''}{made}. Nothing is pushed and nothing "
                    "is merged.")
        return (f"Nothing to push: {a['head_branch']} on {a['repo']} already holds "
                f"{'the prepared ' if bound else ''}{made}. "
                "No pull request is opened and nothing is merged.")
    where = ("the new branch" if a.get("branch_mode") == "new" else
             f"the existing branch (now at {str(a.get('expected_remote_head'))[:12]})")
    out = ((f"Push the prepared {made} to" if bound else f"Create {made}, and push it to")
           + f" {where} {a['head_branch']} on {a['repo']}, based on {a['base']}.{first}")
    if op == "open_pr":
        return out + (f" Then open a {kind} pull request from {a['head_branch']} into "
                      f"{a['base']} titled \"{a['pr_title'].strip()}\". Nothing is merged.")
    return out + " No pull request is opened and nothing is merged."


# The operations whose authorization carries the commit message and pull request texts.
TEXT_OPERATIONS = frozenset(OPERATIONS) - {"merge_pr", "mark_ready"}


# Checks a request and records it as an authorization (check_request()), both under the
# run's decision lock, so a change request or a rejection recorded at the same moment is
# either before it (and refuses it) or after it (and ends it); a repeated request records
# nothing and returns the first one.
# Inputs: texts_now(candidate_id) gives the text_sha256 of the texts the drafts record holds
#   for the candidate now (None when it holds none). A request bound to the texts it read
#   there (approved_text_sha256 given, as the Approve tab sends it) for an operation in
#   TEXT_OPERATIONS is refused when they are not those, so a tab that read the texts before
#   a newer edit never approves the older ones.
# Returns: The authorization, with "repeated": True when it was recorded before.
# Errors: check_request()'s PublishRefused; "text_changed" for texts other than texts_now's;
#   "busy" when another decision held the lock.
# Side effects: Appends "authorized" to the run's publication record.
def authorize(run_dir: Path, req: dict, *, where: Locations, git_base: str = GITHUB_WEB,
              viewer=None, authorized_by: str = "owner", now: float | None = None,
              lineage: dict | None = None, viewer_error: str = "",
              texts_now: Callable[[str], str | None] | None = None) -> dict:
    with _Deciding(Path(run_dir).name):
        a = check_request(run_dir, req, where=where, git_base=git_base, viewer=viewer,
                          authorized_by=authorized_by, now=now, lineage=lineage,
                          viewer_error=viewer_error)
        if texts_now is not None and a["operation"] in TEXT_OPERATIONS \
                and req.get("approved_text_sha256"):
            held = texts_now(str(a.get("candidate_id") or a.get("candidate_commit") or ""))
            if held and held != a["approved_text_sha256"]:
                raise _refuse("This text was changed after you read it.", "text_changed",
                              "Read it again.")
        if not a.get("repeated"):
            _append(Path(run_dir).name, {"event": "authorized", **a})
    return a


# --------------------------------------------------------------------------
# Decisions: decline, request changes
# --------------------------------------------------------------------------
#
# Each decision is recorded under the run's decision lock (harness.github.record.
# decision_lock), which every authorization and execute()'s validity check also take, so
# two decisions about one run never interleave. None of them sends anything: no git, no
# GitHub. While a publication runs (the publish lock is held) a decision is refused as
# "busy" with the state as it is; nothing is cancelled. A decision ends every authorization
# recorded before it that has not started (invalid(): "declined" or "superseded"), which
# execute() then refuses. A remote effect (a pushed branch, a pull request) stays on GitHub.

MAX_FEEDBACK = 8000
MAX_REASON = 2000
_REQUEST_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")


# Returns: The request's request_id.
# Errors: Raises PublishRefused ("input") for a missing or malformed one.
def _request_id(req: dict) -> str:
    rid = req.get("request_id")
    if not isinstance(rid, str) or not _REQUEST_ID.fullmatch(rid):
        raise _refuse("the request needs a request_id (letters, digits, . _ : -; up to 128)",
                      "input", "reload the run and decide again")
    return rid


# Takes the run's decision lock for one decision.
# Errors: Raises PublishRefused ("busy") when another decision held it for DECISION_WAIT.
class _Deciding:
    # Stores the run id.
    def __init__(self, run_id: str) -> None:
        self.run_id, self._cm = run_id, None

    # Takes the lock, or refuses.
    def __enter__(self) -> None:
        self._cm = decision_lock(self.run_id)
        if not self._cm.__enter__():
            self._cm.__exit__(None, None, None)
            raise _refuse("another decision about this run is being recorded", "busy",
                          "reload the run, then decide again")

    # Releases the lock.
    def __exit__(self, *exc) -> None:
        self._cm.__exit__(*exc)


# Refuses a decision while a publication of the run is running (the publish lock held).
# Errors: Raises PublishRefused ("busy") naming what the publication is doing; nothing is
#   recorded and nothing is cancelled.
def _refuse_while_publishing(run_id: str, records: Sequence[dict], what: str) -> None:
    if lock_held(run_id):
        words = publication_state(records, lock_present=True).get("words") or "publishing"
        raise _refuse(f"a publication of this run is running now ({words.rstrip('….')}); "
                      f"{what} was not recorded and nothing was cancelled", "busy",
                      "wait for it to finish, read the run's state, then decide again")


# Returns: The candidate a decision names, as it is now: {"candidate_id", "commit",
#   "tree"} of the run's gated candidate (the branch head and its tree read in a clean
#   room; the commit and tree its record names when the working copy is gone).
# Errors: Raises PublishRefused: "candidate_changed" when req names another candidate
#   (a stale tab), and gated_candidate()'s refusals.
def _named_candidate(run_dir: Path, req: dict, where: Locations) -> dict:
    from harness.github.publish import gated_candidate

    c = gated_candidate(Path(run_dir), where)
    try:
        with _room(c) as (room, tip):
            d = _diff_in(room, c, tip)
        now = {"candidate_id": c.candidate_id, "commit": d["tip"], "tree": d["tree"]}
    except (MissingCandidate, PublishRefused) as exc:
        if isinstance(exc, PublishRefused) and exc.kind not in ("missing_copy",
                                                                "missing_branch"):
            raise
        if not (c.commit and c.tree):
            raise _refuse(f"the candidate branch {c.branch} is no longer in the working copy",
                          "missing_branch", "it was pruned; run the task again") from None
        now = {"candidate_id": c.candidate_id, "commit": c.commit, "tree": c.tree}
    if (req.get("candidate_commit"), req.get("candidate_tree")) != (now["commit"], now["tree"]) \
            or (now["candidate_id"] and req.get("candidate_id") != now["candidate_id"]):
        raise _refuse(f"the candidate is {now['commit'][:12]} (tree {now['tree'][:12]}), not "
                      f"the {str(req.get('candidate_commit') or 'nothing')[:12]} this request "
                      "names", "candidate_changed",
                      "reload the run: the page showed another candidate")
    return now


# Refuses a request made from a page that read the record before it last changed: one
# naming seen_seq (harness.github.record.decision_seq() as the page read it) that differs.
# Errors: Raises PublishRefused ("stale_view"; "input" for a seen_seq that is not a number).
def _refuse_stale(req: dict, records: Sequence[dict]) -> None:
    seen = req.get("seen_seq")
    if seen is None:
        return
    if not isinstance(seen, int) or isinstance(seen, bool):
        raise _refuse("seen_seq must be a number", "input", "reload the run and decide again")
    if seen != decision_seq(records):
        raise _refuse("the run's state changed since this page read it", "stale_view",
                      "reload the run, read its state, then decide again")


# Returns: The ids of the authorizations a decision recorded now ends: each recorded, not
#   done and still valid.
def _open_authorizations(records: Sequence[dict]) -> list[str]:
    return [str(a.get("auth_id")) for a in records if a.get("event") == "authorized"
            and outcome_of(records, a) != "done" and not invalid(records, a)[0]]


# Returns: Why a verification of the run's criteria may not be recorded now ("" when it
#   may): a publication of the run is running (its publish lock held), or an authorization is
#   recorded, not done and still valid. execute() checks the accepted criteria again, so a
#   result landing then would make the approved operation refuse.
def verification_busy(run_id: str) -> str:
    if lock_held(run_id):
        return "a publication of this run is running"
    if _open_authorizations(read_publication(run_id)):
        return "an approval of this run is recorded and not finished"
    return ""


# Returns: The repeated answer for a decision whose request_id the record holds: the
#   recorded event when it is the same decision (event and candidate) with the same text,
#   else None when the id is unused.
# Errors: Raises PublishRefused ("input") when the id was used for another decision.
def _repeated(records: Sequence[dict], rid: str, event: str, req: dict,
              text_field: str) -> dict | None:
    prior = next((r for r in records if r.get("request_id") == rid
                  and r.get("event") in ("changes_requested", "rejected", "declined",
                                         "approved_locally")), None)
    if prior is None:
        return None
    same = (prior.get("event") == event and prior.get("candidate_commit") ==
            req.get("candidate_commit") and prior.get("candidate_tree") ==
            req.get("candidate_tree") and str(prior.get(text_field) or "").strip()
            == str(req.get(text_field) or "").strip())
    if not same:
        raise _refuse("this request id was already used for another decision", "input",
                      "reload the run and decide again")
    return prior


# Returns: The facts of where the run's publication stands, recorded with a decision:
#   remote_effect, git_state and the branch and pull request number on GitHub.
def _remote_facts(records: Sequence[dict]) -> dict:
    pub = publication_state(records)
    ap = approval_state(records)
    return {"remote_effect": ap["remote_effect"], "git_state": ap["git_state"],
            "branch": pub.get("branch") or "", "pr_number": pub.get("pr_number")}


# Records that the person declined operation ("not now"; for merge_pr and mark_ready:
# leave the pull request as it is); nothing is sent anywhere. It ends an authorization of
# the operation's group that has not started.
# Inputs: request_id (optional) makes a repeated request (the same id) answer the same
#   without recording it again.
# Returns: {"declined": True, "operation"}.
# Errors: Raises PublishRefused: "input" for an unknown operation (or a malformed
#   request_id, or one used for another operation), "busy" while a publication runs
#   (nothing is cancelled), "rejected" and "changes_requested" when the candidate was
#   rejected or changes were requested (nothing is left to decline).
def decline(run_id: str, operation: str, reason: str = "", *,
            request_id: str | None = None, lineage: dict | None = None) -> dict:
    if operation not in OPERATIONS:
        raise _refuse(f"no such operation: {operation!r}", "input", "")
    rid = _request_id({"request_id": request_id}) if request_id is not None else ""
    with _Deciding(run_id):
        records = read_publication(run_id)
        prior = next((r for r in records if rid and r.get("request_id") == rid), None)
        if prior is not None:
            if prior.get("event") != "declined" or prior.get("operation") != operation:
                raise _refuse("this request id was already used for another decision",
                              "input", "reload the run and decide again")
            return {"declined": True, "operation": operation}
        _refuse_while_publishing(run_id, records, "the decline")
        ap = approval_state(records, lineage=lineage)
        if ap["state"] == "rejected" or (ap["state"] == "changes_requested"
                                         and not ap["can"]["approve"]):
            raise _refuse(f"nothing is left to decline: {ap['words']}", ap["state"],
                          "read the run's state")
        _append(run_id, {"event": "declined", "operation": operation,
                         "reason": str(reason)[:500], **({"request_id": rid} if rid else {})})
    return {"declined": True, "operation": operation}


# Records the person's request for changes to the run's candidate: their feedback, the
# candidate's exact identity and the number of the revision it asks for: this run's own
# revision number + 1 (the original candidate is revision 1; a revision run's number is
# the one its record names: revision_parent()). The caller then starts the revision
# run, which names this run as its parent; the candidate here is not offered for
# publication while the request is open (harness.github.record.approval_of()).
# Inputs: req = {"candidate_id", "candidate_commit", "candidate_tree", "feedback" (text,
#   not blank, up to MAX_FEEDBACK characters), "request_id", "seen_seq" (optional),
#   "source" (optional: where the words came from, as request_changes_from_github() writes
#   it; recorded with the request)};
#   lineage is the revision's progress as the run page reads it (UIState.revision_view):
#   a change request whose revision ended without a candidate (failed, stopped) is closed,
#   so a new one is accepted; one waiting for a budget is still open.
# Returns: {"ok": True, "repeated", "record", "approval"}; repeated True (nothing new
#   recorded) for a request_id already recorded for the same decision.
# Errors: Raises PublishRefused: "input", "busy" (a publication runs or another decision
#   is being recorded), "rejected", "already_requested" (changes are already requested),
#   "merged" (the pull request is merged: nothing can be revised into it),
#   "stale_view", "candidate_changed", and gated_candidate()'s refusals. Nothing is
#   recorded when refused.
# Side effects: Appends "changes_requested", which ends every authorization not yet
#   started (listed in its "invalidated").
def request_changes(run_dir: Path, req: dict, *, where: Locations,
                    now: float | None = None, lineage: dict | None = None) -> dict:
    run_id = Path(run_dir).name
    rid = _request_id(req)
    text = req.get("feedback")
    if not isinstance(text, str) or "\0" in text or not text.strip():
        raise _refuse("describe what you want changed before this candidate can be approved",
                      "input", "write the changes you want, then submit them")
    if len(text) > MAX_FEEDBACK:
        raise _refuse(f"the feedback is longer than {MAX_FEEDBACK} characters", "input",
                      "shorten it")
    source = _source_of(req)
    with _Deciding(run_id):
        records = read_publication(run_id)
        prior = _repeated(records, rid, "changes_requested", {**req, "feedback": text},
                          "feedback")
        if prior is not None:
            return {"ok": True, "repeated": True, "record": prior,
                    "approval": approval_state(records, lineage=lineage)}
        _refuse_while_publishing(run_id, records, "the change request")
        ap = approval_state(records, lineage=lineage)
        if ap["state"] == "rejected":
            raise _refuse("this candidate was rejected; nothing more is done with it",
                          "rejected", "start a new task for further work")
        if ap["state"] == "changes_requested":
            raise _refuse(f"changes are already requested for this candidate: {ap['words']}",
                          "already_requested", "follow the revision; request further changes "
                                               "on the revised candidate")
        if not ap["can"]["request_changes"]:
            raise _refuse(f"the pull request is merged ({ap['git_state']}); a revision cannot "
                          "go into it", "merged", "start a new task for further changes")
        _refuse_stale(req, records)
        cand = _named_candidate(Path(run_dir), req, where)
        parent = revision_parent(Path(run_dir))
        rec = {"event": "changes_requested", "request_id": rid,
               "candidate_id": cand["candidate_id"], "candidate_commit": cand["commit"],
               "candidate_tree": cand["tree"], "feedback": text.strip(),
               "revision": int((parent or {}).get("revision") or 1) + 1,
               "invalidated": _open_authorizations(records), **_remote_facts(records),
               **({"source": source} if source else {})}
        _append(run_id, rec)
        records = read_publication(run_id)
    return {"ok": True, "repeated": False,
            "record": next(r for r in reversed(records) if r.get("request_id") == rid),
            "approval": approval_state(records, lineage=lineage)}


# Returns: Where a change request's words came from, as recorded with it: req["source"]
#   when it is {"kind": "github", "pr_number", "head_sha", "items": [...]} as
#   request_changes_from_github() writes it; None when the person wrote the words.
# Errors: Raises PublishRefused ("input") for a source of another shape.
def _source_of(req: dict) -> dict | None:
    src = req.get("source")
    if src is None:
        return None
    if not (isinstance(src, dict) and src.get("kind") == "github"
            and isinstance(src.get("items"), list) and len(src["items"]) <= feedback.MAX_CHOSEN
            and all(isinstance(i, dict) and isinstance(i.get("id"), str) for i in src["items"])):
        raise _refuse("the request's source is not one Haskap writes", "input",
                      "reload the run and decide again")
    return {"kind": "github", "pr_number": src.get("pr_number"),
            "head_sha": str(src.get("head_sha") or ""),
            "items": [feedback.summary_of({"id": i["id"], "kind": str(i.get("kind") or ""),
                                           **{k: i[k] for k in ("name", "conclusion", "path",
                                                                "line", "url", "author")
                                              if k in i}}) for i in src["items"]]}


# Records a change request whose words are the feedback GitHub holds on the run's open pull
# request, chosen on the Approve tab by item id (harness.github.feedback). The words are
# written here from GitHub as it reads now, never taken from the page: the pull request,
# its checks and its review threads are read again, each chosen item must still be there,
# and the quoted items become the feedback of an ordinary request_changes() with its source
# recorded. The revision then runs as any revision does; nothing is sent to GitHub.
# Inputs: req = {"items": [ids], "note" (the person's own words, optional), "candidate_id",
#   "candidate_commit", "candidate_tree", "request_id", "seen_seq" (optional)}; client for
#   the read; lineage as request_changes().
# Returns: request_changes()'s answer, with "feedback" (the words recorded); a repeated
#   request_id answers its first record again without reading GitHub.
# Errors: Raises PublishRefused: "input" (no items, too many, or a note too long),
#   "no_pull_request" (this run opened none), "feedback_changed" (a chosen item GitHub no
#   longer shows: a check that passed again, a thread resolved, or an unknown id; nothing is
#   recorded), and request_changes()'s refusals; GitHubError when GitHub cannot be read.
def request_changes_from_github(run_dir: Path, req: dict, *, client: GitHubClient,
                                where: Locations, now: float | None = None,
                                lineage: dict | None = None) -> dict:
    run_id = Path(run_dir).name
    rid = _request_id(req)
    records = read_publication(run_id)
    prior = next((r for r in records if r.get("request_id") == rid
                  and r.get("event") == "changes_requested"), None)
    if prior is not None:
        return {"ok": True, "repeated": True, "record": prior,
                "approval": approval_state(records, lineage=lineage),
                "feedback": str(prior.get("feedback") or "")}
    ids = req.get("items")
    if not (isinstance(ids, list) and ids and all(isinstance(i, str) and i for i in ids)):
        raise _refuse("choose at least one item of the feedback on GitHub", "input",
                      "tick a failed check or a review comment, then submit")
    if len(ids) > feedback.MAX_CHOSEN:
        raise _refuse(f"more than {feedback.MAX_CHOSEN} items were chosen", "input",
                      "choose fewer items")
    note = req.get("note") if req.get("note") is not None else ""
    if not isinstance(note, str) or "\0" in note or len(note) > feedback.NOTE_CAP:
        raise _refuse(f"your own words must be text of at most {feedback.NOTE_CAP} characters",
                      "input", "shorten them")
    pr_rec = recorded_pr(records)
    if pr_rec is None or not pr_rec.get("repo"):
        raise _refuse("this run opened no pull request to read feedback from",
                      "no_pull_request", "request changes in your own words instead")
    full, number = str(pr_rec["repo"]), int(pr_rec["number"])
    read = read_pr(client, full, number)
    fb = feedback.read(client, full, read["raw"], read["raw_checks"], read["raw_statuses"])
    chosen, missing = feedback.select(fb, ids)
    if missing:
        names = ", ".join(m.split(":", 1)[-1][:60] for m in missing[:5])
        why = (" The review comments could not be read: " + str(fb["error"].get("error") or "")
               if fb.get("error") and any(m.startswith("thread:") for m in missing) else "")
        raise _refuse(f"GitHub no longer shows {len(missing)} of the chosen items ({names})."
                      + why, "feedback_changed",
                      "read the feedback on GitHub again and choose from what it shows now")
    text = feedback.words(fb["pr_number"], fb["head_sha"], chosen, note=note,
                          cap=MAX_FEEDBACK)
    source = {"kind": "github", "pr_number": fb["pr_number"], "head_sha": fb["head_sha"],
              "items": [feedback.summary_of(i) for i in chosen]}
    body = {k: v for k, v in req.items() if k not in ("items", "note", "feedback", "source")}
    out = request_changes(run_dir, {**body, "feedback": text, "source": source}, where=where,
                          now=now, lineage=lineage)
    return {**out, "feedback": text}


# Records the person's approval of the candidate of a run whose project has no GitHub origin
# (a local checkout): there is nowhere to publish, so approving publishes nothing and makes no
# commit; the approved candidate stays as Haskap's candidate branch and commit, with its patch
# to download and apply to the project (GET /api/run/<id>/patch). Held to what publishing is
# held to before anything is recorded: the gate, the post-run integrity validation and the
# current rules (candidate_of()), no failed criterion, every criterion not independently
# verified accepted by name (accept_incomplete), and the candidate the page showed.
# Inputs: req = {"candidate_id", "candidate_commit", "candidate_tree", "accept_incomplete"
#   (ids, optional), "request_id", "seen_seq" (optional)}; lineage as request_changes().
# Returns: {"ok": True, "repeated", "record", "approval"}; repeated True for a request_id
#   already recorded for this approval.
# Errors: Raises PublishRefused: "has_destination" (the project has a GitHub origin: approve
#   a publishing action instead), "busy", "rejected", "already_requested", "already_approved",
#   "stale_view", "candidate_changed", "criterion_failed", "incomplete_not_accepted", and
#   candidate_of()'s refusals. Nothing is recorded when refused.
# Side effects: Appends {"event": "approved_locally", ...}.
def approve_local(run_dir: Path, req: dict, *, where: Locations, git_base: str = GITHUB_WEB,
                  lineage: dict | None = None) -> dict:
    run_id = Path(run_dir).name
    rid = _request_id(req)
    accept = _criteria_ids(req.get("accept_incomplete"))
    with _Deciding(run_id):
        records = read_publication(run_id)
        prior = next((r for r in records if r.get("request_id") == rid
                      and r.get("event") in ("changes_requested", "rejected", "declined",
                                             "approved_locally")), None)
        if prior is not None:
            if prior.get("event") != "approved_locally" or (
                    prior.get("candidate_commit"), prior.get("candidate_tree")) != (
                    req.get("candidate_commit"), req.get("candidate_tree")):
                raise _refuse("this request id was already used for another decision", "input",
                              "reload the run and decide again")
            return {"ok": True, "repeated": True, "record": prior,
                    "approval": approval_state(records, lineage=lineage)}
        _refuse_while_publishing(run_id, records, "the approval")
        ap = approval_state(records, lineage=lineage)
        if ap["state"] == "approved_locally":
            raise _refuse("this candidate is already approved", "already_approved",
                          "read the run's state")
        if ap["state"] == "rejected":
            raise _refuse("this candidate was rejected; nothing more is done with it",
                          "rejected", "start a new task for further work")
        if not ap["can"]["approve"]:
            raise _refuse(f"this candidate cannot be approved now: {ap['words']}",
                          ap["state"], "read the run's state")
        _refuse_stale(req, records)
        cand = _named_candidate(Path(run_dir), req, where)
        c = candidate_of(Path(run_dir), where)
        if repo_of(c.origin_path, base=git_base):
            raise _refuse("this run's repository has a GitHub origin; approve a publishing "
                          "action instead", "has_destination", "reload the run")
        refuse_failed_criteria(c)
        refuse_unaccepted_incomplete(c, accept)
        rec = {"event": "approved_locally", "request_id": rid,
               "candidate_id": cand["candidate_id"], "candidate_commit": cand["commit"],
               "candidate_tree": cand["tree"], "branch": c.branch,
               "accept_incomplete": accept, "invalidated": _open_authorizations(records)}
        _append(run_id, rec)
        records = read_publication(run_id)
    return {"ok": True, "repeated": False,
            "record": next(r for r in reversed(records) if r.get("request_id") == rid),
            "approval": approval_state(records, lineage=lineage)}


# Records the revision run that answers the run's open change request (the last
# "changes_requested", nothing authorized after it).
# Returns: {"ok": True, "repeated", "record"}; repeated True when that run is already
#   recorded.
# Errors: Raises PublishRefused: "input" for a revision_run_id that is not a run id (or is
#   this run), "no_change_request" when no change request is open, "already_revised" when
#   another revision run is recorded for it, "busy".
# Side effects: Appends {"event": "revision_started", "revision_run_id", "revision",
#   "request_id"}.
def note_revision(run_id: str, *, revision_run_id: str) -> dict:
    from harness.github.record import RUN_ID

    if not RUN_ID.fullmatch(str(revision_run_id or "")) or revision_run_id == run_id:
        raise _refuse("revision_run_id must be the id of another run", "input", "")
    with _Deciding(run_id):
        records = read_publication(run_id)
        at = next((i for i in range(len(records) - 1, -1, -1)
                   if records[i].get("event") == "changes_requested"), None)
        if at is None or any(r.get("event") == "authorized" for r in records[at + 1:]):
            raise _refuse("no change request of this run is open", "no_change_request",
                          "request changes first")
        started = next((r for r in records[at + 1:] if r.get("event") == "revision_started"),
                       None)
        if started is not None:
            if started.get("revision_run_id") != revision_run_id:
                raise _refuse(f"run {started.get('revision_run_id')} already revises this "
                              "candidate", "already_revised", "follow that run")
            return {"ok": True, "repeated": True, "record": started}
        cr = records[at]
        _append(run_id, {"event": "revision_started", "revision_run_id": revision_run_id,
                         "revision": cr.get("revision"), "request_id": cr.get("request_id")})
        records = read_publication(run_id)
    return {"ok": True, "repeated": False, "record": records[-1]}


# Returns: The run this run revises, from its own audit record or that of a run it
#   continues (a resume of a revision run; harness.record.lineage.dirs(), nearest first):
#   {"parent_run_id", "revision" (this run's own revision number, the original candidate
#   being revision 1), "run_id" (the run whose record says it)} from a "revision_started"
#   record (harness.record.events.RevisionStarted), a {"event": "revision_of",
#   "parent_run_id", "revision"} record or run_start's "revision_of" ({"run_id",
#   "revision"}); None for a run that revises none (or whose record cannot be read).
def revision_parent(run_dir: Path) -> dict | None:
    from harness.github.record import RUN_ID
    from harness.record import lineage
    from harness.record.jsonl import read

    try:
        places = lineage.dirs(Path(run_dir))
    except (OSError, ValueError):
        places = [Path(run_dir)]
    for d in places or [Path(run_dir)]:
        try:
            rows = read(Path(d) / "audit.jsonl", cap=64 << 20).records
        except (OSError, ValueError):
            continue
        for r in rows:
            ev, of = r.get("event"), r.get("revision_of")
            if ev == "run_start" and isinstance(of, dict):
                pid, n = of.get("run_id"), of.get("revision")
            elif ev in ("revision_started", "revision_of"):
                pid, n = r.get("parent_run_id"), r.get("revision")
            else:
                continue
            if isinstance(pid, str) and RUN_ID.fullmatch(pid) and pid != Path(d).name:
                return {"parent_run_id": pid, "run_id": Path(d).name,
                        "revision": n if isinstance(n, int) and not isinstance(n, bool) else 0}
    return None


# Returns: Where a revised candidate of this run is published when an earlier run of its
#   lineage put the original on GitHub and this run has pushed nothing itself: walking
#   revision parents (revision_parent(); each found as harness.record.lineage.find() finds
#   a run) to the nearest that pushed, each parent's record naming the child (or a run
#   the child continues) as its revision run ("revision_started"):
#   {"run_id", "repo", "branch", "expected_remote_head" (that run's last pushed commit),
#   "base", "pr_number" (its pull request on that branch, or None), "git_state", "direct",
#   "open" (False once the pull request is merged or closed)}. None otherwise.
def follow_up_of(run_dir: Path) -> dict | None:
    from harness.github.record import git_state_of
    from harness.record import lineage

    run_dir = Path(run_dir)
    if any(r.get("event") == "pushed" for r in read_publication(run_dir.name)):
        return None
    here, seen = run_dir, {run_dir.name}
    for _ in range(64):
        parent = revision_parent(here)
        if parent is None or parent["parent_run_id"] in seen:
            return None
        pid = parent["parent_run_id"]
        seen.add(pid)
        try:
            names = {d.name for d in lineage.dirs(here)} | {here.name}
        except (OSError, ValueError):
            names = {here.name}
        try:
            records = read_publication(pid)
        except (OSError, ValueError):
            return None
        if not any(r.get("event") == "revision_started" and r.get("revision_run_id") in names
                   for r in records):
            return None
        pushed = next((r for r in reversed(records) if r.get("event") == "pushed"), None)
        if pushed is not None:
            pr = recorded_pr(records)
            pr = pr if pr and pr.get("branch") == pushed.get("branch") else None
            gs = git_state_of(records)
            return {"run_id": pid, "repo": pushed.get("repo"), "branch": pushed.get("branch"),
                    "expected_remote_head": pushed.get("tip"), "base": pushed.get("base"),
                    "pr_number": (pr or {}).get("number"), "git_state": gs,
                    "direct": bool(pushed.get("direct")),
                    "open": gs not in ("merged", "closed_without_merge")}
        try:
            found = lineage.find(pid, here.parent)
        except (OSError, ValueError):
            found = None
        here = found or here.parent / pid
    return None


# --------------------------------------------------------------------------
# Carrying out
# --------------------------------------------------------------------------

# Carries out authorization auth_id under the run's publish lock, from where its
# journal says it stands: a finished one is not run again.
# Inputs: client is needed for every operation, prepare_commit too (the connected account
#   is read before any commit is made); token may be None for prepare_commit (local only).
# Returns: status() of the run afterwards.
# Errors: Raises PublishRefused ("busy") when another publish holds the lock,
#   ("not_authorized") for an unknown or altered authorization or one whose
#   sentence does not say what its fields authorize, ("declined", "superseded"
#   or "expired") for one no longer valid (refuse_invalid()), ("rejected",
#   "changes_requested") for one a decision rules out wherever it was recorded
#   (decided_against()), ("already_refused") for one whose push GitHub refused
#   (refuse_refused_again()), recording nothing for these; ("auth") without a client for an operation that needs
#   GitHub; otherwise
#   PublishRefused (among them "first_base_needed": the repository is still empty and the
#   authorization does not approve its first base commit) and GitHubError, each recorded as
#   "failed" with its auth_id and step first.
# Side effects: Git in the commit store, network (GitHub API and git push) and
#   publication record writes.
def execute(run_dir: Path, auth_id: str, *, where: Locations, token: str | None,
            client: GitHubClient | None, git_base: str = GITHUB_WEB) -> dict:
    run_id = Path(run_dir).name
    # (A reader asking lock_held() takes the lock shared for an instant: wait it out.)
    with hold_lock(run_id, wait=5.0) as taken:
        if not taken:
            raise _refuse("this run is already being published", "busy", "wait for it to finish")
        # Whether it may still be carried out is read under the decision lock: a change
        # request, a rejection or a decline recorded before this point ends it (refused
        # here); one asked for after it sees the publish lock held and is refused as busy.
        with _Deciding(run_id):
            records = read_publication(run_id)
            auth = find_authorization(records, auth_id)
            if auth is None:
                raise _refuse(f"no authorization {auth_id} was recorded for this run",
                              "not_authorized", "approve the operation first")
            if _digest({k: v for k, v in auth.items()
                        if k not in ("auth_sha256", "ts", "event")}) != auth.get("auth_sha256"):
                raise _refuse("the recorded authorization was changed after it was made",
                              "not_authorized", "approve the operation again")
            if auth.get("sentence") != describe(auth):
                # The sentence the person approved must say what the fields authorize.
                raise _refuse("the recorded authorization's sentence does not say what it "
                              "authorizes", "not_authorized", "approve the operation again")
            j = _Journal(run_id, auth_id)
            if outcome_of(records, auth) == "done":
                return status(run_id)
            refuse_invalid(records, auth)
            kind, why = decided_against(Path(run_dir), records)
            if kind:
                raise _refuse(f"authorization {auth_id} can no longer be carried out: {why}",
                              kind, "nothing was sent; approve the revised candidate in its own "
                                    "run" if kind == "changes_requested" else "nothing was sent")
            refuse_refused_again(records, auth)
        try:
            if client is None:
                raise _refuse("not connected to GitHub", "auth", "connect GitHub, then retry")
            if auth["operation"] == "merge_pr":
                _merge(j, Path(run_dir), auth, client, token, where)
            elif auth["operation"] == "mark_ready":
                _mark_ready(j, Path(run_dir), auth, client, where)
            else:
                _publish(j, Path(run_dir), auth, where=where, token=token, client=client,
                         git_base=git_base)
        except GitHubError as exc:
            j.event("failed", step=j.step, kind=exc.kind, error=redact(str(exc), token),
                    recovery=exc.recovery, operation=auth["operation"],
                    pushed_nothing=not any(r.get("event") == "pushed" and r.get("auth_id")
                                           == auth_id for r in read_publication(run_id)))
            raise
        except Exception as exc:
            j.event("failed", step=j.step, kind="internal", operation=auth["operation"],
                    error=redact(f"{type(exc).__name__}: {exc}", token),
                    recovery="retry; if it fails the same way, the error above is the report "
                             "to make", pushed_nothing=False)
            raise
        return status(run_id)


# Verifies the connected account against the authorization's identity
# (git_identity.require(): before anything is made or pushed) and the candidate against
# auth, and prepares the final commit; then, for the publishing operations, pushes it and
# opens the pull request.
def _publish(j: _Journal, run_dir: Path, auth: dict, *, where: Locations, token: str | None,
             client: GitHubClient, git_base: str) -> None:
    viewer = client.viewer()
    git_identity.require(auth.get("identity"), viewer)
    c = candidate_of(run_dir, where)
    full = repo_of(c.origin_path, base=git_base)
    if full != auth["repo"]:
        raise _refuse(f"the run now points at {full}, and the authorization named "
                      f"{auth['repo']}", "destination", "approve again")
    if c.candidate_id != auth["candidate_id"] or c.base_sha != auth["run_base_sha"]:
        raise _refuse("the run's candidate is not the one you approved", "candidate_changed",
                      "review the candidate as it is now, and approve again")
    refuse_unaccepted_incomplete(c, auth["accept_incomplete"])
    try:
        with _room(c) as (room, tip):
            d = _diff_in(room, c, tip)
            if d["tip"] != auth["candidate_commit"] or d["tree"] != auth["candidate_tree"]:
                raise _refuse(
                    f"the candidate changed after you approved it: it is now {d['tip'][:12]} "
                    f"(tree {d['tree'][:12]}), and you approved {auth['candidate_commit'][:12]} "
                    f"(tree {auth['candidate_tree'][:12]})", "candidate_changed",
                    "nothing was published; review the candidate again before approving it")
            if d.get("mismatch") or not d["matches_run"]:
                raise _refuse("the working copy no longer holds the candidate the checks examined",
                              "tree_mismatch", "run the task again rather than publishing it")
            final = _prepare(j, auth, room)
    except (MissingCandidate, PublishRefused) as exc:
        if isinstance(exc, PublishRefused) and exc.kind != "missing_copy":
            raise
        stored = stored_commit(j.run_id, auth["final_commit"])
        if auth["operation"] == "prepare_commit" or stored.get("tree") != auth["candidate_tree"]:
            raise _refuse(f"the candidate branch {c.branch} is no longer in the working copy",
                          "missing_branch", "it was pruned; run the task again") from None
        final = auth["final_commit"]  # prepared before the copy went: the store holds it
    if auth["operation"] == "prepare_commit":
        return
    if auth["operation"] == "push_revision":
        _push_revision(j, run_dir, c, auth, final, token=token, client=client, git_base=git_base,
                       viewer=viewer)
        return
    _push_and_open(j, run_dir, c, auth, final, token=token, client=client, git_base=git_base,
                   viewer=viewer)


# Makes the final commit in the commit store, or finds it there: commit-tree of
# the candidate's tree with the authorized parent, message, identity and time.
# The author and committer are given to that one git command in its environment
# (git_identity.commit_env()); no git config is written. The commit object is read back and
# its author and committer checked against the approved identity. A parent that is an empty
# repository's first commit by that identity (check_request) is made here when the store
# lacks it (repo_copy.empty_base_commit) and checked the same way.
# Returns: The final commit id (auth's).
# Errors: Raises PublishRefused: "approval_mismatch" when git makes another id
#   than the authorization predicted or the commit names another author or
#   committer, "tree_mismatch" when its tree is not the candidate's, "internal"
#   when git fails.
def _prepare(j: _Journal, auth: dict, room: Path) -> str:
    final = auth["final_commit"]
    store = commit_store(j.run_id)
    have = stored_commit(j.run_id, final)
    if not have:
        j.start("prepare")
        parent = auth["final_parent"]
        if auth.get("follow_up_run") and not _rev(store, f"{parent}^{{commit}}"):
            # A revision's commit goes on the head the lineage's earlier run published, which
            # that run's own commit store holds.
            theirs = record_dir(str(auth["follow_up_run"])) / STORE
            got = host_git.run(store, "fetch", "--quiet", "--no-tags", "--no-write-fetch-head",
                               "--end-of-options", str(theirs),
                               f"refs/haskap/final/{parent}:refs/haskap/published/{parent}")
            if got.returncode and not _rev(store, f"{parent}^{{commit}}"):
                raise _refuse(f"the published commit {parent[:12]} is not in the commit store of "
                              f"run {auth['follow_up_run']}: {got.stderr.strip()[:200]}",
                              "internal", "retry")
        keep = f"refs/haskap/candidates/{auth['candidate_commit']}"
        fetch = host_git.run(store, "fetch", "--quiet", "--no-tags", "--no-write-fetch-head",
                             "--end-of-options", str(room), f"refs/candidate/tip:{keep}")
        if fetch.returncode and not _rev(store, f"{auth['candidate_commit']}^{{commit}}"):
            raise _refuse(f"could not copy the candidate into the commit store: "
                          f"{fetch.stderr.strip()[:200]}", "internal", "retry")
        if (auth.get("empty_base") and not auth.get("follow_up_run")
                and not _rev(store, f"{parent}^{{commit}}")):
            # The empty repository's first commit by the approved identity.
            made = empty_base_commit(store, identity=auth["identity"])
            if made != parent:
                raise _refuse(f"git made the first commit {made[:12]}, not the {parent[:12]} "
                              "you approved", "approval_mismatch", "approve the commit again")
            git_identity.refuse_other_initial(git_identity.commit_facts(store, made),
                                              auth["identity"])
            host_git.run(store, "update-ref", f"refs/haskap/base/{made}", made)
        made = host_git.run(store, "-c", "commit.gpgSign=false", "commit-tree",
                            auth["candidate_tree"], "-p", auth["final_parent"],
                            "-m", commit_message_of(auth["commit_message"]).rstrip("\n"),
                            extra_env=git_identity.commit_env(
                                auth["identity"], f"@{int(auth['commit_epoch'])} +0000"))
        sha = made.stdout.strip()
        if made.returncode or not _SHA.fullmatch(sha):
            raise _refuse(f"could not make the commit: {made.stderr.strip()[:200]}", "internal",
                          "retry")
        if sha != final:
            raise _refuse(f"git made commit {sha[:12]}, not the {final[:12]} you approved",
                          "approval_mismatch", "approve the commit again")
        host_git.run(store, "update-ref", f"refs/haskap/final/{sha}", sha)
        have = stored_commit(j.run_id, final)
    local = ""
    if auth.get("head_branch") and not branches.problem(auth["head_branch"]):
        # Also as the local branch it is to be published as, in Haskap's own store.
        local = f"refs/heads/{auth['head_branch']}"
        host_git.run(store, "update-ref", local, final)
    # The identity that matters: the final commit's tree is the reviewed tree.
    if have.get("tree") != auth["candidate_tree"]:
        raise _refuse(f"commit {final[:12]} holds tree {str(have.get('tree'))[:12]}, not the "
                      f"reviewed tree {auth['candidate_tree'][:12]}", "tree_mismatch",
                      "nothing was published; approve the commit again")
    if have.get("parents") != [auth["final_parent"]]:
        raise _refuse(f"commit {final[:12]} is not on the run's base", "approval_mismatch",
                      "approve the commit again")
    if have.get("message") != commit_message_of(auth["commit_message"]):
        raise _refuse(f"commit {final[:12]} does not hold the approved message",
                      "approval_mismatch", "approve the commit again")
    git_identity.refuse_other_author(have, auth["identity"])
    if not _prepared(read_publication(j.run_id), final):
        j.event("commit_prepared", final_commit=final, candidate_commit=auth["candidate_commit"],
                tree=have["tree"], parent=auth["final_parent"],
                message=have["message"], identity=auth["identity"],
                author=have["author"], committer=have["committer"],
                commit_epoch=auth["commit_epoch"], store=str(commit_store(j.run_id)),
                local_ref=f"refs/haskap/final/{final}", local_branch=local.removeprefix(
                    "refs/heads/"))
        j.done("prepare", final_commit=final)
    return final


# Returns: The PublishRefused classifying a failed push of ref: "branch_diverged" for a
#   non-fast-forward, "protected" for a branch rule (GitHub's GH006/GH013, a
#   ref the server will not update), "permission" for an authentication
#   refusal, "network" when the remote cannot be reached, else "push_rejected".
#   Each quotes the line of git's output that gives the reason (push_reason()).
# Inputs: default says ref is the default branch (a direct commit), whose way
#   forward is a feature branch and a pull request; a refused feature branch's
#   is another branch or action (REFUSED_NEXT).
def _push_failed(out, ref: str, token: str | None, *, default: bool = False) -> PublishRefused:
    text = redact((out.stderr or "") + "\n" + (out.stdout or ""), token)
    low = text.lower()
    why = push_reason(text)[:200]
    if "non-fast-forward" in low or "fetch first" in low or "stale info" in low:
        return _refuse(f"the branch {ref} on GitHub has commits the approved commit does not "
                       "contain; nothing was overwritten", "branch_diverged",
                       "publish to a feature branch and open a pull request" if default
                       else REFUSED_NEXT["branch_diverged"])
    if any(x in low for x in ("gh006", "gh013", "protected branch", "hidden ref",
                              "rule violation")):
        return _refuse(f"GitHub's branch rules refused the push to {ref}: {why}",
                       "protected", "publish to a feature branch and open a pull request"
                       if default else "nothing was pushed; " + REFUSED_NEXT["protected"])
    if any(x in low for x in ("authentication failed", "permission to", "403", "denied to")):
        return _refuse(f"GitHub refused the push to {ref}: {why}", "permission",
                       "use a token with Contents write access to this repository")
    if any(x in low for x in ("could not resolve", "unable to access", "timed out",
                              "connection", "does not appear to be a git repository",
                              "could not read from remote")):
        return _refuse(f"could not reach GitHub to push {ref}: {why}", "network",
                       "check the network connection and retry; nothing is pushed twice")
    return _refuse(f"GitHub refused the push to {ref}: {why}", "push_rejected",
                   "nothing was pushed or overwritten; " + (
                       "publish to a feature branch and open a pull request" if default
                       else REFUSED_NEXT["push_rejected"]))


# Returns: The line of a failed push's output (text: git's stderr and stdout) that says
#   why it was refused: the remote's own error (GitHub's "GH006: Protected branch update
#   failed ...", a hook's "error: ..."), else the refused ref's reason ("[remote rejected]
#   (...)", with the remote's first message when there is one), else git's own error,
#   else the last line that is not git's closing "Done".
def push_reason(text: str) -> str:
    lines = [x.strip() for x in str(text or "").splitlines() if x.strip()]
    remote = [x[len("remote:"):].strip() for x in lines if x.lower().startswith("remote:")]
    remote = [x for x in remote if x]
    said = next((x for x in remote if re.search(r"\bGH0\d\d\b|\berror\b", x,
                                                 re.IGNORECASE)), "")
    if said:
        return re.sub(r"^(error:\s*)+", "", said, flags=re.IGNORECASE)
    rejected = next((x[x.index("["):] for x in lines if "[remote rejected]" in x
                     or "[rejected]" in x), "")
    if rejected:
        return rejected + (f": {remote[0]}" if remote else "")
    err = next((x for x in lines if x.lower().startswith(("error:", "fatal:"))
                and "failed to push some refs" not in x.lower()), "")
    return err or next((x for x in reversed(lines) if x != "Done"), "")


# Pushes commit sha from the commit store to refs/heads/ref: a plain push (no
# force flag, no "+"), hooks off, the token only in git's environment.
# Errors: _push_failed()'s PublishRefused; the client's disconnected error.
def _push(run_id: str, client: GitHubClient, full: str, git_base: str, token: str | None,
          sha: str, ref: str, *, default: bool = False) -> None:
    client.check_connection()
    out = host_git.run(commit_store(run_id), "push", "--porcelain", "--no-verify",
                       git_url(full, base=git_base), f"{sha}:refs/heads/{ref}",
                       extra_env=git_auth_env(token) if token else None)
    if out.returncode:
        raise _push_failed(out, ref, token, default=default)


# The network part of push_branch, open_pr and direct_commit: checks the
# repository, base, freshness and (for a direct commit) protection; records the
# approval; creates the default branch of an empty repository at the empty
# base; pushes the final commit unless the branch already holds it; and, for
# open_pr, adopts this head's open pull request or opens one.
# Errors: PublishRefused and GitHubError, with j.step naming the step.
# Inputs: viewer is the connected account _publish() checked against auth's identity.
def _push_and_open(j: _Journal, run_dir: Path, c: Candidate, auth: dict, final: str, *,
                   token: str | None, client: GitHubClient, git_base: str, viewer) -> None:
    full, base, op = auth["repo"], auth["base"], auth["operation"]
    # The commit the final commit goes on: the run's base, or an empty repository's first
    # commit by the approved identity (check_request).
    parent = auth["final_parent"]
    j.start("check_repository")
    repo = client.repo(full)
    if not repo.can_push:
        raise _refuse(f"@{viewer.login} cannot push to {full}", "permission",
                      "use a token with write access to this repository")
    if op == "direct_commit" and base != repo.default_branch:
        raise _refuse(f"a direct commit goes only to the default branch, {repo.default_branch}",
                      "approval_mismatch", "approve again with the default branch")
    if op != "direct_commit" and auth["head_branch"] == repo.default_branch:
        # Publishing to the default branch is a direct commit: its own, advanced choice.
        raise _refuse(f"the branch {repo.default_branch} is the default branch, not a feature "
                      "branch",
                      "branch_ineligible", "choose a feature branch, or authorize a direct "
                                           "commit to the default branch")
    empty = bool(auth.get("empty_base"))
    if base != repo.default_branch and not empty and client.branch_sha(full, base) is None:
        raise _refuse(f"the repository {full} has no branch {base}", "base_missing",
                      "choose an existing base")
    relation = "contained" if empty else client.base_is_on(full, base, c.base_sha)
    if relation == "missing":
        raise _refuse(f"the run's base commit {c.base_sha[:12]} is not on GitHub", "base_missing",
                      "select the repository again so the clone matches GitHub, and run the "
                      "task again")
    if relation == "not_contained":
        raise _refuse(f"the run's base commit is not on {base}", "base_elsewhere",
                      f"the pull request would carry commits nobody reviewed; run the task "
                      f"again from {base}")
    fresh = freshness(SimpleNamespace(base_sha=parent), client, full, base, empty_base=empty)
    if op == "direct_commit" and not fresh["fresh"]:
        raise _refuse(f"the branch {base} moved past the run's base ({c.base_sha[:12]} -> "
                      f"{fresh['head_sha'][:12]}); a direct commit would not be a fast-forward",
                      "branch_diverged", "publish to a feature branch and open a pull request")
    if not fresh["fresh"] and auth["accept_stale_base"] != fresh["head_sha"]:
        # A decision about one head does not cover a later one.
        again = (f", and it moved again after you accepted {auth['accept_stale_base'][:12]}"
                 if auth["accept_stale_base"] else "")
        raise _refuse(f"the branch {base} has moved {fresh['ahead_by']} commit(s) past the base "
                      f"the checks ran on ({c.base_sha[:12]} -> {fresh['head_sha'][:12]}){again}",
                      "stale_base",
                      "decide again: publish against the new head untested in combination, "
                      "or run the task again on it")
    if op == "direct_commit":
        prot = client.protection(full, base)
        if prot["state"] == "protected":
            raise _refuse(f"the branch {base} is protected on GitHub ({prot['reason']}); Haskap "
                          "does not push past branch rules", "protected",
                          "publish to a feature branch and open a pull request instead")
        if prot["state"] == "unknown" and not auth["acknowledge_unknown_protection"]:
            raise _refuse(f"whether {base} is protected is unknown ({prot['reason']}); a direct "
                          "commit needs your acknowledgement of that", "protection_unknown",
                          "acknowledge it, or publish to a feature branch and open a pull "
                          "request instead")
    j.done("check_repository", default_branch=repo.default_branch, base_head=fresh["head_sha"])

    records = read_publication(j.run_id)
    if not any(r.get("event") == "approved" and r.get("auth_id") == j.auth_id for r in records):
        require_integrity(run_dir, c)
        # The legacy approval record, so every reader of "approved" sees it.
        j.event("approved", approver=viewer.login, tip=final, final_commit=final,
                candidate_commit=auth["candidate_commit"], tree=auth["candidate_tree"],
                candidate_id=c.candidate_id, evidence=c.evidence, diff_sha256=c.diff_sha256,
                repo=full, run_status=c.status, base_sha=c.base_sha, base=base,
                remote_head=fresh["head_sha"], base_fresh=fresh["fresh"],
                stale_accepted=not fresh["fresh"], commits_since_base=fresh["ahead_by"],
                incomplete_accepted=list(c.incomplete), operation=op)

    if fresh.get("empty_remote") and not auth.get("first_base_commit"):
        raise _refuse(
            f"{full} has no commits yet. Publishing first creates {base} holding Haskap's "
            "empty base commit (no files), then pushes the change on top of it",
            "first_base_needed", "approve the first base commit together with this operation")
    if fresh.get("empty_remote"):
        # The repository's first commit: the empty base by the approved identity, read back.
        git_identity.refuse_other_initial(git_identity.commit_facts(commit_store(j.run_id),
                                                                    parent), auth["identity"])
        j.start("create_base")
        if client.branch_sha(full, base) is not None:
            raise _refuse(f"the repository {full} was empty when checked, but {base} now has a "
                          "commit",
                          "remote_not_empty", "nothing was pushed; run the task again on the "
                                              "repository as it is now")
        require_integrity(run_dir, c)
        _push(j.run_id, client, full, git_base, token, parent, base, default=True)
        j.event("base_created", repo=full, branch=base, sha=parent)

    target = base if op == "direct_commit" else auth["head_branch"]
    j.start("push")
    remote = client.branch_sha(full, target)
    if remote != final:
        _may_push(j, client, auth, records, full, target, remote, parent, final)
        require_integrity(run_dir, c)
        _push(j.run_id, client, full, git_base, token, final, target,
              default=op == "direct_commit")
        if client.branch_sha(full, target) != final:
            # (Not a refusal: git said the push was taken. Resuming reads the branch again.)
            raise _refuse(f"GitHub does not show {final[:12]} on {target} after the push",
                          "api", "retry; nothing is pushed twice")
    j.event("pushed", repo=full, branch=target, tip=final, final_commit=final,
            candidate_commit=auth["candidate_commit"], tree=auth["candidate_tree"],
            base=base, reused=remote == final, direct=op == "direct_commit")
    _confirm_author(j, client, full, final, viewer)
    if op != "open_pr":
        return

    j.start("open_pr")
    head = auth["head_branch"]
    mine = [r for r in read_publication(j.run_id) if r.get("event") == "pr_opened"
            and r.get("branch") == head and r.get("repo") == full]
    pr = client.open_pull_for(full, head)
    adopted = pr is not None
    if pr is not None:
        why = pr_not_ours(pr, full=full, head=head, sha=final, base=base, recorded=mine)
        if why:
            raise _refuse(f"the repository {full} already has an open pull request from {head} "
                          f"(#{pr.get('number')}) that is not this one: {why}", "pr_mismatch",
                          f"close or retarget #{pr.get('number')} on GitHub if it is stale, "
                          "then retry")
    else:
        if mine:
            old = client.pull(full, int(mine[-1].get("number") or 0))
            if old.get("state") == "closed":
                raise _refuse(f"pull request #{old.get('number')} from {head} was closed"
                              + (" and merged" if old.get("merged") else " without merging"),
                              "pr_closed", "reopen it on GitHub, or publish to a new branch")
        require_integrity(run_dir, c)
        client.check_connection()
        try:
            pr = client.create_pull(full, head=head, base=base, title=auth["pr_title"],
                                    body=auth["pr_body"], draft=bool(auth["draft"]))
        except GitHubError as exc:
            if exc.kind in ("network", "rate_limit", "auth", "disconnected", "permission",
                            "draft_unsupported"):
                raise
            raise GitHubError(f"the branch is pushed, but GitHub did not open the pull "
                              f"request: {exc}", status=exc.status, kind="pr_create_failed",
                              recovery="retry: the push is reused and an open pull request "
                                       "on the branch is adopted, never duplicated") from None
        why = pr_not_ours(pr, full=full, head=head, sha=final, base=base, recorded=[])
        if why:
            raise _refuse(f"GitHub opened #{pr.get('number')}, but {why}", "pr_mismatch",
                          "read the pull request on GitHub before going on")
    if not adopted and (pr.get("title") != auth["pr_title"]
                        or (pr.get("body") or "") != auth["pr_body"]):
        raise _refuse(f"pull request #{pr.get('number')} does not hold the approved title "
                      "and description", "approval_mismatch",
                      "correct it on GitHub, or close it and approve again")
    j.event("pr_opened", repo=full, branch=head, base=base, url=pr.get("html_url"),
            number=pr.get("number"), draft=bool(pr.get("draft")), head_sha=final,
            title=pr.get("title"), reused=adopted, adopted=adopted)


# The network part of push_revision: the revised candidate's final commit (its parent the
# head an earlier run of the lineage published) pushed onto that branch as a fast-forward,
# only while the branch is still at that head; the open pull request on it shows the push.
# Nothing is force-pushed, no pull request is opened, closed or reopened, nothing merged.
# Records "pr_opened" (adopted, follow_up) for that pull request, so this run's mark_ready
# and merge_pr act on it, then "pushed" (follow_up), which finishes the operation.
# Errors: PublishRefused: "permission", "branch_ineligible" (the default branch),
#   "pr_closed" (merged or closed), "pr_mismatch" (another head branch), "head_moved" and
#   "branch_diverged" (the pull request or branch moved past the published head),
#   "approval_mismatch" (the branch is gone), "api"; _push()'s refusals; GitHubError.
# Inputs: viewer is the connected account _publish() checked against auth's identity.
def _push_revision(j: _Journal, run_dir: Path, c: Candidate, auth: dict, final: str, *,
                   token: str | None, client: GitHubClient, git_base: str, viewer) -> None:
    full, head, exp = auth["repo"], auth["head_branch"], auth["expected_remote_head"]
    n = int(auth.get("pr_number") or 0)
    j.start("check_repository")
    repo = client.repo(full)
    if not repo.can_push:
        raise _refuse(f"@{viewer.login} cannot push to {full}", "permission",
                      "use a token with write access to this repository")
    if head == repo.default_branch:
        raise _refuse(f"{head} is the default branch; a revision is not pushed there",
                      "branch_ineligible", "start a new task from the default branch")
    pr = None
    if n:
        pr = client.pull(full, n)
        pr_head = pr.get("head") or {}
        if pr.get("state") != "open" or pr.get("merged"):
            raise _refuse(f"pull request #{n} is {'merged' if pr.get('merged') else 'closed'}; "
                          "nothing was pushed", "pr_closed", "start a new task for further changes")
        if pr_head.get("ref") != head or (pr_head.get("repo") or {}).get("full_name") != full:
            raise _refuse(f"pull request #{n} is no longer from {head}", "pr_mismatch",
                          "read the pull request on GitHub")
        if pr_head.get("sha") not in (exp, final):
            raise _refuse(f"pull request #{n} moved to {str(pr_head.get('sha'))[:12]} since "
                          f"{exp[:12]} was published; nothing was pushed", "head_moved",
                          "read the pull request on GitHub; a revision is pushed only onto "
                          "the head Haskap published")
    j.done("check_repository", default_branch=repo.default_branch)
    records = read_publication(j.run_id)
    if not any(r.get("event") == "approved" and r.get("auth_id") == j.auth_id for r in records):
        require_integrity(run_dir, c)
        j.event("approved", approver=viewer.login, tip=final, final_commit=final,
                candidate_commit=auth["candidate_commit"], tree=auth["candidate_tree"],
                candidate_id=c.candidate_id, evidence=c.evidence, diff_sha256=c.diff_sha256,
                repo=full, run_status=c.status, base_sha=c.base_sha, base=auth["base"],
                incomplete_accepted=list(c.incomplete), operation="push_revision",
                follow_up_of=auth.get("follow_up_run"), parent=exp)
    j.start("push")
    remote = client.branch_sha(full, head)
    if remote != final:
        if remote is None:
            raise _refuse(f"the branch {head} is no longer on GitHub; nothing was pushed",
                          "approval_mismatch", "start a new task for further changes")
        if remote != exp:
            raise _refuse(f"the branch {head} moved since {exp[:12]} was published "
                          f"(now {remote[:12]}); nothing was overwritten", "branch_diverged",
                          REFUSED_NEXT["branch_diverged"])
        require_integrity(run_dir, c)
        _push(j.run_id, client, full, git_base, token, final, head)
        if client.branch_sha(full, head) != final:
            raise _refuse(f"GitHub does not show {final[:12]} on {head} after the push", "api",
                          "retry; nothing is pushed twice")
    if pr is not None and not any(r.get("event") == "pr_opened" and r.get("auth_id")
                                  == j.auth_id for r in read_publication(j.run_id)):
        now = client.pull(full, n)
        j.event("pr_opened", repo=full, branch=head,
                base=str((now.get("base") or {}).get("ref") or auth["base"]),
                url=now.get("html_url"), number=n, draft=bool(now.get("draft")), head_sha=final,
                title=now.get("title"), reused=True, adopted=True, follow_up=True)
    j.event("pushed", repo=full, branch=head, tip=final, final_commit=final,
            candidate_commit=auth["candidate_commit"], tree=auth["candidate_tree"],
            base=auth["base"], reused=remote == final, direct=False, follow_up=True, parent=exp,
            follow_up_of=auth.get("follow_up_run"), pr_number=n or None)
    _confirm_author(j, client, full, final, viewer)


# Records "author_confirmed" when GitHub links the author of the pushed commit final to
# the connected account viewer (client.commit_author_login()), once per commit. Records
# nothing when GitHub links no account or does not answer: the page then shows the
# commit's own metadata only, never a confirmation.
# Side effects: One GitHub API request; appends to the publication record.
def _confirm_author(j: _Journal, client: GitHubClient, full: str, final: str, viewer) -> None:
    if any(r.get("event") == "author_confirmed" and r.get("final_commit") == final
           for r in read_publication(j.run_id)):
        return
    try:
        login = client.commit_author_login(full, final)
    except GitHubError:
        return
    if login and login.lower() == str(getattr(viewer, "login", "") or "").lower():
        j.event("author_confirmed", repo=full, final_commit=final, login=login)


# Refuses pushing final to target unless the branch may take it: absent (a new
# branch), or, for an existing one, at the head the person saw and an ancestor
# of the run's base (so the push is a fast-forward). A branch holding anything
# else is never overwritten.
# Errors: Raises PublishRefused: "branch_taken" for a new branch name that
#   exists, "branch_diverged" for a branch this run published another commit to
#   or one that moved or diverged from the head the person saw,
#   "approval_mismatch" for an existing branch that is gone.
def _may_push(j: _Journal, client: GitHubClient, auth: dict, records: Sequence[dict], full: str,
              target: str, remote: str | None, base_sha: str, final: str) -> None:
    if auth["operation"] == "direct_commit":
        if remote not in (base_sha, None):
            raise _refuse(f"the branch {target} is at {str(remote)[:12]}, not the run's base",
                          "branch_diverged", "publish to a feature branch and open a pull "
                                             "request")
        return
    if remote is None:
        if auth["branch_mode"] == "existing":
            raise _refuse(f"the branch {target} you chose is no longer on GitHub",
                          "approval_mismatch", "choose the branch again")
        return
    ours = [r for r in records if r.get("event") == "pushed" and r.get("branch") == target
            and r.get("repo") == full]
    if auth["branch_mode"] == "new":
        if ours:
            raise _refuse(f"this run already published {str(ours[-1].get('tip'))[:12]} to "
                          f"{target}; the new commit {final[:12]} is not a fast-forward of it",
                          "branch_diverged", "publish to a new branch, or review the branch "
                                             "again")
        raise _refuse(f"the repository {full} already has a branch {target} holding other work; "
                      "it is not "
                      "overwritten", "branch_taken", "choose another branch name")
    if remote != auth["expected_remote_head"]:
        raise _refuse(f"the branch {target} moved since you reviewed it "
                      f"({auth['expected_remote_head'][:12]} -> {remote[:12]})", "branch_diverged",
                      REFUSED_NEXT["branch_diverged"])
    cmp = client.compare(full, remote, base_sha)
    if cmp["status"] not in ("ahead", "identical"):
        raise _refuse(f"the branch {target} has commits the approved commit does not contain "
                      f"({cmp['status']}); a push would overwrite them", "branch_diverged",
                      "rebase the change through a new run on that branch, or publish to a "
                      "new branch")


# Says why an open pull request is not the one this operation means: another
# repository or head, another head commit, another base, not open, or not the
# number this run recorded on the head.
# Returns: "" when it is this one, else the reason.
def pr_not_ours(pr: dict, *, full: str, head: str, sha: str, base: str,
                recorded: Sequence[dict]) -> str:
    h, b = pr.get("head") or {}, pr.get("base") or {}
    if not isinstance(h, dict) or not isinstance(b, dict):
        return "GitHub described it in a shape this cannot check"
    if (h.get("repo") or {}).get("full_name") != full or h.get("ref") != head:
        return f"its head is {(h.get('repo') or {}).get('full_name')}:{h.get('ref')}"
    if h.get("sha") != sha:
        return f"it is at {str(h.get('sha'))[:12]}, not the approved {sha[:12]}"
    if b.get("ref") != base or (b.get("repo") or {}).get("full_name") != full:
        return f"it targets {b.get('ref')}, not {base}"
    if pr.get("state") != "open":
        return f"it is {pr.get('state')}"
    if recorded and recorded[-1].get("number") != pr.get("number"):
        return f"this run opened #{recorded[-1].get('number')} on it, not this one"
    return ""


# --------------------------------------------------------------------------
# Merging and pull request status
# --------------------------------------------------------------------------

# Returns: The checks on a commit: {"state": "success" | "pending" | "failure" |
#   "none", "runs", "statuses", "missing_required", "required"}.
#   Pending: a run not completed, a status pending, or a required check with no
#   result; failure: any conclusion other than success, neutral or skipped.
def checks_of(runs: Sequence[dict], statuses: Sequence[dict],
              required: Sequence[str] | None) -> dict:
    req = set(required or [])
    rows = [{"name": str(r.get("name") or ""), "status": str(r.get("status") or ""),
             "conclusion": str(r.get("conclusion") or ""), "required": r.get("name") in req}
            for r in runs]
    sts = [{"context": str(s.get("context") or ""), "state": str(s.get("state") or ""),
            "required": s.get("context") in req} for s in statuses]
    seen = {r["name"] for r in rows} | {s["context"] for s in sts}
    missing = sorted(req - seen)
    pending = any(r["status"] != "completed" for r in rows) or any(
        s["state"] == "pending" for s in sts) or bool(missing)
    failed = any(r["status"] == "completed" and r["conclusion"] not in
                 ("success", "neutral", "skipped") for r in rows) or any(
        s["state"] in ("failure", "error") for s in sts)
    state = ("failure" if failed else "pending" if pending else
             "success" if rows or sts else "none")
    return {"state": state, "runs": rows, "statuses": sts, "missing_required": missing,
            "required": None if required is None else sorted(req)}


# Returns: The reviews of a pull request by each reviewer's latest decision:
#   {"state": "approved" | "changes_requested" | "review_required" | "none" |
#   "unknown", "required", "approved", "changes_requested"}; required None is
#   unknown (GitHub did not show the rule).
def reviews_of(reviews: Sequence[dict], required: int | None) -> dict:
    latest: dict[str, str] = {}
    for r in reviews:
        who = str((r.get("user") or {}).get("login") or "")
        if r.get("state") in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            latest[who] = str(r.get("state"))
    approved = sum(1 for s in latest.values() if s == "APPROVED")
    changes = sum(1 for s in latest.values() if s == "CHANGES_REQUESTED")
    if changes:
        state = "changes_requested"
    elif required is None:
        state = "approved" if approved else "unknown"
    elif approved < required:
        state = "review_required"
    else:
        state = "approved" if approved else "none"
    return {"state": state, "required": required, "approved": approved,
            "changes_requested": changes}


# Returns: The merge preconditions of pull request pr for the approved head sha,
#   method (or "" when none chosen yet) and the repository's methods: a list of
#   {"name", "ok": True | False | None (unknown), "why", "kind"}; an unknown
#   checks, reviews or rules precondition also has "unknown" (its UNKNOWNS name)
#   and kind "precondition_unknown".
def preconditions(pr: dict, sha: str, method: str, methods: dict, checks: dict,
                  reviews: dict) -> list[dict]:
    head = str((pr.get("head") or {}).get("sha") or "")
    ms = str(pr.get("mergeable_state") or "unknown")
    out = []

    # Adds one precondition; one GitHub did not show (ok None) that a person may
    # acknowledge is named by what is unknown (unknown, kind precondition_unknown).
    def add(name: str, ok: bool | None, why: str, kind: str = "", unknown: str = "") -> None:
        out.append({"name": name, "ok": ok, "why": why,
                    "kind": "precondition_unknown" if ok is None and unknown else kind,
                    **({"unknown": unknown} if ok is None and unknown else {})})

    add("open", pr.get("state") == "open" and not pr.get("merged"),
        "the pull request is open" if pr.get("state") == "open" and not pr.get("merged")
        else f"the pull request is {'merged' if pr.get('merged') else pr.get('state')}",
        "pr_closed")
    add("head", head == sha, f"its head is the approved commit {sha[:12]}" if head == sha
        else f"its head is {head[:12]}, not the approved {sha[:12]}", "head_moved")
    add("ready", not pr.get("draft"), "ready for review" if not pr.get("draft") else
        "it is a draft: mark it ready for review first (Mark ready for review on the Approve "
        "tab, or on GitHub)", "pr_draft")
    mergeable = pr.get("mergeable")
    add("conflicts", mergeable if isinstance(mergeable, bool) else None,
        {True: "no conflicts with the base", False: f"GitHub reports conflicts with the base "
         f"({ms})"}.get(mergeable, "GitHub is still working out whether it can be merged"),
        "not_mergeable" if mergeable is False else "mergeable_unknown")
    cs = checks.get("state")
    # Passing checks say nothing when which checks are required cannot be read.
    known = checks.get("required") is not None
    add("checks", {"success": known or None, "none": known or None, "pending": False,
                   "failure": False}.get(cs),
        {"success": "every check passed", "none": "no checks reported",
         "pending": "checks are not complete" + (
             f" (no result yet: {', '.join(checks['missing_required'])})"
             if checks.get("missing_required") else ""),
         "failure": "a check failed"}.get(cs, "the checks are unknown")
        + ("" if known else "; which checks are required is unknown"),
        "checks_incomplete", unknown="required_checks")
    rs = reviews.get("state")
    add("reviews", {"approved": True, "none": True, "changes_requested": False,
                    "review_required": False}.get(rs),
        {"approved": "the required reviews are given", "none": "no review is required",
         "changes_requested": "a reviewer requested changes",
         "review_required": f"{reviews.get('required')} approving "
                            f"review{'' if reviews.get('required') == 1 else 's'} required, "
                            f"{reviews.get('approved')} given"}.get(
            rs, "which reviews are required is unknown"), "reviews_required",
        unknown="required_reviews")
    # A merge GitHub blocks for the checks or reviews already listed as unmet is said once,
    # by them; it stays unmet through them.
    said = ms == "blocked" and any(p["name"] in ("checks", "reviews") and p["ok"] is False
                                   for p in out)
    if not said:
        add("rules", {"clean": True, "has_hooks": True, "unstable": False, "blocked": False,
                      "behind": False, "dirty": False, "draft": False}.get(ms),
            {"clean": "GitHub reports it can be merged",
             "has_hooks": "GitHub reports it can be merged",
             "unstable": "GitHub reports a failing check", "blocked": "GitHub reports the merge is "
             "blocked by a branch rule (required checks or reviews)", "behind": "the base requires "
             "the branch to be up to date with it", "dirty": "GitHub reports conflicts",
             "draft": "it is a draft"}.get(ms, "GitHub has not said whether its rules allow it"),
            {"behind": "base_elsewhere", "dirty": "not_mergeable"}.get(ms, "checks_incomplete"
                                                                      if ms == "unstable" else
                                                                      "reviews_required"),
            unknown="protection")
    if method:
        allowed = methods.get(method)
        add("method", allowed is not False,
            f"{method} is allowed" if allowed else f"{method} is not allowed in this repository"
            if allowed is False else f"whether {method} is allowed is unknown; GitHub decides",
            "merge_method_not_allowed")
    return out


# Reads a pull request's state from GitHub: the pull request, the checks on its
# head, its reviews, and the base branch's rules.
# Returns: {"raw" (the pull request as GitHub answered it), "pr" (cut to the fields the
#   status names), "checks", "reviews", "protection", "raw_checks" and "raw_statuses" (the
#   check runs and statuses as answered, for harness.github.feedback)}.
def read_pr(client: GitHubClient, full: str, number: int) -> dict:
    p = client.pull(full, number)
    head = str((p.get("head") or {}).get("sha") or "")
    base = str((p.get("base") or {}).get("ref") or "")
    prot = client.protection(full, base) if base else {"required_checks": None,
                                                       "required_reviews": None}
    runs = client.check_runs(full, head) if head else []
    statuses = client.statuses(full, head) if head else []
    checks = checks_of(runs, statuses, prot.get("required_checks"))
    reviews = reviews_of(client.reviews(full, number), prot.get("required_reviews"))
    pr = {"number": p.get("number"), "url": p.get("html_url"), "title": p.get("title"),
          "head": (p.get("head") or {}).get("ref"), "base": base, "head_sha": head,
          "draft": bool(p.get("draft")), "state": p.get("state"), "merged": bool(p.get("merged")),
          "mergeable": p.get("mergeable"), "mergeable_state": p.get("mergeable_state"),
          "merge_commit_sha": p.get("merge_commit_sha") if p.get("merged") else ""}
    return {"raw": p, "pr": pr, "checks": checks, "reviews": reviews, "protection": prot,
            "raw_checks": runs, "raw_statuses": statuses}


# Returns: The git state of a pull request read from GitHub (read_pr()) whose
#   approved head is sha: merged, closed_without_merge, draft_pr_opened,
#   changes_requested, checks_pending, ready_to_merge or pr_ready_for_review.
def live_state(read: dict, sha: str, methods: dict) -> str:
    pr = read["pr"]
    if pr["merged"]:
        return "merged"
    if pr["state"] == "closed":
        return "closed_without_merge"
    if pr["draft"]:
        return "draft_pr_opened"
    if read["reviews"]["state"] == "changes_requested":
        return "changes_requested"
    if read["checks"]["state"] == "pending":
        return "checks_pending"
    pre = preconditions(read["raw"], sha, "", methods, read["checks"], read["reviews"])
    if all(p["ok"] is True for p in pre):
        return "ready_to_merge"
    return "pr_ready_for_review"


# Marks the authorized draft pull request ready for review (GraphQL
# markPullRequestReadyForReview), only while it is open, a draft and at the
# approved head. A pull request found ready after this authorization's own
# mark_ready step started (a lost answer, a restart) is recorded as marked,
# not marked again.
# Errors: PublishRefused: "criterion_failed" (the candidate read again),
#   "pr_closed", "head_moved", "pr_not_draft", "api" when GitHub still shows a
#   draft; candidate_of()'s refusals; GitHubError (a permission refusal is kind
#   "permission").
def _mark_ready(j: _Journal, run_dir: Path, auth: dict, client: GitHubClient,
                where: Locations) -> None:
    full, n, sha = auth["repo"], int(auth["pr_number"]), auth["final_commit"]
    refuse_failed_criteria(candidate_of(run_dir, where))
    j.start("check_pr")
    pr = client.pull(full, n)
    head = str((pr.get("head") or {}).get("sha") or "")
    if pr.get("state") != "open" or pr.get("merged"):
        raise _refuse(f"#{n} is {'merged' if pr.get('merged') else pr.get('state')}",
                      "pr_closed", "nothing was changed")
    if head != sha:
        raise _refuse(f"#{n} is at {head[:12]}, not the approved {sha[:12]}", "head_moved",
                      "review the new head before marking it ready")
    started = any(r.get("auth_id") == j.auth_id and r.get("event") == "step"
                  and r.get("step") == "mark_ready" for r in read_publication(j.run_id))
    if not pr.get("draft"):
        if not started:
            raise _refuse(f"#{n} is not a draft", "pr_not_draft",
                          "it is already ready for review; nothing was changed")
    else:
        j.start("mark_ready")
        client.check_connection()
        done = client.mark_ready(str(pr.get("node_id") or ""))
        if done.get("draft"):
            raise _refuse(f"GitHub still shows #{n} as a draft", "api", "retry")
    j.event("pr_marked_ready", repo=full, number=n, head_sha=sha,
            git_state="pr_ready_for_review")


# Merges the authorized pull request: refuses a failed criterion (read again
# before the checks and before the merge call), records it merged when GitHub
# already shows it merged at the approved head, refuses a pull request now on
# another base, refuses any precondition that is false (preconditions(); an
# unknown mergeability is refused as "mergeable_unknown", retryable; unknown
# required checks, required reviews or branch rules are refused as
# "precondition_unknown" unless the authorization's acknowledge_unknown names
# each of them; an unknown method is left to GitHub's own merge check), merges
# with GitHub's sha check, and deletes the head branch only when the
# authorization asks.
# Errors: PublishRefused: "criterion_failed", "approval_mismatch" (another
#   base), the failing precondition's kind, "precondition_unknown",
#   "not_mergeable" when GitHub does not merge; candidate_of()'s refusals;
#   GitHubError.
def _merge(j: _Journal, run_dir: Path, auth: dict, client: GitHubClient,
           token: str | None, where: Locations) -> None:
    full, n, sha = auth["repo"], int(auth["pr_number"]), auth["final_commit"]
    refuse_failed_criteria(candidate_of(run_dir, where))
    j.start("check_pr")
    repo = client.repo(full)
    methods = merge_methods(repo)
    read = read_pr(client, full, n)
    pr = read["raw"]
    if pr.get("merged") and (pr.get("head") or {}).get("sha") == sha:
        # Merged already (by this authorization before a restart, or by
        # someone on GitHub): recorded as GitHub says, not merged again.
        j.event("merged", repo=full, number=n, method=auth["merge_method"],
                merge_sha=str(pr.get("merge_commit_sha") or ""), head_sha=sha,
                base=read["pr"]["base"], observed=True)
        return
    if read["pr"]["base"] != auth["base"]:
        raise _refuse(f"#{n} now targets {read['pr']['base']}, not {auth['base']}",
                      "approval_mismatch", "read the pull request again before merging")
    pre = preconditions(pr, sha, auth["merge_method"], methods, read["checks"], read["reviews"])
    # Fail closed: what GitHub did not show is not met, unless the person acknowledged
    # exactly that unknown in this authorization.
    acked = set(auth.get("acknowledge_unknown") or [])
    unknown = [p for p in pre if p["ok"] is None and p.get("unknown")
               and p["unknown"] not in acked]
    for p in pre:
        if p["ok"] is False or (p["ok"] is None and p["name"] == "conflicts"):
            raise _refuse(f"#{n} cannot be merged: {p['why']}", p["kind"],
                          {"mergeable_unknown": "retry in a moment",
                           "head_moved": "review the new head; only the approved commit is "
                                         "merged"}.get(p["kind"],
                                                       "resolve it on GitHub, then approve the "
                                                       "merge again"))
    if unknown:
        raise _refuse(f"#{n} cannot be merged: GitHub did not show "
                      + "; ".join(f"{p['unknown'].replace('_', ' ')} ({p['why']})"
                                  for p in unknown), "precondition_unknown",
                      "find out on GitHub, then approve the merge acknowledging exactly what "
                      "stays unknown, or leave it unmerged")
    j.done("check_pr", preconditions=pre)
    refuse_failed_criteria(candidate_of(run_dir, where))
    j.start("merge")
    client.check_connection()
    res = client.merge_pull(full, n, method=auth["merge_method"], sha=sha)
    if not res.get("merged"):
        raise _refuse(f"GitHub did not merge #{n}: {res.get('message') or 'no reason given'}",
                      "not_mergeable", "read the pull request on GitHub")
    j.event("merged", repo=full, number=n, method=auth["merge_method"],
            merge_sha=str(res.get("sha") or ""), head_sha=sha, base=auth["base"], observed=False)
    if auth["delete_branch"] and auth["head_branch"]:
        j.start("delete_branch")
        client.delete_branch(full, auth["head_branch"])
        j.event("branch_deleted", repo=full, branch=auth["head_branch"])


# --------------------------------------------------------------------------
# Status
# --------------------------------------------------------------------------

# Returns: The status of a run's Git publication (the git-ops status shape):
#   from its record alone, and with client also the pull request as GitHub
#   reports it now (read_pr()); a change GitHub reports is recorded as
#   "pr_observed"; "words" says its git_state (_with_words()). Never "merged"
#   unless GitHub said the pull request merged. An
#   authorization with no step recorded yet and at most START_GRACE seconds old
#   (harness.github.record) shows as in_progress, not interrupted; one a later decision
#   ended before it ran shows as "ended". "approval" is the candidate's approval state
#   (harness.github.record.approval_of(), with lineage and follow_up as given).
def status(run_id: str, *, client: GitHubClient | None = None,
           lock_present: bool = False, lineage: dict | None = None,
           follow_up: dict | None = None) -> dict:
    from harness.github.record import ended_by, git_state_of, lock_held

    records = read_publication(run_id)
    lock_present = lock_present or lock_held(run_id)
    auths = [r for r in records if r.get("event") == "authorized"]
    rows = []
    from harness.github.record import _recent

    for a in auths:
        o = outcome_of(records, a)
        stop = ended_by(records, a)
        if stop is not None and o != "done":
            at = next(i for i, r in enumerate(records) if r is stop)
            if not any(r.get("auth_id") == a.get("auth_id") for r in records[at + 1:]):
                # A decline, a change request or a rejection ended it before it ran.
                o = "ended"
        if o == "pending" and not any(r.get("auth_id") == a.get("auth_id") and r.get("step")
                                      for r in records) and _recent(a.get("ts")):
            o = "starting"
        rows.append({"auth_id": a["auth_id"], "operation": a["operation"], "ts": a.get("ts"),
                     "repo": a.get("repo"), "base": a.get("base"),
                     "head_branch": a.get("head_branch"), "final_commit": a.get("final_commit"),
                     "draft": a.get("draft"), "merge_method": a.get("merge_method"),
                     "sentence": a.get("sentence"),
                     "state": "in_progress" if o == "starting" else o if o != "pending" else (
                         "in_progress" if lock_present else "interrupted")})
    last = rows[-1] if rows else None
    failure = None
    if last and last["state"] == "failed":
        f = next(r for r in reversed(records) if r.get("event") == "failed"
                 and r.get("auth_id") == last["auth_id"])
        from harness.github.record import RETRYABLE

        failure = {"step": f.get("step"), "kind": f.get("kind"), "error": f.get("error"),
                   "recovery": f.get("recovery"), "auth_id": last["auth_id"],
                   "retryable": f.get("kind") in RETRYABLE,
                   "pushed_nothing": f.get("pushed_nothing")}
    elif last and last["state"] == "interrupted":
        step = next((r.get("step") for r in reversed(records) if r.get("auth_id")
                     == last["auth_id"] and r.get("step")), "start")
        failure = {"step": step, "kind": "interrupted", "auth_id": last["auth_id"],
                   "error": f"publishing stopped during '{step}' without finishing",
                   "recovery": "resume: the steps already done are reused, never repeated",
                   "retryable": True, "pushed_nothing": False}
    prepared = next((r for r in reversed(records) if r.get("event") == "commit_prepared"), None)
    pushed = next((r for r in reversed(records) if r.get("event") == "pushed"), None)
    pr_rec = recorded_pr(records)
    stored = stored_commit(run_id, prepared["final_commit"]) if prepared else {}
    confirmed = next((r for r in reversed(records) if r.get("event") == "author_confirmed"
                      and prepared and r.get("final_commit") == prepared["final_commit"]), None)
    out = {"git_state": git_state_of(records),
           "activity": (last["state"] if last and last["state"] in (
               "in_progress", "failed", "interrupted") else "idle"),
           "failure": failure,
           # The author and committer as the commit object itself names them; "confirmed_as"
           # only once GitHub linked the pushed commit to the account (author_confirmed).
           "final_commit": ({"sha": prepared["final_commit"],
                             "candidate_commit": prepared.get("candidate_commit"),
                             "tree": prepared.get("tree"), "parent": prepared.get("parent"),
                             "message": prepared.get("message"),
                             "local_branch": prepared.get("local_branch") or "",
                             "store": prepared.get("store") or "",
                             "author": stored.get("author") or prepared.get("author") or "",
                             "committer": (stored.get("committer")
                                           or prepared.get("committer") or ""),
                             "email_source": str((prepared.get("identity") or {}).get("source")
                                                 or ""),
                             "confirmed_as": (confirmed or {}).get("login") or "",
                             "tree_equal": stored.get("tree") == prepared.get("tree")}
                            if prepared else None),
           "branch": ({"repo": pushed.get("repo"), "name": pushed.get("branch"),
                       "sha": pushed.get("tip"), "on_default_branch": bool(pushed.get("direct"))}
                      if pushed else None),
           "pr": ({"number": pr_rec.get("number"), "url": pr_rec.get("url"),
                   "head": pr_rec.get("branch"), "base": pr_rec.get("base"),
                   "head_sha": pr_rec.get("head_sha"), "draft": pr_rec.get("draft"),
                   "state": "open", "merged": False, "mergeable": None,
                   "mergeable_state": "", "title": pr_rec.get("title")} if pr_rec else None),
           "checks": None, "reviews": None, "merge": None, "feedback": None,
           "authorizations": rows, "live": False, "read_error": None,
           "declined": [{"operation": r.get("operation"), "ts": r.get("ts")}
                        for r in records if r.get("event") == "declined"],
           "approval": approval_state(records, lock_present=lock_present, lineage=lineage,
                                      follow_up=follow_up)}
    if out["pr"] and any(r.get("event") == "pr_marked_ready" for r in records):
        out["pr"]["draft"] = False
    merged = next((r for r in reversed(records) if r.get("event") == "merged"), None)
    if merged and out["pr"]:
        out["pr"].update(state="closed", merged=True)
    if client is not None and pr_rec and pr_rec.get("repo"):
        try:
            read = read_pr(client, pr_rec["repo"], int(pr_rec["number"]))
            methods = merge_methods(client.repo(pr_rec["repo"]))
        except GitHubError as exc:
            out["read_error"] = exc.to_json()
            return _with_words(out)
        sha = str(pr_rec.get("head_sha") or "")
        out.update(pr=read["pr"], checks=read["checks"], reviews=read["reviews"], live=True)
        out["git_state"] = live_state(read, sha, methods)
        if read["pr"]["state"] == "open" and not read["pr"]["merged"]:
            # What GitHub holds against the open pull request (failed checks, unresolved
            # review comments, conflicts): the Approve tab offers a change request from it.
            # A failure to read the review threads is in the answer, not an error here.
            out["feedback"] = feedback.read(client, pr_rec["repo"], read["raw"],
                                            read["raw_checks"], read["raw_statuses"])
        pre = preconditions(read["raw"], sha, "", methods, read["checks"], read["reviews"])
        out["merge"] = {"methods": methods, "preconditions": pre,
                        "unknown": [p["unknown"] for p in pre if p.get("unknown")],
                        "ready": out["git_state"] == "ready_to_merge",
                        "merged_sha": read["pr"]["merge_commit_sha"] or (
                            (merged or {}).get("merge_sha") or "")}
        seen = next((r for r in reversed(records) if r.get("event") == "pr_observed"), {})
        now = {k: read["pr"][k] for k in ("state", "merged", "draft", "head_sha")}
        if {k: seen.get(k) for k in now} != now or seen.get("git_state") != out["git_state"]:
            _append(run_id, {"event": "pr_observed", "repo": pr_rec["repo"],
                             "number": pr_rec["number"], "git_state": out["git_state"], **now})
            out["approval"] = approval_state(read_publication(run_id),
                                             lock_present=lock_present, lineage=lineage,
                                             follow_up=follow_up)
    return _with_words(out)


# Returns: status answer out with "words": its git_state in the words every view of the
#   run uses (harness.github.record.state_words).
def _with_words(out: dict) -> dict:
    from harness.github.record import state_words

    out["words"] = state_words({"git_state": out["git_state"],
                                "pr_number": (out.get("pr") or {}).get("number"),
                                "branch": (out.get("branch") or {}).get("name")})
    return out


# --------------------------------------------------------------------------
# What the Approve tab offers
# --------------------------------------------------------------------------

# Returns: Each remote branch as {"name", "sha", "eligible", "why_not"}: eligible
#   for publishing to as an existing branch when it is not the default branch
#   or an internal one and holds the run's base (a fast-forward) or the commit
#   this run prepared last, already published there (a no-op re-publish);
#   another commit this run published is not a fast-forward of the next one
#   (_own_branch_why()). validate_branch() checks other histories one at a time.
def _branch_rows(rows: Sequence[dict], default: str, base_sha: str,
                 records: Sequence[dict]) -> list[dict]:
    out = []
    for b in rows:
        name, sha = b["name"], b["sha"]
        own = _own_branch_why(sha, records) if sha in own_commits(records) else None
        why = ("it is the default branch: a direct commit is a separate choice"
               if name == default else
               "Haskap keeps internal candidates there" if name.startswith(branches.INTERNAL)
               else own if own is not None else "" if sha == base_sha else
               "it is not at the run's base; check it to see whether publishing there is a "
               "fast-forward")
        out.append({"name": name, "sha": sha, "eligible": not why, "why_not": why})
    return out


# Builds what the Approve tab shows before any Git operation: the candidate,
# the repository as GitHub reports it (its real default branch, merge methods,
# the default branch's protection), the base's freshness, the remote branches,
# a suggested feature branch, whether an empty repository needs its first base
# commit, the operations with why each is or is not offered, the drafts
# (drafts_of(candidate_id), or None) and status(). Without a client (GitHub not
# connected) only prepare_commit is offered; a GitHub failure is said in
# "github" and offers the same. A candidate with a failed criterion
# (failed_criteria) is offered no operation at all.
# Returns: The git-ops plan dict; {"available": False, "error", "kind",
#   "recovery"} when the candidate cannot be approved.
def plan(run_dir: Path, *, where: Locations, client: GitHubClient | None,
         git_base: str = GITHUB_WEB, drafts_of=None, github_error: dict | None = None,
         lineage: dict | None = None) -> dict:
    run_id = Path(run_dir).name
    follow = follow_up_of(Path(run_dir))
    st = status(run_id, lineage=lineage, follow_up=follow if follow and follow["open"] else None)
    out: dict = {"run_id": run_id, "available": False, "status": st, "approval": st["approval"]}
    try:
        c = candidate_of(Path(run_dir), where)
        with _room(c) as (room, tip):
            d = _diff_in(room, c, tip)
            empty = is_empty_base(room, c.base_sha)
    except MissingCandidate:
        return {**out, "error": "the candidate branch is no longer in the working copy",
                "kind": "missing_branch", "recovery": "run the task again"}
    except GitHubError as exc:
        return {**out, **exc.to_json()}
    if d.get("mismatch") or not d["matches_run"]:
        return {**out, "error": d.get("mismatch") or "the diff is not the one the reviewers read",
                "kind": "tree_mismatch", "recovery": "run the task again"}
    records = read_publication(run_id)
    full = repo_of(c.origin_path, base=git_base)
    from harness.github.publish import failed_criteria

    failed = failed_criteria(c)
    out.update(available=True, incomplete=list(c.incomplete), failed_criteria=failed, candidate={
        "candidate_id": c.candidate_id, "commit": d["tip"], "tree": d["tree"],
        "base_sha": c.base_sha, "internal_branch": c.branch, "diff_sha256": d["diff_sha256"],
        "files": d["files"], "title": c.title,
        "internal_note": "Haskap's internal candidate commits are its working record of the "
                         "run; they are not your approval and are never published as they are"})
    drafts = None
    if drafts_of is not None:
        try:
            drafts = drafts_of(c.candidate_id or d["tip"])
        except Exception as exc:  # noqa: BLE001 - the texts can still be typed
            out["drafts_error"] = f"{type(exc).__name__}: {exc}"[:300]
    out["drafts"] = drafts
    repo = fresh = prot = None
    rows: list[dict] = []
    gh_error = github_error
    if client is not None and full:
        try:
            repo = client.repo(full)
            fresh = freshness(SimpleNamespace(base_sha=c.base_sha), client, full,
                              repo.default_branch, empty_base=empty)
            prot = client.protection(full, repo.default_branch)
            rows = client.branches(full)
        except GitHubError as exc:
            gh_error, repo = exc.to_json(), None
    elif not full:
        gh_error = {"error": f"{c.origin_path} has no GitHub origin", "kind": "no_remote",
                    "recovery": "select the repository from GitHub and run the task again"}
    out["github"] = gh_error
    earlier = [a for a in records if a.get("event") == "authorized" and a.get("head_branch")
               and a.get("operation") in ("push_branch", "open_pr", "prepare_commit")]
    # A branch GitHub refused a push to is not suggested again.
    refused = {a["head_branch"] for a in earlier if refused_push(records, a)}
    earlier = [a for a in earlier if a["head_branch"] not in refused]
    taken = {b["name"] for b in rows} | refused
    # An earlier approval's branch is kept as it was; else a short name from the change.
    said = drafts if isinstance(drafts, dict) else {}
    suggested = (earlier[-1]["head_branch"] if earlier else
                 branches.suggest(c.title, run_id, taken, files=d["files"],
                                  subject=str(said.get("commit_message") or "")
                                  or str(said.get("pr_title") or "")))
    # Needed only while GitHub's default branch is still absent: a repository whose default
    # branch already holds the empty base (an earlier publication made it) needs none.
    first = bool(empty and (repo is None or (fresh or {}).get("empty_remote")))
    out.update(suggested_branch=suggested, branches=[], protection=prot,
               first_base_commit={"needed": first, "explanation": (
                   f"{full} has no commits. Publishing first creates its default branch "
                   "holding Haskap's empty base commit (\"Initial commit\", no files, by your "
                   "GitHub account), then pushes the change on top of it; that first commit "
                   "needs your approval too.") if first else ""})
    if repo is not None:
        out["repo"] = {"full_name": full, "default_branch": repo.default_branch,
                       "private": repo.private, "can_push": repo.can_push,
                       "empty": bool(fresh and fresh.get("empty_remote")),
                       "merge_methods": merge_methods(repo)}
        out["base"] = {"branch": repo.default_branch, "head_sha": fresh["head_sha"],
                       "fresh": fresh["fresh"], "ahead_by": fresh["ahead_by"],
                       "empty_remote": bool(fresh.get("empty_remote"))}
        out["branches"] = _branch_rows(rows, repo.default_branch, c.base_sha, records)
    else:
        out["repo"] = {"full_name": full, "default_branch": None, "private": None,
                       "can_push": None, "empty": None,
                       "merge_methods": {"merge": None, "squash": None, "rebase": None}}
        out["base"] = None
    why_net = ("" if repo is not None else
               (gh_error or {}).get("error") or "GitHub is not connected")
    why_push = why_net or ("" if repo.can_push else
                           f"your GitHub account cannot push to {full}")
    why_direct = why_push or (
        f"{repo.default_branch} is protected on GitHub; publish to a branch and open a pull "
        "request" if (prot or {}).get("state") == "protected" else
        f"{repo.default_branch} moved past the run's base; a direct commit would not be a "
        "fast-forward" if not fresh["fresh"] else "")
    if failed:
        # Nothing is offered for a candidate a check shows wrong (refuse_failed_criteria).
        why_push = why_direct = (f"criteria {', '.join(failed)} failed on this candidate; "
                                 "accepting as incomplete does not cover a failure")
    st = out["status"]
    pr_open = bool(st.get("pr")) and st["git_state"] not in ("merged", "closed_without_merge")
    why_merge = ("no pull request is open for this run" if not pr_open else
                 why_push if failed else why_net)
    why_ready = why_merge or ("" if st["git_state"] == "draft_pr_opened" else
                              "the pull request is not a draft")
    out["actions"] = [
        {"id": "prepare_commit", "operation": "prepare_commit", "draft": None,
         "advanced": False, "enabled": not failed, "why_not": why_push if failed else ""},
        {"id": "push_branch", "operation": "push_branch", "draft": None, "advanced": False,
         "enabled": not why_push, "why_not": why_push},
        {"id": "draft_pr", "operation": "open_pr", "draft": True, "advanced": False,
         "enabled": not why_push, "why_not": why_push},
        {"id": "ready_pr", "operation": "open_pr", "draft": False, "advanced": False,
         "enabled": not why_push, "why_not": why_push},
        {"id": "direct_commit", "operation": "direct_commit", "draft": None, "advanced": True,
         "enabled": not why_direct, "why_not": why_direct,
         "needs_acknowledgement": bool((prot or {}).get("state") == "unknown")},
        {"id": "mark_ready", "operation": "mark_ready", "draft": None, "advanced": False,
         "enabled": not why_ready, "why_not": why_ready},
        {"id": "merge_pr", "operation": "merge_pr", "draft": None, "advanced": False,
         "enabled": not why_merge, "why_not": why_merge}]
    _offer_by_decision(out, follow, why_push)
    return out


# Narrows the actions of plan answer out by the candidate's approval state: nothing is
# offered for a candidate rejected or with changes requested; a revision whose original an
# earlier run of its lineage put on GitHub (follow, follow_up_of(), still open) is offered
# only push_revision (with that branch, head and pull request), never a new branch or pull
# request. why_push is why nothing can be pushed now ("" when it can).
def _offer_by_decision(out: dict, follow: dict | None, why_push: str) -> None:
    ap = out["approval"]
    rev = {"id": "push_revision", "operation": "push_revision", "draft": None,
           "advanced": False, "enabled": False,
           "why_not": "no earlier run of this lineage published anything to update"}
    if follow and follow["open"] and not follow["direct"]:
        rev.update(enabled=not why_push, why_not=why_push, head_branch=follow["branch"],
                   expected_remote_head=follow["expected_remote_head"],
                   pr_number=follow["pr_number"], base=follow["base"],
                   follow_up_run=follow["run_id"])
        why = (f"run {follow['run_id']} already published the original to {follow['branch']}; "
               "this revision is pushed there (Push revision)")
        for a in out["actions"]:
            if a["id"] in ("push_branch", "draft_pr", "ready_pr", "direct_commit"):
                a.update(enabled=False, why_not=why)
    out["actions"].append(rev)
    if ap["state"] == "rejected" or (ap["state"] == "changes_requested"
                                     and not ap["can"]["approve"]):
        for a in out["actions"]:
            a.update(enabled=False, why_not=ap["words"])


# Checks a feature branch name for this run's repository.
# Inputs: mode "new" (must not exist on GitHub) or "existing" (must exist and be
#   a fast-forward target: not the default branch, its head the run's base or an
#   ancestor of it, or the commit this run prepared last, already published
#   there; _own_branch_why()).
# Returns: {"ok", "name", "error", "exists", "remote_sha", "eligible", "why_not",
#   "suggested"}; exists is None when GitHub could not be asked.
# Errors: PublishRefused through gated_candidate() for a run whose candidate cannot be
#   approved (a malformed name or mode is answered, not raised).
def validate_branch(run_dir: Path, name: str, mode: str, *, where: Locations,
                    client: GitHubClient | None, git_base: str = GITHUB_WEB) -> dict:
    from harness.github.publish import gated_candidate

    out = {"ok": False, "name": name, "error": "", "exists": None, "remote_sha": "",
           "eligible": False, "why_not": "", "suggested": ""}
    why = branches.problem(name if isinstance(name, str) else "")
    if why:
        return {**out, "error": why}
    if mode not in ("new", "existing"):
        return {**out, "error": "mode must be new or existing"}
    c = gated_candidate(Path(run_dir), where)
    full = repo_of(c.origin_path, base=git_base)
    if client is None or not full:
        return {**out, "ok": mode == "new", "why_not": "GitHub could not be asked",
                "error": "" if mode == "new" else "GitHub is not connected"}
    try:
        repo = client.repo(full)
        remote = client.branch_sha(full, name)
    except GitHubError as exc:
        return {**out, "error": str(exc), "why_not": exc.recovery}
    out.update(exists=remote is not None, remote_sha=remote or "")
    records = read_publication(Path(run_dir).name)
    if mode == "new":
        if remote is None:
            return {**out, "ok": True, "eligible": True}
        taken = {name, *(b["name"] for b in client.branches(full))}
        try:
            from harness.github.publish import candidate_diff

            files = candidate_diff(c)["files"]
        except Exception:  # noqa: BLE001 - the title then
            files = []
        return {**out, "error": f"{name} already exists on {full}; choose another name",
                "suggested": branches.suggest(c.title, Path(run_dir).name, taken, files=files)}
    if remote is None:
        return {**out, "error": f"{full} has no branch {name}"}
    if name == repo.default_branch:
        return {**out, "why_not": "it is the default branch: a direct commit is a separate, "
                                  "advanced choice", "error": "not an eligible feature branch"}
    if remote in own_commits(records):
        why = _own_branch_why(remote, records)
        if why:
            return {**out, "error": "not an eligible feature branch", "why_not": why}
        return {**out, "ok": True, "eligible": True}
    if remote == c.base_sha:
        return {**out, "ok": True, "eligible": True}
    cmp = client.compare(full, remote, c.base_sha)
    if cmp["status"] in ("ahead", "identical"):
        return {**out, "ok": True, "eligible": True}
    return {**out, "error": "not an eligible feature branch",
            "why_not": f"it has commits the approved commit does not contain ({cmp['status']}); "
                       "publishing there needs a fresh review on that branch"}
