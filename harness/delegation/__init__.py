# harness/delegation/__init__.py
# Purpose: Delegation: admits, runs and records a helper an agent asks for.
# Used by: harness.agents.chain, harness.agents.sdk_stages, harness.catalog, harness.cli,
#   harness.record.resume_identity, and 11 other modules.
#
# One tree per run, one lifecycle for every role that may ask (PERMISSIONS).
# The request is the delegate tool (harness.delegation.tool), served to API
# roles through the SDK and to plan roles through Haskap's tool server
# (harness.subscription.tool_server); this module decides everything else:
#   * Admission, in one critical section (the tree's lock), so concurrent
#     requests cannot pass a limit or share an id: depth, the total number of
#     helpers in the run (a resumed run's included), the run's deadline,
#     whether the run has stopped dispatching, and that dependencies and
#     follow-ups name helpers of the same agent. The same assignment asked
#     twice by the same agent is the same helper. A refusal says which limit
#     refused it. Delegation never raises a limit.
#   * Who runs a helper: an instance of a child template declared under the
#     lead in the run's definition (parameters.agents,
#     harness.delegation.agents), on that template's own chain, credential,
#     capabilities and its kind's permissions, never its parent's model or
#     connection. A lead with no helper declared under it, or naming one that
#     is not, is refused. A tree whose run declares no agents (the resume
#     preview's, harness.workflow.blueprint_run.recorded_tree) offers no helper.
#   * Execution: a normal role call through run_traced_role() as the helper role
#     (harness.delegation.runner): ledger admission carved from the asking
#     call when that call holds money (a plan call holds none, so an API helper
#     of a plan lead is admitted against the run's allowance), the path guard,
#     spans, a conversation key and its own workspace. Which chain entry ran is
#     recorded as it runs (note_ran()), with its model family, because a
#     family that wrote any of a candidate never reviews it.
#   * Scheduling: helpers run concurrently up to Limits.concurrency and, per
#     billing route and account, up to Limits.route_cap(); they also pass the
#     provider and plan gates every role call passes, and an agent waiting for
#     its helpers lends its places to them (harness.delegation.gates).
#   * Stops: a spending stop or a plan limit anywhere stops dispatch in the
#     whole run (halt()): no helper and no role call starts (paused_by(), read
#     by run_traced_role()); calls already sent settle. The person's stop (the
#     run task being cancelled) and the run's end (close()) do the same.
#     Whether a helper starts is decided at its start, under the tree's lock,
#     so one admitted just before a stop never starts after it. When a helper
#     hit the stop, the agent at the top of its branch is cancelled with the
#     same stop. When an agent ends, its unfinished helpers end with it and are
#     waited for STOP_WAIT_SECONDS at most; a builder's helper commits what it
#     reached, marked interrupted, and nothing interrupted is ever integrated.
#     A helper at work is bounded by the run's time limit too.
#   * Records: every request, admission, refusal, chain entry, end,
#     integration, halt and checkpoint is an audit event, and the tree is kept
#     on disk on every change (harness.delegation.durable). A resumed run takes
#     over the tree of the run it continues: finished helpers are replayed,
#     unfinished ones run again only when their agent asks, and a claim makes
#     two resumes of one run run each of them once.
# Review helpers inherit the reviewer's masking (the candidate's opaque label,
# never a branch, builder or model); their findings go to the reviewer, whose
# verdict stays the only one (harness.review.blind). At every depth below a
# reviewer (_reviewing()), a helper starts on a model of a family that wrote
# none of the candidate (_independent_start()) and gives no verdict; nothing in
# that tree can edit, because permissions only shrink going down. A builder
# takes a helper's changes only through integrate(); the model families of every
# helper whose work a candidate holds are kept from reviewing it
# (integrated_by()).

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import contextvars
import hashlib
import json
import secrets
import threading
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from harness.delegation import agents as agent_mod
from harness.delegation import durable, gates, handoff

# Which roles may ask, and what their helpers may do: the asking role's
# permissions, never more.
#
# * builder: a worktree of its own, cut from the builder's current files;
#   its work reaches the candidate only when the builder integrates it.
# * reviewers: a private copy of the reviewer's sanitized snapshot; nothing
#   it does reaches what is reviewed, and the reviewer's verdict is the only
#   one.
# * readers: research, the coordinator, the planner, the spec agent, the
#   dependency check, escalation and the test engineer read the repository
#   to answer; their helpers read it too and change nothing.
# * none: the browser roles judge the running application through one
#   brokered browser session, which a helper cannot share or copy, and are
#   kept from the repository a reader helper would read; the visual
#   inspector sees only its own capture's tiles, which a helper is not given;
#   the model check is never part of a team.
# * a helper's own helpers keep the helper's permissions: the kind of a
#   child template is its lead's (``harness.delegation.agents.kind_of``).
PERMISSIONS = {
    "builder": "builder",
    "security_reviewer": "reviewer",
    "architecture_reviewer": "reviewer",
    "rnd_compare": "reader",
    "spec": "reader",
    "planner": "reader",
    "synthesizer": "reader",
    "dependency_check": "reader",
    "escalation": "reader",
    "test_engineer": "reader",
    # An evaluator's verdict is its own: it may not hand any of it to a helper.
    "evaluator": None,
    # The Documentation role changes Markdown only, in its own copy: a helper
    # with any write permission would hold more than it does, so it asks none.
    "documentation": None,
    "helper": None,
}
WAIT_SECONDS = 1800
# Conservative defaults for what a definition does not set:
# * a subscription account's helpers running at once (its quota and its
#   concurrent sessions are shared with the run's own roles), and
# * how long an agent that ends gives its helpers to stop and save their
#   work before the run records them as not stopped in time (a plan turn
#   may take up to a minute to end).
SUBSCRIPTION_HELPERS = 2
STOP_WAIT_SECONDS = 90
CLAIM_POLL_SECONDS = 0.2
ACTIVE = frozenset({"queued", "admitted", "running"})
TERMINAL = frozenset({"done", "failed", "cancelled", "refused", "replayed", "interrupted"})
FINISHED = frozenset({"done", "replayed"})


# Returns: True for a failed helper whose own task failed (its error does not
#   start "stopped:" or "not started:") and that left no partial work, so a
#   resume has nothing to take up.
def task_failed(error: str, partial: bool = False) -> bool:
    return not partial and not str(error or "").startswith(("stopped:", "not started:"))


# A run's delegation limits from its definition: whether it is enabled, the
# depth, the total helpers, the concurrency, and the per-account
# (subscription) and per-route (API) caps.
@dataclass(frozen=True)
class Limits:
    enabled: bool = False
    max_depth: int = 2
    max_children: int = 6
    concurrency: int = 3
    # Helpers at once on one subscription account, and on one API route
    # (0: the tree's concurrency).
    subscription_concurrency: int = SUBSCRIPTION_HELPERS
    api_concurrency: int = 0

    # Returns: The limits from a definition's parameters.delegation, with defaults
    #   for what it leaves out (concurrency at least 1).
    # Errors: ValueError or TypeError through int() for a non-numeric value.
    @classmethod
    def of(cls, params: dict | None) -> Limits:
        d = (params or {}).get("delegation") or {}
        if not isinstance(d, dict):
            return cls()
        return cls(enabled=bool(d.get("enabled")), max_depth=int(d.get("max_depth", 2)),
                   max_children=int(d.get("max_children", 6)),
                   concurrency=max(1, int(d.get("concurrency", 3))),
                   subscription_concurrency=max(1, int(d.get("subscription_concurrency",
                                                             SUBSCRIPTION_HELPERS))),
                   api_concurrency=max(0, int(d.get("api_concurrency", 0))))

    # Returns: How many helpers may run at once on one route of this billing: for
    #   a subscription the lower of its cap and the concurrency, else the API cap
    #   (or the concurrency); at least 1.
    def route_cap(self, billing: str) -> int:
        if billing == "subscription":
            return max(1, min(self.subscription_concurrency, self.concurrency))
        return max(1, self.api_concurrency or self.concurrency)

    # Returns: The limits as a dict, with the effective route caps.
    def view(self) -> dict:
        return {"enabled": self.enabled, "max_depth": self.max_depth,
                "max_children": self.max_children, "concurrency": self.concurrency,
                "subscription_concurrency": self.route_cap("subscription"),
                "api_concurrency": self.route_cap("api")}


