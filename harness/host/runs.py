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

from datetime import datetime
from pathlib import Path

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
    from harness.host import run_files

    host = Path(run_dir) / run_files.HOST_DIR
    settings = run_files.read_json(host / run_files.RUN_FILE)
    if not isinstance(settings, dict):
        if not (host / run_files.WORKFLOW).is_file():
            return None
        settings = {}       # (started by a program, not `harness host run`)
    status = run_files.read_json(host / run_files.STATUS)
    status = status if isinstance(status, dict) else {}
    live = run_files.read_json(host / run_files.LIVE)
    pid = live.get("pid") if isinstance(live, dict) else None
    if pid is not None and _alive(pid):
        state = "running"
    elif status.get("status") in ("waiting", "paused", "ended"):
        state = status["status"]
    else:
        state = "interrupted"
    wf = run_files.read_json(host / run_files.WORKFLOW)
    ledger = run_files.read_json(host / "ledger.json")
    applied = run_files.read_json(host / run_files.APPLIED)
    return {"run_id": Path(run_dir).name, "state": state, "status": status,
            "workflow": str((wf or {}).get("name") or "") if isinstance(wf, dict) else "",
            "goal": str(settings.get("goal") or ""), "model": str(settings.get("model") or ""),
            "repo": str(settings.get("repo") or ""), "max_usd": settings.get("max_usd"),
            "spent_usd": (ledger or {}).get("usd") if isinstance(ledger, dict) else None,
            "started": str(settings.get("started") or ""),
            "pid": pid if state == "running" else None,
            "applied": applied if isinstance(applied, dict) and applied.get("ok") else None,
            "folder": str(Path(run_dir))}


# Returns: The instant run_files._now recorded with its local offset. Runs without a
#   readable start time sort after all dated runs.
def _started(text: str) -> float:
    try:
        return datetime.fromisoformat(text).timestamp()
    except (ValueError, OverflowError, OSError):
        return float("-inf")


# Returns: Every host run under root (default: harness.host.cli.runs_root()), newest first
#   (by run.json's time, then folder name), each as describe() gives it.
def list_runs(root: Path | None = None) -> list[dict]:
    from harness.host import cli

    base = Path(root) if root is not None else cli.runs_root()
    try:
        dirs = [d for d in base.iterdir() if d.is_dir() and not d.is_symlink()]
    except OSError:
        return []
    out = [r for r in (describe(d) for d in dirs) if r is not None]
    return sorted(out, key=lambda r: (_started(r["started"]), r["run_id"]), reverse=True)
