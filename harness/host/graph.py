# harness/host/graph.py
# Purpose: Compiles a host workflow (harness.host.workflow) into a LangGraph StateGraph and
#   drives it under Haskap's controls. Each node is one Haskap action: a catalog entry's
#   entry point run in its own jail, one turn of a host agent, or an agent extracted from an
#   entry run as its spec says in that entry's jail (harness.host.extracted) (all through
#   harness.entries.step.run_in, so admitted on the run's budget ledger, metered by the
#   run's proxy on a grant, its commands checked by the run's risk checker, recorded as
#   strict adapter_* events); a person's decision (a LangGraph interrupt, answered by a
#   resume); several routes run at the same time (harness.host.routes); Haskap's checks of what
#   earlier nodes produced, by output kind; or an end.
#   Each node then picks its edge from its outcome and the edges' bounds.
# Used by: harness.host.cli, tests/host.
#
# Controls around the graph, the same a loop run has:
#   * budget: the run's ledger is checked before every entry or agent node, and run_in
#     admits each as a call; a refusal (or an entry stopped by the allowance running out
#     while it ran) pauses the run before that step, the way a loop run pauses at a quota
#     (a LangGraph interrupt of kind "budget"): raising the allowance and resuming runs the
#     step again, never a branch and never an end;
#   * machines: a step placed on a machine (its machine modifier, its node's, or the run's)
#     starts only when the machine is still there and still fits it (harness.machines.fit);
#     else the run pauses before it (an interrupt of kind "machine") with why and where else
#     it could run, and resuming on another machine or this computer runs it there;
#   * a check of a code change runs Haskap's candidate checks (harness.host.checks): tests
#     in the sandbox, fail-to-pass, protected paths, secrets, dependencies, independent
#     reviews by another model family (host-agent turns) and the gate's decision; every
#     other result gets Haskap's general checks (harness.checks): the file is what it says,
#     a review by another model family, the quote check for a report, and re-measuring a
#     measured result; anything specialist is a catalog entry run as a check (an entry
#     node's "check": its findings decide by the workflow's severity threshold);
#   * a person's step follows the owner's approval mode (harness.runtime.approval_settings:
#     ask, approve when the checks passed, full auto; real-world risk always asks), and an
#     approved code change is put into the person's repository as a branch
#     (harness.host.apply), only when Haskap's checks of exactly that change passed;
#   * a bound on total node runs (the workflow's max_steps, at most
#     harness.host.workflow.HARD_MAX_STEPS), and every loop bounded by an edge's max;
#   * a checkpoint after every step, in the run folder (harness.host.checkpoint), so a
#     pause, a person's decision or a crash resumes from where it was; a resumed run never
#     runs a finished node again (LangGraph keeps a finished node's writes), and an entry
#     whose run finished but whose writes were lost is taken up from the journal
#     (harness.host.journal, host/loop/journal.jsonl) instead of being run again;
#   * a pause requested the way a loop run's is (harness.runtime.pause_request.request_pause:
#     pause.json in the run folder) is honoured between nodes;
#   * events: host_started, host_step, host_paused and host_ended (harness.record.events)
#     on the run's audit log, beside the adapter_* events of its entries;
#   * skills: an agent node is offered only the skills Haskap gives its host agent, and those
#     an earlier step wrote into the working copy that it names (skills_from_workspace),
#     copied read-only, only skill text, each file's sha256 recorded (host_skills_offered;
#     harness.host.workspace_skills);
#   * a person's saved agent: an agent node naming one runs the version it pins, checked again
#     before the turn (harness.host.saved_agents), with fewer tools (its capabilities), the run's
#     working copy only with Edit files, and its limits lowering the step's, never raising one.
# Entries that change code work in the run's own copy of the person's repository
# (host/workspace), and what changed is listed in host/changes.json; the person's
# repository is written only by an approved change's branch (harness.host.apply).

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import secrets
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, TypedDict

from langgraph.errors import GraphRecursionError
from langgraph.graph import END as GRAPH_END
from langgraph.graph import START, StateGraph
from langgraph.types import Command, interrupt

from harness.host import sites, step_starts
from harness.host import workflow as hw
from harness.host.checkpoint import FileSaver
from harness.record import events
from harness.runtime import file_lock

# The host's folder in the run folder, and the files in it.
HOST_DIR = "host"
CHECKPOINT = "checkpoint.json"
STATUS = "status.json"
BASELINE = "baseline.json"
CHANGES = "changes.json"
WORKFLOW = "workflow.json"
# Written while a process drives the run ({"pid", "since"}), removed when it stops.
LIVE = "live.json"
# Where each person's step's approval-mode decision is kept (once per visit).
APPROVALS = "approvals"
# A person's decisions and the outcome each gives the node.
DECISIONS = {"approve": "accept", "revise": "revise", "reject": "reject"}
# What a reviewing turn's verdict file may say.
VERDICTS = ("accept", "revise", "cannot_verify")
# Output files whose text is handed to a later node's task, and how much of each.
TEXT_SUFFIXES = frozenset({".md", ".txt", ".json", ".csv", ".yaml", ".yml", ".rst"})
HANDOFF_CHARS = 20000
VERDICT_BYTES = 65536
# The most files a working copy's snapshot lists.
SNAPSHOT_FILES = 50000


class HostError(RuntimeError):
    pass


# The graph's state: plain JSON data only (the checkpoint's serializer is strict).
class HostState(TypedDict, total=False):
    results: dict          # node id -> its last result
    visits: dict           # node id -> how many times it ran
    taken: dict            # "<node>#<edge index>" -> how many times that edge was taken
    steps: int             # node runs so far
    route: str             # the node to run next, or LangGraph's END
    halt: dict             # {kind, detail, at} when the run halted
    trail: list            # node ids in the order they ran


# One host run: where it is kept, what it runs and with what.
@dataclass
class HostRun:
    run_dir: Path
    run_id: str
    workflow: hw.HostWorkflow
    route: str
    model: str
    # Records one harness.record.events event on the run's audit log.
    record: Callable[[events.AuditEvent], None]
    # The run's model proxy (harness.runtime.proxy.Proxy: .state with its ledger,
    # .base_url); None only where no entry or agent node runs.
    proxy: Any = None
    # The run's copy of the repository, for nodes that work in it.
    workspace: Path | None = None
    config: Any = None
    goal: str = ""
    thread_id: str = "main"
    # The person's repository (read, and written only by an approved change's branch:
    # harness.host.apply) and the commit the working copy was cloned at ("" for none).
    repo: Path | None = None
    base: str = ""
    # Run-wide settings of Haskap's candidate checks (harness.host.checks), beside each
    # check node's own: the test command, the fail-to-pass test ids, the protected paths
    # and the independent reviewers' "route/model".
    tests: str = ""
    fail_to_pass: tuple[str, ...] = ()
    protected: tuple[str, ...] = ()
    reviewers: tuple[str, ...] = ()
    # The machine (Settings, Machines) every entry step runs on, or "" for this computer.
    machine: str = ""
    # A second connection's "route/model", given to every entry step that takes two
    # (manifest models.max_connections: Ralph Orchestrator's second reviewer), or "".
    second_model: str = ""
    # The run's modifiers (harness.host.modifiers.check): how this run goes, never part of
    # its workflow; each {"kind", "scope", "step", "settings", "words"}.
    modifiers: tuple = ()
    # The names of the keys for runs the person gave this run at its Start
    # (harness.runtime.run_keys): in its working folder's .env while it runs
    # (harness.host.run_key_files), their services' addresses reachable by its steps.
    run_keys: tuple[str, ...] = ()
    # Whether Haskap drives it live: it looks at what came of each step before the next one
    # starts (harness.host.live_driving).
    live: bool = False
    # A round that may find nothing to change (the workflow before a merge: harness.ui.before_merge; one
    # that runs at set times: harness.ui.workflow_schedules):
    # with no change made, its last decision is about its results, and nothing is applied.
    may_change_nothing: bool = False
    # Told a machine's id when a step waits there for the room other steps take
    # (harness.machines.beside.turn): the route it is in says so (harness.host.routes).
    waits: Callable[[str], None] = lambda machine: None
    # Whether the steps of this run are to stop where they are (a member of a team its agent
    # stopped: harness.host.lead).
    stopped: Callable[[], bool] = lambda: False
    # The routes and teams its steps are in, outermost first: {"node", "visit", "id" (the route's, or
    # the start's of a member of a team), "member"} (harness.host.step_starts).
    within: tuple = ()

    @property
    def host_dir(self) -> Path:
        return Path(self.run_dir) / HOST_DIR


# ------------------------------------------------------------------ small helpers

# How often a running entry's pause is looked for.
PAUSE_POLL_SECONDS = 1.0


# The controls a running entry step is given (harness.entries.run.Controls): it is held
# (its model requests and its whole jail) for as long as the run's pause is asked for
# (pause.json, harness.runtime.pause_request.request_pause), and goes on when that is withdrawn
# (`harness host resume` on a running run). A pause still standing when the entry ends is
# then taken between nodes, as before.
# Step ``step`` held on its own (harness.entries.steering.hold: by the person or Haskap, or at
# a boundary between its entry's own steps) is held the same way, and goes on when let go. Once
# ``stopped`` says so, it is stopped.
# Returns: (the Controls, an Event to set when the entry has ended, which ends the watch).
def _held_while_paused(run_dir: Path, step: str = "", stopped=lambda: False):
    import threading

    from harness.entries import run as entry_run
    from harness.entries import steering
    from harness.runtime import pause_request

    controls, done = entry_run.Controls(), threading.Event()

    def watch() -> None:
        while not done.wait(PAUSE_POLL_SECONDS):
            if stopped():
                controls.stop.set()
            if pause_request.pause_requested(run_dir) is not None or (
                    step and steering.held(run_dir, step) is not None):
                controls.paused.set()
            else:
                controls.paused.clear()

    threading.Thread(target=watch, daemon=True, name="host-entry-pause").start()
    return controls, done


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# Writes data as JSON at path: temporary file, fsync, rename. The temporary name is one
# mkstemp makes up and creates itself, so a link planted at a guessed name is never
# written through onto its target.
def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        file_lock.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# Takes the claim at path: creates it, empty, only if nothing is there (O_EXCL, never through
# a link), so that of every process asking, exactly one gets it.
# Returns: True for the one that made it, False when it was already there.
def claim(path: Path) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | file_lock.NOFOLLOW, 0o600))
    except FileExistsError:
        return False
    return True


# Removes the file at path (a link is removed itself, never its target); a missing file is not
#   an error.
# Used by: harness.ui.run_finish (a scheduled round taken or left), so the UI writes nothing itself.
# Errors: OSError other than a missing file (for example when path is a folder).
def discard(path: Path) -> None:
    Path(path).unlink(missing_ok=True)