# The agent that asks: its role, what it works in, its place in the tree (a
# helper asking has a depth and node id), what its call ran with, the gates it
# holds (lent while it waits) and its role call's task.
@dataclass
class Parent:
    label: str
    role: str
    stage: str
    spec: Any
    permissions: str
    workspace: Path | None = None
    repo: Path | None = None
    git_dir: Path | None = None
    worktree_root: Path | None = None
    depth: int = 0
    node_id: str = ""
    identity: dict = field(default_factory=dict)
    # What the parent's call ran with (tracer, ledger, run id, audit, config,
    # config path, guard log, conversation stores), for its helpers' calls.
    call: dict = field(default_factory=dict)
    # The web tools the parent has (harness.research.run): its helpers have
    # these or none.
    web: frozenset = frozenset()
    # The role whose billing route the parent's calls take: a helper's is its
    # own template's engine role
    # (``helper``, or ``builder`` for a child that is a Lead Builder), the
    # role the run's billing routes name for its entries.
    billing_role: str = ""
    # The declared agent this parent is: a team slot (``builder-a``,
    # ``research``, ``security-reviewer``...) or, for a helper, its child
    # template's id. Where the helpers it may ask for are declared; set by
    # ``offer`` when the run declares agents and the call did not say.
    agent_id: str = ""
    # What its helpers are handed besides their assignment: the findings that
    # apply, the commit the work started from.
    brief: dict = field(default_factory=dict)
    # The places it holds in concurrency gates, lent while it waits.
    gates: list = field(default_factory=list)
    # Its own role call, as a task a helper's stop can end.
    call_task: Any = field(default=None, repr=False)
    # Set when its conversation is interrupted: its tool stops waiting.
    stopping: threading.Event = field(default_factory=threading.Event, repr=False)


# One helper: its identity, assignment, the template and chain it is an
# instance of, the chain entries that ran it, where it worked, its state and
# times, and its result. serves is the permission of the lead it works for
# ("reviewer" at every depth below a reviewer).
@dataclass
class Node:
    id: str
    handle: str
    parent: str
    parent_node: str
    depth: int
    role: str
    permissions: str
    task: str
    context: str
    depends_on: list[str]
    follow_up_of: str
    key: str
    expected_output: str = ""
    scope: list[str] = field(default_factory=list)
    checks: list[str] = field(default_factory=list)
    run_id: str = ""
    stage: str = ""
    round: int | None = None
    ticket_id: str = ""
    candidate_id: str = ""
    billing_role: str = ""
    model: str = ""
    route: str = ""
    billing: str = ""
    account: str = ""
    # The child template this helper is an instance of (``parameters.agents``
    # id and profile), and its chain as declared; "" and empty for a request
    # refused before a template was found.
    agent: str = ""
    profile: str = ""
    chain: list[dict] = field(default_factory=list)
    # The chain entries that actually ran this helper's work, in order, each
    # ``{route, model, family, billing, account, reason}``. The families of
    # these are the ones its work carries.
    entries: list[dict] = field(default_factory=list)
    # The chain entry it starts on: the first, or for a review helper the
    # first whose family did not write the candidate (``chain`` skips the
    # others, as it does for any reviewer).
    start: int = 0
    # The entries before ``start`` that were passed over, each with its reason
    # (the family of that entry wrote part of the candidate).
    skipped: list[dict] = field(default_factory=list)
    # What the lead it works for may do (``builder``, ``reviewer``, ``reader``),
    # which a helper's own permissions may be fewer than: a reader under a
    # reviewer is still a reviewer's helper, held to the same family rule. Below
    # a reviewer it is ``reviewer`` at every depth: a reader lead's own helpers
    # are still a review's.
    serves: str = ""
    status: str = "queued"
    workspace: str = ""
    branch: str = ""
    base: str = ""
    tip: str = ""
    patch: str = ""
    changed_files: list[str] = field(default_factory=list)
    out_of_scope: list[str] = field(default_factory=list)
    result: dict | None = None
    error: str = ""
    requested: float = 0.0
    started: float = 0.0
    ended: float = 0.0
    integrated: bool = False
    conflicts: list[str] = field(default_factory=list)
    call_ids: list[str] = field(default_factory=list)
    # Did not stop within STOP_WAIT_SECONDS of being asked to.
    outstanding: bool = False
    # For a helper of the run being resumed: {"run", "node", "status"}.
    origin: dict = field(default_factory=dict)
    stop_as: str = field(default="", repr=False)
    held: list = field(default_factory=list, repr=False)
    task_ref: Any = field(default=None, repr=False)
    future: Any = field(default=None, repr=False)

    # Returns: The identity the helper's calls carry on spans and records:
    #   "<parent label>.<id>".
    @property
    def builder_id(self) -> str:
        return f"{self.parent}.{self.id}"

    # Returns: The helper as its parent sees it (handoff.for_parent()).
    def view(self, *, full: bool = True) -> dict:
        return handoff.for_parent(self, full=full)

    # Returns: The helper as tree.json holds it (context and error cut to 2000
    #   characters, the result summarised, its record path once it has ended).
    def record(self) -> dict:
        r = self.result or {}
        out = {
            "id": self.id, "status": self.status, "parent": self.parent,
            "parent_role": self.role, "parent_node": self.parent_node, "depth": self.depth,
            "builder_id": self.builder_id, "run_id": self.run_id, "stage": self.stage,
            "round": self.round, "ticket_id": self.ticket_id, "candidate_id": self.candidate_id,
            "task": self.task, "expected_output": self.expected_output, "scope": self.scope,
            "checks": self.checks, "context": self.context[:2000],
            "depends_on": self.depends_on, "follow_up_of": self.follow_up_of, "key": self.key,
            "permissions": self.permissions, "model": self.model, "route": self.route,
            "billing": self.billing, "account": self.account, "billing_role": self.billing_role,
            "agent": self.agent, "profile": self.profile, "chain": self.chain,
            "entries": self.entries, "start": self.start, "skipped": self.skipped,
            "serves": self.serves,
            "families": families_of(self),
            "workspace": self.workspace, "branch": self.branch, "base": self.base,
            "tip": self.tip, "changed_files": self.changed_files,
            "out_of_scope": self.out_of_scope, "integrated": self.integrated,
            "conflicts": self.conflicts, "error": self.error[:2000],
            "requested": self.requested, "started": self.started, "ended": self.ended,
            "call_ids": self.call_ids, "outstanding": self.outstanding,
            "origin": {k: v for k, v in self.origin.items() if k != "patch"},
            "summary": str(r.get("report") or "")[:500],
            "incomplete": len(r.get("incomplete") or []),
            "tests": [{"command": str(t.get("command"))[:300], "outcome": t.get("outcome")}
                      for t in (r.get("tests") or []) if isinstance(t, dict)][:50],
        }
        if self.status in TERMINAL:
            out["record"] = f"{durable.DIR}/{self.id}.json"
        return out


TREE: ContextVar[DelegationTree | None] = ContextVar("haskap_delegation", default=None)
# The call ids a running helper spends under (its role call's hold or plan
# call), for its record and the checkpoint's outstanding calls.
HELPER_CALLS: ContextVar[list | None] = ContextVar("haskap_helper_calls", default=None)
_HANDLES: dict[str, tuple[DelegationTree, Parent, contextvars.Context]] = {}
_HANDLES_LOCK = threading.Lock()


# Returns: (tree, parent, context) a delegate tool handle names, or None.
def lookup(handle: str) -> tuple[DelegationTree, Parent, contextvars.Context] | None:
    with _HANDLES_LOCK:
        return _HANDLES.get(handle)


# Notes that the current helper's role call was admitted under call_id (for
# its record and the checkpoint's outstanding calls).
def note_call(call_id: str) -> None:
    calls = HELPER_CALLS.get()
    if calls is not None and call_id and call_id not in calls:
        calls.append(call_id)


# The helper whose role call the current task is running (set by
# ``harness.delegation.runner`` around the call), so the call path can read
# which declared agent it is for (``Node.agent``, ``Node.chain``) and report
# the chain entry it runs on (``note_ran``) without either being passed
# through every layer between.
HELPER_NODE: ContextVar[tuple[DelegationTree, Node] | None] = ContextVar(
    "haskap_helper_node", default=None)


# Returns: The helper the current role call is for, or None (a top-level
#   role).
def helper_node() -> Node | None:
    cur = HELPER_NODE.get()
    return cur[1] if cur is not None else None


# Records that the current helper's role call now runs on this chain entry,
# and why (primary, or the failure that moved it on). Does nothing outside a
# helper.
def note_ran(route: str, model: str, *, reason: str = "primary") -> None:
    cur = HELPER_NODE.get()
    if cur is not None:
        cur[0].record_entry(cur[1], route, model, reason=reason)


