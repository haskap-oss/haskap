# harness/host/workflow.py
# Purpose: The host workflow: Haskap's own small format for what the LangGraph host runs
#   (harness.host.graph). Nodes are catalog entry steps, host-agent turns, agents extracted
#   from catalog entries (harness.host.extracted), person approvals, result checks and ends; edges join them, each taken on a closed list of a
#   node's outcomes and, on a loop, at most a stated number of times. This module reads
#   and checks the format and converts Haskap's composed and custom workflows into it.
# Used by: harness.host.graph, harness.host.agentspec, harness.host.cli, tests/host.
#
# The format (JSON, FORMAT):
#   {"format": "haskap-host/1", "name": ..., "description": ..., "start": <node id>,
#    "max_steps": <bound on node runs>,
#    "nodes": [{"id", "type": entry|agent|extracted|person|check|end, ...}],
#    (an entry, agent or extracted node may name its "machine": a machine, or "local"; an
#    agent node done by a person's saved agent names it: "saved_agent": {"id", "version",
#    "name"}, the version pinned when the workflow was made; a crew's step its owner's Haskap
#    runs names them: "crew": {"crew", "owner", "name"})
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
import re
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import (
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
# The words a node's outcome can be, and so what an edge's `when` may name.
OUTCOMES = ("completed", "failed", "stopped", "accept", "revise", "reject", "cannot_verify",
            "passed")
# How an end node ends the run (harness.record.events.LoopOutcomeKind words).
END_OUTCOMES = ("completed", "target_unmet", "external_blocker")
# Bounds no workflow may pass: total node runs, and the times one edge may be taken.
HARD_MAX_STEPS = 200
HARD_MAX_EDGE = 20
DEFAULT_MAX_STEPS = 50
# The host agents a composed workflow's agent steps run as by default.
DEFAULT_HOST_AGENT = "claude-code"
# The host agent a person's saved agent runs on: the one whose adapter narrows its tools to the
# agent's capabilities (adapters/claude_code_adapter/runner.py); it works on every connection.
SAVED_AGENT_HOST = "claude-code"
# The file a reviewing agent turn writes its verdict to, in its working copy.
VERDICT_FILE = "haskap-verdict.json"
_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,47}")
# END, LangGraph's own names, and the host state's keys (harness.host.graph.HostState),
# which a LangGraph node may not be named.
_RESERVED = frozenset({END, "__start__", "__end__", "results", "visits", "taken", "steps",
                       "route", "halt", "trail"})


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


# A catalog entry's entry point, run in its own jail (harness.entries.step.run_in); with
# ``check``, run as a check, its outcome passed or failed by its findings.
class EntryNode(_Strict):
    type: Literal["entry"]
    id: StrictStr
    label: StrictStr = ""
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


# A person's saved agent (harness.catalog.custom) that does an agent node's turn: its id and the
# version of it pinned when the workflow was made or saved, with its name then (for the words when
# it is gone). The host runs that version (harness.host.saved_agents): its purpose, instructions
# and skills given to the turn, its capabilities narrowing the turn's tools, its limits lowering
# the step's, never raising one.
class SavedAgentRef(_Strict):
    id: Annotated[StrictStr, Field(pattern=r"^ca-[0-9a-f]{10}$")]
    version: Annotated[StrictInt, Field(ge=1)]
    name: StrictStr = ""


