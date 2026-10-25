# tests/support/probes.py
# Purpose: Test helpers that read or reset Haskap's own process state.
# Used by: tests/support/github_world.py, tests/support/signin.py, tests/support/owner_auth_world.py,
#   tests/support/mailbox_standin.py, tests/access/test_owner_auth_secrets.py and 26 other test modules.
# No production code needs them: each reads a record or a module's state the way a test checks it,
# or puts that state back between tests.

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Iterable
from pathlib import Path

from harness.models import Diff


# The worktree's change against its base ref as a Diff, as an agent's copy is read (`git diff` of
# the index, never format-patch, so no author or committer identity is in the patch).
# Side effects: stages every change in the worktree (`git add -A`, artifacts excluded).
def capture_diff(*, worktree) -> Diff:
    from harness.runtime import git_ops

    # Runs git in the worktree the way the harness runs an agent's git.
    def git(*args: str) -> str:
        return git_ops._agent_git(worktree.path, *args, writable=worktree.writable)

    git("add", "-A", "--", ".", *git_ops._ARTIFACT_EXCLUDES)
    patch = git("diff", "--cached", *git_ops.DIFF_FLAGS, worktree.base_ref, "--")
    name_only = git("diff", "--cached", "--name-only", *git_ops.DIFF_FLAGS, worktree.base_ref, "--")
    numstat = git("diff", "--cached", "--numstat", *git_ops.DIFF_FLAGS, worktree.base_ref, "--")
    files = tuple(f.strip() for f in name_only.splitlines() if f.strip())
    return Diff(patch=patch, files=files, lines_changed=git_ops._lines_changed(numstat))


# The local outbox's messages (harness.access.mailer), oldest first; unreadable ones are skipped.
def outbox_messages() -> list[dict]:
    from harness.access import mailer

    d = mailer.outbox_dir()
    if not d.is_dir():
        return []
    out = []
    for p in sorted(d.glob("*.json")):
        try:
            out.append(json.loads(p.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return out


# Forgets this process's harness.access.web instance (its codes in progress), so the next use reads
# the configuration again.
def reset_access() -> None:
    from harness.access import web

    with web._default_lock:
        web._default = None


# Takes run roots out of harness.record.reclaim's registry.
def unregister_reclaim(*roots: Path | str) -> None:
    from harness.record import reclaim

    for r in roots:
        reclaim._ROOTS.pop(Path(os.path.abspath(Path(r).expanduser())), None)


# Closes every saved SSH host's master connection (harness.runtime.exec_hosts); errors are ignored.
def close_exec_hosts() -> None:
    from harness.runtime import exec_hosts

    for h in exec_hosts.load():
        try:
            exec_hosts._close(h)
        except (OSError, subprocess.TimeoutExpired):
            pass


# Yields every (kind, id) a run graph links to (node links and history links), so a test can hold
# each to an Activity entry.
def link_ids(graph: dict) -> Iterable[tuple[str, str]]:
    for n in graph.get("nodes") or []:
        for lk in n.get("links") or []:
            yield lk["kind"], lk["id"]
        for h in n.get("history") or []:
            if h.get("link"):
                yield h["link"]["kind"], h["link"]["id"]


# The CONSTRAINTS section of a loop brief as it was sent, to compare briefs; "" when there is none.
def constraints_of(text: str) -> str:
    from harness.context.brief import CONSTRAINTS_CLOSE

    start = text.find("\nCONSTRAINTS\n")
    if start < 0:
        return ""
    end = text.find(CONSTRAINTS_CLOSE, start)
    return text[start + 1:end + len(CONSTRAINTS_CLOSE)] if end >= 0 else text[start + 1:]


# The capabilities models.yaml records for a model (an unknown model has none).
def model_capabilities(model: str) -> set[str]:
    from harness.catalog import enforcement

    return set(enforcement._capability_table().get(model, ()))