# Returns: Every model family whose model ran any of this helper's work, in
#   order: the entries recorded as run; when none is recorded and the chain has
#   more than one entry, every family in the chain from its start (one that
#   might have written the work is kept from reviewing it); else its one
#   model's family.
def families_of(node: Node) -> list[str]:
    from harness.review.families import model_family

    if node.entries:
        names = [e.get("family") or model_family(str(e.get("model") or "")) for e in node.entries]
    elif len(node.chain) > 1:
        names = [c.get("family") or model_family(str(c.get("model") or ""))
                 for c in node.chain[node.start:]]
    else:
        names = [model_family(node.model)] if node.model else []
    return list(dict.fromkeys(n for n in names if n))


# Returns: A copy of stop (same type and attributes) for the agent at the top
#   of a helper's branch, carrying that agent's own output and conversation,
#   marked not yet recorded.
def carried(stop: BaseException, *, output=None, conversation=None) -> BaseException:
    new = type(stop).__new__(type(stop))
    new.__dict__.update(stop.__dict__)
    new.args = stop.args
    new.output, new.conversation, new.recorded = output, conversation, False
    return new


UNSET: Any = object()


# Returns: parameters.agents of the run's saved workflow.json when it is a
#   readable definition version that declares agents; else None (its helpers
#   run on their parent's route).
def declared_in(run_dir: Path | None) -> dict | None:
    if run_dir is None:
        return None
    try:
        body = json.loads((Path(run_dir) / "workflow.json").read_text())
    except (OSError, ValueError):
        return None
    from harness.workflow.definition import READABLE

    params = (body.get("parameters") if isinstance(body, dict) and body.get("version") in READABLE
              else None)
    agents = params.get("agents") if isinstance(params, dict) else None
    return agents if isinstance(agents, dict) else None


# Returns: The identity of an assignment: a hash of the parent's label, role,
#   permissions, ticket and round and the given parts.
def _key(parent: Parent, *parts) -> str:
    ident = parent.identity or {}
    return hashlib.sha256(json.dumps(
        [parent.label, parent.role, parent.permissions, ident.get("ticket_id"),
         ident.get("round"), *parts], default=str).encode()).hexdigest()[:24]


