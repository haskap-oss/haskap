# harness/host/runs.py
# Purpose: Reads the host runs kept on this computer for the places runs are listed (the
#   UI's run list, `harness host list`): each run's status as its folder says it, without
#   starting, changing or locking anything.
# Used by: harness.host.cli (`harness host list`), harness.ui (to list host runs), tests/host.
#
# A host run's folder (<host runs folder>/<run id>/, harness.host.cli.runs_root):
#   audit.jsonl            its audit events (run_start, host_*, adapter_*, verdict,
#                          consensus, gate, approval_mode_applied, host_applied)
#   proxy.jsonl            every model request its entries made, through Haskap's proxy
#   host/run.json          how it was started: model, allowance, goal, repository, base,
#                          check settings
#   host/workflow.json     the workflow as run (haskap-host/1)
#   host/status.json       where it stopped: running is not written here (see live.json)
#   host/live.json         {"pid", "since"} while a process drives it
#   host/ledger.json       its spend against its allowance
#   host/checkpoint.json   LangGraph's checkpoint (resume reads it)
#   host/loop/journal.jsonl  the steps that finished (a crashed run takes them up)
#   host/steps/            the project as each step began (harness.host.step_starts)
#   host/workspace/        its copy of the repository, where code changes are made
#   host/nodes/<node>-<visit>/  each step's folders (outputs, scratch, inputs, workspace)
#   host/candidates/<id>/  each checked change (harness.host.checks); candidate.json the latest
#   host/snapshots.json    the commits Haskap made in the copy (harness.host.commits)
#   host/approvals/        the approval mode's decisions; applied.json the branch made
#   host/changes.json      what changed in the copy, when it ended

from __future__ import annotations

from pathlib import Path

from harness.platform import native

# (What a run is listed from, each file read again only once it is another:
# harness/platform/shared/native/src/host/runs.rs.)
_native = native.part("runs")

# A run's state as listed: running (a live process drives it), waiting (for a person's
# decision), paused (by the owner, or at its allowance: "reason"), ended (with "outcome"),
# interrupted (no process drives it and it did not stop at a safe point: resume it).
STATES = ("running", "waiting", "paused", "ended", "interrupted")


# Returns: True when process pid is alive on this computer.
def _alive(pid) -> bool:
    from harness.runtime import run_control

    return run_control.pid_alive(pid)


# Returns: One host run's listing: {"run_id", "state", "status" (host/status.json, {} when
#   none), "workflow" (name), "goal", "model", "repo", "max_usd", "spent_usd", "started"
#   (run.json's time), "pid" (when running), "applied" (the branch an approved change was
#   put on, or None), "folder"}; None when the folder is not a host run (it has neither
#   host/run.json nor host/workflow.json).
def describe(run_dir: Path) -> dict | None:
    run_dir = Path(run_dir)
    return _native.describe(run_dir, run_dir.name, _alive)


# Returns: Of each run folder in ``run_dirs``, whether its run may still go on (harness.record.run_dirs.are_running).
def going(run_dirs: list[Path]) -> list[bool]:
    return _native.going(run_dirs, _alive)


# Returns: Every host run under root (default: harness.host.cli.runs_root()), or the ``most`` started last, newest first
#   (by run.json's time, then folder name; one with no readable time after all others), each as describe() gives it. One whose
#   folder may not be looked into is left out (the window's list says it: harness.ui.host_runs.listing), unless who asks
#   must know of every one that runs (not ``lenient``).
# Errors: PermissionError for such a folder when not ``lenient``.
def list_runs(root: Path | None = None, most: int | None = None, *, lenient: bool = True) -> list[dict]:
    from harness.host import cli

    return _native.listed(Path(root) if root is not None else cli.runs_root(), most, _alive, lenient)