# One turn of a host agent (a catalog entry of kind host-agent: Claude Code, Codex) given a
# task. On a plan whose own client is not this agent, the entry is re-hosted by the proxy.
# With ``saved_agent`` the turn is done by a person's saved agent (SavedAgentRef): the node type
# a saved agent is in this format, run on SAVED_AGENT_HOST, which narrows its tools to the
# agent's capabilities.
class AgentNode(_Strict):
    type: Literal["agent"]
    id: StrictStr
    label: StrictStr = ""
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
#   without a bounded edge, nodes no edge leads out of or that cannot be reached.
def problems(wf: HostWorkflow) -> list[str]:
    out: list[str] = []
    ids = [n.id for n in wf.nodes]
    if not wf.nodes:
        return ["a workflow needs at least one node"]
    for nid in ids:
        if not _ID.fullmatch(nid) or nid in _RESERVED:
            out.append(f"node id {nid!r} is not allowed (lower-case letters, digits, - and _; "
                       f"not {sorted(_RESERVED)})")
    dupes = sorted({i for i in ids if ids.count(i) > 1})
    if dupes:
        out.append(f"node ids used twice: {dupes}")
    known = set(ids)
    if wf.start not in known:
        out.append(f"the start {wf.start!r} is not a node")
    elif wf.node(wf.start).type == "end":
        out.append("the start cannot be an end")
    if not 1 <= wf.max_steps <= HARD_MAX_STEPS:
        out.append(f"max_steps must be between 1 and {HARD_MAX_STEPS}")
    ends = {n.id for n in wf.nodes if n.type == "end"}
    for e in wf.edges:
        where = f"edge {e.from_} -> {e.to}"
        if e.from_ not in known:
            out.append(f"{where}: {e.from_!r} is not a node")
        elif e.from_ in ends:
            out.append(f"{where}: nothing leads out of an end")
        if e.to not in known and e.to != END:
            out.append(f"{where}: {e.to!r} is not a node")
        bad = [w for w in e.when if w not in OUTCOMES]
        if bad:
            out.append(f"{where}: {bad} are not outcomes ({', '.join(OUTCOMES)})")
        if e.max is not None and not 1 <= e.max <= HARD_MAX_EDGE:
            out.append(f"{where}: max must be between 1 and {HARD_MAX_EDGE}")
    for n in wf.nodes:
        refs = list(getattr(n, "inputs", [])) + list(getattr(n, "of", [])) + (
            list(n.check.of) if getattr(n, "check", None) is not None else []) + (
            [n.measure.of] if getattr(n, "measure", None) is not None else [])
        missing = [r for r in refs if r not in known]
        if missing:
            out.append(f"node {n.id}: {missing} are not nodes")
        if n.type in ("entry", "agent", "extracted") and n.model and "/" not in n.model:
            out.append(f"node {n.id}: model must be route/model, not {n.model!r}")
        if n.type == "extracted":
            mine = sorted(k for k in n.settings if k in ("cwd", "env"))
            if mine:
                out.append(f"node {n.id}: the settings {mine} are Haskap's (the run's "
                           "workspace and commands), not a workflow's")
        if n.type == "agent" and n.verdict_file and not _plain_name(n.verdict_file):
            out.append(f"node {n.id}: verdict_file must be a plain file name")
        if n.type == "agent" and n.skills_from_workspace is not None:
            from harness.host import workspace_skills

            out += [f"node {n.id}: {p}" for p in workspace_skills.name_problems(
                n.skills_from_workspace, n.agent)]
        if n.type == "agent" and n.saved_agent is not None:
            if n.agent != SAVED_AGENT_HOST:
                out.append(f"node {n.id}: a saved agent runs on {SAVED_AGENT_HOST}, not "
                           f"{n.agent!r}")
            if n.skills_from_workspace is not None or n.entry_point:
                out.append(f"node {n.id}: a saved agent carries its own skills and runs as "
                           "itself: no skills_from_workspace or entry_point")
        if getattr(n, "crew", None) is not None:
            if n.machine is not None:
                out.append(f"node {n.id}: a crew's step runs on its owner's Haskap, not on a "
                           "machine")
            if n.type == "agent" and n.saved_agent is not None:
                out.append(f"node {n.id}: a saved agent runs on this Haskap, not a teammate's")
            if n.type == "entry" and n.check is not None:
                out.append(f"node {n.id}: a check runs on this Haskap, not a teammate's")
        if n.type == "check" and not n.of:
            out.append(f"node {n.id}: a check names the nodes whose outputs it checks")
        if n.type == "check":
            out += [f"node {n.id}: {p}" for p in check_setting_problems(
                n.fail_to_pass, n.protected, n.reviewers)]
            if n.measure is not None:
                out += [f"node {n.id}: {p}" for p in measure_problems(n.measure)]
        if n.type == "entry" and n.check is not None and n.workspace == "own" \
                and not n.check.of:
            out.append(f"node {n.id}: a check of the run's working copy works in it, so its "
                       "workspace cannot be own (name what it checks in check.of instead)")
        if n.type == "end":
            continue
        outs = wf.edges_from(n.id)
        if not outs:
            out.append(f"node {n.id}: no edge leads out of it")
        for k, e in enumerate(outs[:-1]):
            if not e.when and e.max is None:
                out.append(f"node {n.id}: its edge to {e.to} is taken always, so the edges "
                           "after it never are")
    if not out:
        out += _loop_problems(wf) + _reach_problems(wf)
    return out


