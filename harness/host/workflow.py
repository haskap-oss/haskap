# harness/host/workflow.py
# Purpose: The host workflow: Haskap's own small format for what the LangGraph host runs
#   (harness.host.graph). Nodes are catalog entry steps, host-agent turns, agents extracted
#   from catalog entries (harness.host.extracted), person approvals, result checks and ends; edges join them, each taken on a closed list of a
#   node's outcomes and, on a loop, at most a stated number of times. This module reads
#   and checks the format, and words a reviewing turn's brief (harness.ui.run_changes). The rules of its graph
#   are in Rust (harness/platform/shared/native/src/host/workflow.rs).
# Used by: harness.host.graph, harness.host.agentspec, harness.host.cli, tests/host.
#
# The format (JSON, FORMAT):
#   {"format": "haskap-host/1", "name": ..., "description": ..., "start": <node id>,
#    "max_steps": <bound on node runs>,
#    "nodes": [{"id", "type": entry|agent|extracted|routes|person|check|end, ...}],
#    (a routes node runs several routes at the same time and brings their work together:
#    "routes": [{"id", "title", "start": <the route's first node>, "machine"}]. A route's nodes
#    are nodes of this same list, so whatever reads a workflow's steps sees them all; the edges
#    from its last nodes lead to "join". An agent node that leads a team names its members the same
#    way: "team": [{"id", "title", "start", "machine"}]; it starts them itself, harness.host.lead)
#    (an entry, agent or extracted node may name its "machine": a machine, or "local"; an
#    agent node done by a person's saved agent names it: "saved_agent": {"id", "version",
#    "name"}, the version pinned when the workflow was made; a crew's step its owner's Haskap
#    runs names them: "crew": {"crew", "owner", "name"})
#    (an entry, agent or extracted node with "race" is tried by two agents at the same time, each on
#    a copy of its own, and Haskap's checks help pick whose change goes on: harness.host.race. It
#    stays one step here. {"race": {}} is the same agent again on another model; "entry" and
#    "entry_point", "agent" or "saved_agent" name another agent, "model" and "machine" where it runs)
#    "edges": [{"from", "to": <node id or "end">, "when": [<outcome>...], "max": <n>}]}
# A node's outcome is one word of OUTCOMES: an entry, agent turn or extracted agent ends
# completed, failed
# or stopped (or with the verdict its verdict file gives); a person answers accept, revise
# or reject; a check, and an entry run as a check (its "check"), passed or failed. A node's edges are tried in order: the first whose
# `when` holds (empty: always) and whose `max` is not used up is taken. Every loop must pass
# through an edge with a `max`, and the whole run is bounded by `max_steps`. No model,
# network or SDK imports.

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Annotated, Any, Literal

from harness.platform import native
from harness.runtime.typed import (
    BaseModel,
    ConfigDict,
    Discriminator,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
    Tag,
)

FORMAT = "haskap-host/1"
# The reserved edge target that ends the run as completed.
END = "end"
# The reserved edge target that ends a route of a routes node: its work is done and waits to be
# brought together with the other routes'.
JOIN = "join"
# How many routes one routes node may run at the same time, and how deep routes may be nested.
MAX_ROUTES = 8
MAX_ROUTE_DEPTH = 3
# The words a node's outcome can be, and so what an edge's `when` may name.
OUTCOMES = ("completed", "failed", "stopped", "accept", "revise", "reject", "cannot_verify",
            "passed")
# How an end node ends the run (harness.record.events.LoopOutcomeKind words).
END_OUTCOMES = ("completed", "target_unmet", "external_blocker")
# Bounds no workflow may pass: total node runs, and the times one edge may be taken.
HARD_MAX_STEPS = 200
HARD_MAX_EDGE = 20
DEFAULT_MAX_STEPS = 50
# How often an agent may start the members of the team it leads, all of them together, in one turn.
MAX_STARTS = 24
# The host agents a composed workflow's agent steps run as by default.
DEFAULT_HOST_AGENT = "claude-code"
# The host agents a reviewing turn may run as, in order of preference.
HOST_AGENTS = ("claude-code", "codex")
# The host agents that can lead a team: those Haskap's team tools are offered to
# (adapters/_shared/ask_tool.py).
LEADERS = ("claude-code", "codex", "opencode", "gemini-cli", "copilot-cli", "qwen-code", "kimi-cli",
           "roo-cli")
