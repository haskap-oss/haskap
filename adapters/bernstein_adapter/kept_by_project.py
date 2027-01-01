# adapters/bernstein_adapter/kept_by_project.py
# Purpose: Bernstein's own copy of a project, which each run of its orchestration works in and a later run goes on from
#   ("resume: on", and its terminal), kept under the project's name (adapters/_shared/project_home.py): TURNS, one
#   folder a run, its copy in COPY. Its agents can write anywhere in it, and Bernstein and git read much of it as orders:
#   its settings, rules, agents, prompts and skills in .sdd, pickled Python objects there (its memo and its duration
#   model, loaded in the process that has the run's model grant), and git's own settings, hooks and worktrees. So before a
#   run goes on in one, only what is a record of the work is left in it (only_data): the history, Bernstein's tasks,
#   their reports, logs and figures. Bernstein makes the rest anew, as in a first run, and the project's files
#   come from the working copy as it is now (shim/haskap_bernstein_run.py).
# Used by: harness.entries.pack_kept, adapters/bernstein_adapter/runner.py, tests/entries/test_kept_by_name.py.

from __future__ import annotations

import re
import stat
from pathlib import Path

from adapters._shared import project_home
from harness.runtime import anchored

ENTRY, TURNS, COPY = "bernstein", "orchestrations", "project"
BY_PROJECT = (TURNS,)
# What a later run is given of the copy, by folder in it: of git its objects and branches alone; of Bernstein's state
# what it and the person read as text.
DATA = {
    ".git": {"objects", "refs", "packed-refs", "HEAD", "logs"},
    ".sdd": {".schema_version", "archive", "audit", "backlog", "benchmarks", "cli_history.jsonl", "cost", "decisions",
             "docs", "evidence", "graveyard", "incidents", "knowledge", "lineage", "logs", "memory", "metrics",
             "project.md", "reports", "research", "reviews", "roadmaps", "runs", "runtime", "sessions", "spec", "traces",
             "transcripts"},
    ".sdd/runtime": {"activity_summaries", "agent_logs", "completed", "costs", "decisions.jsonl", "dlq.jsonl", "failures",
                     "journal", "ledger", "orchestrator.log", "plans", "progress", "refused_merges.jsonl",
                     "retrospective.md", "scratchpad", "server.log", "session.json", "spawner.log", "summary.md",
                     "task_graph.json", "tasks.jsonl", "wal"},
}
# What its history says of each run before any work is in it (shim/haskap_bernstein_run.py).
BEGINS = {b"start", b"the working copy as given"}
MADE = (b"commit", b"merge", b"cherry-pick", b"rebase", b"pull", b"revert")
# How much is looked at of it: bytes, of all branches together; branches; how deep in folders; lines.
MOST, BRANCHES, DEEP, LINES = 16 << 20, 2000, 6, 100_000
# The branch the work is merged on (shim/haskap_bernstein_run.py).
BRANCH = "refs/heads/haskap"
# Where git would look for more objects.
ELSEWHERE = {"alternates", "http-alternates"}


# Takes out of turn ``turn``, which the run about to start holds, all that is no record of the work.
# Errors: OSError when it cannot be looked at, or holds no history to go on from.
def only_data(turn: Path) -> None:
    def plain(st) -> bool:
        return stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode)

    # (Before anything is made or taken away there.)
    if anchored.read_bytes(turn, f"{COPY}/.git/HEAD", 400) is None:
        raise FileNotFoundError(f"{COPY}/.git/HEAD")
    for rel, data in DATA.items():
        anchored.swept(turn, f"{COPY}/{rel}", lambda name, st, data=data: name not in data or not plain(st))
    anchored.swept(turn, f"{COPY}/.git/objects/info", lambda name, st: name in ELSEWHERE or not plain(st))
    _history(turn)


# Errors: OSError when turn ``turn`` holds no history to go on from, no link gone through.
def _history(turn: Path) -> None:
    if anchored.read_bytes(turn, f"{COPY}/.git/HEAD", 400) is None:
        raise FileNotFoundError(f"{COPY}/.git/HEAD")
    packed = (anchored.read_bytes(turn, f"{COPY}/.git/packed-refs", MOST) or b"").decode("utf-8", "replace").split("\n")
    if anchored.read_bytes(turn, f"{COPY}/.git/{BRANCH}", 400) is None and not any(
            x.rstrip().endswith(f" {BRANCH}") for x in packed):
        raise FileNotFoundError(f"{COPY}/.git/{BRANCH}")


# Returns: The work in the copy of turn ``turn``: each commit on one of its branches that is not what each run begins with
#   (merged, or an agent's own that no run merged yet), by git's own log of each branch.
# Errors: OSError when it cannot be looked at, or holds no history to go on from.
def work(turn: Path) -> project_home.Work:
    _history(turn)
    look, out = project_home.Look(turn, BRANCHES, MOST, LINES), {}
    for rel, _size in look.files(f"{COPY}/.git/logs/refs/heads", DEEP):
        # (What it was, what it is, who and when, a tab, and what was done: "commit: a message".)
        for line in look.lines(look.read(rel), b"\t"):
            what, _, said = line.partition(b"\t")[2].partition(b": ")
            now = line.split(b" ", 2)[1:2]
            if what.startswith(MADE) and said not in BEGINS and now and re.fullmatch(rb"[0-9a-f]{40}|[0-9a-f]{64}", now[0]):
                out[now[0].decode()] = 1
    return project_home.Work(out, look.whole)


KIND = project_home.Kind(COPY, only_data, work)
