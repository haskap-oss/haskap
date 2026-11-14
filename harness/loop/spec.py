# harness/loop/spec.py
# Purpose: The loop section of a blueprint: a closed-vocabulary state machine and its validation.
# Used by: harness.loop.engine, harness.loop.measure, harness.workflow.blueprints, harness.cli,
#   harness.ui.loop_graph.
#
# A state machine over a closed vocabulary of actions, guards and checks that
# Haskap implements in code; the YAML holds no free code. Each state has exactly
# one action; its next transitions are tried in order and the first whose guard
# holds wins, the last being else. A guard expression is one or more guard names
# joined by "&", each optionally prefixed by "not", for example:
#     next:
#       - {if: "gaps_remain & progress_made & bounds_left", to: investigate}
#       - {else: synthesize}
# LoopSpec refuses at load (problems) an unknown start, state, action field,
# guard, check or schema, a missing else, an unreachable state, a state from which
# no end is reachable, and a cycle none of whose guards is a bound guard. Bounds
# refuses values above HARD_MAX. A parallel state runs its group (call, review or build
# states without transitions of their own, at most one build) and moves on when all are
# done; a state's rounds bound how often step_rounds_left lets it send work back (agent
# steps, harness.workflow.composed). The engine refuses any transition the approved
# specification does not declare (LoopSpec.declared) and stops a phase after
# MAX_TRANSITIONS. Pydantic only, no SDK. The pydantic class docstrings are kept:
# they are the models' schema descriptions.

from __future__ import annotations

import hashlib
import json
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_serializer, model_validator

Action = Literal["call", "fanout", "build", "measure", "check", "judge", "evaluate",
                 "select", "report", "review", "parallel", "human", "end", "adapter"]
ACTIONS: tuple[str, ...] = ("call", "fanout", "build", "measure", "check", "judge",
                            "evaluate", "select", "report", "review", "parallel", "human", "end",
                            "adapter")

OutcomeKind = Literal["completed", "negative_result", "target_unmet",
                      "resources_exhausted", "external_blocker"]
OUTCOMES: tuple[str, ...] = ("completed", "negative_result", "target_unmet",
                             "resources_exhausted", "external_blocker")

# Guards that read a bound. A cycle must be guarded by at least one of them.
BOUND_GUARDS: frozenset[str] = frozenset({"bounds_left", "patience_left", "repairs_left",
                                          "design_revisions_left", "step_rounds_left"})

# Every guard is a pure function of (state document, records) in
# harness.loop.engine.GUARDS; this is the closed list of their names.
GUARDS: frozenset[str] = BOUND_GUARDS | frozenset({
    # ledger
    "all_required_verified", "verified", "milestones_left",
    # research
    "gaps_remain", "progress_made",
    # measurement and optimisation
    "target_met", "improved", "candidates_left",
    # science and reproduction
    "critique_accepted", "supported", "replicated", "envelope_exceeded",
    # computational research: every question answered; an analysis command named
    "answered", "analysis_planned",
    # refinement
    "thresholds_met", "confirmed",
    # stalls (the last `diagnose` check's cause) and what the plan allows
    "blocker_open", "cause_quota", "cause_tool_defect", "cause_environment",
    "cause_missing_context", "cause_strategy", "cause_model_output",
    "alternate_available", "model_escalation",
    # a build state that produced no candidate (nothing committed, or not
    # attempted as a repeat): what follows must not judge nothing
    "no_candidate",
    # the last judge failed on something a builder's change can fix
    "repairable",
    # the target was met by a verified measurement at some point of the run
    "target_reached",
    # diagnose and repair: the recorded reproduction failed on the original
    # version, as Haskap ran it (harness.loop.repair)
    "symptom_reproduced",
    # agent steps (harness.workflow.composed): the last review's verdict, the
    # last step's own word that its work is finished, a step that gave no
    # usable answer, and a work step whose commit lacks a required output or holds
    # an invalid one
    "review_accepted", "review_revise", "review_cannot_verify", "step_done", "step_failed",
    "step_output_missing",
    # Haskap's CAD check (harness.cad.check) passed on the current candidate; the last
    # unit's builder disputed its failure with a reason, committing nothing
    "cad_check_passed", "cad_disputed",
    # Test security (harness.specialists.proofs): the last proofs re-run reproduced at
    # least one finding on a fresh started copy; the last proofs re-run reproduced none on
    # the current candidate (so the proven weaknesses are fixed)
    "proofs_reproduced", "proofs_cleared",
})