# The host agent a person's saved agent runs on: the one whose adapter narrows its tools to the
# agent's capabilities (adapters/claude_code_adapter/runner.py); it works on every connection.
SAVED_AGENT_HOST = "claude-code"
# The file a reviewing agent turn writes its verdict to, in its working copy.
VERDICT_FILE = "haskap-verdict.json"
# END, LangGraph's own names, and the host state's keys (harness.host.graph.HostState),
# which a LangGraph node may not be named.
_RESERVED = frozenset({END, JOIN, "__start__", "__end__", "results", "visits", "taken", "steps",
                       "route", "halt", "trail"})
_native = native.part("workflow")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


# A catalog entry run as a check (an entry point its manifest declares can act as one):
# what it checks, the outputs of the nodes named in ``of`` (copied into a folder of its own),
# or the run's working copy when none are named; and the lowest level of its findings
# (SARIF's error, warning or note) that fails the check (harness.checks.findings).
class EntryCheck(_Strict):
    of: list[StrictStr] = Field(default_factory=list)
    fail_at: Literal["error", "warning", "note"] = "warning"


# One Library item given to an entry step: its id (the sha256 of its bytes), its file name, its
# kind ("" for a file with no kind) and the name of the entry point's input that takes it.
class LibraryInput(_Strict):
    item: Annotated[StrictStr, Field(pattern=r"^[0-9a-f]{64}$")]
    name: Annotated[StrictStr, Field(min_length=1, max_length=120, pattern=r"^[^/\\.\x00-\x1f]"
                                     r"[^/\\\x00-\x1f]*$")]
    kind: StrictStr = ""
    port: Annotated[StrictStr, Field(min_length=1, max_length=120, pattern=r"^[^/\\.\x00-\x1f]"
                                     r"[^/\\\x00-\x1f]*$")]


# A crew's step that its owner's Haskap runs (harness.host.crew_step): the crew, the owner
# (their Crew ID, 64 hex) and their name then. Their Haskap runs the step on a copy of the run's working
# copy, on its own connections, and sends back the change it made, applied here.
class CrewOwner(_Strict):
    crew: Annotated[StrictStr, Field(pattern=r"^crew-[0-9a-f]{16}$")]
    owner: Annotated[StrictStr, Field(pattern=r"^[0-9a-f]{64}$")]
    name: Annotated[StrictStr, Field(max_length=80)] = ""


# How many minutes a step is expected to take (harness.host.step_time); None when nobody said.
Minutes = Annotated[StrictInt | StrictFloat, Field(gt=0, le=24 * 60)]


# A catalog entry's entry point, run in its own jail (harness.entries.step.run_in); with
# ``check``, run as a check, its outcome passed or failed by its findings.
class EntryNode(_Strict):
    type: Literal["entry"]
    id: StrictStr
    label: StrictStr = ""
    # The step's short name, as the person reads it in a list ("Design and brand"); None (left
    # out of the file) for none: its label says what it does.
    title: StrictStr | None = None
    minutes: Minutes | None = None
    entry: StrictStr
    entry_point: StrictStr
    task: StrictStr = ""
    # Earlier nodes whose outputs are handed to it, written into its task.
    inputs: list[StrictStr] = Field(default_factory=list)
    # shared: the run's working copy; own: a folder of its own; auto: shared when the entry
    # point makes a code change (a files or candidate output), else its own.
    workspace: Literal["auto", "shared", "own"] = "auto"
    # "route/model" this node's requests go to; "" for the run's.
    model: StrictStr = ""
    # The machine (Settings, Machines) this step runs on, "local" for this computer; None for
    # the run's own (`harness host run --machine`, or this computer).
    machine: StrictStr | None = None
    # A crew's step its owner's Haskap runs (CrewOwner); None: this Haskap runs it.
    crew: CrewOwner | None = None
    check: EntryCheck | None = None
    # Project notes from Haskap's memory (harness.memory.notes_for), given to the entry in the
    # form it reads (harness.entries.step: a host agent's own notes file, outside the working
    # copy; any other entry's task), never in the working copy.
    notes: StrictStr | None = None
    # Items from the person's Library this step is given, each to the input of its entry point
    # that takes its kind (harness.record.library_inputs.attach, which alone writes it): copied
    # read-only into the step's inputs folder from the run's own copies (harness.host.graph).
    # None (left out of the file) for none.
    library: list[LibraryInput] | None = None
    # {input of its entry point: a file or folder of the run's working copy} it is given under that
    # input's name, as a copy; "." is all of it, and "@files/<path>" is one of the files the window
    # that started the run kept for it. None (left out of the file) for none.
    given: dict[StrictStr, StrictStr] | None = None
    # The address of the person's own app this step works on, the one address of theirs it may reach
    # (harness.entries.target): set by whoever starts the run, from the person's own words, and
    # confirmed by them. None (left out of the file) for none.
    target: StrictStr | None = None
    # A second agent tries this step at the same time (Race). None (left out of the file): one does it.
    race: Race | None = None


