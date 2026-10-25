# harness/github/cleanroom.py
# Purpose: Runs git on an agent-writable repository from a separate clean copy.
# Used by: harness.github.publish, harness.github.stages, harness.decide.criterion_checks.
#
# The working copy is where builders work, so it is writable inside the agent
# sandbox. Running git in it from outside the sandbox (as the UI does to show
# the diff and `harness publish` does to push) would give agents three ways to
# run code on the host, the last two with the token in reach:
#   * a .venv/bin/git in the copy, which subprocess_env(cwd=copy) would put
#     first on PATH;
#   * hooks in the copy's .git/hooks (pre-push runs during a push);
#   * repository config (core.fsmonitor, diff.external, textconv drivers,
#     core.sshCommand, credential.helper): each runs a command, and a diff
#     driver can also change the diff the person is shown.
#
# So these processes never run git in the copy. They create a temporary bare
# repository of their own, fetch the candidate branch into it, and read the
# diff and push from there. What makes that safe:
#   * The source is constrained. copy_path must be absolute (so git takes it
#     as a local path, never an option like --upload-pack= or a URL or ext::
#     transport) and is passed after --end-of-options; publish.candidate_of()
#     has already required it to be under the copy root. The branch must pass
#     `git check-ref-format`, so the refspec is one ref.
#   * The fetch still runs git-upload-pack against the copy, which reads the
#     copy's config. upload-pack takes no hook or command from a repository's
#     own config (uploadpack.packObjectsHook is honoured only from user or
#     system config); tests/security/test_git_boundary.py and related tests
#     plant such traps.
#   * The clean room is the harness's own: created by mkdtemp (0700) in the
#     host's temporary directory (/tmp unless TMPDIR names another; agents get
#     a private /tmp), and removed on exit. Git runs through
#     harness.runtime.host_git: the harness's own binary, with hooks,
#     fsmonitor, external diff, credential helpers and ssh command pinned off,
#     and inherited GIT_* redirections removed.
#   * What is fetched is pinned. The tip is read back by rev-parse in the
#     room; the stages refuse unless it equals the commit the approver named,
#     and compute the diff from that object id in the same room. They copy the
#     candidate from the room into their own commit store and push the final
#     commit from there. A branch that moves later cannot change what is
#     pushed, because the room holds its own copy of the objects from the
#     moment of the fetch.

from __future__ import annotations

import contextlib
import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from pathlib import Path

from harness.runtime import host_git
from harness.runtime.host_git import DIFF_FLAGS, SAFE_CONFIG  # noqa: F401 - re-exported


# Returns: host_git.run()'s CompletedProcess for git in repo (a clean room),
#   with the safe settings pinned.
def git(repo: Path, *args: str, extra_env: dict[str, str] | None = None,
        timeout: int = 300) -> subprocess.CompletedProcess:
    return host_git.run(repo, *args, extra_env=extra_env, timeout=timeout)


# The branch or its commit is not in the working copy (pruned, or never made).
class MissingCandidate(RuntimeError):
    pass


# Fetches branch from copy_path into a new temporary bare repository as
# refs/candidate/tip.
# Returns: A context manager yielding (room path, tip commit sha); the room is
#   removed on exit.
# Errors: Raises ValueError for a relative path or a branch name git
#   check-ref-format refuses; MissingCandidate when the fetch fails or the tip
#   is not a commit; RuntimeError when the bare repository cannot be created.
@contextlib.contextmanager
def cleanroom(copy_path: Path, branch: str) -> Iterator[tuple[Path, str]]:
    # An absolute path is a local-transport source and can never be read as an
    # option (`--upload-pack=...`) or a URL (`ext::`, `ssh://`); the refspec
    # is built from a name `git check-ref-format` accepts.
    if not copy_path.is_absolute():
        raise ValueError(f"not an absolute path: {copy_path}")
    if host_git.run(copy_path.anchor, "check-ref-format", f"refs/heads/{branch}",
                    timeout=30).returncode != 0:
        raise ValueError(f"not a branch name: {branch!r}")
    room = Path(tempfile.mkdtemp(prefix="haskap-cleanroom-"))
    try:
        init = git(room, "init", "-q", "--bare")
        if init.returncode != 0:
            raise RuntimeError(f"could not create a clean repository: {init.stderr.strip()}")
        fetch = git(room, "fetch", "--quiet", "--no-tags", "--no-recurse-submodules",
                    "--no-write-fetch-head", "--end-of-options", str(copy_path),
                    f"+refs/heads/{branch}:refs/candidate/tip")
        if fetch.returncode != 0:
            raise MissingCandidate(fetch.stderr.strip() or f"no branch {branch}")
        tip = git(room, "rev-parse", "--verify", "--quiet", "refs/candidate/tip^{commit}")
        if tip.returncode != 0:
            raise MissingCandidate(f"no commit at {branch}")
        yield room, tip.stdout.strip()
    finally:
        shutil.rmtree(room, ignore_errors=True)