# One run's helpers under the run's shared limits. roster is the run's
# declaration (None: no helper is offered). All state changes
# happen under one re-entrant lock; helpers run as tasks on the run's event
# loop, started from the delegate tool's worker thread.
class DelegationTree:
    # Inputs: runner runs one admitted helper (always runner.run_helper unless a
    #   test passes another); deadline is the run's time limit; replay_from is the
    #   run being resumed, whose tree is taken over; agents is the run's
    #   declaration (by default read from the run directory's definition);
    #   spec_for builds a template entry's model settings.
    def __init__(self, limits: Limits, *, run_dir: Path | None, audit=None, runner=None,
                 deadline=None, replay_from: Path | None = None, clock=time.time,
                 agents: dict | None = UNSET, spec_for=None):
        self.limits, self.run_dir, self.audit = limits, run_dir, audit
        from harness.delegation import runner as runner_mod

        if runner is None or getattr(runner, "__module__", "") == "harness.agents.sdk_stages":
            # The helper runner is ``harness.delegation.runner.run_helper``. A
            # runner passed from ``harness.agents.sdk_stages`` is replaced by
            # it too: it runs a declared helper as its template says and an
            # undeclared one on its parent's model.
            runner = runner_mod.run_helper
        self.runner, self.deadline, self.replay_from, self.clock = runner, deadline, replay_from, clock
        if agents is UNSET:
            # Not said: what the run's saved definition declares, which is what
            # the run executes (a run directory with none declares none).
            agents = declared_in(run_dir)
        self.roster = agent_mod.Roster(agents) if agents is not None else None
        self.spec_for = spec_for
        self.run_id = Path(run_dir).name if run_dir is not None else ""
        # The accepted task the whole run is for: its id, sha256 and text
        # (the ticket, whose notes carry its attachments' digests and cited
        # excerpts). Every helper is given it beside its assignment, and its
        # identity is recorded with each admission.
        self.accepted: dict = {}
        # What builders' helpers are told to run besides their own checks.
        self.test_command = ""
        self.nodes: dict[str, Node] = {}
        self._lock = threading.RLock()
        self._seq = 0
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_thread: int | None = None
        self._sem: asyncio.Semaphore | None = None
        self._route_sems: dict[str, asyncio.Semaphore] = {}
        # Why the run stopped dispatching, once it has, and the stop itself,
        # which a role call that would start after it ends with.
        self.halted: dict | None = None
        self._halt_stop: BaseException | None = None
        # The run's own task: once it is being cancelled (the person's stop,
        # SIGTERM or Ctrl+C), nothing new starts, before the stop has reached
        # every agent. And the run's end, once ``close`` has begun.
        self.run_task: asyncio.Task | None = None
        self.closing = ""
        # The stop each top-level agent ends with, when a helper's stopped it.
        self._stops: dict[str, BaseException] = {}
        self.checkpoint: dict | None = None
        # What an assignment beyond max_children is refused with, when the code that made
        # the tree says it in its own words ("": the run's limit sentence).
        self.limit_refusal = ""
        self.root_run = self.run_id
        self.resumed_from = ""
        if replay_from is not None:
            self._load_origin(Path(replay_from))

    # ---------------------------------------------------------- the run resumed

    # Takes over the tree of the run being resumed: its helpers keep their ids and
    # count against this run's limits, wait dormant for their agents, and are kept
    # whole in this run's records at once (_keep_carried()). Refused helpers and
    # malformed records (without the tree's fields) are skipped.
    def _load_origin(self, origin: Path) -> None:
        _head, recs = durable.load_nodes(origin)
        self.resumed_from = origin.name
        # Its tree's first run, as the sandbox and the journal name it
        # (harness.record.lineage.root).
        from harness.record import lineage

        self.root_run = lineage.root(origin)
        for rec in recs:
            nid = str(rec.get("id") or "")
            if not nid or rec.get("status") == "refused":
                continue
            if "parent_role" not in rec:
                # A malformed record (this build writes parent_role on every
                # node): never taken up.
                continue
            status = str(rec.get("status") or "")
            if status == "dormant":
                # Carried through the run being resumed without reaching its
                # agent: as the run that ran it left it (``_carried_record``).
                rec = self._carried_record(origin, rec)
                status = str((rec.get("origin") or {}).get("status") or "")
            done = status in FINISHED
            n = Node(
                id=nid, handle="", parent=str(rec.get("parent") or ""),
                parent_node=str(rec.get("parent_node") or ""), depth=int(rec.get("depth") or 1),
                role=str(rec.get("parent_role") or ""), permissions=str(rec.get("permissions") or ""),
                task=str(rec.get("task") or ""), context=str(rec.get("context") or ""),
                depends_on=list(rec.get("depends_on") or []),
                follow_up_of=str(rec.get("follow_up_of") or ""), key=str(rec.get("key") or ""),
                expected_output=str(rec.get("expected_output") or ""),
                scope=list(rec.get("scope") or []), checks=list(rec.get("checks") or []),
                run_id=self.run_id, stage=str(rec.get("stage") or ""), round=rec.get("round"),
                ticket_id=str(rec.get("ticket_id") or ""),
                candidate_id=str(rec.get("candidate_id") or ""),
                billing_role=str(rec.get("billing_role") or ""), model=str(rec.get("model") or ""),
                route=str(rec.get("route") or ""), billing=str(rec.get("billing") or ""),
                account=str(rec.get("account") or ""), agent=str(rec.get("agent") or ""),
                profile=str(rec.get("profile") or ""), chain=list(rec.get("chain") or []),
                entries=list(rec.get("entries") or []), start=int(rec.get("start") or 0),
                skipped=list(rec.get("skipped") or []),
                serves=str(rec.get("serves") or ""), status="dormant",
                branch=str(rec.get("branch") or ""), base=str(rec.get("base") or ""),
                tip=str(rec.get("tip") or ""), patch=str(rec.get("patch") or "") if done else "",
                changed_files=list(rec.get("changed_files") or []) if done else [],
                out_of_scope=list(rec.get("out_of_scope") or []) if done else [],
                result=rec.get("result") if done else None,
                integrated=bool(rec.get("integrated")) if done else False,
                origin={"run": origin.name, "node": nid, "status": status,
                        "patch": "" if done else str(rec.get("patch") or "")})
            self.nodes[nid] = n
            with contextlib.suppress(ValueError):
                self._seq = max(self._seq, int(nid.lstrip("d")))
        # Each helper taken over is kept whole in this run's own records at
        # once (result and diff included), so a resume of THIS run takes it
        # up even when this run never reaches its agent.
        for n in list(self.nodes.values()):
            self._keep_carried(n)

    # Returns: A dormant record of the run being resumed with its result, diff and
    #   origin's status, read (when it lacks them) from the run that left it,
    #   following each run's own origin up to hops times; only run ids beside it
    #   are followed (harness.runtime.own_data.run_named()).
    @staticmethod
    def _carried_record(origin: Path, rec: dict, hops: int = 32) -> dict:
        if "result" in rec or hops <= 0:
            return rec
        from harness.runtime.own_data import run_named

        src = str((rec.get("origin") or {}).get("run") or "")
        # A run id beside this one; anything else is not followed
        # (harness.runtime.own_data: records copied from elsewhere).
        prev = run_named(origin.parent, src)
        if prev is None or src == origin.name or not prev.is_dir():
            return rec
        _, recs = durable.load_nodes(prev)
        found = next((r for r in recs if str(r.get("id") or "") == str(rec.get("id") or "")), None)
        if found is None:
            return rec
        if found.get("status") == "dormant":
            return DelegationTree._carried_record(prev, found, hops - 1)
        return {**found, "status": "dormant",
                "origin": {"run": src, "node": found.get("id"), "status": found.get("status")}}

    # Writes a helper taken over from the run being resumed, whole, into this
    # run's records while it waits.
    def _keep_carried(self, node: Node) -> None:
        if self.run_dir is None:
            return
        patch = node.patch or str(node.origin.get("patch") or "")
        with self._lock:
            body = {**node.record(), "result": node.result, "patch": patch[:durable.PATCH_LIMIT],
                    "patch_cut": len(patch) > durable.PATCH_LIMIT, "context": node.context}
        with contextlib.suppress(OSError):
            durable.write_json(durable.node_path(self.run_dir, node.id), body)

    # Matches the dormant helpers of the run being resumed to this same agent
    # (label, role, ticket and round): finished ones are replayed now, the others
    # become resumable and wait for it to ask.
    def _adopt(self, handle: str, parent: Parent) -> None:
        ident = parent.identity or {}
        replayed: list[Node] = []
        with self._lock:
            for n in self.nodes.values():
                if n.status != "dormant" or n.parent != parent.label:
                    continue
                if n.role != parent.role or n.round != ident.get("round") \
                        or n.ticket_id != str(ident.get("ticket_id") or ""):
                    continue
                n.handle = handle
                if n.origin.get("status") in FINISHED:
                    n.status, n.ended = "replayed", self.clock()
                    replayed.append(n)
                else:
                    n.status = "resumable"
            if replayed:
                self._persist()
        for n in replayed:
            self._record_requested(n, resumed=True)
            self._save(n)
            self._record_finished(n)

    # ---------------------------------------------------------- parents

    # Returns: A handle for this parent's delegate tool, or None when it may not
    #   delegate (delegation disabled or no helpers allowed, a role with no
    #   permissions, the depth limit reached, or in a declared run an agent that
    #   neither leads nor has helpers declared under it).
    # Side effects: Registers the handle (with a copy of the current context) and
    #   adopts the resumed run's helpers of this agent.
    def offer(self, parent: Parent) -> str | None:
        if not self.limits.enabled or self.limits.max_children <= 0:
            return None
        if not parent.permissions or parent.depth >= self.limits.max_depth:
            return None
        if self.roster is None:
            # No agents declared: no helper has a template to run as.
            return None
        # Only an agent that leads, or has helpers declared under it, is given
        # the means to ask.
        if not parent.agent_id:
            parent.agent_id = self._agent_of(parent)
        if not parent.agent_id or not self.roster.may_ask(parent.agent_id):
            return None
        if self._loop is None:
            self._loop = asyncio.get_running_loop()
            self._loop_thread = threading.get_ident()
        handle = "dlg-" + secrets.token_hex(8)
        with _HANDLES_LOCK:
            _HANDLES[handle] = (self, parent, contextvars.copy_context())
        self._adopt(handle, parent)
        return handle

    # Returns: The declared agent a parent is: a helper's template id, or a
    #   top-level role's team slot (agents.agent_of()).
    def _agent_of(self, parent: Parent) -> str:
        if parent.depth > 0:
            node = self.nodes.get(parent.node_id)
            return node.agent if node is not None else ""
        cfg = (parent.call or {}).get("config")
        return agent_mod.agent_of(parent.role, str((parent.identity or {}).get("builder_id") or ""),
                                  cfg, self.roster)

    # Returns: True when a helper of parent works for a review: parent has a
    #   reviewer's permissions, or is itself a helper serving a reviewer, at any
    #   depth.
    def _reviewing(self, parent: Parent) -> bool:
        if parent.permissions == "reviewer":
            return True
        with self._lock:
            up = self.nodes.get(parent.node_id) if parent.node_id else None
        return up is not None and up.serves == "reviewer"

    # Returns: (start index, refusal, skipped): a review helper's first chain entry
    #   whose family wrote none of the candidate (chain.CANDIDATE_FAMILIES, read in
    #   the reviewer's context) with the entries passed over and why; or a refusal
    #   when no entry may review the candidate. (0, "", []) when the candidate's
    #   families are not known.
    @staticmethod
    def _independent_start(template: agent_mod.Template) -> tuple[int, str, list[dict]]:
        from harness.agents.chain import CANDIDATE_FAMILIES
        from harness.review.families import independence_problem

        wrote = CANDIDATE_FAMILIES.get()
        if wrote is None:
            return 0, "", []
        why, passed = [], []
        for i, e in enumerate(template.chain):
            problem = independence_problem(e.model, wrote)
            if not problem:
                return i, "", passed
            why.append(problem)
            passed.append({"route": e.route, "model": e.model, "family": e.family,
                           "reason": problem})
        return 0, ("no model of this helper's chain may review this candidate, so it is not "
                   "started: " + "; ".join(why)), []

    # Returns: What the delegate tool tells a lead of the helpers it may ask for
    #   ("" for an undeclared run or an agent with none).
    def helpers_text(self, parent: Parent) -> str:
        if self.roster is None or not parent.agent_id:
            return ""
        return self.roster.helpers_text(parent.agent_id)

    # Returns: (the child template a helper of parent is an instance of, or None;
    #   why there is none). The named template, or by default the first of the
    #   lead's own kind among those it may serve; a template with more permissions
    #   than the lead is refused, and so is an unknown name.
    def _declared(self, parent: Parent, agent: str) -> tuple[agent_mod.Template | None, str]:
        declared = self.roster.children(parent.agent_id)
        mine = [t for t in declared if agent_mod.may_serve(t.kind, parent.permissions)]
        # A template declared under it that would hold more than its permissions
        # (a builder's, under a reviewer or a reader) is never run: whatever
        # the declaration says, a helper has its lead's permissions or fewer, and
        # nothing under a reviewer, at any depth, can change a file.
        too_much = next((t for t in declared if t.id == agent and t not in mine), None)
        if too_much is not None:
            return None, (f"{agent!r} would have {too_much.kind} permissions and you have "
                          f"{parent.permissions or 'none'}: a helper has its lead's permissions "
                          "or fewer"
                          + (", and a review never changes the candidate it judges"
                             if parent.permissions == "reviewer" or self._reviewing(parent)
                             else ""))
        if not mine:
            return None, ("no helper is configured for this agent: do this part yourself, or "
                          "finish and say what you need; adding helpers is a person's decision")
        if not agent:
            # The default is the first of the lead's own kind (a Lead Builder's
            # builder helper, not the reader declared before it).
            return next((t for t in mine if t.kind == parent.permissions), mine[0]), ""
        want = next((t for t in mine if t.id == agent), None)
        if want is None:
            return None, (f"no helper named {agent!r} is configured for this agent; the ones "
                          "that are: " + ", ".join(f'"{t.id}"' for t in mine))
        return want, ""

    # Forgets a delegate tool handle.
    def release(self, handle: str) -> None:
        with _HANDLES_LOCK:
            _HANDLES.pop(handle, None)

    # Ends the agent behind handle: stops its tool's waits, releases the handle,
    # cancels its unfinished helpers (cancelled when it finished, interrupted when
    # it stopped) and their subtrees, and waits for them (_wait_stopped()), so a
    # builder's helper has committed what it reached before its workspace goes.
    async def end(self, handle: str, error: BaseException | None = None) -> None:
        found = lookup(handle)
        if found is not None:
            found[1].stopping.set()
        self.release(handle)
        with self._lock:
            mine = [n for n in self.nodes.values() if n.handle == handle and n.status in ACTIVE]
        if not mine:
            return
        status = "cancelled" if error is None else "interrupted"
        why = ("the agent that asked finished without waiting for it" if error is None else
               f"the agent that asked stopped ({type(error).__name__}"
               + (f": {str(error)[:300]}" if str(error) else "") + ")")
        for n in mine:
            self._cancel_tree(n, status=status, why=why)
        await self._wait_stopped(self._subtree(mine))

    # Returns: roots and every helper below them.
    def _subtree(self, roots: list[Node]) -> list[Node]:
        out, todo = [], list(roots)
        while todo:
            n = todo.pop()
            out.append(n)
            todo += [c for c in self.nodes.values() if c.parent_node == n.id]
        return out

    # Waits STOP_WAIT_SECONDS at most for helpers asked to stop. One still going
    # then is marked outstanding and ended the way it was asked to end, so the tree
    # and checkpoint never show it running after the run moved on.
    async def _wait_stopped(self, nodes: list[Node]) -> None:
        tasks = {n.task_ref: n for n in nodes
                 if n.task_ref is not None and not n.task_ref.done()}
        if not tasks:
            return
        wait = STOP_WAIT_SECONDS
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait(list(tasks), timeout=wait)
        late = [n for t, n in tasks.items() if not t.done()]
        if late:
            why = f"did not stop within {wait:g} s of being asked to"
            with self._lock:
                for n in late:
                    n.outstanding = True
                    n.error = f"{n.error}; {why}" if n.error else why
                self._persist()
            for n in late:
                self._finish(n, n.stop_as or "interrupted")

    # Returns: Why nothing may start now: the run halted, the run task is being
    #   cancelled or is done, or the run is closing; "" otherwise.
    def not_dispatching(self) -> str:
        if self.halted is not None:
            return f"the run has stopped dispatching ({self.halted['detail'][:300]})"
        task = self.run_task
        if task is not None and (task.cancelling() or task.done()):
            return "the run is being stopped"
        if self.closing:
            return f"the run is ending ({self.closing})"
        return ""

    # Returns: The spending stop or plan limit that paused the run, or None. A role
    #   call that would start after it ends with it instead.
    def paused_by(self) -> BaseException | None:
        with self._lock:
            return self._halt_stop

    # Returns: The stop the agent behind handle ends with because one of its
    #   helpers reached it, or None.
    def stop_for(self, handle: str) -> BaseException | None:
        with self._lock:
            return self._stops.get(handle)

    # Stops dispatch in the whole run for a spending stop or plan limit: records
    # delegation_halted once, ends every queued helper interrupted, and, when a
    # helper hit it, cancels the role call of the agent at the top of its branch
    # with that stop. Helpers already at work settle.
    def halt(self, stop: BaseException, *, node: Node | None = None, where: str = "") -> None:
        from harness.record import events

        kind = "plan_limit" if hasattr(stop, "checkpoint_extra") else "budget"
        with self._lock:
            first = self.halted is None
            if first:
                self._halt_stop = stop
                self.halted = {"kind": kind, "detail": str(stop)[:1000],
                               "node": node.id if node is not None else "",
                               "where": where or (node.builder_id if node is not None else ""),
                               "at": self.clock()}
            waiting = [n for n in self.nodes.values() if n.status == "queued"]
        if first:
            self._record(events.DelegationHalted(
                kind=kind, detail=str(stop)[:1000], node_id=node.id if node else "",
                where=self.halted["where"]))
        for n in waiting:
            self._cancel_tree(n, status="interrupted",
                              why=f"not started: the run stopped dispatching ({str(stop)[:300]})")
        if node is not None:
            top = node
            while top.parent_node and top.parent_node in self.nodes:
                top = self.nodes[top.parent_node]
            found = lookup(top.handle)
            if found is not None:
                with self._lock:
                    self._stops.setdefault(top.handle, stop)
                call = found[1].call_task
                if call is not None and not call.done():
                    self._soon(call.cancel)
        with self._lock:
            self._persist()

    # Lets dispatch start again after halt(), for a tree whose owner goes on past the stop with
    # another model (a Task Planner turn moving to the next entry of its chain,
    # harness.agents.repository_reader.aim). A run's own tree is never cleared.
    def clear_halt(self) -> None:
        with self._lock:
            self.halted, self._halt_stop = None, None
            self._stops.clear()

    # ---------------------------------------------------------- requests

    # Records an audit event; a failure to record never ends the run.
    def _record(self, event) -> None:
        if self.audit is not None:
            # The record of a helper must not end the run.
            with contextlib.suppress(Exception):
                self.audit.record(event)

    # Runs fn on the run's event loop: at once when called on it, else through
    # call_soon_threadsafe (ignored when the loop is gone).
    def _soon(self, fn) -> None:
        if self._loop is None:
            return
        if threading.get_ident() == self._loop_thread:
            fn()
        else:
            with contextlib.suppress(RuntimeError):
                self._loop.call_soon_threadsafe(fn)

    # Returns: The next unused helper id ("d<n>").
    def _next_id(self) -> str:
        self._seq += 1
        while f"d{self._seq}" in self.nodes:
            self._seq += 1
        return f"d{self._seq}"

    # Returns: Why the tree refuses this assignment ("" to admit): empty task, the
    #   agent ended, not dispatching, no template, depth, total helpers, deadline,
    #   or dependencies and follow-ups that are not this agent's. Called under the
    #   lock.
    def _refusal(self, handle: str, parent: Parent, task: str, deps: list[str],
                 follow_up_of: str, mine: dict, billing: str, unconfigured: str = "") -> str:
        if not task:
            return "the assignment is empty; say what the helper should do"
        if lookup(handle) is None:
            return "the agent that asked has ended"
        why = self.not_dispatching()
        if why:
            return f"{why}; no helper starts now: finish with what you have"
        if unconfigured:
            return unconfigured
        if parent.depth + 1 > self.limits.max_depth:
            return f"the depth limit ({self.limits.max_depth}) is reached"
        if len([n for n in self.nodes.values() if n.status != "refused"]) >= self.limits.max_children:
            return self.limit_refusal or (
                f"the run's limit of {self.limits.max_children} helpers is reached; to go "
                "beyond it, finish and say so: a person decides on more")
        if self.deadline is not None and self.deadline.expired():
            return "the run's time limit is reached"
        if any(d not in mine for d in deps):
            return "a dependency names a helper this agent did not ask for"
        if follow_up_of and follow_up_of not in mine:
            return "a follow-up names a helper this agent did not ask for"
        return ""

    # Admits or refuses an assignment and starts it when admitted. Called from the
    # parent's tool call (a worker thread). Inputs are trimmed (task 4000,
    # context 20000 characters; scope only for builders; at most 10 checks).
    # Inputs: agent names the child template to run it as (default: the first
    #   declared under the parent of the parent's kind).
    # Returns: {"ok": True, ...the helper's view} (with duplicate True for the
    #   same assignment asked again, which restarts a resumable one), or
    #   {"ok": False, "refused": why}.
    # Side effects: Records delegation_requested (and delegation_refused); writes
    #   the tree.
    def request(self, handle: str, task: str, context: str = "", depends_on=(),
                follow_up_of: str = "", *, expected_output: str = "", scope=(),
                checks=(), agent: str = "") -> dict:
        found = lookup(handle)
        if found is None:
            return {"ok": False, "refused": "this agent may not delegate"}
        _tree, parent, ctx = found
        task = " ".join((task or "").split())[:4000]
        context = (context or "")[:20000]
        expected_output = (expected_output or "").strip()[:2000]
        scope = (handoff.clean_scope(scope, str(parent.workspace or ""))
                 if parent.permissions == "builder" else [])
        checks = [" ".join(str(c).split())[:500] for c in (checks or []) if str(c).strip()][:10]
        deps = [str(d) for d in (depends_on or [])]
        # Who runs it, and on what: the child template declared under the
        # parent (its own primary route and model; a copy of the context: one
        # context cannot be entered by two threads at once).
        start = 0
        skipped: list[dict] = []
        reviewing = self._reviewing(parent)
        template, unconfigured = self._declared(parent, (agent or "").strip())
        if template is not None and reviewing:
            start, unconfigured, skipped = ctx.copy().run(self._independent_start, template)
        first = template.chain[start] if template is not None and not unconfigured else None
        model, route, billing, account = (
            (first.model, first.route, first.billing, first.account)
            if first is not None else ("", "", "", ""))
        ident = parent.identity or {}
        resume = node = None
        with self._lock:
            mine = {n.id: n for n in self.nodes.values() if n.handle == handle}
            prev = mine.get(follow_up_of)
            key = _key(parent, task, context, expected_output, sorted(scope), checks,
                       prev.key if prev is not None else follow_up_of,
                       *((template.id,) if template is not None else ()))
            dup = next((n for n in mine.values() if n.key == key
                        and n.status not in ("refused", "cancelled")), None)
            if dup is not None:
                if dup.status == "resumable" and not self.not_dispatching() \
                        and lookup(handle) is not None:
                    dup.status, resume = "queued", dup
            else:
                node_id = self._next_id()
                why = self._refusal(handle, parent, task, deps, follow_up_of, mine, billing,
                                    unconfigured)
                node = Node(
                    node_id, handle, parent.label, parent.node_id, parent.depth + 1, parent.role,
                    template.kind if template is not None else parent.permissions, task, context,
                    deps, follow_up_of, key,
                    expected_output=expected_output, scope=scope, checks=checks,
                    run_id=self.run_id, stage=str(parent.stage or ""), round=ident.get("round"),
                    ticket_id=str(ident.get("ticket_id") or ""),
                    candidate_id=str(ident.get("candidate_id") or ""),
                    billing_role=template.role if template is not None else "",
                    model=model, route=route, billing=billing, account=account,
                    agent=template.id if template is not None else "",
                    profile=template.profile if template is not None else "",
                    chain=[e.view() for e in template.chain] if template is not None else [],
                    start=start, skipped=skipped,
                    serves=("reviewer" if reviewing else parent.permissions)
                    if template is not None else "",
                    status="refused" if why else "queued", error=why, requested=self.clock())
                if prev is not None and not why:
                    node.context = (f"This follows up an earlier assignment: {prev.task}\nIts "
                                    f"result: {json.dumps(prev.result or {}, ensure_ascii=False)[:8000]}"
                                    "\n\n" + context)
                self.nodes[node_id] = node
                self._persist()
        if dup is not None:
            if dup.status == "replayed" and dup.ended == 0.0:
                dup.ended = self.clock()
                self._record_requested(dup, resumed=True)
                self._save(dup)
                self._record_finished(dup)
            if resume is not None:
                self._record_requested(resume, resumed=True)
                self._start(resume, parent, ctx)
            return {"ok": True, "duplicate": True, **dup.view(full=False)}
        from harness.record import events

        self._record_requested(node)
        if node.status == "refused":
            self._record(events.DelegationRefused(node_id=node.id, reason=node.error))
            return {"ok": False, "id": node.id, "refused": node.error}
        self._start(node, parent, ctx)
        return {"ok": True, **node.view(full=False)}

    # Records delegation_requested for node (resumed: taken over from the run being
    # resumed).
    def _record_requested(self, node: Node, *, resumed: bool = False) -> None:
        from harness.record import events

        self._record(events.DelegationRequested(
            node_id=node.id, parent=node.parent, parent_role=node.role, depth=node.depth,
            task=node.task[:2000], depends_on=node.depends_on, follow_up_of=node.follow_up_of,
            key=node.key, parent_node=node.parent_node, round=node.round,
            ticket_id=node.ticket_id, candidate_id=node.candidate_id,
            expected_output=node.expected_output[:2000], scope=node.scope, checks=node.checks,
            agent=node.agent, resumed_from=node.origin.get("run", "") if resumed else ""))

    # Schedules node's _run() on the run's event loop in the parent's context,
    # from the tool's worker thread; a node that already ended is not started.
    # node.future resolves with its result.
    def _start(self, node: Node, parent: Parent, ctx: contextvars.Context) -> None:
        fut: concurrent.futures.Future = concurrent.futures.Future()
        node.future = fut
        loop = self._loop
        coro = self._run(node, parent)

        # On the loop, under the lock: creates the helper's task unless it already
        # ended.
        def start():
            # Under the lock, as a cancellation decides under it whether the
            # helper has a task to cancel or ends before it starts.
            with self._lock:
                if node.status in TERMINAL:
                    coro.close()
                    if not fut.done():
                        fut.set_result(node.result or {})
                    return
                task = loop.create_task(coro, context=ctx.copy())
                node.task_ref = task

            # Copies the task's outcome to the node's future.
            def done(t):
                if fut.done():
                    return
                if t.cancelled():
                    fut.cancel()
                elif t.exception() is not None:
                    fut.set_exception(t.exception())
                else:
                    fut.set_result(t.result())
            task.add_done_callback(done)

        loop.call_soon_threadsafe(start)

    # Moves a still-active helper to status (admitted, running) and writes the
    # tree.
    def mark(self, node: Node, status: str) -> None:
        with self._lock:
            if node.status in ACTIVE:
                node.status = status
                self._persist()

    # Records that a helper's call started a chain entry: the entry joins what ran
    # (its family is one the work carries), the node shows where it runs, and
    # delegation_routed says why and whether the entry is in the declared chain (an
    # entry outside it is recorded, never hidden). The same entry twice in a row
    # is recorded once.
    def record_entry(self, node: Node, route: str, model: str, *, reason: str = "primary") -> None:
        from harness.record import events

        entry = agent_mod.Entry(route, model)
        position = next((i for i, c in enumerate(node.chain)
                         if c.get("route") == route and c.get("model") == model), -1)
        with self._lock:
            if node.entries and (node.entries[-1].get("route"), node.entries[-1].get("model")) == (
                    route, model):
                return          # still the entry it is on: said once
            if not node.entries and node.skipped:
                # The entries ahead of this one that were never asked, and why: a
                # family that wrote part of the candidate does not review it.
                reason += ("; passed over, never asked: "
                           + "; ".join(f"{x.get('model')} on {x.get('route')} ({x.get('reason')})"
                                       for x in node.skipped))
            row = {**entry.view(), "billing": entry.billing, "account": entry.account,
                   "reason": reason, "at": self.clock()}
            node.entries.append(row)
            node.model, node.route = model, route
            node.billing, node.account = entry.billing, entry.account
            self._persist()
        self._record(events.DelegationRouted(
            node_id=node.id, agent=node.agent, builder_id=node.builder_id, route=route,
            model=model, family=entry.family, billing=entry.billing, account=entry.account,
            position=position, in_chain=position >= 0 or not node.chain, reason=reason[:500]))

    # Returns: The semaphore that caps helpers running at once on node's billing
    #   kind and account (created on first use).
    def _route_sem(self, node: Node) -> asyncio.Semaphore:
        key = f"{node.billing}:{node.account}"
        sem = self._route_sems.get(key)
        if sem is None:
            sem = self._route_sems[key] = asyncio.Semaphore(self.limits.route_cap(node.billing))
        return sem

    # Runs one admitted helper to its end: waits for its dependencies and for a
    # place in the tree's and its route's gates, refuses after the deadline,
    # takes the resume claim and replays another resume's finished result when
    # there is one, decides under the lock whether it may still start, and runs it
    # under the remaining run time.
    # Returns: The helper's result.
    # Errors: Re-raises CancelledError (the helper ends cancelled or as asked).
    #   BudgetExceeded ends it interrupted and halts the run, unless the asking
    #   call only had too little to share (it fails alone); any other exception
    #   ends it failed for its parent to weigh.
    async def _run(self, node: Node, parent: Parent) -> dict:
        from harness.record.budget import BudgetExceeded

        if node.status in TERMINAL:
            return node.result or {}
        claim = None
        # The places this helper holds; lent to its own helpers while it
        # waits for them (see harness.delegation.gates). Its task's own
        # context, which ends with it.
        gates.HELD.set(node.held)
        try:
            for dep in node.depends_on:
                d = self.nodes.get(dep)
                while d is not None and d.status not in TERMINAL:
                    await asyncio.sleep(0.05)
            if self._sem is None:
                self._sem = asyncio.Semaphore(self.limits.concurrency)
            async with gates.holding(self._sem), gates.holding(self._route_sem(node)):
                if self.deadline is not None and self.deadline.expired():
                    raise RuntimeError("the run's time limit was reached before this helper started")
                claim = None if self.not_dispatching() else await self._claim(node)
                prior = self._prior(claim)
                if prior is not None:
                    return self._replay(node, prior)
                # The start is decided here, under the lock a stop takes too:
                # a helper admitted before a pause or the person's stop, and
                # reaching its start after it, never starts.
                with self._lock:
                    why = self.not_dispatching()
                    if not why:
                        node.status, node.started = "admitted", self.clock()
                        self._persist()
                if why:
                    return self._finish(node, "interrupted", error=f"not started: {why}")
                # The run's time limit bounds a helper at work too, not only
                # its admission: one whose call never returns ends with it.
                left = self.deadline.remaining() if self.deadline is not None else None
                try:
                    async with asyncio.timeout(left) as limit:
                        result = await self.runner(self, node, parent)
                except TimeoutError:
                    if not limit.expired():
                        raise
                    return self._finish(node, "failed", error=(
                        "stopped: the run's time limit was reached while it worked"))
            return self._finish(node, "done", result=result)
        except asyncio.CancelledError:
            self._finish(node, node.stop_as or "cancelled")
            raise
        except BudgetExceeded as stop:
            if getattr(stop, "scope", "") == "delegation" and not node.call_ids:
                # The asking call has too little left to share: a refusal of
                # this helper, not a stop of the run.
                return self._finish(node, "failed", error=f"not started: {stop}")
            self._finish(node, "interrupted", error=f"stopped: {stop}")
            self.halt(stop, node=node)
            return {"report": "", "error": str(stop)}
        except Exception as exc:  # noqa: BLE001 - a helper's failure is its parent's to weigh
            return self._finish(node, "failed", error=f"{type(exc).__name__}: {exc}")
        finally:
            if claim is not None:
                claim.release({"status": node.status, "run_id": self.run_id, "node": node.id,
                               "record": str(durable.node_path(self.run_dir, node.id))
                               if node.status in FINISHED and self.run_dir is not None else "",
                               "at": self.clock()})

    # Ends node once: sets its status, result and error, writes the tree and its
    # record, records delegation_finished, and resolves its future when it never
    # had a task.
    # Returns: The node's result.
    def _finish(self, node: Node, status: str, *, result: dict | None = None,
                error: str = "") -> dict:
        with self._lock:
            if node.status in TERMINAL:
                return node.result or {}
            node.status, node.ended = status, self.clock()
            if result is not None:
                node.result = result
            if error and not node.error:
                node.error = error
            self._persist()
        self._save(node)
        self._record_finished(node)
        fut = node.future
        if node.task_ref is None and fut is not None and not fut.done():
            fut.set_result(node.result or {})
        return node.result or {}

    # Records delegation_finished for an ended helper, with the families whose
    # models ran its work.
    def _record_finished(self, node: Node) -> None:
        from harness.record import events

        r = node.result or {}
        self._record(events.DelegationFinished(
            node_id=node.id, outcome=node.status, summary=str(r.get("report", ""))[:500],
            error=node.error[:500], branch=node.branch, commit=node.tip,
            changed_files=list(node.changed_files or r.get("changed_files") or [])[:200],
            out_of_scope=list(node.out_of_scope)[:200],
            incomplete=[str(x)[:500] for x in (r.get("incomplete") or [])][:50],
            tests=[{"command": str(t.get("command"))[:300], "outcome": str(t.get("outcome"))}
                   for t in (r.get("tests") or []) if isinstance(t, dict)][:50],
            families=families_of(node),
            resumed_from=node.origin.get("run", "") if node.status == "replayed" else ""))

    # ---------------------------------------------------------- resumes

    # Returns: In a resumed run, the claim on this helper of the tree being
    #   continued, polling while another resume holds it; None otherwise.
    async def _claim(self, node: Node):
        if self.replay_from is None or self.run_dir is None:
            return None
        path = durable.claim_path(Path(self.run_dir).parent, self.root_run, node.key)
        while True:
            claim = durable.try_claim(path, self.run_id)
            if claim is not None:
                return claim
            await asyncio.sleep(CLAIM_POLL_SECONDS)

    # Returns: A finished record of this helper left by another resume through
    #   the claim, or None (then it runs).
    def _prior(self, claim) -> dict | None:
        rec = (claim.record if claim is not None else {}) or {}
        if rec.get("status") in FINISHED and rec.get("record"):
            with contextlib.suppress(OSError, ValueError):
                body = json.loads(Path(rec["record"]).read_text())
                if isinstance(body, dict) and body.get("result") is not None:
                    return {**body, "run": rec.get("run_id", "")}
        return None

    # Ends node as replayed from a finished record of an earlier run.
    # Returns: Its result.
    def _replay(self, node: Node, rec: dict) -> dict:
        node.branch, node.base, node.tip = (str(rec.get("branch") or ""), str(rec.get("base") or ""),
                                            str(rec.get("tip") or ""))
        node.patch = str(rec.get("patch") or "")
        node.changed_files = list(rec.get("changed_files") or [])
        node.out_of_scope = list(rec.get("out_of_scope") or [])
        node.origin = {**node.origin, "run": rec.get("run") or node.origin.get("run", ""),
                       "node": rec.get("id", node.id)}
        return self._finish(node, "replayed", result=rec.get("result") or {})

    # Starts a resumable helper again when its agent asks for it, unless the run
    # has stopped dispatching.
    def _resume(self, node: Node, parent: Parent, ctx) -> None:
        with self._lock:
            if node.status != "resumable" or self.not_dispatching():
                return
            node.status = "queued"
        self._record_requested(node, resumed=True)
        self._start(node, parent, ctx)

    # ---------------------------------------------------------- reading

    # Returns: The helpers asked for under handle (only ids when given).
    def _mine(self, handle: str, ids) -> list[Node]:
        with self._lock:
            mine = [n for n in self.nodes.values() if n.handle == handle]
        if ids:
            want = {str(i) for i in ids}
            mine = [n for n in mine if n.id in want]
        return mine

    # Returns this agent's helpers (ids, or all), restarting resumable ones, and
    # with wait blocks until the unfinished ones end, timeout (WAIT_SECONDS by
    # default) passes, or the agent is interrupted, lending its gate places
    # meanwhile.
    # Returns: The helpers' views (the full view when ids are given).
    def results(self, handle: str, ids=(), *, wait: bool = True,
                timeout: float | None = None) -> list[dict]:
        timeout = WAIT_SECONDS if timeout is None else timeout
        found = lookup(handle)
        nodes = self._mine(handle, ids)
        if found is not None:
            for n in nodes:
                if n.status == "resumable":
                    self._resume(n, found[1], found[2])
        if wait:
            pending = [n.future for n in nodes if n.future is not None and not n.future.done()]
            if pending:
                # Waiting makes no model request: the agent's places in the
                # gates go to its helpers until the wait ends. It ends early
                # when the agent's conversation is interrupted.
                stopping = found[1].stopping if found is not None else threading.Event()
                lent = gates.lend(found[1].gates) if found is not None else []
                try:
                    end = time.monotonic() + timeout
                    while pending and not stopping.is_set() and time.monotonic() < end:
                        concurrent.futures.wait(pending, timeout=min(1.0, end - time.monotonic()))
                        pending = [f for f in pending if not f.done()]
                finally:
                    gates.take_back(lent)
        return [n.view(full=bool(ids)) for n in nodes]

    # The agent's own cancel of one of its helpers and everything below it.
    # Returns: {"ok": True, ...view}, or ok False for a helper that is not its own.
    def cancel(self, handle: str, node_id: str) -> dict:
        nodes = self._mine(handle, [node_id])
        if not nodes:
            return {"ok": False, "error": "no such helper of yours"}
        self._cancel_tree(nodes[0], status="cancelled",
                          why="cancelled by the agent that asked for it")
        return {"ok": True, **nodes[0].view(full=False)}

    # Cancels a helper and everything below it (live steering).
    # Returns: False when there is no such helper.
    def cancel_by_id(self, node_id: str) -> bool:
        node = self.nodes.get(node_id)
        if node is None:
            return False
        self._cancel_tree(node, status="cancelled", why="")
        return True

    # Asks node and everything below it to stop as status; one not started yet
    # ends here and never starts.
    def _cancel_tree(self, node: Node, *, status: str, why: str) -> None:
        for child in [n for n in list(self.nodes.values()) if n.parent_node == node.id]:
            self._cancel_tree(child, status=status, why=why)
        with self._lock:
            if node.status not in ACTIVE:
                return
            node.stop_as = node.stop_as or status
            if why and not node.error:
                node.error = why
            task = node.task_ref
            if task is None:
                # Not started yet: it ends here, and never starts.
                self._finish(node, node.stop_as)
                return
        self._soon(task.cancel)

    # Takes a builder's finished helper's changes into the builder's working tree
    # (workspaces.integrate(): three-way, conflicts left marked and listed).
    # Returns: {"ok", "conflicts", "message", ...view}, with a warning naming
    #   changes outside the assigned scope; ok False for a non-builder, a helper
    #   that changed no code, one that is interrupted or unfinished, or not its own.
    # Side effects: Records delegation_integrated with the families of the entries
    #   that ran it.
    def integrate(self, handle: str, node_id: str) -> dict:
        from harness.delegation import workspaces
        from harness.record import events
        from harness.review.families import model_family

        found = lookup(handle)
        nodes = self._mine(handle, [node_id])
        if found is None or not nodes:
            return {"ok": False, "error": "no such helper of yours"}
        parent, node = found[1], nodes[0]
        if parent.permissions != "builder" or not node.branch:
            return {"ok": False, "error": "only a builder takes a helper's changes, from a "
                                          "helper that changed code"}
        if node.status == "interrupted":
            return {"ok": False, "error": "the helper was interrupted: its work so far is kept "
                                          "on its branch and is never taken unfinished; assign "
                                          "it again to finish it"}
        if node.status not in FINISHED:
            return {"ok": False, "error": f"the helper is {node.status}; wait for it to finish"}
        if node.integrated:
            return {"ok": True, "already": True, **node.view(full=False)}
        applied, conflicts, message = workspaces.integrate(
            parent=Path(parent.workspace), parent_git_dir=Path(parent.git_dir),
            base=node.base, tip=node.tip, patch=node.patch)
        if applied:
            with self._lock:
                node.integrated, node.conflicts = True, conflicts
                self._persist()
            self._save(node)
            families = families_of(node)
            self._record(events.DelegationIntegrated(
                node_id=node.id, builder_id=parent.identity.get("builder_id") or parent.label,
                branch=node.branch, commit=node.tip, conflicts=conflicts,
                out_of_scope=node.out_of_scope, model=node.model,
                family=model_family(node.model) if node.model else "",
                agent=node.agent, route=node.route, families=families,
                entries=[{k: e.get(k) for k in ("route", "model", "family")}
                         for e in node.entries]))
        out = {"ok": applied, "conflicts": conflicts, "message": message[:2000],
               **node.view(full=False)}
        if node.out_of_scope:
            out["out_of_scope"] = node.out_of_scope
            out["warning"] = ("the helper changed files outside the scope it was given: "
                              + ", ".join(node.out_of_scope[:50]))
        return out

    # Returns: One row per chain entry that ran the work of a code-authoring helper
    #   whose changes builder_id took (in round, when given), and of the helpers
    #   whose work those took, at any depth: node, model, family, commit, route,
    #   agent and depth. All their families are kept from reviewing the candidate.
    def integrated_by(self, builder_id: str, *, round: int | None = None) -> list[dict]:
        from harness.review.families import model_family

        out, todo, seen = [], [builder_id], set()
        with self._lock:
            while todo:
                who = todo.pop()
                if who in seen:
                    continue
                seen.add(who)
                for n in self.nodes.values():
                    if n.parent == who and n.integrated and n.permissions == "builder" \
                            and (round is None or n.round == round):
                        ran = ([{k: e.get(k) for k in ("route", "model")} for e in n.entries]
                               or [{"route": c.get("route"), "model": c.get("model")}
                                   for c in n.chain]
                               or [{"route": n.route, "model": n.model}])
                        for e in dict.fromkeys((r["route"], r["model"]) for r in ran):
                            out.append({"node": n.id, "model": e[1],
                                        "family": model_family(e[1]) if e[1] else "",
                                        "commit": n.tip, "route": e[0], "agent": n.agent,
                                        "depth": n.depth})
                        todo.append(n.builder_id)
        return out

    # Returns: Every helper that is not dormant, as tree.json records.
    def view(self) -> list[dict]:
        with self._lock:
            return [n.record() for n in self.nodes.values() if n.status != "dormant"]

    # ---------------------------------------------------------- persistence

    # Writes the whole tree to delegations/tree.json, replaced whole; write errors
    # are ignored.
    def _persist(self) -> None:
        if self.run_dir is None:
            return
        with self._lock:
            body = {"format": durable.FORMAT, "run_id": self.run_id, "root_run": self.root_run,
                    "resumed_from": self.resumed_from, "updated": self.clock(),
                    "limits": self.limits.view(), "halted": self.halted,
                    "nodes": [n.record() for n in self.nodes.values()],
                    # The model families whose models ran any helper's work in
                    # this run, whether or not it was taken (what a report
                    # shows; the candidate's authors are ``integrated_by``).
                    "families": sorted({f for n in self.nodes.values()
                                        if n.entries or n.started for f in families_of(n)}),
                    "checkpoint": self.checkpoint}
            with contextlib.suppress(OSError):
                durable.write_json(durable.tree_path(self.run_dir), body)

    # Writes an ended helper's whole record, with its result and diff (cut at
    # PATCH_LIMIT); write errors are ignored.
    def _save(self, node: Node) -> None:
        if self.run_dir is None:
            return
        with self._lock:
            body = {**node.record(), "result": node.result,
                    "patch": node.patch[:durable.PATCH_LIMIT],
                    "patch_cut": len(node.patch) > durable.PATCH_LIMIT,
                    "context": node.context}
        with contextlib.suppress(OSError):
            durable.write_json(durable.node_path(self.run_dir, node.id), body)

    # ---------------------------------------------------------- the end

    # Ends the run's delegation (reason: ended, paused, stopped or interrupted):
    # nothing starts afterwards, helpers still going are stopped and waited for,
    # and the checkpoint is written and recorded.
    # Returns: The checkpoint, or None when the run had no helpers.
    async def close(self, *, reason: str, ledger=None) -> dict | None:
        from harness.record import events

        with self._lock:
            # Nothing starts from here on, whatever is still asking.
            self.closing = self.closing or reason
            if not self.nodes:
                return None
            going = [n for n in self.nodes.values() if n.status in ACTIVE]
        for n in going:
            self._cancel_tree(n, status="interrupted", why=f"the run {reason}")
        await self._wait_stopped(self._subtree(going))
        cp = self._checkpoint(reason, ledger)
        with self._lock:
            self.checkpoint = cp
            self._persist()
        self._record(events.DelegationCheckpoint(
            reason=reason, path=f"{durable.DIR}/{durable.TREE}",
            sha256=hashlib.sha256(json.dumps(cp, sort_keys=True, default=str).encode()).hexdigest(),
            finished=[f["id"] for f in cp["finished"]],
            remaining=[r["id"] for r in cp["remaining"]], resumable=cp["resumable"],
            failed=[f["id"] for f in cp["failed"]],
            outstanding_calls=[c["call_id"] for c in cp["outstanding"]["calls"]],
            halted=(self.halted or {}).get("detail", "")[:500]))
        return cp

    # Returns: The checkpoint: what finished, what remains (with whether it can
    #   resume and its partial work), what failed outright, and the helper calls
    #   still holding money or not stopped in time, with reserved and held sums
    #   from the ledger.
    def _checkpoint(self, reason: str, ledger) -> dict:
        with self._lock:
            nodes = list(self.nodes.values())
            finished, remaining, resumable, failed = [], [], [], []
            for n in nodes:
                status = n.origin.get("status", "") if n.status == "dormant" else n.status
                if status in FINISHED:
                    finished.append({"id": n.id, "task": n.task[:300], "status": status,
                                     "branch": n.branch, "commit": n.tip,
                                     "integrated": n.integrated, "agent": n.agent,
                                     "model": n.model, "route": n.route,
                                     "families": families_of(n)})
                    continue
                if status == "refused":
                    continue
                if status == "failed" and task_failed(n.error, bool(n.tip)):
                    # Its task failed: no work left part-way to take up. A resumed
                    # run whose agent asks for it again starts it over.
                    failed.append({"id": n.id, "task": n.task[:300], "status": status,
                                   "agent": n.agent, "model": n.model, "route": n.route,
                                   "why": n.error[:500]})
                    continue
                # Cancelled by its agent or a person: not resumed on its own.
                # Failed here: stopped at work by the run's time limit, or with its
                # work so far kept (task_failed).
                can = status in ("interrupted", "queued", "admitted", "running", "resumable",
                                 "failed")
                remaining.append({
                    "id": n.id, "task": n.task[:300], "status": status, "agent": n.agent,
                    "model": n.model, "route": n.route,
                    "reached": "not asked for again" if n.status == "dormant" else "this run",
                    "partial": ({"branch": n.branch, "commit": n.tip,
                                 "changed_files": n.changed_files[:200]} if n.tip else None),
                    "resumable": can, "why": n.error[:500], "outstanding": n.outstanding})
                if can:
                    resumable.append(n.id)
            calls = []
            helper_calls = {c: n for n in nodes for c in n.call_ids}
            holds = dict(getattr(ledger, "holds", {}) or {}) if ledger is not None else {}
            inflight = dict(getattr(ledger, "inflight", {}) or {}) if ledger is not None else {}
            for cid, n in helper_calls.items():
                if cid in holds:
                    calls.append({"node": n.id, "call_id": cid, "state": "open",
                                  "held_usd": round(holds[cid].amount, 6)})
                elif n.outstanding:
                    calls.append({"node": n.id, "call_id": cid, "state": "not stopped in time"})
            reserved = sum(est for c, est in inflight.values() if c in helper_calls)
        return {"reason": reason, "written": self.clock(), "halted": self.halted,
                "finished": finished, "remaining": remaining, "resumable": resumable,
                "failed": failed,
                "outstanding": {"calls": calls, "reserved_usd": round(reserved, 6),
                                "held_usd": round(sum(c.get("held_usd", 0.0) for c in calls), 6)}}