# Copies folder src to dest (which must not exist yet); a link inside is left out, never
#   followed.
# Used by: harness.ui.run_finish (a round started again on a run's documents).
# Errors: OSError when src cannot be read or dest written.
def copy_folder(src: Path, dest: Path) -> None:
    from harness.runtime.plain_copy import copy_plain

    copy_plain(src, dest)


# Returns: The JSON at path, or None when it is missing or unreadable.
def read_json(path: Path) -> Any:
    try:
        return json.loads(file_lock.read_text(Path(path), encoding="utf-8"))
    except (OSError, ValueError):
        return None


# Returns: The time now, as the run's records write it (ISO 8601 with its zone).
def _now() -> str:
    from datetime import datetime

    return datetime.now().astimezone().isoformat(timespec="seconds")


# Returns: path relative to the run folder (as the run's records name places).
def _rel(path: Path, run_dir: Path) -> str:
    try:
        return Path(path).resolve().relative_to(Path(run_dir).resolve()).as_posix()
    except ValueError:
        return str(path)


# Returns: The file at a record's run-relative path, or None when it leads out of the run
#   folder.
def _inside(run_dir: Path, rel: str) -> Path | None:
    root = Path(run_dir).resolve()
    p = (root / rel).resolve()
    return p if root in p.parents else None


# Returns: Every file under root (not following links, leaving out .git) by its relative
#   path: its sha256, or "link:<target>" for a symbolic link.
def snapshot(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    root = Path(root)
    for here, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d != ".git")
        for name in sorted(files):
            p = Path(here) / name
            rel = p.relative_to(root).as_posix()
            try:
                out[rel] = (f"link:{os.readlink(p)}" if p.is_symlink()
                            else _sha256(p) if p.is_file() else "special")
            except OSError:
                out[rel] = "unreadable"
            if len(out) >= SNAPSHOT_FILES:
                return out
    return out


# Returns: What changed in the run's working copy since its baseline: added, changed and
#   removed paths and their count; {} when the run has no working copy. A round that may change
#   nothing and left only what no commit takes (a __pycache__, files the project ignores)
#   changed nothing.
def changes(run: HostRun) -> dict:
    if run.workspace is None:
        return {}
    before = read_json(run.host_dir / BASELINE) or {}
    after = snapshot(run.workspace)
    added = sorted(set(after) - set(before))
    removed = sorted(set(before) - set(after))
    changed = sorted(k for k in set(after) & set(before) if after[k] != before[k])
    if run.may_change_nothing and (added or removed or changed) and not _to_commit(run):
        added, removed, changed = [], [], []
    return {"added": added, "changed": changed, "removed": removed,
            "count": len(added) + len(changed) + len(removed)}


# Returns: Whether the run's copy holds something a commit of its change would take; True also
#   when that cannot be read (the checks then say why).
def _to_commit(run: HostRun) -> bool:
    from harness.runtime import git_ops

    if not run.base:
        return True
    try:
        return git_ops.something_to_commit(git_ops.Worktree(
            path=Path(run.workspace), branch="", base_ref=run.base,
            git_dir=git_ops.copy_git_dir(run.workspace)))
    except (RuntimeError, OSError, subprocess.SubprocessError):
        return True


# Returns: The addresses of the services of the keys for runs given to ``run``, each once; ()
#   for none (or when they cannot be read: no address is opened then).
def _key_hosts(run: HostRun) -> tuple[str, ...]:
    if not run.run_keys:
        return ()
    try:
        from harness.runtime import run_keys

        return tuple(run_keys.hosts(run.run_keys))
    except Exception:  # noqa: BLE001 - unreadable keys open no address
        return ()


def _failed(detail: str, **extra) -> dict:
    return {"status": "failed", "outcome": "failed", "detail": detail, "outputs": [],
            "problems": [], **extra}


# ------------------------------------------------------------------ node actions

# Returns: The text handed to a node from the nodes it takes inputs from: their notes and
#   the text of their text outputs (each up to HANDOFF_CHARS).
def _handoff(run: HostRun, node, results: dict) -> str:
    parts = []
    for src in getattr(node, "inputs", ()):
        r = results.get(src)
        if not r:
            continue
        lines = [f"## What step {src} handed on"]
        if r.get("note"):
            lines.append(f"Its note: {r['note']}")
        for o in r.get("outputs") or ():
            p = _inside(run.run_dir, str(o.get("path") or ""))
            if p is not None and p.suffix.lower() in TEXT_SUFFIXES and p.is_file() \
                    and not p.is_symlink():
                text = p.read_text(encoding="utf-8", errors="replace")[:HANDOFF_CHARS]
                lines.append(f"### {o.get('name')} ({o.get('kind')})\n\n{text}")
            else:
                lines.append(f"- {o.get('name')} ({o.get('kind')}), kept by Haskap")
        parts.append("\n\n".join(lines))
    return "\n\n".join(parts)


# Returns: What an entry point is told when its step says nothing: its entry's summary where it
#   needs a task, nothing where its task is optional (its settings are read from it, and a
#   summary is none).
def _said_for(m, point) -> str:
    optional = any(p.kind == "task" and not p.required for p in point.inputs)
    return "" if optional else m.summary


# Reads and removes a reviewing turn's verdict file from its working copy.
# Returns: (verdict, note); ("cannot_verify", why) when there is no readable verdict.
def _verdict(workspace: Path, name: str) -> tuple[str, str]:
    p = Path(workspace) / name
    if p.is_symlink() or not p.is_file():
        return "cannot_verify", f"it wrote no {name}"
    try:
        raw = p.read_bytes()[:VERDICT_BYTES + 1]
        p.unlink()
        doc = json.loads(raw) if len(raw) <= VERDICT_BYTES else None
    except (OSError, ValueError):
        doc = None
    v = doc.get("verdict") if isinstance(doc, dict) else None
    if v not in VERDICTS:
        return "cannot_verify", f"its {name} gives no verdict of {', '.join(VERDICTS)}"
    return v, str(doc.get("note") or "")[:4000]


# Stops the run at the node running now for what ``ask`` says (a LangGraph interrupt, kept in the
# checkpoint). A resume runs the node again from its start and gives it its earlier answers
# again, in order: each is passed over (a number of this stop's own tells them apart), so a
# node that has to stop once more does.
def stop_here(ask: dict) -> None:
    ask = {**ask, "ask": secrets.token_hex(6)}
    while (interrupt(ask) or {}).get("ask") != ask["ask"]:
        pass


# Pauses the run before node nid until its allowance admits it: a stop of kind "budget". A resume
# (once the allowance is raised) runs the node again, where the allowance is checked again.
def wait_for_allowance(nid: str, detail: str) -> None:
    stop_here({"kind": "budget", "node": nid, "detail": str(detail)[:2000]})


# Pauses the run before node nid, whose machine is gone or no longer fits it: a stop of kind
# "machine". A resume (on another machine, or this computer) runs the node again, where its
# machine is checked again.
def wait_for_machine(nid: str, detail: str) -> None:
    stop_here({"kind": "machine", "node": nid, "detail": str(detail)[:2000]})


# The host agents a reviewing turn may run as, in order of preference.
HOST_AGENTS = ("claude-code", "codex")


# Returns: The host agent that runs on route's connection as its own client (native), so
#   a reviewing turn on that connection is the plan's own runtime; the default otherwise.
def host_agent_for(route: str) -> str:
    from harness.entries import registry, support

    conn = support.connection_of(route)
    for eid in HOST_AGENTS:
        try:
            e = registry.get(eid)
        except ValueError:
            e = None
        if e is not None and e.manifest.kind == "host-agent" \
                and e.manifest.models.connections.get(conn) == "native":
            return eid
    return hw.DEFAULT_HOST_AGENT


