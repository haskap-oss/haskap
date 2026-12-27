# harness/github/auth.py
# Purpose: Stores the GitHub token and gives it to git without putting it in an argv.
# Used by: dev.tools.trial.seed_disposable_repo, harness.cli, harness.github.client,
#   harness.github.clones, harness.github.publishing, and 6 other modules; tests.
#
# The token is a credential like the provider keys and follows the same rules:
# never in a command line (ps shows those to every user), never in an error
# message, a log line or an audit event, and never in the environment of an
# agent or a run. A host child gets it only in its environment: git through
# GIT_CONFIG_* entries (git_auth_env()), and the publish child as GITHUB_TOKEN
# when the UI's own token came from an exported GITHUB_TOKEN
# (harness.ui.server).
#
# Stored in harness.paths.token_path() (<checkout>/haskap-data/config/github-token
# by default), mode 0600 in a 0700 directory, written atomically. A
# GITHUB_TOKEN exported into this process takes precedence over the file. A
# publishing credential found in a dotenv file the sandbox can read blocks every
# token use (load_token()). The UI writes the file only through save_token()
# and deletes it only through forget_token().

from __future__ import annotations

import base64
import json
import os
import tempfile
from pathlib import Path

from harness.paths import guard_write, token_path
from harness.runtime import file_lock
from harness.runtime.credentials import (
    credentials_in_sandbox_files,
    exported,
)
from harness.runtime.credentials import (
    dotenv_files_in as sandbox_visible_env_files_in,
)

ENV_NAME = "GITHUB_TOKEN"


# A publishing credential sits where the agent sandbox can read it.
class TokenPlacementError(RuntimeError):
    pass


# Finds the GitHub token to use.
# Returns: (token, source): source "env" (exported into this process), "file"
#   (the token file), "disconnected" (the person disconnected GitHub; token
#   None even when one is exported) or "none".
# Errors: Raises TokenPlacementError when any sandbox-visible dotenv file
#   (harness.runtime.credentials.credentials_in_sandbox_files()) sets a
#   publishing variable or holds a token-shaped value, or when a managed
#   clone's dotenv file contains the token in use: agents could have copied
#   it, so no token is used until it is moved.
def load_token() -> tuple[str | None, str]:
    found = credentials_in_sandbox_files()
    if found:
        raise TokenPlacementError(
            "; ".join(found) + ". Agents can read that file inside the sandbox. Remove the "
            "line, revoke that token on GitHub, and connect a new one from the UI (it is "
            "stored outside the sandbox)")
    # Disconnected from the UI: no token at all (not the file, which was
    # deleted, and not an exported GITHUB_TOKEN either) until the person
    # connects again.
    if disconnected() is not None:
        return None, "disconnected"
    # Exported, wherever the process has moved it: the CLI takes credentials
    # out of os.environ into the store at startup, so reading os.environ
    # alone would find nothing.
    env = exported(ENV_NAME)
    if env and env.strip():
        token, source = env.strip(), "env"
    else:
        try:
            text = token_path().read_text(encoding="utf-8").strip()
        except OSError:
            return None, "none"
        token, source = (text or None), ("file" if text else "none")
    if token:
        leaked = _token_in_clones(token)
        if leaked:
            raise TokenPlacementError(
                f"{leaked} holds the token in use. Managed clones are readable inside the "
                "sandbox. Remove it there, revoke that token on GitHub, and connect a new "
                "one from the UI")
    return token, source


# Returns: The path of a dotenv file in a managed clone that contains this
#   exact token, or None. Other token-shaped strings in a repository do not
#   count.
def _token_in_clones(token: str) -> str | None:
    from harness.paths import clones_root

    root = clones_root()
    if not root.is_dir():
        return None
    for repo in (p for owner in root.iterdir() if owner.is_dir() for p in owner.iterdir()):
        for f in sandbox_visible_env_files_in(repo):
            try:
                if token in f.read_text(encoding="utf-8", errors="replace"):
                    return str(f)
            except OSError:
                continue
    return None


# Returns: True when the stripped token is 20 to 255 characters with no
#   whitespace (a shape check only; the API is the real check).
def looks_like_token(token: str) -> bool:
    t = token.strip()
    return 20 <= len(t) <= 255 and not any(c.isspace() for c in t)


