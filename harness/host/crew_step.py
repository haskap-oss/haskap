# harness/host/crew_step.py
# Purpose: A crew's step run on its owner's Haskap (a workflow node with "crew": its owner),
#   from inside the host's run. The step is written down in the run's folder: what it does (its
#   entry, entry point or extracted agent, and its task with what earlier steps handed it) and
#   a copy of the working copy it works on. Haskap's UI server (harness.crews.runs) offers it to
#   the owner's Haskap, which runs it there, on their own connections, as their Crew work mode
#   allows, and sends back what it made: its change, applied here to the run's working copy with
#   Git once checked (harness.crews.copies.patch_problem), and the files of its outputs, which
#   Haskap's checks then read as any step's. The run waits meanwhile; when the owner runs out
#   of usage the step may move to a teammate (the crew's rule), and a failure, a refusal or a
#   step the owner declined ends it failed, said with who.
# Used by: harness.host.graph (_run_entry, for a node with "crew"), tests/crews.
#
# Files, in the run's host folder, crew/<node>-<visit>/:
#   request.json   {"step", "crew", "owner", "name", "run_id", "goal", "node", "visit",
#                   "type", "entry", "entry_point", "agent", "task", "label", "shared",
#                   "base_files", "made"}  (written here once)
#   request.new.json  the same before it is offered: once it is safe on the disk it is put in
#                  request.json's place, so a power cut never has the step offered as another one
#   base.tar       the working copy the step starts from (harness.crews.copies.pack)
#   sent.json      who it was offered to, and when (harness.crews.runs)
#   status.json    the owner's Haskap's latest word on it (harness.crews.runs)
#   cancelled.json the offer was taken back (the run had stopped): a resume offers it anew
#   wait.json      whose start it waits for, since when (harness.crews.runs: the crew's rule)
#   local.json     it runs on this Haskap instead (harness.crews.runs): run() says so, and
#                  graph._run_entry runs the node as any step of this Haskap's
#   result/        what came back, unpacked; result.json written last (harness.crews.runs)
#
# Nothing here sends anything: the run's process has no Crews connection of its own.

from __future__ import annotations

import json
import os
import secrets
import time
from pathlib import Path

from harness.runtime import file_lock

# How often the run looks for the step's result.
POLL_SECONDS = 2.0
REQUEST = "request.json"
PREPARED = "request.new.json"
BASE = "base.tar"
RESULT = "result.json"
CANCELLED = "cancelled.json"
# Written by the UI server when the step runs on this Haskap after all (the crew's rule once it
#   waited too long for its owner, or the host's Run it here): {"why", "at"}.
LOCAL = "local.json"
FOLDER = "crew"


# Returns: The folder of node ``nid``'s visit ``visit`` in host folder ``host_dir``.
def folder_of(host_dir: Path, nid: str, visit: int) -> Path:
    return Path(host_dir) / FOLDER / f"{nid}-{visit}"