# Deterministic checks over records (harness.loop.engine / detectors).
CHECKS: frozenset[str] = frozenset({
    "citations", "support_consistency", "report_claims", "preregistration_freeze",
    "exploratory_labels", "interpretation_vs_rule",
    "milestone_coverage", "milestone_checkpoint", "diagnose",
    # diagnose and repair (harness.loop.repair)
    "reproduction", "repair_verdict",
    # Haskap's CAD check of the current candidate (harness.cad.check)
    "cad",
    # Test security: Haskap re-runs each proof on a fresh started copy (harness.specialists.proofs)
    "proofs",
    # Author and Illustrator: offline rendering and provenance.
    "latex", "diagram", "figure",
})

# Output schemas a loop role answers in (harness.loop.schemas.SCHEMAS).
SCHEMA_NAMES: frozenset[str] = frozenset({
    "QuestionsOut", "ResearchFindingsOut", "SupportOut", "ReportOut", "PreregistrationOut",
    "CritiqueOut", "InterpretationOut", "MilestonesOut",
    "EvaluationOut", "DiagnosisOut", "ReproductionOut", "RepairOut",
    "StepOut", "StepReviewOut",
})

FANOUT_OVER: tuple[str, ...] = ("open_questions", "gap_questions", "parents")
MEASURE_PURPOSES: tuple[str, ...] = ("baseline", "candidate", "replication", "analysis",
                                     "verification",
                                     # diagnose and repair (harness.loop.repair): the
                                     # reproduction on the original version, the
                                     # regression check before and after, the
                                     # original suite on both
                                     "reproduction", "regression", "suite")

# The State fields only agent steps set (left out of a dump while unset).
_STEP_FIELDS = ("step", "group", "needs", "rounds", "entry", "entry_point")

# Hard maxima in code: a definition may lower a bound, never raise one past these.
HARD_MAX: dict[str, int] = {
    "iterations": 50, "requests": 3000, "concurrency": 4, "repairs_per_requirement": 3,
    "patience": 5, "design_revisions": 3, "questions": 12,
    # wall_seconds is held by the definition's deadline; this is the ceiling
    # of what a loop may ask for at all (one day).
    "wall_seconds": 86400,
}
# Total transitions of one loop phase, whatever its guards say: a last stop
# for a machine whose cycles are bounded only by guards that keep holding.
MAX_TRANSITIONS = 2000
# The most rounds one state may take again (a review's revisions, a step's repeats):
# what step_rounds_left reads for that state (State.rounds).
STEP_ROUNDS_MAX = 6
# What a step may need of a model beyond tool calls.
STEP_NEEDS: tuple[str, ...] = ("vision",)

# The local compute envelope a measurement or preregistration must fit. More is
# an `external_blocker` before execution, naming the exact requirement.
ENVELOPE: dict[str, object] = {
    "gpu": False, "network": False, "mem_mb": 2048, "timeout_s": 1800, "cpu_s": 1800,
}
MEASURE_TIMEOUT_DEFAULT = 300


# Raised for a loop specification Haskap will not run, with every reason.
class LoopSpecError(ValueError):
    pass


# One transition of a state: {if: <guard expression>, to: <state>} or {else: <state>}.
class Transition(BaseModel):
    """``{if: <guard expression>, to: <state>}`` or ``{else: <state>}``."""

    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)

    if_: str = Field(default="", alias="if")
    to: str = ""
    else_: str = Field(default="", alias="else")

    # Validator: refuses a transition that is neither exactly {if, to} nor {else}.
    # Errors: ValueError (reported by pydantic as a validation error).
    @model_validator(mode="after")
    def _one_form(self) -> Transition:
        if bool(self.else_) == bool(self.if_ or self.to):
            raise ValueError("a transition is either {if, to} or {else}")
        if self.if_ and not self.to:
            raise ValueError("a transition with `if` needs `to`")
        if self.to and not self.if_:
            raise ValueError("a transition with `to` needs `if` (or use `else`)")
        return self

    # Returns the state the transition goes to.
    @property
    def target(self) -> str:
        return self.else_ or self.to

    # Returns the guard expression, or "else".
    @property
    def guard(self) -> str:
        return self.if_ or "else"

    # Returns [(negated, guard name)] for the guard; [] for else.
    # Errors: ValueError through parse_guard.
    def terms(self) -> list[tuple[bool, str]]:
        return parse_guard(self.if_) if self.if_ else []


