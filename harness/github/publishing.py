# harness/github/publishing.py
# Purpose: The publishing rules shared by a loop run's Git stages (harness.github.stages) and a
#   host run's publishing (harness.host.publish): the refusal every publishing step raises,
#   whether the base branch still holds the run's base, the final commit's id and message,
#   why a push was refused, whether an open pull request is the run's own, the checks and
#   reviews on it, and the preconditions of a merge.
# Used by: harness.github.stages, harness.github.publish and harness.github.identity (which
#   re-export what they had), harness.host.publish.
#
# Moved here unchanged from harness.github.stages and harness.github.publish so the host's
# publishing path needs nothing of the loop engine, harness.pipeline, harness.workflow or
# harness.specialists: this module imports only the GitHub client, git and the standard
# library (tests/host/test_publish_imports.py holds it to that).

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence

from harness.github.auth import redact
from harness.github.client import GitHubClient, GitHubError


# The candidate cannot be published as it stands; kind says why. Raised before
# anything is pushed for that step.
class PublishRefused(GitHubError):
    pass


# Returns: A PublishRefused with kind and recovery.
def refuse(message: str, kind: str, recovery: str = "") -> PublishRefused:
    return PublishRefused(message, kind=kind, recovery=recovery)


MERGE_METHODS = ("merge", "squash", "rebase")
# Each merge method as GitHub's merge button names it (the sentence of a merge says both).
MERGE_WORDS = {"merge": "Create a merge commit", "squash": "Squash and merge",
               "rebase": "Rebase and merge"}
# What each merge method does on GitHub, said under the menu for the one chosen.
MERGE_SAYS = {"merge": "All the branch's commits go onto the base, joined by a merge commit.",
              "squash": "The branch's commits are combined into one commit on the base.",
              "rebase": "Each of the branch's commits is added onto the base, with no merge commit."}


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


# Checks whether the default branch still points at the commit the run built
# on (c.base_sha).
# Returns: {"fresh", "default_branch", "base_sha", "head_sha", "ahead_by"}:
#   fresh True only when the head is the base (or, for an empty base, the
#   remote is still empty, with empty_remote True); otherwise ahead_by commits
#   have landed since and the checks say nothing about them.
# Errors: Raises PublishRefused ("base_elsewhere") when the branch is missing,
#   an empty base's repository now has commits, or the base is no longer an
#   ancestor of the head; GitHubError through the client.
def freshness(c, client: GitHubClient, full: str, default_branch: str,
              empty_base: bool = False) -> dict:
    head = client.branch_sha(full, default_branch)
    if empty_base:
        # The run started from an empty repository. Still empty: publishing
        # creates the default branch at the empty base. Not empty any more:
        # the run was built on nothing that is there now.
        if head is None:
            return {"fresh": True, "empty_remote": True, "default_branch": default_branch,
                    "base_sha": c.base_sha, "head_sha": "", "ahead_by": 0}
        if head != c.base_sha:
            raise PublishRefused(
                f"{full} was empty when the run started and now has commits on {default_branch}",
                kind="base_elsewhere",
                recovery="run the task again on the repository as it is now")
    if head is None:
        raise PublishRefused(f"{full} has no branch {default_branch}", kind="base_elsewhere",
                             recovery="check the repository's default branch on GitHub")
    if head == c.base_sha:
        return {"fresh": True, "default_branch": default_branch, "base_sha": c.base_sha,
                "head_sha": head, "ahead_by": 0}
    cmp = client.compare(full, c.base_sha, head)
    if cmp["status"] not in ("ahead", "identical"):
        raise PublishRefused(
            f"the run's base commit is not an ancestor of {default_branch} any more",
            kind="base_elsewhere",
            recovery=f"{default_branch} was rewritten; run the task again on it")
    return {"fresh": cmp["status"] == "identical", "default_branch": default_branch,
            "base_sha": c.base_sha, "head_sha": head, "ahead_by": int(cmp["ahead_by"] or 0)}


# What to do instead of sending a refused push again, by its kind.
REFUSED_NEXT = {
    "protected": "choose another branch name or another action, then approve again",
    "push_rejected": "choose another branch name or another action, then approve again",
    "branch_diverged": "choose a new branch name, or read the branch again for a fresh review "
                       "of where it is now, then approve again"}


# Returns: The PublishRefused classifying a failed push of ref: "branch_diverged" for a
#   non-fast-forward, "protected" for a branch rule (GitHub's GH006/GH013, a
#   ref the server will not update), "permission" for an authentication
#   refusal, "network" when the remote cannot be reached, else "push_rejected".
#   Each quotes the line of git's output that gives the reason (push_reason()).
# Inputs: default says ref is the default branch (a direct commit), whose way
#   forward is a feature branch and a pull request; a refused feature branch's
#   is another branch or action (REFUSED_NEXT).
def push_failed(out, ref: str, token: str | None, *, default: bool = False) -> PublishRefused:
    text = redact((out.stderr or "") + "\n" + (out.stdout or ""), token)
    low = text.lower()
    why = push_reason(text)[:200]
    if "non-fast-forward" in low or "fetch first" in low or "stale info" in low:
        return refuse(f"the branch {ref} on GitHub has commits the approved commit does not "
                       "contain; nothing was overwritten", "branch_diverged",
                       "publish to a feature branch and open a pull request" if default
                       else REFUSED_NEXT["branch_diverged"])
    if any(x in low for x in ("gh006", "gh013", "protected branch", "hidden ref",
                              "rule violation")):
        return refuse(f"GitHub's branch rules refused the push to {ref}: {why}",
                       "protected", "publish to a feature branch and open a pull request"
                       if default else "nothing was pushed; " + REFUSED_NEXT["protected"])
    if any(x in low for x in ("authentication failed", "permission to", "403", "denied to")):
        return refuse(f"GitHub refused the push to {ref}: {why}", "permission",
                       "use a token with Contents write access to this repository")
    if any(x in low for x in ("could not resolve", "unable to access", "timed out",
                              "connection", "does not appear to be a git repository",
                              "could not read from remote")):
        return refuse(f"could not reach GitHub to push {ref}: {why}", "network",
                       "check the network connection and retry; nothing is pushed twice")
    return refuse(f"GitHub refused the push to {ref}: {why}", "push_rejected",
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
