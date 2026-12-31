# harness/host/step_starts.py
# Purpose: Keeps where a run stood as each of its steps began, so the person can go back to that step
#   and try another way (harness.host.go_back): the run's state (results, visits, edges taken), its
#   plan, its working copy (harness.host.kept_copies), what it had spent, and how long each of its
#   records was. LangGraph's own checkpoints hold the state alone, and are the live run's; nothing
#   else kept a working copy as it was.
# Used by: harness.host.graph (keep, before each step), harness.host.routes and harness.host.lead
#   (keep_end, as a route or a member of a team ends), harness.host.go_back, tests/host/test_go_back.py.
#
# Files, in <run>/host/steps/ (they go with the run's folder):
#   <step>-<visit>.json          a step's start (START's fields)
#   <node>-<visit>.<route>.json  the end of a route of node <node> ("files", "plan", "logs", "at")
#   files/                       the contents (harness.host.kept_copies)
#
# A step's start: {"node", "visit", "at" (epoch seconds), "within" ([{"node", "visit", "id", "member"}],
#   the routes and teams it is in, outermost first: "id" is the route's, or the start's of a member of a
#   team), "state" and "plan" (kept contents), "files" (its working copy's list, "" for a run with none),
#   "logs" ({file: bytes}, the run's records then), "held" ({folder of host/: names}), "loose" (the other
#   files of the run's folder), "texts" ({file of host/: a kept content}), "ledger", "why" (why its
#   working copy could not be kept, "" when it was)}.
#
# Keeping it never stops a run: one that cannot be kept says why, and that step is not offered.

from __future__ import annotations

import os
import time
from pathlib import Path

from harness.host.kept_copies import Kept

FOLDER = "steps"
# The folders of host/ whose items are written once, by name.
HELD = ("nodes", "candidates", "approvals", "measure", "sites", "routes", "teams", "races", "set-aside")
# The files of host/ that are written over as the run goes on.
TEXTS = ("candidate.json", "refusals.json")
# Records outside the run folder's top.
LOGS = ("host/driving/log.jsonl",)
MAX_LOOSE = 20_000


def _dir(run_dir: Path) -> Path:
    return Path(run_dir) / "host" / FOLDER


# Returns: The contents run ``run_dir`` keeps.
def contents(run_dir: Path) -> Kept:
    return Kept(_dir(run_dir) / "files")


# Returns: {record: its size in bytes} of the run in ``run_dir`` as they are now.
def _logs(run_dir: Path) -> dict[str, int]:
    out = {}
    for p in (*Path(run_dir).glob("*.jsonl"), *(Path(run_dir) / n for n in LOGS)):
        if p.is_file() and not p.is_symlink():
            out[p.relative_to(run_dir).as_posix()] = p.stat().st_size
    return out


# Returns: The files of run folder ``run_dir`` that are not its host's nor its records.
def _loose(run_dir: Path) -> list[str]:
    out: list[str] = []
    for d in sorted(Path(run_dir).iterdir()):
        if d.name == "host" or d.is_symlink() or not d.is_dir():
            continue
        for here, _dirs, files in os.walk(d, followlinks=False):
            out += [(Path(here) / f).relative_to(run_dir).as_posix() for f in files]
            if len(out) >= MAX_LOOSE:
                return out[:MAX_LOOSE]
    return out


# Keeps the working copy of ``run`` as it is now. (The keys for runs in its .env never are: what
#   the folder had of its own is.)
# Returns: (its list, why it could not be kept).
def _files(run, kept: Kept) -> tuple[str, str]:
    from harness.host import run_key_files

    if run.workspace is None:
        return "", ""
    instead = None
    if run.run_keys:
        own = run.host_dir / run_key_files.KEPT
        instead = {run_key_files.ENV: own.read_bytes() if own.is_file() else None}
    try:
        return kept.keep(run.workspace, base=run.base, instead=instead), ""
    except Exception as exc:  # noqa: BLE001 - a run goes on without it, and going back says so
        return "", f"{type(exc).__name__}: {exc}"[:400]