_TERM = re.compile(r"^(not\s+)?([a-z_]+)$")


# Parses a guard expression: "a & not b" -> [(False, "a"), (True, "b")].
# Errors: ValueError for any term that is not a lower-case guard name.
def parse_guard(expr: str) -> list[tuple[bool, str]]:
    out = []
    for raw in expr.split("&"):
        m = _TERM.match(raw.strip())
        if not m:
            raise ValueError(f"guard {expr!r}: {raw.strip()!r} is not a guard name")
        out.append((bool(m.group(1)), m.group(2)))
    return out


# One state of the machine: its action, the fields that action needs, and its transitions.
class State(BaseModel):
    action: Action
    agent: str = ""                       # call, fanout, build, evaluate
    schema_: str = Field(default="", alias="schema")   # call, fanout, evaluate
    check: str = ""                       # check
    over: Literal["", "open_questions", "gap_questions", "parents"] = ""   # fanout
    purpose: Literal["", "baseline", "candidate", "replication", "analysis",
                     "verification", "reproduction", "regression", "suite"] = ""  # measure
    session: Literal["fresh", "continue"] = "fresh"
    iteration: bool = False               # the loop head: entries count against `iterations`
    outcome: Literal["", "completed", "negative_result", "target_unmet",
                     "resources_exhausted", "external_blocker"] = ""   # end
    # The state's assignment in plain words, for the working brief.
    assignment: str = ""
    # A read-only call: no commit is expected of it.
    read_only: bool = False
    # An agent step's id (harness.workflow.composed): its outputs are checked against
    # the commit and records (Engine._took_StepOut) and recorded under it.
    step: str = ""
    # human: the earlier step its Send back targets (empty: the ordinary onward route).
    of_: str = Field(default="", alias="of")
    # parallel: the states it runs together; it moves on when all of them are done.
    # They have no transitions of their own.
    group: tuple[str, ...] = ()
    # What the step needs of a model beyond tool calls (STEP_NEEDS): every chain
    # entry, backup and retry of its calls is held to it.
    needs: tuple[Literal["vision"], ...] = ()
    # How many times step_rounds_left lets this state send the work round again.
    rounds: int = Field(default=0, ge=0, le=STEP_ROUNDS_MAX)
    # adapter: the catalog entry (harness.entries) this state runs, and which of its entry
    # points. Left out of the dump while unset, so machines without them hash as before.
    entry: str = ""
    entry_point: str = ""
    next: tuple[Transition, ...] = ()

    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)

    # Serializer: leaves out the agent-step fields while they are unset, so a machine
    # without agent steps dumps (and hashes) as it did before they existed.
    @model_serializer(mode="wrap")
    def _dump(self, handler):
        data = handler(self)
        for k in _STEP_FIELDS:
            if not data.get(k):
                data.pop(k, None)
        return data


