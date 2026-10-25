# harness/github/access.py
# Purpose: Reports what the connected GitHub credential can do with a selected repository.
# Used by: harness.ui.server.
#
# Five answers, kept apart because they are established differently:
#   * identity: who the token authenticates as (GET /user): verified.
#   * visibility: whether the repository is public or private (the API's own
#     field): verified.
#   * read / clone: verified only by a clone or fetch that just succeeded.
#   * push and pull-request creation: never tried before publish (no probe
#     commits or pull requests). For a classic token the API reports its
#     scopes, so with the scope present and the account's role allowing push
#     they are inferred; without the scope or the role they are missing. A
#     fine-grained token's permissions are not reported, so they are unknown
#     until publish tries. Branch rules, rulesets and the account's plan can
#     still refuse a push or a draft pull request.
# The account's role (the API's permissions) says what the account may do, not
# what the token may do.

from __future__ import annotations

from collections.abc import Sequence

# More than the harness uses. Reported, not acted on: narrowing a token is the
# owner's decision.
_BROADER = ("delete_repo", "admin:org", "admin:enterprise", "admin:repo_hook",
            "admin:org_hook", "admin:public_key", "admin:gpg_key", "workflow",
            "write:packages", "delete:packages", "codespace", "user", "gist")


# Returns: One capability entry {capability, status, basis}.
def _item(capability: str, status: str, basis: str) -> dict:
    return {"capability": capability, "status": status, "basis": basis}


# Builds the capability report for a selected repository. Reads nothing from
# the network: every input comes from the caller.
# Inputs: scopes None means a fine-grained token (or one whose scopes GitHub
#   does not report); role_push says the account's role allows pushing; cloned
#   says a clone or fetch with this token just succeeded.
# Returns: {"items": the five entries (status verified, inferred, missing or
#   unknown), "notes": a note when the token carries scopes broader than
#   needed (_BROADER)}.
def report(*, login: str, scopes: Sequence[str] | None, full_name: str, private: bool,
           role_push: bool, cloned: bool) -> dict:
    items = [
        _item("identity", "verified", f"GitHub authenticates this token as {login}"),
        _item("visibility", "verified",
              f"{full_name} is {'private' if private else 'public'} (GitHub API)"),
        _item("read / clone", "verified" if cloned else "unknown",
              "cloned and fetched just now with this token" if cloned
              else "not cloned yet"),
    ]
    rules = ("branch rules, rulesets and your plan can still refuse it; only publishing "
             "shows that")
    if scopes is None:
        for cap in ("push", "open a draft pull request"):
            items.append(_item(cap, "unknown",
                               "a fine-grained token's permissions are not reported by the "
                               "API; publish will show whether it has Contents and Pull "
                               f"requests write access here. {rules}"))
    else:
        scoped = "repo" in scopes or (not private and "public_repo" in scopes)
        needed = "`repo`" if private else "`repo` or `public_repo`"
        for cap in ("push", "open a draft pull request"):
            if not role_push:
                items.append(_item(cap, "missing",
                                   f"your account's role on {full_name} does not allow "
                                   "pushing"))
            elif not scoped:
                items.append(_item(cap, "missing",
                                   f"the token's scopes do not include {needed}"))
            else:
                items.append(_item(cap, "inferred",
                                   f"the token has the {needed.split(' or ')[0]} scope and "
                                   f"your role allows pushing; not tried. {rules}"))
    notes = []
    broader = [s for s in (scopes or ()) if s in _BROADER]
    if broader:
        notes.append("the token carries more than the harness uses ("
                     + ", ".join(broader) + "); the harness needs only `repo` "
                     "(`public_repo` for public repositories). Narrowing it is your call")
    return {"items": items, "notes": notes}
