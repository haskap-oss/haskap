# harness/github/person.py
# Purpose: Who the person is, for a commit Haskap makes in their own repository: the connected
#   GitHub account, else their git configuration, else their account on this computer. Never Haskap.
# Used by: harness.github.client (remembers the account), harness.host.checks, harness.host.cli,
#   harness.runtime.greenfield, harness.ui.server; adapters.qwen_code_adapter.github,
#   adapters.hermes_agent_adapter.runner and harness.entries.packs (whose project's own git pushes with the person's account); tests.
#
# In this order (of()):
#   1. the connected GitHub account, as harness.github.identity.resolve gives it: remembered from
#      the last time GitHub said whose the connection is, else asked once now. Without an answer
#      the next one is used, so no commit waits for the network;
#   2. git's own answer in the repository: GIT_AUTHOR_NAME and GIT_AUTHOR_EMAIL, then the
#      repository's configuration, then the person's;
#   3. the name of their account on this computer, at localhost (no computer's name is written).
#   A name or an email one of these does not have comes from the next.
#
# The identity is given to one git command (harness.github.identity.commit_env) and never written to
# a git configuration. What is published is not decided here: harness.host.publish asks GitHub again.
#
# The remembered account is kept beside the token (harness.github.auth.identity_path), in the
# settings folder no sandbox shows, with a fingerprint of the token it belongs to. Connecting and
# disconnecting GitHub delete it, and it is not used for another token.

from __future__ import annotations

import contextlib
import functools
import getpass
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

from harness.github import auth
from harness.runtime import host_git, private_json
from harness.runtime.credentials import exported
from harness.runtime.run_env import subprocess_env

# What Haskap wrote to the git configuration of the projects it created, before it signed as the person.
OLD = {"user.name": "haskap harness", "user.email": "harness@localhost"}
# How long GitHub is given to say whose the connection is, when nothing is remembered.
READ_SECONDS = 10
# The repository this process works on, for of() with none named (work_on): a run's process has one.
_project: Path | None = None
# git's variables of a commit's author and committer, and which part of an identity each holds.
VARIABLES = {"GIT_AUTHOR_NAME": "name", "GIT_AUTHOR_EMAIL": "email",
             "GIT_COMMITTER_NAME": "name", "GIT_COMMITTER_EMAIL": "email"}
# Where a person's own configuration is, when they moved it.
_CONFIG_PLACES = ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG_NOSYSTEM")


