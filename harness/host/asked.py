# harness/host/asked.py
# Purpose: Which words of a step's task are the person's: the task as it stood in the plan they started. A step is told
#   more than that (what a step before it handed on, what a team's leader asks of a member, a plan Haskap changed while the
#   run went on, a teammate's step), and those are words an agent may have written. What gives a run more than its project's
#   own goes by the person's words alone (harness.entries.pack_kept.in_common).
# Used by: harness.ui.host_runs (launch) and what starts a run there for the person, harness.host.cli (kept with the run's
#   settings as "asked"), harness.host.graph (given to the step), tests/host/test_asked.py.

from __future__ import annotations

from pathlib import Path


# Returns: {step: its task} of workflow ``wf`` (as data), which the person starts as it is.
def of(wf: dict) -> dict[str, str]:
    return {str(n["id"]): str(n["task"]).strip() for n in wf.get("nodes") or ()
            if isinstance(n, dict) and n.get("id") and str(n.get("task") or "").strip()}


# Returns: What of workflow ``wf`` (as data) was ``asked`` by the person in the run it is taken from: a plan may have been
#   changed while that run went on. (A note that was added to a task since is not in it.)
def still(asked, wf: dict) -> dict[str, str]:
    return {step: words for step, task in of(wf).items() if (words := in_task(asked, step, task))}


# Returns: The person's words in ``task``, which step ``step`` is given: "" when they are not its beginning.
def in_task(asked, step: str, task: str) -> str:
    words = asked.get(step) if isinstance(asked, dict) else None
    return words if isinstance(words, str) and words and f"{task.strip()}\n".startswith(f"{words}\n") else ""


# Returns: What file ``path`` says of it, which Haskap's window wrote for the run; {} when it cannot be read.
def read(path: str | Path) -> dict[str, str]:
    from harness.host import run_files

    doc = run_files.read_json(Path(path))
    return {str(k): v for k, v in doc.items() if isinstance(v, str)} if isinstance(doc, dict) else {}