# Runs crew node ``node`` (visit ``visit``) of run ``run``: offers it (once) and waits for its
#   result. Returns: the node's result, as graph._run_entry's; or {"crew_local": True, "why"}
#   when it is to run on this Haskap after all (graph._run_entry runs it so, then).
def run(run, journal, node, visit: int, results: dict) -> dict:
    from harness.entries import registry
    from harness.host import graph
    from harness.host import journal as journal_mod

    crew = node.crew
    entry_id = node.entry if node.type in ("entry", "extracted") else node.agent
    try:
        e = registry.get(entry_id)
    except ValueError as exc:
        return graph._failed(f"the catalog cannot be read: {exc}")
    if e is None:
        return graph._failed(f"there is no catalog entry {entry_id!r}")
    m = e.manifest
    if node.type == "extracted":
        from harness.host import extracted as hx

        try:
            point_id = hx.find(entry_id, node.agent).entry_point
        except ValueError as exc:
            return graph._failed(str(exc))
    else:
        point_id = node.entry_point or (m.entry_points[0].id if m.entry_points else "")
    point = next((p for p in m.entry_points if p.id == point_id), None)
    if point is None:
        return graph._failed(f"{m.name} has no entry point {point_id!r}")
    declared = [{"name": p.name, "kind": p.kind, "required": p.required} for p in point.outputs]
    code = any(p.kind in ("files", "candidate") for p in point.outputs)
    shared = node.workspace == "shared" or (node.workspace == "auto" and code)
    if shared and run.workspace is None:
        return graph._failed(f"{node.id} works in the run's copy of the repository, and this "
                             "run has none")
    folder = folder_of(run.host_dir, node.id, visit)
    workspace = Path(run.workspace) if shared else folder / "workspace"
    oid = journal_mod.op_id(root_run_id=run.run_id, phase="host", state=node.id,
                            iteration=visit, kind="crew",
                            inputs={"entry": entry_id, "entry_point": point.id,
                                    "owner": crew.owner})
    done = journal.take_up(oid)
    if isinstance(done, dict):
        return done if done.get("crew_local") else {**done, "taken_up": True}
    task = "\n\n".join(t for t in (node.task.strip(), graph._handoff(run, node, results)) if t)
    req = graph.read_json(folder / REQUEST)
    if not isinstance(req, dict) and isinstance(graph.read_json(folder / PREPARED), dict):
        # (Cut off before it was offered, or before that was safe: offered as the step it was, which
        # its owner's Haskap knows if it had it already.)
        _offer(folder)
        req = graph.read_json(folder / REQUEST)
    if isinstance(req, dict) and (folder / CANCELLED).exists() \
            and not (folder / "result" / RESULT).exists():
        # Taken back when the run stopped: offered anew, from the working copy as it is now.
        for name in (REQUEST, BASE, "sent.json", "status.json", CANCELLED):
            (folder / name).unlink(missing_ok=True)
        file_lock.rmtree(folder / "result", ignore_errors=True)
        req = None
    if not isinstance(req, dict):
        from harness.crews import copies

        workspace.mkdir(parents=True, exist_ok=True)
        try:
            files, _size = copies.pack(workspace if shared else folder / "empty", folder / BASE)
        except (copies.CopyError, OSError) as exc:
            return graph._failed(f"{node.id} could not be sent to {crew.name}'s Haskap: {exc}")
        req = {"step": secrets.token_hex(8), "crew": crew.crew, "owner": crew.owner,
               "name": crew.name, "run_id": run.run_id, "goal": (run.goal or "")[:500],
               "node": node.id, "visit": visit, "type": node.type, "entry": entry_id,
               "entry_point": point.id, "agent": getattr(node, "agent", "")
               if node.type == "extracted" else "", "task": task or graph._said_for(m, point),
               "label": node.label or "", "shared": shared, "base_files": files,
               "made": time.time()}
        # (It is offered as soon as request.json is there: after its copy is whole, and all that was
        # recorded before it is safe, as it is before a program of this Haskap's starts.)
        run.safe()
        with open(folder / BASE, "rb+") as f:
            os.fsync(f.fileno())
        graph.write_json(folder / PREPARED, req)
        for made in (folder, folder.parent, run.host_dir):
            file_lock.fsync_dir(made)
        _offer(folder)
        journal.start(oid, "crew", node=node.id, entry=entry_id, owner=crew.owner)
    got = _wait(folder)
    if got.get("crew_local"):
        # (Journaled: a resumed run runs it here too, never offering it again.)
        result = {"crew_local": True, "why": str(got.get("why") or "")[:500],
                  "status": "moved", "outputs": []}
        journal.finish(oid, result)
        return result
    result = _result(run, node, folder, got, workspace, shared, declared, entry_id, point.id)
    journal.finish(oid, result)
    return result


# Offers the step put down in ``folder``: from here on the UI server finds it (waiting).
def _offer(folder: Path) -> None:
    file_lock.replace(folder / PREPARED, folder / REQUEST)
    file_lock.fsync_dir(folder)