# A person's saved agent (harness.catalog.custom) that does an agent node's turn: its id and the
# version of it pinned when the workflow was made or saved, with its name then (for the words when
# it is gone). The host runs that version (harness.host.saved_agents): its purpose, instructions
# and skills given to the turn, its capabilities narrowing the turn's tools, its limits lowering
# the step's, never raising one.
class SavedAgentRef(_Strict):
    id: Annotated[StrictStr, Field(pattern=r"^ca-[0-9a-f]{10}$")]
    version: Annotated[StrictInt, Field(ge=1)]
    name: StrictStr = ""


# The second of the two agents that try a step at the same time (harness.host.race): a catalog entry's
# entry point, one of an entry's extracted agents, or a person's saved agent; with none of these, the
# step's own agent again. ``model`` "" lets Haskap pick one of another family when the step starts;
# ``machine`` None is the step's own.
class Race(_Strict):
    entry: StrictStr = ""
    entry_point: StrictStr = ""
    agent: StrictStr = ""
    saved_agent: SavedAgentRef | None = None
    model: StrictStr = ""
    machine: StrictStr | None = None


# One route of a routes node, or one member of the team an agent leads: its id, its name as the person
# reads it, the node it starts at and the machine its steps run on (as an entry node's; a step's own
# machine comes first).
class Route(_Strict):
    id: StrictStr
    title: Annotated[StrictStr, Field(max_length=80)] = ""
    start: StrictStr
    machine: StrictStr | None = None


# One turn of a host agent (a catalog entry of kind host-agent: Claude Code, Codex) given a
# task. On a plan whose own client is not this agent, the entry is re-hosted by the proxy.
# With ``saved_agent`` the turn is done by a person's saved agent (SavedAgentRef): the node type
# a saved agent is in this format, run on SAVED_AGENT_HOST, which narrows its tools to the
# agent's capabilities.
class AgentNode(_Strict):
    type: Literal["agent"]
    id: StrictStr
    label: StrictStr = ""
    # Its short name, as an entry node's.
    title: StrictStr | None = None
    minutes: Minutes | None = None
    agent: StrictStr = DEFAULT_HOST_AGENT
    entry_point: StrictStr = ""
    task: StrictStr = ""
    inputs: list[StrictStr] = Field(default_factory=list)
    workspace: Literal["shared", "own"] = "shared"
    # A reviewing turn: the file (in its working copy) it writes {"verdict": accept |
    # revise | cannot_verify, "note": ...} to; its outcome is that verdict.
    verdict_file: StrictStr = ""
    model: StrictStr = ""
    # The machine (Settings, Machines) this step runs on, "local" for this computer; None for
    # the run's own (`harness host run --machine`, or this computer).
    machine: StrictStr | None = None
    # A crew's step its owner's Haskap runs (CrewOwner); None: this Haskap runs it.
    crew: CrewOwner | None = None
    # Skills an earlier step wrote into the run's working copy that this turn is offered,
    # by name or a name's beginning and "*" ("speckit-*"): copied read-only by Haskap and
    # offered as a skill pack's are, only skill text (harness.host.workspace_skills). None:
    # only the skills Haskap gives it.
    skills_from_workspace: list[StrictStr] | None = None
    # Project notes from Haskap's memory, as an entry node's.
    notes: StrictStr | None = None
    # The person's saved agent that does this turn (None: the host agent itself).
    saved_agent: SavedAgentRef | None = None
    # The team this agent leads (harness.host.lead): each member a small workflow of its own, drawn
    # as a route is, which the agent starts with a task when it wants, several at once and again as
    # often as it needs (MAX_STARTS), and whose change it brings into its own copy. None (left out of
    # the file): it works alone.
    team: Annotated[list[Route], Field(min_length=1, max_length=MAX_ROUTES)] | None = None
    # A second agent tries this step at the same time, as an entry node's.
    race: Race | None = None


