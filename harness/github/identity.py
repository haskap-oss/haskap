# harness/github/identity.py
# Purpose: The one resolver and validator of the Git identity of every commit Haskap publishes: the connected, authorized GitHub account.
# Used by: harness.github.stages (authorizing and carrying out every Git operation, from the UI and `harness publish --authorization`), harness.ui.server (the Approve tab's commit author, the author of a run's empty base commit).
#
# The rules, for the final commit and for an empty repository's first commit alike:
#   * The identity is the connected GitHub account (resolve()): its name (else its
#     login), its public email when GitHub shows one and does not list it as unverified
#     or private, else its GitHub noreply address. No email is made up; no other source
#     (no git config, local or global, no environment, no generic identity) is read.
#   * An authorization binds the identity it was approved with. Carrying it out, the
#     connected account is read again and must be the same account with the same
#     identity (require()), before any commit is made or pushed.
#   * Author and committer are both set explicitly, for one git command only, in its
#     environment (commit_env()); no git config is written.
#   * Every commit made is read back from the commit object (commit_facts()) and its
#     author and committer checked against the identity (refuse_other_author()).

from __future__ import annotations

import re
from pathlib import Path

from harness.github.publishing import PublishRefused
from harness.runtime import host_git

# Where a commit's author email comes from (resolve()'s "source"), as the Approve tab
# says it.
EMAIL_SOURCES = {"public": "your public GitHub email", "noreply": "GitHub noreply address"}
_SHA = re.compile(r"[0-9a-f]{40}")


# Returns: The identity of the connected GitHub account viewer
#   (harness.github.client.Viewer): {"name" (its display name, else its login), "email",
#   "login", "id", "source"}. The email is the account's public email ("source" "public")
#   when GitHub shows one and does not list it as unverified or private (email_verified
#   not False), else GitHub's noreply address <id>+<login>@users.noreply.github.com
#   ("noreply"). "<", ">" and line breaks are removed. None when no identity can be told:
#   no account, or neither a public email nor an account id.
def resolve(viewer) -> dict | None:
    clean = lambda s: re.sub(r"[<>\r\n]", "", str(s or "")).strip()
    login = clean(getattr(viewer, "login", "") if viewer is not None else "")
    if not login:
        return None
    uid = getattr(viewer, "id", 0)
    uid = uid if isinstance(uid, int) and not isinstance(uid, bool) and uid > 0 else 0
    public = clean(getattr(viewer, "email", ""))
    if public and "@" in public and getattr(viewer, "email_verified", None) is not False:
        email, source = public, "public"
    elif uid:
        email, source = f"{uid}+{login}@users.noreply.github.com", "noreply"
    else:
        return None
    return {"name": clean(getattr(viewer, "name", "")) or login, "email": email,
            "login": login, "id": uid, "source": source}


# Returns: identity as git writes it: "Name <email>" ("" for None).
def author_of(identity: dict | None) -> str:
    return f"{identity['name']} <{identity['email']}>" if identity else ""


# Returns: identity in the Approve tab's words: "Name <email> (where the email is from)".
def words(identity: dict | None) -> str:
    if not identity:
        return ""
    src = EMAIL_SOURCES.get(str(identity.get("source") or ""), "")
    return author_of(identity) + (f" ({src})" if src else "")


# Returns: Whether identities a and b are the same GitHub account with the same author: the
#   same "Name <email>", the same login (case-insensitive) and the same account id when both
#   know it.
def same(a: dict | None, b: dict | None) -> bool:
    if not a or not b or author_of(a) != author_of(b):
        return False
    if str(a.get("login") or "").lower() != str(b.get("login") or "").lower():
        return False
    ia, ib = a.get("id") or 0, b.get("id") or 0
    return not (ia and ib and ia != ib)


# Returns: The PublishRefused for no commit identity: why, and how to connect GitHub.
def no_identity(why: str = "") -> PublishRefused:
    return PublishRefused("Haskap cannot tell who the commit is by: "
                          + (why or "no GitHub account is connected")
                          + ". The commit author is your GitHub account; no other author is "
                            "used", kind="no_identity",
                          recovery="connect GitHub in Haskap (Choose a repository, then Connect "
                                   "GitHub), then approve again")