# A loop's bounds: defaults a definition may lower, never above HARD_MAX.
class Bounds(BaseModel):
    """Defaults a definition may lower; `HARD_MAX` holds the ceiling."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    iterations: int = Field(default=6, ge=1)
    requests: int = Field(default=600, ge=1)
    wall_seconds: int = Field(default=7200, ge=60)
    concurrency: int = Field(default=3, ge=1)
    repairs_per_requirement: int = Field(default=2, ge=0)
    patience: int = Field(default=2, ge=1)
    design_revisions: int = Field(default=2, ge=0)
    questions: int = Field(default=6, ge=1)
    # Owner-approved only: a stalled agent may move to its own chain's next entry.
    model_escalation: bool = False

    # Validator: refuses bounds above HARD_MAX.
    # Errors: ValueError (reported by pydantic as a validation error).
    @model_validator(mode="after")
    def _within_hard_max(self) -> Bounds:
        over = [f"{k} {getattr(self, k)} > {v}" for k, v in HARD_MAX.items()
                if getattr(self, k) > v]
        if over:
            raise ValueError("bounds above Haskap's hard maxima: " + ", ".join(over))
        return self

    # Returns these bounds with a definition's values applied, each only lowering its bound;
    # unknown keys and model_escalation are ignored. Raising is a person's decision (raised).
    def lowered(self, **asked: int) -> Bounds:
        cur = self.model_dump()
        for k, v in asked.items():
            if k not in cur or k == "model_escalation":
                continue
            cur[k] = min(cur[k], int(v))
        return Bounds(**cur)

    # Returns bounds with a person's raised values applied, still under HARD_MAX.
    # Errors: a pydantic ValidationError above the hard maxima.
    def raised(self, **asked: int) -> Bounds:
        return Bounds(**{**self.model_dump(), **{k: int(v) for k, v in asked.items()}})


_REQUIRED_FIELDS: dict[str, tuple[str, ...]] = {
    "call": ("agent", "schema_"), "fanout": ("agent", "schema_", "over"), "build": ("agent",),
    "measure": ("purpose",), "check": ("check",), "judge": (), "evaluate": ("agent", "schema_"),
    "select": (), "report": (), "review": ("agent", "schema_"), "parallel": ("group",),
    "end": ("outcome",), "adapter": ("entry", "entry_point"),
}
_FIELD_WORD = {"schema_": "schema"}


# The whole loop section: start state, states, bounds and success guards. Validated whole
# at construction (problems).
class LoopSpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    start: str
    states: dict[str, State] = Field(min_length=1)
    bounds: Bounds = Field(default_factory=Bounds)
    success: tuple[str, ...] = Field(min_length=1)

    # Validator: refuses the machine when problems() reports anything.
    # Errors: ValueError with every reason (reported by pydantic as a validation error).
    @model_validator(mode="after")
    def _valid(self) -> LoopSpec:
        issues = problems(self)
        if issues:
            raise ValueError("; ".join(issues))
        return self

    # Returns the specification's identity: sha256 of its canonical JSON (by alias).
    def sha256(self) -> str:
        return hashlib.sha256(json.dumps(self.model_dump(mode="json", by_alias=True),
                                         sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    # Returns (from, to, guard) for every declared transition.
    def edges(self) -> list[tuple[str, str, str]]:
        return [(name, t.target, t.guard) for name, st in self.states.items() for t in st.next]

    # Tells whether the specification declares a transition from frm to to.
    def declared(self, frm: str, to: str) -> bool:
        st = self.states.get(frm)
        return st is not None and any(t.target == to for t in st.next)

    # Returns the role keys the machine's states name.
    def agents(self) -> set[str]:
        return {s.agent for s in self.states.values() if s.agent}


# Returns every reason the machine is refused, in plain words; [] when it may run. Field,
# vocabulary and transition-shape problems are reported first; only when there are none are
# reachability, reaching an end, and bound guards on every cycle checked.
def problems(loop_spec: LoopSpec) -> list[str]:
    out: list[str] = []
    names = set(loop_spec.states)
    if loop_spec.start not in names:
        out.append(f"the start state {loop_spec.start!r} is not declared")
    members = _group_problems(loop_spec, out)
    for name, st in loop_spec.states.items():
        for f in _REQUIRED_FIELDS[st.action]:
            if not getattr(st, f):
                out.append(f"state {name!r}: action {st.action} needs `{_FIELD_WORD.get(f, f)}`")
        if st.action == "check" and st.check and st.check not in CHECKS:
            out.append(f"state {name!r}: unknown check {st.check!r}")
        if st.schema_ and st.schema_ not in SCHEMA_NAMES:
            out.append(f"state {name!r}: unknown schema {st.schema_!r}")
        if st.action == "end":
            if st.next:
                out.append(f"state {name!r}: an end state has no transitions")
            continue
        if name in members:
            # Run by its parallel state, which moves on when all are done.
            continue
        if not st.next:
            out.append(f"state {name!r}: no transitions")
            continue
        if not st.next[-1].else_:
            out.append(f"state {name!r}: the last transition must be `else`")
        for t in st.next[:-1]:
            if t.else_:
                out.append(f"state {name!r}: `else` must be the last transition")
        for t in st.next:
            if t.target not in names:
                out.append(f"state {name!r}: transition to unknown state {t.target!r}")
            if t.if_:
                try:
                    for _, g in t.terms():
                        if g not in GUARDS:
                            out.append(f"state {name!r}: unknown guard {g!r}")
                except ValueError as exc:
                    out.append(f"state {name!r}: {exc}")
    for g in loop_spec.success:
        try:
            for _, n in parse_guard(g):
                if n not in GUARDS:
                    out.append(f"success: unknown guard {n!r}")
        except ValueError as exc:
            out.append(f"success: {exc}")
    if out:
        return out
    graph = {n: [t.target for t in st.next] + list(st.group)
             for n, st in loop_spec.states.items()}
    reach = _reachable(graph, loop_spec.start)
    for n in sorted(names - reach):
        out.append(f"state {n!r} is unreachable from {loop_spec.start!r}")
    ends = {n for n, st in loop_spec.states.items() if st.action == "end"}
    rev: dict[str, set[str]] = {n: set() for n in names}
    for a, bs in graph.items():
        for b in bs:
            rev[b].add(a)
    to_end: set[str] = set()
    for e in ends:
        to_end |= _reachable({k: list(v) for k, v in rev.items()}, e)
    for n in sorted(names - to_end - set(members)):
        out.append(f"state {n!r} can never reach an end")
    for comp in _cycles(graph):
        guards = {g for n in comp for t in loop_spec.states[n].next for _, g in t.terms()}
        if not guards & BOUND_GUARDS:
            out.append("the cycle " + " -> ".join(sorted(comp))
                       + " has no bound guard (bounds_left, patience_left, repairs_left or "
                         "design_revisions_left)")
    return out


# Checks the parallel states' groups: each member a declared call, review or build state
# that no transition enters, in one group only, without transitions of its own; a group
# of 2 to HARD_MAX concurrency states with at most one build.
# Returns: {member: its parallel state}; appends the problems to out.
def _group_problems(loop_spec: LoopSpec, out: list[str]) -> dict[str, str]:
    members: dict[str, str] = {}
    targets = {t.target for st in loop_spec.states.values() for t in st.next}
    for name, st in loop_spec.states.items():
        if st.group and st.action != "parallel":
            out.append(f"state {name!r}: only a parallel state has a group")
            continue
        if st.action != "parallel" or not st.group:
            continue
        if not 2 <= len(st.group) <= HARD_MAX["concurrency"]:
            out.append(f"state {name!r}: a parallel group runs 2 to {HARD_MAX['concurrency']} "
                       "states")
        builds = 0
        for m in st.group:
            mst = loop_spec.states.get(m)
            if mst is None:
                out.append(f"state {name!r}: group names unknown state {m!r}")
                continue
            if m == name or m in members:
                out.append(f"state {name!r}: {m!r} is in more than one group")
                continue
            members[m] = name
            if mst.action not in ("call", "review", "build"):
                out.append(f"state {name!r}: {m!r} ({mst.action}) cannot run in a group")
            if mst.next:
                out.append(f"state {m!r}: a state run in a group has no transitions")
            if m in targets or m == loop_spec.start:
                out.append(f"state {m!r}: a state run in a group is entered only through "
                           f"{name!r}")
            builds += mst.action == "build"
        if builds > 1:
            out.append(f"state {name!r}: at most one state of a group changes files")
    return members


# Returns every node of graph reachable from start (start included).
def _reachable(graph: dict[str, list[str]], start: str) -> set[str]:
    seen, todo = set(), [start]
    while todo:
        n = todo.pop()
        if n in seen:
            continue
        seen.add(n)
        todo.extend(graph.get(n, ()))
    return seen


# Returns the strongly connected components that hold a cycle (iterative Tarjan): those
# with more than one node, or one node with an edge to itself.
def _cycles(graph: dict[str, list[str]]) -> list[set[str]]:
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    on: set[str] = set()
    comps: list[set[str]] = []
    counter = 0
    for root in graph:
        if root in index:
            continue
        work = [(root, 0)]
        while work:
            v, i = work.pop()
            if i == 0:
                index[v] = low[v] = counter
                counter += 1
                stack.append(v)
                on.add(v)
            succ = graph.get(v, [])
            if i < len(succ):
                work.append((v, i + 1))
                w = succ[i]
                if w not in index:
                    work.append((w, 0))
                elif w in on:
                    low[v] = min(low[v], index[w])
                continue
            if low[v] == index[v]:
                comp = set()
                while True:
                    w = stack.pop()
                    on.discard(w)
                    comp.add(w)
                    if w == v:
                        break
                if len(comp) > 1 or v in graph.get(v, []):
                    comps.append(comp)
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[v])
    return comps


# Returns a reason for each state whose agent is not one of the blueprint's role keys.
def validate_agents(loop_spec: LoopSpec, keys: set[str] | frozenset[str]) -> list[str]:
    return [f"state {n!r}: agent {s.agent!r} is not one of the blueprint's roles "
            f"({', '.join(sorted(keys)) or 'none'})"
            for n, s in loop_spec.states.items() if s.agent and s.agent not in keys]