# An agent extracted from a catalog entry (its Open Agent Spec, adapters/<entry>_adapter/
# extraction/), named by the entry and the agent's id (the spec's id, as Designer's
# list_agents gives it), its loop run as the spec says by Haskap's reference executor in the
# entry's own jail under the same controls as the entry (harness.host.extracted). Its
# settings override the spec's (its limits, say); the workspace and the commands'
# environment are Haskap's.
class ExtractedNode(_Strict):
    type: Literal["extracted"]
    id: StrictStr
    label: StrictStr = ""
    # Its short name, as an entry node's.
    title: StrictStr | None = None
    minutes: Minutes | None = None
    entry: StrictStr
    agent: StrictStr
    task: StrictStr = ""
    inputs: list[StrictStr] = Field(default_factory=list)
    # As an entry node's: auto is shared when the agent's entry point makes a code change.
    workspace: Literal["auto", "shared", "own"] = "auto"
    settings: dict[StrictStr, StrictBool | StrictInt | StrictFloat | StrictStr] = Field(
        default_factory=dict)
    model: StrictStr = ""
    # The machine (Settings, Machines) this step runs on, "local" for this computer; None for
    # the run's own (`harness host run --machine`, or this computer).
    machine: StrictStr | None = None
    # A crew's step its owner's Haskap runs (CrewOwner); None: this Haskap runs it.
    crew: CrewOwner | None = None
    # A second agent tries this step at the same time, as an entry node's.
    race: Race | None = None


# Several routes run at the same time (harness.host.routes), each on a working copy, checkpoint
# and, when named, machine of its own; then their changes are brought together, one route after
# another. Its outcome: completed when every route finished and their work fits together, else
# failed.
class RoutesNode(_Strict):
    type: Literal["routes"]
    id: StrictStr
    label: StrictStr = ""
    title: StrictStr | None = None
    routes: Annotated[list[Route], Field(min_length=2, max_length=MAX_ROUTES)]


# A person's decision (approve, revise or reject) on the outputs of the nodes it names.
class PersonNode(_Strict):
    type: Literal["person"]
    id: StrictStr
    label: StrictStr = ""
    question: StrictStr = ""
    of: list[StrictStr] = Field(default_factory=list)


# Where a measured result's claim is read (harness.checks.remeasure.claimed): an output of
# the result by its name ("" for how the step said it ended), at a dotted key of its JSON or
# by the first group of a pattern.
class Claim(_Strict):
    output: StrictStr = ""
    key: StrictStr = ""
    pattern: StrictStr = ""


# Re-measuring a result that claims a number (harness.checks.remeasure): the evaluator the
# person named (its path in the repository, read at the run's base, and its sha256), the
# command that runs it in a fresh copy of node ``of``'s result, the claim (a number, or
# where it is read), and how far the measurement may be from it (absolute, or a share of
# the claim when relative).
class Measure(_Strict):
    of: StrictStr
    evaluator: StrictStr
    sha256: StrictStr
    command: StrictStr
    claim: StrictFloat | StrictInt | Claim
    tolerance: StrictFloat | StrictInt = 0.0
    relative: StrictBool = False
    timeout_s: StrictInt = 1800


# A custom entry whose checks a check node runs (harness.custom_entries.checking): the entry in the
# folder entry/ of the run's working copy, as ``slug``; ``made``: written in this run, so one that
# passes is put into the person's folder, waiting for them to add it; ``was``: the hash of the
# folder it is a new version of ("" for a new entry), so what the person changed meanwhile is kept;
# ``digest``: the version of Haskap's own copies to check ("" for the approved one).
class CustomCheck(_Strict):
    slug: Annotated[StrictStr, Field(pattern=r"^[a-z0-9][a-z0-9-]{1,47}$")]
    made: StrictBool = False
    was: Annotated[StrictStr, Field(pattern=r"^([0-9a-f]{64})?$")] = ""
    digest: Annotated[StrictStr, Field(pattern=r"^([0-9a-f]{64})?$")] = ""