# Returns: The problems of a check's (or a run's) candidate-check settings: a test id that
#   could be read as an option, an empty protected path, a reviewer that is not route/model.
def check_setting_problems(fail_to_pass, protected, reviewers) -> list[str]:
    out = []
    bad = [t for t in fail_to_pass if not t.strip() or t.lstrip().startswith("-")]
    if bad:
        out.append(f"fail_to_pass ids must be test ids, not {bad}")
    if any(not p.strip() for p in protected):
        out.append("a protected path is empty")
    bad = [r for r in reviewers if "/" not in r or not r.split("/", 1)[1]]
    if bad:
        out.append(f"reviewers must be route/model, not {bad}")
    return out


# Returns: The problems of a check's measure: a sha256 that is not one, a tolerance below 0,
#   a claim that names neither a key nor a pattern, a bound out of range.
def measure_problems(m: Measure) -> list[str]:
    out = []
    if not re.fullmatch(r"[0-9a-fA-F]{64}", m.sha256):
        out.append("measure.sha256 must be the evaluator's sha256 (64 hex digits)")
    if not m.evaluator.strip() or m.evaluator.startswith(("/", "-")) or ".." in m.evaluator:
        out.append("measure.evaluator must be a path in the repository")
    if not m.command.strip():
        out.append("measure.command is empty")
    if m.tolerance < 0:
        out.append("measure.tolerance cannot be below 0")
    if isinstance(m.claim, Claim) and not (m.claim.key or m.claim.pattern):
        out.append("measure.claim names neither a key nor a pattern")
    if isinstance(m.claim, Claim) and m.claim.pattern:
        try:
            if re.compile(m.claim.pattern).groups < 1:
                out.append("measure.claim.pattern needs a group around the number")
        except re.error as exc:
            out.append(f"measure.claim.pattern is not a pattern: {exc}")
    if not 10 <= m.timeout_s <= 4 * 3600:
        out.append("measure.timeout_s must be between 10 and 14400")
    return out


