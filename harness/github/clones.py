# harness/github/clones.py
# Purpose: Keeps one managed local clone per GitHub repository.
# Used by: harness.ui.server.
#
# Selecting a repository in the UI puts a clone under
# <data root>/clones/<owner>/<name> (harness.paths) and points runs at it. The
# clone is the origin of a run's working copy, so the commit a run starts from
# is whatever the clone's default branch holds. So selecting an existing clone
# fetches and fast-forwards it every time (checking out the default branch
# first when another is checked out), and anything that makes that unsafe
# (local edits, diverged history, an origin pointing elsewhere, a failed
# checkout) stops with a GitHubError saying what to do, rather than being
# overwritten.
#
# These clones are the harness's own; runs work in their working copies, not
# here, so a local edit here was made by hand.

from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

from harness.github.auth import StaleToken, git_auth_env, redact, require_current
from harness.github.client import GitHubError, disconnected_error
from harness.github.remote import GITHUB_WEB, git_url, is_full_name, origin_url
from harness.paths import clones_root
from harness.runtime import file_lock, host_git


# Runs git in cwd through harness.runtime.host_git (never with the clone's own
# PATH: a committed .venv/bin/git would be the git run), with token, when
# given, only in the child's environment (auth.git_auth_env()).
# Inputs: live means token is the connection's and is checked to still be
#   current before git runs.
# Returns: The CompletedProcess.
# Errors: Raises GitHubError (kind "disconnected") when a live token is stale.
def _git(cwd: Path, *args: str, token: str | None = None,
         timeout: int = 600, live: bool = False) -> subprocess.CompletedProcess:
    # Never `cwd=` plus subprocess_env(cwd=...): the clone holds whatever the
    # repository commits, and a committed .venv/bin/git would be the git run.
    if token and live:
        # The connection's token, read before this clone or fetch started:
        # still the connected one, or git is not run with it.
        try:
            require_current(token)
        except StaleToken as exc:
            raise disconnected_error(str(exc)) from None
    return host_git.run(cwd, *args, extra_env=git_auth_env(token) if token else None,
                        timeout=timeout)


# Returns: A GitHubError (kind "git") with git's last output line, the token
#   redacted, and the given recovery.
def _fail(what: str, proc: subprocess.CompletedProcess, token: str | None,
          recovery: str) -> GitHubError:
    detail = redact((proc.stderr or proc.stdout or "").strip().splitlines()[-1:][0]
                    if (proc.stderr or proc.stdout).strip() else "", token)
    return GitHubError(f"{what}: {detail}" if detail else what, kind="git", recovery=recovery)


# Turns a failed git clone or fetch into a GitHubError, keyed on the messages
# git and GitHub return (not found, SSO, authentication, permission, empty
# repository, network), with the smallest fix. The detail keeps git's last
# line with the token redacted; the URL carries no credential.
# Returns: The GitHubError (kind config, not_found, sso, auth, permission,
#   empty, network or git).
def explain(action: str, full_name: str, branch: str, url: str,
            proc: subprocess.CompletedProcess, token: str | None) -> GitHubError:
    text = redact((proc.stderr or proc.stdout or "").strip(), token)
    last = text.splitlines()[-1] if text else ""
    low = text.lower()
    what = f"could not {action} {full_name}"

    # Returns: A GitHubError with git's last line appended to message.
    def err(message: str, kind: str, recovery: str) -> GitHubError:
        return GitHubError(f"{message} (git: {last})" if last else message,
                           kind=kind, recovery=recovery)

    if not url.startswith(("https://", "file://")):
        return err(f"{what}: the harness built a clone address that is not a GitHub URL "
                   f"({url}): a fault in the harness, not in your token or access",
                   "config", "nothing to change on GitHub; report this")
    if "repository not found" in low:
        return err(f"{what}: GitHub answered that it does not exist or that this token "
                   "cannot read it (GitHub gives the same answer for both)", "not_found",
                   "check the token can read this repository: a classic token needs the "
                   "`repo` scope for a private repository; a fine-grained token needs this "
                   "repository selected with Contents: read")
    if "saml" in low or " sso" in low:
        return err(f"{what}: the organisation requires single sign-on for this token",
                   "sso", "authorise the token for the organisation's SSO in GitHub's token "
                          "settings, then select the repository again")
    if ("authentication failed" in low or "could not read username" in low
            or "invalid username or password" in low or "error: 401" in low):
        return err(f"{what}: GitHub did not accept the credential for git", "auth",
                   "reconnect GitHub with a valid token")
    if "error: 403" in low or ("permission to" in low and "denied" in low):
        return err(f"{what}: GitHub refused git access to it", "permission",
                   "the token can list the repository but not read its contents; give it "
                   "read access to this repository's contents")
    if f"remote branch {branch.lower()} not found" in low or "empty repository" in low:
        return err(f"{what}: it has no `{branch}` branch to clone (it may be empty)", "empty",
                   f"push an initial commit to `{branch}`, then select it again")
    if any(s in low for s in ("could not resolve host", "failed to connect", "timed out",
                              "connection refused", "network is unreachable",
                              "ssl", "unable to access")):
        return err(f"{what}: git could not reach GitHub", "network",
                   "check the network connection (and any proxy), then select it again")
    return err(what, "git", "the message above is git's own; nothing more specific is known")