# Haskap's checks of what earlier nodes produced: each output is what its kind says
# (harness.entries.kinds.check_file); a code change gets the code checks
# (harness.host.checks); every other result a review by a model of another family
# (harness.checks.review), given the task and the kill criteria; a report's quotations are
# checked against their sources (harness.checks.quotes); a measured result is measured
# again (harness.checks.remeasure).
class CheckNode(_Strict):
    type: Literal["check"]
    id: StrictStr
    label: StrictStr = ""
    of: list[StrictStr]
    # Artifact kinds that must be among what was produced ("files": a change to the copy).
    kinds: list[StrictStr] = Field(default_factory=list)
    # For a code change, Haskap's candidate checks (harness.host.checks): the test command
    # run on the candidate in the sandbox ("" for the run's), the tests that must fail on
    # the run's base and pass on the candidate, the paths the change must not touch (beside
    # the run's), and the "route/model" of each independent reviewer (beside the run's;
    # only those of a family other than the change's authors review it).
    tests: StrictStr = ""
    fail_to_pass: list[StrictStr] = Field(default_factory=list)
    protected: list[StrictStr] = Field(default_factory=list)
    reviewers: list[StrictStr] = Field(default_factory=list)
    # What would make the result a failure, given to its reviewer with the task.
    kill_criteria: list[StrictStr] = Field(default_factory=list)
    # The documentation files or folders the task is limited to, when it changes nothing else
    # (the plan's documentation_only): a change of only those needs no test of its own
    # (harness.checks.efficacy.documentation_task); one that touches source still does.
    documentation: list[StrictStr] = Field(default_factory=list)
    measure: Measure | None = None
    # A custom entry's checks (CustomCheck) in place of all of the above; None (left out of the
    # file) for every other check.
    custom_entry: CustomCheck | None = None


# Ends the run with an outcome.
class EndNode(_Strict):
    type: Literal["end"]
    id: StrictStr
    label: StrictStr = ""
    outcome: Literal["completed", "target_unmet", "external_blocker"] = "completed"
    detail: StrictStr = ""


def _node_type(v: Any) -> str:
    return str(v.get("type") if isinstance(v, dict) else getattr(v, "type", ""))


Node = Annotated[Annotated[EntryNode, Tag("entry")] | Annotated[AgentNode, Tag("agent")]
                 | Annotated[ExtractedNode, Tag("extracted")]
                 | Annotated[RoutesNode, Tag("routes")]
                 | Annotated[PersonNode, Tag("person")] | Annotated[CheckNode, Tag("check")]
                 | Annotated[EndNode, Tag("end")], Discriminator(_node_type)]


# An edge: from one node to another (or END), when its outcome is one of `when` (empty:
# always), at most `max` times when set.
class Edge(_Strict):
    from_: StrictStr = Field(alias="from")
    to: StrictStr
    when: list[StrictStr] = Field(default_factory=list)
    max: StrictInt | None = None


class HostWorkflow(_Strict):
    format: Literal["haskap-host/1"] = FORMAT
    name: StrictStr
    description: StrictStr = ""
    start: StrictStr
    max_steps: StrictInt = DEFAULT_MAX_STEPS
    nodes: list[Node]
    edges: list[Edge] = Field(default_factory=list)

    # Returns: The node with id nid, or None.
    def node(self, nid: str):
        return next((n for n in self.nodes if n.id == nid), None)

    # Returns: The edges out of node nid, in order.
    def edges_from(self, nid: str) -> list[Edge]:
        return [e for e in self.edges if e.from_ == nid]

    # Returns: The workflow as JSON data ("from" as the edges' key).
    def dump(self) -> dict:
        return self.model_dump(mode="json", by_alias=True, exclude_none=True)


class HostWorkflowError(ValueError):
    # Stores the problems; the message joins them.
    def __init__(self, problems: list[str]):
        self.problems = list(problems)
        super().__init__("; ".join(self.problems) or "refused")


# Returns: The workflow parsed from data and checked (problems()).
# Errors: HostWorkflowError with every problem found (shape or graph).
def parse(data: Any) -> HostWorkflow:
    from harness.entries import registry

    try:
        # A node saved under an entry's old id is its replacement's (adapters/index.yaml).
        wf = HostWorkflow.model_validate(registry.renamed_workflow(data))
    except ValueError as exc:
        raise HostWorkflowError([f"not a host workflow: {exc}"]) from exc
    found = problems(wf) or empty_folder_problems(wf)
    if found:
        raise HostWorkflowError(found)
    return wf


# Returns: One sentence for each entry node that would scan an empty folder: its entry point
#   only reads the working copy and reports findings (a scanner: working-copy mode "ro",
#   scan-findings output or a declared check, no files or candidate output), the node's
#   workspace is not "shared" (so an empty folder of its own), and nothing is given to it (no
#   inputs, no check, no Library items): it would find nothing and pass.
#   Entries the catalog does not list are left to the run's own refusal.
def empty_folder_problems(wf: HostWorkflow) -> list[str]:
    from harness.entries import registry
    from harness.entries.manifest import workspace_of

    out = []
    for n in wf.nodes:
        if n.type != "entry" or n.workspace == "shared" or n.inputs or n.check is not None \
                or n.library:
            continue
        try:
            e = registry.get(n.entry)
        except ValueError:
            continue
        if e is None:
            continue
        m = e.manifest
        point = next((p for p in m.entry_points
                      if p.id == (n.entry_point or (m.entry_points[0].id))), None) \
            if m.entry_points else None
        if point is None or not hasattr(getattr(m, "sandbox", None), "workspace") \
                or workspace_of(m, point) != "ro" \
                or any(o.kind in ("files", "candidate") for o in point.outputs) \
                or not (point.check is not None
                        or any(o.kind == "scan-findings" for o in point.outputs)):
            continue
        out.append(f"node {n.id}: {m.name}'s {point.id} only reads a working copy, and this node "
                   "would give it an empty folder, so it would scan nothing and report a pass; "
                   'set the node\'s workspace to "shared" to scan the run\'s working copy, or '
                   "give it inputs or Library items")
    return out