# Keeps the start of step ``node``'s ``visit`` in ``run``, whose state is ``state``; once, however often
#   the step is started again after a pause.
def keep(run, node, visit: int, state: dict) -> None:
    from harness.host import run_files

    path = _dir(run.run_dir) / f"{node.id}-{visit}.json"
    if node.type == "end" or path.exists():
        return
    try:
        kept, host = contents(run.run_dir), run.host_dir
        ledger = getattr(getattr(run.proxy, "state", None), "ledger", None)
        logs = _logs(run.run_dir)
        files, why = _files(run, kept)
        run.starts[path] = files
        run_files.write_json(path, {
            "node": node.id, "visit": visit, "at": time.time(), "within": list(run.within),
            "state": kept.put_json({k: v for k, v in state.items() if k not in ("route", "halt")}),
            "plan": _plan(run, kept), "files": files, "why": why, "logs": logs,
            "held": {d: sorted(p.name for p in (host / d).iterdir())
                     for d in HELD if (host / d).is_dir()},
            "loose": _loose(run.run_dir),
            "texts": {n: kept.put((host / n).read_bytes()) for n in TEXTS if (host / n).is_file()},
            "ledger": ledger.summary() if ledger is not None else {}}, disk=run.disk, must=False)
    except (OSError, ValueError, TypeError):
        # (No room, say: this step is not one to go back to, and the run goes on.)
        path.unlink(missing_ok=True)


# Keeps what route ``rid`` of node ``node`` made on its ``visit``, as it ended: brought together, its
#   copy is removed.
def keep_end(run, node_id: str, visit: int, rid: str) -> None:
    from harness.host import run_files

    try:
        kept = contents(run.run_dir)
        files, why = _files(run, kept)
        run_files.write_json(end_path(run.run_dir, node_id, visit, rid), {
            "at": time.time(), "files": files, "why": why, "plan": _plan(run, kept),
            "logs": _logs(run.run_dir)})
    except (OSError, ValueError, TypeError):
        end_path(run.run_dir, node_id, visit, rid).unlink(missing_ok=True)


def end_path(run_dir: Path, node_id: str, visit: int, rid: str) -> Path:
    return _dir(run_dir) / f"{node_id}-{visit}.{rid}.json"


# Keeps the whole plan of ``run`` as it is now (a route's own run holds its part of it alone).
def _plan(run, kept: Kept) -> str:
    from harness.host import run_files

    at = run.host_dir / run_files.WORKFLOW
    return kept.put(at.read_bytes()) if at.is_file() else kept.put_json(run.workflow.dump())


# Returns: The list of the working copy as step ``node``'s ``visit`` in ``run`` began, or "" for none.
def files_at(run, node: str, visit: int) -> str:
    here = run.starts.get(_dir(run.run_dir) / f"{node}-{int(visit)}.json")
    return here or str((read(run.run_dir, node, visit) or {}).get("files") or "")


# Returns: The start of step ``node``'s ``visit`` as run ``run_dir`` kept it, or None.
def read(run_dir: Path, node: str, visit: int) -> dict | None:
    from harness.host import run_files

    got = run_files.read_json(_dir(run_dir) / f"{node}-{int(visit)}.json")
    return got if isinstance(got, dict) and got.get("node") == node else None


# Returns: What run ``run_dir`` kept as route ``rid`` of node ``node_id`` ended on its ``visit``, or None.
def read_end(run_dir: Path, node_id: str, visit: int, rid: str) -> dict | None:
    from harness.host import run_files

    got = run_files.read_json(end_path(run_dir, node_id, visit, rid))
    return got if isinstance(got, dict) else None


# Returns: The visits of each step whose start run ``run_dir`` kept: {step: [visit]}.
def kept(run_dir: Path) -> dict[str, list[int]]:
    out: dict[str, list[int]] = {}
    for p in _dir(run_dir).glob("*.json"):
        node, _, visit = p.stem.rpartition("-")
        if node and "." not in node and visit.isdigit():
            out.setdefault(node, []).append(int(visit))
    return {k: sorted(v) for k, v in out.items()}


__all__ = ("contents", "end_path", "files_at", "keep", "keep_end", "kept", "read", "read_end")
