# adapters/bernstein_adapter/shim/haskap_bernstein_pull.py
# Purpose: The end of a run of Bernstein's asked with its own --auto-pr: in place of its `git push` and
#   `gh pr create`, for which no jail has an account, the run's commits (a git bundle), the commit they go
#   on from, and the title and text its orchestrator gives a pull request
#   (core/orchestration/orchestrator.py _create_auto_pr) are given to Haskap on the person's computer
#   (adapters/bernstein_adapter/pull_request.py), which shows them everything first and opens it on their
#   yes. Only this program holds the word that asks (HASKAP_BERNSTEIN_PULL), for one request.
# Used by: adapters/bernstein_adapter/shim/haskap_bernstein_run.py, in the jail.

from __future__ import annotations

import os
import shlex
import sys
from pathlib import Path
from types import SimpleNamespace

import haskap_bernstein_compete as compete

OPTION = "--auto-pr"
SENDER = "bernstein-pull-request"
BUNDLE = ".pull-request.bundle"


# Returns: Whether one of the ``commands`` typed in its terminal ([{"command"}]) was a run with --auto-pr.
def typed(commands: list[dict]) -> bool:
    return any(OPTION in shlex.split(str(c.get("command") or "")) for c in commands)


# Returns: (the title, the text) Bernstein's orchestrator gives the pull request of the tasks ``done``
#   ([{"id", "title", "description"}]) on ``branch`` of ``project``.
def words_of(project: Path, branch: str, done: list[dict]) -> tuple[str, str]:
    from bernstein.core.orchestration.orchestrator import Orchestrator

    tasks = [SimpleNamespace(id=str(t["id"]), title=str(t["title"]), description=str(t.get("description") or ""))
             for t in done]
    title = tasks[0].title if len(tasks) == 1 else f"Bernstein: {len(tasks)} tasks completed"
    # (Its own words, without an orchestrator: they read its folder alone. The numbers of what changed
    # it takes from a remote, which the run's copy has not; the person sees the change itself.)
    here = SimpleNamespace(_workdir=project)
    here._get_pr_diff_stats = lambda b: Orchestrator._get_pr_diff_stats(here, b)
    here._evidence_projection_for_tasks = lambda t: Orchestrator._evidence_projection_for_tasks(here, t)
    return title, Orchestrator._build_pr_body(here, tasks, branch)


# Asks Haskap for the pull request of what ``project`` has on ``branch`` since ``start``, from the tasks
#   ``done``; ``out`` is the run's outputs folder, ``word`` what lets it ask.
# Returns: {"sent": whether it is open, "text": its address, or why not}.
def ask(project: Path, branch: str, start: str, done: list[dict], out: Path, word: str) -> dict:
    sys.path.append(os.environ["HASKAP_INJAIL"])
    import haskap_ask_mcp

    title, body = words_of(project, branch, done)
    bundle = out / BUNDLE
    try:
        compete._git("bundle", "create", "--quiet", str(bundle), branch, cwd=project)
        got = haskap_ask_mcp.request({"op": "send", "sender": SENDER, "pass": word, "bundle": str(bundle),
                                      "start": start, "title": title, "body": body})
    finally:
        bundle.unlink(missing_ok=True)
    return {"sent": bool(got.get("sent")), "text": str(got.get("text") or got.get("why") or "no answer came")}