# Returns: The workflow in the file at path (JSON), parsed and checked.
# Errors: HostWorkflowError when it cannot be read or is refused.
def load(path: Path) -> HostWorkflow:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise HostWorkflowError([f"{path} cannot be read as JSON: {exc}"]) from exc
    return parse(data)


# Returns: The canonical JSON bytes of a workflow (what its sha256 is of).
def encode(wf: HostWorkflow) -> bytes:
    return json.dumps(wf.dump(), sort_keys=True, separators=(",", ":")).encode()


# Returns: The hex sha256 of the workflow's canonical JSON.
def sha256(wf: HostWorkflow) -> str:
    return hashlib.sha256(encode(wf)).hexdigest()


# Returns: Every problem of the workflow's graph: ids, references, conditions, bounds, loops
#   without a bounded edge, nodes no edge leads out of or that cannot be reached; and of its routes and teams:
#   one that is not separate from the others or from the flow around it, that never joins, that holds a step only
#   the whole run can take (Haskap's checks and the person's decision come after the routes join), or that reads
#   what a route beside it makes while both run. The members of a team are held to the same, and take nothing from
#   the agent that leads them but the task it gives them.
def problems(wf: HostWorkflow) -> list[str]:
    return _native.problems(wf.dump(), _RULES)


# How the two attempts at step "x" that two agents try at the same time are named: x-try1, x-try2.
TRIES = ("try1", "try2")
# What problems() holds a workflow to.
_RULES = {"reserved": sorted(_RESERVED), "outcomes": OUTCOMES, "leaders": LEADERS, "tries": TRIES,
          "saved_agent_host": SAVED_AGENT_HOST, "max_steps": HARD_MAX_STEPS, "max_edge": HARD_MAX_EDGE,
          "max_depth": MAX_ROUTE_DEPTH}


# Returns: The id of attempt ``which`` (one of TRIES) at step ``nid``.
def attempt_id(nid: str, which: str) -> str:
    return f"{nid}-{which}"


# Returns: {attempt id: (step id, "try1" or "try2")} of every step of workflow ``wf`` (as data) that two
#   agents try at the same time, and of the members of the team such a step leads.
# Used by: whatever shows an attempt as its step's (harness.ui.host_runs, harness.host.go_back).
def attempts(wf: dict) -> dict[str, tuple[str, str]]:
    return dict(_native.attempts(wf or {}, TRIES))


# Returns: (workflow ``wf`` (as data) with each step two agents try as what it runs: a routes node of its
#   name whose two routes are its attempts, each with the team it leads (race_workflow); {id: such a step
#   as it was}). One that cannot be read stays as it is.
# Used by: with_attempts, harness.ui.plan_graph (a workflow's graph).
def opened(wf: dict) -> tuple[dict, dict[str, dict]]:
    was: dict[str, dict] = {}
    while any(isinstance(n, dict) and n.get("race") is not None for n in wf.get("nodes") or []):
        try:
            parsed = HostWorkflow.model_validate(wf)
            node = next(n for n in parsed.nodes if getattr(n, "race", None) is not None)
            inner = race_workflow(parsed, node)[0].dump()
        except ValueError:
            break
        team = {k for r in parts_of(node) for k in route_nodes(parsed, r.start)}
        was[node.id] = next(n for n in wf["nodes"] if n["id"] == node.id)
        kept = [n for n in wf["nodes"] if n["id"] not in team and n["id"] != node.id]
        have = {n["id"] for n in kept}
        wf = {**wf, "nodes": [*kept, *(n for n in inner["nodes"] if n["id"] not in have)],
              "edges": [*(e for e in wf["edges"] if e["from"] not in team),
                        *(e for e in inner["edges"] if e["from"] != node.id)]}
    return wf, was