def _plain_name(name: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", name)) and ".." not in name


# Returns: A problem for every loop that passes through no edge with a `max` (the edges
#   without one must form no cycle).
def _loop_problems(wf: HostWorkflow) -> list[str]:
    succ: dict[str, list[str]] = {n.id: [] for n in wf.nodes}
    for e in wf.edges:
        if e.max is None and e.to in succ:
            succ[e.from_].append(e.to)
    state: dict[str, int] = {}
    found: list[str] = []

    def visit(nid: str, path: list[str]) -> None:
        state[nid] = 1
        for t in succ[nid]:
            if state.get(t) == 1:
                cyc = path[path.index(t):] + [t]
                found.append("a loop has no bounded edge (give one of its edges a max): "
                             + " -> ".join(cyc))
            elif t not in state:
                visit(t, path + [t])
        state[nid] = 2

    for n in wf.nodes:
        if n.id not in state:
            visit(n.id, [n.id])
    return found


# Returns: A problem naming the nodes no path from the start reaches.
def _reach_problems(wf: HostWorkflow) -> list[str]:
    seen, todo = {wf.start}, [wf.start]
    while todo:
        for e in wf.edges_from(todo.pop()):
            if e.to not in seen and e.to != END:
                seen.add(e.to)
                todo.append(e.to)
    lost = [n.id for n in wf.nodes if n.id not in seen]
    return [f"no path from the start reaches {lost}"] if lost else []


# ------------------------------------------------------------- from Haskap workflows

# The composed workflows' conditions (harness.workflow.composed.CONDITIONS) as outcomes.
CONDITION_OUTCOMES: dict[str, list[str]] = {
    "review_accepted": ["accept"],
    "review_revise": ["revise"],
    "review_cannot_verify": ["cannot_verify"],
    "step_done": ["completed", "accept", "passed"],
}
# The ends a converted workflow may have: (node id, outcome, why).
_ENDS = {
    "blocked": ("end-blocked", "external_blocker",
                "A step could not go on: it failed or was stopped."),
    "unmet": ("end-unmet", "target_unmet",
              "A review or the person still asked for changes when the rounds were used up."),
    "unverified": ("end-unverified", "external_blocker",
                   ("A review could not verify the work, the person rejected it, or the final "
                    "check did not pass.")),
}


# Returns: The outcomes of a composed condition id; the complement when negated.
def _when(cond: str, negated: bool = False) -> list[str]:
    hold = CONDITION_OUTCOMES.get(cond)
    if hold is None:
        raise HostWorkflowError([f"the condition {cond!r} has no host equivalent"])
    return [o for o in OUTCOMES if (o in hold) != negated]


# Returns: The task an agent step's host agent is given: its assignment and instructions.
def _task(s: dict) -> str:
    parts = [str(s.get("assignment") or "").strip(), str(s.get("instructions") or "").strip()]
    return "\n\n".join(p for p in parts if p) or str(s.get("label") or s.get("id"))


# Returns: The ids of the earlier steps a step's inputs come from.
def _input_steps(s: dict, ids: set[str]) -> list[str]:
    return [str(r.get("from")) for r in s.get("inputs") or ()
            if isinstance(r, dict) and str(r.get("from") or "") in ids]


# Converts a composed workflow's step table (harness.workflow.composed.steps_of, as
# harness.workflow.custom_workflows.compile_steps makes it) into a host workflow, keeping
# its semantics: a step that fails ends the run blocked; a review's or person's request for
# changes goes back to the work it is of, at most its revisions times; a repeat runs again
# until its condition holds, at most its max times; a step's `when` is the condition it is
# entered on; a workflow that changes files ends with Haskap's check of the change and the
# person's approval. Agent steps without an entry run as one turn of host_agent; steps run
# alongside one another run one after another.
# Returns: (the host workflow as data, notes on what was changed in converting).
# Errors: HostWorkflowError when a step cannot be converted.
def from_steps(steps: list[dict], *, name: str, description: str = "",
               host_agent: str = DEFAULT_HOST_AGENT) -> tuple[dict, list[str]]:
    steps = [s for s in steps if isinstance(s, dict) and s.get("id")]
    if not steps:
        raise HostWorkflowError(["the workflow has no steps"])
    notes: list[str] = []
    ids = {str(s["id"]) for s in steps}
    nodes: list[dict] = []
    edges: list[dict] = []
    used_ends: set[str] = set()

    def end(kind: str) -> str:
        used_ends.add(kind)
        return _ENDS[kind][0]

    writers: list[str] = []
    for s in steps:
        sid = str(s["id"])
        if s.get("with"):
            notes.append(f"{sid} ran alongside {s['with']}; the host runs it after it")
        if s.get("type") == "human":
            nodes.append({"id": sid, "type": "person", "label": str(s.get("label") or ""),
                          "question": str(s.get("purpose") or s.get("label")
                                          or "Approve this work?"),
                          "of": [str(s["of"])] if s.get("of") in ids else []})
            continue
        mode = s.get("mode")
        if s.get("entry"):
            nodes.append({"id": sid, "type": "entry", "label": str(s.get("label") or ""),
                          "entry": str(s["entry"]), "entry_point": str(s.get("entry_point")),
                          "task": _task(s), "inputs": _input_steps(s, ids),
                          "workspace": "shared" if mode == "write" else "own"})
        else:
            node = {"id": sid, "type": "agent", "label": str(s.get("label") or ""),
                    "agent": host_agent, "task": _task(s), "inputs": _input_steps(s, ids),
                    "workspace": "own" if mode == "read" else "shared"}
            if mode == "review":
                node["verdict_file"] = VERDICT_FILE
                node["task"] = (node["task"] + "\n\n" + _review_brief(s)).strip()
            nodes.append(node)
        if mode == "write":
            writers.append(sid)
    order = [str(s["id"]) for s in steps]
    by_id = {str(s["id"]): s for s in steps}
    finish = "final-check" if writers else END
    for i, sid in enumerate(order):
        s = by_id[sid]
        reviewed = s.get("mode") == "review" or s.get("type") == "human"
        out: list[dict] = []
        if s.get("type") != "human":
            out.append({"to": end("blocked"), "when": ["failed", "stopped"]})
        if reviewed and s.get("of") in ids and int(s.get("revisions") or 0) > 0:
            out.append({"to": str(s["of"]), "when": ["revise"],
                        "max": min(HARD_MAX_EDGE, int(s["revisions"]))})
        rep = s.get("repeat")
        if isinstance(rep, dict) and rep.get("until"):
            back = str(rep.get("from") or "") if rep.get("from") in ids else sid
            out.append({"to": back, "when": _when(str(rep["until"]), negated=True),
                        "max": min(HARD_MAX_EDGE, max(1, int(rep.get("max") or 1)))})
            out.append({"to": end("unmet"), "when": _when(str(rep["until"]), negated=True)})
        # Onward: each later step with a condition is entered when it holds; the first
        # without one (or the finish) otherwise.
        target = finish
        for later in order[i + 1:]:
            cond = str(by_id[later].get("when") or "")
            if cond:
                out.append({"to": later, "when": _when(cond)})
                continue
            target = later
            break
        if reviewed:
            out += [{"to": target, "when": ["accept"]},
                    {"to": end("unmet"), "when": ["revise"]},
                    {"to": end("unverified")}]
        else:
            out.append({"to": target})
        edges += [{"from": sid, **e} for e in out]
    if writers:
        nodes.append({"id": "final-check", "type": "check", "label": "Haskap's checks",
                      "of": writers, "kinds": ["files"]})
        nodes.append({"id": "approve", "type": "person", "label": "Your decision",
                      "question": "Approve the change?", "of": writers})
        edges += [{"from": "final-check", "to": "approve", "when": ["passed"]},
                  {"from": "final-check", "to": end("unverified")},
                  {"from": "approve", "to": END, "when": ["accept"]},
                  {"from": "approve", "to": writers[-1], "when": ["revise"], "max": 3},
                  {"from": "approve", "to": end("unverified")}]
    for kind in sorted(used_ends):
        nid, outcome, why = _ENDS[kind]
        nodes.append({"id": nid, "type": "end", "outcome": outcome, "detail": why})
    data = {"format": FORMAT, "name": name, "description": description, "start": order[0],
            "max_steps": min(HARD_MAX_STEPS, max(DEFAULT_MAX_STEPS, 4 * len(nodes))),
            "nodes": nodes, "edges": edges}
    parse(data)
    return data, notes


# Returns: What a reviewing host-agent turn is told about its verdict file.
def _review_brief(s: dict) -> str:
    return (f"Review the work of step {s.get('of') or 'before you'} in this working copy; do "
            "not change any file. When you have decided, write the file "
            f"{VERDICT_FILE} in the working copy's top folder containing JSON: "
            '{"verdict": "accept" | "revise" | "cannot_verify", "note": "<why, and what to '
            'change>"}.')


# Converts a saved custom workflow record (harness.workflow.custom_workflows) made of agent
# and person steps into a host workflow (from_steps).
# Returns: (the host workflow as data, notes).
# Errors: HostWorkflowError when the record is refused, or holds a whole built-in workflow
#   (those run on the loop engine).
def from_custom(record: Any, *, host_agent: str = DEFAULT_HOST_AGENT) -> tuple[dict, list[str]]:
    from harness.workflow import custom_workflows as cw

    body, shape = cw.parse(record)
    if body is None or shape:
        raise HostWorkflowError([str(p.get("message") or p) for p in shape]
                                or ["not a custom workflow"])
    whole = [s.workflow for s in body.stages if isinstance(s, cw.StageIn)]
    if whole:
        raise HostWorkflowError([(f"the built-in workflows {whole} run on the loop engine, "
                                  "not the host")])
    return from_steps(cw.compile_steps(body), name=body.name, description=body.description,
                      host_agent=host_agent)


# Converts a run's saved definition (workflow.json) whose parameters hold agent steps.
# Returns: (the host workflow as data, notes).
# Errors: HostWorkflowError when it has no agent steps.
def from_definition(definition: dict, *, host_agent: str = DEFAULT_HOST_AGENT
                    ) -> tuple[dict, list[str]]:
    from harness.workflow import composed

    steps = composed.steps_of((definition or {}).get("parameters") or {})
    if not steps:
        raise HostWorkflowError(["the definition has no agent steps"])
    name = str((definition.get("parameters") or {}).get("name") or composed.NAME)
    return from_steps(steps, name=name, host_agent=host_agent)