# Runs an entry node, an agent node (one turn of a host agent; a check's reviewing turn
# too) or an extracted node (an extracted agent, run by harness.host.extracted.Runner on
# its entry's entry point, its provenance recorded first as host_extracted), once, through
# harness.entries.step.run_in. A finished run journalled earlier is taken up instead. A step
# the run's allowance does not admit waits for it (wait_for_allowance). A step its model did not do
# (it declined it, would not use the project, lacks something, or was cut off) goes on as
# harness.host.subcycle says: on the next model of the person's list, or as the person answers
# (``_moved``: what it is run again with). Never re-prompts the declining model, and never adds words
# meant to get any model past its own safety rules: the next one gets exactly the task it had. A check's
# reviewer (``aside``: harness.host.subcycle.Aside) moves only to a family that made none of it. An agent
# node done by a person's saved agent (its "saved_agent") runs the version the workflow pinned,
# checked again first (harness.host.saved_agents: a deleted or turned-off agent fails the step,
# said plainly): its words and skills as the turn's notes, its capabilities narrowing the turn's
# tools, the run's working copy only with Edit files (else its own copy of the work), and its
# limits lowering the step's time limit and requests. An agent that leads a team (``team``:
# harness.host.lead.Team) works beside its members; when one of them needs what only a resumed run
# gives (a raised allowance, another machine), the agent is stopped and the run pauses there.
# Returns: The node's result (for an extracted agent, with its credit and typed outputs; for a
#   saved agent, "saved_agent": {"id", "version", "name"}).
def _run_entry(run: HostRun, journal, node, visit: int, results: dict,
               _moved: dict | None = None, team=None, aside=None) -> dict:
    from harness.entries import registry, support
    from harness.entries import step as entry_step
    from harness.host import evidence, subcycle
    from harness.host import journal as journal_mod
    from harness.record.budget import BudgetExceeded
    from harness.runtime import proxy as proxy_mod

    if getattr(node, "crew", None) is not None and not _moved:
        # A crew's step: its owner's Haskap runs it (harness.host.crew_step).
        from harness.host import crew_step

        got = crew_step.run(run, journal, node, visit, results)
        if not got.get("crew_local"):
            return got
        # Run on this Haskap after all (the crew's rule, or the host's choice): as any step.
        node = node.model_copy(update={"crew": None})
    entry_id = node.entry if node.type in ("entry", "extracted") else node.agent
    if aside is not None:
        # (A reviewing turn that moved runs on the host agent of its new model's own connection.)
        now = _moved or subcycle.latest(run, node.id, visit)
        to = str(now.get("model") or now.get("to_model") or "")
        entry_id = host_agent_for(to.split("/", 1)[0]) if to else entry_id
    try:
        e = registry.get(entry_id)
    except ValueError as exc:
        return _failed(f"the catalog cannot be read: {exc}")
    if e is None:
        # (One the catalog no longer has is said so, by name: harness.entries.leftovers.)
        from harness.entries import leftovers

        return _failed(f"there is no catalog entry {entry_id!r}" if entry_id not in leftovers.RETIRED
                       else leftovers.gone(entry_id))
    m = e.manifest
    if node.type == "agent" and m.kind != "host-agent":
        return _failed(f"{m.name} is not a host agent (its kind is {m.kind})")
    mine = None
    if node.type == "agent" and node.saved_agent is not None:
        # A person's saved agent does this turn: the version the workflow pinned, checked again
        # now (it may have been deleted or turned off since the run was started).
        from harness.host import saved_agents

        ref = node.saved_agent
        why = saved_agents.problem(ref.id, ref.version, ref.name)
        if why:
            return _failed(why, saved_agent={"id": ref.id, "version": ref.version,
                                             "name": ref.name, "missing": True})
        mine = saved_agents.at_version(ref.id, ref.version)
        try:
            mine_notes = saved_agents.notes(mine)
        except ValueError as exc:
            return _failed(str(exc))
    agent = None
    if node.type == "extracted":
        from harness.host import extracted as hx

        try:
            agent = hx.find(entry_id, node.agent)
        except ValueError as exc:
            return _failed(str(exc))
        why = hx.problem(agent) or "; ".join(hx.settings_problems(agent, node.settings))
        if why:
            return _failed(f"{agent.id} cannot run on the host: {why}")
        try:
            staged = hx.staged_hashes(agent)
        except (OSError, ValueError) as exc:
            return _failed(f"{agent.id} cannot be staged for its jail: {exc}")
        point_id = agent.entry_point
    else:
        point_id = node.entry_point or (m.entry_points[0].id if m.entry_points else "")
    point = next((p for p in m.entry_points if p.id == point_id), None)
    if point is None:
        return _failed(f"{m.name} has no entry point {point_id!r}")
    as_check = getattr(node, "check", None) if node.type == "entry" else None
    if as_check is not None and point.check is None:
        return _failed(f"{m.name}'s {point.id} cannot act as a check: its manifest declares "
                       "no check for it")
    declared = [{"name": p.name, "kind": p.kind, "required": p.required}
                for p in point.outputs]
    code = any(p.kind in ("files", "candidate") for p in point.outputs)
    shared = node.workspace == "shared" or (node.workspace == "auto" and code)
    if as_check is not None:
        # A check of the run's working copy works in it; one of results, on their copies.
        shared = not as_check.of
    if mine is not None:
        # A saved agent changes the run's working copy only with Edit files.
        shared = saved_agents.shares_copy(mine, node.workspace)
    cycle = subcycle.Cycle(run, node, visit, entry=e, point=point, agent=mine.id if mine is not None
                           else "", team=team is not None, aside=aside, shared=shared,
                           avoid=_reviewed_families(node, results))
    # (A run paused or cut off after the step had moved goes on with the model it had got to, or with the
    # one the person picked since.)
    _moved = _moved or cycle.left_at()
    at = int((_moved or {}).get("folder") or 0)
    folder = run.host_dir / "nodes" / f"{node.id}-{visit}{'-moved' if at else ''}{at if at > 1 else ''}"
    if shared and run.workspace is None:
        return _failed(f"{node.id} works in the run's copy of the repository, and this run "
                       "has none")
    workspace = run.workspace if shared else folder / "workspace"
    if mine is not None and not shared and saved_agents.READS in mine.capabilities \
            and run.workspace is not None and Path(run.workspace).is_dir() \
            and not workspace.exists():
        # Read files without Edit files: its own copy of the work, which the run never takes. A
        # link stays a link (never what it points to), so nothing outside the copy is copied in.
        import shutil

        try:
            # (Never the keys for runs in its .env: harness.host.run_key_files.)
            shutil.copytree(Path(run.workspace), workspace, symlinks=True,
                            ignore=(shutil.ignore_patterns(".env") if run.run_keys else None))
        except OSError as exc:
            return _failed(f"{node.id}: its copy of the work could not be made: {exc}")
    if aside is not None and aside.fill is not None and not workspace.exists():
        aside.fill(workspace)
    workspace.mkdir(parents=True, exist_ok=True)
    cycle.workspace = workspace
    if as_check is not None and as_check.of:
        why = _copy_results(run, as_check.of, results, workspace)
        if why:
            return _failed(f"{node.id} has nothing to check: {why}")
    from harness.host import modifiers as mods

    chosen = (mods.of(run, "model", node.id) or {}).get("model") or node.model
    if _moved and _moved["model"]:
        # This step alone, on the model it was moved to (or the person's newer pick); the run's other
        # steps, and a later visit of this one, keep the model the person chose.
        chosen = _moved["model"]
    route, model = (chosen.split("/", 1)[0], chosen) if chosen else (run.route, run.model)
    limit = (mods.of(run, "time_limit", node.id) or {}).get("seconds")
    cap = mods.of(run, "spending_cap", node.id)
    stops = tuple(s for s in [(mods.of(run, "checkpoint", node.id) or {}).get("after_own")] if s)
    notes = getattr(node, "notes", None) or ""
    if mine is not None:
        # Its own limits lower the step's (a time limit or a spending cap of its own stays when
        # it is lower), and its words come before the project's notes.
        mine_requests, mine_seconds = saved_agents.limits(mine)
        if mine_seconds:
            limit = min(int(limit), mine_seconds) if limit else mine_seconds
        if mine_requests:
            cap = {**dict(cap or {}), "at_most": mine_requests}
        notes = "\n\n".join(x for x in (mine_notes.strip(), notes.strip()) if x)
    oid = journal_mod.op_id(root_run_id=run.run_id, phase="host", state=node.id,
                            iteration=visit, kind="entry",
                            inputs={"entry": entry_id, "entry_point": point.id,
                                    **({"agent": agent.id, "spec_sha256": agent.sha256}
                                       if agent is not None else {}),
                                    **({"saved_agent": mine.id, "version": mine.version}
                                       if mine is not None else {})})
    done = journal.take_up(oid)
    if isinstance(done, dict):
        return {**done, "taken_up": True}
    # (An agent that leads a team works on this computer, where its members' work is merged.)
    where = machine_of(run, node) if team is None else ""
    while where:
        # A step placed on a machine starts only when it still fits there (the machine is
        # still added, ready, and has what the step needs: harness.machines.fit); else the run
        # pauses before it, saying why and where else it could run, and resuming (on another
        # machine or this PC: `harness host resume --machine`) runs it again from here.
        from harness.machines import fit as machine_fit

        inferred = (mods.of(run, "machine", node.id) or {}).get("needs") or {}
        why = machine_fit.at_start(m, where, inferred,
                                   support.connection_of(route) if route else "")
        if not why:
            break
        wait_for_machine(node.id, why)
        where = machine_of(run, node)
    from harness.machines import beside

    ledger = getattr(getattr(run.proxy, "state", None), "ledger", None)
    while ledger is not None:
        try:
            ledger.check(stage="build")
            break
        except BudgetExceeded as exc:
            wait_for_allowance(node.id, f"{entry_id} was not started: {exc}")
    offered = ()
    if node.type == "agent" and node.skills_from_workspace is not None:
        offered = _offer_skills(run, node, visit, entry_id, folder)
        if isinstance(offered, dict):
            return offered
    task = "\n\n".join(t for t in (subcycle.with_note(node.task.strip(), (_moved or {}).get("note", "")),
                                   _handoff(run, node, results)) if t)
    given = _library_inputs(run, node, folder)
    if isinstance(given, dict) and given.get("status") == "failed":
        return given
    if getattr(node, "given", None):
        from harness.host import given_tools as gt

        try:
            kept = library_source(run).parent / "files"
            given = {**given, **{k: gt.taken(
                *((kept, v[7:]) if v.startswith("@files/") else (workspace, v)),
                folder / "inputs-given" / k) for k, v in node.given.items()}}
        except (OSError, ValueError) as exc:
            return _failed(f"{node.id} was not given what it works on: {exc}")
    given = {**_tests_input(run, point, folder), **given}
    given_tools, giving = None, contextlib.nullcontext()
    if mine is not None and mine.tools:
        # The custom entries it was given as its tools, each run in this step when it calls one.
        from harness.host import given_tools as gt

        try:
            given_tools = gt.Given(run, node, folder, workspace, mine.tools, route=route,
                                   model=model, away=bool(where))
        except ValueError as exc:
            return _failed(f"{mine.name} cannot use its tool: {exc}")
        giving = gt.places()
    if not _moved:
        journal.start(oid, "entry", node=node.id, entry=entry_id)
    # (What it is put back to is known before the person is asked: "Try another model" starts clean.)
    cycle.begin()
    # (The person was being asked what to do with it when the run stopped: they are asked again.)
    after = cycle.ask_again()
    if after is not None and after.again is not None:
        return _run_entry(run, journal, node, visit, results, _moved=after.again, team=team, aside=aside)
    runner = None
    if agent is not None:
        runner = hx.Runner(agent, node.settings)
        _record_extracted(run, node, visit, agent, staged)
    # What the step's own record is read from (harness.host.subcycle): the proxy's records of its
    # requests, its guards' of its commands, and whether it changed the working copy it shares.
    guarded = evidence.mark(Path(run.run_dir))
    calls_before = len(getattr(getattr(run.proxy, "state", None), "calls", None) or ())
    copy_before = snapshot(workspace) if shared else None
    page_before = _page_digest(workspace) if shared else ""
    rec = after.rec if after is not None else None
    while rec is None:
        refused = len(getattr(ledger, "refusals", None) or ())
        controls, watching = _held_while_paused(
            Path(run.run_dir), node.id, run.stopped if team is None else
            lambda: run.stopped() or team.needs is not None)
        words = task or _said_for(m, point)
        if team is not None:
            team.open(workspace)
            words = f"{words}\n\n{team.brief()}"
        token = proxy_mod._PROXY.set(run.proxy)
        try:
            # (On a machine, once the steps beside it leave it the room it needs.)
            with giving, beside.turn(where, m, lambda: run.waits(where)) if where \
                    else contextlib.nullcontext():
                if given_tools is not None:
                    given_tools.open()
                rec = entry_step.run_in(
                    run_dir=Path(run.run_dir), folder=folder, entry=entry_id,
                    entry_point=point.id, workspace=workspace, task_text=words,
                    route=route, model=model, config=run.config, ticket_id=run.run_id,
                    state=node.id, record=run.record, goal=run.goal or node.task[:500],
                    stage="build", controls=controls, machine=where,
                    **({"second_model": run.second_model}
                       if run.second_model
                       and getattr(m.models, "max_connections", 1) > 1 else {}),
                    **({"runner": runner} if runner is not None else {}),
                    **({"workspace_skills": offered} if offered else {}),
                    # Items from the person's Library, each a read-only copy under the input that
                    # takes its kind.
                    **({"inputs": given} if given else {}),
                    # The person's own app, at the address they confirmed as the run started.
                    **({"target": node.target} if getattr(node, "target", None) else {}),
                    # Project notes from Haskap's memory (and a saved agent's own words and
                    # skills): never in the working copy.
                    **({"notes": notes} if notes else {}),
                    # A saved agent's capabilities: the turn's tools narrowed to them.
                    **({"capabilities": saved_agents.capabilities(mine)}
                       if mine is not None else {}),
                    # Its step's modifiers: a time limit, a spending cap, a hold after its own step.
                    **({"timeout_s": int(limit)} if limit else {}),
                    **({"cap": dict(cap)} if cap else {}),
                    **({"stops": stops} if stops else {}),
                    # As a check: the scanned project's own configuration is not read.
                    **({"as_check": True} if as_check is not None else {}),
                    # The services of the keys for runs in the working copy's .env, reachable by
                    # a step that works in it (harness.runtime.run_keys).
                    **({"key_hosts": tuple(_key_hosts(run))}
                       if run.run_keys and shared else {}),
                    **({"team": team.handle} if team is not None else {}),
                    **({"tools": given_tools} if given_tools is not None else {}))
        finally:
            proxy_mod._PROXY.reset(token)
            watching.set()
            if team is not None:
                team.close()
        if team is not None and team.needs is not None and rec.get("status") != "completed":
            stop_here(team.needs)
            continue
        if rec.get("blocker") == "quota" and "no price is known" not in str(rec.get("detail")):
            # (A model without a price is refused whatever the allowance: not a pause.)
            wait_for_allowance(node.id, str(rec.get("detail") or "the allowance is used up"))
            continue
        later = ledger.refused_for(str(rec.get("call_id") or ""), refused) \
            if ledger is not None else []
        if later and rec.get("status") != "completed":
            # Stopped by the allowance running out while it ran: run again once raised.
            wait_for_allowance(node.id, f"{entry_id} stopped when the run's allowance ran "
                                        f"out: {later[-1]}")
            continue
        break
    from harness.entries.manifest import calls_model

    if after is None and calls_model(m, point):
        after = cycle.after(
            rec, model=model, calls=_requests_of(run, rec, calls_before), folder=folder, since=guarded,
            host=str(rec.get("host") or entry_id), moved=_moved,
            changed=copy_before is not None and snapshot(workspace) != copy_before)
        if after is not None and after.again is not None:
            # The same step, the same task, word for word, on the next model.
            return _run_entry(run, journal, node, visit, results, _moved=after.again, team=team,
                              aside=aside)
        rec = after.rec if after is not None else rec
    if shared and rec["status"] == "completed":
        # The web page it built, if it built one, as it is now: later steps change the same copy.
        with contextlib.suppress(Exception):
            sites.keep(Path(run.run_dir), node.id, workspace, page_before)
    # (A step the person skipped leads on as one that is done, and is shown as skipped.)
    result = {"status": rec["status"],
              "outcome": "completed" if rec["status"] == "skipped" else rec["status"],
              "detail": str(rec.get("detail") or "")[:4000],
              **({"detail_say": rec["detail_say"]} if isinstance(rec.get("detail_say"), dict)
                 else {}),
              "outputs": list(rec.get("outputs") or []),
              "problems": list(rec.get("problems") or []), "entry": entry_id,
              "entry_point": point.id, "declared": declared, "shared": shared,
              "workspace": _rel(workspace, run.run_dir), "model": model,
              "calls_model": calls_model(m, point),
              # (A skill pack has no models of its own: its host's requests are its own.)
              "rehosted": m.models is not None
              and m.models.connections.get(support.connection_of(route)) == "rehost"}
    if _moved:
        result["moved"] = {k: _moved[k] for k in ("from_model", "model", "reason")}
    if mine is not None:
        result["saved_agent"] = {"id": mine.id, "version": mine.version, "name": mine.name}
    if agent is not None:
        result["agent"] = agent.id
        result["credit"] = hx.credit(agent)
        result["agent_outputs"], bad = hx.typed_outputs(agent, result["outputs"],
                                                         Path(run.run_dir), folder=folder)
        result["problems"] += bad
        if bad and result["status"] == "completed":
            # A dict's update, given a dict: not a span's outcome= (the span check reads those).
            result.update({"status": "failed", "outcome": "failed",
                           "detail": f"its outputs are not of their declared types: "
                                     f"{'; '.join(bad)}"})
    if rec.get("blocker"):
        # Refused before it started: not journalled, so a resume tries it again.
        result["blocker"] = rec["blocker"]
        if rec["blocker"] == "refused":
            # Not done, and the person stopped the run here: a resume asks the step's own model
            # first again.
            result["halt"] = {"kind": "external_blocker", "detail": result["detail"]}
        return result
    if node.type == "agent" and node.verdict_file and result["status"] == "completed":
        result["verdict"], result["note"] = _verdict(workspace, node.verdict_file)
        result["outcome"] = result["verdict"]
    if as_check is not None:
        _decide_as_check(run, node, visit, point, result)
    journal.finish(oid, result)
    return result