# Returns: Workflow ``wf`` (as data) with each attempt at a step two agents try, and the team it leads, as
#   nodes of their own beside the step, for what reads a run's records by node.
# Used by: harness.ui.host_runs, harness.haskap_agents.driving.
def with_attempts(wf: dict) -> dict:
    more, was = opened(wf)
    have = {str(n.get("id")) for n in wf.get("nodes") or [] if isinstance(n, dict)}
    return {**wf, "nodes": [*wf["nodes"], *(n for n in more["nodes"] if n["id"] not in have)]} if was else wf


# Returns: The step that ``nid`` is an attempt at, by ``tries`` (attempts()); ``nid`` for any other.
def step_of(tries: dict[str, tuple[str, str]], nid: str) -> str:
    nid = str(nid or "")
    while nid in tries:
        nid = tries[nid][0]
    return nid


# Returns: The two nodes that try step ``node`` at the same time: its own, then its race's.
def attempt_nodes(node) -> list:
    r = node.race
    first = node.model_copy(update={"id": attempt_id(node.id, TRIES[0]), "race": None})
    also = {"id": attempt_id(node.id, TRIES[1]), "race": None,
            **({"model": r.model} if r.model else {}),
            **({"machine": r.machine} if r.machine is not None else {})}
    if r.saved_agent is None and not r.entry:
        return [first, node.model_copy(update=also)]
    # (Another agent is given the same task, inputs and working copy; what is the first agent's own,
    # its team, skills and settings, is not carried over.)
    same = {k: getattr(node, k) for k in ("label", "title", "minutes", "task", "inputs", "workspace",
                                          "machine", "crew")}
    if r.saved_agent is not None:
        own = same["workspace"] if same["workspace"] != "auto" else "shared"
        return [first, AgentNode(type="agent", agent=SAVED_AGENT_HOST, saved_agent=r.saved_agent,
                                 notes=getattr(node, "notes", None), **{**same, "workspace": own, **also})]
    if r.agent:
        return [first, ExtractedNode(type="extracted", entry=r.entry, agent=r.agent, **{**same, **also})]
    from harness.record import library_inputs

    return [first, EntryNode(type="entry", entry=r.entry, entry_point=r.entry_point,
                             notes=getattr(node, "notes", None), target=getattr(node, "target", None),
                             library=library_inputs.for_entry(
                                 getattr(node, "library", None), r.entry, r.entry_point),
                             **{**same, **also})]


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
    return DEFAULT_HOST_AGENT


# Returns: Node ``n`` of a workflow (as data) as each agent that does it: itself, and for one two agents
#   try the second as a node of the same id.
# Used by: harness.host.estimate, harness.ui.plan_runs.
def doers(n: dict) -> list[dict]:
    r = n.get("race")
    if r is None:
        return [n]
    kept = {k: v for k, v in n.items() if k != "race"}
    more = {k: r[k] for k in ("model", "machine") if r.get(k)}
    if r.get("saved_agent") or r.get("entry"):
        kept = {k: kept[k] for k in ("id", "label", "title", "task", "workspace", "machine") if k in kept}
        more |= {"type": "agent", "agent": SAVED_AGENT_HOST, "saved_agent": r["saved_agent"]} \
            if r.get("saved_agent") else {"type": "extracted" if r.get("agent") else "entry",
                                          **{k: r[k] for k in ("entry", "entry_point", "agent") if r.get(k)}}
    return [{k: v for k, v in n.items() if k != "race"}, {**kept, **more}]


# Returns: The workflow of the race of step ``node`` of ``wf`` alone (harness.host.race): a routes node
#   of its name whose two routes are its attempts, each with what it leads (a team's steps, named for
#   the attempt); and that routes node. ``second`` is the attempt node to use for the second.
def race_workflow(wf: HostWorkflow, node, second=None) -> tuple[HostWorkflow, RoutesNode]:
    pair = attempt_nodes(node)
    if second is not None:
        pair[1] = second
    nodes, edges, ends = [], [], {}
    for which, n in zip(TRIES, pair, strict=True):
        under = [k for r in parts_of(n) for k in route_nodes(wf, r.start)]
        named = {k: attempt_id(k, which) for k in under}

        def of(k: str, named=named) -> str:
            return named.get(k, k)

        def renamed(x, named=named, of=of):
            moved = {f: [r.model_copy(update={"start": of(r.start)}) for r in getattr(x, f)]
                     for f in ("team", "routes") if getattr(x, f, None)}
            took = {"inputs": [of(k) for k in x.inputs]} if getattr(x, "inputs", None) else {}
            return x.model_copy(update={**moved, **took, **({"id": of(x.id)} if x.id in named else {})})

        nodes += [renamed(n), *(renamed(wf.node(k)) for k in under)]
        edges.append(Edge(**{"from": n.id, "to": JOIN}))
        for e in wf.edges:
            if e.from_ in named:
                edges.append(e.model_copy(update={"from_": of(e.from_), "to": of(e.to)}))
                if (end := wf.node(e.to)) is not None and end.type == "end":
                    ends[end.id] = end
    fork = RoutesNode(type="routes", id=node.id, label=node.label, title=node.title,
                      routes=[Route(id=t, start=n.id) for t, n in zip(TRIES, pair, strict=True)])
    edges.append(Edge(**{"from": node.id, "to": END}))
    return HostWorkflow(name=wf.name, start=node.id, max_steps=wf.max_steps,
                        nodes=[fork, *nodes, *ends.values()], edges=edges), fork