# Returns: True when `git ls-remote` succeeds and lists no refs (a repository
#   with no commits).
def _remote_is_empty(cwd: Path, url: str, token: str | None, live: bool = False) -> bool:
    out = _git(cwd, "ls-remote", url, token=token, live=live)
    return out.returncode == 0 and not out.stdout.strip()


# Makes or updates the managed clone of full_name on default_branch.
# Inputs: live means token is the connection's, checked before every git
#   command that carries it; git_base lets tests stand in a local repository.
# Returns: The clone's path.
# Errors: Raises GitHubError: kind "input" for an invalid name, "config" for a
#   bad base URL, explain()'s kinds for a failed clone or fetch, "clone_state"
#   for a directory that is not a git repository, a clone of another origin,
#   local changes, or local commits on a branch GitHub lacks, and "git" for a
#   failed checkout or fast-forward.
# Side effects: A new clone is made in a temporary directory beside its
#   destination and renamed into place (an empty repository is cloned with its
#   unborn branch named default_branch); an existing one is fetched with
#   --prune, switched to default_branch and fast-forwarded. Network through
#   git.
def ensure_clone(full_name: str, default_branch: str, *, token: str | None,
                 root: Path | None = None, git_base: str = GITHUB_WEB,
                 live: bool = False) -> Path:
    if not is_full_name(full_name):
        raise GitHubError(f"not a repository name: {full_name!r}", kind="input")
    root = Path(root or clones_root())
    dest = root / full_name
    try:
        url = git_url(full_name, base=git_base)
    except ValueError as exc:
        raise GitHubError(f"could not clone {full_name}: {exc}: a fault in the harness, "
                          "not in your token or access", kind="config",
                          recovery="nothing to change on GitHub; report this") from None

    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        # Clone beside the destination and rename, so an interrupted clone
        # never leaves a half-populated directory that the next selection
        # would mistake for a clone.
        tmp = Path(tempfile.mkdtemp(prefix=f".{dest.name}-", dir=dest.parent))
        try:
            proc = _git(dest.parent, "clone", "--quiet", "--origin", "origin",
                        "--branch", default_branch, url, str(tmp / "repo"), token=token,
                        live=live)
            if proc.returncode != 0 and _remote_is_empty(dest.parent, url, token, live):
                # An empty repository has no branch to name. Cloned as it is,
                # with its unborn branch given the default branch's name.
                file_lock.rmtree(tmp / "repo", ignore_errors=True)
                proc = _git(dest.parent, "clone", "--quiet", "--origin", "origin",
                            url, str(tmp / "repo"), token=token, live=live)
                if proc.returncode == 0:
                    _git(tmp / "repo", "symbolic-ref", "HEAD", f"refs/heads/{default_branch}")
            if proc.returncode != 0:
                raise explain("clone", full_name, default_branch, url, proc, token)
            os.replace(tmp / "repo", dest)
        finally:
            file_lock.rmtree(tmp, ignore_errors=True)
        return dest

    if not (dest / ".git").exists():
        raise GitHubError(f"{dest} exists and is not a git repository", kind="clone_state",
                          recovery=f"move or delete {dest}, then select the repository again")
    if origin_url(dest) != url:
        raise GitHubError(f"{dest} is a clone of something else ({origin_url(dest)})",
                          kind="clone_state",
                          recovery=f"move or delete {dest}, then select the repository again")
    status = _git(dest, "status", "--porcelain", "--untracked-files=normal")
    if status.stdout.strip():
        raise GitHubError(f"{dest} has local changes, so it cannot be updated safely",
                          kind="clone_state",
                          recovery=f"commit, stash or discard them in {dest} (it is a clone "
                                   "the harness manages; runs never edit it), then select "
                                   "the repository again")
    fetch = _git(dest, "fetch", "--quiet", "--prune", "origin", token=token, live=live)
    if fetch.returncode != 0:
        raise explain("fetch", full_name, default_branch, url, fetch, token)
    if _git(dest, "rev-parse", "--verify", "--quiet", f"origin/{default_branch}").returncode:
        # Still empty on GitHub: nothing to update. The local clone must be
        # empty too; one with commits GitHub lacks is not the harness's to fix.
        if _git(dest, "rev-parse", "--verify", "--quiet", "HEAD").returncode:
            return dest
        raise GitHubError(f"{full_name} has no {default_branch} on GitHub, but {dest} has commits",
                          kind="clone_state",
                          recovery=f"push them from {dest}, or move {dest} away and select again")
    head = _git(dest, "symbolic-ref", "--quiet", "--short", "HEAD").stdout.strip()
    if head != default_branch:
        checkout = _git(dest, "checkout", "--quiet", default_branch)
        if checkout.returncode != 0:
            checkout = _git(dest, "checkout", "--quiet", "-b", default_branch,
                            f"origin/{default_branch}")
        if checkout.returncode != 0:
            raise _fail(f"could not check out {default_branch} in {dest}", checkout, token,
                        f"check out {default_branch} in {dest} by hand, then select again")
    ff = _git(dest, "merge", "--quiet", "--ff-only", f"origin/{default_branch}")
    if ff.returncode != 0:
        raise _fail(f"{dest} has commits on {default_branch} that GitHub does not", ff, token,
                    f"push or reset them in {dest}; the harness will not discard them")
    return dest