# Returns: What tells the web page in working copy ``workspace`` from itself changed (harness.host.sites.digest); ""
#   for none, and when it cannot be read (the page is shown to the person, the run never waits on it).
def _page_digest(workspace: Path) -> str:
    try:
        return sites.digest(workspace)
    except (OSError, ValueError):
        return ""


# Returns: The proxy's records of step ``rec``'s own requests, oldest first, of those made since it had
#   ``before`` of them. (A step of another route may run beside it.)
def _requests_of(run: HostRun, rec: dict, before: int) -> list:
    return [c for c in list(getattr(getattr(run.proxy, "state", None), "calls", None) or ())[before:]
            if str(getattr(c, "call_id", "") or "") in ("", str(rec.get("call_id") or ""))]


# Returns: The model families whose work step ``node`` reviews, when it is a review (it gives a verdict)
#   and its own model is of none of them: they may not do it in its place either.
def _reviewed_families(node, results: dict) -> frozenset[str]:
    from harness.checks import review
    from harness.review.families import model_family

    if not getattr(node, "verdict_file", None):
        return frozenset()
    by = review.authors(results, [k for k, r in results.items() if isinstance(r, dict)
                                  and (r.get("shared") or k in node.inputs)])
    return frozenset() if node.model and model_family(node.model) in by else frozenset(by)


# Copies the outputs of the nodes ``of`` names (their last results) into ``dest``, each as
# <node>/<its file name>, for an entry run as a check of them (a fresh copy each visit).
# Returns: Why there is nothing to check ("" when something was copied).
def _copy_results(run: HostRun, of, results: dict, dest: Path) -> str:
    import shutil

    file_lock.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True, exist_ok=True)
    n = 0
    for src in of:
        for o in (results.get(src) or {}).get("outputs") or ():
            p = _inside(run.run_dir, str(o.get("path") or ""))
            if p is None or p.is_symlink() or not p.is_file():
                continue
            target = dest / src / p.name
            k = 1
            while target.exists():
                k += 1
                target = dest / src / f"{p.stem}-{k}{p.suffix}"
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(p, target)
            n += 1
    return "" if n else f"{', '.join(of)} made no output to check"


# Decides an entry run as a check (its node's ``check``) from the findings output its
# manifest names (harness.checks.findings), at the node's threshold: its result's outcome
# becomes passed or failed, with the findings and why; an entry that did not complete, or
# findings that cannot be read, fail it. Records host_result_check (check findings).
def _decide_as_check(run: HostRun, node, visit: int, point, result: dict) -> None:
    from harness.checks import findings as fnd

    result["as_check"] = True
    fail_at = node.check.fail_at
    out = next((o for o in result["outputs"] if o.get("name") == point.check.findings), None)
    decided: dict = {}
    if result["status"] != "completed":
        why = f"{result['entry']} did not complete ({result['status']}), so it found nothing"
        status = "failed"
    elif out is None or _inside(run.run_dir, str(out.get("path") or "")) is None:
        why, status = f"{result['entry']} gave no findings ({point.check.findings})", "failed"
    else:
        try:
            found, total = fnd.read(_inside(run.run_dir, str(out["path"])))
        except fnd.FindingsError as exc:
            found, total, why = [], 0, f"its findings cannot be read: {exc}"
            status = "failed"
        else:
            decided = fnd.decide(found, fail_at, total)
            status = "passed" if decided["passed"] else "failed"
            counts = ", ".join(f"{n} {lv}" for lv, n in sorted(decided["counts"].items()))
            why = (f"{result['entry']} found {total} finding{'s' if total != 1 else ''}"
                   + (f" ({counts})" if counts else "")
                   + (f"; {len(decided['failing'])} at {fail_at} or above fail the check"
                      if decided["failing"] else f"; none at {fail_at} or above")
                   + (f"; {decided['unread']} were not read, so they count against it"
                      if decided.get("unread") else ""))
            result["findings"] = found[:200]
    result.update(outcome=status, detail=why[:4000],
                  check={"fail_at": fail_at, **({k: decided[k] for k in ("counts", "unread")}
                                                if decided else {}),
                         "failing": (decided.get("failing") or [])[:100]})
    run.record(events.HostResultCheck(
        node=node.id, visit=visit, check="findings", status=status, detail=why[:4000],
        items=[{k: str(f.get(k) or "") for k in ("rule", "level", "where", "message")}
               for f in (decided.get("failing") or [])[:100]]))


# Returns: The machine node ``node`` of ``run`` runs on: its step's machine modifier's, else
#   its own ("local": this computer, ""), else the run's (``HostRun.machine``).
def machine_of(run: HostRun, node) -> str:
    from harness.host import modifiers as mods

    # A step's "Machine for a step" modifier first (harness.host.modifiers).
    chosen = (mods.of(run, "machine", node.id) or {}).get("machine")
    if chosen:
        return "" if chosen == "local" else str(chosen)
    own = getattr(node, "machine", None)
    if own is None:
        return run.machine
    return "" if own == "local" else str(own)


# Where the window that started run ``run`` keeps its copies of the person's Library items
#   (harness.ui.host_runs: <host runs folder>/.ui/<run id>/library, written by
#   harness.record.library_inputs.copy_for_run before the run starts).
def library_source(run: HostRun) -> Path:
    return Path(run.run_dir).parent / ".ui" / run.run_id / "library"


# Copies the Library items entry node ``node`` is given (its "library") from the run's copies
#   into its folder ``folder`` (inputs-library/<input>/<name>, read-only:
#   harness.record.library_inputs.stage), for its run's inputs.
# Returns: {input name: folder} ({} for none); or the node's failed result, naming why, when a
#   copy cannot be made (nothing is run then).
def _library_inputs(run: HostRun, node, folder: Path):
    library = getattr(node, "library", None) or []
    if not library:
        return {}
    from harness.record import library_inputs

    try:
        return library_inputs.stage([x.model_dump() for x in library], library_source(run),
                                    folder / "inputs-library")
    except (ValueError, OSError) as exc:
        return _failed(f"{node.id} was not given its items from your Library: {exc}")