# Returns: The separate parts of the flow node ``n`` holds: a routes node's routes, the members of the
#   team an agent leads; none for any other node.
def parts_of(n) -> list[Route]:
    return list(getattr(n, "routes", None) or getattr(n, "team", None) or ())


# Returns: What the graph of ``wf`` is made of, as data: its nodes' ids, types, routes and teams, and its edges.
def _graph(wf: HostWorkflow) -> dict:
    asked = {"mode": "json", "by_alias": True, "exclude_none": True}
    return {**wf.model_dump(**asked, include={"start", "edges"}),
            "nodes": [n.model_dump(**asked, include={"id", "type", "routes", "team"}) for n in wf.nodes]}


# Returns: The ids of the nodes of the route that starts at node ``start``, in the order they
#   are reached: up to "join", "end" and the end nodes (left out), and with the nodes of the
#   routes nested in it.
def route_nodes(wf: HostWorkflow, start: str) -> list[str]:
    return _native.route_nodes(_graph(wf), start)


# Returns: The ids of the nodes of workflow ``wf`` (as data) in the order they are first reached
#   from its start, then any left. A routes node comes after its routes' steps, route by route:
#   it is where their work is brought together. An agent that leads a team comes before its members'.
# Used by: harness.ui.plan_graph, harness.ui.host_runs, harness.haskap_agents.workflow_recipes.
def in_order(wf: dict) -> list[str]:
    return _native.in_order(wf)


# Returns: {node id: the (routes node id, route id) pairs it runs under, outermost first} for
#   every node in a route (for a team's member: the id of the agent that leads it, and the member's);
#   a node of the workflow's own flow is not in it.
def routes_of(wf: HostWorkflow) -> dict[str, tuple[tuple[str, str], ...]]:
    return dict(_native.routes_of(_graph(wf)))


# Returns: The workflow of route ``route`` alone, as its own run drives it (harness.host.routes):
#   its nodes and the end nodes they lead to, its "join" the end of it, bounded by
#   ``max_steps``.
def route_workflow(wf: HostWorkflow, route: Route, max_steps: int) -> HostWorkflow:
    mine = set(route_nodes(wf, route.start))
    inner = {k for n in wf.nodes if n.id in mine
             for r in parts_of(n) for k in route_nodes(wf, r.start)}
    edges = [e.model_copy(update={"to": END}) if e.to == JOIN and e.from_ not in inner else e
             for e in wf.edges if e.from_ in mine]
    ends = {e.to for e in edges}
    nodes = [n for n in wf.nodes if n.id in mine or (n.type == "end" and n.id in ends)]
    return HostWorkflow(name=f"{wf.name}: {route.title or route.id}", start=route.start,
                        max_steps=max_steps, nodes=nodes, edges=edges)


# Returns: The problems of a check's (or a run's) candidate-check settings: a test id that
#   could be read as an option, an empty protected path, a reviewer that is not route/model.
def check_setting_problems(fail_to_pass, protected, reviewers) -> list[str]:
    return _native.setting_problems(list(fail_to_pass), list(protected), list(reviewers))


# ------------------------------------------------------------- reviews

# Returns: What a reviewing host-agent turn is told about its verdict file.
def _review_brief(s: dict) -> str:
    return (f"Review the work of step {s.get('of') or 'before you'} in this working copy; do "
            "not change any file. When you have decided, write the file "
            f"{VERDICT_FILE} in the working copy's top folder containing JSON: "
            '{"verdict": "accept" | "revise" | "cannot_verify", "note": "<why, and what to '
            'change>"}.')
