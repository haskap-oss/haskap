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

import stat
from pathlib import Path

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
# Where git would look for more objects.
ELSEWHERE = {"alternates", "http-alternates"}


# Takes out of turn ``turn``, which the run about to start holds, all that is no record of the work.
# Errors: OSError when it cannot be looked at, or holds no history to go on from.
def only_data(turn: Path) -> None:
    def plain(st) -> bool:
        return stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode)

    if anchored.read_bytes(turn, f"{COPY}/.git/HEAD", 400) is None:
        raise FileNotFoundError(f"{COPY}/.git/HEAD")
    for rel, data in DATA.items():
        anchored.swept(turn, f"{COPY}/{rel}", lambda name, st, data=data: name not in data or not plain(st))
    anchored.swept(turn, f"{COPY}/.git/objects/info", lambda name, st: name in ELSEWHERE or not plain(st))