# Writes the run's test command into ``folder`` for an entry point ``point`` that tests its own
#   attempts before it keeps one (an optional "tests" input of its manifest).
# Returns: {"tests": the file}; {} for an entry point without that input, or a run with no command.
def _tests_input(run: HostRun, point, folder: Path) -> dict[str, Path]:
    if not run.tests or not any(p.name == "tests" and p.kind == "task" for p in point.inputs):
        return {}
    path = folder / "inputs-given" / "tests"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(run.tests + "\n", encoding="utf-8")
    return {"tests": path}


# Copies the skills an earlier step wrote into the run's working copy that agent node
# ``node`` names (skills_from_workspace) into its folder ``folder``, read-only
# (harness.host.workspace_skills), and records what was offered, with each file's sha256
# (host_skills_offered), for its run of host agent ``agent`` (its visit).
# Returns: The skills as its run is offered them ((name, folder) pairs); or the node's
#   failed result, naming why, when they cannot be offered (nothing is offered or run then).
def _offer_skills(run: HostRun, node, visit: int, agent: str, folder: Path):
    from harness.host import workspace_skills as wsk

    if run.workspace is None:
        return _failed(f"{node.id} is offered skills from the run's working copy, and this "
                       "run has none")
    if machine_of(run, node):
        return _failed(f"{node.id}: skills from the working copy are not yet offered on a "
                       "machine")
    why = wsk.host_refusal(agent)
    if why:
        return _failed(f"{node.id}: {why}")
    try:
        got = wsk.offer(run.workspace, list(node.skills_from_workspace), folder / wsk.FOLDER)
    except (wsk.Refused, OSError) as exc:
        return _failed(f"{node.id} was not offered its skills from the working copy: {exc}")
    run.record(events.HostSkillsOffered(
        node=node.id, visit=visit, agent=agent, named=list(node.skills_from_workspace),
        skills=[{"name": s.name, "kind": s.kind, "source": s.source} for s in got.skills],
        files=[dict(f) for s in got.skills for f in s.files], left_out=list(got.left_out)))
    return got.pairs()


# Records host_extracted: the extracted agent node ``node`` is about to run (visit), with its
# provenance and ``staged``, the sha256 of each file staged for its jail (as staged now, by
# harness.host.extracted.staged_hashes; the run stages the same files again from the same
# sources).
def _record_extracted(run: HostRun, node, visit: int, agent, staged: dict) -> None:
    from harness.host import extracted as hx

    c = hx.credit(agent)
    run.record(events.HostExtracted(
        node=node.id, visit=visit, entry_id=c["entry"], agent=c["agent"], spec=c["spec"],
        spec_sha256=c["spec_sha256"], repo=c["repo"], commit=c["commit"], tag=c["tag"],
        licence=c["licence"], modified=c["modified"], prompts=c["prompts"],
        fidelity=c["fidelity"], staged=staged))


# Returns: True when the person's step decides on a code change to the person's repository:
#   the run has one and a copy of it, and the step shows a node that worked in the copy and
#   declares a change (files or candidate), or shows no node and the copy has changed; False for a
#   round that may change nothing (may_change_nothing) and did not.
def _decides_change(run: HostRun, node, results: dict) -> bool:
    if run.workspace is None or run.repo is None:
        return False
    if run.may_change_nothing and not changes(run).get("count"):
        return False
    if not node.of:
        return bool(changes(run).get("count"))
    return any((results.get(n) or {}).get("shared") and any(
        d.get("kind") in ("files", "candidate") for d in (results.get(n) or {}).get(
            "declared") or ()) for n in node.of)


# A person node: the owner's approval mode decides first (harness.host.apply.mode_decision:
# approve for them, or ask); asked, the run waits (a LangGraph interrupt, kept in the
# checkpoint) until a resume gives the decision. An approved code change is put into the
# person's repository as a branch (harness.host.apply.apply_change) only when Haskap's
# checks of exactly that change passed; otherwise the approval cannot stand and the step
# ends reject, with why.
# Returns: The node's result: outcome accept, revise or reject.
def _ask_person(run: HostRun, journal, node, visit: int, results: dict) -> dict:
    from harness.host import apply

    shown = [{"node": n, "status": (results.get(n) or {}).get("status", "not run"),
              "outputs": (results.get(n) or {}).get("outputs") or [],
              "note": (results.get(n) or {}).get("note", "")} for n in node.of]
    change = _decides_change(run, node, results)
    mode = apply.mode_decision(run, node, visit, results, change=change)
    if mode.get("decision") == "approved":
        answer = {"decision": "approve", "note": mode.get("why", ""),
                  "by": f"approval mode ({mode.get('mode')})"}
    else:
        answer = interrupt({"kind": "person", "node": node.id, "visit": visit,
                            "question": node.question or node.label or "Approve this work?",
                            "of": shown, "approval_mode": mode,
                            "not_reviewed": _not_reviewed(run, node, results)})
    answer = answer if isinstance(answer, dict) else {}
    decision = answer.get("decision")
    if decision not in DECISIONS:
        # Never read as approval.
        decision, why = "reject", f"an unreadable decision ({decision!r}) counts as reject"
    else:
        why = f"the person chose {decision}" if not str(answer.get("by") or "").startswith(
            "approval mode") else f"approved by the {answer['by']}"
    out = {"status": "completed", "outcome": DECISIONS[decision], "decision": decision,
           "note": str(answer.get("note") or "")[:4000],
           "by": str(answer.get("by") or "owner")[:80], "detail": why, "outputs": []}
    from harness.host import modifiers as mods

    to = mods.of(run, "deliverables_to") or {}
    if decision == "approve" and change:
        applied = apply.apply_change(run, node.id, by=out["by"])
        if applied.get("kept"):
            out["kept"] = applied
            out["detail"] = f"{why}; the change stays in the run, as this run was set to"
        else:
            out["applied"] = applied
        if not applied.get("ok"):
            # Approval cannot stand in for Haskap's checks of the change.
            out.update({"outcome": "reject", "detail": f"{why}, but the change was not applied: "
                                                       f"{applied.get('why')}"})
        elif not applied.get("kept"):
            out["detail"] = f"{why}; the change is on branch {applied['branch']} of " \
                            f"{applied['repo']}" + (
                "; open its pull request on the run page (Publish to GitHub)"
                if to.get("to") == "pull_request" else "")
    if decision == "approve" and to.get("to") == "folder":
        try:
            out["delivered_to"] = apply.deliver_to_folder(run, list(node.of), results,
                                                          to["folder"])
            out["detail"] += f"; its deliverables were copied to {to['folder']}"
        except OSError as exc:
            out["detail"] += f"; its deliverables could not be copied to {to['folder']}: {exc}"
    return out


# Returns: Why the work person step ``node`` decides was not reviewed by a model of another
#   family (a check of it that ran found none connected), or "".
def _not_reviewed(run: HostRun, node, results: dict) -> str:
    for c in run.workflow.nodes:
        r = results.get(c.id) or {}
        if c.type == "check" and r.get("not_reviewed") \
                and (not node.of or set(c.of) & set(node.of)):
            return str(r["not_reviewed"])
    return ""


# Runs one reviewing turn of a check's candidate checks: the host agent that is route's own
# client (host_agent_for), on model, in a folder of its own holding the candidate's files,
# given task; its verdict file is read afterwards. ``beside``: the families of the other reviewers.
# Returns: (the verdict document, "") or (None, why there is none).
def _review(run: HostRun, journal, check, visit: int, results: dict, model: str, role: str,
            task: str, cand: dict, beside=()) -> tuple[dict | None, str]:
    from harness.host import checks
    from harness.host.subcycle import Aside
    from harness.runtime import git_ops

    rnode = hw.AgentNode(type="agent", id=f"{check.id}-{role.split('_')[0]}-review",
                         agent=host_agent_for(model.split("/", 1)[0]), task=task,
                         workspace="own", model=model)
    # Each model given this turn has the candidate's files afresh. One that refuses gives its place to a
    # family that made none of the change; with none left the review is missing, never a pass.
    aside = Aside(fill=lambda ws: git_ops.export_tree(Path(cand["frozen"]), cand["commit"], ws),
                  verdict=checks.REVIEW_FILE, avoid=frozenset((*checks.authors(results), *beside)))
    res = _run_entry(run, journal, rnode, visit, results, aside=aside)
    ws = _inside(run.run_dir, str(res.get("workspace") or "")) or \
        run.host_dir / "nodes" / f"{rnode.id}-{visit}" / "workspace"
    if res.get("status") not in ("completed", "failed") or res.get("blocker"):
        return None, f"its turn ended {res.get('status')}: {str(res.get('detail'))[:300]}"
    # A turn its adapter read as failed (an empty closing message, say) still gave its
    # verdict when it wrote a whole one; with none, the review is missing, never a pass.
    doc, why = checks.read_review(ws)
    if doc is None and res.get("status") != "completed":
        why = f"its turn ended failed ({str(res.get('detail'))[:200]}) and {why}"
    if doc is not None:
        # (Who reviewed it in the end: the verdict is recorded as that model's. Never the reviewer's to say.)
        doc["reviewed_by"] = str(res.get("model") or model)
    return doc, why


# Runs catalog entry ``entry``'s scan for check node ``check``, on this computer, in a folder of its own
# holding ``files`` ({name: text}).
# Returns: (its result, the folder of its outputs).
def _scan(run: HostRun, journal, check, visit: int, results: dict, entry: str, task: str,
          files: dict[str, str]) -> tuple[dict, Path]:
    node = hw.EntryNode(type="entry", id=f"{check.id}-{entry}", entry=entry, entry_point="scan", task=task,
                        workspace="own", machine="local")
    folder = run.host_dir / "nodes" / f"{node.id}-{visit}"
    (folder / "workspace").mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (folder / "workspace" / name).write_text(text, encoding="utf-8")
    return _run_entry(run, journal, node, visit, results), folder / "outputs"


# Returns: Whether a step of the workflow works again when node ``nid``'s visit ``visit`` fails.
def _goes_back(wf: hw.HostWorkflow, nid: str, visit: int) -> bool:
    to, _key = choose(wf, nid, "failed", {f"{nid}#{k}": visit - 1 for k in range(len(wf.edges_from(nid)))})
    return any(n.id == to and n.type not in ("end", "person") for n in wf.nodes)