# Returns: The result.json the UI server wrote for the step in ``folder``, once it is there; or
#   {"crew_local": True, "why"} once it is to run here instead (local.json).
def _wait(folder: Path) -> dict:
    from harness.host import run_files

    path = folder / "result" / RESULT
    while True:
        got = run_files.read_json(path)
        if isinstance(got, dict):
            return got
        here = run_files.read_json(folder / LOCAL)
        if isinstance(here, dict):
            return {"crew_local": True, "why": str(here.get("why") or "")}
        time.sleep(POLL_SECONDS)


# Returns: The node's result from what came back (``got``): its change applied to the working
#   copy, its outputs as the run's files.
def _result(run, node, folder: Path, got: dict, workspace: Path, shared: bool,
            declared: list, entry_id: str, point_id: str) -> dict:
    from harness.crews import copies
    from harness.host import run_files

    who = str(got.get("by_name") or node.crew.name or "a teammate")
    base = {"entry": entry_id, "entry_point": point_id, "declared": declared,
            "shared": shared, "workspace": run_files._rel(workspace, run.run_dir),
            "model": str(got.get("model") or ""), "calls_model": False,
            "crew": {"owner": str(got.get("by") or node.crew.owner), "name": who}}
    if got.get("status") != "completed":
        detail = str(got.get("detail") or "it did not finish")[:3000]
        return {**base, "status": "failed", "outcome": "failed", "outputs": [], "problems": [],
                "detail": f"{who}'s Haskap: {detail}"}
    patch = folder / "result" / copies.RESULT_PATCH
    if patch.is_file() and patch.stat().st_size:
        why = copies.patch_problem(patch.read_bytes())
        if not why:
            proc = _apply(workspace, folder, patch)
            if proc.returncode != 0:
                why = f"Git could not apply it here: {proc.stderr.strip()[:500]}"
        if why:
            return {**base, "status": "failed", "outcome": "failed", "outputs": [],
                    "problems": [], "detail": f"{who}'s change was not taken: {why}"}
    outputs = []
    for o in got.get("outputs") or []:
        p = folder / "result" / str(o.get("file") or "")
        if not isinstance(o, dict) or not p.is_file():
            continue
        outputs.append({"name": o["name"], "kind": o["kind"],
                        "sha256": copies.sha256_of(p), "path": run_files._rel(p, run.run_dir)})
    return {**base, "status": "completed", "outcome": "completed", "outputs": outputs,
            "problems": [], "detail": str(got.get("detail") or f"done on {who}'s Haskap")[:4000]}


# Applies the Git patch ``patch`` to working copy ``workspace`` (the step's folder ``folder``).
# A working copy that is no repository of its own (a project folder that is not one is copied,
#   harness.host.cli.working_copy) gets a private, empty one beside it in ``folder``: Git would
#   otherwise take a repository it finds above it (haskap-data inside a checkout, a home kept
#   in Git) and skip every path of the patch outside the folder it runs in, saying it applied.
# Returns: Git's finished process.
def _apply(workspace: Path, folder: Path, patch: Path):
    from harness.runtime import host_git

    args = ["apply", "--binary", "--whitespace=nowarn", str(patch.resolve())]
    writable = [workspace]
    if not (workspace / ".git").exists():
        git_dir = folder / "apply.git"
        if not git_dir.is_dir():
            made = host_git.run_confined(folder, "init", "-q", "--bare", str(git_dir.resolve()),
                                         writable=[folder])
            if made.returncode != 0:
                return made
        args = [f"--git-dir={git_dir.resolve()}", f"--work-tree={Path(workspace).resolve()}",
                *args]
        writable.append(git_dir)
    return host_git.run_confined(workspace, *args, writable=writable, readable=[folder])


# Returns: Every step of the run in folder ``run_dir`` waiting on a crew (request.json with no
#   result yet, nor run here instead), each as (its folder, its request).
def waiting(run_dir: Path) -> list[tuple[Path, dict]]:
    out = []
    try:
        folders = sorted((Path(run_dir) / "host" / FOLDER).iterdir())
    except OSError:
        return []
    for f in folders:
        if f.is_symlink() or not f.is_dir():
            continue
        try:
            req = json.loads((f / REQUEST).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(req, dict) and not (f / "result" / RESULT).exists() \
                and not (f / LOCAL).exists():
            out.append((f, req))
    return out