# Writes the token file (0600, atomic, 0700 directory) and removes the
# disconnection marker and the account remembered for the token before.
# Returns: The path written.
# Errors: Raises ValueError when the token fails looks_like_token();
#   harness.paths.RealDataRefused under a test, before anything is written, when
#   the token file is outside the test's own root.
def save_token(token: str) -> Path:
    token = token.strip()
    if not looks_like_token(token):
        raise ValueError("that does not look like a GitHub token")
    p = token_path()
    guard_write(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(p.parent, 0o700)
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".github-token-")
    try:
        file_lock.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(token + "\n")
        file_lock.replace(tmp, p)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    # (Whose the new token is, GitHub says when it is next asked: harness.github.person.)
    identity_path().unlink(missing_ok=True)
    # Connecting again is what ends a disconnection.
    _marker_path().unlink(missing_ok=True)
    return p


# Returns: The disconnection marker beside the token file (hidden from the
#   sandbox with it). While it exists, no token (file or exported) is used.
def _marker_path() -> Path:
    return token_path().with_name("github-disconnected")


# Returns: Where the connected account's name and email are remembered (harness.github.person),
#   beside the token file and hidden from the sandbox with it.
def identity_path() -> Path:
    return token_path().with_name("github-identity.json")


# Returns: The marker's JSON object ({"at": ...}) when the person disconnected
#   GitHub and has not connected since; {} when it is not JSON; {"at": ""} when
#   it cannot be read or holds JSON that is not an object; None when there is no
#   marker. Any answer but None means disconnected.
def disconnected() -> dict | None:
    p = _marker_path()
    try:
        text = p.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError:
        return {"at": ""}  # there but unreadable: still disconnected
    try:
        data = json.loads(text)
    except ValueError:
        data = {}
    return data if isinstance(data, dict) else {"at": ""}


# Disconnects GitHub: deletes the token file and the remembered account, and writes the disconnection
# marker (0600, atomic), so an exported GITHUB_TOKEN is not used either until
# the person connects again. Holders of the old token stop at their next
# require_current() check. The token is not revoked on GitHub (the documented
# revocation endpoint is for exposed credentials the caller does not own);
# the page links to GitHub's settings for that.
# Returns: True when a token was in use (or a misplaced one was found).
# Errors: harness.paths.RealDataRefused as save_token, before anything changes.
def forget_token() -> bool:
    try:
        had = load_token()[0] is not None
    except TokenPlacementError:
        had = True
    p = token_path()
    guard_write(p)
    if p.exists():
        p.unlink()
        had = True
    identity_path().unlink(missing_ok=True)
    from datetime import UTC, datetime

    marker = _marker_path()
    marker.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=marker.parent, prefix=".github-disconnected-")
    try:
        file_lock.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"at": datetime.now(UTC).isoformat(timespec="seconds")}))
        file_lock.replace(tmp, marker)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return had


# A token read earlier is no longer the connected one.
class StaleToken(RuntimeError):
    pass


# Refuses a token read earlier unless it is still the connected one. Called
# right before a token leaves this process (a live client's request, a clone
# or fetch, the publish child between steps), so a disconnection stops the next
# request.
# Errors: Raises StaleToken when GitHub is disconnected, a token placement
#   problem is found, or the connected token differs (hmac.compare_digest).
def require_current(token: str) -> None:
    import hmac

    try:
        current, _ = load_token()
    except TokenPlacementError as exc:
        raise StaleToken(f"the GitHub token is no longer usable: {exc}") from None
    if not current or not token or not hmac.compare_digest(current.encode(), token.encode()):
        raise StaleToken("GitHub was disconnected in Haskap after this started"
                         if not current else
                         "a different GitHub token was connected after this started")


# Returns: Environment entries that give git this token for
#   https://github.com/ only (GIT_CONFIG_COUNT/KEY_0/VALUE_0 setting
#   http.https://github.com/.extraheader to a basic auth header, git 2.31 or
#   later) and GIT_TERMINAL_PROMPT=0. The token is never in argv, and a push
#   anywhere else does not carry it.
def git_auth_env(token: str) -> dict[str, str]:
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    return {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
        "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {basic}",
        "GIT_TERMINAL_PROMPT": "0",
    }


# Returns: text with the token and its basic-auth form replaced by "[token]".
def redact(text: str, token: str | None) -> str:
    if not token or not text:
        return text or ""
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    return text.replace(token, "[token]").replace(basic, "[token]")
