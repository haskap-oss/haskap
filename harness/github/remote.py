# harness/github/remote.py
# Purpose: Finds which GitHub repository a checkout belongs to, and the URLs git uses.
# Used by: harness.cli, harness.ui.server, harness.github.publish, harness.github.stages,
#   harness.github.clones, scripts.trial.seed_disposable_repo.
#
# Deterministic and offline apart from reading the origin URL with git. The
# parsing accepts the forms `git remote get-url` returns for GitHub (HTTPS with
# or without .git or credentials, git@github.com:owner/name,
# ssh://git@github.com/owner/name) and refuses anything else rather than
# guessing an owner from a path.

from __future__ import annotations

import re
from pathlib import Path

from harness.runtime import host_git

GITHUB_WEB = "https://github.com"

_NAME = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})"
_REPO = r"[A-Za-z0-9._-]+"
_FORMS = (
    re.compile(rf"^https://(?:[^@/]+@)?github\.com/({_NAME})/({_REPO}?)(?:\.git)?/?$"),
    re.compile(rf"^git@github\.com:({_NAME})/({_REPO}?)(?:\.git)?$"),
    re.compile(rf"^ssh://git@github\.com(?::\d+)?/({_NAME})/({_REPO}?)(?:\.git)?/?$"),
)
FULL_NAME = re.compile(rf"^{_NAME}/{_REPO}$")


# Returns: "owner/name" for a GitHub remote URL in one of _FORMS, or None (also
#   for a name of "", "." or "..").
def parse(url: str) -> str | None:
    url = (url or "").strip()
    for form in _FORMS:
        m = form.match(url)
        if m and m.group(2) not in ("", ".", ".."):
            return f"{m.group(1)}/{m.group(2)}"
    return None


# Returns: True when value is a safe "owner/name" (FULL_NAME, no "..").
def is_full_name(value: str) -> bool:
    return bool(FULL_NAME.match(value or "")) and ".." not in value


# Returns: The checkout's origin URL (through harness.runtime.host_git), or
#   None when git reports none.
def origin_url(checkout: Path) -> str | None:
    out = host_git.run(checkout, "remote", "get-url", "origin", timeout=30)
    return out.stdout.strip() if out.returncode == 0 else None


# Returns: The "owner/name" a local checkout's origin points at, or None.
#   With a non-default base (a test's local stand-in for GitHub), an origin
#   under that base is read back the way git_url() wrote it.
def repo_of(checkout: Path, *, base: str = GITHUB_WEB) -> str | None:
    url = origin_url(checkout)
    if not url:
        return None
    if base != GITHUB_WEB:
        prefix = base.rstrip("/") + "/"
        if url.startswith(prefix) and url.endswith(".git"):
            name = url[len(prefix):-len(".git")]
            return name if is_full_name(name) else None
    return parse(url)


# Returns: The "owner/name" of the GitHub repository a checkout comes from: its origin as
#   repo_of() reads it, or a clone Haskap manages (harness.github.clones: <root>/<owner>/<name>
#   whose origin is <git base>/<owner>/<name>.git); None otherwise.
def github_name_of(checkout: Path) -> str | None:
    name = repo_of(checkout)
    if name:
        return name
    path = Path(checkout).resolve()
    full = f"{path.parent.name}/{path.name}"
    url = origin_url(checkout) or ""
    return full if is_full_name(full) and url.endswith(f"/{full}.git") else None


# Returns: The URL git clones from and pushes to: <base>/<owner/name>.git.
#   base is overridable so tests can stand a local bare repository in.
# Errors: Raises ValueError for an invalid name, or a base that is neither
#   https:// nor file://.
def git_url(full_name: str, *, base: str = GITHUB_WEB) -> str:
    if not is_full_name(full_name):
        raise ValueError(f"not a repository name: {full_name!r}")
    # A base that is not a URL would make a local path ("/owner/name.git"),
    # which git reports as "repository does not exist" for every repository.
    # Only GitHub's HTTPS form, or a file:// stand-in.
    if not base.startswith(("https://", "file://")):
        raise ValueError(f"not a git base URL: {base!r}")
    return f"{base.rstrip('/')}/{full_name}.git"