# A check node: Haskap's general checks of what the nodes it names produced, the same for
# every entry. Each output still exists, is unchanged since it was recorded and is what its
# kind says (harness.entries.kinds.check_file); a code change gets Haskap's candidate
# checks (harness.host.checks.run_checks: tests, fail-to-pass, protected paths, secrets,
# dependencies, independent reviews and the gate); every other result a review by a model
# of another family (harness.checks.review), given the task and the kill criteria; each
# report's quotations are looked for in the sources they cite (harness.checks.quotes); a
# measured result is measured again with the person's evaluator (harness.checks.remeasure);
# each kind the node requires must be among what was produced. Anything specialist is a
# catalog entry run as a check (an entry node's "check"), not part of this node. A result no
# model of another family could review passes here marked not reviewed, which the person's
# approval shows (harness.host.apply.checks_of).
# Returns: The node's result: outcome passed or failed, with every problem found.
def _check(run: HostRun, journal, node, visit: int, results: dict) -> dict:
    if node.custom_entry is not None:
        from harness.custom_entries import checking

        return checking.of_run(run, node, visit)
    from harness.entries import kinds as artifacts

    problems: list[str] = []
    have: set[str] = set()
    checked = 0
    code = False
    general: list[dict] = []
    reviewed_nodes: list[str] = []
    reports: list[tuple[str, dict, Path]] = []
    for src in node.of:
        r = results.get(src)
        if r is None:
            problems.append(f"{src} has not run")
            continue
        if r.get("status") != "completed":
            problems.append(f"{src} did not complete ({r.get('status')})")
        made_code = bool(r.get("shared")) and any(
            d.get("kind") in ("files", "candidate") for d in r.get("declared") or ())
        code = code or made_code
        # A code change has its own review; an entry run as a check is a check, not a result.
        others = not made_code and not r.get("as_check")
        for o in r.get("outputs") or ():
            checked += 1
            p = _inside(run.run_dir, str(o.get("path") or ""))
            name = f"{o.get('name')} of {src}"
            if p is None or not p.is_file():
                problems.append(f"{name} is missing")
            elif o.get("sha256") and _sha256(p) != o["sha256"]:
                problems.append(f"{name} changed after it was made")
            else:
                why = artifacts.check_file(str(o.get("kind")), p)
                if why:
                    problems.append(f"{name}: {why}")
                    continue
                have.add(str(o.get("kind")))
                if others:
                    general.append({"name": str(o.get("name") or p.name),
                                    "kind": str(o.get("kind")), "node": src, "path": str(p)})
                    if o.get("kind") == "report":
                        reports.append((src, o, p))
        if others and r.get("status") == "completed":
            reviewed_nodes.append(src)
    change: dict = {}
    done: dict = {}
    if code or "files" in node.kinds:
        change = changes(run)
        if change.get("count"):
            have.add("files")
            from harness.host import checks

            done = checks.run_checks(
                run, node, visit, results,
                lambda model, role, task, cand, **kw: _review(run, journal, node, visit, results,
                                                              model, role, task, cand, **kw),
                lambda entry, task, files: _scan(run, journal, node, visit, results, entry, task, files),
                fixed_first=_goes_back(run.workflow, node.id, visit))
            problems += done["problems"] or ([] if done["passed"] else
                                             ["Haskap's checks of the change did not pass"])
    review: dict = {}
    if general:
        review = _review_result(run, node, visit, results, reviewed_nodes, general)
        if review["status"] == "blocked":
            problems.append(f"the reviewer ({review['reviewer']}) blocked it: "
                            + "; ".join(review.get("findings") or [])[:1500])
        elif review["status"] == "failed":
            problems.append(review["detail"])
    quoted = [_quote_check(run, node, visit, results, src, o, p) for src, o, p in reports]
    for q in quoted:
        if not q["passed"]:
            from harness.checks import quotes

            problems.append(f"{q['output']}: {len(q['missing'])} of {q['quotes']} quotation(s) "
                            "are not in the source they cite: "
                            + "; ".join(quotes.words(q))[:1500])
    measured: dict = {}
    if node.measure is not None:
        measured = _remeasure(run, node, visit, results)
        if measured["status"] != "passed":
            problems.append(measured["detail"])
    for k in node.kinds:
        if not any(artifacts.satisfies(h, k) for h in have):
            problems.append("no change was made to the working copy" if k == "files"
                            else f"no {artifacts.words(k)} was produced")
    outcome = "failed" if problems else "passed"
    not_reviewed = " ".join(w for w in (
        str(done.get("not_reviewed") or ""),
        review.get("detail", "") if review.get("status") == "not_reviewed" else "") if w)
    detail = (f"checked {checked} output(s)"
              + (f" and {change['count']} changed file(s)" if change.get("count") else "")
              + (f" (candidate {done['candidate'].get('id')}: "
                 + ", ".join(f"{k} {v}" for k, v in sorted(done["checks"].items())) + ")"
                 if done.get("candidate") else "")
              + (f"; reviewed by {review['reviewer']}: {review['status']}"
                 if review.get("status") in ("passed", "blocked") else "")
              + (f"; not reviewed: {not_reviewed}" if not_reviewed else "")
              + (f"; {sum(q['quotes'] for q in quoted)} quotation(s) checked" if quoted else "")
              + (f"; measured {measured.get('measured')} against the claimed "
                 f"{measured.get('claimed')}" if measured.get("measured") is not None else "")
              + ("; " + "; ".join(problems) if problems else ""))
    return {"status": "completed", "outcome": outcome, "detail": detail[:4000],
            "problems": problems, "outputs": [], "change": change,
            "candidate": done.get("candidate") or {}, "checks": done.get("checks") or {},
            "review": review, "not_reviewed": not_reviewed,
            "quotes": quoted, "measure": measured}


# Returns: The task a result's reviewer is told: the run's goal and each node's own task.
def _task_of(run: HostRun, nodes) -> str:
    parts = [run.goal.strip()] if run.goal and run.goal.strip() else []
    for n in nodes:
        wn = run.workflow.node(n)
        t = str(getattr(wn, "task", "") or "").strip()
        if t and t not in parts:
            parts.append(t if len(nodes) == 1 else f"Step {n}: {t}")
    return "\n\n".join(parts)


# What a request of Haskap's own (a review: harness.checks.review; the comparison of two attempts:
#   harness.host.race) for step ``nid`` is made with on the run's budget; ``late`` is said when it has to
#   wait for the allowance.
# Returns: (admit(model): the id of the call it admits; settle(id); on_revoked(event), which records its
#   grant's end).
def asking(run: HostRun, nid: str, late: str):
    import uuid

    from harness.checks import review as rv
    from harness.record.budget import BudgetExceeded

    ledger = getattr(getattr(run.proxy, "state", None), "ledger", None)

    def admit(model: str) -> str:
        cid = f"review-{nid}-{uuid.uuid4().hex[:10]}"
        while ledger is not None:
            try:
                ledger.admit(call_id=cid, stage=rv.STAGE, role=rv.ROLE, model=model)
                break
            except BudgetExceeded as exc:
                if "no price is known" in str(exc):
                    raise rv.ReviewError(str(exc)) from None
                wait_for_allowance(nid, f"{late}: {exc}")
        return cid

    def settle(cid: str) -> None:
        if ledger is not None:
            ledger.settle(cid, cost=0.0, tokens=0, outcome="review")

    def revoked(e: dict) -> None:
        run.record(events.AdapterGrantRevoked(ticket_id=run.run_id, state=nid, **e))

    return admit, settle, revoked


# Runs the review by another model family of ``items`` (the outputs of ``nodes`` that are
# not a code change) for check ``node`` (harness.checks.review): on the first of the
# check's reviewers, the run's, its second connection, its own connection and the connected
# plans whose family made none of them; each request admitted on the run's budget (waiting
# for the allowance as an entry step does) and settled when answered, its grant's end
# recorded (adapter_grant_revoked, use review). Records host_result_check (check review).
# Returns: harness.checks.review.review's result.
def _review_result(run: HostRun, node, visit: int, results: dict, nodes: list[str],
                   items: list[dict]) -> dict:
    from harness.checks import review as rv

    by = rv.authors(results, nodes)
    pool = [*node.reviewers, *run.reviewers, run.second_model, run.model, *rv.connected()]
    tokens = sorted({t for m in by.values() for t in (m, m.split("/", 1)[-1])}
                    | {str((results.get(n) or {}).get("entry") or "") for n in nodes},
                    key=len, reverse=True)
    admit, settle, revoked = asking(run, node.id, "the review of the result was not started")

    # A report or document is judged against the documents it worked from (its folder).
    cites = {i["node"] for i in items if i["kind"] in ("report", "document")}
    sources = [str(p) for n in nodes if n in cites
               for p in [_inside(run.run_dir, str((results.get(n) or {}).get("workspace") or ""))]
               if p is not None]
    # The person's own notes to the steps that made the result: context for the reviewer,
    # who still decides (the quote check and every other check never read them).
    from harness.entries import steering

    out = rv.review(run=run, node=node.id, items=items, pool=pool, by=by,
                    task=_task_of(run, nodes), kill=list(node.kill_criteria),
                    tokens=[t for t in tokens if len(t) > 2], admit=admit, settle=settle,
                    on_revoked=revoked, sources=sources,
                    notes=steering.given_by_person(Path(run.run_dir), nodes))
    run.record(events.HostResultCheck(
        node=node.id, visit=visit, check="review", status=out["status"],
        detail=str(out.get("detail") or "")[:4000], model=str(out.get("reviewer") or ""),
        items=[{"finding": str(f)[:600]} for f in out.get("findings") or ()][:50]
        + [{"output": str(e.get("name") or e.get("output")), "observed":
            str(e.get("observed") or "")[:600], "quote": str(e.get("quote") or "")[:300]}
           for e in out.get("evidence") or ()][:50]))
    return out


# The quote check of report output ``o`` (at ``p``) of node ``src``: its quotations looked
# for in the sources it was given (the files of its working folder: harness.checks.quotes),
# and a quotation citing a web page in the page the run fetched before the report was
# written.
# Records host_result_check (check quotes).
# Returns: harness.checks.quotes.check's result, with "output" and "node".
def _quote_check(run: HostRun, node, visit: int, results: dict, src: str, o: dict,
                 p: Path) -> dict:
    from harness.checks import quotes

    r = results.get(src) or {}
    ws = _inside(run.run_dir, str(r.get("workspace") or ""))
    sources = quotes.sources_in(ws, skip={p.resolve()}) if ws is not None else {}
    # The web pages the run's entries had Haskap fetch and save before the report was
    # written: what a quotation citing one is checked against (nothing is fetched here).
    from harness.entries import search_service

    try:
        until = p.stat().st_mtime
    except OSError:
        until = 0.0
    pages = quotes.pages_of(search_service.pages_for_check(Path(run.run_dir), until=until))
    got = quotes.check(p.read_text(encoding="utf-8", errors="replace"), sources,
                       task=_task_of(run, [src]), pages=pages)
    got.update(output=f"{o.get('name')} of {src}", node=src, sources=len(sources))
    n = got["quotes"]
    detail = (f"{o.get('name')} of {src}: no quotation to check" if not n else
              f"{o.get('name')} of {src}: all {n} quotation(s) are in the sources they cite"
              if got["passed"] else
              f"{o.get('name')} of {src}: {len(got['missing'])} of {n} quotation(s) are not "
              "in the source they cite")
    run.record(events.HostResultCheck(
        node=node.id, visit=visit, check="quotes",
        status="passed" if got["passed"] else "failed", detail=detail,
        items=[{k: str(m.get(k) or "") for k in ("quote", "source", "why")}
               for m in got["missing"]][:100]))
    return got