# The validator every operation that makes or pushes a commit passes before it does: the
# connected account viewer, read now, must be the account the authorization was approved
# with (approved, its bound identity).
# Returns: The connected account's identity (resolve()).
# Errors: Raises PublishRefused "no_identity" when approved is None and no identity can be
#   told (why says why GitHub did not say), "identity_changed" when the connected account,
#   or its name or email, is not the approved one (nothing was made or pushed).
def require(approved: dict | None, viewer, *, why: str = "") -> dict:
    now = resolve(viewer)
    if approved is None:
        if now is None:
            raise no_identity(why)
        return now
    if not same(now, approved):
        raise PublishRefused(
            f"you approved the commit as {author_of(approved) or 'nobody'}, and GitHub is now "
            f"connected as {words(now) or 'no account'}; nothing was made or pushed",
            kind="identity_changed",
            recovery="approve again: the commit is then made as the connected account")
    return now


# Returns: The git environment of one commit by identity at when (a git date, such as
#   "@1700000000 +0000"): author and committer, name, email and date, all set explicitly,
#   so neither git config nor the inherited environment can name another.
def commit_env(identity: dict, when: str) -> dict[str, str]:
    return {"GIT_AUTHOR_NAME": identity["name"], "GIT_AUTHOR_EMAIL": identity["email"],
            "GIT_COMMITTER_NAME": identity["name"], "GIT_COMMITTER_EMAIL": identity["email"],
            "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when}


# Returns: The facts of commit sha in repo (a repository the harness owns), read from the
#   commit object: its sha, tree, parents, message, author and committer ("Name <email>",
#   without the time); {} when repo does not hold it.
def commit_facts(repo: Path, sha: str) -> dict:
    if not _SHA.fullmatch(sha or "") or not Path(repo).is_dir():
        return {}
    out = host_git.run(Path(repo), "cat-file", "commit", sha)
    if out.returncode:
        return {}
    head, _, message = out.stdout.partition("\n\n")
    lines = head.splitlines()
    # "author Name <email> 1700000000 +0000": the person, without the time.
    who = lambda kind: next((re.sub(r" \d+ [+-]\d{4}$", "", x[len(kind) + 1:])
                             for x in lines if x.startswith(kind + " ")), "")
    tree = next((x.split()[1] for x in lines if x.startswith("tree ")), "")
    return {"sha": sha, "tree": tree, "parents": [x.split()[1] for x in lines
                                                   if x.startswith("parent ")],
            "message": message, "author": who("author"), "committer": who("committer")}


# Refuses a commit (its facts, commit_facts()) whose author or committer is not identity.
# Errors: Raises PublishRefused "approval_mismatch" (nothing was pushed).
def refuse_other_author(facts: dict, identity: dict) -> None:
    want = author_of(identity)
    if not want or facts.get("author") != want or facts.get("committer") != want:
        sha = str(facts.get("sha") or "")[:12]
        raise PublishRefused(f"commit {sha} names {facts.get('author') or 'no author'} as its "
                             f"author and {facts.get('committer') or 'no committer'} as its "
                             f"committer, not {want or 'the connected account'}",
                             kind="approval_mismatch", recovery="approve the commit again")


# Refuses an empty repository's first commit (its facts, commit_facts()) unless it is the
# empty base by identity (harness.runtime.repo_copy.empty_base_commit): the empty tree, no
# parent, the message "Initial commit", author and committer identity.
# Errors: Raises PublishRefused "approval_mismatch" (nothing was pushed).
def refuse_other_initial(facts: dict, identity: dict) -> None:
    from harness.runtime.repo_copy import EMPTY_TREE, INITIAL_MESSAGE

    if (facts.get("tree") != EMPTY_TREE or facts.get("parents") != []
            or facts.get("message") != INITIAL_MESSAGE + "\n"):
        raise PublishRefused(f"commit {str(facts.get('sha') or '')[:12]} is not an empty "
                             "repository's first commit (no files, no parent, \"Initial "
                             "commit\")", kind="approval_mismatch",
                             recovery="approve the operation again")
    refuse_other_author(facts, identity)
