# harness/github/publishing.py
# Purpose: The publishing rules of a host run's publishing (harness.host.publish) and its
#   pull request's card (harness.ui.run_finish): the refusal every publishing step raises,
#   whether the base branch still holds the run's base, the final commit's id and message,
#   why a push was refused, whether an open pull request is the run's own, the checks and
#   reviews on it, and the preconditions of a merge.
# Used by: harness.github.identity, harness.host.publish, harness.ui.run_finish; tests.
#
# This module imports only the GitHub client, git and the standard library.

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence

from harness.github.auth import redact
from harness.github.client import GitHubClient, GitHubError
from harness.platform import native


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
    return native.part("publishing").checks_of(list(runs), list(statuses), required)


# Returns: The reviews of a pull request by each reviewer's latest decision:
#   {"state": "approved" | "changes_requested" | "review_required" | "none" |
#   "unknown", "required", "approved", "changes_requested"}; required None is
#   unknown (GitHub did not show the rule).
def reviews_of(reviews: Sequence[dict], required: int | None) -> dict:
    return native.part("publishing").reviews_of(list(reviews), required)


# Returns: The merge preconditions of pull request pr for the approved head sha,
#   method (or "" when none chosen yet) and the repository's methods: a list of
#   {"name", "ok": True | False | None (unknown), "why", "kind"}; an unknown
#   checks, reviews or rules precondition also has "unknown" (its UNKNOWNS name)
#   and kind "precondition_unknown".
def preconditions(pr: dict, sha: str, method: str, methods: dict, checks: dict,
                  reviews: dict) -> list[dict]:
    return native.part("publishing").preconditions(pr, sha, method, methods, checks, reviews)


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