# Returns: What tells one token from another, without holding it.
def _fingerprint(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()[:16]


# ------------------------------------------------------------------ the connected account

# Remembers whose the connection of ``token`` is: ``viewer``, as GitHub just said.
# Side effects: writes harness.github.auth.identity_path (0600) when it says something else.
def remember(viewer, token: str) -> None:
    from harness.github import identity
    from harness.paths import RealDataRefused

    who = identity.resolve(viewer)
    if who is None or auth.disconnected() is not None:
        return
    rec = {**who, "token": _fingerprint(token),
           "exported": (exported(auth.ENV_NAME) or "").strip() == token}
    if rec != _kept():
        # (A commit's author is no reason for a read of GitHub to fail.)
        with contextlib.suppress(OSError, RealDataRefused):
            private_json.write_json(auth.identity_path(), rec)


# Returns: The record remember() wrote, or None.
def _kept() -> dict | None:
    try:
        rec = json.loads(auth.identity_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    ok = isinstance(rec, dict) and all(isinstance(rec.get(k), str) and rec[k] for k in ("name", "email"))
    return rec if ok else None


# Returns: The identity of the connected GitHub account, or None: not connected, or nothing is
#   remembered of it and GitHub does not answer.
def account() -> dict | None:
    from harness.github import identity
    from harness.github.client import GitHubClient, GitHubError, urllib_transport

    try:
        token, source = auth.load_token()
    except auth.TokenPlacementError:
        return None
    rec = _kept()
    # (A run's process is not given a token that was exported to the page's server.)
    mine = rec and (rec.get("token") == _fingerprint(token) if token
                    else source == "none" and rec.get("exported") is True)
    if mine:
        return {k: rec.get(k) for k in ("name", "email", "login", "id", "source")}
    if not token:
        return None

    def no_wait(_seconds: float) -> None:
        raise GitHubError("GitHub asks to wait", kind="rate_limit")

    client = GitHubClient(token, live=True, transport=functools.partial(urllib_transport, timeout=READ_SECONDS))
    client.sleep = no_wait
    try:
        return identity.resolve(client.viewer())
    except Exception:  # noqa: BLE001 - whatever GitHub answers, the person has a name without it
        return None


# ------------------------------------------------------------------ this computer

# Returns: What git says ``key`` is in ``repo`` (its configuration, then the person's), or "". What
#   Haskap itself once wrote there is no answer. Only reads.
def _configured(key: str, repo: Path | None) -> str:
    env = {k: v for k, v in subprocess_env().items() if not k.startswith("GIT_") or k in _CONFIG_PLACES}
    at = repo if repo is not None and Path(repo).is_dir() else Path.home()
    try:
        got = subprocess.run([host_git.git_binary(), "-C", str(at), "config", "--get-all", key],
                             capture_output=True, text=True, encoding="utf-8", errors="replace",
                             timeout=30, check=False, env=env)
    except (OSError, subprocess.SubprocessError, host_git.GitUnsafe):
        return ""
    # (The last one counts: git lists the repository's own after the person's.)
    return next((v for v in reversed(got.stdout.splitlines()) if v.strip() and v != OLD[key]), "")


# Returns: (the name of the person's account on this computer, its login name).
def _computer_account() -> tuple[str, str]:
    from harness.runtime import desktop_host

    full = ""
    try:
        login = getpass.getuser()
        if sys.platform != "win32":
            import pwd

            me = pwd.getpwuid(os.getuid())
            login, full = me.pw_name, me.pw_gecos.split(",")[0]
    except (OSError, KeyError, ImportError):
        login = ""
    if not login or desktop_host.kind() == "container":
        # (The desktop app's container has one account, and it is Haskap's.)
        return "Owner", "owner"
    return full, login


# Says which repository of the person's this process works on (None: none).
def work_on(repo: Path | str | None) -> None:
    global _project
    _project = Path(repo) if repo else None


# Returns: Who the person is, for a commit in ``repo`` (None: the one of work_on, if any): {"name", "email",
#   "source" ("github", "git" or "computer": where the name is from)}.
def of(repo: Path | str | None = None) -> dict:
    from harness.github.identity import clean

    who = account()
    if who is not None:
        return {"name": who["name"], "email": who["email"], "source": "github"}
    at = Path(repo) if repo else _project
    name = clean(os.environ.get("GIT_AUTHOR_NAME") or _configured("user.name", at))
    email = clean(os.environ.get("GIT_AUTHOR_EMAIL") or _configured("user.email", at))
    source = "git" if name else "computer"
    if not name or not email:
        full, login = _computer_account()
        name = name or clean(full) or clean(login) or "Owner"
        email = email or f"{clean(login).replace(' ', '.') or 'owner'}@localhost"
    return {"name": name, "email": email, "source": source}


# ------------------------------------------------------------------ what Haskap once wrote

# Takes out of ``repo``'s git configuration the name and the email Haskap once wrote there (OLD),
# each only where it is exactly that; everything else in it stays.
# Returns: Whether anything was taken out. A configuration that cannot be read or written is left.
def drop_old(repo: Path | str) -> bool:
    from harness.runtime import confine_check, git_ops

    try:
        git_dir = git_ops.copy_git_dir(Path(repo))
        text = (git_dir / "config").read_text(encoding="utf-8", errors="replace")
        if not any(v in text for v in OLD.values()):
            return False
        done = [host_git.run_confined(repo, "config", "--local", "--fixed-value", "--unset-all", key, value,
                                      writable=(git_dir,), persons=True).returncode == 0 for key, value in OLD.items()]
    except (OSError, subprocess.SubprocessError, host_git.GitError, host_git.GitUnsafe,
            confine_check.ConfinementRefused):
        return False
    return any(done)


# Returns: git's variables that make what is committed under them the person's (of()), for a project
#   whose own git pushes with their account.
def variables(repo: Path | str | None = None) -> dict[str, str]:
    who = of(repo)
    return {name: who[part] for name, part in VARIABLES.items()}