# Re-measures the result of check ``node``'s measure (harness.checks.remeasure): the
# person's evaluator read from the repository at the run's base and hash-checked, run on a
# fresh copy of the measured node's working folder in the sandbox, and compared with the
# claim. Records host_result_check (check measure).
# Returns: {"status": passed | failed, "detail", "measured", "claimed", "difference",
#   "tolerance", "output"}.
def _remeasure(run: HostRun, node, visit: int, results: dict) -> dict:
    from harness.checks import remeasure as rm

    m = node.measure
    r = results.get(m.of) or {}
    out: dict = {"of": m.of, "evaluator": m.evaluator, "sha256": m.sha256,
                 "tolerance": m.tolerance, "relative": m.relative}
    try:
        if r.get("status") != "completed":
            raise rm.MeasureError(f"{m.of} did not complete, so there is nothing to measure")
        ws = _inside(run.run_dir, str(r.get("workspace") or ""))
        if ws is None or not ws.is_dir():
            raise rm.MeasureError(f"{m.of}'s working folder cannot be found")
        named = {str(o.get("name")): p for o in r.get("outputs") or ()
                 if (p := _inside(run.run_dir, str(o.get("path") or ""))) is not None}
        claim = m.claim if isinstance(m.claim, int | float) else m.claim.model_dump()
        out["claimed"] = rm.claimed(claim, named, str(r.get("detail") or ""))
        script = rm.evaluator(run.repo, run.base, m.evaluator, m.sha256)
        ran = rm.run(ws, run.host_dir / "measure" / f"{node.id}-{visit}", m.evaluator,
                     script, m.command, timeout=m.timeout_s)
        out.update(measured=ran["measured"], output=ran["output"])
        ok, diff = rm.within(ran["measured"], out["claimed"], float(m.tolerance), m.relative)
        out["difference"] = diff
        bound = f"{m.tolerance:g}" + (" of the claim" if m.relative else "")
        out["status"] = "passed" if ok else "failed"
        out["detail"] = (f"Your evaluator {m.evaluator} measured {ran['measured']:.6g}; the "
                         f"result claims {out['claimed']:.6g} (difference {diff:.3g}, allowed "
                         f"{bound})" + ("." if ok else ": the claim does not hold."))
    except rm.MeasureError as exc:
        out.update(status="failed", detail=f"The result could not be measured again: {exc}.")
    run.record(events.HostResultCheck(
        node=node.id, visit=visit, check="measure", status=out["status"],
        detail=out["detail"][:4000],
        items=[{k: str(out[k]) for k in ("measured", "claimed", "difference") if k in out}]))
    return out


# An end node: halts the run with its outcome.
def _end(run: HostRun, journal, node, visit: int, results: dict) -> dict:
    return {"status": "completed", "outcome": "completed", "detail": node.detail,
            "outputs": [], "halt": {"kind": node.outcome,
                                    "detail": node.detail or f"the workflow ended at {node.id}"}}


# A routes node: harness.host.routes drives its routes and brings their work together; it is
# given the run's state too, which its routes' steps go on from.
# Runs a node that holds parts of the flow: routes at the same time, a step two agents try, or an agent
#   leading a team.
def _parts(run: HostRun, journal, node, visit: int, results: dict, state: dict) -> dict:
    from harness.host import lead, race, routes

    do = race.run_race if getattr(node, "race", None) is not None else \
        routes.run_routes if node.type == "routes" else lead.run_lead
    return do(run, journal, node, visit, results, state)


ACTIONS = {"entry": _run_entry, "agent": _run_entry, "extracted": _run_entry,
           "person": _ask_person,
           "check": _check, "end": _end}


# A checkpoint before step ``node`` (its checkpoint modifier, harness.host.modifiers, without
# an own step to stop after): the run waits for the person before the step starts, once per
# visit (a LangGraph interrupt, kept in the checkpoint), as a person step does. Go on (approve)
# runs it; anything else ends the run there.
# Returns: None to run the step; the halt ({kind, detail}) when the person said not to.
def _checkpoint(run: HostRun, node, visit: int) -> dict | None:
    from harness.host import modifiers as mods

    s = mods.of(run, "checkpoint", node.id) if node.type in ("entry", "agent", "extracted") \
        else None
    if s is None or s.get("after_own"):
        return None
    answer = interrupt({"kind": "person", "node": node.id, "visit": visit, "checkpoint": True,
                        "question": s.get("question") or f"Go on with {node.label or node.id}?",
                        "of": [], "approval_mode": {}, "not_reviewed": ""})
    answer = answer if isinstance(answer, dict) else {}
    if answer.get("decision") == "approve":
        return None
    return {"kind": "external_blocker",
            "detail": f"you stopped the run before {node.id} at its checkpoint"
                      + (f": {str(answer.get('note'))[:500]}" if answer.get("note") else "")}


# ------------------------------------------------------------------ routing

# Chooses the edge out of node nid for its outcome: the first whose `when` holds and whose
# max is not used up.
# Returns: (target node id or workflow.END, the edge's key), or (None, (kind, why)) when no
#   edge can be taken: target_unmet when bounded edges were used up, else external_blocker.
def choose(wf: hw.HostWorkflow, nid: str, outcome: str, taken: dict):
    exhausted = False
    for k, e in enumerate(wf.edges_from(nid)):
        if e.when and outcome not in e.when:
            continue
        key = f"{nid}#{k}"
        if e.max is not None and int(taken.get(key, 0)) >= e.max:
            exhausted = True
            continue
        return e.to, key
    if exhausted:
        return None, ("target_unmet", (f"{nid} ended {outcome} and the edges it may take "
                                       "then were used up"))
    return None, ("external_blocker", f"no edge leads on from {nid} when it ends {outcome}")


# Returns: Whether the step itself failed (it did not do its work) and the edge taken from it
#   names no outcome (so it is taken after anything) and leads on to a completed end: a
#   failure the workflow does not handle must not end the run as completed.
def _unhandled_failure(wf: hw.HostWorkflow, node, result: dict, target: str) -> bool:
    if node.type == "end" or result.get("status") != "failed":
        return False
    outcome = str(result.get("outcome"))
    if any(outcome in e.when for e in wf.edges_from(node.id)):
        return False
    if target == hw.END:
        return True
    to = next((n for n in wf.nodes if n.id == target), None)
    return to is not None and to.type == "end" and to.outcome == "completed"


# Returns: The LangGraph node function of a host node: bound checks, its action, its edge,
#   its host_step event, and the state update.
def _node_fn(run: HostRun, journal, node):
    wf = run.workflow

    def fn(state: HostState) -> dict:
        steps = int(state.get("steps") or 0)
        results = dict(state.get("results") or {})
        visits = dict(state.get("visits") or {})
        taken = dict(state.get("taken") or {})
        trail = list(state.get("trail") or [])
        if steps >= wf.max_steps:
            halt = {"kind": "resources_exhausted", "at": node.id,
                    "detail": f"the workflow's bound of {wf.max_steps} node runs was reached "
                              f"before {node.id}"}
            return {"route": GRAPH_END, "halt": halt}
        visit = int(visits.get(node.id, 0)) + 1
        # (Where it all stands, so the person can go back to here: harness.host.go_back.)
        step_starts.keep(run, node, visit, state)
        halted = _checkpoint(run, node, visit)
        if halted is not None:
            return {"route": GRAPH_END, "halt": {**halted, "at": node.id}}
        if hw.parts_of(node) or getattr(node, "race", None) is not None:
            result = _parts(run, journal, node, visit, results, state)
            # What the steps of its routes, or of its team, did is the run's, as if they had run here.
            merge = result.pop("merge")
            results.update(merge["results"])
            visits.update(merge["visits"])
            taken.update(merge["taken"])
            trail += merge["trail"]
            steps += merge["steps"]
        else:
            result = ACTIONS[node.type](run, journal, node, visit, results)
        halt = result.pop("halt", None)
        nxt = ""
        if halt is None:
            target, key = choose(wf, node.id, str(result.get("outcome")), taken)
            if target is None:
                halt = {"kind": key[0], "detail": key[1]}
            elif _unhandled_failure(wf, node, result, target):
                halt = {"kind": "external_blocker",
                        "detail": f"{node.id} failed, so the run stopped there (the workflow "
                                  f"names no way on after a failure): {str(result.get('detail') or 'no reason given')[:1000]}"}
            else:
                taken[key] = int(taken.get(key, 0)) + 1
                nxt = target
        results[node.id] = result
        visits[node.id] = visit
        run.record(events.HostStep(
            node=node.id, node_type=node.type, visit=visit, status=str(result.get("status")),
            outcome=str(result.get("outcome")), detail=str(result.get("detail") or "")[:4000],
            detail_say=result.get("detail_say") if isinstance(result.get("detail_say"), dict)
            else None,
            next=nxt, taken_up=bool(result.get("taken_up")),
            outputs=[{"kind": str(o.get("kind")), "path": str(o.get("path")),
                      "sha256": str(o.get("sha256") or "")}
                     for o in result.get("outputs") or ()]))
        update = {"results": results, "visits": visits, "taken": taken, "steps": steps + 1,
                  "trail": trail + [node.id]}
        if halt is not None:
            update.update(route=GRAPH_END, halt={**halt, "at": node.id})
        else:
            update["route"] = GRAPH_END if nxt == hw.END else nxt
        return update

    return fn


# Returns: The host workflow compiled into a LangGraph graph with checkpointer: one node per
#   host node, each followed by a conditional edge to the node its result chose.
def build(run: HostRun, checkpointer):
    from harness.host.journal import Journal

    # LangSmith's tracing stays off: nothing about a run leaves this computer that way.
    os.environ["LANGSMITH_TRACING"] = "false"
    os.environ["LANGCHAIN_TRACING_V2"] = "false"
    journal = Journal(run.host_dir)
    g = StateGraph(HostState)
    targets = {n.id: n.id for n in run.workflow.nodes}
    targets[GRAPH_END] = GRAPH_END
    for n in run.workflow.nodes:
        g.add_node(n.id, _node_fn(run, journal, n))
        g.add_conditional_edges(n.id, _router, targets)
    g.add_edge(START, run.workflow.start)
    return g.compile(checkpointer=checkpointer)


def _router(state: HostState) -> str:
    return state.get("route") or GRAPH_END


# ------------------------------------------------------------------ driving

# A host run's graph with its checkpoint in the run folder: start it, resume it, read where
# it is.
class Host:

    def __init__(self, run: HostRun) -> None:
        self.run = run
        self.saver = FileSaver(run.host_dir / CHECKPOINT)
        self.graph = build(run, self.saver)
        self.config = {"configurable": {"thread_id": run.thread_id},
                       "recursion_limit": run.workflow.max_steps + 10}

    # Returns: LangGraph's snapshot of the run's latest checkpoint.
    def snapshot(self):
        return self.graph.get_state(self.config)

    # Returns: True when the run has a checkpoint.
    def started(self) -> bool:
        return bool(self.snapshot().values)

    # Starts the run from its start node: records host_started, keeps the workflow and its
    # working copy's baseline, then drives it.
    # Returns: The run's status (status()).
    # Errors: HostError when it has started already.
    def start(self) -> dict:
        if self.started():
            raise HostError("this run has started already; resume it")
        wf = self.run.workflow
        write_json(self.run.host_dir / WORKFLOW, wf.dump())
        if self.run.workspace is not None:
            if self.run.run_keys:
                # The keys the person gave this run, in its .env before the baseline, so the
                # file is never counted as the run's change (taken out again in _end).
                from harness.host import run_key_files

                run_key_files.write(self.run.workspace, self.run.host_dir, self.run.run_keys)
            write_json(self.run.host_dir / BASELINE, snapshot(self.run.workspace))
        self._started(resumed=False)
        return self._drive({"results": {}, "visits": {}, "taken": {}, "steps": 0,
                            "trail": []})

    # Resumes the run where its checkpoint left it: with the person's decision when it
    # waits for one (decision: {"decision": approve|revise|reject, "note", "by"}), else from
    # the next node (after a pause or a crash).
    # Returns: The run's status.
    # Errors: HostError when it has not started, has ended, or waits for a decision that
    #   was not given (or is not one of DECISIONS).
    def resume(self, decision: dict | None = None) -> dict:
        snap = self.snapshot()
        if not snap.values:
            raise HostError("this run has not started")
        from harness.host import live_driving

        to = live_driving.take_route(Path(self.run.run_dir))
        if to is not None and not snap.interrupts:
            # Its plan was changed after a step: it goes on where the change says.
            self.graph.update_state(self.config, {"route": to["to"]}, as_node=to["after"])
            snap = self.snapshot()
        # (A question of one of several routes says which: its answer carries that back.)
        asked = {k: v for k, v in ((snap.interrupts[0].value or {}) if snap.interrupts
                                   else {}).items() if k == "ask"}
        if snap.interrupts and (snap.interrupts[0].value or {}).get("kind") in ("budget",
                                                                               "machine",
                                                                               "pause"):
            # Paused at its allowance (or before a step its machine could not take): the step
            # runs again, checked against the allowance this resume was given (raised, or not)
            # and the machine it now goes to.
            self._started(resumed=True)
            return self._drive(Command(resume={"allowance": True, **asked}))
        if snap.interrupts:
            if not isinstance(decision, dict) or decision.get("decision") not in DECISIONS:
                node = (snap.interrupts[0].value or {}).get("node", "")
                raise HostError(f"the run waits for a person's decision at {node}: give "
                                f"{', '.join(DECISIONS)}")
            self._started(resumed=True)
            return self._drive(Command(resume={**decision, **asked}))
        if not snap.next:
            raise HostError("this run has ended")
        self._started(resumed=True)
        return self._drive(None)

    def _started(self, *, resumed: bool) -> None:
        wf = self.run.workflow
        self.run.record(events.HostStarted(
            workflow=wf.name, workflow_sha256=hw.sha256(wf), start=wf.start,
            max_steps=wf.max_steps, nodes=len(wf.nodes), thread_id=self.run.thread_id,
            resumed=resumed))

    # Runs the graph from inp until it ends, waits for a person, or a pause is asked for
    # between nodes; records that and writes host/status.json.
    # Returns: The run's status.
    def _drive(self, inp) -> dict:
        live = self.run.host_dir / LIVE
        write_json(live, {"pid": os.getpid(), "since": _now()})
        try:
            return self._drive_once(inp)
        finally:
            with contextlib.suppress(OSError):
                live.unlink()

    # _drive's work, while host/live.json names this process.
    def _drive_once(self, inp) -> dict:
        from harness.runtime import pause_request

        run_dir = Path(self.run.run_dir)
        try:
            for chunk in self._stream(inp):
                if "__interrupt__" in chunk:
                    continue
                if self.run.live and not pause_request.pause_requested(run_dir):
                    changed = self._looked_at(run_dir)
                    if changed is not None:
                        return changed
                if not pause_request.pause_requested(run_dir):
                    continue
                snap = self.snapshot()
                if not snap.next:
                    continue
                with contextlib.suppress(OSError):
                    (run_dir / pause_request.PAUSE_FILE).rename(
                        run_dir / f"{pause_request.PAUSE_FILE}.taken")
                self.run.record(events.HostPaused(node=snap.next[0], reason="owner"))
                return self._status("paused", node=snap.next[0], reason="owner",
                                    detail=f"paused by the owner before {snap.next[0]}")
        except GraphRecursionError:
            return self._end({"kind": "resources_exhausted",
                              "detail": "LangGraph's step limit for this workflow was reached"})
        snap = self.snapshot()
        if snap.interrupts and (snap.interrupts[0].value or {}).get("kind") == "pause":
            # Routes that run at the same time all stopped where the owner's pause found them, or
            # Haskap's stop at a step of one.
            node = str((snap.interrupts[0].value or {}).get("node"))
            if (snap.interrupts[0].value or {}).get("reason") == "plan":
                self.run.record(events.HostPaused(node=node, reason="plan"))
                return self._status("paused", node=node, reason="plan",
                                    detail="stopped for the plan to be changed")
            with contextlib.suppress(OSError):
                (run_dir / pause_request.PAUSE_FILE).rename(
                    run_dir / f"{pause_request.PAUSE_FILE}.taken")
            self.run.record(events.HostPaused(node=node, reason="owner"))
            return self._status("paused", node=node, reason="owner",
                                detail=f"paused by the owner in {node}")
        if snap.interrupts and (snap.interrupts[0].value or {}).get("kind") in ("budget",
                                                                               "machine"):
            ask = snap.interrupts[0].value or {}
            kind = str(ask.get("kind"))
            self.run.record(events.HostPaused(node=str(ask.get("node")), reason=kind,
                                              question=str(ask.get("detail") or "")[:2000]))
            return self._status("paused", node=str(ask.get("node")), reason=kind,
                                detail=str(ask.get("detail") or ""))
        if snap.interrupts:
            ask = snap.interrupts[0].value or {}
            self.run.record(events.HostPaused(node=str(ask.get("node")), reason="person",
                                              question=str(ask.get("question") or "")))
            return self._status("waiting", node=str(ask.get("node")), reason="person",
                                question=str(ask.get("question") or ""), shown=ask.get("of"),
                                approval_mode=ask.get("approval_mode") or {},
                                not_reviewed=str(ask.get("not_reviewed") or ""))
        if snap.next:
            return self._status("paused", node=snap.next[0], detail="stopped between nodes")
        return self._end(snap.values.get("halt") or {
            "kind": "completed", "detail": "the workflow reached its end"})

    # Runs the graph from ``inp``. A plan changed while its routes ran (harness.host.routes) is taken
    #   up before the next step.
    # Yields: Its updates, one a step.
    def _stream(self, inp):
        from harness.host import routes

        while True:
            now = None
            for chunk in self.graph.stream(inp, self.config, stream_mode="updates",
                                           durability="sync"):
                yield chunk
                if self.run.live and "__interrupt__" not in chunk:
                    now = routes.newer(self.run.workflow, routes.plan_now(self.run))
                    if now is not None:
                        break
            if now is None or not self.snapshot().next:
                return
            self.run = replace(self.run, workflow=now)
            self.graph, inp = build(self.run, self.saver), None
            self.config["recursion_limit"] = now.max_steps + 10

    # After a step of the plan, or checks that did not pass, waits for Haskap to look at it
    #   (harness.host.live_driving).
    # Returns: The run's status when it stops here for its plan to be changed, else None.
    def _looked_at(self, run_dir: Path) -> dict | None:
        from harness.host import live_driving, replan
        from harness.runtime import pause_request

        snap = self.snapshot()
        trail = list((snap.values or {}).get("trail") or [])
        node = self.run.workflow.node(trail[-1]) if trail and snap.next else None
        if node is None:
            return None
        result = (snap.values.get("results") or {}).get(node.id) or {}
        if node.type not in (*replan.WORK, "routes") and not (
                node.type == "check" and result.get("outcome") != "passed"):
            return None
        ask = {"n": int(snap.values.get("steps") or 0), "at": node.id, "type": node.type,
               "status": str(result.get("status") or ""),
               "outcome": str(result.get("outcome") or ""),
               "detail": str(result.get("detail") or "")[:4000], "next": snap.next[0],
               "trail": trail}
        go = live_driving.wait(run_dir, ask,
                               lambda: bool(pause_request.pause_requested(run_dir)))
        if go != "pause":
            return None
        self.run.record(events.HostPaused(node=snap.next[0], reason="plan"))
        return self._status("paused", node=snap.next[0], reason="plan",
                            detail="stopped for the plan to be changed")

    def _end(self, halt: dict) -> dict:
        values = self.snapshot().values or {}
        change = changes(self.run)
        if change:
            write_json(self.run.host_dir / CHANGES, change)
        if self.run.run_keys and self.run.workspace is not None:
            # The keys come out of the working folder once the run has ended.
            from harness.host import run_key_files

            run_key_files.remove(self.run.workspace, self.run.host_dir)
        steps = int(values.get("steps") or 0)
        self.run.record(events.HostEnded(kind=halt["kind"], detail=str(halt["detail"])[:4000],
                                         steps=steps))
        results = values.get("results") or {}
        applied = next((r["applied"] for r in (results.get(n) or {} for n in reversed(
            list(values.get("trail") or []))) if isinstance(r.get("applied"), dict)
            and r["applied"].get("ok")), None)
        return self._status("ended", outcome=halt["kind"], detail=str(halt["detail"]),
                            node=str(halt.get("at") or ""), steps=steps,
                            change_count=int(change.get("count") or 0),
                            **({"applied": applied} if applied else {}))

    # Writes host/status.json and returns it: the status, the trail of nodes run so far and
    # the details given.
    def _status(self, status: str, **detail) -> dict:
        values = self.snapshot().values or {}
        doc = {"status": status, "run_id": self.run.run_id, "thread_id": self.run.thread_id,
               "trail": list(values.get("trail") or []), **detail}
        ledger = getattr(getattr(self.run.proxy, "state", None), "ledger", None)
        if ledger is not None:
            write_json(self.run.host_dir / "ledger.json", ledger.summary())
        write_json(self.run.host_dir / STATUS, doc)
        return doc

    # Returns: Each node's last result as the checkpoint holds it.
    def results(self) -> dict:
        return dict((self.snapshot().values or {}).get("results") or {})
