# harness/loop/engine.py
# Purpose: Runs the loop state machine an approved plan's blueprints declare, from records:
#   actions, guards, bounds, pause, journal, resume and outcome.
# Used by: harness.cli (loop runs: run, research_of), harness.ui.server (request_pause);
#   tests under tests/loops and 8 other test directories (tests/support/loop_world.py among them).
#
# Haskap decides every step from records: agents propose (their claims reach the work ledger
# as proposals); Haskap's measurements, checks and the judge verify. Each state runs one
# action (call, fanout, build, measure, check, judge, evaluate, select, report, review,
# parallel, end); a person's agent steps (review, parallel, StepOut) are
# harness.loop.steps. The
# next state is the first declared transition whose guard holds (GUARDS, pure functions of
# the state document); an undeclared transition is a LoopDefect, never retried. Every
# transition writes a new run-state version and one loop_decision record.
# Bounds: each call reserves its whole request bound before it is sent (_reserve); entering
# the loop head past the iteration bound is refused; wall time, used requests and the
# MAX_TRANSITIONS cap are checked before each action (the engine does not check wall time
# during one). Patience, repairs per requirement and design revisions are guards, and spec
# validation requires a bound guard on every cycle. The concurrency bound caps parallel
# fanout and build calls. spec.HARD_MAX caps every bound, raised ones included.
# A pause request (pause.json) is honoured only between actions. A usage limit writes a
# "limit" checkpoint of the state the action started from and propagates. The loop journal
# lets a resumed run take up calls and builds that finished (the action runs again from the
# same inputs, so their operations have the same ids); an operation that started but did not
# finish runs again.
# A loop ends paused or with one of five outcomes (loop_outcome), mapped onto a run status.
# A model printing a completion phrase is not evidence of anything here.

from __future__ import annotations

import asyncio
import contextlib
import copy
import hashlib
import json
import math
import os
import re
import shlex
import shutil
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from harness.loop import (
    blocks,
    carry,
    dep_handoff,
    detectors,
    due,
    handoff,
    journal,
    ledger,
    measure,
    repair,
    science,
    state,
    steps,
)
from harness.loop import spec as loopspec
from harness.loop.calls import (
    AgentRef,
    Agents,
    BuildOutcome,
    BuildRequest,
    CallRequest,
    CallResult,
)
from harness.record import events
from harness.record import rounds as round_numbers

PAUSE_FILE = "pause.json"
REPLICATION_SEED_OFFSET = 1000
ARCHIVE = Path("loop") / "archive.jsonl"
ARTIFACTS = Path("loop") / "artifacts"
BRIEFS = Path("loop") / "briefs"
SCOPE = Path("loop") / "scope.json"
# Where an analysis finds the raw results inside its copy ($HASKAP_RESULTS).
RESULTS_DIR = "loop_results"
# Where a builder in a build state with a schema commits its structured answer.
OUTPUT_DIR = "loop_output"
# How much the weighted rubric score must rise to count as better (0-10 scale).
RUBRIC_MARGIN = 0.5
# What each outcome is called in plain words (loop_outcome detail prefixes).
OUTCOME_WORDS = {"completed": "Completed", "negative_result": "Valid negative result",
                 "target_unmet": "Target not reached", "resources_exhausted": "Out of bounds",
                 "external_blocker": "Blocked"}


# A Haskap defect in a loop run: an undeclared transition, a brief that lost a constraint,
# failed resume or session checks, a carried item that would be dropped, an unreadable or
# missing candidate. Never retried: Engine.run ends the loop external_blocker with the
# detail (re-raised when it happens before any run state exists).
class LoopDefect(RuntimeError):
    pass


# The current UTC time, ISO 8601 to the second.
def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


# The hex sha256 of data (a str is UTF-8 encoded).
def _sha(data: str | bytes) -> str:
    return hashlib.sha256(data.encode() if isinstance(data, str) else data).hexdigest()


# ------------------------------------------------------------------ pause

# Asks a running loop to pause at its next safe point: writes pause.json atomically (temp
# file, then os.replace). The engine reads it only between actions.
# Inputs: by names who asked; it is stored in the file.
# Returns: the path of pause.json.
# Errors: OSError through the file writes.
def request_pause(run_dir: Path, by: str = "owner") -> Path:
    path = Path(run_dir) / PAUSE_FILE
    tmp = path.with_name(f".{PAUSE_FILE}.tmp")
    tmp.write_text(json.dumps({"requested_at": _now(), "by": by}))
    os.replace(tmp, path)
    return path


# Reads the pause request in run_dir.
# Returns: the parsed pause.json, or None when there is none or it cannot be read.
def pause_requested(run_dir: Path) -> dict | None:
    try:
        return json.loads((Path(run_dir) / PAUSE_FILE).read_text())
    except (OSError, ValueError):
        return None


# ------------------------------------------------------------------ phases

# One loop phase of a run as the plan states it (frozen): blueprint, validated machine,
# bounds, roles and plan hash. produces_candidate is true when the machine has a judge state
# (the phase offers a candidate through the gate; the others end with a report). In a
# composed plan it also holds what it is handed, whether its verdict is the run's final one,
# and the task inputs it uses.
@dataclass(frozen=True)
class Phase:
    index: int
    blueprint: str
    name: str
    spec: loopspec.LoopSpec
    bounds: loopspec.Bounds
    roles: dict[str, AgentRef]
    consumes: dict[str, str] = field(default_factory=dict)
    sha256: str = ""
    produces_candidate: bool = False
    # The approved plan requires delegation in this phase (P-delegated).
    delegated: bool = False
    # A composed plan (harness.loop.handoff): what this loop is handed and by
    # whom ({from, artifacts, continue_on}; empty: nothing), whether its
    # verdict is the run's final one (the shared reviews, browser checks and
    # gate run there, on the final candidate, and nowhere else), and the task
    # inputs it uses (None: every one; composed is false and final true for a
    # plan that does not say).
    composed: bool = False
    handoff: dict = field(default_factory=dict)
    final: bool = True
    ticket_inputs: tuple[str, ...] | None = None
    # Agent steps (harness.workflow.composed.step_table or steps.BUILT_IN_STEPS): step id ->
    # its label, agent, mode, inputs, outputs and renderer metadata; {} when there are none.
    steps: dict = field(default_factory=dict)


# Builds the Phase for one raw plan phase: validates its loop machine, applies the phase's
# own bounds (each can only lower the blueprint's; model_escalation is taken as given) and
# reads its roles.
# Returns: the Phase; sha256 is the plan's recorded hash, else the machine's own.
# Errors: LoopSpecError when a state names an undeclared role; pydantic ValidationError for
#   a machine or bounds Haskap will not run; KeyError for a missing required key.
def phase_from(index: int, raw: Mapping) -> Phase:
    sp = loopspec.LoopSpec.model_validate(raw["loop"])
    asked = {k: v for k, v in (raw.get("bounds") or {}).items()
             if k in loopspec.Bounds.model_fields and k != "model_escalation"}
    bounds = sp.bounds.lowered(**asked)
    if (raw.get("bounds") or {}).get("model_escalation") is not None:
        bounds = loopspec.Bounds(**{**bounds.model_dump(),
                                    "model_escalation": bool(raw["bounds"]["model_escalation"])})
    roles = {}
    for r in raw.get("roles") or ():
        roles[r["key"]] = AgentRef(key=r["key"], profile=r.get("profile", r["key"]),
                                   role=r.get("role") or "builder",
                                   builders=int(r.get("builders") or 1),
                                   slots=tuple(r.get("slots") or r.get("under") or ()))
    problems = loopspec.validate_agents(sp, set(roles)) if roles else []
    if problems:
        raise loopspec.LoopSpecError("; ".join(problems))
    # A phase whose verdict is the judge's offers a candidate through the gate;
    # the others end with a report.
    builds = any(s.action == "judge" for s in sp.states.values())
    composed = "final" in raw
    from harness.workflow import blueprints as bp

    current = bp.blueprints().get(str(raw["blueprint"]))
    return Phase(index=index, blueprint=str(raw["blueprint"]),
                 name=current.name if current is not None else str(raw.get("name") or raw["blueprint"]),
                 spec=sp, bounds=bounds, roles=roles, consumes=dict(raw.get("consumes") or {}),
                 sha256=str(raw.get("sha256") or sp.sha256()), produces_candidate=builds,
                 delegated=bool(raw.get("delegated")), composed=composed,
                 handoff=dict(raw.get("handoff") or {}), final=bool(raw.get("final", True)),
                 ticket_inputs=(tuple(raw.get("ticket_inputs") or ()) if composed else None),
                 steps=steps.for_phase(raw))


# Lists the loop phases (raw phases with a loop) of a run's team, else of its definition, in
# plan order, through phase_from and its errors. The index counts loop phases only.
def phases_of(team, definition: Mapping | None) -> list[Phase]:
    return [phase_from(i, p) for i, p in enumerate(p for p in _raw_phases(team, definition)
                                                    if p.get("loop"))]


# Returns the raw plan phases: the team's, else the definition's stack.plan.phases, else its
# parameters.phases ([] when none).
def _raw_phases(team, definition: Mapping | None) -> list[dict]:
    raw = list(getattr(team, "phases", None) or ())
    if not raw and definition:
        plan = ((definition.get("stack") or {}).get("plan") or {})
        raw = list(plan.get("phases") or ())
        if not raw:
            raw = list(((definition.get("parameters") or {}).get("phases")) or ())
    return raw


# Returns a composed plan's research phase (the first raw phase without a loop that hands
# something on), or None. harness.cli runs the research call before the loops when one
# exists.
def research_of(team, definition: Mapping | None) -> dict | None:
    return next((p for p in _raw_phases(team, definition)
                 if not p.get("loop") and p.get("hands")), None)


# Returns a composed plan's whole-run bounds (stack.plan.run_bounds, integer values only);
# {} when there are none.
def run_bounds_of(definition: Mapping | None) -> dict:
    plan = (((definition or {}).get("stack") or {}).get("plan") or {})
    rb = plan.get("run_bounds")
    return {k: int(v) for k, v in rb.items() if isinstance(v, int)} if isinstance(rb, dict) else {}


# ------------------------------------------------------------------ guards

# The state document's facts ({} when missing).
def _f(doc: Mapping) -> Mapping:
    return doc.get("facts") or {}


# The state document's bounds.limits ({} when missing).
def _limits(doc: Mapping) -> Mapping:
    return (doc.get("bounds") or {}).get("limits") or {}


# The state document's bounds.used ({} when missing).
def _used(doc: Mapping) -> Mapping:
    return (doc.get("bounds") or {}).get("used") or {}


# The bounds_left guard: iterations, requests and seconds used are each below their limit (a
# missing limit counts as 1).
def _bounds_left(doc: Mapping) -> bool:
    lim, used = _limits(doc), _used(doc)
    return (used.get("iterations", 0) < lim.get("iterations", 1)
            and used.get("requests", 0) < lim.get("requests", 1)
            and used.get("seconds", 0) < lim.get("wall_seconds", 1))


# The repairs_left guard. False when a repeat was blocked or an evidence gap is recorded;
# else true when every pending item has had fewer repairs than repairs_per_requirement.
# Pending: the unmet required items in focus (all unmet ones without a focus), or every item
# repaired so far when none is unmet.
def _repairs_left(doc: Mapping) -> bool:
    lim = _limits(doc).get("repairs_per_requirement", 0)
    reps = _used(doc).get("repairs") or {}
    focus = _f(doc).get("focus") or []
    pending = ledger.unmet(doc["ledger"], focus or None) or list(reps)
    if _f(doc).get("repeat_blocked") or _f(doc).get("evidence_gap"):
        # No repair can show an item Haskap has no evidence path for.
        return False
    return all(reps.get(r, 0) < lim for r in pending)


# Lists the milestones a builder builds: those naming at least one requirement that is not
# Haskap's own (ledger.haskap_item). A milestone of only process items is never built; those
# items are judged at the final verification.
def _builder_milestones(doc: Mapping) -> list[dict]:
    lg = doc["ledger"]
    return [m for m in doc.get("milestones") or ()
            if any(not ledger.haskap_item(lg, r) for r in m.get("requirement_ids") or ())]


# The milestones_left guard: some builder milestone is not verified.
def _milestones_left(doc: Mapping) -> bool:
    return any(m.get("status") != "verified" for m in _builder_milestones(doc))


# The all_required_verified guard: every required item not carried to a later loop
# (due_later) is verified or waived; a question may instead be reported unresolved.
def _required_done(doc: Mapping) -> bool:
    lg = doc["ledger"]
    for it in lg["items"]:
        if not it.get("required", True) or it.get("due_later"):
            # Carried open to the final loop's verdict (harness.loop.carry).
            continue
        ok = it["status"] in ledger.DONE or (it["kind"] == "question"
                                              and it["status"] == "unresolved_reported")
        if not ok:
            return False
    return True


# The rounds the current state has sent back so far (bounds.used.step_rounds).
def _step_rounds_used(doc: Mapping) -> int:
    cur = (doc.get("workflow") or {}).get("state")
    return int((_used(doc).get("step_rounds") or {}).get(cur, 0))


GUARDS: dict[str, Callable[[Mapping], bool]] = {
    "bounds_left": _bounds_left,
    "patience_left": lambda d: _used(d).get("no_progress", 0) < _limits(d).get("patience", 1),
    "repairs_left": _repairs_left,
    "design_revisions_left": lambda d: _used(d).get("design_revisions", 0)
    < _limits(d).get("design_revisions", 0),
    "all_required_verified": _required_done,
    "verified": lambda d: bool(_f(d).get("verified")),
    "milestones_left": _milestones_left,
    "gaps_remain": lambda d: bool(_f(d).get("gaps")),
    "progress_made": lambda d: bool(_f(d).get("progress")),
    "target_met": lambda d: bool(_f(d).get("target_met")),
    "improved": lambda d: bool(_f(d).get("improved")),
    "candidates_left": lambda d: bool(_f(d).get("candidates_left")),
    "critique_accepted": lambda d: (_f(d).get("critique") or {}).get("verdict") == "accept",
    "supported": lambda d: _f(d).get("supported") is True,
    "replicated": lambda d: _f(d).get("replicated") is True,
    # Computational research (harness.loop.science): every research question
    # answered from runs that executed; the design names an analysis command.
    "answered": lambda d: _f(d).get("answered") is True,
    "analysis_planned": lambda d: bool((_f(d).get("prereg") or {}).get("analysis_argv")),
    "envelope_exceeded": lambda d: bool(_f(d).get("envelope_exceeded")),
    "thresholds_met": lambda d: bool(_f(d).get("thresholds_met")),
    "confirmed": lambda d: bool(_f(d).get("confirmed")),
    "blocker_open": lambda d: any(not b.get("resolved") for b in d.get("blockers") or ()),
    "cause_quota": lambda d: _f(d).get("cause") == "quota",
    "cause_tool_defect": lambda d: _f(d).get("cause") == "tool_defect",
    "cause_environment": lambda d: _f(d).get("cause") == "environment",
    "cause_missing_context": lambda d: _f(d).get("cause") == "missing_context",
    "cause_strategy": lambda d: _f(d).get("cause") == "strategy",
    "cause_model_output": lambda d: _f(d).get("cause") == "model_output",
    "alternate_available": lambda d: bool(_f(d).get("alternate_available")),
    "model_escalation": lambda d: bool(_limits(d).get("model_escalation")),
    # The last build state committed nothing (abstained, failed, or not
    # attempted as a repeat); a disqualified commit is still a candidate. A builder
    # that disputes, with a reason, what sent the current candidate back stands by that
    # candidate (cad_disputed, harness.loop.steps.after): it is not missing.
    "no_candidate": lambda d: _f(d).get("built", 1) == 0 and not (
        _f(d).get("cad_disputed") and (_f(d).get("cad_dispute") or {}).get("commit")
        == ((d.get("artifacts") or {}).get("current") or {}).get("commit")),
    # The last judge failed on something a builder's change can fix.
    "repairable": lambda d: bool(_f(d).get("repairable")),
    # The target was met by a candidate Haskap verified by re-measurement, at
    # any point of the run (reviews may have blocked it since).
    "target_reached": lambda d: bool(_f(d).get("target_reached")),
    # Fix a bug: the recorded reproduction failed on the original
    # version as Haskap ran it (harness.loop.repair).
    "symptom_reproduced": lambda d: bool(_f(d).get("symptom_reproduced")),
    # Agent steps (harness.loop.steps): the last review's combined verdict, the
    # last unit's own word that its work is finished, a step that failed, and
    # the rounds the current state may still send back (State.rounds).
    "review_accepted": lambda d: (_f(d).get("review") or {}).get("verdict") == "accept",
    "review_revise": lambda d: (_f(d).get("review") or {}).get("verdict") == "revise",
    "review_cannot_verify": lambda d: (_f(d).get("review") or {}).get("verdict") == "cannot_verify",
    "step_done": lambda d: _f(d).get("step_done") is True,
    "step_failed": lambda d: bool(_f(d).get("step_failed")),
    "step_output_missing": lambda d: bool(_f(d).get("step_output_missing")),
    "cad_check_passed": lambda d: bool((_f(d).get("cad_check") or {}).get("passed"))
    and (_f(d).get("cad_check") or {}).get("commit")
    == ((d.get("artifacts") or {}).get("current") or {}).get("commit"),
    # The last unit's builder disputed the CAD check of the current candidate (steps.after).
    "cad_disputed": lambda d: bool(_f(d).get("cad_disputed"))
    and (_f(d).get("cad_dispute") or {}).get("commit")
    == ((d.get("artifacts") or {}).get("current") or {}).get("commit"),
    # Test security (steps proofs re-run, harness.specialists.proofs): the last re-run
    # reproduced at least one finding on a fresh started copy; the last re-run cleared the
    # current candidate (no proof still exploited it). cleared is bound to the candidate's
    # commit, so a fix must be re-checked.
    "proofs_reproduced": lambda d: bool((_f(d).get("proofs") or {}).get("reproduced")),
    "proofs_cleared": lambda d: (_f(d).get("proofs") or {}).get("cleared") is True
    and (_f(d).get("proofs") or {}).get("commit")
    == ((d.get("artifacts") or {}).get("current") or {}).get("commit"),
    "step_rounds_left": lambda d: _step_rounds_used(d) < int(
        (_limits(d).get("step_rounds") or {}).get((d.get("workflow") or {}).get("state"), 0)),
}
assert set(GUARDS) == set(loopspec.GUARDS), set(GUARDS) ^ set(loopspec.GUARDS)


# How a decision's reason says the agent steps' guards ((negated, name) -> words).
_STEP_GUARD_SAID = {
    (False, "step_done"): "the step said its work is finished",
    (True, "step_done"): "the step said its work is not finished",
    (False, "step_rounds_left"): "rounds left", (True, "step_rounds_left"): "no rounds left",
    (False, "review_accepted"): "the review accepted the work",
    (False, "review_revise"): "the review asked for changes",
    (False, "review_cannot_verify"): "the review could not verify the work",
    (False, "step_failed"): "a step failed", (False, "cad_check_passed"): "the CAD check passed",
    (False, "step_output_missing"): "a step did not make an output it must make",
    (True, "cad_check_passed"): "the CAD check did not pass",
    (False, "cad_disputed"): "the builder disputes, with a reason, what sent its work back",
}


# Tells whether a guard expression holds on the state document: every term of it
# (loopspec.parse_guard, each possibly negated) must hold.
# Errors: KeyError for a guard name GUARDS lacks; ValueError through loopspec.parse_guard.
def holds(expr: str, doc: Mapping) -> bool:
    return all(GUARDS[name](doc) != neg for neg, name in loopspec.parse_guard(expr))


# ------------------------------------------------------------------ outcome mapping

# A composed plan's earlier loop that completed: its artifact goes on to the
# next loop (harness.loop.handoff); the run's status is the last loop's.
HANDED_ON = "handed_on"
STATUS_OF_KIND = {"negative_result": "report_ready", "target_unmet": "target_unmet",
                  "external_blocker": "blocked_external"}


# Maps a loop outcome to (run status, escalation reason). completed: report_ready without a
# candidate; escalated_gate when the gate failed; ready_for_pr when the gate passed and a
# person approved; else awaiting_approval. resources_exhausted: escalated_deadline,
# escalated_request_bound, or escalated_round_cap for any other bound. Other kinds:
# STATUS_OF_KIND, with no reason.
# Errors: KeyError for an unknown kind.
def status_of(kind: str, *, produces_candidate: bool, gate_passed: bool | None,
              human_approved: bool, bound: str = "", viewable: bool = False) -> tuple[str, str]:
    if kind == "completed":
        if not produces_candidate:
            return "awaiting_review" if viewable else "report_ready", ""
        if gate_passed is False:
            # A candidate loop's completion stands on the gate.
            return "escalated_gate", "gate"
        if gate_passed and human_approved:
            return "ready_for_pr", ""
        # Every required item verified; a person still reads and approves it
        # (and, without reviewers in the team, nothing else stands in for them).
        return "awaiting_approval", ""
    if kind == "resources_exhausted":
        if bound == "deadline":
            return "escalated_deadline", "deadline"
        if bound == "requests":
            return "escalated_request_bound", "request_bound"
        return "escalated_round_cap", "round_cap"
    if kind == "negative_result" and viewable and not produces_candidate:
        return "awaiting_review", ""
    return STATUS_OF_KIND[kind], ""


# How a loop phase ended: outcome kind ("" for a pause), the run status it maps to, the
# detail words, the iterations used, the best artifact, the escalation reason, and whether
# it paused.
@dataclass
class LoopEnd:
    kind: str
    status: str
    detail: str
    iterations: int
    best: dict = field(default_factory=dict)
    reason: str = ""
    paused: bool = False


# ------------------------------------------------------------------ the engine

# Runs one loop phase of a run: opens or resumes its run state, then executes the machine
# state by state until an end state, a bound, a pause or a defect.
# State: doc is the current run-state document (version and sha name the last version
#   written; _write puts every change on disk); journal holds finished operations for
#   take-up; builds maps candidate ids to build outcomes; manifest is the frozen protected
#   inputs; _inflight holds the request reservations of operations in flight.
# Lifecycle: construct, then await run() once; it returns a LoopEnd.
# Invariant: requests used are read back from the run's request ledger, never counted by the
#   engine itself.
class Engine:
    # Stores one loop phase's inputs; writes nothing.
    # Inputs: ticket is the task; in a composed plan self.ticket drops the rubric and the
    #   evaluator unless the phase lists them, while self.task keeps the whole task. handoff
    #   is what the phase before handed this one; lineage_dirs and origin_dir are the runs a
    #   resume continues; raised_bounds are the person's raised bounds; judge_fn and sources
    #   replace the judge and the shown sources (tests use them); run_limits are a composed
    #   plan's whole-run bounds; final_loop names the plan's final loop.
    def __init__(self, *, ticket, run_dir: Path, audit, phase: Phase, agents: Agents,
                 repo: Path, run_id: str, root_run_id: str = "", deadline=None,
                 config=None, stages=None, specialists=None, human_approved: bool = False,
                 lineage_dirs: Sequence[Path] = (), origin_dir: Path | None = None,
                 raised_bounds: Mapping[str, int] | None = None,
                 judge_fn=None, sources: Mapping[str, str] | None = None, budget=None,
                 handoff: Mapping | None = None, run_limits: Mapping[str, int] | None = None,
                 final_loop: Mapping | None = None):
        self.run_dir, self.audit, self.phase = Path(run_dir), audit, phase
        # A composed plan's final loop (``{index, blueprint, name}``), whose
        # verdict shows what an earlier loop carries open (harness.loop.carry).
        self.final_loop = dict(final_loop or {})
        # The task as checked, and as this loop uses it: in a composed plan a
        # loop scores or measures with its own task inputs only (the rubric is
        # Refine against a rubric's, the evaluator Improve a measured result's); every
        # protected input stays protected for every loop (``_protected_paths``).
        self.task = ticket
        self.ticket = ticket if phase.ticket_inputs is None else ticket.model_copy(update={
            **({} if "rubric" in phase.ticket_inputs else {"rubric": ""}),
            **({} if "evaluator" in phase.ticket_inputs else {"evaluator": None})})
        # What the phase before handed this one (harness.loop.handoff.payload):
        # its artifact, the requirements, constraints and evidence carried.
        self.handed = dict(handoff or {})
        self.run_limits = dict(run_limits or {})
        self.budget = budget
        self.spec, self.agents, self.repo = phase.spec, agents, Path(repo)
        self.run_id, self.root_run_id = run_id, root_run_id or run_id
        self.deadline, self.config, self.stages = deadline, config, stages
        self.specialists, self.human_approved = specialists, human_approved
        self.lineage_dirs = list(lineage_dirs)
        self.origin_dir = origin_dir
        self.raised = dict(raised_bounds or {})
        self.journal = journal.Journal(self.run_dir, lineage_dirs=self.lineage_dirs)
        self._judge = judge_fn
        self._sources = dict(sources or {})
        self.doc: dict[str, Any] = {}
        self.version = 0
        self.sha = ""
        self.builds: dict[str, BuildOutcome] = {}
        self.manifest = measure.Manifest()
        self._started_at = datetime.now(UTC)
        self._seconds_before = 0
        # The loop's own operations in flight: op id -> the request bound
        # reserved for it (``_reserve``). The count itself is the run's
        # request ledger's (``_ledger_requests``), never the loop's own.
        self._inflight: dict[str, int] = {}
        self._before: int | None = None

    # ------------------------------------------------------------ records

    # The task's id.
    @property
    def tid(self) -> str:
        return self.ticket.id

    # The state document's facts section, created when missing.
    @property
    def facts(self) -> dict:
        return self.doc.setdefault("facts", {})

    # The loop's current iteration (0 before the first).
    @property
    def iteration(self) -> int:
        return int(self.doc["workflow"].get("iteration", 0))

    # Records one event on the run's audit.
    def _record(self, event) -> None:
        self.audit.record(event)

    # Writes the state document as the next run-state version and makes it current. When a
    # newer version was written during an agent call (a chain's handoff checkpoint, not an
    # origin copy), this one continues it. Marks the iteration as sent once a request was
    # counted since the iteration began.
    # Inputs: reason is stored on the version; checkpoint, when given, also records a
    #   state_checkpoint with that reason, agent and conversation id.
    # Returns: the version number written.
    # Errors: StateError through state.write (not turned into a LoopDefect).
    # Side effects: refreshes used requests and seconds (_tick); writes a state version.
    def _write(self, reason: str, *, checkpoint: str = "", agent: str = "",
               conversation_id: str = "") -> int:
        self._tick()
        if self.doc and self.facts.get(round_numbers.ITERATION_SENT) is False \
                and round_numbers.sent_since(getattr(self, "_round_mark", 0)):
            self.facts[round_numbers.ITERATION_SENT] = True
        new = copy.deepcopy(self.doc)
        new.pop("written_at", None)
        new.pop("reason", None)
        idx = state.versions(self.run_dir)
        if idx and int(idx[-1]["version"]) > self.version and idx[-1].get("reason") != "origin":
            # A checkpoint written during an agent call (a chain's handoff,
            # harness.context.continuity) is the latest version: this one
            # continues it.
            self.version, self.sha = int(idx[-1]["version"]), idx[-1]["sha256"]
        if self.version:
            new["version"] = self.version + 1
            new["previous_sha256"] = self.sha
        v, sha, path = state.write(self.run_dir, new, reason)
        self.version, self.sha = v, sha
        new["reason"] = reason
        self.doc = new
        if checkpoint:
            self._record(events.StateCheckpoint(
                ticket_id=self.tid, version=v, sha256=sha,
                path=str(path.relative_to(self.run_dir)), reason=checkpoint, agent=agent,
                conversation_id=conversation_id))
        return v

    # Brings bounds.used up to date: requests from the run's request ledger, seconds as this
    # process's elapsed time plus what a resumed state had used. An expired deadline counts
    # as the whole wall-time bound used. Does nothing before the state exists.
    def _tick(self) -> None:
        if not self.doc:
            return
        self._ledger_requests()
        used = self.doc["bounds"]["used"]
        elapsed = int((datetime.now(UTC) - self._started_at).total_seconds())
        used["seconds"] = self._seconds_before + elapsed
        if self.deadline is not None and getattr(self.deadline, "expired", None) and self.deadline.expired():
            used["seconds"] = max(used["seconds"], self.doc["bounds"]["limits"]["wall_seconds"])

    # A record reference: rec:<path>, with #<selector> when given.
    def _ref(self, rel: str, selector: str = "") -> str:
        return f"rec:{rel}" + (f"#{selector}" if selector else "")

    # Writes data as JSON to loop/artifacts/<name>, overwriting it.
    # Returns: the run-relative path.
    def _artifact(self, name: str, data: Any) -> str:
        p = self.run_dir / ARTIFACTS / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(data, indent=1, sort_keys=True, default=str))
        return str(ARTIFACTS / name)

    # Appends one row to loop/archive.jsonl and fsyncs it.
    def _archive(self, row: Mapping) -> None:
        p = self.run_dir / ARCHIVE
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a") as fh:
            fh.write(json.dumps(dict(row), sort_keys=True, default=str) + "\n")
            fh.flush()
            os.fsync(fh.fileno())

    # Notes one piece of progress in this iteration's facts and in the running progress
    # count.
    def _progress(self, what: str) -> None:
        self.facts.setdefault("progress", []).append(what)
        self.facts["progress_count"] = int(self.facts.get("progress_count") or 0) + 1

    # Opens a ledger finding (tied to candidate_id when given) and records ledger_finding.
    # Returns: the finding id.
    def _finding(self, f: detectors.Finding, *, agent: str = "", candidate_id: str = "") -> str:
        fid = ledger.add_finding(self.doc["ledger"], detector=f.detector,
                                 requirement_ids=f.requirement_ids, detail=f.detail,
                                 refs=f.refs, blocking=f.blocking, iteration=self.iteration,
                                 version=self.version + 1)
        if candidate_id:
            # A finding about one candidate's change: the next candidate is
            # checked afresh, and this one no longer stands for it.
            self.doc["ledger"]["findings"][-1]["candidate_id"] = candidate_id
        self._record(events.LedgerFinding(
            ticket_id=self.tid, finding_id=fid, detector=f.detector,
            requirement_ids=list(f.requirement_ids), detail=f.detail[:1000], refs=list(f.refs),
            blocking=f.blocking, agent=self._label(agent) if agent else "", iteration=self.iteration))
        return fid

    # Records a ledger status change (verified, failed or reopened) as ledger_verified.
    def _ledger_event(self, rid: str, status: str, by: str, evidence: Sequence[str] = (),
                      commit: str = "") -> None:
        self._record(events.LedgerVerified(
            ticket_id=self.tid, requirement_id=rid, status=status, by=by,
            evidence=list(evidence)[:12], commit=commit, iteration=self.iteration,
            state_version=self.version + 1))

    # Verifies rid in the ledger with check evidence refs, then closes its findings and next
    # actions. A status change is recorded; the first verification counts as progress.
    # Errors: LedgerError through ledger.verify when by may not verify.
    def _verify(self, rid: str, by: str, refs: Sequence[str], commit: str = "") -> None:
        if ledger.verify(self.doc["ledger"], rid, by=by, evidence=[{"kind": "check", "ref": r}
                                                                    for r in refs],
                         version=self.version + 1, at=_now(), commit=commit):
            self._ledger_event(rid, "verified", by, refs, commit)
            it = ledger.get(self.doc["ledger"], rid)
            if not it.get("verified_once"):
                it["verified_once"] = True
                self._progress(f"{rid} verified")
        ledger.close_findings(self.doc["ledger"], [rid])
        ledger.close_actions(self.doc["ledger"], [rid])

    # Fails rid in the ledger with check evidence refs. A change is recorded; it counts as
    # progress only when its failure key (key, else the sorted refs) differs from the last.
    # Errors: LedgerError through ledger.fail when by may not fail an item.
    def _fail(self, rid: str, by: str, refs: Sequence[str], commit: str = "", key: str = "") -> None:
        if ledger.fail(self.doc["ledger"], rid, by=by, evidence=[{"kind": "check", "ref": r}
                                                                  for r in refs],
                       version=self.version + 1, commit=commit):
            self._ledger_event(rid, "failed", by, refs, commit)
            it = ledger.get(self.doc["ledger"], rid)
            # The same failure again is not new information.
            fk = key or "|".join(sorted(refs))
            if it.get("failure_key") != fk:
                it["failure_key"] = fk
                self._progress(f"{rid} failed with a new failure")

    # ------------------------------------------------------------ opening

    # Builds this phase's ledger items and constraints.
    # Returns: (items, constraints). Items: the task's criteria (required only when the
    #   phase judges a candidate), the blueprint's process requirements, the kept evaluator
    #   when one was handed on, and P-final-checks in the final candidate loop of a team
    #   with reviewers. Constraints: the task's, numbered C1, C2 and so on.
    def _scope_items(self) -> tuple[list[dict], list[dict]]:
        from harness.decide import completeness

        criteria, _ = completeness.criteria_of(self.ticket)
        # A phase that ends in a report has no candidate for Haskap's tests to
        # verify a criterion on: its criteria are listed for the person who
        # reads the report, and its own items (questions, claims, process,
        # report) are what must be verified.
        judged = self.phase.produces_candidate
        # A criterion the task states only a person can judge (review_only) is the person's on
        # Approve: listed, never required of the loop (it could never be verified here).
        from harness.decide import criteria_plan

        person = {cid for cid, e in criteria_plan.resolve(self.ticket).items()
                  if e.get("kind") == "review_only"}
        items = [ledger.item(c.id, c.text, "criterion",
                             source=("ticket (judged by you on Approve)" if c.id in person else
                                     "ticket" if judged else "ticket (read with the report)"),
                             required=judged and c.id not in person) for c in criteria]
        procs = list(process_for(self.phase.blueprint, delegated=self.phase.delegated))
        if judged and (self.handed.get("keeps") or {}).get("evaluator"):
            # Kept from Improve a measured result (harness.loop.handoff.KEEPS).
            procs.append(KEPT_EVALUATOR)
        if judged and self._reviewed() and self.phase.final:
            procs.append(("P-final-checks", ("Haskap's final checks pass on the candidate offered "
                                             "(reviews, tests, protected inputs; only your approval "
                                             "may be left)"), "final_checks"))
        for pid, text, pred in procs:
            items.append(ledger.item(pid, text, "process", source="blueprint", predicate=pred))
        cons = [{"id": f"C{i}", "text": t, "source": "ticket", "check": "mechanical",
                 "since_version": 1} for i, t in enumerate(self.ticket.constraints or (), 1)]
        return items, cons

    # Lists the task's protected inputs without duplicates: protected files, evaluator files
    # and tests, the rubric. Always the whole task's, never the narrowed ticket's.
    def _protected_paths(self) -> list[str]:
        out = list(self.task.protected_files or ())
        ev = self.task.evaluator
        if ev is not None:
            out += [*ev.files, *ev.tests]
        if self.task.rubric:
            out.append(self.task.rubric)
        seen: list[str] = []
        for p in out:
            if p and p not in seen:
                seen.append(p)
        return seen

    # The repository's HEAD commit, or "" when git cannot read it.
    def _base_commit(self) -> str:
        from harness.runtime import host_git

        proc = host_git.run(self.repo, "rev-parse", "HEAD")
        return proc.stdout.strip() if proc.returncode == 0 else ""

    # Opens the phase's run state. This run's own latest state for this phase is loaded as
    # is; else the origin's state for this phase is adopted (_adopt, a resume); else a new
    # state starts: the scope is written to loop/scope.json, the protected inputs are frozen
    # from the run's base tree, limits are set (wall time capped by the deadline; requests
    # and iterations by what a composed plan's whole-run bounds leave), handed dependency
    # findings are opened, the start state is entered and the "start" version written. A
    # later loop of a composed plan starts from the handed candidate's commit.
    # Errors: LoopDefect when the protected inputs cannot be frozen, a carried item would be
    #   dropped, or a resume fails its checks; StateError through state writes.
    # Side effects: scope file, protected copies, state versions; records loop_started (and
    #   the records of _adopt on a resume).
    def _open(self) -> None:
        mine = state.latest(self.run_dir)
        if mine is not None and mine.get("workflow", {}).get("phase_index") == self.phase.index:
            self._load(mine)
            return
        if self.origin_dir is not None:
            origin = None
            with contextlib.suppress(state.StateError):
                origin = state.latest(self.origin_dir)
            if origin is not None and origin.get("workflow", {}).get("phase_index") == self.phase.index:
                self._adopt(origin)
                # A resume with the person's answer to a step's question goes back to that step.
                steps.take_answer(self)
                return
        if mine is not None:
            # An earlier phase of this run: the new phase's state continues its chain.
            self.version = int(mine["version"])
            self.sha = state.versions(self.run_dir)[-1]["sha256"]
        base = self._base_commit()
        items, cons = self._scope_items()
        # A composed plan's later loop starts from what it was handed: the
        # upstream candidate's commit is its base (protected inputs are still
        # frozen from the run's base, which no loop may change), and the
        # requirements the upstream verified come with the evidence about
        # that candidate, as evidence about it only (``_carry``).
        handed = self.handed.get("candidate") or {}
        start = str(handed.get("commit") or "") or base
        cons = self._carried_constraints(cons)
        lg = ledger.seed(items, cons)
        self._carry(lg)
        loop_items_sha = lg["accepted_sha256"]
        paths = self._protected_paths()
        try:
            self.manifest = measure.freeze(self.run_dir, self._tree_at(base), paths)
        except measure.MeasureError as exc:
            raise LoopDefect(str(exc)) from exc
        # Keys read by harness.context.continuity: sha256 (the accepted scope),
        # requirements, constraints and the protected copies by path.
        scope = {"ticket_id": self.tid, "sha256": loop_items_sha,
                 "requirements": items, "constraints": cons,
                 "protected": [{"path": p_, "sha256": h} for p_, h in sorted(self.manifest.files.items())],
                 "manifest": self.manifest.record(), "accepted_sha256": loop_items_sha,
                 "spec_sha256": self.phase.spec.sha256(), "blueprint": self.phase.blueprint,
                 "bounds": self.phase.bounds.model_dump()}
        p = self.run_dir / SCOPE
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(scope, indent=1, sort_keys=True))
        scope_sha = _sha(p.read_bytes())
        limits = {**self.phase.bounds.model_dump()}
        rounds = {n: s.rounds for n, s in self.spec.states.items() if s.rounds}
        if rounds:
            # What each state may send back (step_rounds_left).
            limits["step_rounds"] = rounds
        if self.deadline is not None and getattr(self.deadline, "seconds_left", None):
            with contextlib.suppress(Exception):
                limits["wall_seconds"] = min(limits["wall_seconds"], int(self.deadline.seconds_left()))
        before = dict(self.handed.get("used_before") or {})
        for k in ("requests", "iterations"):
            if k in self.run_limits:
                # The whole run's bound: a later loop gets at most what is left.
                limits[k] = max(0, min(limits[k], self.run_limits[k] - int(before.get(k) or 0)))
        self.doc = state.initial(
            run_id=self.run_id, root_run_id=self.root_run_id,
            goal={"ticket_id": self.tid, "title": self.ticket.problem.strip().splitlines()[0][:160],
                  "ticket_sha256": _sha(self.task.model_dump_json()),
                  "summary": self.ticket.problem.strip()[:600]},
            scope={"accepted_sha256": loop_items_sha, "requirements": [i["id"] for i in items],
                   "approved_plan_sha256": self.phase.sha256, "scope_sha256": scope_sha},
            constraints=cons,
            protected={"manifest_sha256": self.manifest.sha256, "paths": self.manifest.paths,
                       "files": dict(self.manifest.files)},
            permissions={"network": "research tools only" if any(
                s.action == "fanout" for s in self.spec.states.values()) else "none",
                "spending": {"api_limit_usd": None}, "delegation": True},
            workflow={"phase": self.phase.blueprint, "blueprint": self.phase.blueprint,
                      "phase_index": self.phase.index, "spec_sha256": self.phase.spec.sha256(),
                      "state": self.spec.start, "iteration": 0, "milestone": "",
                      "transitions": 0, "visits": {}},
            ledger=lg,
            bounds={"limits": limits, "used": {"iterations": 0, "requests": 0, "seconds": 0,
                                                "repairs": {}, "no_progress": 0,
                                                "design_revisions": 0}},
            artifacts={"base": ({"commit": start, "candidate_id": handed.get("candidate_id", ""),
                                 "handed_from": (self.handed.get("from") or {}).get("blueprint", ""),
                                 "run_base": base} if handed else {"commit": base}),
                       "current": {}, "best": {},
                       "environment": measure.environment(start)})
        self.doc["facts"] = {"progress": []}
        self.doc["measurements"] = []
        if self.handed:
            self.doc["handoff"] = copy.deepcopy(self.handed)
            # Builds of this loop are numbered on from the upstream's, so no two
            # candidates of the run share a round, a branch or a working copy.
            self.doc["facts"]["build_serial"] = int(self.handed.get("build_serial") or 0)
        if self.run_limits:
            self.doc["bounds"]["run"] = {"limits": dict(self.run_limits), "used_before": before}
        # The handed candidate's dependencies, rebuilt from its tree: a hidden
        # or missing one blocks it until a version declares it; drift is said
        # (harness.loop.dep_handoff).
        deps = self.handed.get("dependencies") or {}
        for det, said, blocking in dep_handoff.findings(deps):
            self._finding(detectors.Finding(det, (), said, blocking=blocking),
                          candidate_id=str(deps.get("candidate_id") or ""))
        self._enter(self.spec.start, first=True)
        v = self._write("start", checkpoint="start")
        self._record(events.LoopStarted(
            ticket_id=self.tid, blueprint=self.phase.blueprint, phase_index=self.phase.index,
            spec_sha256=self.phase.spec.sha256(), bounds=limits, success=list(self.spec.success),
            scope_sha256=scope_sha, state_version=v))
        self._dropped()

    # Returns the task's constraints plus any the upstream loop recorded beyond them (by
    # id): a later loop is held to every one.
    def _carried_constraints(self, cons: list[dict]) -> list[dict]:
        have = {c["id"] for c in cons}
        return cons + [dict(c) for c in self.handed.get("constraints") or ()
                       if isinstance(c, dict) and c.get("id") and c["id"] not in have]

    # Marks each ledger item the upstream loop recorded with where it stood there (status,
    # candidate, evidence, due). The item stays open here: a check or review applies to the
    # candidate it examined, so every version this loop judges is verified afresh.
    def _carry(self, lg: dict) -> None:
        up = {r["id"]: r for r in self.handed.get("requirements") or () if isinstance(r, dict)}
        frm = (self.handed.get("from") or {}).get("blueprint", "")
        cand = (self.handed.get("candidate") or {}).get("candidate_id", "")
        for it in lg["items"]:
            r = up.get(it["id"])
            if r is None:
                continue
            it["carried"] = {"from": frm, "candidate_id": cand, "status": r.get("status", ""),
                             "verified_on": r.get("verified_on", ""), "by": r.get("by", ""),
                             "evidence": list(r.get("evidence") or ()),
                             **({"due": dict(r["due"])} if r.get("due") else {})}

    # Checks, before any work, that every item carried open to a later verdict (due) is a
    # required item of this loop, so none is silently dropped.
    # Errors: LoopDefect naming the items that would be dropped.
    def _dropped(self) -> None:
        held = {i["id"] for i in self.doc["ledger"]["items"] if i.get("required", True)}
        gone = [r["id"] for r in self.handed.get("requirements") or ()
                if isinstance(r, dict) and r.get("due") and r["id"] not in held]
        if gone:
            one = len(gone) == 1
            raise LoopDefect(
                f"{', '.join(gone)} {'was' if one else 'were'} carried open from "
                f"{(self.handed.get('from') or {}).get('name') or 'an earlier loop'}, due at a "
                f"later verdict, but {self.phase.name} does not hold {'it' if one else 'them'} "
                f"as a requirement: {'it' if one else 'they'} would be dropped")

    # Takes up a version of this run's own state document: the document, its version and
    # sha, the protected manifest, the seconds already used, and the handoff it recorded.
    def _load(self, doc: dict) -> None:
        if doc.get("handoff"):
            self.handed = copy.deepcopy(doc["handoff"])
        self.doc = copy.deepcopy(doc)
        self.doc.pop("written_at", None)
        self.version = int(doc["version"])
        self.sha = state.versions(self.run_dir)[-1]["sha256"]
        self.manifest = measure.Manifest(dict(doc["protected"].get("files") or {}))
        self._seconds_before = int(doc["bounds"]["used"].get("seconds", 0))

    # Records one resume_take_up for each call with an answer and each build with a commit
    # that the origin's loop journal shows finished, saying it is not made again and costs
    # no request. It reads the journal only: it does not check that this run takes each one
    # up (_call asks again for an answer recorded on another commit).
    # Side effects: audit records; nothing when the origin has no readable journal.
    def _record_take_ups(self) -> None:
        from harness.loop.calls import _STAGE
        from harness.models import Role
        from harness.record.jsonl import read_tolerant

        # The tolerant reader, as the Journal itself reads: a corrupt line earlier in the
        # file is skipped, not raised, so every finished record after it still produces its
        # resume_take_up (the strict reader would have swallowed the lot and recorded none,
        # although the Journal had taken the work up).
        rows = [r for r in read_tolerant(Path(self.origin_dir) / journal.FILE).records
                if r.get("op_id")]
        started = {r["op_id"]: r for r in rows if r.get("event") == "started"}
        origin_id = Path(self.origin_dir).name
        for r in rows:
            if r.get("event") != "finished" or r.get("op_id") not in started:
                continue
            st, res = started[r["op_id"]], r.get("result") or {}
            if st.get("kind") not in ("call", "build_commit") or not isinstance(res, dict):
                continue
            if st.get("kind") == "call" and not res.get("output"):
                continue                                   # answered nothing: not taken up
            if st.get("kind") == "build_commit" and not res.get("commit"):
                continue
            # The role and workflow the journal recorded at the call; an
            # earlier loop's agent (a composed plan resumed past its hand-off)
            # is not one of this loop's. Journals from before they were
            # recorded: this loop's agent of that name, else the agent's name.
            agent = str(st.get("agent") or "")
            ref = self.phase.roles.get(agent) if st.get("blueprint") in (None, self.phase.blueprint) else None
            role = str(st.get("role") or (ref.role if ref is not None else "")
                       or ("builder" if st.get("kind") == "build_commit" else agent))
            try:
                role_v = Role(role)
            except ValueError:
                role_v = None
            what = ("its build" if st.get("kind") == "build_commit" else "its answer")
            label = str(st.get("label") or (self._label(agent) if ref is not None else agent))
            of = ""
            if st.get("blueprint") and st["blueprint"] != self.phase.blueprint:
                from harness.workflow import blueprints as bp

                of = " of " + (bp.blueprints()[st["blueprint"]].name
                               if st["blueprint"] in bp.blueprints() else st["blueprint"])
            self._record(events.ResumeTakeUp(
                kind="answer", origin_run_id=origin_id, ticket_id=self.tid,
                stage=_STAGE.get(role, "compare"), agent_role=role_v,
                candidate_id=res.get("candidate_id") or None,
                builder_id=(label if role == "builder" else None),
                conversation_id=str(res.get("conversation_id") or ""),
                detail=(f"Taken up from {origin_id}: the '{st.get('state')}' step's {role or 'agent'} call{of} "
                        f"finished there ({what} is in its loop journal entry {r['op_id']}); the "
                        "loop continues from its saved state, so it is not made again and no "
                        "request is spent."),
                earlier=[f"loop journal {r['op_id']}"]))

    # Resumes from the origin run. continuity.restore adopts the origin's latest state as
    # this run's next version, checks it (goal, scope, constraints, pending work, kept
    # artifacts, environment, protected inputs, bounds) and records context_restored;
    # without that module state.adopt and _continuity do this with fewer checks. Then the
    # protected copies are copied over by sha256, a "resume" state_checkpoint and the
    # take-ups are recorded, and raised bounds are applied: the outcome
    # is cleared and a loop that ended goes back to its loop head (that entry counts an
    # iteration).
    # Errors: LoopDefect when the restored state fails its checks (this run's latest state,
    #   if any, is loaded first); pydantic ValidationError when raised bounds pass
    #   spec.HARD_MAX.
    # Side effects: state versions, protected copies, audit records (loop_decision for
    #   raised bounds).
    def _adopt(self, origin: dict) -> None:
        sha = state.versions(self.origin_dir)[-1]["sha256"]
        prev = copy.deepcopy(origin)
        restored = None
        try:
            from harness.context import continuity as cc
        except ImportError:
            cc = None
        if cc is not None:
            # Adopts the origin's latest version, checks it (goal, scope,
            # constraints, pending work, kept artifacts, environment, protected
            # inputs, bounds) and records context_restored.
            restored, checks = cc.restore(self.run_dir, self.origin_dir, self.audit,
                                          ticket_id=self.tid, run_id=self.run_id,
                                          dirs=[self.run_dir, *self.lineage_dirs],
                                          scope=self._scope_doc())
            if restored is None:
                if state.latest(self.run_dir) is not None:
                    self._load(state.latest(self.run_dir))
                raise LoopDefect(cc.refusal(checks))
        else:
            state.adopt(self.run_dir, origin, run_id=self.run_id, origin_sha256=sha)
        doc = state.latest(self.run_dir)
        v, new_sha = int(doc["version"]), state.versions(self.run_dir)[-1]["sha256"]
        self._load(doc)
        # The protected copies live in the origin's run dir: carried over here
        # (by sha256) so this run's measurements overlay the same bytes.
        src = Path(self.origin_dir) / measure.PROTECTED_DIR
        dst = self.run_dir / measure.PROTECTED_DIR
        dst.mkdir(parents=True, exist_ok=True)
        for sha_ in self.manifest.files.values():
            if (src / sha_).exists() and not (dst / sha_).exists():
                import shutil

                shutil.copyfile(src / sha_, dst / sha_)
        if cc is None:
            checks = self._continuity(prev, self.doc)
            ok = all(c["ok"] for c in checks)
            self._record(events.ContextRestored(ticket_id=self.tid,
                                                origin_run_id=str(origin.get("run_id", "")),
                                                state_version=v, validated=ok, checks=checks))
            if not ok:
                bad = next(c for c in checks if not c["ok"])
                raise LoopDefect("Haskap could not confirm what the run had established: "
                                 f"{bad['name']} ({bad.get('detail', '')})")
        self._record(events.StateCheckpoint(ticket_id=self.tid, version=v, sha256=new_sha,
                                            path=f"state/v{v:06d}.json", reason="resume"))
        self._record_take_ups()
        if self.raised:
            lim = self.doc["bounds"]["limits"]
            raised = loopspec.Bounds(**{k: v for k, v in lim.items()
                                        if k in loopspec.Bounds.model_fields}).raised(**self.raised)
            lim.update(raised.model_dump())
            wf = self.doc["workflow"]
            wf.pop("outcome", None)
            head = next((n for n, st_ in self.spec.states.items() if st_.iteration), None)
            if self.spec.states[wf["state"]].action == "end" and head:
                # It ended on a bound or a convergence rule: it goes on with the
                # next iteration, under the raised bounds.
                wf["state"] = head
                self._enter(head)
            self._write("bounds raised by the owner")
            self._record(events.LoopDecision(
                ticket_id=self.tid, blueprint=self.phase.blueprint, iteration=self.iteration,
                from_state=self.doc["workflow"]["state"], to_state=self.doc["workflow"]["state"],
                guard="owner", reason="bounds raised", by="owner",
                bounds_left=self._bounds_left(), state_version=self.version))

    # Checks that a resumed state continues its origin, for when harness.context.continuity
    # cannot be imported: continuity.validate if it imports, else goal (task hash), scope,
    # constraints, protected manifest, and that the current and best commits exist.
    # Returns: a list of {name, ok, detail} checks.
    def _continuity(self, prev: Mapping, cur: Mapping) -> list[dict]:
        try:
            from harness.context import continuity

            fn = getattr(continuity, "validate", None)
        except ImportError:
            fn = None
        if fn is not None:
            try:
                return [dict(c) for c in fn(prev, cur, None)]
            except TypeError:
                pass
        out = [
            {"name": "goal", "ok": prev.get("goal", {}).get("ticket_sha256")
             == cur.get("goal", {}).get("ticket_sha256")
             == _sha(self.task.model_dump_json()), "detail": ""},
            {"name": "scope", "ok": prev["scope"]["accepted_sha256"] == cur["scope"]["accepted_sha256"]
             == cur["ledger"]["accepted_sha256"], "detail": ""},
            {"name": "constraints", "ok": prev.get("constraints") == cur.get("constraints"),
             "detail": ""},
            {"name": "protected", "ok": prev["protected"].get("manifest_sha256")
             == measure.Manifest(dict(cur["protected"].get("files") or {})).sha256, "detail": ""},
        ]
        for name in ("current", "best"):
            commit = (cur.get("artifacts", {}).get(name) or {}).get("commit")
            if commit:
                out.append({"name": f"artifacts:{name}", "ok": self.agents.has_commit(commit),
                            "detail": commit[:12]})
        return out

    # ------------------------------------------------------------ the loop

    # Runs this phase's machine from its saved state. Each step, in order: a pause request
    # ends it paused; used bounds are refreshed; used-up wall time, requests or the
    # transition cap end it resources_exhausted; an end state ends it through _end;
    # otherwise the action runs and the transition is taken. Inside an action only the
    # per-call request reservation and the iteration bound at the loop head stop it.
    # Returns: the LoopEnd: paused, an outcome, or external_blocker for a LoopDefect or a
    #   ContinuityRefused.
    # Errors: LoopDefect from opening when no run state exists yet; a usage limit
    #   (_is_limit) after a "limit" checkpoint, with the rounds used noted on it; any other
    #   exception unchanged.
    async def run(self) -> LoopEnd:
        self._round_mark = round_numbers.mark()
        try:
            self._open()
        except LoopDefect as exc:
            if not self.doc:
                raise
            return self._conclude("external_blocker", f"Haskap defect: {exc}")
        while True:
            if pause_requested(self.run_dir):
                return self._pause()
            self._tick()
            name = self.doc["workflow"]["state"]
            st = self.spec.states[name]
            bound = self._exhausted()
            if bound:
                return self._conclude("resources_exhausted", self._bound_words(bound), bound=bound)
            if st.action == "end":
                return await self._end(name, st)
            # The state the action starts from: a usage limit inside it keeps this one
            # (_at_limit), so the resume runs the action again from the same inputs and
            # takes up from the journal what finished.
            start = copy.deepcopy(self.doc)
            try:
                ended = await self._act(name, st)
                if isinstance(ended, LoopEnd):
                    return ended
                to, guard = self._choose(st)
                self._transition(name, to, guard)
            except LoopDefect as exc:
                return self._conclude("external_blocker", f"Haskap defect: {exc}")
            except _BoundStop as exc:
                return self._conclude("resources_exhausted",
                                      exc.words or self._bound_words(exc.bound), bound=exc.bound)
            except BaseException as exc:
                if type(exc).__name__ == "ContinuityRefused":
                    return self._conclude("external_blocker", f"Haskap defect: {exc}")
                if _is_person_pause(exc):
                    self._at_limit(start)
                    self._write("person", checkpoint="person")
                    round_numbers.note(exc, self.iteration)
                elif _is_limit(exc):
                    self._at_limit(start)
                    self._write("limit", checkpoint="limit")
                    # The paused outcome's rounds: this loop's iterations, the
                    # one it paused in only once its work started sending
                    # (``ITERATION_SENT``; not yet set: the count stands).
                    sent = self.facts.get(round_numbers.ITERATION_SENT, True) is not False
                    round_numbers.note(exc, self.iteration if sent else max(0, self.iteration - 1))
                raise

    # Puts back the state document the paused action started from (start), so the "limit"
    # checkpoint never holds half an action: what the action changed in memory (the
    # current candidate, a repair counted, findings) would give its operations other
    # inputs on the resume, so a build that finished would not be taken up but asked for
    # again on its own commit. The round numbers handed on (rounds.SERIAL, RESUME_SERIALS,
    # ITERATION_SENT) are kept from the paused action: they never go back.
    def _at_limit(self, start: dict) -> None:
        keep = {k: self.facts[k] for k in (round_numbers.SERIAL, round_numbers.RESUME_SERIALS,
                                           round_numbers.ITERATION_SENT) if k in self.facts}
        self.doc = start
        self.facts.update(keep)

    # Returns the bound already used up: "deadline" (wall seconds used, or the run's
    # deadline expired), "requests", or "iterations" for the MAX_TRANSITIONS cap; "" when
    # none.
    def _exhausted(self) -> str:
        lim, used = self.doc["bounds"]["limits"], self.doc["bounds"]["used"]
        if used.get("seconds", 0) >= lim["wall_seconds"] or (
                self.deadline is not None and getattr(self.deadline, "expired", None)
                and self.deadline.expired()):
            return "deadline"
        if used.get("requests", 0) >= lim["requests"]:
            return "requests"
        if self.doc["workflow"].get("transitions", 0) >= loopspec.MAX_TRANSITIONS:
            return "iterations"
        return ""

    # The plain words for a reached bound (deadline, requests or iterations).
    def _bound_words(self, bound: str) -> str:
        lim, used = self.doc["bounds"]["limits"], self.doc["bounds"]["used"]
        return {"deadline": f"the time bound ({lim['wall_seconds']} s) was reached",
                "requests": f"the request bound ({used.get('requests', 0)} of {lim['requests']}) "
                            "was reached",
                "iterations": f"the iteration bound ({lim['iterations']}) was reached"}[bound]

    # Returns what is left of iterations, requests, seconds and patience, for loop_decision
    # records.
    def _bounds_left(self) -> dict:
        lim, used = self.doc["bounds"]["limits"], self.doc["bounds"]["used"]
        return {"iterations": lim["iterations"] - used.get("iterations", 0),
                "requests": lim["requests"] - used.get("requests", 0),
                "seconds": lim["wall_seconds"] - used.get("seconds", 0),
                "patience": lim["patience"] - used.get("no_progress", 0)}

    # Picks the first transition of st whose guard holds (an else transition always holds).
    # Returns: (target state, guard text).
    # Errors: LoopDefect when none holds (unreachable: validation requires a final else).
    def _choose(self, st: loopspec.State) -> tuple[str, str]:
        for t in st.next:
            if t.else_ or holds(t.if_, self.doc):
                return t.target, t.guard
        raise LoopDefect("no transition held")      # unreachable: the last is else

    # Counts an entry into state to: its visits, a design revision when a PreregistrationOut
    # state is entered again, and for the loop head the next iteration. At the loop head an
    # iteration without progress adds one to no_progress (patience) and one with progress
    # resets it; the new iteration's progress list starts empty.
    # Returns: "iterations" when entering the loop head would pass the iteration bound (that
    #   iteration is not counted); "" otherwise.
    def _enter(self, to: str, *, first: bool = False) -> str:
        wf = self.doc["workflow"]
        st = self.spec.states[to]
        wf["visits"][to] = int(wf["visits"].get(to, 0)) + 1
        if st.schema_ == "PreregistrationOut" and wf["visits"][to] > 1:
            # A design revised after its critique counts against design_revisions.
            self.doc["bounds"]["used"]["design_revisions"] = \
                int(self.doc["bounds"]["used"].get("design_revisions", 0)) + 1
        if st.iteration:
            used = self.doc["bounds"]["used"]
            if used["iterations"] >= self.doc["bounds"]["limits"]["iterations"]:
                return "iterations"
            if not first and wf.get("iteration", 0) > 0:
                if self.facts.get("progress"):
                    used["no_progress"] = 0
                else:
                    used["no_progress"] = int(used.get("no_progress", 0)) + 1
            used["iterations"] += 1
            wf["iteration"] = used["iterations"]
            # Used once its work starts sending (harness.record.rounds).
            self.facts[round_numbers.ITERATION_SENT] = False
            self._round_mark = round_numbers.mark()
            self.facts["progress_last"] = list(self.facts.get("progress") or [])
            self.facts["progress"] = []
        return ""

    # Takes the transition frm -> to: refuses one the specification does not declare, counts
    # the entry, writes the new state version and records loop_decision.
    # Errors: LoopDefect for an undeclared transition; _BoundStop when the entry would pass
    #   the iteration bound (the state stays frm and a version saying so is written first).
    def _transition(self, frm: str, to: str, guard: str) -> None:
        if not self.spec.declared(frm, to):
            raise LoopDefect(f"undeclared transition {frm} -> {to}")
        if guard != "else" and (False, "step_rounds_left") in loopspec.parse_guard(guard):
            # A round sent back by this state (a review's revision, a step's repeat).
            rounds = self.doc["bounds"]["used"].setdefault("step_rounds", {})
            rounds[frm] = int(rounds.get(frm, 0)) + 1
        progress = list(self.facts.get("progress") or [])
        bound = self._enter(to)
        if bound:
            self.doc["workflow"]["state"] = frm
            self._write(f"transition:{frm}->{to} refused by bound")
            raise _BoundStop(bound)
        wf = self.doc["workflow"]
        wf["previous_state"] = frm
        wf["state"] = to
        wf["transitions"] = int(wf.get("transitions", 0)) + 1
        v = self._write(f"transition:{frm}->{to}")
        self._record(events.LoopDecision(
            ticket_id=self.tid, blueprint=self.phase.blueprint, iteration=self.iteration,
            from_state=frm, to_state=to, guard=guard, reason=self._reason(frm, to, guard),
            progress=progress[-12:], inputs_fingerprint=self.facts.get("inputs_fingerprint", ""),
            bounds_left=self._bounds_left(), state_version=v))

    # The loop_decision reason: "frm -> to:" with the guard terms that held ("no earlier
    # condition held" for else), the unmet items when entering a build state, and the cause
    # when leaving a diagnose check.
    def _reason(self, frm: str, to: str, guard: str) -> str:
        lg = self.doc["ledger"]
        focus = self.facts.get("focus") or None
        unmet = ledger.unmet(lg, focus)
        if guard == "else":
            base = "no earlier condition held"
        else:
            base = "; ".join(_STEP_GUARD_SAID.get((n, g)) or (("not " if n else "")
                                                            + g.replace("_", " "))
                             for n, g in loopspec.parse_guard(guard))
        extra = ""
        if unmet and to in self._repair_states():
            extra = f". Not met: {', '.join(unmet[:8])}"
        if self.facts.get("cause") and frm in self._diagnose_states():
            extra += f". Cause: {self.facts['cause']}"
        return f"{frm} -> {to}: {base}{extra}"

    # The names of the build states, where repairs happen.
    def _repair_states(self) -> set[str]:
        return {n for n, s in self.spec.states.items() if s.action == "build"}

    # The names of the diagnose check states.
    def _diagnose_states(self) -> set[str]:
        return {n for n, s in self.spec.states.items() if s.action == "check" and s.check == "diagnose"}

    # ------------------------------------------------------------ endings

    # Pauses at a safe point: writes a "pause" checkpoint version and renames pause.json to
    # pause.json.taken (a failed rename is ignored). No loop_outcome is recorded.
    # Returns: a paused_by_owner LoopEnd with kind "".
    def _pause(self) -> LoopEnd:
        self._write("pause", checkpoint="pause")
        with contextlib.suppress(OSError):
            (self.run_dir / PAUSE_FILE).rename(self.run_dir / f"{PAUSE_FILE}.taken")
        return LoopEnd(kind="", status="paused_by_owner",
                       detail="Paused at a safe point; resume continues from checkpoint "
                              f"{self.version}.", iterations=self.iteration,
                       best=dict(self.doc["artifacts"].get("best") or {}), paused=True)

    # Ends at an end state with its declared outcome. A completed end whose success guards
    # do not all hold, or that (in the final loop) leaves an item carried open to it
    # unverified, ends external_blocker as a Haskap defect instead.
    # Returns: the LoopEnd from _conclude.
    async def _end(self, name: str, st: loopspec.State) -> LoopEnd:
        kind = st.outcome
        if kind == "completed":
            failing = [g for g in self.spec.success if not holds(g, self.doc)]
            if failing:
                return self._conclude("external_blocker",
                                      "Haskap defect: the workflow reached its completed end "
                                      "without its success conditions (" + ", ".join(failing) + ")")
            # What an earlier loop carried open to this verdict is verified
            # here, or the run does not complete (harness.loop.carry).
            open_ = [r["id"] for r in self.handed.get("requirements") or ()
                     if isinstance(r, dict) and r.get("due") and self.phase.final
                     and next((i["status"] for i in self.doc["ledger"]["items"]
                               if i["id"] == r["id"]), "") not in ledger.DONE]
            if open_:
                return self._conclude("external_blocker",
                                      "Haskap defect: the final verdict ended without verifying "
                                      + ", ".join(open_) + ", carried open to it by an earlier "
                                      "loop")
        detail = self._outcome_detail(kind)
        return self._conclude(kind, detail)

    # The outcome's detail words. For a preregistered loop with candidate or replication
    # measurements (any kind but external_blocker) it adds independent replication and
    # reproducibility verification, said apart, a note when the command ignored
    # HASKAP_SEED, and the failed runs (science.failed_runs) with their ids.
    def _outcome_detail(self, kind: str) -> str:
        f = self.facts
        if kind != "external_blocker" and f.get("prereg") and any(
                m["purpose"] in ("candidate", "replication") for m in self.doc.get("measurements") or ()):
            # Said plainly, and kept apart: what replicated the result, and what
            # only re-ran it.
            cls = self._replication_classes()
            out = self._outcome_detail_core(kind) + " Independent replication: " + (
                "; ".join(cls["independent"]) if cls["independent"]
                else "none was preregistered or run") + "."
            if cls["reproducibility"]:
                out += " Reproducibility verification: " + "; ".join(cls["reproducibility"]) + "."
            if self.facts.get("seed_ignored"):
                out += (" The command ignored HASKAP_SEED: Haskap's per-seed runs were repeats of one "
                        "result.")
            failed = science.failed_runs(self.doc.get("measurements") or ())
            if failed:
                out += (f" Failed runs: {len(failed)} ("
                        + ", ".join(m["measurement_id"] for m in failed[:6])
                        + (", ..." if len(failed) > 6 else "") + "); the report lists each.")
            return out
        return self._outcome_detail_core(kind)

    # The outcome's detail words from the records for each kind; the diagnose-and-repair
    # blueprint's own words first (harness.loop.repair) when it gives any. For a bound or a
    # blocker after the target or thresholds were met, it says what refused acceptance
    # (independent review or Haskap's final checks) and which version was kept.
    def _outcome_detail_core(self, kind: str) -> str:
        f = self.facts
        if repair.applies(self):
            said = repair.outcome_detail(self, kind)
            if said:
                return said
        said = steps.outcome_detail(self, kind)
        if said:
            return said
        lg = self.doc["ledger"]
        if kind == "completed":
            done = f"Every required item is verified ({len(ledger.verified_ids(lg))} verified)."
            ev = self.ticket.evaluator
            best = self.doc["artifacts"].get("best") or {}
            if ev is not None and self._target() is None and best:
                base = (f.get("baseline") or {}).get("median")
                got = (best.get("reverified") or {}).get("median")
                done += (f" No target was set: the best verified {ev.metric} improves on the "
                         f"baseline beyond its noise ({base} to {got}).")
            return done
        if kind == "negative_result":
            hyps = f.get("hypothesis_verdicts") or {}
            words = ", ".join([*(f"{h} {v}" for h, v in hyps.items()),
                               *(f"{q} not answered" for q in f.get("unanswered") or ())])
            mids = [m["measurement_id"] for m in self.doc.get("measurements") or ()]
            span = f" (measurements {mids[0]}-{mids[-1]})" if mids else ""
            return f"{words or 'the measurements do not support the claim'}{span}"
        if kind == "target_unmet":
            best = self.doc["artifacts"].get("best") or {}
            return ("The target was not reached; best verified result kept: "
                    + (json.dumps(best.get("score")) if best else "none"))
        failed = f.get("judge_failed") or []
        reached = f.get("target_reached") or {}
        if kind in ("resources_exhausted", "external_blocker") and reached and not (
                f.get("verified") and f.get("target_met")):
            ev = self.ticket.evaluator
            metric = ev.metric if ev is not None else "the metric"
            val, base, tgt = reached.get("value"), reached.get("baseline"), reached.get("target")
            times = (f" ({base / val:.0f}x the baseline)" if isinstance(val, (int, float)) and val
                     and isinstance(base, (int, float)) and ev is not None and ev.direction == "min"
                     else "")
            blocked = f.get("blocked_best") or []
            said = (f"The target was met by verified measurement: {reached.get('candidate_id')} "
                    f"{metric} {val:.6g}{times} against the target "
                    f"{tgt:.6g}" if isinstance(val, (int, float)) and isinstance(tgt, (int, float))
                    else "The target was met by verified measurement")
            why = ("independent review blocked every candidate: "
                   + "; ".join(b["why"][:200] for b in blocked[-3:]) if blocked
                   else "the final checks did not verify it: " + "; ".join(failed[:6]))
            if f.get("verified") and blocked:
                why = ("independent review blocked the candidates that met it ("
                       + "; ".join(b["why"][:200] for b in blocked[-3:])
                       + "), and the candidate it accepted does not meet the target")
            best_b = next((b for b in blocked if b["candidate_id"] == reached.get("candidate_id")),
                          blocked[0] if blocked else None)
            kept = (f" Best measured result kept: {best_b['candidate_id']} "
                    f"({metric} {(best_b.get('reverified') or {}).get('median')}), measured, not "
                    "accepted by review." if best_b else "")
            return f"{said}, but {why}; repairs exhausted.{kept}"
        if kind in ("resources_exhausted", "external_blocker") and failed and \
                (f.get("target_met") or f.get("confirmed")):
            met = "target was met" if f.get("target_met") else "thresholds were met and confirmed"
            names = f.get("final_checks_failed") or []
            if f.get("cause") == "final_checks" and names:
                # The work's own verdict, said as such: which checks failed,
                # and the version kept (never "outside the work").
                judged = f.get("judged") or {}
                best_now = self.doc["artifacts"].get("best") or {}
                kept = dict(best_now) if best_now.get("candidate_id") else self._kept_best()
                return (f"The {met}, but Haskap's final checks failed on "
                        f"{judged.get('candidate_id') or 'the confirmed version'}"
                        + (f" ({str(judged.get('commit'))[:8]})" if judged.get("commit") else "")
                        + ": " + "; ".join(names[:6]) + ". Nothing a repair could change was "
                        "left." + (f" Best version kept: {kept['candidate_id']}"
                                   + (f" ({str(kept.get('commit'))[:8]})" if kept.get("commit") else "")
                                   + (f", scores {json.dumps(kept['score'])}" if kept.get("score") else "")
                                   + ", not accepted by the final checks." if kept else ""))
            return (f"The {met}, but the final checks did not verify it: "
                    + "; ".join(failed[:8]))
        if kind == "resources_exhausted":
            unmet = ledger.unmet(lg, allow_unresolved=True)
            return "Stopped by a bound with " + (", ".join(unmet[:10]) + " not verified"
                                                 if unmet else "nothing left unverified")
        cause = f.get("cause") or ""
        blocker = next((b for b in reversed(self.doc.get("blockers") or [])
                        if not b.get("resolved")), None)
        return (blocker or {}).get("detail") or f.get("envelope_detail") or \
            (f"stall: {cause}" if cause else "an external blocker")

    # The first words of the loop_outcome detail: "Final checks failed" for a stop the final
    # checks caused, else the blueprint's own title for the outcome, else OUTCOME_WORDS.
    def _outcome_word(self, kind: str) -> str:
        from harness.workflow import blueprints as bp

        if kind in ("resources_exhausted", "external_blocker") and self.doc \
                and self.facts.get("cause") == "final_checks":
            return "Final checks failed"
        said = steps.outcome_word(self, kind) if self.doc else ""
        if said:
            # A review that could not verify the work: said as that, not as a blocker
            # outside the work (harness.loop.steps.UNVERIFIED_WORD).
            return said
        return bp.outcome_title(self.phase.blueprint, kind, OUTCOME_WORDS[kind])

    # The version to keep when review or the final checks blocked every best version
    # (facts.blocked_best): the confirmed candidate when it is among them, else the one with
    # the highest weighted score.
    # Returns: its candidate_id, commit, score and verified_by, with accepted False and why;
    #   {} when nothing was blocked.
    def _kept_best(self) -> dict:
        blocked = [b for b in (self.facts.get("blocked_best") or []) if isinstance(b, dict)]
        if not blocked:
            return {}
        conf = self.facts.get("confirmed_candidate") or (
            self.facts.get("judged") or {}).get("candidate_id")
        # A blocked version's weighted score, else the mean of its numeric scores, else 0.
        def weight(b: Mapping) -> float:
            sc = b.get("score") if isinstance(b.get("score"), Mapping) else {}
            nums = [float(v) for v in sc.values() if isinstance(v, (int, float))]
            return float(b.get("weighted") or (sum(nums) / len(nums) if nums else 0))

        pick = next((b for b in reversed(blocked) if b.get("candidate_id") == conf), None) \
            or max(blocked, key=weight)
        return {**{k: pick[k] for k in ("candidate_id", "commit", "score", "verified_by")
                   if pick.get(k) is not None}, "accepted": False,
                "why": str(pick.get("why") or "")[:300]}

    # Ends the phase with an outcome kind and detail.
    # Status: status_of, except escalated_gate when Haskap's final checks caused a
    #   resources_exhausted or external_blocker end that no bound caused, and handed_on for
    #   a completed loop that is not the plan's final one (no approval is asked for it).
    # Returns: the LoopEnd.
    # Side effects: with a run state, stores the outcome and writes a "stop" checkpoint
    #   version, and writes the report for completed and negative_result; always records
    #   loop_outcome with the best version (the kept best when none was accepted).
    def _conclude(self, kind: str, detail: str, *, bound: str = "") -> LoopEnd:
        best = dict(self.doc["artifacts"].get("best") or {}) if self.doc else {}
        if not best and self.doc:
            # Refused by the final checks, it is still the best version made:
            # kept on the record, said as not accepted (never an empty best).
            best = self._kept_best()
        gate = self.facts.get("gate_passed") if self.doc else None
        from harness.record import artifacts

        if kind in ("completed", "negative_result") and self.doc:
            self._write_report(kind, detail)
        status, reason = status_of(kind, produces_candidate=self.phase.produces_candidate,
                                   gate_passed=gate, human_approved=self.human_approved,
                                   bound=bound,
                                   viewable=any(a["viewable"] for a in artifacts.listing(self.run_dir)))
        if kind in ("resources_exhausted", "external_blocker") and self.doc and not bound \
                and self.phase.produces_candidate and self.facts.get("cause") == "final_checks":
            # Haskap's final checks refused the version that met the bar: the
            # gate's ending, as the build workflow says it, not a blocker
            # outside the work nor a round cap.
            status, reason = "escalated_gate", "gate"
        if kind == "completed" and not self.phase.final:
            # Completed with a verified artifact a later loop of the plan takes
            # on: not the run's ending, and no approval is asked for it.
            status, reason = HANDED_ON, ""
        if self.doc:
            self.doc["workflow"]["outcome"] = {"kind": kind, "status": status, "detail": detail}
            self._write(f"outcome:{kind}", checkpoint="stop")
        self._record(events.LoopOutcome(
            ticket_id=self.tid, blueprint=self.phase.blueprint, kind=kind, status=status,
            detail=f"{self._outcome_word(kind)}: {detail}"[:2000], iterations=self.iteration,
            best={k: best.get(k) for k in ("candidate_id", "commit", "score", "verified_by",
                                           "accepted", "why")
                  if best.get(k) is not None}, state_version=self.version))
        return LoopEnd(kind=kind, status=status, detail=detail, iterations=self.iteration,
                       best=best, reason=reason)

    # ------------------------------------------------------------ actions

    # Runs the state's action method (_a_<action>). A check, a judge or a verification
    # measurement first resets facts.verified to false; other actions leave it as it was.
    # A human action's LoopEnd is a durable pause, returned before any transition is chosen.
    async def _act(self, name: str, st: loopspec.State) -> LoopEnd | None:
        # `verified` is the verdict of the last verifying step: a check, the
        # judge or a verification measurement sets it afresh; a report or a
        # selection after it leaves it as it was.
        if st.action in ("check", "judge") or (st.action == "measure" and st.purpose == "verification"):
            self.facts["verified"] = False
        fn = getattr(self, f"_a_{st.action}")
        if st.step and st.action != "human":
            # An agent step: what it hands on is checked and summed up (steps.after).
            steps.before(self, [st.step])
            await fn(name, st)
            steps.after(self, name, [(st.step, st)])
            return None
        return await fn(name, st)

    # How many times state name was entered (1 when not recorded).
    def _visit(self, name: str) -> int:
        return int(self.doc["workflow"]["visits"].get(name, 1))

    # The journal id of an operation of state name in this iteration and visit, keyed on the
    # root run, phase, kind and inputs, so a resume computes the same id.
    def _op(self, name: str, kind: str, inputs: Any) -> str:
        return journal.op_id(root_run_id=self.root_run_id, phase=self.phase.index, state=name,
                             iteration=self.iteration, kind=kind,
                             inputs={"visit": self._visit(name), "in": inputs})

    # ---- briefs and calls

    # The assignment a brief is built from: text, focus, current milestone, answer schema,
    # state, and the boundaries (protected inputs read-only, what the agent's terminal reaches).
    def _assignment_of(self, text: str, name: str, st: loopspec.State) -> dict:
        ms = self._current_milestone() or {}
        return {"text": text, "focus": list(self.facts.get("focus") or []),
                "milestone": ms.get("id", ""), "schema": st.schema_, "state": name,
                "boundaries": ["Haskap's protected inputs are read-only: "
                               + (", ".join(self.manifest.paths) or "none"),
                               "network: " + self._network_words(st)]}

    # Returns: What the terminal of state st's agent reaches, in words, as its call decides it
    #   (terminal_net.decide for its role and profile, with the run's kept Network in
    #   commands): none, the package registries only, or the network; "no terminal" for a
    #   call that has none. Web research goes through Haskap's research tools either way.
    def _network_words(self, st: loopspec.State) -> str:
        from harness.models import READ_ONLY_ROLES, Role
        from harness.research.run import RESEARCH
        from harness.runtime import terminal_net

        ref = (getattr(self.agents, "roles", None) or {}).get(st.agent)
        role = str(getattr(ref, "role", "") or "")
        try:
            ro = Role(role) in READ_ONLY_ROLES
        except ValueError:
            ro = True
        research = " (web research through Haskap's research tools)" if (
            self.doc.get("permissions") or {}).get("network") == "research tools only" else ""
        if st.read_only or ro or role not in terminal_net.TERMINAL_ROLES:
            return "no terminal" + research
        profile = str(getattr(ref, "profile", "") or "")
        kept = getattr(getattr(RESEARCH.get(), "policy", None), "permissions", None)
        mode = terminal_net.decide(role, terminal_net.network_of(profile, kept), profile)
        return {terminal_net.NONE: "none in your terminal",
                terminal_net.REGISTRIES: "your terminal reaches only the package registries "
                                         "(PyPI, npm)",
                terminal_net.OPEN: "your terminal has the network"}[mode] + research

    # Reads the loop's scope.json: this run's, else the first readable one in the lineage.
    # Returns: its content, or {} when none can be read.
    def _scope_doc(self) -> dict:
        try:
            return json.loads((self.run_dir / SCOPE).read_text())
        except (OSError, ValueError):
            for d in self.lineage_dirs:
                with contextlib.suppress(OSError, ValueError):
                    return json.loads((Path(d) / SCOPE).read_text())
        return {}

    # This run's directory, then the lineage directories, then the origin when not among
    # them.
    def _dirs(self) -> list[Path]:
        out = [self.run_dir, *self.lineage_dirs]
        if self.origin_dir is not None and self.origin_dir not in out:
            out.append(self.origin_dir)
        return out

    # Whether an Evaluator's evaluate call confirms the current version: the last
    # evaluation met every threshold on this same version (as _took_EvaluationOut counts a
    # confirmation), so this call must be a fresh evaluation that has not seen earlier
    # scores (Refine against a rubric's confirm state).
    def _confirming(self, st: loopspec.State, role: str) -> bool:
        if role != "evaluator" or st.action != "evaluate":
            return False
        prior = self.facts.get("last_eval") or {}
        current = (self.doc["artifacts"].get("current") or {}).get("candidate_id", "")
        return bool(prior.get("met")) and bool(current) and prior.get("candidate_id") == current

    # Why a fresh-session call continues earlier work: "revision" for a repair or a repeated
    # visit, "milestone" for a build after a verified milestone; "" for a continuing session
    # or a first call.
    def _session_reason(self, name: str, st: loopspec.State, *, repair: bool) -> str:
        if st.session != "fresh":
            return ""
        if repair:
            return "revision"
        ms = self.doc.get("milestones") or []
        if st.action == "build" and ms and any(m.get("status") == "verified" for m in ms):
            return "milestone"
        if self._visit(name) > 1:
            return "revision"
        return ""

    # Builds the working brief for one call from the state (harness.context.brief) and
    # stores it as sent. With a reason, a fresh session continuing earlier work goes through
    # continuity.prepare_session instead, whose checkpoint becomes this engine's version.
    # Without harness.context the module's own_brief is used.
    # Inputs: assignment is a dict or text; agent is the label; an unknown role is passed to
    #   the continuity layer as helper.
    # Returns: (text, (brief sha256, manifest, length, kind)); kind is "" when the
    #   continuity layer recorded context_supplied itself.
    # Errors: LoopDefect, before anything is sent, when the session checks fail or the brief
    #   lacks a constraint verbatim or a required item (a constraint_lost finding is
    #   opened).
    def brief(self, assignment, *, agent: str, role: str, kind: str = "brief",
              reason: str = "", from_conversation: str = "", commit: str = "") -> tuple[str, tuple]:
        from harness.models import Role

        a = assignment if isinstance(assignment, dict) else {"text": str(assignment)}
        try:
            from harness.context import brief as cb
            from harness.context import continuity as cc
        except ImportError:
            cb = cc = None
        if cb is None:
            text, manifest = own_brief(self.doc, a["text"])
            sha = _sha(text)
            p = self.run_dir / BRIEFS / f"{sha}.txt"
            p.parent.mkdir(parents=True, exist_ok=True)
            if not p.exists():
                p.write_text(text)
            return text, (sha, manifest, len(text), kind)
        try:
            role_v = Role(role)
        except ValueError:
            role_v = Role.HELPER
        if reason:
            p = cc.prepare_session(self.run_dir, self.audit, ticket_id=self.tid, agent=agent,
                                   role=role_v, assignment=a, reason=reason,
                                   from_conversation=from_conversation, dirs=self._dirs(),
                                   scope=self._scope_doc(), commit=commit)
            # The checkpoint is a state version of its own: this engine's next
            # version continues it.
            last = state.versions(self.run_dir)[-1]
            self.version, self.sha = int(last["version"]), last["sha256"]
            self.doc["version"] = self.version
            if not p.validated:
                raise LoopDefect(cc.refusal(p.checks))
            return p.text, (p.sha256, p.manifest, len(p.text), "")    # recorded by continuity
        text, manifest = cb.build(self.doc, a, agent=agent, role=role)
        problems = cb.validate_brief(text, self.doc)
        if problems:
            self._finding(detectors.Finding("constraint_lost", (),
                                            "Haskap defect: the brief lost " + "; ".join(problems)))
            raise LoopDefect("the working brief lost " + "; ".join(problems))
        sha = cb.store(self.run_dir, text)
        return text, (sha, manifest, len(text), kind)

    # A context manager that sets continuity.ACTIVE for one agent call, so a model chain
    # move gives the next model the brief and the labelled previous account and a runtime
    # compaction is followed by a re-anchoring turn. A null context without harness.context.
    def _active(self, agent: str, role: str, assignment):
        try:
            from harness.context import continuity as cc
            from harness.models import Role
        except ImportError:
            return contextlib.nullcontext()
        try:
            role_v = Role(role)
        except ValueError:
            role_v = Role.HELPER
        call = cc.LoopCall(run_dir=self.run_dir, audit=self.audit, ticket_id=self.tid,
                           agent=agent, role=role_v,
                           assignment=assignment if isinstance(assignment, dict) else {"text": assignment},
                           dirs=self._dirs(), scope=self._scope_doc())

        # Sets continuity.ACTIVE to the call while the block runs.
        @contextlib.contextmanager
        def held():
            token = cc.ACTIVE.set(call)
            try:
                yield
            finally:
                cc.ACTIVE.reset(token)
        return held()

    # A context admitting n parallel calls of agent together on the run's allowance
    # (Agents.batch); it yields how many may run at once (n when batch is not supported).
    def _admitted(self, agent: str, n: int):
        fn = getattr(self.agents, "batch", None)
        return fn(agent, n) if fn is not None else contextlib.nullcontext(n)

    # The team slot label of role key's index-th parallel agent (the key itself when the
    # role has no slots or is not one of this phase's).
    def _label(self, key: str, index: int = 0) -> str:
        ref = self.phase.roles.get(key)
        return ref.label(index) if ref is not None else key

    # Records context_supplied for a brief that was sent; nothing when its kind is "" (the
    # continuity layer recorded it already).
    def _supplied(self, agent: str, role: str, conversation_id: str, given: tuple,
                  commit: str = "") -> None:
        sha, manifest, chars, kind = given
        if not kind:
            return
        from harness.models import Role

        try:
            role_v = Role(role)
        except ValueError:
            role_v = Role.HELPER
        self._record(events.ContextSupplied(
            ticket_id=self.tid, agent=agent, role=role_v, conversation_id=conversation_id or "",
            kind=kind, brief_sha256=sha, state_version=self.version,
            included={k: manifest.get(k, []) for k in ("requirements", "constraints", "refs")},
            chars=chars, commit=commit))

    # Counts the requests this loop has used from the run's request ledger
    # (harness.subscription.request_ledger): every line tagged with this loop's index that
    # any process of this run wrote (settled ones as counted, open reservations at their
    # whole grant), plus the lineage runs' lines (read once and cached, since those runs
    # ended).
    # Returns: (total, this run's count by operation id).
    # Side effects: writes the total to bounds.used.requests, which the guards read.
    def _ledger_requests(self) -> tuple[int, dict]:
        from harness.subscription import request_ledger, request_limit

        if self._before is None:
            self._before = 0
            for d in self.lineage_dirs:
                b = request_ledger.read(d)
                if b is not None:
                    self._before += sum(b.usage(loop=self.phase.index).values())
        by_op = request_limit.usage(loop=self.phase.index)
        n = self._before + sum(by_op.values())
        if self.doc:
            self.doc["bounds"]["used"]["requests"] = n
        return n, by_op

    # Reserves a call's whole request bound (calls.request_bound for its role) before it
    # starts, so no call is made that could pass the loop's request bound. Counted against
    # the bound: what the ledger has counted, plus for each operation in flight the part of
    # its reservation not yet used. The check and the reservation happen with no await
    # between them, so parallel calls of one loop cannot over-reserve.
    # Returns: the number reserved.
    # Errors: _BoundStop("requests") when the bound is reached, with words when the
    #   reservation would not fit.
    # Side effects: adds the reservation to _inflight; _release removes it.
    def _reserve(self, agent: str, oid: str) -> int:
        from harness.loop import calls

        lim = self.doc["bounds"]["limits"]
        ref = self.phase.roles.get(agent) or AgentRef(agent, agent, "builder")
        need = calls.request_bound(self.config, ref.role)
        n, by_op = self._ledger_requests()
        held = sum(max(0, k - by_op.get(o, 0)) for o, k in self._inflight.items())
        if n >= lim["requests"]:
            raise _BoundStop("requests")
        if n + held + need > lim["requests"]:
            left = max(0, lim["requests"] - n - held)
            raise _BoundStop("requests", (
                f"the next call could need up to {need} model request{'s' * (need != 1)} and "
                f"only {left} of the loop's {lim['requests']} {'is' if left == 1 else 'are'} "
                "left"))
        self._inflight[oid] = need
        return need

    # Context manager for one loop operation's requests: reserves its bound (_reserve), tags
    # every request ledger line written inside with the operation id, and releases the
    # reservation however the block ends.
    # Errors: _BoundStop through _reserve, before the block runs.
    @contextlib.contextmanager
    def _metered(self, agent: str, oid: str):
        from harness.subscription import request_limit

        self._reserve(agent, oid)
        try:
            with request_limit.tagged(op=oid):
                yield
        finally:
            self._release(oid)

    # Drops an operation's reservation, re-reads the ledger, and marks the iteration as sent
    # once the operation counted a request.
    def _release(self, oid: str) -> None:
        self._inflight.pop(oid, None)
        _, by_op = self._ledger_requests()
        if by_op.get(oid) and self.facts.get(round_numbers.ITERATION_SENT) is False:
            self.facts[round_numbers.ITERATION_SENT] = True     # its work has sent

    # Makes one role call of state name through the agents interface. A call this lineage's
    # journal shows finished for the same commit is taken up (no request); otherwise its
    # request bound is reserved, its brief built and sent, and the answer journalled. An
    # evaluator call is given the producer families it may not share (_producer_families).
    # Inputs: commit and candidate_id name the version the call is about ("" for none);
    #   index tells parallel or extra calls of one state apart.
    # Returns: the CallResult (output None when there was no usable answer).
    # Errors: _LimitStop on a usage limit (not journalled as finished, so a resume asks
    #   again); _BoundStop through _reserve; LoopDefect through brief.
    # Side effects: journal lines, brief files, context_supplied; a harness fault opens a
    #   tool_defect blocker; a missing answer counts in facts.schema_failures.
    async def _call(self, name: str, st: loopspec.State, *, agent: str, schema: str,
                    assignment: str, index: int = 0, kind: str = "brief",
                    images: Sequence[str] = (), commit: str = "",
                    candidate_id: str = "", cad_review: dict | None = None) -> CallResult:
        ref = self.phase.roles.get(agent) or AgentRef(agent, agent, "builder")
        oid = self._op(name, "call", {"agent": agent, "schema": schema, "index": index,
                                      "a": _sha(assignment)})
        done = self.journal.take_up(oid)
        if done is not None and str(done.get("commit") or "") != commit:
            # Finished on another commit than the one this call is about (or
            # recorded without the commit it was about): its answer is not
            # this version's, so it is asked again.
            self.journal.taken_up.remove(oid)
            done = None
        if done is not None:
            from harness.loop.schemas import SCHEMAS

            out = SCHEMAS[schema].model_validate(done["output"]) if done.get("output") else None
            return CallResult(output=out, agent=agent, model=done.get("model", ""),
                              route=done.get("route", ""), family=done.get("family", ""),
                              conversation_id=done.get("conversation_id", ""))
        with self._metered(agent, oid):
            label = self._label(agent, index)
            a = self._assignment_of(assignment, name, st)
            blind = self._confirming(st, ref.role)
            if blind:
                # A confirming evaluation is shown no earlier one: its brief leaves
                # out earlier scores and the failing criteria in focus
                # (harness.context.brief.without_evaluations), and it is given no
                # run_records (SdkAgents.call).
                from harness.context import brief as _cb

                a = {**a, "focus": [], _cb.FRESH_EVALUATION: True}
            if not blind:
                # The task's notes and the project context this call may have (a build
                # has them in its task text already).
                a = {**a, **self._task_context(st, ref)}
            text, given = self.brief(a, agent=label, role=ref.role, kind=kind,
                                     reason=self._session_reason(name, st, repair=False),
                                     commit=commit)
            self.journal.start(oid, "call", agent=agent, state=name, role=ref.role, label=label,
                               blueprint=self.phase.blueprint)
            with self._active(label, ref.role, a):
                res = await self.agents.call(CallRequest(
                    agent=agent, role=ref.role, schema=schema, message=text,
                    identity=f"{self.phase.blueprint}:{name}:{self.iteration}:{self._visit(name)}:"
                             f"{index}:{_sha(assignment)[:16]}",
                    state=name, iteration=self.iteration, session=st.session, read_only=True,
                    index=index, slot=label if ref.slots else "",
                    families=self._producer_families() if ref.role == "evaluator" else (),
                    images=tuple(images), commit=commit, candidate_id=candidate_id,
                    blind=blind, needs=tuple(st.needs), cad_review=cad_review))
        self._supplied(label, ref.role, res.conversation_id, given, commit=commit)
        if res.limit:
            raise _LimitStop(res.error)
        self.journal.finish(oid, {"output": res.output.model_dump(mode="json") if res.output else None,
                                  "commit": commit,
                                  "model": res.model, "route": res.route, "family": res.family,
                                  "conversation_id": res.conversation_id, "error": res.error,
                                  "harness_fault": res.harness_fault})
        if res.harness_fault:
            self._blocker("tool_defect", f"Haskap defect: {res.harness_fault}")
        self.facts.setdefault("schema_failures", 0)
        if res.output is None:
            self.facts["schema_failures"] += 1
        return res

    # Returns what a loop call is given of the task besides its goal: the task's notes (the
    # person's answers to questions among them) and the project context items for its role,
    # unless the run withholds them from that role (config.project_context_withheld: "*" or
    # its role's word, harness.workflow.v4.CONTEXT_WORDS) or the step's agent has project
    # context switched off (its step table's context). Data, never instructions.
    def _task_context(self, st: loopspec.State, ref: AgentRef) -> dict:
        from harness.workflow.v4 import CONTEXT_WORDS

        out: dict[str, Any] = {}
        notes = str(getattr(self.task, "notes", "") or "").strip()
        if notes:
            out["notes"] = notes
        withheld = tuple(getattr(self.config, "project_context_withheld", None) or ())
        word = CONTEXT_WORDS.get(ref.role, "")
        own = (self.phase.steps.get(st.step) or {}).get("context", True) if st.step else True
        slot = ref.label(0) if ref.slots else ""
        if "*" in withheld or (word and word in withheld) or own is False \
                or (slot and slot in withheld):
            return out
        items = [c for c in getattr(self.task, "project_context", ()) or ()
                 if "all" in c.roles or (word and word in c.roles)]
        if items:
            from harness.decide.ticket_doc import status_words

            # Each status in the task's own words ("confirmed by you"), never its code.
            out["project_context"] = [{"ref": c.ref, "kind": c.kind,
                                       "status": status_words(c.status),
                                       "source": c.source, "text": c.text} for c in items]
        return out

    # Opens a blocker unless an unresolved one with the same detail exists.
    # Inputs: run_output marks that something the run itself was to produce is missing (a
    #   Haskap defect, never an input to ask the person for).
    def _blocker(self, cause: str, detail: str, refs: Sequence[str] = (), *,
                 run_output: bool = False) -> None:
        bl = self.doc.setdefault("blockers", [])
        if any(b["detail"] == detail and not b.get("resolved") for b in bl):
            return
        bl.append({"id": f"B{len(bl) + 1}", "cause": cause, "detail": detail,
                   "since_version": self.version + 1, "refs": list(refs),
                   **({"run_output": True} if run_output else {})})

    # Proposes the items an answer's completion claims done to the ledger (never a
    # verification).
    # Returns: the ids moved to proposed.
    def _proposals(self, res: CallResult | BuildOutcome, completion: Mapping | None) -> list[str]:
        if not completion:
            return []
        ids = [str(x) for x in completion.get("claims_done") or ()]
        return ledger.propose(self.doc["ledger"], ids, by=res.agent,
                              call=getattr(res, "conversation_id", "") or getattr(res, "candidate_id", ""),
                              version=self.version + 1,
                              claim="; ".join(completion.get("evidence") or [])[:300])

    # Appends an attempt row (id A<n>, iteration, progress count and the given fields) to
    # the state and returns it.
    def _attempt(self, **row: Any) -> dict:
        att = self.doc.setdefault("attempts", [])
        a = {"id": f"A{len(att) + 1}", "iteration": self.iteration,
             "progress_count": int(self.facts.get("progress_count") or 0), **row}
        att.append(a)
        return a

    # The call action, also used by evaluate. A builder's writing call runs as a build
    # (_a_build). Otherwise the call is made read-only: an evaluation on the current
    # version's commit, other calls on the run's base. The answer is kept as an artifact,
    # its claims proposed and its schema's handler (_took_<schema>) applied. In a loop that
    # builds, an evaluation with no current commit is not made: a tool_defect blocker is
    # opened instead, never the base evaluated in its place.
    async def _a_call(self, name: str, st: loopspec.State, images: Sequence[str] = (),
                      cad_review: dict | None = None) -> None:
        ref = self.phase.roles.get(st.agent)
        if ref is not None and ref.role == "builder" and not st.read_only:
            # A builder's call that writes code (Computational research's design):
            # a build, then its structured answer asked on the commit.
            await self._a_build(name, st)
            return
        schema = st.schema_
        assignment = self._assignment(name, st)
        # An evaluation judges the current version: its workspace is a read-only
        # snapshot of that commit, and the record names it. Other calls (a lead's
        # questions and report, a milestone plan) read the run's
        # base as it stands.
        cur = self.doc["artifacts"].get("current") or {}
        # An agent step reads the current candidate too (the work an earlier step made,
        # or the version a review judges).
        commit, cid = ((cur.get("commit", ""), cur.get("candidate_id", ""))
                       if st.action == "evaluate" or st.step else ("", ""))
        handed = (getattr(self, "handed", None) or {}).get("candidate") or {}
        if st.step and not commit and handed.get("commit"):
            # Steps after a workflow that handed them its verified candidate read it.
            commit, cid = str(handed["commit"]), str(handed.get("candidate_id") or "")
        if st.action == "evaluate" and not commit and any(
                s_.action == "build" for s_ in self.spec.states.values()):
            # Nothing names the version this loop built to evaluate: never
            # the working copy at its base in its place (candidate
            # identity). A report's evaluation reads the report.
            self._blocker("tool_defect", f"Haskap defect: the '{name}' evaluation has no version "
                                         "to evaluate (no current commit is recorded); nothing "
                                         "was evaluated")
            return
        res = await self._call(name, st, agent=st.agent, schema=schema, assignment=assignment,
                               images=images, commit=commit, candidate_id=cid,
                               cad_review=cad_review)
        self._attempt(agent=st.agent, model=res.model, route=res.route, state=name, commit=commit,
                      strategy=schema, outcome="answered" if res.output else "failed",
                      why="" if res.output else (res.error or "no usable answer"),
                      refs=[self._ref(str(ARTIFACTS / f"{name}-{self.iteration}.json"))])
        if res.output is None:
            return
        out = res.output.model_dump(mode="json")
        self._artifact(f"{name}-{self.iteration}-{self._visit(name)}.json",
                       {"agent": st.agent, "model": res.model, "route": res.route,
                        "commit": commit, "candidate_id": cid, "output": out})
        self._proposals(res, out.get("completion"))
        handler = getattr(self, f"_took_{schema}", None)
        if handler is not None:
            handler(name, st, res, out)

    # The evaluate action: measures the rubric's mechanical criteria once per candidate,
    # takes screenshots for an interface rubric (without any, nothing is scored:
    # thresholds_met and confirmed are set false and no call is made), then makes the
    # Evaluator's call.
    async def _a_evaluate(self, name: str, st: loopspec.State) -> None:
        cur = (self.doc["artifacts"].get("current") or {}).get("candidate_id", "")
        if self._rubric() and self.facts.get("mechanical_for") != cur:
            await self._mechanical_criteria(name)
            self.facts["mechanical_for"] = cur
        images: list[str] = []
        if (self._rubric() or {}).get("artifact") == "ui":
            # An interface is judged from Haskap's screenshots of it, never from
            # the producer's description; without them there is nothing to score.
            images = await asyncio.to_thread(self._screenshots, name)
            if not images:
                self.facts["thresholds_met"] = False
                self.facts["confirmed"] = False
                return
        await self._a_call(name, st, images=images)

    # The model families whose work an Evaluator judges and so may not share: every
    # candidate's builder, every non-evaluator agent in the attempts, and every family that
    # authored a build in self.builds (builder chain, helpers, Documentation).
    # Returns: the family names, sorted.
    # Errors: lets model_family raise (it is pure); a family that cannot be named is never
    #   dropped from the set (which would let a same-family Evaluator through), so an
    #   unnameable producer fails the evaluate step closed rather than open.
    def _producer_families(self) -> tuple[str, ...]:
        from harness.review.families import model_family

        models = {c.get("model") for c in self.doc.get("candidates") or ()}
        models |= {a.get("model") for a in self.doc.get("attempts") or ()
                   if a.get("agent") and (self.phase.roles.get(a["agent"]) or AgentRef("", "", "")).role
                   != "evaluator"}
        fams = {f for f in (model_family(m) for m in models if m) if f}
        # Every family whose work is in a candidate this run built: its
        # builder's chain, its helpers', and the Documentation role's Markdown
        # (``BuildResult.authoring_families``).
        for o in self.builds.values():
            b = getattr(o, "build", None)
            if b is not None:
                fams |= {f for f in getattr(b, "authoring_families", ()) if f}
        return tuple(sorted(fams))

    # Takes screenshots of the current version for an Evaluator scoring an interface: the
    # rubric's pages at its viewports (default 1280x800 and 390x844), with the app started
    # as the rubric's app says (launch.from_command), in the browser worker; each is scaled to a
    # "-sent" copy.
    # Returns: the sent copies' paths, at most inspection.MAX_IMAGES; [] when there is no
    #   current commit. A start or capture failure opens an environment blocker (a capture
    #   failure keeps the shots taken before it).
    # Side effects: starts and closes a browser session; writes loop/screenshots/.
    def _screenshots(self, name: str) -> list[str]:
        from harness.specialists import browser, inspection, launch

        rub = self._rubric()
        cur = self.doc["artifacts"].get("current") or {}
        if not cur.get("commit"):
            return []
        app = rub.get("app") if isinstance(rub.get("app"), dict) else {}
        pages = list(rub.get("pages") or [app.get("path") or "/"])
        viewports = [tuple(v) for v in rub.get("viewports") or [(1280, 800), (390, 844)]]
        art = self.run_dir / "loop" / "screenshots" / f"{cur.get('candidate_id', 'c')}-{self._visit(name)}"
        out: list[str] = []
        try:
            s = browser.session(self._tree_at(cur["commit"]), art, launch.from_command(app),
                                seconds=300, scale=inspection.CAPTURE_SCALE)
        except browser.BrowserError as exc:
            self._blocker("environment", f"the interface could not be started for screenshots: {exc}")
            return []
        try:
            for w, h in viewports:
                for page in pages:
                    s.request({"op": "viewport", "width": int(w), "height": int(h)})
                    s.request({"op": "goto", "path": page})
                    r = s.request({"op": "screenshot", "name": f"{w}x{h}-{len(out)}",
                                   "full_page": True, "scale": "css"})
                    shot = (r.get("screenshot") or {}).get("path")
                    if shot:
                        sent = Path(shot).with_name(Path(shot).stem + "-sent.png")
                        inspection.scaled_copy(Path(shot), sent, inspection.fit(
                            inspection.size_of(Path(shot)), inspection.OVERVIEW_EDGE))
                        out.append(str(sent))
        except Exception as exc:  # noqa: BLE001 - recorded as the blocker it is
            self._blocker("environment", f"screenshots failed: {exc}")
        finally:
            with contextlib.suppress(Exception):
                s.close()
        return out[:inspection.MAX_IMAGES]

    # ---- answers by schema

    # Adds the decomposed questions, at most the questions bound (default 6), to the ledger
    # and the facts; the ones added become the open questions. A cut is recorded as a
    # decision.
    def _took_QuestionsOut(self, name, st, res, out) -> None:
        cap = int(self.doc["bounds"]["limits"].get("questions", 6))
        qs = out.get("questions") or []
        kept = []
        for i, q in enumerate(qs[:cap], 1):
            qid = q.get("id") or f"Q{i}"
            if ledger.add(self.doc["ledger"], ledger.item(qid, q.get("question", ""), "question",
                                                           source="decompose")):
                kept.append({"id": qid, "question": q.get("question", ""),
                             "done_when": q.get("done_when", "")})
        self.facts["questions"] = (self.facts.get("questions") or []) + kept
        self.facts["open_questions"] = [q["id"] for q in kept]
        if len(qs) > cap:
            self.doc.setdefault("decisions", []).append({
                "id": f"D{len(self.doc.get('decisions', [])) + 1}",
                "what": f"kept {cap} of {len(qs)} questions", "why": "the question bound",
                "by": "haskap", "version": self.version + 1, "refs": []})

    # Replaces the milestones with the proposed ones, each open.
    def _took_MilestonesOut(self, name, st, res, out) -> None:
        ms = []
        for m in out.get("milestones") or []:
            ms.append({"id": m["id"], "title": m.get("title", ""),
                       "requirement_ids": list(m.get("requirement_ids") or []),
                       "done_when": m.get("done_when", ""), "status": "open"})
        self.doc["milestones"] = ms
        self.facts["proposed_milestones"] = [m["id"] for m in ms]

    # Keeps the proposed preregistration as a draft (facts and an artifact), drops the
    # earlier critique and keeps Haskap's own design issues (science.design_issues: a chosen
    # stage without its content, a comparison of conditions that do not exist), which the
    # critique then carries as blocking.
    def _took_PreregistrationOut(self, name, st, res, out) -> None:
        self.facts["prereg"] = out
        self.facts.pop("critique", None)
        self.facts["design_issues"] = science.design_issues(
            out, background=bool(self.handed.get("report")))
        self._artifact("preregistration.draft.json", out)

    # Keeps the critique with Haskap's design issues added as blocking (D1, D2, ...); an
    # accept with a blocking issue counts as revise, and an accept counts as progress.
    def _took_CritiqueOut(self, name, st, res, out) -> None:
        own = [{"id": f"D{i}", "severity": "blocking", "detail": f"Haskap's design check: {t}"}
               for i, t in enumerate(self.facts.get("design_issues") or (), 1)]
        issues = [*(out.get("issues") or []), *own]
        blocking = [i for i in issues if i.get("severity") == "blocking"]
        verdict = out.get("verdict")
        if verdict == "accept" and blocking:
            verdict = "revise"
        self.facts["critique"] = {"verdict": verdict, "issues": issues,
                                  "by": f"evaluator:{st.agent}@{res.model}"}
        if verdict == "accept":
            self._progress("design accepted by the critic")

    # Keeps the report's sections.
    def _took_ReportOut(self, name, st, res, out) -> None:
        self.facts["report"] = out.get("sections") or []

    # Records the Evaluator's support verdict on each known claim; unknown claim ids are
    # ignored.
    def _took_SupportOut(self, name, st, res, out) -> None:
        claims = self.facts.get("claims") or {}
        for v in out.get("claims") or []:
            c = claims.get(v.get("claim_id"))
            if c is not None:
                c["support"] = v.get("verdict")
                c["support_by"] = f"evaluator:{st.agent}@{res.model}"

    # Keeps the Evaluator's interpretation and marks the results interpreted.
    def _took_InterpretationOut(self, name, st, res, out) -> None:
        self.facts["interpretation"] = out
        self.facts["interpretation_by"] = f"evaluator:{st.agent}@{res.model}"
        self.facts["interpreted"] = True

    # Applies an Evaluator's rubric scores; mechanical criteria take Haskap's measured
    # value. Sets thresholds_met (every threshold met, no generic flags) and confirmed (a
    # second, separate evaluation call met them on the same version; not the same
    # conversation when both recorded one). Opens findings for unmet criteria. The version
    # becomes the best when there is none, or when it keeps every threshold the best met and
    # its weighted score beats the best's by more than RUBRIC_MARGIN. Each rubric item
    # R-<id> is verified or failed on the current commit.
    def _took_EvaluationOut(self, name, st, res, out) -> None:
        rubric = self.facts.get("rubric") or {}
        crit = rubric.get("criteria") or []
        scores = {c["id"]: float(c.get("score", 0)) for c in out.get("criteria") or []}
        for cid, val in (self.facts.get("mechanical") or {}).items():
            scores[cid] = val          # measured, never the evaluator's say
        current = (self.doc["artifacts"].get("current") or {}).get("candidate_id", "")
        prior = self.facts.get("last_eval") or {}
        met_now = all(scores.get(c["id"], -1) >= float(c.get("threshold", 0)) for c in crit) \
            and not out.get("generic_flags")
        # Confirmed: a second, separate evaluation call (another state visit,
        # always recorded) met every threshold on the same version; when both
        # calls recorded their conversation, not the same conversation.
        call = f"{name}#{self._visit(name)}#{self.iteration}"
        separate = prior.get("call") != call and not (
            prior.get("conversation") and res.conversation_id
            and prior.get("conversation") == res.conversation_id)
        self.facts["confirmed"] = bool(met_now and prior.get("met")
                                       and prior.get("candidate_id") == current and separate)
        if self.facts["confirmed"]:
            # The one record of a confirmation: the loop's guard, the version
            # the final judge judges and the gate's efficacy all read it.
            self.facts["confirmed_candidate"] = current
            self.facts.setdefault("confirmed_ids", [])
            if current not in self.facts["confirmed_ids"]:
                self.facts["confirmed_ids"].append(current)
        self.facts["thresholds_met"] = met_now
        self.facts["last_eval"] = {"met": met_now, "candidate_id": current, "call": call,
                                   "conversation": res.conversation_id, "scores": scores}
        hist = self.facts.setdefault("rubric_scores", {})
        hist.setdefault(current, []).append(scores)
        for f in detectors.rubric_unmet(scores, crit, out.get("generic_flags") or []):
            # About this version, and named by the ledger's rubric items.
            self._finding(detectors.Finding(f.detector, tuple(f"R-{x}" for x in f.requirement_ids),
                                            f.detail, f.refs, f.blocking),
                          agent=st.agent, candidate_id=current)
        by = f"evaluator:{st.agent}@{res.model}"
        weighted = _weighted(scores, crit)
        best = self.doc["artifacts"].get("best") or {}
        best_scores = best.get("score") or {}
        keeps = all(scores.get(c["id"], -1) >= float(c.get("threshold", 0))
                    for c in crit if best_scores.get(c["id"], -1) >= float(c.get("threshold", 0)))
        if current and (not best or (keeps and weighted > _weighted(best_scores, crit)
                                     + RUBRIC_MARGIN)):
            b = self._candidate_row(current)
            self.doc["artifacts"]["best"] = {**b, "score": scores, "weighted": weighted,
                                             "verified_by": by}
            self._progress(f"best version is now {current} ({weighted:.2f})")
        for c in crit:
            rid = f"R-{c['id']}"
            with contextlib.suppress(ledger.LedgerError):
                if scores.get(c["id"], -1) >= float(c.get("threshold", 0)):
                    self._verify(rid, "haskap:measure" if c.get("check") == "mechanical" else by,
                                 [self._ref(f"loop/artifacts/{name}-{self.iteration}-{self._visit(name)}.json",
                                            c["id"])], commit=self._current_commit())
                else:
                    self._fail(rid, "haskap:measure" if c.get("check") == "mechanical" else by,
                               [self._ref(f"loop/artifacts/{name}-{self.iteration}-{self._visit(name)}.json",
                                          c["id"])], commit=self._current_commit())

    # ---- fanout

    # The fanout action: one helper call per question in the list the state names (gap, open
    # or parent questions), at most the concurrency bound and the admitted batch at once.
    # Claims, unresolved notes, sources tried and attempts are kept; a call without a usable
    # answer is skipped. A claim the question already holds (_same_claim: the same claim,
    # source and quotation) is not a new claim: the earlier one keeps it as "found_again"
    # (who and with which model), so a follow-up round that finds nothing new makes no
    # progress and the report and hand-off list each finding once.
    async def _a_fanout(self, name: str, st: loopspec.State) -> None:
        over = st.over
        ids = list(self.facts.get("gaps") if over == "gap_questions" else
                   self.facts.get("open_questions") if over == "open_questions" else
                   self.facts.get("parents") or [])
        qs = {q["id"]: q for q in self.facts.get("questions") or []}
        sem = asyncio.Semaphore(int(self.doc["bounds"]["limits"]["concurrency"]))
        tried = self.facts.setdefault("tried_sources", {})

        # One question's helper call, given the sources already tried.
        # Returns: (question id, CallResult).
        async def one(i: int, qid: str):
            q = qs.get(qid, {"id": qid, "question": qid})
            assignment = (f"{st.assignment}\n\nQuestion {qid}: {q['question']}\n"
                          f"Answered when: {q.get('done_when') or 'a verified source supports it'}"
                          f"\n\n{CITING}")
            if tried.get(qid):
                assignment += "\nSources already tried: " + ", ".join(tried[qid][:12])
            async with sem:
                return qid, await self._call(name, st, agent=st.agent, schema=st.schema_,
                                             assignment=assignment, index=i, kind="helper")

        results = []
        with self._admitted(st.agent, min(len(ids), int(self.doc["bounds"]["limits"]["concurrency"]))) as k:
            sem = asyncio.Semaphore(max(1, k))
            results = await asyncio.gather(*(one(i, q) for i, q in enumerate(ids)))
        claims = self.facts.setdefault("claims", {})
        for qid, res in results:
            if res.output is None:
                continue
            out = res.output.model_dump(mode="json")
            self._proposals(res, out.get("completion"))
            for c in out.get("claims") or []:
                q_ = c.get("question_id") or qid
                tried.setdefault(qid, []).append(c.get("source_id", ""))
                known = next((x for x in claims.values() if x["question_id"] == q_
                              and _same_claim(x, c)), None)
                if known is not None:
                    known.setdefault("found_again", []).append({"by": st.agent, "model": res.model,
                                                                "state": name})
                    continue
                cid = f"{q_}-{sum(1 for x in claims.values() if x['question_id'] == q_) + 1}"
                claims[cid] = {"id": cid, "question_id": c.get("question_id") or qid,
                               "claim": c.get("claim", ""), "source_id": c.get("source_id", ""),
                               "quote": c.get("quote", ""), "kind": c.get("kind", "source_finding"),
                               "uncertainty": c.get("uncertainty", ""), "by": st.agent,
                               "model": res.model, "verified": None}
            for u in out.get("unresolved") or []:
                self.facts.setdefault("unresolved_notes", {}).setdefault(qid, []).append(u)
            self._attempt(agent=st.agent, model=res.model, route=res.route, state=name,
                          strategy=f"question {qid}", outcome="answered",
                          why="", refs=[f"question:{qid}"])

    # ---- builds

    # The files of commit, exported once under loop/trees/ (first 16 characters) and reused;
    # the repository itself for no commit.
    # Errors: through git_ops.export_tree.
    def _tree_at(self, commit: str) -> Path:
        dest = self.run_dir / "loop" / "trees" / (commit[:16] or "head")
        if dest.exists():
            return dest
        if not commit:
            return self.repo
        from harness.runtime import git_ops

        git_dir = self.repo / ".git" if (self.repo / ".git").exists() else self.repo
        git_ops.export_tree(git_dir, commit, dest)
        return dest

    # The tree id commit holds (tree_binding.tree_of); "" for no commit or an unreadable
    # one. "" means unknown: never the same tree as another (tree_binding.same).
    def _tree_sha(self, commit: str) -> str:
        from harness.review import tree_binding

        return tree_binding.tree_of(self.repo, commit) if commit else ""

    # The current candidate's commit, or "".
    def _current_commit(self) -> str:
        return (self.doc["artifacts"].get("current") or {}).get("commit", "")

    # The id, commit, agent, model and route of candidate cid from the state's candidates
    # ({candidate_id} alone when it is not there).
    def _candidate_row(self, cid: str) -> dict:
        for c in self.doc.get("candidates") or ():
            if c["candidate_id"] == cid:
                return {k: c.get(k) for k in ("candidate_id", "commit", "agent", "model", "route")}
        return {"candidate_id": cid}

    # Collects the open next actions for build state name.
    # Returns: (requirement ids, finding ids, the brief lines), without duplicates.
    def _repair_focus(self, name: str) -> tuple[list[str], list[str], str]:
        lg = self.doc["ledger"]
        acts = [n for n in lg["next_actions"] if n.get("open", True) and n["state"] == name]
        ids, fids = [], []
        for n in acts:
            ids += [r for r in n["requirement_ids"] if r not in ids]
            fids += [f for f in n["from_findings"] if f not in fids]
        brief = "\n".join(f"- {n['brief']}" for n in acts)
        return ids, fids, brief

    # The build action. The state the handoff contract names takes the handed candidate
    # instead (_adopt_candidate, once). Otherwise a repair (open next actions for this
    # state) uses one builder and adds one repair to each item it targets; else every
    # builder of the role builds (spread over the parents for an improvement). The base is
    # the current candidate for a repair or a continuing session, else the best
    # (facts.base_is_best), else the loop's base. An attempt whose inputs fingerprint
    # repeats a failed attempt with no progress since is not made (repeat_no_change finding,
    # repeat_blocked set). A build the journal shows finished is taken up; else its request
    # bound is reserved and it builds under the next build number (given back on a usage
    # limit). In a candidate loop, a commit with the same tree as its base counts as an
    # abstention (_no_change); an abstaining builder is sent back once (not an agent step's
    # builder that disputes, with a reason, what sent back a version Haskap's CAD check judged:
    # steps.disputes_check), and in a report loop a
    # second abstention opens a tool_defect blocker. Each commit becomes a candidate (_took_build), with its
    # structured answer asked when the state has a schema.
    # Errors: _BoundStop, LoopDefect and usage-limit stops through the build calls.
    # Side effects: facts.built is the number of commits; repair_requested records.
    async def _a_build(self, name: str, st: loopspec.State) -> None:
        if self._adopts(name):
            self._adopt_candidate(name, st)
            return
        ref = self.phase.roles.get(st.agent) or AgentRef(st.agent, st.agent, "builder")
        ids, fids, findings = self._repair_focus(name)
        arts = self.doc["artifacts"]
        repair = bool(ids)
        if repair:
            reps = self.doc["bounds"]["used"]["repairs"]
            for r in ids:
                reps[r] = int(reps.get(r, 0)) + 1
            self._record(events.RepairRequested(
                ticket_id=self.tid, iteration=self.iteration, attempt=max(reps[r] for r in ids),
                requirement_ids=ids, finding_ids=fids, agent=self._label(st.agent)))
        parents = list(self.facts.get("parent_commits") or [])
        n = max(1, ref.builders) if not repair else 1
        # A repair, or a step that continues the same work, starts from the
        # current candidate; an increment from the last verified one (``base``);
        # a revision from the best version.
        base_default = (arts.get("current") or {}).get("commit") if repair or (
            st.session == "continue" and (arts.get("current") or {}).get("commit")) else \
            ((arts.get("best") or {}).get("commit") if self.facts.get("base_is_best") else None) \
            or (arts.get("base") or {}).get("commit", "")
        ms_now = self._current_milestone()
        focus = ids or (list(ms_now.get("requirement_ids") or []) if ms_now else []) \
            or list(self.facts.get("focus") or []) or ledger.unmet(self.doc["ledger"])
        self.facts["focus"] = focus
        assignment = self._assignment(name, st)
        if findings:
            assignment += "\n\nSPECIFIC UNMET ITEMS (with the evidence Haskap recorded):\n" + findings
        bases = [parents[i % len(parents)] if parents else base_default for i in range(n)]
        self.facts["candidates"] = []
        sem = asyncio.Semaphore(int(self.doc["bounds"]["limits"]["concurrency"]))
        self.facts["repeat_blocked"] = False

        # One builder's build from base (note: the send-back text when sent back).
        # Returns: the BuildOutcome (taken up from the journal when it finished), or None
        #   when the attempt is not made because it repeats a failed one.
        async def one(i: int, base: str, note: str = "") -> BuildOutcome | None:
            strategy = (f"improve parent {base[:10]}" if parents else
                        "repair" if repair else "increment")
            # What the attempt is given, not how it is worded: the base's tree,
            # the items in focus, the strategy, and what the Evaluator and
            # Haskap said since (a critique's issues, findings, scores, a
            # send-back): finding ids and commit ids change with every attempt;
            # what they say does not.
            fp = detectors.inputs_fingerprint(
                assignment=f"{name}:{st.assignment}:{(self._current_milestone() or {}).get('id', '')}:"
                           f"{self._feedback(findings + note)}",
                base_tree=self._tree_sha(base), base_commit=base, focus=focus,
                strategy=strategy.split(" ")[0], agent=f"{st.agent}#{i}", model="")
            self.facts["inputs_fingerprint"] = fp
            earlier = detectors.repeat_no_change(
                self.doc.get("attempts") or [], inputs=fp,
                evidence_since=self._evidence_since_last_failed(fp))
            if earlier is not None:
                f = detectors.Finding("repeat_no_change", tuple(focus),
                                      f"Not attempted: the same inputs as attempt {earlier['id']}, "
                                      "which failed, with no new evidence since")
                self._finding(f, agent=st.agent)
                self.facts["repeat_blocked"] = True
                self._attempt(agent=st.agent, state=name, inputs_fingerprint=fp, strategy=strategy,
                              outcome="abandoned", why=f"repeats {earlier['id']}", refs=[])
                return None
            oid = self._op(name, "build_commit", {"i": i, "base": base, "f": _sha(findings + note)})
            done = self.journal.take_up(oid)
            if done is not None:
                took = BuildOutcome(**{k: v for k, v in done.items()
                                       if k in BuildOutcome.__dataclass_fields__ and k != "build"})
                if took.commit and self.journal.by_earlier_run(oid):
                    # Built by the run this one resumes: its worktree went with that run
                    # (worktrees_removed); the commit's tree, exported here, is what the
                    # later checks of this candidate run on.
                    took.worktree = str(self._tree_at(took.commit))
                    self._bind_took_build(took)
                return took
            started = self.journal.interrupted(oid)
            if started is not None and started.get("candidate_id"):
                pass  # no effect: an interrupted build is simply built again below
            with self._metered(st.agent, oid):
                label = self._label(st.agent, i)
                a = self._assignment_of(assignment + (f"\n\n{note}" if note else ""), name, st)
                text, given = self.brief(a, agent=label, role=ref.role, kind="brief",
                                         reason=self._session_reason(name, st, repair=repair),
                                         from_conversation=self.facts.get("last_build_conversation", ""))
                self.journal.start(oid, "build_commit", agent=st.agent, state=name, base=base,
                                   role=ref.role, label=label, blueprint=self.phase.blueprint)
                # Its build number: one a pause handed to this resume, else the
                # next (harness.record.rounds).
                serial = round_numbers.take_serial(self.facts)
                try:
                    async with sem:
                        with self._active(label, ref.role, a):
                            out = await self.agents.build(BuildRequest(
                                agent=st.agent, builder_index=i + self._writer_index(st),
                                base_ref=base or "", findings=findings,
                                brief=text, state=name, iteration=self.iteration, serial=serial,
                                documentation=self._not_documented(st),
                                slot=label if st.step else "", needs=tuple(st.needs),
                                entry=st.entry, entry_point=st.entry_point))
                except BaseException as exc:
                    if _is_limit(exc) or _is_person_pause(exc):
                        # Paused: the resume builds this round again, under its number.
                        round_numbers.give_back(self.facts, serial)
                    raise
            self._supplied(label, ref.role, out.candidate_id, given)
            self.facts["last_build_conversation"] = out.candidate_id
            rec = {k: getattr(out, k) for k in BuildOutcome.__dataclass_fields__ if k != "build"}
            rec["files"] = list(out.files)
            self.journal.finish(oid, rec)
            self.builds[out.candidate_id] = out
            out.__dict__["_fp"] = fp
            out.__dict__["_strategy"] = strategy
            out.__dict__["_parent"] = base
            return out

        with self._admitted(st.agent, min(len(bases), int(self.doc["bounds"]["limits"]["concurrency"]))) as k:
            sem = asyncio.Semaphore(max(1, k))
            outs = list(await asyncio.gather(*(one(i, b) for i, b in enumerate(bases))))
            for o in outs:
                self._no_change(o)
            # A builder that abstained, committing nothing, is sent back once
            # with what to commit and why; it is not a failed attempt. An agent
            # step's builder that disputes, with its reason, what sent its work back
            # is not: its first dispute goes to the decider (steps.after).
            back = [i for i, o in enumerate(outs) if o is not None and not o.commit
                    and o.abstain_reason and not o.harness_fault
                    and not (st.step and (steps.disputes_check(self, o.abstain_reason, name)
                                          or steps.stands_by(self, name, o.abstain_reason)))]
            for i in back:
                o = outs[i]
                self._attempt(agent=st.agent, model=o.model, route=o.route, state=name,
                              inputs_fingerprint=o.__dict__.get("_fp", ""), outcome="abstained",
                              why=o.abstain_reason[:300], refs=[])
                self._record(events.RepairRequested(
                    ticket_id=self.tid, iteration=self.iteration, attempt=1,
                    requirement_ids=list(focus), finding_ids=list(fids), agent=self._label(st.agent, i)))
            if back:
                again = await asyncio.gather(*(one(i, bases[i], self._send_back(name, st, outs[i]))
                                               for i in back))
                for i, o in zip(back, again, strict=True):
                    self._no_change(o)
                    if o is not None and not o.commit:
                        # Failed with the inputs it was first given: a later visit
                        # with the same inputs is a repeat.
                        o.__dict__["_fp"] = outs[i].__dict__.get("_fp", "")
                        if o.abstain_reason and not self.phase.produces_candidate:
                            # A report loop's builder that will not record its
                            # research code: the brief and the task conflict.
                            self._blocker("tool_defect",
                                          f"the builder would not commit the '{name}' step's work, "
                                          f"sent back once: {o.abstain_reason[:300]}", run_output=True)
                    outs[i] = o
        self.facts["built"] = sum(1 for o in outs if o is not None and o.commit)
        for out in outs:
            if out is None:
                continue
            if not out.commit:
                if out.harness_fault:
                    self._blocker("tool_defect", f"Haskap defect: {out.harness_fault}")
                elif st.step and out.abstain_reason:
                    # An agent step's reason for committing nothing (a dispute of Haskap's
                    # CAD check, steps.after).
                    self.facts.setdefault("abstained", {})[st.step] = out.abstain_reason[:1200]
                self._attempt(agent=st.agent, model=out.model, route=out.route, state=name,
                              inputs_fingerprint=out.__dict__.get("_fp", ""),
                              outcome="failed",
                              why=out.error or (f"abstained: {out.abstain_reason[:200]}"
                                                if out.abstain_reason else "no candidate"), refs=[])
                continue
            self.builds[out.candidate_id] = out
            self._took_build(name, st, out)
            if st.schema_:
                await self._build_output(name, st, out)

    # Returns where an agent step's builder is among the phase's writing steps (its builder
    # index: each writing step builds in its own slot); 0 for any other build state.
    def _writer_index(self, st: loopspec.State) -> int:
        if not st.step:
            return 0
        writers = [k for k, r in self.phase.roles.items() if r.role == "builder"]
        return writers.index(st.agent) if st.agent in writers else 0

    # Tells whether build state name takes the handed candidate instead of building: it is
    # the contract's "into" state for the candidate, one was handed, and none is adopted
    # yet.
    def _adopts(self, name: str) -> bool:
        into = next((a.get("into") for a in self.handed.get("artifacts") or ()
                     if a.get("artifact") == "candidate"), None)
        return bool(into == name and self.handed.get("candidate") and not self.facts.get("adopted"))

    # Rebuilds a BuildOutcome for a candidate this loop did not build (the handed one or a
    # saved row), as the judge and measurements read it: its commit, its change from the
    # run's base read by git_ops.diff_between (the reading publishing re-reads and
    # compares), an exported tree, and its real branch. The branch is the recorded one when
    # it is a harness candidate branch name; else the branch the build that made it recorded
    # (in this run or its lineage) while that branch still points at this commit, then
    # recorded as candidate_taken_up; else the candidate id.
    # Errors: LoopDefect when the diff cannot be read (never judged as an empty change).
    def _outcome_of(self, c: Mapping) -> BuildOutcome:
        from harness.runtime import git_ops

        run_base = (self.doc["artifacts"].get("base") or {}).get("run_base") or self._base_commit()
        # The one reading of a committed change (``git_ops.diff_between``):
        # the patch the reviewers read is the one whose hash approval checks.
        try:
            diff = git_ops.diff_between(self.repo, run_base, c["commit"])
        except git_ops.GitError as exc:
            # Never judged, reviewed or dependency-checked as an empty change.
            raise LoopDefect(f"the change of {c['candidate_id']} ({c['commit'][:12]}) from the "
                             f"run's base could not be read: {str(exc)[:200]}") from None
        patch, files = diff.patch, diff.files
        # Its real branch: the one the build that made it made, in this run or
        # one it continues, while that branch still holds this commit. Its gate
        # names that branch, and approval reads and pushes from it (never a
        # candidate id that is no branch).
        from harness.record import taken_up_candidate
        from harness.review import tree_binding

        branch, found = str(c.get("branch") or ""), None
        if not taken_up_candidate.is_branch(branch):
            found = taken_up_candidate.built_by(self._dirs(), c["candidate_id"], c["commit"])
            if found and tree_binding.commit_of(
                    self.repo, f"refs/heads/{found['branch']}") == c["commit"]:
                branch = found["branch"]
            else:
                found = None
        out = BuildOutcome(candidate_id=c["candidate_id"], commit=c["commit"],
                           branch=branch or c["candidate_id"],
                           worktree=str(self._tree_at(c["commit"])), patch=patch, files=files,
                           delta_files=(), tests_passed=c.get("tests_passed"),
                           agent=str(c.get("agent") or ""), model=str(c.get("model") or ""),
                           route=str(c.get("route") or ""), round=int(c.get("round") or 0))
        if found is not None:
            self._taken_up_candidate(out, found, run_base, diff)
        return out

    # Returns: recorded (what a taken-up candidate's build recorded, taken_up_candidate.RECORDED)
    #   with its efficacy result decided again when the build decided it under another rule or
    #   with other inputs (efficacy.rule_of) and the changed files decide it without running
    #   anything (efficacy.without_running), such as a documentation task's candidate that
    #   changed only documentation. A result only the suite can decide stays as the build
    #   measured it: this loop has no build of the candidate to run its suite in.
    def _efficacy_now(self, recorded: dict, out: BuildOutcome, builder_id: str) -> dict:
        from harness.agents.sdk_stages import _docs_builder
        from harness.decide import efficacy

        if not recorded.get("efficacy_outcome"):
            return recorded
        command = str(getattr(self.config, "test_command", "") or "")
        doc_task = efficacy.documentation_task(self.ticket, docs_agent=_docs_builder(builder_id))
        rule = efficacy.rule_of(documentation=doc_task, test_command=command)
        if recorded.get("efficacy_rule") == rule:
            return recorded
        now = efficacy.without_running(out.files, test_command=command, documentation=doc_task)
        if now is None:
            return recorded
        return {**recorded, "efficacy_outcome": now.outcome, "efficacy_detail": now.reason,
                "efficacy_already_failing": [], "efficacy_rule": rule}

    # Records candidate_taken_up for a build this loop took up from its journal, made by the
    # run it resumes: its gate names the branch that build made, and integrity and approval
    # read the candidate from this record, as for a saved row (_outcome_of). Nothing when the
    # branch no longer holds the commit or the change cannot be read: then nothing approves it.
    def _bind_took_build(self, took: BuildOutcome) -> None:
        from harness.record import taken_up_candidate
        from harness.review import tree_binding
        from harness.runtime import git_ops

        if not taken_up_candidate.is_branch(took.branch) or tree_binding.commit_of(
                self.repo, f"refs/heads/{took.branch}") != took.commit:
            return
        found = taken_up_candidate.built_by(self._dirs(), took.candidate_id, took.commit)
        if found is None or found["branch"] != took.branch:
            return
        run_base = (self.doc["artifacts"].get("base") or {}).get("run_base") or self._base_commit()
        try:
            diff = git_ops.diff_between(self.repo, run_base, took.commit)
        except git_ops.GitError:
            return
        self._taken_up_candidate(took, found, run_base, diff)

    # Records candidate_taken_up before the candidate's gate, for a candidate this run
    # judges without building it: where it was built, its branch, commit and tree, and the
    # sha256 of its diff from the run's base (diff.sha256, as publishing re-reads and
    # compares it).
    def _taken_up_candidate(self, out: BuildOutcome, found: Mapping, run_base: str,
                            diff) -> None:
        from harness.review import tree_binding

        self._record(events.CandidateTakenUp(
            ticket_id=self.tid, round=out.round or self.iteration, candidate_id=out.candidate_id,
            branch=out.branch, commit=out.commit, tree=tree_binding.tree_of(self.repo, out.commit),
            diff_sha256=diff.sha256,
            base_sha=run_base, built_in=str(found.get("built_in") or ""),
            build_candidate_id=str(found.get("build_candidate_id") or ""),
            builder_id=str(found.get("builder_id") or ""),
            model=out.model or str(found.get("model") or ""),
            family=str(found.get("family") or ""), files=list(out.files),
            lines_changed=diff.lines_changed,
            tests_passed=out.tests_passed))

    # Takes the handed candidate as this loop's first version without rebuilding it: it goes
    # through _took_build like a build, its row and attempt name where it came from and its
    # lineage, and it is measured, scored and judged here afresh.
    # Errors: LoopDefect when its commit is not in the run's repository or its diff cannot
    #   be read.
    def _adopt_candidate(self, name: str, st: loopspec.State) -> None:
        c = dict(self.handed["candidate"])
        frm = self.handed.get("from") or {}
        if not self.agents.has_commit(c["commit"]):
            raise LoopDefect(f"the handed candidate {c['candidate_id']} ({c['commit'][:12]}) is not "
                             "in the run's repository")
        out = self._outcome_of(c)
        self.facts["candidates"] = []
        self.facts["built"] = 1
        self.facts["adopted"] = c["candidate_id"]
        self.facts["repeat_blocked"] = False
        out.__dict__["_strategy"] = "adopted"
        out.__dict__["_parent"] = str(c.get("parent") or "")
        self.builds[out.candidate_id] = out
        self._took_build(name, st, out)
        row = next(r for r in self.doc["candidates"] if r["candidate_id"] == out.candidate_id)
        row.update(agent=c.get("agent") or row["agent"], adopted_from={
            "phase": frm.get("index"), "blueprint": frm.get("blueprint", ""),
            "candidate_id": c["candidate_id"], "commit": c["commit"]},
            lineage=list(c.get("lineage") or ()))
        for a in reversed(self.doc.get("attempts") or []):
            if a.get("candidate_id") == out.candidate_id:
                a.update(agent=c.get("agent") or a.get("agent"), strategy="adopted",
                         why=f"handed on by {frm.get('name') or frm.get('blueprint', '')}")
                break
        self._progress(f"{out.candidate_id} adopted from {frm.get('name') or frm.get('blueprint', '')}")

    # Why the Documentation role does not run on this build state's commit ("" when it
    # runs): a report loop's research code (recorded and measured, never shipped) or a
    # tests-only build (repair.TESTS_ONLY).
    def _not_documented(self, st: loopspec.State) -> str:
        if not self.phase.produces_candidate:
            return "research record: not a change to ship"
        return repair.TESTS_ONLY.get(st.schema_, "")

    # In a candidate loop, turns a build whose commit holds the same tree as its base into
    # an abstention ("the commit changed nothing"): the commit is cleared, so the builder is
    # sent back once and nothing is scored. An unknown tree is never the same.
    def _no_change(self, out: BuildOutcome | None) -> None:
        if out is None or not out.commit or not self.phase.produces_candidate:
            return
        base = out.__dict__.get("_parent") or ""
        from harness.review import tree_binding

        if base and tree_binding.same(self._tree_sha(out.commit), self._tree_sha(base)):
            out.commit = ""
            out.abstain_reason = out.abstain_reason or "the commit changed nothing"

    # rid with why it is not done: its status, or "no evidence" when it is open or proposed
    # without evidence.
    def _why_unmet(self, rid: str) -> str:
        it = next((i for i in self.doc["ledger"]["items"] if i["id"] == rid), {})
        why = it.get("status") or "open"
        if it.get("status") in ("open", "proposed") and not it.get("evidence"):
            why = "no evidence"
        return f"{rid} ({why})"

    # Fingerprints what the Evaluator and Haskap said since the last attempt, as content:
    # the critique, the latest rubric scores, an assessment or interpretation, and the given
    # findings and send-back text compared as a set. Ids, commits and record references are
    # stripped: they change with every attempt while what they say may not.
    # Returns: the first 16 hex characters of the sha256.
    def _feedback(self, given: str = "") -> str:
        ids = re.compile(r"rec:[^\s\"',)]+|\bcandidate-[\w-]+|\b[0-9a-f]{7,64}\b|\b[AFB]\d+\b"
                         r"|v\d{6}")
        f = self.facts
        crit = f.get("critique") or {}
        body = {"critique": [crit.get("verdict"),
                             [[i.get("severity"), i.get("detail")] for i in crit.get("issues") or []]],
                "scores": (f.get("last_eval") or {}).get("scores"),
                "assessment": (f.get("assessment") or {}).get("claims"),
                "interpretation": (f.get("interpretation") or {}).get("hypotheses"),
                "given": sorted({ids.sub("", x).strip(" -") for x in re.split(r";\s|\n", given)
                                 if x.strip(" -")})}
        return _sha(ids.sub("", json.dumps(body, sort_keys=True, default=str)))[:16]

    # The one send-back message for a builder that committed nothing: what to commit and
    # why, worded for a report loop or a candidate loop.
    def _send_back(self, name: str, st: loopspec.State, out: BuildOutcome) -> str:
        said = out.abstain_reason.strip()[:400]
        if not self.phase.produces_candidate:
            return ("SENT BACK: you committed nothing (you said: " + repr(said) + "). In this run "
                    "your work is recorded only by committing it: commit the code of this step "
                    "in your working copy. That commit is the run's research record, which Haskap "
                    "freezes, measures and replicates; it is not a repository change to ship, and "
                    "nothing from this run is shipped. A task that says the repository stays "
                    "unchanged or that nothing is shipped means exactly that, never that nothing "
                    "is recorded. Do not keep the code elsewhere (such as $TMPDIR) and do not run "
                    "the study or any measurement yourself: Haskap measures, and an unrecorded "
                    "measurement is not evidence.")
        if steps.final_sent(self) is not None and not steps.final_sent(self):
            # Haskap's final checks (an independent reviewer's block among them) sent this
            # version back: they are addressed in this round, never disputed to a reviewer.
            return ("SENT BACK: you committed nothing (you said: " + repr(said) + "). Haskap's "
                    "final checks, which include the independent reviews, sent your last version "
                    "back; address each finding above with a new commit in this round. A test or "
                    "self-check that claims to cover a criterion (`# covers: ACn`) must check "
                    "what that criterion states, or drop the claim. A dispute is taken only when "
                    "the same reviewer blocks again: then say why, and the person decides.")
        return ("SENT BACK: you committed nothing (you said: " + repr(said) + "). This step "
                "needs its change committed in your working copy, for Haskap to check and "
                "measure. If you are sure no change can meet the assignment, say why in your "
                "answer again, and Haskap will stop and diagnose rather than retry.")

    # For a build state with a schema: asks the same agent, in a separate read-only call on
    # the commit it made, for the structured answer in the state's schema. No usable answer
    # counts as a schema failure and opens a finding; an answer naming files the commit does
    # not hold opens a finding. The answer is kept as an artifact, its claims proposed and
    # its handler applied.
    async def _build_output(self, name: str, st: loopspec.State, out: BuildOutcome) -> None:
        assignment = (f"You committed {out.commit[:12]} in the '{name}' step. Read it (your "
                      f"working directory is a read-only copy of that commit) and answer in the "
                      f"{st.schema_} form exactly what it holds: every command must exist in "
                      "it as written. You change nothing now.\n\n" + self._assignment(name, st))
        res = await self._call(name, st, agent=st.agent, schema=st.schema_, assignment=assignment,
                               index=1000, commit=out.commit, candidate_id=out.candidate_id)
        parsed = res.output
        if parsed is None:
            self.facts["schema_failures"] = int(self.facts.get("schema_failures") or 0) + 1
            self._finding(detectors.Finding(
                "unsupported_claim", tuple(self.facts.get("focus") or ()),
                f"{out.candidate_id}: no usable {st.schema_} answer about commit "
                f"{out.commit[:12]} ({res.error or 'it did not answer in the form'})"),
                agent=st.agent, candidate_id=out.candidate_id)
            return
        data = parsed.model_dump(mode="json")
        self._artifact(f"{name}-{self.iteration}-{self._visit(name)}.json",
                       {"agent": st.agent, "model": res.model, "candidate_id": out.candidate_id,
                        "commit": out.commit, "output": data})
        missing = self._named_files_missing(data, out.commit)
        if missing:
            # Said about the commit, and not in it: a finding the critic and
            # the record see (the measurement would fail on it).
            self._finding(detectors.Finding(
                "unsupported_claim", tuple(self.facts.get("focus") or ()),
                f"{out.candidate_id}: the {st.schema_} answer names "
                f"{', '.join(missing[:6])}, not in commit {out.commit[:12]}"),
                agent=st.agent, candidate_id=out.candidate_id)
        self._proposals(res, data.get("completion"))
        handler = getattr(self, f"_took_{st.schema_}", None)
        if handler is not None:
            handler(name, st, res, data)

    # Lists the files a structured answer runs (protocol condition and analysis argv, sh -c
    # scripts parsed with shlex) or names as a generated dataset's generator that commit
    # does not hold. Outputs, variables and plain words are not files (_argv_files).
    # Returns: the missing paths in order; [] for no commit.
    def _named_files_missing(self, data: Mapping, commit: str) -> list[str]:
        if not commit:
            return []
        tree = self._tree_at(commit)
        out: list[str] = []
        argvs = [c.get("argv") or [] for c in ((data.get("protocol") or {}).get("conditions") or [])]
        argvs.append(data.get("analysis_argv") or [])
        files = [f for argv in argvs for f in _argv_files(argv)]
        files += [_generator_file(d) for d in data.get("datasets") or []
                  if _dataset_kind(d) == "generated" and _generator_file(d)]
        for f in files:
            if not (tree / f).exists() and f not in out:
                out.append(f)
        return out

    # Why the candidate's own test suite is not a required check, or "": only for a
    # rubric-scored version whose test run collected nothing without a runner error.
    def _tests_not_required(self, out: BuildOutcome) -> str:
        b = getattr(out, "build", None)
        t = getattr(b, "test_results", None)
        if self._rubric() and t is not None and t.collected_nothing and not t.runner_error:
            return ("not required: the version has no tests of its own, and the protected rubric's "
                    "mechanical checks and the Evaluator verify it")
        return ""

    # For a rubric-scored version: its own tests, when they ran and failed, open a finding
    # (it is not verified, whatever it scores). When the build's efficacy check decided
    # nothing (unverified, could_not_run, new_code), records efficacy_exempted
    # (loop_measured) once per candidate.
    def _rubric_scored(self, out: BuildOutcome) -> None:
        b = getattr(out, "build", None)
        if b is None:
            return
        t = b.test_results
        if not t.collected_nothing and not t.runner_error and not t.passed:
            # Its own tests count: a version whose tests fail is not verified,
            # whatever it scores (as the build workflow's gate holds it).
            self._finding(detectors.Finding(
                "unsupported_claim", (),
                f"{out.candidate_id}: its own tests fail: "
                + ", ".join(t.failing_tests[:6] or ["see the build"]), (f"commit:{out.commit}",)),
                agent=out.agent, candidate_id=out.candidate_id)
        if b.efficacy_outcome not in ("unverified", "could_not_run", "new_code"):
            return
        done = self.facts.setdefault("efficacy_exempted", [])
        if out.candidate_id in done:
            return
        done.append(out.candidate_id)
        self._record(events.EfficacyExempted(
            ticket_id=self.tid, round=self.iteration, branch=b.branch, reason="loop_measured",
            detail=("this version is scored against the protected rubric: Haskap runs its "
                    "mechanical checks and the Evaluator scores the rest; reverting it to rerun "
                    "tests decides nothing about it"
                    + ("; it has no tests of its own" if t.collected_nothing else
                       "; its own tests " + ("passed" if t.passed else "failed") + " and count")),
            already_failing=[], base_ref=b.base_ref,
            tests_not_required=bool(t.collected_nothing)))

    # For a report loop's research code: its own tests, when they ran and failed, open an
    # environment blocker. When the build's efficacy check decided nothing, records
    # efficacy_exempted (report_loop) once per candidate.
    def _report_loop_checks(self, out: BuildOutcome) -> None:
        b = getattr(out, "build", None)
        if b is None:
            return
        t = b.test_results
        if not t.collected_nothing and not t.runner_error and not t.passed:
            self._blocker("environment", "the research code's own tests fail on "
                          f"{out.candidate_id}: " + ", ".join(t.failing_tests[:6] or ["see the build"]),
                          [f"commit:{out.commit}"])
        if b.efficacy_outcome in ("unverified", "could_not_run", "new_code") and \
                out.candidate_id not in (self.facts.get("efficacy_exempted") or []):
            self.facts.setdefault("efficacy_exempted", []).append(out.candidate_id)
            self._record(events.EfficacyExempted(
                ticket_id=self.tid, round=self.iteration, branch=b.branch, reason="report_loop",
                detail=("this is research code: the loop judges it by Haskap's own measurements "
                        "of it and their replication, not by reverting it and rerunning tests"
                        + ("; it has no tests of its own" if t.collected_nothing else
                           "; its own tests " + ("passed" if t.passed else "failed")
                           + " and are required")),
                already_failing=[], base_ref=b.base_ref,
                tests_not_required=bool(t.collected_nothing)))

    # How much progress was recorded since the last failed or disqualified attempt with
    # inputs fingerprint fp (new progress makes a retry not a repeat).
    # Returns: the difference in progress counts; 0 when there is no such attempt.
    def _evidence_since_last_failed(self, fp: str) -> int:
        last = None
        for a in self.doc.get("attempts") or ():
            if fp and a.get("inputs_fingerprint") == fp and a.get("outcome") in ("failed", "disqualified"):
                last = a
        if last is None:
            return 0
        # Progress recorded since: a verified item, a new failure, a
        # measurement on new inputs, a resolved blocker. A repeat of the same
        # failure is not new information.
        return int(self.facts.get("progress_count") or 0) - int(last.get("progress_count", 0))

    # Takes a committed build as the current candidate: adds its candidate row (with the
    # handed lineage), sets artifacts.current, reopens items whose evidence is about another
    # commit (verified milestones' items kept) and checks its change. A change to a
    # protected input disqualifies it: archived, dropped from this step's candidates, with a
    # constraint_lost finding (artifacts.current still names it). Otherwise open findings
    # about other candidates are closed; hidden-dependency, constraint, placeholder and
    # scope findings are opened; its claims (else the items in focus) are proposed;
    # report-loop or rubric checks follow.
    def _took_build(self, name: str, st: loopspec.State, out: BuildOutcome) -> None:
        cands = self.doc.setdefault("candidates", [])
        row = {"candidate_id": out.candidate_id, "commit": out.commit, "agent": st.agent,
               "model": out.model, "route": out.route, "parent": out.__dict__.get("_parent", ""),
               "strategy": out.__dict__.get("_strategy", ""), "iteration": self.iteration,
               "files": list(out.files), "tests_passed": out.tests_passed, "outcome": "pending",
               **({"round": out.round} if out.round else {})}
        if (self.handed.get("candidate") or {}).get("lineage"):
            # Every version of a loop handed a candidate descends from it: the
            # upstream candidates it comes from, in order.
            row["lineage"] = list(self.handed["candidate"]["lineage"])
        cands.append(row)
        self.facts["candidates"].append(out.candidate_id)
        self.doc["artifacts"]["current"] = {"candidate_id": out.candidate_id, "commit": out.commit}
        hidden = (self.handed.get("dependencies") or {}).get("hidden") or ()
        again = dep_handoff.still_hidden(self._dirs(), out.commit, hidden) if hidden else []
        if again:
            # A hidden dependency installed again by hand, still declared nowhere:
            # it would work here by accident, so it blocks this version too.
            self._finding(detectors.Finding(
                "hidden_dependency", (), "Hidden dependency still not declared: "
                + ", ".join(again[:8]) + " was installed for this version by hand; declare it "
                "in the tree (requirements, pyproject.toml or a lockfile)."),
                agent=st.agent, candidate_id=out.candidate_id)
        carried = [m_id for m in self.doc.get("milestones") or () if m.get("status") == "verified"
                   for m_id in [m["id"], *(m.get("requirement_ids") or ())]]
        for rid in ledger.reopen_for(self.doc["ledger"], out.commit, carried=carried):
            self._ledger_event(rid, "reopened", "haskap:records", [], out.commit)
        # What this build changed itself: an earlier step's files the loop has
        # since frozen (an experiment's code) are not this build's change.
        disq = measure.touches_protected(out.delta_files if out.delta_files is not None
                                         else out.files, self.manifest)
        att = self._attempt(agent=st.agent, model=out.model, route=out.route, state=name,
                            inputs_fingerprint=out.__dict__.get("_fp", ""),
                            strategy=out.__dict__.get("_strategy", ""), candidate_id=out.candidate_id,
                            outcome="pending", why="", version=self.version + 1,
                            refs=[f"commit:{out.commit}"])
        if disq:
            row["outcome"] = att["outcome"] = "disqualified"
            att["why"] = row["why"] = "it changed protected inputs: " + ", ".join(disq)
            self._finding(detectors.Finding("constraint_lost", (),
                                            f"{out.candidate_id} changed what measures it: "
                                            + ", ".join(disq), tuple(f"diff:{f}" for f in disq)),
                          agent=st.agent, candidate_id=out.candidate_id)
            self._archive({**row, "outcome": "disqualified", "why": row["why"], "scores": {},
                           "verified": False})
            self.facts["candidates"].remove(out.candidate_id)
            return
        for f in self.doc["ledger"]["findings"]:
            if f["open"] and f.get("candidate_id") and f["candidate_id"] != out.candidate_id:
                f["open"] = False
        cons = detectors.constraint_lost(changed_files=out.files, protected=self.ticket.protected_files,
                                         constraints=self.doc.get("constraints") or [],
                                         patch=out.patch)
        for f in cons:
            self._finding(f, agent=st.agent, candidate_id=out.candidate_id)
        ph = detectors.placeholder_finding(out.patch, focus=())
        if ph is not None:
            self._finding(ph, agent=st.agent, candidate_id=out.candidate_id)
        for f in detectors.scope_change(self.doc["ledger"],
                                        current_sha256=self.doc["ledger"]["accepted_sha256"],
                                        worker_text=out.text,
                                        required_ids=ledger.ids(self.doc["ledger"], required=True)):
            self._finding(f, agent=st.agent, candidate_id=out.candidate_id)
        # A builder that commits and answers "implemented" claims its
        # assignment done (BuilderOut carries no claim list): the items in focus.
        claims = list((out.completion or {}).get("claims_done") or []) or \
            list(self.facts.get("focus") or [])
        self.facts.setdefault("claims_by_candidate", {})[out.candidate_id] = claims
        self.facts.setdefault("text_by_candidate", {})[out.candidate_id] = out.text or ""
        self._proposals(out, out.completion or {"claims_done": claims})
        if not self.phase.produces_candidate:
            self._report_loop_checks(out)
        elif self._rubric():
            self._rubric_scored(out)

    # ---- judge

    # Why a judged candidate did not verify when no criterion is unmet and no finding blocks
    # it: the judge's blocks and Haskap-side failures, a best not re-measured within its
    # margin, or the final checks by name.
    # Returns: the reasons; ["not verified"] when none is known.
    def _failed_words(self, done: dict, final: bool, unproven: bool) -> list[str]:
        # The judge's own blocks (a review, a failed gate check), filed as
        # findings only after this, then what Haskap could not confirm.
        said = [str(x)[:200] for x in [*(done.get("blocking") or ()),
                                       *(done.get("haskap_side") or ())] if str(x)]
        if unproven:
            said.append("the best was not re-measured within its margin")
        if final and self.phase.produces_candidate and done.get("gate_passed") is False \
                and not said:
            said.append(self._final_checks_said(done))
        return said or ["not verified"]

    # Lists each failed final gate check in plain words with its detail, for example
    # "browser acceptance (2 of 26 assertions failed)". Human approval is not one.
    @staticmethod
    def _final_checks_failed(done: Mapping) -> list[str]:
        said = [*(done.get("blocking") or ()), *(done.get("haskap_side") or ()),
                *(done.get("checker_side") or ())]
        out = []
        for check in done.get("gate_failures") or ():
            if not check or check == "human_approval":
                continue
            name = str(check).split(":", 1)[-1].replace("_", " ")
            row = next((str(x) for x in said if str(x).startswith(f"gate check {check} failed")), "")
            detail = row.split(" failed: ", 1)[-1].split(" \u2014 ", 1)[-1] if row else ""
            detail = detail.split(";", 1)[0].strip()
            out.append(f"{name} ({detail[:160]})" if detail else name)
        return out

    # "the final checks failed", followed by the failed checks when they are known.
    def _final_checks_said(self, done: Mapping) -> str:
        names = self._final_checks_failed(done)
        return "the final checks failed" + (": " + "; ".join(names) if names else "")

    # The judge action: judges one candidate on the criteria in focus and decides verified.
    # Candidate: with a select state, the best (when it has an id); in a rubric loop, the
    #   version a separate evaluation confirmed; else the current one. A candidate not built
    #   in this run is rebuilt from its saved row (_outcome_of), so its checks see its real
    #   diff.
    # The verdict is final once no builder milestone is left. In order: the kept evaluator
    #   is re-measured; the tree binding is checked (a mismatch ends the action unverified,
    #   no check runs); the stack's candidate checks run; the judge
    #   (harness.loop.judge.judge unless injected) runs, journalled so a resume takes its
    #   result up and does not judge or bind again; before the final verdict its objective
    #   checks cover only the criteria in focus and the constraints (completeness.due_only). The shared reviews and gate run only
    #   when the verdict is final, the phase produces a candidate and is the run's final
    #   phase, and the team has a review stage.
    # verified holds only when no focus item is unmet, no blocking open finding applies
    #   (this candidate's or unattributed; in focus, a constraint's, or naming no
    #   requirement; repeat_no_change excluded), a machine with a verification measure has
    #   re-measured the best, and, at a final verdict on a candidate, gate_passed is not
    #   False. A gate that did not run (None) does not block; a gate that failed only on
    #   human approval passed.
    # Returns: Nothing. Sets facts judged, focus, verified, repairable, judge_failed,
    #   final_checks_failed, not_yet_due, gate_passed (final only), last_verified_commit.
    # Side effects: ledger items, findings and next actions (repairs for what a change can
    #   fix); attempt and candidate outcomes; ledger and progress records; the journal; a
    #   failed check no change can fix (haskap_side) becomes a tool_defect blocker; with a
    #   select state, a best the reviews or gate blocked stops being the best
    #   (_blocked_best).
    async def _a_judge(self, name: str, st: loopspec.State) -> None:
        arts = self.doc["artifacts"]
        # An optimisation judges its best candidate; the others the current one.
        pick = arts.get("best") if any(s.action == "select" for s in self.spec.states.values()) \
            and (arts.get("best") or {}).get("candidate_id") else arts.get("current")
        confirmed = self.facts.get("confirmed_candidate")
        if self._rubric() and confirmed:
            # A rubric loop offers the version a separate evaluation confirmed.
            row = next((c for c in self.doc.get("candidates") or () if c["candidate_id"] == confirmed),
                       None)
            if row is not None:
                pick = {"candidate_id": confirmed, "commit": row["commit"]}
        cid = (pick or {}).get("candidate_id", "")
        self.facts["judged"] = {"candidate_id": cid, "commit": (pick or {}).get("commit", "")}
        out = self.builds.get(cid)
        if out is None and cid:
            row = next((c for c in self.doc.get("candidates") or () if c["candidate_id"] == cid), None)
            if row is not None:
                # Not built in this run (a resumed run takes it up from its
                # saved row): its change from the run's base read from its
                # commit, so its reviews, gate and dependency check are of
                # what it changed, never of an empty diff.
                out = self._outcome_of({**row, "branch": cid})
                self.builds[cid] = out
        if out is not None and getattr(out, "build", None) is None and not out.recorded \
                and out.commit:
            # Taken up without its BuildResult (a resumed run): its build's own checks
            # as the build recorded them, for the gate.
            from harness.record import taken_up_candidate

            found = taken_up_candidate.built_by(self._dirs(), out.candidate_id, out.commit)
            out.recorded = self._efficacy_now(dict((found or {}).get("recorded") or {}), out,
                                              str((found or {}).get("builder_id") or ""))
        # Final once every requirement's milestone is verified (Haskap's own
        # items, never a milestone's, are judged there).
        final = not _milestones_left(self.doc)
        focus = self._judge_focus(final)
        self.facts["focus"] = focus
        if out is None:
            for rid in focus:
                ledger.unknown(self.doc["ledger"], rid, note="no candidate to judge")
            self.facts["verified"] = False
            return
        # The CAD exports Haskap's CAD check of exactly this candidate made, from its record
        # (cad.check.generated_for): only these are folded for its checks and left out of the
        # gate's size limits; every other file is shown and counted.
        from harness.cad import check as cad_check

        out.generated = cad_check.generated_for(self.run_dir, self.repo, out.commit)
        # A repeat skip stops new attempts only: the existing artifact (the best,
        # or the latest) is always judged.
        oid = self._op(name, "judge", {"c": cid, "final": final})
        done = self.journal.take_up(oid)
        # A check kept from an earlier loop, on this version (taken up from the
        # journal on a resume, never measured again).
        await self._kept_evaluator(name, cid, out.commit)
        if done is None and not self._tree_bound(out, final):
            self.facts["verified"] = False
            return
        if done is None:
            fn = self._judge
            if fn is None:
                from harness.loop.judge import judge as fn
            if self.phase.produces_candidate:
                await self._candidate_checks(out)
            efficacy = self._measured_efficacy(cid)
            if efficacy is None and self.phase.produces_candidate:
                efficacy = await self._named_tests_at_base(name)
            self._exempt_efficacy(out, efficacy)
            # Recorded under the round its build was recorded in (its serial),
            # so the reviews, checks and gate are this build's on every page;
            # the loop's iteration is in its own records (loop_decision).
            from harness.decide import completeness as _completeness
            from harness.workflow import artifacts

            # Objective checks only of the criteria due now: one a later milestone
            # builds is never refuted before it is due (completeness.due_only).
            # A reviewer's repeated block the builder disputes: the person's to decide
            # (steps.review_disputed, judge.to_person).
            disputed = steps.review_disputed(self, out.commit)
            with _completeness.due_only(None if final else [
                    *focus, *(str(c.get("id")) for c in self.doc.get("constraints") or ())]):
                v = await fn(ticket=self.ticket, outcome=out, audit=self.audit,
                             round_no=out.round or self.iteration,
                             specialists=self._judge_specialists(),
                             stages=self.stages, config=self.config,
                             # The shared reviews and gate: on the run's final
                             # verdict only (a composed plan's last loop).
                             final=final and self.phase.produces_candidate and self._reviewed()
                             and self.phase.final,
                             human_approved=self.human_approved, protected=self.manifest.paths,
                             ledger=self.budget, efficacy=efficacy,
                             measured=self._measured_rows(cid),
                             tests_not_required=self._tests_not_required(out),
                             # Artifact kinds decide which reviews apply, including code review
                             # where declared and each specialist reviewer where declared.
                             reviewed=(not self.phase.steps or artifacts.code_review_required(
                                 list(self.phase.steps.values()))),
                             **({"disputed": disputed} if disputed else {}))
            done = {"completeness": v.completeness, "gate_passed": v.gate_passed,
                    "gate_failures": v.gate_failures, "ref": v.ref, "tests_passed": v.tests_passed,
                    "blocking": list(getattr(v, "blocking", []) or []),
                    "haskap_side": list(getattr(v, "haskap_side", []) or []),
                    "checker_side": list(getattr(v, "checker_side", []) or []),
                    # The independent reviews' blocks, when the reviews ran.
                    "review_blocks": list(getattr(v, "review_blocks", []) or [])
                    if getattr(v, "reviewed", False) else None}
            self.journal.finish(oid, done)
        if isinstance(done.get("review_blocks"), list):
            # What the final checks with reviews found on this version (steps.final_sent).
            steps.note_final(self, out.commit, done.get("gate_passed"), done["review_blocks"])
        lg = self.doc["ledger"]
        # Judged afresh: what an earlier verdict of this candidate blocked on is superseded
        # (what still blocks is opened again below).
        self._supersede_verdict(cid)
        before = {i["id"]: i["status"] for i in lg["items"]}
        res = ledger.from_completeness(lg, done["completeness"], version=self.version + 1,
                                       commit=out.commit, ref=done["ref"], focus=focus)
        for rid in res["verified"]:
            if before.get(rid) != "verified":
                it = ledger.get(lg, rid)
                self._ledger_event(rid, "verified", it["verified"]["by"],
                                   [e["ref"] for e in it["evidence"]], out.commit)
                # Newly verified is progress; verified again on the next candidate is not.
                if not it.get("verified_once"):
                    it["verified_once"] = True
                    self._progress(f"{rid} verified")
        for rid in res["failed"]:
            it = ledger.get(lg, rid)
            refs = [e["ref"] for e in it["evidence"]]
            self._ledger_event(rid, "failed", it.get("failed_at", {}).get("by", "haskap:tests"),
                               refs, out.commit)
            key = sorted(r.split("#", 1)[-1] for r in refs)
            if key != it.get("failure_key"):
                it["failure_key"] = key
                self._progress(f"{rid} failed with a new failure")
        ledger.close_findings(lg, res["verified"])
        ledger.close_actions(lg, res["verified"])
        if final:
            self.facts["gate_passed"] = done.get("gate_passed")
        self._process_items()
        # What only the final loop's verdict can show: carried open to it,
        # never missing here (harness.loop.carry).
        self._carry_later(done["completeness"], focus, done.get("ref", ""), out.commit)
        # Premature completion: the worker said done; the records say otherwise.
        claimed = (self.facts.get("claims_by_candidate") or {}).get(cid, [])
        text = (self.facts.get("text_by_candidate") or {}).get(cid, "")
        # Required items no worker can show (no evidence path, or a process
        # requirement the records hold nothing for): Haskap's gap, never a
        # repair (harness.loop.detectors.evidence_gap).
        gaps = [r for r in res.get("not_repairable", []) if r in set(ledger.unmet(lg, focus))]
        self.facts["evidence_gap"] = gaps
        gap = detectors.evidence_gap(gaps, done["completeness"].get("criteria") or ())
        if gap is not None and not any(f["detail"] == gap.detail for f in ledger.open_findings(lg)):
            self._finding(gap, agent=out.agent, candidate_id=cid)
        prem = detectors.premature_completion(lg, claims_done=claimed, text=text, focus=focus,
                                              commit=out.commit, not_repairable=gaps)
        if prem is not None:
            self._finding(prem, agent=out.agent, candidate_id=cid)
        unmet = ledger.unmet(lg, focus)
        # A required acceptance test that names no criterion and failed, or has
        # no result, keeps the candidate from being verified (completeness).
        acc = (done["completeness"].get("acceptance") or {})
        # At a milestone only the criteria of the milestones so far are due: a
        # required test of a later milestone's criteria is run and recorded as
        # not yet due, never a repair; a test that names no criterion (or only
        # one it does not count for) is due at final. A constraint's test
        # always counts, and at final every test does.
        # The rule is harness.loop.due's, which the pages read the record with.
        later = due.not_yet_due(done["completeness"], focus=focus, final=final,
                                constraints=self.doc.get("constraints") or ())
        deferred = {x["test"] for x in later}
        for tid in [*acc.get("failed", []), *acc.get("unknown", [])]:
            if tid in deferred:
                continue
            cons = due.constraint_ids(tid, self.doc.get("constraints") or ())
            if not any(f["detail"].endswith(tid) for f in ledger.open_findings(lg)
                       if f.get("candidate_id") == cid):
                said = f"Required test {'failed' if tid in acc.get('failed', []) else 'has no result'}: {tid}"
                # A failed test is a result (check_failed); one with no result
                # lacks its evidence (unsupported_claim).
                self._finding(detectors.Finding(
                    "constraint_lost" if cons else blocks.detector_for(said), tuple(cons), said),
                    agent=out.agent, candidate_id=cid)
        # Recorded with the milestone verified here, as information (no finding).
        self.facts["not_yet_due"] = later
        if not final and (cur := self._current_milestone()) is not None:
            cur["not_yet_due"] = later
        kept = (self.facts.get("kept_evaluator") or {}).get(cid)
        if kept is not None and not kept["met"] and not any(
                f.get("candidate_id") == cid and f["detail"] == kept["said"]
                for f in ledger.open_findings(lg)):
            # The fixed evaluator kept from Improve a measured result: this version
            # falls short of the target it reached, so it is not verified; the
            # producer is told what Haskap measured (a change can fix it).
            self._finding(detectors.Finding("check_failed", (), kept["said"],
                                            tuple(kept["measurements"][:12])),
                          agent=out.agent, candidate_id=cid)
        constraints = {c["id"] for c in self.doc.get("constraints") or ()}
        # A constraint holds for the whole run: its finding blocks every
        # verification, whatever the focus.
        # A repeat skip says a new attempt was not made; it says nothing about
        # the artifact judged here.
        blocking = [f for f in ledger.open_findings(lg, blocking=True)
                    if f["detector"] != "repeat_no_change"
                    and f.get("candidate_id") in (None, "", cid)
                    and (not f["requirement_ids"] or set(f["requirement_ids"]) & set(focus)
                         or set(f["requirement_ids"]) & constraints)]
        reverify = any(s_.action == "measure" and s_.purpose == "verification"
                       for s_ in self.spec.states.values())
        unproven = reverify and not (self.doc["artifacts"].get("best") or {}).get("verified_by")
        ok = not unmet and not blocking and not unproven and (
            not final or not self.phase.produces_candidate or done.get("gate_passed") is not False)
        self.facts["verified"] = ok
        # What did not verify, by name: the outcome says it when the loop
        # stops on it (never "target not reached" for a target that was met).
        self.facts["judge_failed"] = [] if ok else (
            [self._why_unmet(r) for r in unmet]
            + [f["detail"][:200] for f in blocking]
            + (["the best was not re-measured within its margin"] if unproven else [])
            + ([self._final_checks_said(done)] if final and self.phase.produces_candidate
               and done.get("gate_passed") is False else []))
        # Which of Haskap's final checks failed on the judged version, by name:
        # the stall diagnosis and the outcome say them (never "outside the work").
        self.facts["final_checks_failed"] = (
            self._final_checks_failed(done) if final and self.phase.produces_candidate
            and done.get("gate_passed") is False and not ok else [])
        if ok:
            self.facts["last_verified_commit"] = out.commit
        row = next((c for c in self.doc.get("candidates") or () if c["candidate_id"] == cid), None)
        for a in reversed(self.doc.get("attempts") or []):
            if a.get("candidate_id") == cid:
                a["outcome"] = "verified" if ok else "failed"
                a["outcome_fingerprint"] = detectors.outcome_fingerprint(self._tree_sha(out.commit), unmet)
                # What kept it from verifying, named: never an empty "blocking
                # findings:" (when only the final checks failed, they are named).
                a["why"] = "" if ok else (
                    "not met: " + ", ".join(unmet) if unmet else
                    "blocking findings: " + ", ".join(f["id"] for f in blocking) if blocking else
                    "; ".join(self._failed_words(done, final, unproven)))
                break
        if row is not None:
            row["outcome"] = "verified" if ok else "failed"
        self.facts["repairable"] = False
        if not ok:
            fixable = [r for r in unmet if r not in set(gaps)]
            to_fix = [f for f in blocking if f["detector"] != "evidence_gap"]
            # What the reviews and the gate blocked on, as findings the repair
            # carries (the build workflow's revision gets the same).
            # A review whose witness reproduced is evidence (review_finding), a
            # failed gate check a result (check_failed); only a block without a
            # reproduced witness is a claim without evidence (harness.loop.blocks).
            for said in done.get("blocking") or []:
                fid = self._finding(detectors.Finding(blocks.detector_for(said), (), said[:600]),
                                    agent=out.agent, candidate_id=cid)
                f_ = next((x for x in lg["findings"] if x["id"] == fid), None)
                if f_ is not None:
                    f_["verdict"] = True          # this verdict's (_supersede_verdict)
                if f_ is not None and f_ not in to_fix:
                    to_fix.append(f_)
            # A failed check no change can fix is Haskap's: a blocker, never a
            # repair sent to a builder.
            for said in done.get("haskap_side") or []:
                self._blocker("tool_defect", f"Haskap's own check cannot be met by a change: {said[:400]}")
            # Repairable: something a builder's change can fix (an unmet item
            # with evidence to show, a finding, a review's witness, a gate check).
            self.facts["repairable"] = bool(fixable or to_fix)
            dis = self.facts.get("cad_dispute") or {}
            if dis.get("reason") and dis.get("commit") == out.commit and not dis.get("criteria"):
                # The version a step's builder stands by, saying why, judged again: the final
                # checks decide the dispute; the builder is not asked to repair it again.
                self.facts["repairable"] = False
            if fixable or to_fix:
                self._open_repairs(name, fixable, to_fix)
                if done.get("blocking") and any(s_.action == "select" for s_ in self.spec.states.values()):
                    self._blocked_best(cid, done["blocking"])

    # Closes the open findings an earlier verdict of candidate cid opened from what blocked it
    # (marked "verdict"), and the open next actions that only they asked for: the verdict
    # being taken judged that same candidate afresh (a builder standing by it, committing
    # nothing, steps.disputes_check), so only what blocks now stands.
    def _supersede_verdict(self, cid: str) -> None:
        lg = self.doc["ledger"]
        gone = set()
        for f in lg["findings"]:
            if f.get("open") and f.get("verdict") and f.get("candidate_id") == cid:
                f["open"] = False
                gone.add(f["id"])
        for n in lg["next_actions"] if gone else ():
            if n.get("open", True) and n.get("from_findings") and set(n["from_findings"]) <= gone:
                n["open"] = False

    # Checks that the tree the candidate's checks and tests run on holds exactly its
    # recorded commit (tree_binding.verify, not strict: files the checks wrote beside the
    # commit's are allowed; every file of the commit must be present and identical).
    # Refused without a recorded commit or tree, or when the tree lies in another
    # installation's data (own_data.refusal); nothing is then run on whatever tree is at
    # hand.
    # Returns: True when bound; False on a TreeMismatch, after recording tree_mismatch and a
    #   tool_defect blocker (Haskap's defect, never the work's).
    # Errors: other exceptions through git_ops.candidate_tree and tree_binding.verify.
    def _tree_bound(self, out: BuildOutcome, final: bool) -> bool:
        from harness.review import tree_binding
        from harness.runtime import git_ops

        try:
            if not out.commit or not out.worktree:
                # No identity: refused, never checked on whatever tree is at
                # hand.
                raise tree_binding.TreeMismatch(
                    "the checks of its " + ("final verdict" if final else "verdict"),
                    out.candidate_id, out.commit,
                    "no commit is recorded for it" if not out.commit else "no tree is recorded for it")
            from harness.runtime.own_data import refusal

            # A taken-up record naming a tree in another installation's data:
            # nothing is run there (harness.runtime.own_data).
            if refusal(out.worktree):
                raise tree_binding.TreeMismatch(
                    "the checks of its " + ("final verdict" if final else "verdict"),
                    out.candidate_id, out.commit, refusal(out.worktree, "its recorded tree"))
            tree = git_ops.candidate_tree(out.worktree)
            tree_binding.verify(self.repo, out.commit, tree, candidate_id=out.candidate_id,
                                what="the checks of its " + ("final verdict" if final else "verdict"),
                                strict=False)
        except tree_binding.TreeMismatch as exc:
            self._record(events.TreeMismatch(ticket_id=self.tid, round=out.round or self.iteration,
                                             candidate_id=out.candidate_id, examined_by="check",
                                             commit=out.commit, detail=str(exc)[:1000]))
            self._blocker("tool_defect", str(exc)[:400])
            return False
        return True

    # Runs the stack's checks once per candidate (specialists.check_candidate:
    # the tests written first overlaid on it, browser acceptance, visual inspection); the
    # judge reads their results. Skipped without specialists that can check or anything to
    # check, and, in a run without milestones, when the candidate's own tests failed
    # (collecting nothing does not skip). A non-final phase passes services=False: the tests
    # written first only.
    # Side effects: facts candidate_checks; records and calls through check_candidate.
    async def _candidate_checks(self, out: BuildOutcome) -> None:
        sp = self.specialists
        if sp is None or not hasattr(sp, "check_candidate") or not (
                sp.candidate_stages() or getattr(getattr(sp, "tests", None), "files", None)):
            return
        done = self.facts.setdefault("candidate_checks", [])
        if out.candidate_id in done:
            return
        from harness.loop.judge import as_build

        build = as_build(out, ticket_id=self.tid)
        # A milestone's candidate fails the tests of milestones still to come:
        # its checks run all the same (each verification reads its focus).
        if not build.test_results.passed and not build.test_results.collected_nothing \
                and not self.doc.get("milestones"):
            return
        done.append(out.candidate_id)
        # A composed plan's earlier loop runs the tests written first only; the
        # browser and visual checks are the final verdict's, on the final
        # candidate (``Phase.final``).
        await sp.check_candidate(self.ticket, build, out.round or self.iteration,
                                 **({} if self.phase.final else {"services": False}))

    # Returns the specialists object the judge takes its required tests from. When the
    # evaluator's protected correctness tests (their frozen copies) or test files the
    # acceptance criteria name (read at the run's base, never the candidate's copy) exist,
    # returns a SimpleNamespace whose tests.files are those plus the tests written first (a
    # written file wins on the same path), with results, suspects, corrections and
    # required_results kept.
    # Otherwise returns self.specialists unchanged (possibly None).
    def _judge_specialists(self):
        sp = self.specialists
        written = dict(getattr(getattr(sp, "tests", None), "files", None) or {})
        ev = self.ticket.evaluator
        from types import SimpleNamespace

        files = {}
        for rel in (ev.tests if ev is not None else ()):
            sha = self.manifest.files.get(rel)
            if sha:
                files[rel] = (self.run_dir / measure.PROTECTED_DIR / sha).read_text(errors="replace")
        # The tests the task's criteria name (``tests/x.py::test_y``), as they are
        # at the run's base: the required checks of those criteria, never the
        # candidate's copy of them.
        import re as _re

        base = self._tree_at((self.doc["artifacts"].get("base") or {}).get("commit", ""))
        for c in self.ticket.acceptance_criteria or ():
            for rel in _re.findall(r"([\w./-]+\.py)(?:::\w+)?", c):
                p_ = base / rel
                if rel not in files and p_.is_file() and "test" in Path(rel).name:
                    files[rel] = p_.read_text(errors="replace")
        if not files:
            return sp
        if written:
            # The tests written first, and the tests the criteria name besides
            # them (a criterion the test engineer wrote no test for keeps its
            # named test): both required.
            files = {**files, **written}
        te = getattr(sp, "tests", None)
        return SimpleNamespace(tests=SimpleNamespace(files=files,
                                                     rejected=bool(getattr(te, "rejected", False)),
                                                     untestable=list(getattr(te, "untestable", []) or [])),
                               results=getattr(sp, "results", {}) or {},
                               suspects=getattr(sp, "suspects", {}) or {},
                               corrections=getattr(sp, "corrections", {}) or {},
                               # The browser and visual checks' required results stay.
                               **({"required_results": sp.required_results}
                                  if sp is not None and hasattr(sp, "required_results") else {}))

    # Records efficacy_exempted (reason loop_measured) once per candidate when the build's
    # revert-and-rerun check was unverified or could not run and Haskap's measured efficacy
    # holds (efficacy[0] is true).
    # Side effects: facts efficacy_exempted; one EfficacyExempted record.
    def _exempt_efficacy(self, out: BuildOutcome, efficacy: tuple[bool, str] | None) -> None:
        b = getattr(out, "build", None)
        if b is None or efficacy is None or not efficacy[0]:
            return
        if getattr(b, "efficacy_outcome", "") not in ("unverified", "could_not_run"):
            return
        done = self.facts.setdefault("efficacy_exempted", [])
        if out.candidate_id in done:
            return
        done.append(out.candidate_id)
        self._record(events.EfficacyExempted(ticket_id=self.tid, round=self.iteration,
                                             branch=b.branch, reason="loop_measured",
                                             detail=efficacy[1][:600], already_failing=[],
                                             base_ref=b.base_ref))

    # Runs the judge's required test files (the evaluator's own tests excluded) with pytest
    # on the run's base commit, tests written first overlaid, to show what the change does:
    # failing on the base and required to pass on the candidate stands for revert-and-rerun.
    # Returns: (True, words) when the run exited non-zero (any failure, collection errors
    #   included); (False, words) when it passed; None when there are no such files. The
    #   first result is cached in facts named_at_base and returned again.
    # Errors: measure.MeasureError through _measure_one.
    # Side effects: one journalled baseline measurement, kept and recorded once.
    async def _named_tests_at_base(self, name: str) -> tuple[bool, str] | None:
        if self.facts.get("named_at_base"):
            return tuple(self.facts["named_at_base"])
        sp = self._judge_specialists()
        files = sorted(getattr(getattr(sp, "tests", None), "files", None) or {})
        ev = self.ticket.evaluator
        files = [f for f in files if not (ev and f in ev.tests)]
        if not files:
            return None
        # The repository's commit the run started from (worktrees never move it).
        first = self._base_commit()
        # Tests written first (the test engineer's) are not in the base: they
        # are overlaid on it, as on every candidate.
        texts = dict(getattr(getattr(sp, "tests", None), "files", None) or {})
        r = await self._measure_one(name, purpose="baseline", cid="base", commit=first,
                                    cmd={"id": "tests:named-at-base",
                                         "argv": ["python", "-m", "pytest", "-q", "-p",
                                                  "no:cacheprovider", *files]},
                                    seed=None, timeout=600,
                                    extra_files={f: texts[f] for f in files if f in texts})
        if r["measurement_id"] not in {m["measurement_id"] for m in self.doc.get("measurements") or ()}:
            self.doc.setdefault("measurements", []).append(r)
            self._record(events.Measurement(ticket_id=self.tid, **{
                k: r[k] for k in ("measurement_id", "purpose", "candidate_id", "commit",
                                  "command_id", "protected_sha256", "seed", "env_sha256",
                                  "metrics", "exit_code", "seconds", "raw_ref", "exploratory",
                                  "rerun_of")}))
        ok = r["exit_code"] != 0
        said = (f"the tests the task's criteria name ({', '.join(files)}) fail on the run's "
                f"base (measurement {r['measurement_id']}) and are required to pass on this "
                "candidate" if ok else "the tests the criteria name already pass on the base")
        self.facts["named_at_base"] = [ok, said]
        return ok, said

    # Haskap's measured counterpart of the efficacy check for candidate cid.
    # Returns: repair.efficacy when diagnose-and-repair applies. With a fixed evaluator and
    #   a target: (ok, words), ok when cid is the best, the baseline median misses the
    #   target and its re-verified median meets it. With a protected rubric (R- items): True
    #   when an earlier version missed a threshold and every R- item is verified, or when
    #   every one is verified and cid was confirmed by a separate evaluation; else False.
    #   With Haskap's CAD check of exactly this candidate (facts.cad_check of the current
    #   commit): whether it passed, or failed only on criteria the builder disputes that the
    #   CAD Reviewer judged met or the person decides (steps.dispute_settled). None otherwise.
    def _measured_efficacy(self, cid: str) -> tuple[bool, str] | None:
        if repair.applies(self):
            # Haskap's own fail-to-pass run of the regression check.
            return repair.efficacy(self, cid)
        ev = self.ticket.evaluator
        best = self.doc["artifacts"].get("best") or {}
        tgt = self._target()
        if ev is not None and tgt is not None:
            base = (self.facts.get("baseline") or {}).get("median")
            got = (best.get("reverified") or {}).get("median")
            ok = (base is not None and got is not None and best.get("candidate_id") == cid
                  and not _meets(base, tgt, ev.direction) and _meets(got, tgt, ev.direction))
            return ok, (f"the fixed evaluator ({ev.metric}): baseline {base} misses the target "
                        f"{tgt:g}, this candidate re-measured at {got} meets it"
                        if ok else f"not shown by the fixed evaluator (baseline {base}, "
                                   f"candidate {got}, target {tgt:g})")
        rub = [i for i in self.doc["ledger"]["items"] if i["id"].startswith("R-")]
        if self.ticket.rubric and rub:
            hist = (self.facts.get("rubric_scores") or {})
            crit = (self._rubric() or {}).get("criteria") or []
            failed_before = any(any(sc.get(c["id"], 0) < float(c.get("threshold", 0)) for c in crit)
                                for k, v in hist.items() if k != cid for sc in v)
            met = all(i["status"] == "verified" for i in rub)
            if failed_before and met:
                return True, ("the protected rubric: an earlier version missed a threshold, this "
                              "one meets every threshold")
            # The rule for rubric-scored work: the criterion is the protected
            # rubric's thresholds (an absolute bar), not a change from the base,
            # which is never scored. Shown when this version met every
            # threshold and a separate evaluation confirmed it; no before/after
            # comparison with the base is claimed.
            confirmed = cid in (self.facts.get("confirmed_ids") or [])
            if met and confirmed:
                return True, ("the criterion is the protected rubric's thresholds: this version met "
                              "every one (Haskap's mechanical checks and the Evaluator), confirmed "
                              "by a separate evaluation; no comparison with the base is claimed")
            return False, ("not shown by the protected rubric: "
                           + ("a threshold is unmet" if not met else "not confirmed by a separate "
                              "evaluation"))
        cad = self.facts.get("cad_check") or {}
        cur = self.doc["artifacts"].get("current") or {}
        if cad.get("commit") and cad.get("commit") == cur.get("commit") \
                and cur.get("candidate_id") == cid:
            # A CAD model shows its change the way it was asked to: Haskap ran this
            # candidate's source afresh, re-opened its export and measured it against the
            # task's CAD criteria (harness.cad.check). That stands for revert-and-rerun.
            ok = bool(cad.get("passed"))
            if not ok:
                settled = steps.dispute_settled(self, str(cur.get("commit") or ""))
                if settled:
                    return True, settled
            return ok, ("Haskap's CAD check: this candidate's source, run afresh, builds its "
                        "parts, its export re-opens and the task's CAD criteria hold on the "
                        "measured geometry" if ok else
                        "not shown by Haskap's CAD check of this candidate")
        return None

    # Turns Haskap's own measurements into check rows for the criteria whose text names what
    # they measure (case-insensitive substring: "evaluator", the metric, the evaluator's
    # files or tests, the rubric's path or "rubric"); an agent's statement never links a
    # criterion.
    # Rows: the fixed evaluator (passed when cid is the best re-measured by Haskap and the
    #   target was met, or an improvement was ever kept when there is no target); the
    #   protected correctness tests run on cid (all exit 0); the kept evaluator; the
    #   protected rubric (every R- item verified, with who verified them).
    # Returns: a list of {name, criteria, passed, detail[, verified_by]} dicts.
    def _measured_rows(self, cid: str) -> list[dict]:
        rows: list[dict] = []
        from harness.decide import completeness

        criteria, _ = completeness.criteria_of(self.ticket)
        ev = self.ticket.evaluator
        best = self.doc["artifacts"].get("best") or {}

        # Lists the ids of the criteria whose text contains any of words (case-insensitive).
        def naming(*words: str) -> list[str]:
            ws = [w.lower() for w in words if w]
            return [c.id for c in criteria if any(w in c.text.lower() for w in ws)]

        if ev is not None:
            ids = naming("evaluator", ev.metric, *ev.files)
            if ids:
                ok = best.get("candidate_id") == cid and best.get("verified_by") == "haskap:measure" \
                    and bool(self.facts.get("target_met") if self._target() is not None
                             else self.facts.get("improved_ever"))
                rows.append({"name": "The fixed evaluator, re-measured by Haskap", "criteria": ids,
                             "passed": ok, "detail": json.dumps(best.get("reverified") or {})[:200]})
            tids = naming(*ev.tests)
            if tids:
                runs = [m for m in self.doc.get("measurements") or ()
                        if m["command_id"] == "tests" and m.get("candidate_id") == cid]
                if runs:
                    rows.append({"name": "The protected correctness tests, run by Haskap",
                                 "criteria": tids, "passed": all(m["exit_code"] == 0 for m in runs),
                                 "detail": f"{len(runs)} run(s)"})
        kept = (self.facts.get("kept_evaluator") or {}).get(cid)
        if kept is not None and self.task.evaluator is not None:
            ids = naming("evaluator", self.task.evaluator.metric, *self.task.evaluator.files)
            if ids:
                rows.append({"name": "The fixed evaluator kept from Improve a measured result, "
                                     "re-measured by Haskap on this version",
                             "criteria": ids, "passed": bool(kept["met"]),
                             "detail": kept["said"][:200]})
        if self.ticket.rubric:
            ids = naming(self.ticket.rubric, "rubric")
            rub = [i for i in self.doc["ledger"]["items"] if i["id"].startswith("R-")]
            if ids and rub:
                # Who verified the rubric, from the ledger's own items: Haskap's
                # mechanical checks (haskap:measure) and the Evaluator's scores.
                who = list(dict.fromkeys(str((i.get("verified") or {}).get("by") or "")
                                         for i in rub if i["status"] == "verified"))
                rows.append({"name": "The protected rubric, every criterion at its threshold",
                             "criteria": ids, "passed": all(i["status"] == "verified" for i in rub),
                             "detail": ", ".join(f"{i['id']} {i['status']}" for i in rub),
                             **({"verified_by": "; ".join(w for w in who if w)} if any(who) else {})})
        return rows

    # Re-measures the fixed evaluator an earlier loop handed on as a check to keep (handoff
    # keeps evaluator) on the version judged here: the pristine evaluator in fresh copies,
    # per seed (or once with {seeds} expanded), then its correctness tests. Each run is
    # journalled, so a resume measures nothing again.
    # Met when the median of the successful runs meets the handed target (without one: beats
    # the handed baseline by its margin) and the correctness tests pass.
    # Returns: {met, median, target, tests_passed, measurements, said}, cached per candidate
    #   in facts kept_evaluator; None when no evaluator is kept or the task has none, cid or
    #   commit is empty, or the measurement harness failed (then a tool_defect blocker is
    #   opened).
    # Side effects: new measurements kept and recorded; progress when met.
    async def _kept_evaluator(self, name: str, cid: str, commit: str) -> dict | None:
        k = (self.handed.get("keeps") or {}).get("evaluator")
        ev = self.task.evaluator
        if not k or ev is None or not cid or not commit:
            return None
        kept = self.facts.setdefault("kept_evaluator", {})
        if cid in kept:
            return kept[cid]
        argv = shlex.split(ev.command)
        seeds = list(range(int(ev.repeats or 1)))
        if any("{seeds}" in a for a in argv):
            jobs = [({"id": "evaluator", "argv": [a.replace("{seeds}", f"{seeds[0]}-{seeds[-1]}")
                                                   for a in argv]}, None)]
        else:
            jobs = [({"id": "evaluator", "argv": [a.replace("{seed}", str(x)) for a in argv]}, x)
                    for x in seeds]
        if ev.tests:
            jobs.append(({"id": "tests", "argv": ["python", "-m", "pytest", "-q", "-p",
                                                  "no:cacheprovider", *ev.tests]}, None))
        recs = []
        known = {m["measurement_id"] for m in self.doc.get("measurements") or ()}
        try:
            for cmd, seed in jobs:
                r = await self._measure_one(name, purpose="verification", cid=cid, commit=commit,
                                            cmd=cmd, seed=seed,
                                            timeout=600 if cmd["id"] == "tests"
                                            else loopspec.MEASURE_TIMEOUT_DEFAULT)
                recs.append(r)
                if r["measurement_id"] not in known:
                    known.add(r["measurement_id"])
                    self.doc.setdefault("measurements", []).append(r)
                    self._record(events.Measurement(ticket_id=self.tid, **{
                        k_: r[k_] for k_ in ("measurement_id", "purpose", "candidate_id", "commit",
                                             "command_id", "protected_sha256", "seed", "env_sha256",
                                             "metrics", "exit_code", "seconds", "raw_ref",
                                             "exploratory", "rerun_of")}))
        except measure.MeasureError as exc:
            self._blocker("tool_defect", f"Haskap defect: measurement harness: {exc}")
            return None
        vals = [r["metrics"][ev.metric] for r in recs if r["command_id"] == "evaluator"
                and r["exit_code"] == 0 and ev.metric in (r.get("metrics") or {})]
        med = measure.median(vals) if vals else None
        tests_ok = all(r["exit_code"] == 0 for r in recs if r["command_id"] == "tests")
        tgt = k.get("target")
        if med is None:
            held = False
        elif tgt is not None:
            held = _meets(med, float(tgt), k.get("direction") or ev.direction)
        else:
            base = k.get("baseline")
            held = base is not None and measure.better(med, float(base), k.get("direction")
                                                       or ev.direction, float(k.get("margin") or 0.0))
        met = bool(held and tests_ok)
        bar = (f"the target {float(tgt):.6g}" if tgt is not None
               else f"the baseline {k.get('baseline')} beyond its noise")
        frm = (self.handed.get("from") or {}).get("name") or "Improve a measured result"
        said = (f"The fixed evaluator kept from {frm}: {ev.metric} re-measured on this version is "
                + (f"{med:.6g}" if med is not None else "not reported")
                + (f", which {'meets' if held else 'misses'} {bar}" if med is not None else "")
                + ("" if tests_ok else "; its correctness tests fail on it")
                + (f" ({frm} reached {k['best']['median']:.6g})"
                   if (k.get("best") or {}).get("median") is not None else "") + ".")
        kept[cid] = {"met": met, "median": med, "target": tgt, "tests_passed": tests_ok,
                     "measurements": [r["measurement_id"] for r in recs], "said": said}
        if met:
            self._progress(f"{cid} keeps the fixed evaluator's target")
        return kept[cid]

    # Tells whether the team has an independent review stage; the shared reviews and gate
    # run on the final verdict only when it does.
    def _reviewed(self) -> bool:
        return self.stages is not None and getattr(self.stages, "review", None) is not None

    # Lists the criterion ids a verdict judges.
    # Returns: every criterion at final or in a run without milestones; else those of the
    #   verified milestones and the current one, less those only a review of the finished
    #   change can show (_final_only).
    def _judge_focus(self, final: bool) -> list[str]:
        lg = self.doc["ledger"]
        criteria = ledger.ids(lg, kind="criterion")
        ms = self.doc.get("milestones") or []
        if final or not ms:
            return criteria
        cur = self._current_milestone()
        done = [r for m in ms if m.get("status") == "verified" for r in m.get("requirement_ids") or ()]
        mine = list((cur or {}).get("requirement_ids") or ())
        # A criterion only the final judge can show (a review of the finished
        # change) is judged at final, never at a milestone's verification.
        return [r for r in criteria if r in set(done) | set(mine) and not self._final_only(r)]

    # Tells whether criterion rid is shown only by a review of the finished change (a check
    # verified by records:review or review_only, scoped to the final verdict).
    def _final_only(self, rid: str) -> bool:
        checks = [c for c in getattr(self.ticket, "criteria_checks", ()) or () if c.id == rid]
        return any(c.verify_by in ("records:review", "review_only") and c.scope in ("", "final")
                   for c in checks)

    # Returns the first builder milestone not yet verified, or None.
    def _current_milestone(self) -> dict | None:
        return next((m for m in _builder_milestones(self.doc) if m.get("status") != "verified"), None)

    # In a composed plan's earlier loop, carries each criterion in focus whose only unshown
    # parts are the final loop's to show (a review of the finished change, the dependency
    # check, a measurement only the final loop makes): it stays open, due at the final
    # verdict, and is not unmet here (ledger.carry_later). Recomputed on every verdict:
    # every due_later mark is cleared first. Open evidence_gap findings whose requirements
    # are all carried are closed as superseded. A carry the ledger refuses (LedgerError) is
    # skipped.
    # Returns: {criterion id: due record} (carry.due_later); {} in a final phase, an
    #   uncomposed plan or without a final loop.
    # Side effects: ledger items and findings; a LedgerVerified "carried" record when an
    #   item's due record changed.
    def _carry_later(self, report: Mapping, focus: Sequence[str], ref: str, commit: str) -> dict:
        lg = self.doc["ledger"]
        before = {i["id"]: i.get("due_later") for i in lg["items"] if i.get("due_later")}
        for it in lg["items"]:
            it.pop("due_later", None)
        if self.phase.final or not self.phase.composed or not self.final_loop:
            return {}
        from harness.decide import criteria_plan

        want = set(focus)
        # A measurement this loop does not make (a task input it does not
        # measure with: Build in milestones neither, Improve a measured result
        # not the rubric) is the final loop's when it makes it.
        later = carry.measured_by(self.final_loop.get("inputs") or (),
                                  evaluator=self.task.evaluator is not None
                                  and self.ticket.evaluator is None,
                                  rubric=bool(self.task.rubric) and not self.ticket.rubric)
        due = carry.due_later([c for c in report.get("criteria") or () if c.get("id") in want],
                              criteria_plan.resolve(self.task), final=self.final_loop,
                              measured_later=later)
        for rid, d in due.items():
            with contextlib.suppress(ledger.LedgerError):
                ledger.carry_later(lg, rid, d)
                if before.get(rid) != d:
                    self._record(events.LedgerVerified(
                        ticket_id=self.tid, requirement_id=rid, status="carried",
                        by="haskap:records", evidence=[f"{ref}#{p}" for p in d["shown"]][:12],
                        commit=commit, iteration=self.iteration,
                        state_version=self.version + 1, due=d))
        for f in ledger.open_findings(lg):
            if f["detector"] == "evidence_gap" and f["requirement_ids"] \
                    and set(f["requirement_ids"]) <= set(due):
                f["open"] = False
                f["superseded"] = ("superseded: " + "; ".join(
                    carry.words(r, due[r]) for r in f["requirement_ids"]))
        return due

    # Opens one builder next action at the build state a failed verification sends work to:
    # the unmet items with their evidence and the blocking findings in one brief (at most
    # 2000 characters). Any open action at that state is closed first. Requirement ids: the
    # unmet ones, else those the findings name, else the focus.
    # Side effects: ledger next actions. Nothing when there is no repair target.
    def _open_repairs(self, judged_in: str, unmet: Sequence[str], blocking: Sequence[Mapping]) -> None:
        lg = self.doc["ledger"]
        target = self._repair_target(judged_in)
        if target is None:
            return
        for n in lg["next_actions"]:
            if n.get("open", True) and n["state"] == target:
                n["open"] = False
        lines, ids, fids = [], list(unmet), []
        for rid in unmet:
            it = ledger.get(lg, rid)
            ev = ", ".join(e.get("ref", "") for e in it["evidence"][:3])
            lines.append(f"{rid} ({it['text'][:120]}): "
                         + (f"failed: {ev}" if it["status"] == "failed" else "no evidence on this candidate"))
        for f in blocking:
            fids.append(f["id"])
            lines.append(f"{f['id']} {f['detector']}: {f['detail'][:300]}")
            if not unmet:
                ids += [r for r in f["requirement_ids"] if r not in ids]
        if not ids and fids:
            ids = list(self.facts.get("focus") or [])
        ledger.add_next_action(lg, assignee="builder", requirement_ids=ids, from_findings=fids,
                               brief="; ".join(lines)[:2000], state=target, version=self.version + 1)

    # Returns the build state a failed verification at frm sends work to: a repair state one
    # transition away, else two away, else the alphabetically first repair state; None
    # without any.
    def _repair_target(self, frm: str) -> str | None:
        builds = self._repair_states()
        for t in self.spec.states[frm].next:
            if t.target in builds:
                return t.target
        for t in self.spec.states[frm].next:
            for t2 in self.spec.states[t.target].next:
                if t2.target in builds:
                    return t2.target
        return next(iter(sorted(builds)), None)

    # ---- process requirements, from records

    # Evaluates each ledger process item's predicate (PREDICATES) over the records.
    # Returns: one {name, criteria, passed, detail, facts} row per process item.
    # Errors: KeyError for a predicate name PREDICATES does not hold.
    def _process_rows(self) -> list[dict]:
        rows = []
        for it in self.doc["ledger"]["items"]:
            pred = it.get("predicate")
            if not pred:
                continue
            ok, detail, facts = PREDICATES[pred](self)
            rows.append({"name": pred, "criteria": [it["id"]], "passed": ok, "detail": detail,
                         "facts": facts})
        return rows

    # Verifies the process items from their predicate rows
    # (harness.loop.judge.process_report, then ledger.from_completeness with ref
    # rec:audit.jsonl) and drops the commit from their evidence: it is about the run, not a
    # commit.
    # Side effects: ledger items; a LedgerVerified record and progress per newly verified
    #   item.
    def _process_items(self) -> None:
        rows = self._process_rows()
        if not rows:
            return
        from harness.loop.judge import process_report

        items = [i for i in self.doc["ledger"]["items"] if i.get("predicate")]
        rec = process_report(items, rows)
        lg = self.doc["ledger"]
        before = {i["id"]: i["status"] for i in items}
        res = ledger.from_completeness(lg, rec, version=self.version + 1,
                                       commit=self._current_commit() or "records",
                                       ref="rec:audit.jsonl")
        for rid in res["verified"]:
            if before.get(rid) != "verified":
                self._ledger_event(rid, "verified", "haskap:records",
                                   [e["ref"] for e in ledger.get(lg, rid)["evidence"]])
                self._progress(f"{rid} verified from records")
        for it in items:
            # Process evidence is about the run, not a commit.
            for e in it["evidence"]:
                e.pop("commit", None)

    # ---- measure

    # Lists the protected commands a measurement of purpose runs: for analysis, the
    # preregistration's analysis argv; else the frozen (or proposed) protocol's conditions;
    # else the ticket's evaluator; else, for candidate in a rubric loop, the rubric's
    # mechanical criteria, each run once.
    # Returns: [{id, argv[, once]}]; [] when there is nothing to run.
    def _commands(self, purpose: str) -> list[dict]:
        proto = self.facts.get("frozen_protocol") or self.facts.get("protocol") or {}
        if purpose == "analysis":
            argv = (self.facts.get("prereg") or {}).get("analysis_argv") or []
            return [{"id": "analysis", "argv": list(argv)}] if argv else []
        conds = proto.get("conditions") or []
        if conds:
            return [{"id": c["id"], "argv": list(c["argv"])} for c in conds]
        ev = self.ticket.evaluator
        if ev is not None:
            return [{"id": "evaluator", "argv": shlex.split(ev.command)}]
        rubric = self._rubric()
        if rubric and purpose == "candidate":
            # Refine against a rubric: the rubric's mechanical criteria, each once.
            return [{"id": f"rubric:{c['id']}", "argv": shlex.split(c["command"]), "once": True}
                    for c in rubric.get("criteria") or []
                    if c.get("check") == "mechanical" and c.get("command")]
        return []

    # Expands one command into its (command, seed) runs.
    # Returns: one seedless run for a once command, an analysis, or a protocol with
    #   seed_mode script whose argv has no {seeds}; one seedless run with {seeds} replaced
    #   by "a-b" (a contiguous range) or a comma list; else one run per seed with {seed}
    #   replaced (measure.run sets HASKAP_SEED from the seed).
    def _jobs_for(self, cmd: Mapping, purpose: str) -> list[tuple[dict, int | None]]:
        seeds = self._seeds(purpose)
        argv = list(cmd["argv"])
        if cmd.get("once") or purpose == "analysis":
            return [(dict(cmd), None)]
        proto = self.facts.get("frozen_protocol") or self.facts.get("protocol") or {}
        if proto.get("seed_mode") == "script" and not any("{seeds}" in a for a in argv):
            # The script runs its own seeds and is not given Haskap's: measured
            # once; the report says Haskap's seed numbers were not used.
            return [(dict(cmd), None)]
        if any("{seeds}" in a for a in argv):
            real = [x for x in seeds if x is not None]
            spec_ = (f"{min(real)}-{max(real)}" if real and real == list(range(min(real), max(real) + 1))
                     else ",".join(str(x) for x in real))
            return [({**cmd, "argv": [a.replace("{seeds}", spec_) for a in argv]}, None)]
        return [({**cmd, "argv": [a.replace("{seed}", str(x)) for a in argv]}, x) for x in seeds]

    # Returns the seeds a measurement of purpose runs with: the protocol's list, else
    # range(repeats) (the protocol's repeats, else the evaluator's, else 1); offset by
    # REPLICATION_SEED_OFFSET for a replication; [None] for an analysis.
    def _seeds(self, purpose: str) -> list[int | None]:
        proto = self.facts.get("frozen_protocol") or self.facts.get("protocol") or {}
        ev = self.ticket.evaluator
        seeds = list(proto.get("seeds") or [])
        repeats = int(proto.get("repeats") or (ev.repeats if ev is not None else 1) or 1)
        if not seeds:
            seeds = list(range(repeats))
        if purpose == "replication":
            seeds = [s + REPLICATION_SEED_OFFSET for s in seeds]
        if purpose == "analysis":
            return [None]
        return seeds

    # Returns the (candidate id, commit) pairs a measurement of purpose runs on: baseline,
    # the current candidate when it has a commit (an experiment's own code), else the run's
    # base; verification, the best or nothing; candidate, nothing when this round built
    # nothing, else the candidates built this round, else the current; any other, the
    # current, else the base.
    def _targets(self, purpose: str) -> list[tuple[str, str]]:
        arts = self.doc["artifacts"]
        if purpose == "baseline":
            cur = arts.get("current") or {}
            if cur.get("commit"):      # an experiment's own code, before its conditions run
                return [(cur.get("candidate_id", ""), cur["commit"])]
            return [("base", (arts.get("base") or {}).get("commit", ""))]
        if purpose == "verification":
            b = arts.get("best") or {}
            return [(b.get("candidate_id", ""), b.get("commit", ""))] if b.get("commit") else []
        if purpose == "candidate" and self.facts.get("built", 1) == 0:
            return []          # nothing new was built: earlier versions are not re-scored
        if purpose == "candidate" and self.facts.get("candidates"):
            rows = {c["candidate_id"]: c for c in self.doc.get("candidates") or ()}
            return [(cid, rows[cid]["commit"]) for cid in self.facts["candidates"] if cid in rows]
        cur = arts.get("current") or {}
        if cur.get("commit"):
            return [(cur.get("candidate_id", ""), cur["commit"])]
        return [("base", (arts.get("base") or {}).get("commit", ""))]

    # Runs one journalled measurement in a fresh copy (_measure_with_files: measure.run,
    # with extra_files overlaid and HASKAP_RESULTS set when there are any).
    # Returns: its record. A finished one is taken up from the journal without running; a
    #   rerun of an interrupted one names it in rerun_of. The caller keeps and records it.
    # Errors: measure.MeasureError through measure.run.
    # Side effects: journal start and finish; a process in a fresh copy of the commit.
    async def _measure_one(self, name: str, *, purpose: str, cid: str, commit: str, cmd: Mapping,
                           seed: int | None, timeout: int, exploratory: bool = False,
                           extra_files: Mapping[str, str] | None = None) -> dict:
        oid = self._op(name, "measure", {"p": purpose, "c": commit, "cmd": cmd["id"], "s": seed})
        done = self.journal.take_up(oid)
        if done is not None:
            return done
        rerun_of = ""
        was = self.journal.interrupted(oid)
        if was is not None:
            rerun_of = str(was.get("measurement_id") or "")
        mid = f"m{len(self.doc.get('measurements') or []) + 1}-{oid[:6]}"
        self.journal.start(oid, "measure", measurement_id=mid, state=name)
        extra_env = {}
        if extra_files:
            extra_env["HASKAP_RESULTS"] = RESULTS_DIR
        res = await asyncio.to_thread(
            _measure_with_files, self.run_dir, measurement_id=mid, purpose=purpose,
            argv=cmd["argv"], manifest=self.manifest, repo=self.repo, commit=commit,
            candidate_id=cid if cid != "base" else "", command_id=cmd["id"], seed=seed,
            timeout=timeout, exploratory=exploratory, rerun_of=rerun_of, extra_env=extra_env,
            extra_files=extra_files or {})
        rec = res.record()
        self.journal.finish(oid, rec)
        return rec

    # The adapter action: runs the state's catalog entry once per visit
    # (harness.entries.step), journaled so a resumed run takes up a finished entry run's
    # record instead of running it again. What it produced and how it ended set
    # step_done or step_failed, the guards every agent step's transitions read; an entry
    # that could not be started at all also opens a blocker naming why.
    async def _a_adapter(self, name: str, st: loopspec.State) -> None:
        from harness.entries import step as entry_step

        oid = self._op(name, "adapter", {"e": st.entry, "p": st.entry_point})
        rec = self.journal.take_up(oid)
        if rec is None:
            self.journal.start(oid, "adapter", state=name)
            rec = await asyncio.to_thread(entry_step.run_state, self, name, st, oid)
            self.journal.finish(oid, rec)
        ok = rec.get("status") == "completed"
        self.facts["step_done"] = ok
        self.facts["step_failed"] = not ok
        self.facts.setdefault("entry_runs", {})[name] = rec
        if rec.get("blocker"):
            self._blocker(str(rec["blocker"]), str(rec.get("detail") or
                                                   "the entry could not be started"))

    # The measure action. Diagnose-and-repair purposes go to repair.measure. Otherwise each
    # protected command (_commands) runs on each target (_targets) with its seeds
    # (_jobs_for), at most the concurrency bound at once, then the evaluator's correctness
    # tests (_correctness); _after_measure reads the batch.
    # A rubric loop without mechanical criteria measures nothing (the Evaluator scores every
    # criterion). Nothing else to measure opens a blocker: tool_defect (the run's own
    # output) when a state produces the protocol, else missing_context.
    # A measurement counts as progress when its (purpose, tree, command, seed) is new or its
    # tree cannot be read; in a machine with a select state a candidate score never counts
    # here.
    # Errors: measure.MeasureError through _correctness is not caught here.
    # Side effects: measurements kept and recorded once each; facts mechanical for rubric
    #   commands; an environment blocker per failed run whose stderr shows an environment
    #   problem; a MeasureError from the commands becomes a tool_defect blocker and ends the
    #   action.
    async def _a_measure(self, name: str, st: loopspec.State) -> None:
        purpose = st.purpose
        if purpose in repair.PURPOSES:
            # Fix a bug's runs (reproduction, before/after, the
            # original suite): harness.loop.repair, which records them.
            try:
                await repair.measure(self, name, st)
            except measure.MeasureError as exc:
                self._blocker("tool_defect", f"Haskap defect: measurement harness: {exc}")
            return
        cmds = self._commands(purpose)
        if not cmds and purpose == "candidate" and self.ticket.evaluator is None and self._rubric():
            # A rubric loop whose rubric has no mechanical criterion: the
            # Evaluator scores every criterion, so nothing is Haskap's to
            # measure here. Never "the task names no evaluator": that blocker
            # would become the stall's cause.
            self.facts["mechanical"] = {}
            self.facts["mechanical_for"] = (self.doc["artifacts"].get("current") or {}).get(
                "candidate_id", "")
            return
        if not cmds:
            produced = [s_ for s_ in self.spec.states.values() if s_.schema_ == "PreregistrationOut"]
            if produced:
                # The protocol is the run's own (designed): what Haskap's
                # records say about why it has no command.
                why = []
                proto = self.facts.get("protocol") or (self.facts.get("prereg") or {}).get("protocol")
                if proto is not None and not (proto.get("conditions") or []):
                    why.append("the protocol the run produced names no command to run")
                self._blocker("tool_defect", f"Nothing to measure for {purpose}: the run produced no "
                              "command to measure" + (f" ({'; '.join(why)})" if why else ""),
                              run_output=True)
            else:
                self._blocker("missing_context", f"Nothing to measure for {purpose}: the task names "
                              "no evaluator")
            return
        timeout = int((self.facts.get("frozen_protocol") or {}).get("timeout_s")
                      or loopspec.MEASURE_TIMEOUT_DEFAULT)
        targets = self._targets(purpose)
        sem = asyncio.Semaphore(int(self.doc["bounds"]["limits"]["concurrency"]))
        extra = None
        if purpose == "analysis":
            extra = self._analysis_files("candidate")
        jobs = []
        for cid, commit in targets:
            for cmd in cmds:
                for c_, seed in self._jobs_for(cmd, purpose):
                    jobs.append((cid, commit, c_, seed))

        # Runs one measurement job under the concurrency semaphore.
        async def one(job):
            cid, commit, cmd, seed = job
            async with sem:
                return await self._measure_one(name, purpose=purpose, cid=cid, commit=commit,
                                               cmd=cmd, seed=seed, timeout=timeout,
                                               extra_files=extra)

        try:
            recs = await asyncio.gather(*(one(j) for j in jobs))
        except measure.MeasureError as exc:
            self._blocker("tool_defect", f"Haskap defect: measurement harness: {exc}")
            return
        tests = await self._correctness(name, purpose, targets)
        if any(c_["id"].startswith("rubric:") for c_ in cmds):
            cur = (self.doc["artifacts"].get("current") or {}).get("candidate_id", "")
            self.facts["mechanical"] = {
                r["command_id"].split(":", 1)[1]: _rubric_score(r)
                for r in recs if r["command_id"].startswith("rubric:")}
            self.facts["mechanical_for"] = cur
        known = {m["measurement_id"] for m in self.doc.get("measurements") or ()}
        for r in recs:
            if r["measurement_id"] not in known:
                self.doc.setdefault("measurements", []).append(r)
                self._record(events.Measurement(ticket_id=self.tid, **{
                    k: r[k] for k in ("measurement_id", "purpose", "candidate_id", "commit",
                                      "command_id", "protected_sha256", "seed", "env_sha256",
                                      "metrics", "exit_code", "seconds", "raw_ref", "exploratory",
                                      "rerun_of")}))
                seen_inputs = self.facts.setdefault("measured_inputs", [])
                tree = self._tree_sha(r['commit'])
                key = f"{purpose}|{tree}|{r['command_id']}|{r['seed']}"
                # A tree that cannot be read is unknown: never inputs measured before.
                if (not tree or key not in seen_inputs) and (purpose != "candidate" or not any(
                        s_.action == "select" for s_ in self.spec.states.values())):
                    # A measurement on inputs not measured before (the same tree,
                    # command and seed measured again is not); in an optimisation
                    # a candidate's score counts only when it improves the best.
                    self._progress(f"measurement {r['measurement_id']} ({purpose})")
                seen_inputs.append(key)
            if r["exit_code"] != 0:
                cause = "environment" if detectors._ENV.search(r.get("stderr_tail", "")) else ""
                if cause:
                    self._blocker("environment", f"{r['command_id']}: {r['stderr_tail'][-300:]}",
                                  [self._ref(r["raw_ref"])])
        self._after_measure(purpose, recs, tests)

    # Runs the evaluator's correctness tests (pytest, journalled, 600 s) on each target for
    # a baseline, candidate or verification measurement.
    # Returns: {candidate id: exit code was 0}; {} when the evaluator has no tests or the
    #   purpose is another.
    # Errors: measure.MeasureError through _measure_one.
    # Side effects: new measurements kept and recorded.
    async def _correctness(self, name: str, purpose: str, targets) -> dict[str, bool]:
        ev = self.ticket.evaluator
        if ev is None or not ev.tests or purpose not in ("baseline", "candidate", "verification"):
            return {}
        out = {}
        argv = ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider", *ev.tests]
        for cid, commit in targets:
            r = await self._measure_one(name, purpose=purpose, cid=cid, commit=commit,
                                        cmd={"id": "tests", "argv": argv}, seed=None, timeout=600)
            out[cid] = r["exit_code"] == 0
            known = {m["measurement_id"] for m in self.doc.get("measurements") or ()}
            if r["measurement_id"] not in known:
                self.doc.setdefault("measurements", []).append(r)
                self._record(events.Measurement(ticket_id=self.tid, **{
                    k: r[k] for k in ("measurement_id", "purpose", "candidate_id", "commit",
                                      "command_id", "protected_sha256", "seed", "env_sha256",
                                      "metrics", "exit_code", "seconds", "raw_ref", "exploratory",
                                      "rerun_of")}))
        return out

    # Returns the absolute target: the one fixed from a relative target (_fix_target), else
    # the ticket evaluator's target; None without either.
    def _target(self) -> float | None:
        fixed = self.facts.get("target")
        if fixed:
            return float(fixed["value"])
        ev = self.ticket.evaluator
        return ev.target if ev is not None else None

    # Fixes a relative target (the evaluator's target_ratio) as a number from the baseline
    # median, once, before any candidate is scored: baseline / ratio for a min metric,
    # baseline * ratio for max. Once set it is never recomputed.
    # Side effects: facts target, a LoopTargetSet record and progress; an environment
    #   blocker when the baseline median is missing or not positive.
    def _fix_target(self, recs: Sequence[Mapping]) -> None:
        ev = self.ticket.evaluator
        if ev is None or ev.target_ratio is None or self.facts.get("target"):
            return
        base = (self.facts.get("baseline") or {}).get("median")
        if base is None or not base > 0:
            self._blocker("environment", f"the baseline gave no positive {ev.metric}, so the "
                          f"target {ev.target_ratio:g} times better cannot be fixed")
            return
        value = base / ev.target_ratio if ev.direction == "min" else base * ev.target_ratio
        self.facts["target"] = {"value": value, "ratio": ev.target_ratio, "baseline": base,
                                "fixed_at_version": self.version + 1}
        self._record(events.LoopTargetSet(
            ticket_id=self.tid, metric=ev.metric, direction=ev.direction, ratio=ev.target_ratio,
            baseline=base, target=value,
            measurement_ids=[r["measurement_id"] for r in recs if r.get("command_id") != "tests"]))
        self._progress(f"target fixed: {ev.metric} {'<=' if ev.direction == 'min' else '>='} "
                       f"{value:.6g} ({ev.target_ratio:g} times the baseline {base:.6g})")

    # Finds commands whose successful seeded runs (same purpose, command and candidate, at
    # least two distinct seeds) reported identical metrics: the command ignores HASKAP_SEED,
    # so the runs are repeats, not independent seeds.
    # Side effects: adds the command to facts seed_ignored (read by _replication_basis); one
    #   non-blocking unsupported_claim finding per such group.
    def _seed_check(self, recs: Sequence[Mapping]) -> None:
        by: dict[tuple, list[Mapping]] = {}
        for r in recs:
            if r["command_id"] == "tests" or r.get("seed") is None or r["exit_code"] != 0 \
                    or not r.get("metrics"):
                continue
            by.setdefault((r["purpose"], r["command_id"], r.get("candidate_id", "")), []).append(r)
        ignored = self.facts.setdefault("seed_ignored", [])
        for (purpose, cmd, _cid), rows in by.items():
            if len({r["seed"] for r in rows}) < 2:
                continue
            if len({json.dumps(r["metrics"], sort_keys=True) for r in rows}) == 1:
                if cmd not in ignored:
                    ignored.append(cmd)
                self._finding(detectors.Finding(
                    "unsupported_claim", tuple(self.facts.get("focus") or ()),
                    f"'{cmd}' reported identical metrics for seeds "
                    f"{', '.join(str(r['seed']) for r in rows[:6])}: it ignores HASKAP_SEED, so these "
                    f"{purpose} runs are repeats of one result, not independent seeds", (),
                    blocking=False))

    # Separates what replicated the result from what only re-ran it, from the measurements.
    # Independent: each preregistered condition whose id contains "replic"; and Haskap's
    #   replication runs of a condition when no seed was ignored, the seeds reached the
    #   command (seed_mode per_run, or {seeds} in its argv) and the results differ from the
    #   first runs.
    # Reproducibility: every other condition Haskap re-ran ("identical output" or
    #   "differed").
    # Returns: {"independent": [words], "reproducibility": [words]}.
    def _replication_classes(self) -> dict[str, list[str]]:
        pre = self.facts.get("prereg") or {}
        proto = self.facts.get("frozen_protocol") or pre.get("protocol") or {}
        metric = (pre.get("primary_metric") or {}).get("name", "")
        ms = self.doc.get("measurements") or []

        # Lists the metrics of cmd's successful runs for purpose, each as sorted-key JSON.
        def results(cmd: str, purpose: str) -> list[str]:
            return [json.dumps(m["metrics"], sort_keys=True) for m in ms
                    if m["command_id"] == cmd and m["purpose"] == purpose and m["exit_code"] == 0]

        # Says the primary metric's values (else the alphabetically first metric's) of the
        # first six successful runs of cmd for purpose; "no result" without any.
        def said(cmd: str, purpose: str) -> str:
            runs = [m["metrics"] for m in ms if m["command_id"] == cmd and m["purpose"] == purpose
                    and m["exit_code"] == 0 and m["metrics"]]
            if not runs:
                return "no result"
            key = metric if metric in runs[0] else min(runs[0])
            return f"{key} " + ", ".join(_number_words(r.get(key)) if isinstance(r.get(key), (int, float))
                                         else str(r.get(key)) for r in runs[:6])

        independent, reproduced = [], []
        conds = [c.get("id", "") for c in proto.get("conditions") or []]
        for cid in conds:
            if "replic" in cid.lower():
                independent.append(f"the preregistered '{cid}' condition ({said(cid, 'candidate')})")
        argv = {c.get("id", ""): " ".join(c.get("argv") or []) for c in proto.get("conditions") or []}
        for cid in conds:
            again, first = results(cid, "replication"), results(cid, "candidate")
            if not again:
                continue
            # Seeds Haskap set and the command took: one per run, or the
            # whole fresh set passed as '{seeds}'.
            honoured = not self.facts.get("seed_ignored") and (
                proto.get("seed_mode", "per_run") == "per_run" or "{seeds}" in argv.get(cid, ""))
            if honoured and set(again) != set(first):
                independent.append(f"Haskap's fresh-seed runs of '{cid}' "
                                   f"(+{REPLICATION_SEED_OFFSET}; {said(cid, 'replication')})")
            else:
                reproduced.append(f"Haskap re-ran '{cid}': "
                                  + ("identical output" if set(again) == set(first) else "differed"))
        return {"independent": independent, "reproducibility": reproduced}

    # Says how replication was obtained, from the frozen protocol and facts seed_ignored.
    # Returns: one sentence; "" without a frozen protocol.
    def _replication_basis(self) -> str:
        proto = self.facts.get("frozen_protocol") or {}
        if not proto:
            return ""
        argvs = [" ".join(c.get("argv") or []) for c in proto.get("conditions") or []]
        if self.facts.get("seed_ignored"):
            return ("Haskap's per-seed runs repeated one result: the command ignored HASKAP_SEED, so "
                    "its replication seeds were nominal; any independent replication is the "
                    "script's own")
        if proto.get("seed_mode") == "script":
            if any("{seeds}" in a for a in argvs):
                return ("Haskap passed each seed set to the script ({seeds}); the replication ran the "
                        f"fresh set (+{REPLICATION_SEED_OFFSET})")
            return ("the script chose its own seeds and was run once per measurement; Haskap's seed "
                    "numbers were not used")
        return (f"Haskap ran each seed separately (HASKAP_SEED); the replication used fresh seeds "
                f"(+{REPLICATION_SEED_OFFSET})")

    # Returns (metric, direction): the evaluator's, else the preregistration's primary
    # metric ("" and "min" when it names none).
    def _metric(self) -> tuple[str, str]:
        ev = self.ticket.evaluator
        if ev is not None:
            return ev.metric, ev.direction
        pm = (self.facts.get("prereg") or {}).get("primary_metric") or {}
        return pm.get("name", ""), pm.get("direction", "min")

    # Reads a batch of measurement records into the facts. Successful runs that wrote no
    # metrics open a non-blocking finding; seeds the command ignored are checked
    # (_seed_check).
    # baseline: facts baseline (values, median, spread, noise margin, correct) and
    #   best_score, then a relative target is fixed. candidate: facts scores for each
    #   candidate built.
    # verification: the best is verified only when its re-measured median is within
    #   max(baseline margin, 25% of the recorded score) of its recorded score and its
    #   correctness tests passed; then verified_by haskap:measure, target_met, and
    #   target_reached (the best such value is kept). Otherwise the best is demoted
    #   (_demote).
    # replication and analysis results are left to the checks.
    # Side effects: facts, the best artifact, findings, progress.
    def _after_measure(self, purpose: str, recs: Sequence[Mapping], tests: Mapping[str, bool]) -> None:
        empty = [r for r in recs if r["command_id"] != "tests" and r["exit_code"] == 0
                 and not r.get("metrics")]
        if empty:
            # Ran, and reported nothing where Haskap reads it: a finding, never
            # a silent {} (the code's printed output is kept with the record).
            printed = any((self.run_dir / str(r.get("raw_ref") or "") / "stdout.txt").is_file()
                          and (self.run_dir / str(r["raw_ref"]) / "stdout.txt").read_text().strip()
                          for r in empty if r.get("raw_ref"))
            self._finding(detectors.Finding(
                "unsupported_claim", tuple(self.facts.get("focus") or ()),
                ("your code printed metrics but wrote none to $HASKAP_OUT/metrics.json"
                 if printed else "the measured code wrote no metrics to $HASKAP_OUT/metrics.json")
                + f" ({', '.join(r['measurement_id'] for r in empty[:6])})", (), blocking=False))
        self._seed_check(recs)
        metric, direction = self._metric()
        ev = self.ticket.evaluator
        by_c: dict[str, list[float]] = {}
        failed: dict[str, bool] = {}
        for r in recs:
            if r["command_id"] == "tests":
                continue
            if r["exit_code"] != 0:
                failed[r["candidate_id"] or "base"] = True
                continue
            if metric in r["metrics"]:
                by_c.setdefault(r["candidate_id"] or "base", []).append(r["metrics"][metric])
        if purpose == "baseline":
            vals = by_c.get("base", [])
            self.facts["baseline"] = {"values": vals, "median": measure.median(vals) if vals else None,
                                      "spread": measure.spread(vals),
                                      "margin": measure.margin(vals, ev.min_delta if ev else 0.0),
                                      "correct": tests.get("base", True)}
            if vals:
                self.facts["best_score"] = measure.median(vals)
            self._fix_target(recs)
            return
        if purpose == "candidate" and self.facts.get("candidates"):
            scores = self.facts.setdefault("scores", {})
            for cid in self.facts["candidates"]:
                vals = by_c.get(cid, [])
                scores[cid] = {"values": vals, "median": measure.median(vals) if vals else None,
                               "spread": measure.spread(vals), "correct": tests.get(cid, True),
                               "failed": failed.get(cid, False)}
            return
        if purpose == "verification":
            best = self.doc["artifacts"].get("best") or {}
            vals = by_c.get(best.get("candidate_id", ""), [])
            m = measure.median(vals) if vals else None
            margin = (self.facts.get("baseline") or {}).get("margin", 0.0)
            rec = (best.get("score") or {}).get(metric)
            ok = (m is not None and rec is not None and abs(m - rec) <= max(margin, abs(rec) * 0.25)
                  and tests.get(best.get("candidate_id", ""), True))
            self.facts["verified"] = bool(ok)
            if ok:
                best["verified_by"] = "haskap:measure"
                best["reverified"] = {"median": m, "measurements": [r["measurement_id"] for r in recs]}
                self._progress(f"best {best.get('candidate_id')} re-measured within the margin")
                tgt = self._target()
                self.facts["target_met"] = _meets(m, tgt, direction) if tgt is not None else \
                    bool(self.facts.get("improved_ever"))
                was = (self.facts.get("target_reached") or {}).get("value")
                if self.facts["target_met"] and (was is None or measure.better(m, was, direction, 0.0)):
                    # Verified by measurement: true whatever the reviews say
                    # later. The best such measurement is the one kept.
                    self.facts["target_reached"] = {
                        "candidate_id": best.get("candidate_id", ""), "value": m,
                        "target": tgt, "baseline": (self.facts.get("baseline") or {}).get("median")}
            else:
                self._demote(best, m, rec)
            return
        # replication and analysis results are read by the checks

    # Removes a best candidate the reviews or the gate blocked, so its repair (or another
    # candidate) is measured against the baseline, not against it: its row and an archive
    # entry say blocked; facts blocked_best keeps it named with its score and
    # re-measurement; the best is cleared, best_score reset to the baseline median and
    # target_met to False. Nothing when cid is not the best.
    def _blocked_best(self, cid: str, why: Sequence[str]) -> None:
        best = self.doc["artifacts"].get("best") or {}
        if best.get("candidate_id") != cid:
            return
        rows = {c["candidate_id"]: c for c in self.doc.get("candidates") or ()}
        if cid in rows:
            rows[cid]["outcome"] = "blocked"
        self._archive({**best, "outcome": "blocked", "why": "; ".join(why)[:600], "verified": False})
        # Kept and named: measured (verified by Haskap's re-measurement), not
        # accepted by review.
        self.facts.setdefault("blocked_best", []).append(
            {"candidate_id": cid, "commit": best.get("commit", ""), "score": best.get("score"),
             "reverified": best.get("reverified"), "why": "; ".join(why)[:600],
             **({"verified_by": best["verified_by"]} if best.get("verified_by") else {}),
             **({"weighted": best["weighted"]} if best.get("weighted") is not None else {})})
        self.doc["artifacts"]["best"] = {}
        self.facts["best_score"] = (self.facts.get("baseline") or {}).get("median")
        self.facts["target_met"] = False

    # Demotes a best whose re-measurement did not reproduce its score: counts one
    # verification repair in the used bounds (the repairs bound limits how often this can
    # happen), sets the focus to verification, marks its row and archive entry demoted and
    # opens a blocking unsupported_claim finding. The kept candidate with the best median
    # becomes the best, not yet verified; without one the best is cleared.
    # Side effects: used bounds, facts (verify_failed, target_met, focus, candidates_left),
    #   candidate rows, the archive and the ledger.
    def _demote(self, best: dict, got, recorded) -> None:
        metric, direction = self._metric()
        cid = best.get("candidate_id", "")
        self.facts["verify_failed"] = cid
        self.facts["target_met"] = False
        reps = self.doc["bounds"]["used"]["repairs"]
        reps["verification"] = int(reps.get("verification", 0)) + 1
        self.facts["focus"] = ["verification"]
        rows = {c["candidate_id"]: c for c in self.doc.get("candidates") or ()}
        if cid in rows:
            rows[cid]["outcome"] = "demoted"
        self._archive({**best, "outcome": "demoted",
                       "why": f"re-measured {got} against {recorded}: not reproduced within the margin"})
        self._finding(detectors.Finding("unsupported_claim", (),
                                        f"{cid}'s score did not reproduce in a fresh copy "
                                        f"({got} against {recorded})"), candidate_id=cid)
        scores = self.facts.get("scores") or {}
        kept = sorted((c for c in rows.values() if c.get("outcome") == "kept"
                       and scores.get(c["candidate_id"], {}).get("median") is not None),
                      key=lambda c: scores[c["candidate_id"]]["median"] * (1 if direction == "min" else -1))
        if kept:
            nxt = kept[0]
            self.doc["artifacts"]["best"] = {"candidate_id": nxt["candidate_id"], "commit": nxt["commit"],
                                             "score": {metric: scores[nxt["candidate_id"]]["median"]},
                                             "verified_by": "", "agent": nxt.get("agent"),
                                             "model": nxt.get("model")}
        else:
            self.doc["artifacts"]["best"] = {}
        self.facts["candidates_left"] = len(kept) > 1

    # Builds the raw results an analysis reads under RESULTS_DIR ($HASKAP_RESULTS): per
    # condition, the out/ files (each under 5 MB) of its successful measurements of purpose,
    # per seed in a seed-<n> folder when there are several runs, whose raw.json lists are
    # then merged into the condition's raw.json; and summary.json (_results_for_analysis). A
    # raw ref outside the run's folder is skipped (own_data.inside).
    # Returns: {relative path: text}.
    def _analysis_files(self, purpose: str) -> dict[str, str]:
        files: dict[str, str] = {}
        by_cond: dict[str, list[dict]] = {}
        for m in self.doc.get("measurements") or ():
            if m["purpose"] == purpose and m["command_id"] != "tests" and m["exit_code"] == 0:
                by_cond.setdefault(m["command_id"], []).append(m)
        for cond, ms in by_cond.items():
            merged: list = []
            for m in ms:
                from harness.runtime.own_data import inside

                # The run's own folder only (harness.runtime.own_data).
                ref = inside(self.run_dir, m["raw_ref"])
                if ref is None:
                    continue
                out = ref / "out"
                sub = f"{RESULTS_DIR}/{cond}" + ("" if len(ms) == 1 else f"/seed-{m['seed']}")
                for f in sorted(out.rglob("*")) if out.is_dir() else []:
                    if f.is_file() and f.stat().st_size < 5_000_000:
                        files[f"{sub}/{f.relative_to(out)}"] = f.read_text(errors="replace")
                raw = out / "raw.json"
                if len(ms) > 1 and raw.is_file():
                    with contextlib.suppress(ValueError):
                        data = json.loads(raw.read_text())
                        merged += data if isinstance(data, list) else [data]
            if merged:
                files[f"{RESULTS_DIR}/{cond}/raw.json"] = json.dumps(merged)
        files[f"{RESULTS_DIR}/summary.json"] = json.dumps(self._results_for_analysis(), sort_keys=True)
        return files

    # Groups the candidate and replication measurements (tests excluded) for an analysis.
    # Returns: {purpose: {command id: [{seed, metrics, exit_code, measurement_id}]}}.
    def _results_for_analysis(self) -> dict:
        out: dict[str, Any] = {}
        for m in self.doc.get("measurements") or ():
            if m["purpose"] in ("candidate", "replication") and m["command_id"] != "tests":
                out.setdefault(m["purpose"], {}).setdefault(m["command_id"], []).append(
                    {"seed": m["seed"], "metrics": m["metrics"], "exit_code": m["exit_code"],
                     "measurement_id": m["measurement_id"]})
        return out

    # Measures a rubric's mechanical criteria on the current version, one journalled run
    # each (300 s), into facts mechanical (criterion id: _rubric_score). Resets facts
    # mechanical first; nothing more without a rubric or a current commit.
    # Errors: measure.MeasureError through _measure_one.
    # Side effects: new measurements kept and recorded.
    async def _mechanical_criteria(self, name: str) -> None:
        rubric = self._rubric()
        self.facts["mechanical"] = {}
        cur = self.doc["artifacts"].get("current") or {}
        if not rubric or not cur.get("commit"):
            return
        for c in rubric.get("criteria") or []:
            if c.get("check") != "mechanical" or not c.get("command"):
                continue
            r = await self._measure_one(name, purpose="candidate", cid=cur.get("candidate_id", ""),
                                        commit=cur["commit"],
                                        cmd={"id": f"rubric:{c['id']}", "argv": shlex.split(c["command"])},
                                        seed=None, timeout=300)
            known = {m["measurement_id"] for m in self.doc.get("measurements") or ()}
            if r["measurement_id"] not in known:
                self.doc.setdefault("measurements", []).append(r)
                self._record(events.Measurement(ticket_id=self.tid, **{
                    k: r[k] for k in ("measurement_id", "purpose", "candidate_id", "commit",
                                      "command_id", "protected_sha256", "seed", "env_sha256",
                                      "metrics", "exit_code", "seconds", "raw_ref", "exploratory",
                                      "rerun_of")}))
            self.facts["mechanical"][c["id"]] = _rubric_score(r)

    # Returns the protected rubric parsed from its frozen copy, cached in facts rubric; {}
    # without a rubric or when the manifest holds no copy of it.
    # Errors: OSError and YAML errors through the read and parse.
    # Side effects: on the first parse, adds an R-<id> criterion ledger item per criterion.
    def _rubric(self) -> dict:
        if self.facts.get("rubric"):
            return self.facts["rubric"]
        if not self.ticket.rubric:
            return {}
        sha = self.manifest.files.get(self.ticket.rubric)
        if not sha:
            return {}
        import yaml

        data = yaml.safe_load((self.run_dir / measure.PROTECTED_DIR / sha).read_text()) or {}
        self.facts["rubric"] = data
        for c in data.get("criteria") or []:
            ledger.add(self.doc["ledger"], ledger.item(f"R-{c['id']}", c.get("description", ""),
                                                       "criterion", source="rubric"))
        return data

    # ---- select

    # The select action. A rubric loop selects with _select_rubric. Otherwise each candidate
    # scored this round is kept only when it has a median, its correctness tests passed, its
    # command did not fail, and it beats the reference (the best's score, else best_score)
    # by the baseline's noise margin; the reference rises with each kept one, so the last
    # kept is the best. Every candidate is archived and its attempt marked.
    # The new best is not verified until a verification measurement re-measures it;
    # target_met is set here from its unverified score (only with an evaluator).
    # Side effects: artifacts best; facts improved, improved_ever, target_met,
    #   candidates_left, parent_commits (the best and the next ranked kept or not-better
    #   candidate, else the base); clears facts candidates and verify_failed.
    async def _a_select(self, name: str, st: loopspec.State) -> None:
        metric, direction = self._metric()
        if self._rubric():
            self._select_rubric()
            return
        ev = self.ticket.evaluator
        scores = self.facts.get("scores") or {}
        rows = {c["candidate_id"]: c for c in self.doc.get("candidates") or ()}
        best = self.doc["artifacts"].get("best") or {}
        self.facts.pop("verify_failed", None)
        margin = (self.facts.get("baseline") or {}).get("margin", 0.0)
        ref = (best.get("score") or {}).get(metric) if best else self.facts.get("best_score")
        improved = False
        for cid in list(self.facts.get("candidates") or []):
            s = scores.get(cid) or {}
            row = rows.get(cid, {})
            ok = s.get("median") is not None and s.get("correct", True) and not s.get("failed")
            better = ok and ref is not None and measure.better(s["median"], ref, direction, margin)
            outcome = "kept" if better else ("rejected" if not ok else "not better")
            why = ("" if better else "correctness tests failed" if not s.get("correct", True) else
                   "the command failed" if s.get("failed") else "no measurement" if s.get("median") is None
                   else f"not better than {ref:.6g} by the margin {margin:.3g}")
            row["outcome"] = outcome
            self._archive({**row, "scores": {metric: s.get("median")}, "spread": {metric: s.get("spread")},
                           "verified": False, "why": why})
            for a in reversed(self.doc.get("attempts") or []):
                if a.get("candidate_id") == cid:
                    a["outcome"] = "verified" if better else "failed"
                    a["why"] = why
                    break
            if better:
                improved = True
                ref = s["median"]
                self.doc["artifacts"]["best"] = {"candidate_id": cid, "commit": row.get("commit", ""),
                                                 "score": {metric: s["median"]},
                                                 "spread": s.get("spread"), "verified_by": "",
                                                 "agent": row.get("agent"), "model": row.get("model")}
                self._progress(f"best is now {cid}: {s['median']:.6g}")
        self.facts["improved"] = improved
        if improved:
            self.facts["improved_ever"] = True
        best = self.doc["artifacts"].get("best") or {}
        cur = (best.get("score") or {}).get(metric) if best else None
        self.facts["target_met"] = bool(cur is not None and ev is not None
                                        and _meets(cur, self._target(), direction))
        kept = sorted((c for c in rows.values() if c.get("outcome") in ("kept", "not better")
                       and scores.get(c["candidate_id"], {}).get("median") is not None),
                      key=lambda c: scores[c["candidate_id"]]["median"] * (1 if direction == "min" else -1))
        self.facts["candidates_left"] = any(c["candidate_id"] != best.get("candidate_id")
                                            and c.get("outcome") == "kept" for c in kept)
        parents = [best["commit"]] if best.get("commit") else []
        parents += [c["commit"] for c in kept if c["commit"] not in parents][:1]
        self.facts["parent_commits"] = parents or [(self.doc["artifacts"].get("base") or {}).get("commit", "")]
        self.facts["candidates"] = []

    # A rubric loop's selection: archives each candidate of the round with its last rubric
    # scores (verified and "best" only for the current best), sets base_is_best, no
    # candidates left, and improved when the best is one of this round's candidates.
    def _select_rubric(self) -> None:
        best = self.doc["artifacts"].get("best") or {}
        self.facts["base_is_best"] = True
        self.facts["candidates_left"] = False
        for c in self.facts.get("candidates") or []:
            row = next((r for r in self.doc.get("candidates") or () if r["candidate_id"] == c), {})
            sc = (self.facts.get("rubric_scores") or {}).get(c) or [{}]
            self._archive({**row, "scores": sc[-1], "verified": c == best.get("candidate_id"),
                           "outcome": "best" if c == best.get("candidate_id") else "kept",
                           "why": ""})
        self.facts["improved"] = bool(best and best.get("candidate_id") in (self.facts.get("candidates") or []))

    # A mid-workflow Person review pauses durably until Preview has a recorded decision.
    async def _a_human(self, name: str, st: loopspec.State) -> LoopEnd | None:
        from harness.loop import person_review

        return person_review.act(self, name, st)

    # ---- report

    # The report action: writes the loop's report (kind "report") and sets facts reported.
    async def _a_report(self, name: str, st: loopspec.State) -> None:
        self._write_report("report", "")
        self.facts["reported"] = True

    # Writes report.json and report.md under report_dir(): each question with its verified
    # supporting claims, the report sections (interpretation and uncertainty labelled), the
    # measurements, hypothesis verdicts and replication classes (with a preregistration),
    # the study record (science.study_record and record_lines, with a preregistration), the
    # best, the verified and unverified items, the attempts' provenance and the hand-off
    # this loop received. Also writes the combined report of a composed plan, and
    # <report_dir>/artifacts/comparison.json when there are candidates.
    # Errors: OSError through the writes.
    # Side effects: files under the run directory.
    def _write_report(self, kind: str, detail: str) -> None:
        f = self.facts
        lg = self.doc["ledger"]
        claims = f.get("claims") or {}
        qs = f.get("questions") or []
        sections = []
        for q in qs:
            ok = [c for c in claims.values() if c["question_id"] == q["id"] and c.get("verified")
                  and c.get("support") == "supports"]
            it = next((i for i in lg["items"] if i["id"] == q["id"]), {})
            sections.append({"question": q["id"], "text": q["question"], "status": it.get("status"),
                             "claims": [{"id": c["id"], "claim": c["claim"], "source_id": c["source_id"],
                                         "quote": c["quote"], "kind": c["kind"]} for c in ok],
                             "unresolved": (it.get("unresolved") or {})})
        report = {"ticket_id": self.tid, "blueprint": self.phase.blueprint, "kind": kind,
                  "detail": detail, "questions": sections,
                  "report_sections": [s for s in f.get("report") or []],
                  "interpretation_note": "Sections of kind 'interpretation' are the agents' "
                                         "interpretation, labelled; findings cite verified claims.",
                  "measurements": [{k: m[k] for k in ("measurement_id", "purpose", "candidate_id",
                                                      "command_id", "seed", "metrics", "exit_code")}
                                   for m in self.doc.get("measurements") or ()],
                  "hypotheses": f.get("hypothesis_verdicts") or {},
                  "replication_basis": self._replication_basis() if f.get("prereg") else "",
                  **({"independent_replication": self._replication_classes()["independent"],
                      "reproducibility_verification": self._replication_classes()["reproducibility"]}
                     if f.get("prereg") else {}),
                  **({"study": science.study_record(
                      f["prereg"], f.get("interpretation") or {}, self.doc.get("measurements") or [],
                      f.get("hypothesis_verdicts") or {}, self.doc["artifacts"].get("environment"),
                      handed=((getattr(self, "handed", None) or {}).get("report") or {}).get(
                          "claims") or ())}
                     if f.get("prereg") else {}),
                  "best": self.doc["artifacts"].get("best") or {},
                  "verified": [{"id": i["id"], "by": i["verified"].get("by")} for i in lg["items"]
                               if i["status"] == "verified"],
                  "not_verified": ledger.unmet(lg, allow_unresolved=True),
                  "provenance": [{k: a.get(k) for k in ("id", "agent", "model", "route", "state",
                                                         "outcome")} for a in self.doc.get("attempts") or ()],
                  **({"steps": steps.report_rows(self)} if self.phase.steps else {})}
        d = self.run_dir / self.report_dir()
        d.mkdir(parents=True, exist_ok=True)
        if self.handed:
            report["handoff"] = {k: self.handed.get(k) for k in ("from", "to", "artifacts", "sha256")}
            report["handoff"]["candidate"] = {k: (self.handed.get("candidate") or {}).get(k)
                                              for k in ("candidate_id", "commit", "lineage")}
        (d / "report.json").write_text(json.dumps(report, indent=1, sort_keys=True, default=str))
        # The outcome and each item's status in words (OUTCOME_WORDS, ledger.STATUS_WORDS).
        said = (self._outcome_word(kind) if kind in OUTCOME_WORDS else "Report written") + "."
        lines = [f"# {self.ticket.id}: {self.phase.name}", "", f"Outcome: {said} {detail}".strip(), ""]
        for s in sections:
            lines += [f"## {s['question']}: {s['text']}",
                      f"Status: {ledger.STATUS_WORDS.get(s['status'], s['status'])}"]
            lines += [f"- {c['claim']} [{c['source_id']}] \"{c['quote'][:200]}\"" for c in s["claims"]]
            lines.append("")
        if self.phase.steps:
            lines += steps.report_lines(self)
        for s in f.get("report") or []:
            label = {"interpretation": " (interpretation)", "uncertainty": " (uncertainty)"}.get(
                s.get("kind"), "")
            lines += [f"## {s.get('title', '')}{label}", s.get("text", ""),
                      "Rests on: " + ", ".join(s.get("claim_ids") or []), ""]
        rerun: set[str] = set()
        if f.get("prereg"):
            cls = self._replication_classes()
            lines += ["## Replication and reproducibility",
                      "Independent replication: " + ("; ".join(cls["independent"]) if cls["independent"]
                                                     else "none was preregistered or run") + ".",
                      "Reproducibility verification: " + ("; ".join(cls["reproducibility"])
                                                          if cls["reproducibility"] else "none") + ".", ""]
            rerun = {x.split("'")[1] for x in cls["reproducibility"] if "'" in x}
        if f.get("prereg"):
            lines += science.record_lines(report["study"])
        if self.doc.get("measurements"):
            lines += ["## Measurements", "| id | purpose | command | seed | metrics | exit |",
                      "|---|---|---|---|---|---|"]
            # Haskap's re-executions that only reproduced are labelled so,
            # never "replication".
            lines += [f"| {m['measurement_id']} | "
                      f"{'reproducibility re-run' if m['purpose'] == 'replication' and m['command_id'] in rerun else m['purpose']}"
                      f" | {m['command_id']} | {m['seed']} | {json.dumps(m['metrics'])} | {m['exit_code']} |"
                      for m in self.doc["measurements"]]
        if self.handed:
            lines[2:2] = [handoff.words(self.handed) + ".", ""]
        (d / "report.md").write_text("\n".join(lines) + "\n")
        if self.phase.composed:
            self._combined_report()
        if self.doc.get("candidates"):
            (d / "artifacts").mkdir(parents=True, exist_ok=True)
            (d / "artifacts" / "comparison.json").write_text(json.dumps({
                "baseline": f.get("baseline"), "best": self.doc["artifacts"].get("best"),
                "candidates": self.doc.get("candidates")}, indent=1, sort_keys=True, default=str))
        from harness.record import artifacts

        current = self.doc["artifacts"].get("current") or {}
        commit = str(current.get("commit") or "")
        report_path = self.run_dir / "loop" / "report.md" if self.phase.composed else d / "report.md"
        artifacts.record(self.run_dir, name="report.md", kind="report", step=self.phase.name,
                         store=str(report_path.relative_to(self.run_dir)), agent="Haskap",
                         commit=commit, tree=self._tree_sha(commit) if commit else "", final=True)

    # Returns where this loop's report goes, relative to the run directory: loop/ for a plan
    # of one loop; loop/phases/<index>-<blueprint> in a composed plan, so no loop's report
    # is ever written over another's.
    def report_dir(self) -> Path:
        return (Path("loop") / "phases" / f"{self.phase.index}-{self.phase.blueprint}"
                if self.phase.composed else Path("loop"))

    # Writes a composed plan's loop/report.md: every loop's report.md so far, ordered by
    # phase index, each whole and preceded by an HTML comment naming its folder. Each folder
    # is taken from this run first, then from the lineage and origin runs (_dirs).
    def _combined_report(self) -> None:
        found: dict[str, Path] = {}
        # This run's, then (a resumed run) the earlier loops' in its lineage.
        for root in (Path(x) / "loop" / "phases" for x in self._dirs()):
            for d in (sorted(root.iterdir()) if root.is_dir() else ()):
                if d.is_dir() and (d / "report.md").is_file():
                    found.setdefault(d.name, d / "report.md")
        order = sorted(found, key=lambda n: int(n.split("-", 1)[0]) if n.split("-", 1)[0].isdigit()
                       else 99)
        (self.run_dir / "loop" / "report.md").write_text(
            "\n".join(f"<!-- {n} -->\n" + found[n].read_text() for n in order))

    # ---- checks

    # The check action: runs _c_<check> (awaited when it returns a coroutine), then verifies
    # the process items.
    # Errors: AttributeError when the engine has no _c_<check>; others through the check.
    async def _a_check(self, name: str, st: loopspec.State) -> None:
        fn = getattr(self, f"_c_{st.check}")
        r = fn(name, st)
        if asyncio.iscoroutine(r):
            await r
        self._process_items()

    # The cad check: Haskap's own CAD check of the current candidate (harness.cad.check:
    # its source run afresh, exported, reopened, measured and rendered, bound to its commit
    # and tree), in a worker thread. Keeps what failed for the builder's next brief; the CAD
    # tools missing on this computer is a missing_capability blocker.
    async def _c_cad(self, name, st) -> None:
        from harness.cad import check as cad_check

        rec = await asyncio.to_thread(cad_check.for_engine, self)
        state_ = str(rec.get("state") or "")
        if state_ == "unavailable":
            from harness.cad import runtime as cad_runtime

            self._blocker("missing_capability", cad_runtime.MISSING.rstrip(".")
                          + (f" ({rec['detail']})" if rec.get("detail") else ""))
        failed = [f"{c.get('label') or c.get('id')}: {c.get('detail') or 'failed'}"
                  for c in rec.get("checks") or () if c.get("ok") is False]
        failed += [f"{k}: {v.get('detail') or 'failed'}"
                   for k, v in (rec.get("criteria") or {}).items()
                   if isinstance(v, dict) and v.get("result") == "failed"]
        if state_ == "error" and rec.get("error"):
            failed.append(str(rec["error"]))
        self.facts.setdefault("cad_check", {})["failed"] = failed[:12]
        self._progress(f"CAD check {state_ or 'done'} on "
                       f"{str((rec.get('candidate') or {}).get('commit') or '')[:12]}")

    # Returns the writing state whose declared source a render check verifies.
    def _render_base(self, name: str, st) -> tuple[str, str]:
        source_kind = {"latex": "latex-source", "diagram": "diagram-source",
                       "figure": "figure-source"}[st.check]
        base = next((state_name for state_name, state_ in self.spec.states.items()
                     if any(o.get("kind") == source_kind
                            for o in steps.info(self, state_).get("outputs") or ())),
                    name.removesuffix("-" + st.check))
        return base, source_kind

    # Renders Author or Illustrator sources and records each output as a follower of its source.
    # A figure reads only Haskap's staged recorded outputs; a paper's numbers come from the same
    # records, and its handed figures are materialized from digest-checked snapshots.
    def _render_artifacts(self, name: str, st) -> None:
        from harness.record import artifacts as artifact_records
        from harness.workflow import artifacts as kinds_mod

        check_id = st.check
        base, source_kind = self._render_base(name, st)
        info = steps.info(self, self.spec.states[base])
        cur = self.doc["artifacts"].get("current") or {}
        commit = str(cur.get("commit") or "")
        tree = self._tree_at(commit)
        source_row = next((a for a in reversed(artifact_records.listing(self.run_dir))
                           if a.get("kind") == source_kind and
                           (not commit or (a.get("latest") or {}).get("commit") == commit)), None)
        if source_row is None:
            raise ValueError(f"no recorded {source_kind} is bound to this step")
        source_version = int(source_row.get("latest_version") or 1)
        out_dir = self.run_dir / "loop" / "render" / f"{self._visit(name)}-{base}"
        recorded_dir, values = self._recorded(out_dir / handoff.RECORDED_DIR)
        if check_id == "latex":
            from harness.writing import latex

            if (getattr(self, "handed", {}) or {}).get("rendered"):
                try:
                    handoff.materialize(self.handed, tree, dirs=self._dirs())
                except ValueError as exc:
                    raise latex.RenderError(str(exc)) from exc
            entry = str(info.get("entry") or next((o.get("path") for o in info.get("outputs") or ()
                                                   if o.get("kind") == source_kind and o.get("path")),
                                                  "main.tex"))
            result = latex.compile_document(tree, entry=entry, template=str(info.get("template") or ""),
                                            recorded=values, out_dir=out_dir)
            outputs = [(result["pdf"], "paper")]
        elif check_id == "diagram":
            from harness.writing import diagrams

            path = next((o.get("path") for o in info.get("outputs") or ()
                         if o.get("kind") == source_kind and o.get("path")), "")
            result = diagrams.render(tree / path, out_dir=out_dir)
            outputs = [(result["svg"], "diagram"), (result["pdf"], "diagram")]
        else:
            from harness.writing import figures

            path = next((o.get("path") for o in info.get("outputs") or ()
                         if o.get("kind") == source_kind and o.get("path")), "")
            figure_spec = json.loads((tree / path).read_text(encoding="utf-8"))
            data_ref = str(figure_spec.get("data") or figure_spec.get("source") or "")
            data_path = recorded_dir / data_ref
            try:
                data_path.resolve().relative_to(recorded_dir.resolve())
            except ValueError:
                raise figures.RenderError(
                    f"{path} must name its data in the recorded runs ({handoff.RECORDED_DIR}/), "
                    "never a file of its own") from None
            if not data_ref or not data_path.is_file():
                raise figures.RenderError(f"{path} names no recorded run output ({data_ref or 'no data'})")
            result = figures.render(figure_spec, data_dir=recorded_dir, out_dir=out_dir)
            outputs = [(result["svg"], "figure"), (result["pdf"], "figure")]
        for path, kind in outputs:
            artifact_records.record(
                self.run_dir, name=path.name, kind=kind, step=base, store=str(path.relative_to(self.run_dir)),
                agent="Haskap", commit=commit, tree=self._tree_sha(commit),
                source_artifact=source_row["id"], source_version=source_version,
                elements=result["elements"], final=True)
        self.facts.setdefault("render_provenance", {})[base] = result["provenance"]
        failed = self.facts.get("render_failed")
        sid = getattr(self.spec.states[base], "step", "") or base
        if isinstance(failed, dict):
            failed.pop(sid, None)
        self.facts["verified"] = True
        self._progress(f"{kinds_mod.words(source_kind)} rendered offline")

    # Stages this phase's own and handed measurements as measurements.json and each run's kept
    # outputs under recorded/<measurement id>/. JSON rows get their run identities from Haskap's
    # record, not from the writer. Returns the staging directory and every value it holds.
    def _recorded(self, where: Path) -> tuple[Path, list]:
        own = handoff.measurements_of(self.doc, self.run_dir)
        handed = getattr(self, "handed", {}) or {}
        runs = {m["measurement_id"]: m for m in [*(handed.get("measurements") or ()), *own]}
        if where.exists():
            shutil.rmtree(where)
        where.mkdir(parents=True)
        rows, values = [], []
        dirs = self._dirs() if hasattr(self, "_dirs") else [self.run_dir]
        for mid, m in runs.items():
            run_id = str(m.get("run_id") or mid)
            rows.append({"measurement_id": mid, "run_id": run_id, "purpose": m.get("purpose"),
                         "seed": m.get("seed"), "exit_code": m.get("exit_code"),
                         **(m.get("metrics") or {})})
            for f in m.get("outputs") or ():
                rel = Path(str(f.get("path") or ""))
                if not str(rel) or rel.is_absolute() or ".." in rel.parts \
                        or Path(mid).name != mid or mid in ("", ".", ".."):
                    continue
                src = None
                for directory in dirs:
                    candidate = Path(directory) / rel
                    if candidate.is_file() and not candidate.is_symlink():
                        src = candidate
                        break
                if src is None:
                    continue
                dest = where / mid / rel.name
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dest)
                if dest.suffix != ".json":
                    continue
                try:
                    data = json.loads(dest.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                values.append(data)
                listed = data if isinstance(data, list) else next(
                    (data[k] for k in ("rows", "results", "measurements", "metrics")
                     if isinstance(data, dict) and isinstance(data.get(k), list)), None)
                for row in listed or ():
                    if isinstance(row, dict):
                        row.setdefault("measurement_id", mid)
                        row.setdefault("run_id", run_id)
                dest.write_text(json.dumps(data))
        (where / handoff.MEASUREMENTS_FILE).write_text(json.dumps({"rows": rows}, indent=1))
        return where, [rows, *values]

    # A declared render failure leaves the version unverified and gives the writer its reason.
    def _c_render(self, name, st) -> None:
        try:
            self._render_artifacts(name, st)
        except (ValueError, OSError) as exc:
            base, _source_kind = self._render_base(name, st)
            base_st = self.spec.states.get(base)
            sid = getattr(base_st, "step", "") or base
            cur = self.doc["artifacts"].get("current") or {}
            self.facts["verified"] = False
            self.facts.setdefault("render_failed", {})[sid] = {
                "check": st.check, "commit": str(cur.get("commit") or ""), "why": str(exc)[:1200]}
            self._progress(f"{st.check} check failed: {str(exc)[:200]}")

    # Author: offline LaTeX compile with figure and numeric provenance.
    _c_latex = _c_render
    # Illustrator: offline Graphviz or Mermaid rendering with source elements.
    _c_diagram = _c_render
    # Illustrator: recorded-data figures with per-point provenance.
    _c_figure = _c_render

    # The proofs re-run (security testing, harness.workflow.composed._proof_rerun): Haskap
    # starts a fresh sealed copy of the application (harness.specialists.proofs, on the Step-1
    # sealed network namespace) and re-runs every proof against it. The find phase (after the
    # Attacker unit) re-runs the findings the Attackers returned on the base and keeps only the
    # ones that still exploit; the verify phase (after the Builder) re-runs those on the current
    # candidate and clears them when none exploits. The result drives proofs_reproduced /
    # proofs_cleared. No launch information (the project does not say how the application starts)
    # or a sealed namespace that cannot be made opens a blocker: the step is refused, never run
    # without containment.
    async def _c_proofs(self, name, st) -> None:
        from harness.runtime import sealed_net
        from harness.specialists import browser
        from harness.specialists import launch as launch_mod
        from harness.specialists import proofs as proofs_mod
        from harness.workflow import composed

        verify = name.endswith(composed.PROOFS_VERIFY_SUFFIX)
        cur = self.doc["artifacts"].get("current") or {}
        commit = str(cur.get("commit") or "") if verify else ""
        tree = self._tree_at(commit)
        rec = launch_mod.resolve(tree, None)
        if rec.get("status") != "resolved" or not rec.get("services"):
            self._blocker("environment",
                          "security testing needs to know how this application starts, and the "
                          "project states none; add the launch information browser validation "
                          "uses and start again.")
            return
        if verify:
            proven = self.facts.get("proofs_proven") or []
            findings = [proofs_mod.Finding(**f) for f in proven]
        else:
            findings = self._attacker_findings()
        art = self.run_dir / "loop" / "proofs" / str(self._visit(name))
        try:
            out = await asyncio.to_thread(proofs_mod.rerun, tree, art, rec, findings)
        except sealed_net.SealedNetUnavailable as exc:
            self._blocker("missing_capability",
                          f"a sealed target could not be created for the proofs: {exc}")
            return
        except browser.BrowserError as exc:
            self._blocker("environment",
                          f"the application could not be started for the proofs: {exc}")
            return
        self.facts["proofs"] = {**out.summary(), "phase": "verify" if verify else "find",
                                "cleared": not out.reproduced, "commit": commit}
        if not verify:
            # The proven findings (with their proofs) go to the Builder and the verify re-run.
            self.facts["proofs_proven"] = [
                {"id": r.finding.id, "weakness": r.finding.weakness, "where": r.finding.where,
                 "impact": r.finding.impact, "proof": r.finding.proof} for r in out.reproduced]
        # The Attacker phase is over by the proofs re-run: tear down the run's live-terminal
        # sealed target (the broker also tears down every kept target on stop, so a crash or a
        # stop leaves no orphan namespace or process).
        with contextlib.suppress(Exception):
            getattr(self.agents, "close_attacker_sealed", lambda: None)()
        self._progress(f"proofs re-run ({'verify' if verify else 'find'}): "
                       f"{len(out.reproduced)} reproduced, {len(out.dropped)} dropped")

    # Returns the findings the Attacker steps returned: every security-findings output recorded
    # so far, parsed, with each step's ids kept apart.
    def _attacker_findings(self) -> list:
        import dataclasses

        from harness.specialists import proofs as proofs_mod

        out: list = []
        for sid, got in (self.doc["artifacts"].get("steps") or {}).items():
            for o in got.get("outputs") or ():
                if o.get("kind") != "security-findings":
                    continue
                try:
                    data = json.loads(o.get("text") or "")
                except (ValueError, TypeError):
                    continue
                for f in proofs_mod.findings_from(data):
                    out.append(dataclasses.replace(f, id=f"{sid}-{f.id}"))
        return out

    # Returns the research sources' shown texts: the injected sources when given, else
    # shown_sources over this run and its lineage.
    def _shown_sources(self) -> dict[str, str]:
        if self._sources:
            return self._sources
        return shown_sources(self.run_dir, self.lineage_dirs)

    # Reads a repository file as a research source at the run's base commit; an HTML page is
    # reduced to its text (tags removed, entities unescaped).
    # Inputs: sid as a model wrote it: repo:<path>, a repository path, or an absolute path
    #   inside the repository's working copy.
    # Returns: the text; None for a URL, an absolute path outside the repository, a path
    #   that resolves outside the base tree, or no such file.
    def _repo_source(self, sid: str) -> str | None:
        rel = sid.removeprefix("repo:")
        if not rel or "://" in rel:
            return None
        if rel.startswith("/"):
            try:
                rel = str(Path(rel).resolve().relative_to(self.repo.resolve()))
            except ValueError:
                return None
        base = self._tree_at((self.doc["artifacts"].get("base") or {}).get("commit", ""))
        p = (base / rel).resolve()
        if not p.is_relative_to(base.resolve()) or not p.is_file():
            return None
        text = p.read_text(errors="replace")
        if p.suffix in (".html", ".htm"):
            import html as _html
            import re as _re

            text = _html.unescape(_re.sub(r"<[^>]+>", " ", text))
        return text

    # Resolves a claim's source_id into texts: a recorded source's id, a repository file
    # (_repo_source), or a repository file followed by a line locator (path:6, :6-9, #L6,
    # #L6-L9). Ids that resolve to nothing are left as they are.
    # Side effects: adds the source's text to texts; for a locator, sets the claim's
    #   source_id to the file, keeps the original in cited_as and the line range in locator.
    def _cite(self, c: dict, texts: dict) -> None:
        sid = str(c.get("source_id", ""))
        if sid in texts:
            return
        got = self._repo_source(sid)
        if got is not None:
            texts[sid] = got
            return
        m = _LOCATOR.match(sid)
        if not m:
            return
        base = m.group("src")
        if base not in texts:
            got = self._repo_source(base)
            if got is None:
                return
            texts[base] = got
        c["cited_as"], c["source_id"] = sid, base
        c["locator"] = "L" + m.group("a") + (f"-L{m.group('b')}" if m.group("b") else "")

    # The citations check: resolves every claim's source (_cite), then checks each claim not
    # yet judged: its quote must be found in the shown text (detectors.unsupported_claims).
    # A claim is judged once: verified true or false is never checked again.
    # Side effects: claims' verified; findings for a failed claim, progress for a correct
    #   one.
    def _c_citations(self, name, st) -> None:
        texts = dict(self._shown_sources())
        for c in (self.facts.get("claims") or {}).values():
            self._cite(c, texts)
        for cid, c in (self.facts.get("claims") or {}).items():
            if c.get("verified") is not None:
                continue
            fs = detectors.unsupported_claims(claimed_sources=[c], sources=texts,
                                              requirement_ids=[c["question_id"]], required=False)
            c["verified"] = not fs
            if fs:
                for f in fs:
                    self._finding(f, agent=c.get("by", ""))
            else:
                self._progress(f"claim {cid} cited correctly")

    # The support_consistency check: a question with a verified supporting claim and no
    # verified contradicting one is verified; any other unverified question is a gap (its
    # contradicting claims recorded as contested). Once no progress or bound is left
    # (_bounds_ok_for_gaps is false), each gap is reported unresolved with the sources
    # tried.
    # Errors: LedgerError through _verify.
    # Side effects: ledger items and records; facts gaps.
    def _c_support_consistency(self, name, st) -> None:
        claims = self.facts.get("claims") or {}
        gaps = []
        lg = self.doc["ledger"]
        for q in self.facts.get("questions") or []:
            qc = [c for c in claims.values() if c["question_id"] == q["id"] and c.get("verified")]
            sup = [c for c in qc if c.get("support") == "supports"]
            con = [c for c in qc if c.get("support") == "contradicts"]
            it = ledger.get(lg, q["id"])
            if sup and not con:
                if it["status"] != "verified":
                    self._verify(q["id"], sup[0].get("support_by") or "haskap:citations",
                                 [f"rec:research.jsonl#{c['source_id']}" for c in sup])
            elif it["status"] != "verified":
                gaps.append(q["id"])
                if con:
                    it["contested"] = [c["id"] for c in con]
        self.facts["gaps"] = gaps
        if not self._bounds_ok_for_gaps():
            for qid in gaps:
                tried = (self.facts.get("tried_sources") or {}).get(qid, [])
                ledger.report_unresolved(lg, qid, why="contested" if ledger.get(lg, qid).get("contested")
                                         else "no verified source answered it",
                                         refs=tried, version=self.version + 1)
                self._ledger_event(qid, "unresolved_reported", "haskap:citations", tried)

    # Tells whether gaps remain and the guard "progress_made & bounds_left" holds, so
    # another round may still close them.
    def _bounds_ok_for_gaps(self) -> bool:
        return holds("progress_made & bounds_left", self.doc) and bool(self.facts.get("gaps"))

    # The report_claims check: every finding section must cite only verified claims or
    # recorded measurements (a measurement id, or its part before the first "-"); a report
    # with no sections and no measurements fails too.
    # On failure: an unsupported_claim finding; a lead next action at the first call state
    #   this state leads to (when there is one); one report repair counted in the used
    #   bounds; focus report; verified False.
    # On success: verified True; each question not verified is reported unresolved.
    # Side effects: ledger findings, next actions, items and records; used bounds; facts.
    def _c_report_claims(self, name, st) -> None:
        sections = self.facts.get("report") or []
        claims = self.facts.get("claims") or {}
        mids = {m["measurement_id"] for m in self.doc.get("measurements") or ()}
        bad = []
        for s in sections:
            if s.get("kind", "finding") != "finding":
                continue
            refs = s.get("claim_ids") or []
            okc = [r for r in refs if (claims.get(r) or {}).get("verified") or r in mids
                   or any(r == m.split("-")[0] for m in mids)]
            if not refs or len(okc) != len(refs):
                bad.append(s.get("title", "?"))
        if not sections and not self.doc.get("measurements"):
            bad.append("no report sections")
        if bad:
            fid = self._finding(detectors.Finding("unsupported_claim", (),
                                                  "Report sections without verified claims: "
                                                  + ", ".join(bad)))
            self.facts["verified"] = False
            target = next((t.target for t in st.next if self.spec.states[t.target].action == "call"),
                          None)
            if target:
                ledger.add_next_action(self.doc["ledger"], assignee="lead", requirement_ids=[],
                                       from_findings=[fid], brief="Cite verified claims in: "
                                       + ", ".join(bad), state=target, version=self.version + 1)
            self.doc["bounds"]["used"]["repairs"]["report"] = \
                int(self.doc["bounds"]["used"]["repairs"].get("report", 0)) + 1
            self.facts["focus"] = ["report"]
            return
        self.facts["verified"] = True
        self.facts["focus"] = []
        lg = self.doc["ledger"]
        # Questions left open are reported unresolved (valid where the workflow allows).
        for q in self.facts.get("questions") or []:
            it = ledger.get(lg, q["id"])
            if it["status"] not in ("verified", "unresolved_reported"):
                tried = (self.facts.get("tried_sources") or {}).get(q["id"], [])
                ledger.report_unresolved(lg, q["id"], why="no verified source answered it",
                                         refs=tried, version=self.version + 1)
                self._ledger_event(q["id"], "unresolved_reported", "haskap:citations", tried)

    # The preregistration_freeze check. Without a preregistration: a tool_defect blocker
    # (the run's own output) and envelope_exceeded. Needs beyond the local envelope (a GPU,
    # memory or CPU above loopspec.ENVELOPE, data declared not local, a declared dependency
    # the measurement environment cannot import (science.missing_dependencies), a file
    # dataset missing from the current or base commit) become one environment blocker and
    # envelope_exceeded. The environment read (science.capabilities) is kept in facts
    # capabilities.
    # A generated dataset whose generator file is not in the commit opens a finding, not a
    # blocker.
    # Otherwise, before any experiment runs: stores the preregistration as an artifact with
    #   its sha256 (facts prereg_sha256), freezes the file datasets and generators as
    #   protected inputs (measure.freeze; the manifest and doc protected are replaced),
    #   copies its protocol to facts frozen_protocol, notes prereg_frozen_at, adds the
    #   datasets to harness.decide.protected's current set (any error there is ignored),
    #   verified True.
    # Errors: through measure.freeze.
    def _c_preregistration_freeze(self, name, st) -> None:
        pre = self.facts.get("prereg") or {}
        if not pre:
            self._blocker("tool_defect", "the design produced no preregistration to freeze",
                          run_output=True)
            self.facts["envelope_exceeded"] = True
            self.facts["envelope_detail"] = "no preregistration was produced"
            return
        comp = pre.get("compute") or {}
        need = []
        if comp.get("gpu"):
            need.append(f"needs a GPU{' with ≥ ' + str(comp.get('gpu_mem_gb')) + ' GB' if comp.get('gpu_mem_gb') else ''}")
        if int(comp.get("mem_mb") or 0) > int(loopspec.ENVELOPE["mem_mb"]):
            need.append(f"needs {comp['mem_mb']} MB of memory (local limit {loopspec.ENVELOPE['mem_mb']} MB)")
        if int(comp.get("cpu_s") or 0) > int(loopspec.ENVELOPE["cpu_s"]):
            need.append(f"needs {comp['cpu_s']} s of CPU per measurement (local limit "
                        f"{loopspec.ENVELOPE['cpu_s']} s)")
        for d in comp.get("data_not_local") or []:
            need.append(f"dataset {d} not available locally")
        # What the code imports beyond the standard library, against the
        # measurement environment as it is (never installed unasked).
        installed: tuple[str, ...] = ()
        with contextlib.suppress(Exception):
            from harness.runtime import run_python

            rp = run_python.current()
            if rp is not None:
                installed = tuple(run_python.packages(rp))
        for dep in science.missing_dependencies(pre.get("dependencies") or (), installed):
            need.append(f"needs the module {dep}, which the measurement environment does not have")
        self.facts.setdefault("capabilities", science.capabilities(loopspec.ENVELOPE))
        cur = (self.doc["artifacts"].get("current") or {}).get("commit") or \
            (self.doc["artifacts"].get("base") or {}).get("commit", "")
        tree = self._tree_at(cur)
        generators: list[str] = []
        for ds in pre.get("datasets") or []:
            if _dataset_kind(ds) == "generated":
                # Made by the experiment's own code from the seed: valid when
                # that code is in the commit (a design problem otherwise, for
                # the finding on the design; never "data not local").
                gen = _generator_file(ds)
                if gen and (tree / gen).exists():
                    generators.append(gen)
                else:
                    self._finding(detectors.Finding(
                        "unsupported_claim", tuple(self.facts.get("focus") or ()),
                        f"the generated dataset names no generator in the commit: "
                        f"{ds.get('generator') or ds.get('path') or '(none)'}"))
                continue
            if not (tree / ds.get("path", "")).exists():
                need.append(f"dataset {ds.get('path')} not available locally")
        if need:
            self.facts["envelope_exceeded"] = True
            self.facts["envelope_detail"] = "; ".join(need)
            self._blocker("environment", "; ".join(need))
            return
        self.facts["envelope_exceeded"] = False
        body = json.dumps(pre, sort_keys=True)
        self._artifact("preregistration.json", pre)
        datasets = [d["path"] for d in pre.get("datasets") or []
                    if d.get("path") and _dataset_kind(d) == "file"] + generators
        self.manifest = measure.freeze(self.run_dir, tree, [path_ for path_ in datasets],
                                       self.manifest)
        self.doc["protected"] = {"manifest_sha256": self.manifest.sha256, "paths": self.manifest.paths,
                                 "files": dict(self.manifest.files)}
        self.facts["prereg_sha256"] = _sha(body)
        self.facts["frozen_protocol"] = {**(pre.get("protocol") or {})}
        self.facts["prereg_frozen_at"] = self.version + 1
        self._progress("preregistration frozen")
        with contextlib.suppress(Exception):
            from harness.decide import protected as protected_mod

            current = list(getattr(protected_mod, "current", lambda: ())() or ())
            protected_mod.set_current(tuple(dict.fromkeys([*current, *datasets])))
        self.facts["verified"] = True

    # The exploratory_labels check: labels exploratory each candidate or replication
    # measurement (tests excluded) whose command is not a preregistered condition. Always
    # verifies.
    def _c_exploratory_labels(self, name, st) -> None:
        pre = self.facts.get("prereg") or {}
        confirm = {c["id"] for c in (pre.get("protocol") or {}).get("conditions") or []}
        for m in self.doc.get("measurements") or ():
            if m["purpose"] in ("candidate", "replication") and m["command_id"] not in confirm \
                    and m["command_id"] != "tests":
                m["exploratory"] = True
        self.facts["verified"] = True

    # The interpretation_vs_rule check. When there are replication runs and the
    # preregistered analysis has not run over them, runs it once (analysis:replication) on
    # their raw results.
    # Applies each hypothesis' falsified_if rule to the aggregated experiment and
    # replication metrics: not_supported when the rule holds, supported when it does not,
    # inconclusive without experiment data; replicated when the replication gives the same
    # verdict.
    # supported, replicated, answered and unanswered come from harness.loop.science (with
    # research questions and no hypotheses there is nothing to falsify).
    # Verdicts that differ from the interpreter's, interpretation claims citing no recorded
    # measurement, and what science.interpretation_issues refuses (a result no executed run
    # recorded, a failed run left out) open a finding, a next action for the interpreter at
    # this state and one interpretation repair in the used bounds (verified False).
    # Side effects: facts hypothesis_verdicts, supported, replicated, answered, unanswered,
    #   focus, verified (true only without a mismatch and when an interpretation was taken).
    # Errors: measure.MeasureError through _measure_one (not caught here).
    async def _c_interpretation_vs_rule(self, name, st) -> None:
        pre = self.facts.get("prereg") or {}
        argv = pre.get("analysis_argv") or []
        reps = [m for m in self.doc.get("measurements") or () if m["purpose"] == "replication"]
        if argv and reps and not any(m["command_id"] == "analysis:replication"
                                     for m in self.doc.get("measurements") or ()):
            # The preregistered analysis over the replication's raw results,
            # run by Haskap, so the rule can be applied to the replication too.
            cur = self.doc["artifacts"].get("current") or {}
            r = await self._measure_one(name, purpose="analysis", cid=cur.get("candidate_id", ""),
                                        commit=cur.get("commit", ""),
                                        cmd={"id": "analysis:replication", "argv": list(argv)},
                                        seed=None, timeout=300,
                                        extra_files=self._analysis_files("replication"))
            self.doc.setdefault("measurements", []).append(r)
            self._record(events.Measurement(ticket_id=self.tid, **{
                k: r[k] for k in ("measurement_id", "purpose", "candidate_id", "commit",
                                  "command_id", "protected_sha256", "seed", "env_sha256",
                                  "metrics", "exit_code", "seconds", "raw_ref", "exploratory",
                                  "rerun_of")}))
        interp = self.facts.get("interpretation") or {}
        given = {h["id"]: h.get("verdict") for h in interp.get("hypotheses") or []}
        verdicts, mismatches, repl = {}, [], {}
        for h in pre.get("hypotheses") or []:
            rule = h.get("falsified_if") or {}
            exp = _aggregate(self.doc.get("measurements") or (), "candidate", rule.get("metric"))
            rep = _aggregate(self.doc.get("measurements") or (), "replication", rule.get("metric"))
            if exp is None:
                verdicts[h["id"]] = "inconclusive"
            else:
                verdicts[h["id"]] = "not_supported" if _compare(exp, rule.get("op"), rule.get("value")) \
                    else "supported"
            if rep is not None:
                rv = "not_supported" if _compare(rep, rule.get("op"), rule.get("value")) else "supported"
                repl[h["id"]] = rv == verdicts[h["id"]]
            else:
                repl[h["id"]] = False
            if given.get(h["id"]) and given[h["id"]] != verdicts[h["id"]]:
                mismatches.append(f"{h['id']}: the rule gives {verdicts[h['id']]}, the interpreter "
                                  f"said {given[h['id']]}")
        ms = self.doc.get("measurements") or []
        self.facts["hypothesis_verdicts"] = verdicts
        # With research questions and no hypotheses there is nothing to
        # falsify: the study completes when its questions are answered.
        self.facts["supported"] = science.supported(pre, verdicts)
        self.facts["replicated"] = science.replicated(pre, repl, ms)
        self.facts["unanswered"] = science.unanswered(pre, interp, ms)
        self.facts["answered"] = science.answered(pre, interp, ms, verdicts)
        missing_claims = [c.get("text", "")[:80] for c in interp.get("claims") or []
                          if not set(c.get("measurement_ids") or [])
                          & {m["measurement_id"] for m in ms}]
        if missing_claims:
            mismatches.append("claims without recorded measurements: " + "; ".join(missing_claims))
        if self.facts.get("interpreted"):
            # Every stated result rests on a run Haskap executed; failed runs
            # are reported (harness.loop.science).
            mismatches += science.interpretation_issues(pre, interp, ms)
        if mismatches:
            fid = self._finding(detectors.Finding("unsupported_claim", (), "; ".join(mismatches)))
            ledger.add_next_action(self.doc["ledger"], assignee="interpreter", requirement_ids=[],
                                   from_findings=[fid], brief="; ".join(mismatches), state=name,
                                   version=self.version + 1)
            reps = self.doc["bounds"]["used"]["repairs"]
            reps["interpretation"] = int(reps.get("interpretation", 0)) + 1
            self.facts["focus"] = ["interpretation"]
            self.facts["verified"] = False
            return
        self.facts["verified"] = bool(self.facts.get("interpreted"))
        self.facts["focus"] = []

    # The milestone_coverage check: the milestones may list none of Haskap's own items
    # (detectors.haskap_items_in_milestones) and must cover every accepted requirement
    # (detectors.scope_change).
    # On failure: the findings, kept as plan refusals; a builder next action at the first
    #   call state this state leads to; one repair counted per missing requirement; verified
    #   False.
    # On success: closes the earlier plans' refusals, adds each milestone as a ledger item,
    #   sets the workflow's milestone to the first one, verified True.
    def _c_milestone_coverage(self, name, st) -> None:
        ms = self.doc.get("milestones") or []
        lg = self.doc["ledger"]
        # Haskap's own items (P-final-checks, the process items) are never a
        # milestone's: a plan assigning them goes back with the reason.
        # Coverage counts the requirements (criteria) only (scope_change).
        own = detectors.haskap_items_in_milestones(lg, ms)
        covered = [r for m in ms for r in m.get("requirement_ids") or ()]
        fs = own + detectors.scope_change(lg, current_sha256=lg["accepted_sha256"],
                                          milestone_ids=covered)
        missing = [r for f in fs for r in f.requirement_ids]
        if fs:
            fids = [self._finding(f) for f in fs]
            self.facts.setdefault("plan_refusals", []).extend(fids)
            target = next((t.target for t in st.next if self.spec.states[t.target].action == "call"),
                          None)
            if target:
                ledger.add_next_action(lg, assignee="builder", requirement_ids=missing,
                                       from_findings=fids, brief=" ".join(f.detail for f in fs),
                                       state=target, version=self.version + 1)
            reps = self.doc["bounds"]["used"]["repairs"]
            for r in missing:
                reps[r] = int(reps.get(r, 0)) + 1
            self.facts["focus"] = missing
            self.facts["verified"] = False
            return
        # The accepted plan answers the refusals of the earlier ones.
        refused = set(self.facts.pop("plan_refusals", None) or ())
        for f in lg["findings"]:
            if f["id"] in refused:
                f["open"] = False
        for m in ms:
            ledger.add(self.doc["ledger"], ledger.item(m["id"], m["title"], "milestone",
                                                       source="milestones"))
        self.facts["verified"] = True
        self.facts["focus"] = []
        self.doc["workflow"]["milestone"] = ms[0]["id"] if ms else ""
        self._progress("milestones cover every criterion")

    # The milestone_checkpoint check: when the current commit is the last verified one, the
    # current milestone is verified (its ledger item by haskap:tests) and that commit
    # becomes the run's base and the best. When no builder milestone is left, milestones of
    # Haskap's own items are marked judged_at_final (ledger.to_final). Sets the workflow's
    # milestone and verified True in either case, and writes a "milestone" checkpoint.
    # Side effects: milestones, artifacts, ledger, a run-state version.
    def _c_milestone_checkpoint(self, name, st) -> None:
        cur = self._current_milestone()
        commit = self._current_commit()
        if cur is not None and commit and self.facts.get("last_verified_commit") == commit:
            cur["status"] = "verified"
            cur["verified_version"] = self.version + 1
            cur["commit"] = commit
            with contextlib.suppress(ledger.LedgerError):
                self._verify(cur["id"], "haskap:tests", [f"rec:completeness/{(self.doc['artifacts'].get('current') or {}).get('candidate_id', '')}-r{self.iteration}"],
                             commit=commit)
            self.doc["artifacts"]["base"] = {"commit": commit,
                                             "candidate_id": (self.doc["artifacts"].get("current") or {}).get("candidate_id", "")}
            self.doc["artifacts"]["best"] = {**self._candidate_row(
                (self.doc["artifacts"].get("current") or {}).get("candidate_id", "")),
                "verified_by": "haskap:tests", "milestone": cur["id"]}
        nxt = self._current_milestone()
        if nxt is None:
            # A milestone of Haskap's own items only (a plan an earlier build
            # accepted): judged at final, never built.
            for m in self.doc.get("milestones") or ():
                if m.get("status") != "verified" and m not in _builder_milestones(self.doc):
                    m["status"] = "judged_at_final"
                    with contextlib.suppress(ledger.LedgerError):
                        ledger.to_final(self.doc["ledger"], m["id"], "Haskap's own checks, judged "
                                        "at the final verification")
        self.doc["workflow"]["milestone"] = (nxt or {}).get("id", "")
        self.facts["focus"] = []
        self.facts["verified"] = True
        self._write("milestone", checkpoint="milestone")

    # The diagnose check after a stall: gathers the signals from the records (unresolved
    # blockers by cause, failed measurements' stderr except the named tests at the base, the
    # distinct failed attempts, schema failures, placeholder or premature_completion
    # findings opened at least twice, evidence gaps, the failed final checks when the target
    # was met or confirmed, missing inputs in unresolved notes) and names the cause
    # (detectors.diagnose).
    # Side effects: facts cause, verified False, alternate_available (a strategy cause, more
    #   than one builder across the builder roles, and no alternate used yet; then
    #   alternate_used); a StallDiagnosed record; a blocker for a tool_defect, environment
    #   or missing_context cause.
    def _c_diagnose(self, name, st) -> None:
        sig = detectors.Signals()
        for b in self.doc.get("blockers") or ():
            if b.get("resolved"):
                continue
            if b["cause"] == "tool_defect" and b.get("run_output"):
                sig.run_outputs.append(b["detail"])
            elif b["cause"] == "tool_defect":
                sig.harness_faults.append(b["detail"])
            elif b["cause"] == "environment":
                sig.failure_texts.append(b["detail"])
            elif b["cause"] == "missing_context":
                sig.missing_inputs.append(b["detail"])
        for m in self.doc.get("measurements") or ():
            # The named tests failing on the base is expected (it shows what the
            # change must do): never a stall's signal.
            if m["exit_code"] != 0 and m.get("stderr_tail") and m["command_id"] != "tests:named-at-base":
                sig.failure_texts.append(m["stderr_tail"])
        attempts = [a for a in self.doc.get("attempts") or () if a.get("candidate_id")]
        failed = [a for a in attempts if a.get("outcome") in ("failed", "abandoned")]
        sig.distinct_attempts_no_progress = len({a.get("inputs_fingerprint") for a in failed})
        sig.schema_failures = int(self.facts.get("schema_failures") or 0)
        lg = self.doc["ledger"]
        repeated = {}
        for f in lg["findings"]:
            if f["detector"] in ("placeholder", "premature_completion"):
                repeated[f["detector"]] = repeated.get(f["detector"], 0) + 1
        sig.repeated_after_repair = [d for d, n in repeated.items() if n >= 2]
        sig.evidence_gaps = list(self.facts.get("evidence_gap") or [])
        if self.facts.get("confirmed") or self.facts.get("target_met"):
            # Met and confirmed, then the final checks failed with no repair
            # left: that verdict is why it stopped.
            sig.final_checks = list(self.facts.get("final_checks_failed") or [])
        for u in (self.facts.get("unresolved_notes") or {}).values():
            sig.missing_inputs += [x for x in u if "missing" in x.lower() or "not provided" in x.lower()]
        cause, signals = detectors.diagnose(sig)
        others = [a for a in (self.phase.roles.values()) if a.role == "builder"]
        self.facts["alternate_available"] = cause == "strategy" and sum(r.builders for r in others) > 1 \
            and not self.facts.get("alternate_used")
        if self.facts["alternate_available"]:
            self.facts["alternate_used"] = True
        self.facts["cause"] = cause
        action = {"quota": "the existing pause", "tool_defect": "external blocker (Haskap defect)",
                  "environment": "one environment repair, then external blocker",
                  "missing_context": "external blocker: the owner is asked for the input",
                  "strategy": "another builder or a narrower increment, else stop",
                  "model_output": "the next saved model on the chain when approved, else stop",
                  "final_checks": "stop: the outcome names the final checks that failed and "
                                  "keeps the best version"}[cause]
        self._record(events.StallDiagnosed(ticket_id=self.tid, iteration=self.iteration, cause=cause,
                                           signals=signals, action=action))
        if cause in ("tool_defect", "environment", "missing_context"):
            self._blocker(cause, signals[0] if signals else cause)
        self.facts["verified"] = False


# Returns a measured value as a person reads it: 1,979,731 for a value of a thousand or more
# (whole), else up to four significant digits (24.05, 0.9876); no exponent below 1e15.
def _number_words(x: float) -> str:
    if abs(x) >= 1000 and abs(x) < 1e15:
        return f"{x:,.0f}"
    return f"{x:.4g}"


# Tells whether claim c (as a helper returned it) is claim known again: the same claim,
# source and quotation, compared without case, surrounding space or repeated spaces; the
# source as cited or as the citations check resolved it (cited_as, source_id).
def _same_claim(known: Mapping, c: Mapping) -> bool:
    def norm(x) -> str:
        return " ".join(str(x or "").split()).casefold()

    return (norm(known.get("claim")) == norm(c.get("claim"))
            and norm(known.get("quote")) == norm(c.get("quote"))
            and norm(c.get("source_id")) in {norm(known.get("source_id")), norm(known.get("cited_as"))})


# Runs measure.run, with extra non-protected files (an analysis's raw results) written into
# an exported copy of the commit in a temporary directory, measured as that tree (no
# repository given) with its commit named: the record and its env.json keep the commit.
# Returns: the result through measure.run.
# Errors: through measure.export and measure.run.
# Side effects: a temporary directory, removed afterwards.
def _measure_with_files(run_dir, *, extra_files: Mapping[str, str], **kw):
    if not extra_files:
        return measure.run(run_dir, **kw)
    import shutil
    import tempfile

    tmp = Path(tempfile.mkdtemp(prefix="haskap-loop-art-"))
    try:
        dest = tmp / "tree"
        measure.export(run_dir, repo=kw.get("repo"), commit=kw.get("commit", ""),
                       tree=kw.get("tree"), dest=dest)
        for rel, text in extra_files.items():
            (dest / rel).parent.mkdir(parents=True, exist_ok=True)
            (dest / rel).write_text(text)
        return measure.run(run_dir, **{**kw, "repo": None, "tree": dest})
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# Returns a mechanical rubric criterion's score from its measurement: the metric named by
# the criterion id, else "score" (neither is clamped to 0-10), else 10.0 when the command
# exited 0 and 0.0 when it did not.
def _rubric_score(r: Mapping) -> float:
    cid = str(r["command_id"]).split(":", 1)[-1]
    m = r.get("metrics") or {}
    if cid in m:
        return float(m[cid])
    if "score" in m:
        return float(m["score"])
    return 10.0 if r["exit_code"] == 0 else 0.0


# Returns a rule metric's median over the successful, non-exploratory runs of purpose;
# without any, over the preregistered analysis's results (command analysis for candidate,
# analysis:<purpose> otherwise). None without a metric or values.
def _aggregate(measurements, purpose: str, metric: str | None) -> float | None:
    if not metric:
        return None
    vals = [m["metrics"][metric] for m in measurements if m["purpose"] == purpose
            and m["exit_code"] == 0 and metric in m["metrics"] and not m.get("exploratory")]
    if not vals:
        which = "analysis" if purpose == "candidate" else f"analysis:{purpose}"
        vals = [m["metrics"][metric] for m in measurements if m["purpose"] == "analysis"
                and m["command_id"] == which and m["exit_code"] == 0 and metric in m["metrics"]]
    return measure.median(vals) if vals else None


# Tells whether x op value holds for <, <=, >, >=, == or !=; False for another operator.
# Errors: ValueError or TypeError when value is not a number.
def _compare(x: float, op: str | None, value) -> bool:
    v = float(value)
    return {"<": x < v, "<=": x <= v, ">": x > v, ">=": x >= v, "==": x == v, "!=": x != v}.get(op or "", False)


_SHELLS = {"sh", "bash", "dash", "zsh"}
_OUTPUT_FLAGS = {"--out", "-o", "--output", "--out-dir", "--output-dir", "--results", "--metrics"}
_CODE_FILE = re.compile(r"\.(py|sh|r|R|jl|js|ts|pl|rb)$")
_PATHISH = re.compile(r"[\w.-]+(?:/[\w.-]+)*\.(?:py|sh|r|R|jl|js|ts|pl|rb)\b")


# Lists the repository files a command names, normalised and relative to the repository
# root. An sh/bash/dash/zsh -c script is split with shlex (on whitespace when it cannot be
# parsed). Kept: tokens with a "/" or a code file suffix. Skipped: output flags and their
# values, tokens holding "$" or "{", flags, absolute and home paths, shell operators, and
# paths that start with "..".
# Returns: the paths in order (duplicates kept).
def _argv_files(argv: Sequence[str]) -> list[str]:
    toks = [str(t) for t in argv]
    if len(toks) >= 3 and os.path.basename(toks[0]) in _SHELLS and toks[1] in ("-c", "-lc", "-ec"):
        try:
            toks = shlex.split(toks[2])
        except ValueError:
            toks = toks[2].split()
    out: list[str] = []
    skip = False
    for tok in toks:
        if skip:
            skip = False
            continue
        if tok in _OUTPUT_FLAGS:
            skip = True
            continue
        if tok.startswith("-") and "=" in tok:
            flag, _, val = tok.partition("=")
            if flag in _OUTPUT_FLAGS:
                continue
            tok = val
        if (not tok or "$" in tok or "{" in tok or tok.startswith(("-", "/", "~"))
                or tok in ("&&", "||", ";", "|")):
            continue
        if "/" in tok or _CODE_FILE.search(tok):
            p = os.path.normpath(tok)
            if not p.startswith(".."):
                out.append(p)
    return out


# Returns a dataset's kind: "generated" when declared so, when it names a generator, or when
# its source or path says synthetic or generated (answers may leave kind at its default);
# else "file".
def _dataset_kind(d: Mapping) -> str:
    if str(d.get("kind") or "") == "generated" or str(d.get("generator") or "").strip():
        return "generated"
    src = str(d.get("source") or "").lower()
    return "generated" if ("synthetic" in src or "generated" in src
                           or "generated" in str(d.get("path") or "").lower()) else "file"


# Returns a generated dataset's generator file (the part of generator before ":"), else the
# first code file path in its path field; "" when there is none.
def _generator_file(d: Mapping) -> str:
    gen = str(d.get("generator") or "").split(":", 1)[0].strip()
    if gen:
        return os.path.normpath(gen)
    m = _PATHISH.search(str(d.get("path") or ""))
    return os.path.normpath(m.group(0)) if m else ""


# Tells whether value meets target in direction (<= for min, >= for max); False for a
# missing or NaN value or a missing target.
def _meets(value: float | None, target: float | None, direction: str) -> bool:
    if value is None or target is None or (isinstance(value, float) and math.isnan(value)):
        return False
    return value <= target if direction == "min" else value >= target


# Returns the weighted mean of the rubric scores (weight 1 by default; a missing score
# counts as 0).
def _weighted(scores: Mapping[str, float], criteria: Sequence[Mapping]) -> float:
    total = sum(float(c.get("weight", 1)) for c in criteria) or 1.0
    return sum(float(scores.get(c["id"], 0)) * float(c.get("weight", 1)) for c in criteria) / total


# Tells whether an exception is an agent's durable request for a person decision.
def _is_person_pause(exc: BaseException) -> bool:
    from harness.record.budget import find_budget_error

    return getattr(find_budget_error(exc), "scope", "") == "person"


# Tells whether an exception stops the loop as a pause, with its state kept for the resume:
# a _LimitStop (a call reported a usage limit), a plan_role.PlanPaused (a plan limit or an
# expired sign-in), or a budget error in its cause chain that is a request-limit or
# resume-scope pause (request_limit.is_pause). A failure to import or inspect counts as no.
def _is_limit(exc: BaseException) -> bool:
    if isinstance(exc, _LimitStop):
        return True
    with contextlib.suppress(Exception):
        from harness.record.budget import find_budget_error
        from harness.subscription import plan_role, request_limit

        return isinstance(exc, plan_role.PlanPaused) or request_limit.is_pause(
            find_budget_error(exc))
    return False


# Raised when a bound stops the loop. bound names it; words, when set, say that a call's
# request reservation would not fit (the bound itself was not reached).
class _BoundStop(Exception):

    # Keeps the bound's name and the words.
    def __init__(self, bound: str, words: str = ""):
        super().__init__(bound)
        self.bound, self.words = bound, words


# Raised when a call result reports a usage limit; _is_limit treats it as a pause.
class _LimitStop(Exception):
    pass


# ------------------------------------------------------------------ process requirements

# Process predicate: at least one replication measurement (tests excluded) exited 0.
# Returns: (None when none is recorded, else that result; words; up to 12 measurement ids).
def _p_replicated(e: Engine) -> tuple[bool | None, str, list[str]]:
    reps = [m for m in e.doc.get("measurements") or () if m["purpose"] == "replication"
            and m["command_id"] != "tests"]
    ok = [m for m in reps if m["exit_code"] == 0]
    if not reps:
        return None, "no replication measurement recorded", []
    return bool(ok), f"{len(ok)} of {len(reps)} replication measurements completed", \
        [m["measurement_id"] for m in reps[:12]]


# Process predicate: the preregistration was frozen (facts prereg_frozen_at). It does not
# compare the freeze with the measurements' order; the machine's states set that order.
# Returns: True when frozen; False when not frozen and experiments ran; None otherwise.
def _p_preregistered(e: Engine) -> tuple[bool | None, str, list[str]]:
    frozen = e.facts.get("prereg_frozen_at")
    exps = [m for m in e.doc.get("measurements") or () if m["purpose"] in ("candidate", "replication")]
    if not frozen:
        return (False if exps else None), "the preregistration was not frozen", []
    return True, f"frozen at state version {frozen}, before any experiment", \
        [f"sha256 {e.facts.get('prereg_sha256', '')[:12]}"]


# Process predicate: every measurement ran under one protected manifest. Passes as well
# whenever a preregistration was frozen (freezing replaces the manifest mid-run), whatever
# the manifests are.
# Returns: (None when nothing was measured, else the result; words; the manifests and the
#   disqualified candidates).
def _p_evaluator_unchanged(e: Engine) -> tuple[bool | None, str, list[str]]:
    ms = [m for m in e.doc.get("measurements") or ()]
    if not ms:
        return None, "nothing was measured", []
    shas = {m["protected_sha256"] for m in ms}
    disq = [c["candidate_id"] for c in e.doc.get("candidates") or () if c.get("outcome") == "disqualified"]
    ok = len(shas) == 1 or e.facts.get("prereg_frozen_at") is not None
    return ok, ("every measurement ran under one protected manifest" if ok else
                "measurements ran under different protected manifests"), \
        [f"manifest {s[:12]}" for s in shas] + [f"disqualified {d}" for d in disq]


# Process predicate: the best result was re-measured in a fresh copy (best has reverified).
# Returns: None when no verification measurement exists; the words are the same for True and
#   False.
def _p_reverified(e: Engine) -> tuple[bool | None, str, list[str]]:
    ver = [m for m in e.doc.get("measurements") or () if m["purpose"] == "verification"]
    best = e.doc["artifacts"].get("best") or {}
    if not ver:
        return None, "the best result was not re-measured", []
    return bool(best.get("reverified")), "the best result was re-measured in a fresh copy", \
        [m["measurement_id"] for m in ver[:12]]


# Process predicate: an InterpretationOut answer was taken (facts interpretation_by names
# its agent and model). True with that name; None without one. Independence from the
# investigator is not checked here.
def _p_independent_interpretation(e: Engine) -> tuple[bool | None, str, list[str]]:
    by = e.facts.get("interpretation_by") or ""
    if not by:
        return None, "no independent interpretation recorded", []
    return True, f"interpreted by {by}", [by]


# Process predicate: every claim's citation was checked (judged either way, not necessarily
# verified). None when there are no claims.
def _p_citations_checked(e: Engine) -> tuple[bool | None, str, list[str]]:
    claims = e.facts.get("claims") or {}
    if not claims:
        return None, "no claims were checked", []
    checked = [c for c in claims.values() if c.get("verified") is not None]
    return len(checked) == len(claims), f"{len(checked)} of {len(claims)} claims' citations checked", \
        [c["id"] for c in checked[:12]]


# Process predicate: a rubric evaluation was recorded (facts last_eval). True, else None.
def _p_evaluated(e: Engine) -> tuple[bool | None, str, list[str]]:
    ev = e.facts.get("last_eval")
    if not ev:
        return None, "no rubric evaluation recorded", []
    return True, "scored against the protected rubric by the evaluator", []


# Process predicate from audit.jsonl: with blueprint_condition records, whether any was met;
# else True when delegation_finished records exist; else None. An unreadable log counts as
# no records.
def _p_delegated(e: Engine) -> tuple[bool | None, str, list[str]]:
    from harness.record.jsonl import read_jsonl

    try:
        lines = read_jsonl(e.run_dir / "audit.jsonl")
    except (OSError, ValueError):
        lines = []
    conds = [x for x in lines if x.get("event") == "blueprint_condition"]
    nodes = [x for x in lines if x.get("event") == "delegation_finished"]
    if conds:
        met = any(c.get("met") for c in conds)
        return met, "the blueprint's delegation condition was " + ("met" if met else "not met"), \
            [f"{c.get('blueprint')}: met={c.get('met')}" for c in conds[:6]]
    if nodes:
        return True, f"{len(nodes)} delegated helper result(s) recorded", \
            [str(n.get("node", "")) for n in nodes[:12]]
    return None, "no delegation was recorded", []


# Process predicate: the kept fixed evaluator's target holds on the judged version.
# Returns: None until that version was re-measured (_kept_evaluator).
def _p_evaluator_kept(e: Engine) -> tuple[bool | None, str, list[str]]:
    judged = (e.facts.get("judged") or {}).get("candidate_id", "")
    rec = (e.facts.get("kept_evaluator") or {}).get(judged)
    if rec is None:
        return None, "the fixed evaluator has not re-measured a version yet", []
    return bool(rec["met"]), rec["said"], list(rec["measurements"][:12])


# Process predicate: the final checks passed (facts gate_passed, set by a final verdict; a
# gate that failed only on human approval counts as passed). None until a gate ran. The
# facts name the current commit.
def _p_final_checks(e: Engine) -> tuple[bool | None, str, list[str]]:
    gate = e.facts.get("gate_passed")
    if gate is None:
        return None, "the final checks have not run on a candidate yet", []
    return bool(gate), ("every final check passed (only your approval is left)" if gate else
                        "a final check refused the candidate"), [f"gate on {e._current_commit()[:12]}"]


PREDICATES: dict[str, Callable[[Engine], tuple[bool | None, str, list[str]]]] = {
    "replicated": _p_replicated, "preregistered": _p_preregistered,
    "evaluator_unchanged": _p_evaluator_unchanged, "reverified": _p_reverified,
    "independent_interpretation": _p_independent_interpretation,
    "citations_checked": _p_citations_checked, "evaluated": _p_evaluated,
    "delegated": _p_delegated, "final_checks": _p_final_checks,
    "evaluator_kept": _p_evaluator_kept,
    **repair.PREDICATES,
}
# A later loop that keeps the fixed evaluator (harness.loop.handoff.KEEPS).
KEPT_EVALUATOR = ("P-evaluator-kept", ("The fixed evaluator's target still holds on the version "
                                      "offered (re-measured by Haskap)"), "evaluator_kept")

# Each workflow's process requirements: (id, text, closed predicate over records).
PROCESS: dict[str, tuple[tuple[str, str, str], ...]] = {
    "evidence-research": (("P-citations", "Every claim's citation is checked against what was read",
                           "citations_checked"),),
    "computational-research": (
        ("P-preregistered", "The hypotheses and protocol are frozen before any experiment",
         "preregistered"),
        ("P-replicated", "The experiment is replicated with fresh seeds", "replicated"),
        ("P-interpreted", "The results are interpreted independently of the investigator",
         "independent_interpretation")),
    "measured-optimization": (
        ("P-evaluator-unchanged", "The evaluator and its inputs never change", "evaluator_unchanged"),
        ("P-reverified", "The best result is re-measured in a fresh copy", "reverified")),
    "diagnose-repair": repair.PROCESS,
    "quality-refinement": (("P-evaluated", "The artifact is scored against the protected rubric",
                            "evaluated"),),
}


# Returns the blueprint's process requirements (PROCESS), with P-delegated added when the
# plan requires delegation.
def process_for(blueprint: str, *, delegated: bool = False) -> tuple[tuple[str, str, str], ...]:
    out = PROCESS.get(blueprint, ())
    if delegated:
        out = (*out, ("P-delegated", "The work is delegated as the approved plan requires", "delegated"))
    return out


# ------------------------------------------------------------------ sources

# Maps each source id in the research.jsonl source records of this run and its lineage to
# the text its agent was shown: every string in spans.jsonl, conversations/*/plan.json and
# conversations/*/events/*.json that contains the id, joined by newlines. Unreadable files
# and lines are skipped.
# Returns: {source id: text} for ids with any text; {} without sources.
def shown_sources(run_dir: Path, lineage: Sequence[Path] = ()) -> dict[str, str]:
    from harness.record.jsonl import read_jsonl

    ids: list[str] = []
    dirs = [Path(run_dir), *[Path(d) for d in lineage]]
    for d in dirs:
        with contextlib.suppress(OSError, ValueError):
            ids += [r["id"] for r in read_jsonl(d / "research.jsonl") if r.get("kind") == "source"
                    and r.get("id")]
    if not ids:
        return {}
    texts: dict[str, list[str]] = {i: [] for i in ids}

    # Adds every string under obj (dicts and lists walked) to the texts of each source id it
    # contains.
    def walk(obj):
        if isinstance(obj, str):
            for i in ids:
                if i in obj:
                    texts[i].append(obj)
        elif isinstance(obj, dict):
            for v in obj.values():
                walk(v)
        elif isinstance(obj, list):
            for v in obj:
                walk(v)

    for d in dirs:
        files = [d / "spans.jsonl", *sorted(d.glob("conversations/*/plan.json")),
                 *sorted(d.glob("conversations/*/events/*.json"))]
        for f in files:
            try:
                raw = f.read_text(errors="replace")
            except OSError:
                continue
            if not any(i in raw for i in ids):
                continue
            for line in raw.splitlines() if f.suffix == ".jsonl" else [raw]:
                with contextlib.suppress(ValueError):
                    walk(json.loads(line))
    return {i: "\n".join(t) for i, t in texts.items() if t}


# ------------------------------------------------------------------ the brief (fallback)

# Builds a plain working brief from the state document, used only when harness.context
# cannot be imported: the goal, every required item and every constraint (never cut), the
# assignment, verified items, up to 12 open findings, the last 8 attempts, the artifacts
# (cut at 1500 characters) and the iterations and requests left.
# Returns: (text, {requirements: every ledger item id, constraints: their ids, refs: []}).
def own_brief(doc: Mapping, assignment: str) -> tuple[str, dict]:
    lg = doc["ledger"]
    req = [f"{i['id']} [{i['status']}]: {i['text']}" for i in lg["items"] if i.get("required", True)]
    cons = [f"{c['id']}: {c['text']}" for c in doc.get("constraints") or ()]
    verified = [f"{i['id']} (by {i['verified'].get('by')})" for i in lg["items"]
                if i["status"] == "verified"]
    problems = [f"{f['id']} {f['detector']}: {f['detail'][:300]}" for f in ledger.open_findings(lg)][:12]
    tried = [f"{a['id']} {a.get('strategy', '')}: {a.get('outcome')} {a.get('why', '')}"[:200]
             for a in (doc.get("attempts") or [])[-8:]]
    arts = doc.get("artifacts") or {}
    lim, used = doc["bounds"]["limits"], doc["bounds"]["used"]
    parts = [
        "GOAL\n" + f"{doc['goal'].get('ticket_id')}: {doc['goal'].get('summary', '')}",
        "ACCEPTED SCOPE\n" + "\n".join(req),
        "CONSTRAINTS\n" + ("\n".join(cons) if cons else "(none)")
        + "\nThese hold for the whole run. Haskap checks them.",
        "YOUR ASSIGNMENT\n" + assignment,
        "VERIFIED SO FAR\n" + ("\n".join(verified) or "(nothing yet)"),
        "OPEN PROBLEMS AND BLOCKERS\n" + ("\n".join(problems) or "(none)"),
        "ALREADY TRIED\n" + ("\n".join(tried) or "(nothing yet)"),
        "ARTIFACTS\n" + json.dumps({k: arts.get(k) for k in ("base", "current", "best")},
                                   sort_keys=True, default=str)[:1500],
        "BOUNDS LEFT\n" + f"iterations {lim['iterations'] - used.get('iterations', 0)}, "
                          f"requests {lim['requests'] - used.get('requests', 0)}",
    ]
    text = "\n\n".join(parts) + "\n"
    return text, {"requirements": [i["id"] for i in lg["items"]],
                  "constraints": [c["id"] for c in doc.get("constraints") or ()], "refs": []}


# Returns the state's assignment text, else a default one naming the step.
def _assign_words(st: loopspec.State, name: str) -> str:
    return st.assignment or f"Carry out the '{name}' step."


# A line locator after a cited source: ``path:6``, ``path:6-9``, ``path#L6``,
# ``path#L6-L9``.
_LOCATOR = re.compile(r"^(?P<src>.+?)(?::|#L)(?P<a>\d+)(?:-L?(?P<b>\d+))?$")

# What every builder whose code Haskap measures is told.
MEASUREMENT_CONTRACT = (
    "MEASUREMENT CONTRACT: Haskap runs the measured commands itself, with HASKAP_OUT (and "
    "HASKAP_SEED) set. The code must write its numbers as flat JSON, {\"<metric>\": <number>, ...}, "
    "to $HASKAP_OUT/metrics.json, using the metric names the claims or the protocol use. Printed "
    "output is kept but is not a result.")


def _sources_words() -> str:
    from harness.sources import handed

    rows = handed()
    if not rows:
        return ""
    lines = ["APPROVED SOURCES (verified, read-only, offline):"]
    lines += [f"- {r['id']}: {r['name']} ({r['licence']}): {r['path']}" for r in rows]
    lines.append("Extract archives into your own scratch or $HASKAP_OUT, never into the commit.")
    return "\n".join(lines)


# How a claim names its source, as every research brief says it.
CITING = (
    "CITING A SOURCE: source_id is the id of a source record you fetched (as the fetch tool "
    "gave it), or the repository path of a file you read (docs/spec.html); a line locator may "
    "follow the path: docs/spec.html:6, docs/spec.html:6-9 or docs/spec.html#L6. quote is copied "
    "word for word from that source.")

# A report loop's builders (Computational research's design and analysis,
# Reproduce a result's preparation and investigation): their code is the run's
# record, not a change; Haskap measures.
RESEARCH_RECORD = (
    "YOUR WORK IS THE RUN'S RESEARCH RECORD: commit the code of this step (experiment, analysis "
    "or replication code, and its own tests if you write any) in your working copy. That commit is "
    "what Haskap freezes, measures and replicates. It is not a repository change to ship: nothing "
    "from this run is shipped. A task that says the repository stays unchanged, or that this is "
    "an experiment and a report and not a change to ship, means exactly that, never that nothing "
    "is recorded; do not keep the code elsewhere (such as $TMPDIR). Do not run the study or any "
    "measurement yourself: Haskap runs every measurement from the frozen protocol and keeps the "
    "results; a measurement you run is not recorded and is not evidence. Checking that the code "
    "runs on a tiny input, or running its own tests, is fine.")


# Builds a state's assignment for its brief (bound as Engine._assignment): the state's
# words; with a schema, the claims_done rule; per schema, what it needs (the critic's issues,
# the design rules (science.DESIGN_WORDS), the measurement environment and the dataset,
# command and seed rules for PreregistrationOut, CITING for ResearchFindingsOut, the proposed
# preregistration, the critique rules and Haskap's design issues for CritiqueOut, the frozen
# preregistration, measurements, interpretation rules and failed runs for InterpretationOut,
# the claims to judge for SupportOut, the claims to cite for ReportOut, the protected rubric
# and the version to score for EvaluationOut).
# Side effects: keeps the measurement environment read for a design in facts capabilities.
# A building state (build, or a builder call that is not read-only) gets RESEARCH_RECORD
# when the phase produces no candidate and MEASUREMENT_CONTRACT when it produces none or the
# ticket has an evaluator. A build gets the current milestone and, with an evaluator, the
# objective and the last 8 candidates. Then the repair words when diagnose-and-repair
# applies, and what the hand-off carries.
# Returns: the parts joined by blank lines.
def _assignment(e: Engine, name: str, st: loopspec.State) -> str:
    words = [_assign_words(st, name)]
    f = e.facts
    if st.schema_:
        words.append(f"Answer in the {st.schema_} form. List under completion.claims_done only "
                     "requirement ids your work meets; Haskap verifies each from its own records.")
    if st.schema_ == "PreregistrationOut" and (f.get("critique") or {}).get("issues"):
        words.append("The critic's issues to address:\n" + "\n".join(
            f"- {i['id']} ({i['severity']}): {i['detail']}" for i in f["critique"]["issues"]))
    if st.schema_ == "ResearchFindingsOut":
        words.append(CITING)
    if st.schema_ == "PreregistrationOut":
        words.append(science.DESIGN_WORDS)
        # Read once and kept with the run, so a resumed run asks in the same words.
        caps = f.setdefault("capabilities", science.capabilities(loopspec.ENVELOPE))
        words.append(science.capability_words(caps))
        words.append(
            "DATASETS AND COMMANDS: a dataset in the repository is {kind: file, path: <its path>}; "
            "data your code makes from the seed is {kind: generated, generator: '<file>:<function>'} "
            "(for example 'research/experiment.py:make_input'), and that file must be in your commit. "
            "Each condition's argv runs from the repository root and writes its numbers to "
            "$HASKAP_OUT/metrics.json (Haskap sets HASKAP_OUT and HASKAP_SEED; {seed} and {seeds} "
            "in an argument are replaced by Haskap). SEEDS: either the code reads one seed from "
            "HASKAP_SEED per run (protocol.seed_mode 'per_run': Haskap runs each seed, and replicates "
            "with fresh ones), or it takes the whole set as '{seeds}' in its argv and runs them itself "
            "(seed_mode 'script'). Never pick seeds of your own: runs Haskap could not seed are "
            "repeats, not independent replications, and the report says so.")
    if st.schema_ in ("CritiqueOut",) and f.get("prereg"):
        words.append("The proposed preregistration:\n" + json.dumps(f["prereg"], indent=1)[:6000])
        words.append(science.CRITIQUE_WORDS)
        if f.get("design_issues"):
            words.append("Haskap's own design checks found (these block the design whatever you "
                         "answer):\n" + "\n".join(f"- {t}" for t in f["design_issues"]))
    if st.schema_ == "InterpretationOut":
        words.append("The preregistration (frozen):\n" + json.dumps(f.get("prereg") or {}, indent=1)[:4000])
        ms = [{k: m[k] for k in ("measurement_id", "purpose", "command_id", "seed", "metrics", "exit_code")}
              for m in e.doc.get("measurements") or ()]
        words.append("The recorded measurements:\n" + json.dumps(ms)[:8000])
        words.append(science.INTERPRETATION_WORDS)
        failed = science.failed_runs(e.doc.get("measurements") or ())
        if failed:
            words.append("FAILED RUNS (report each under failed_runs):\n" + "\n".join(
                f"- {m['measurement_id']}: {m['command_id']} seed {m.get('seed')} exit "
                f"{m['exit_code']}: {str(m.get('stderr_tail') or '')[-200:]}" for m in failed[:20]))
    if st.schema_ == "SupportOut":
        cl = [{k: c[k] for k in ("id", "question_id", "claim", "source_id", "quote")}
              for c in (f.get("claims") or {}).values() if c.get("verified") and not c.get("support")]
        words.append("Judge whether each quote supports its claim (claim_id = id):\n"
                     + json.dumps(cl, indent=1)[:8000])
    if st.schema_ == "ReportOut":
        cl = [{k: c[k] for k in ("id", "question_id", "claim", "source_id")}
              for c in (f.get("claims") or {}).values() if c.get("verified") and c.get("support") == "supports"]
        words.append("Verified claims you may cite (claim_ids):\n" + json.dumps(cl, indent=1)[:8000])
    if st.schema_ == "EvaluationOut":
        rub = e._rubric()
        words.append("The rubric (protected):\n" + json.dumps(rub, indent=1)[:6000])
        cur = e.doc["artifacts"].get("current") or {}
        words.append(f"The version to score: {cur.get('candidate_id')} at commit {cur.get('commit', '')[:12]}")
        if st.session == "fresh" and name not in ("evaluate",):
            words.append("Score it afresh; earlier scores are not given to you.")
    ref = e.phase.roles.get(st.agent)
    builds = st.action == "build" or (st.action == "call" and ref is not None
                                      and ref.role == "builder" and not st.read_only)
    if builds and not e.phase.produces_candidate:
        words.append(RESEARCH_RECORD)
    if builds and (not e.phase.produces_candidate or e.ticket.evaluator is not None):
        words.append(MEASUREMENT_CONTRACT)
        words.append(_sources_words())
    if st.action == "build":
        ms = e._current_milestone()
        if ms:
            words.append(f"Milestone {ms['id']}: {ms['title']} (covers {', '.join(ms['requirement_ids'])}). "
                         f"Done when: {ms.get('done_when', '')}")
        ev = e.ticket.evaluator
        if ev is not None:
            words.append(f"Objective: {ev.direction}imise {ev.metric} as measured by `{ev.command}`"
                         + (f", target {e._target():g}" if e._target() is not None else
                            f", target {ev.target_ratio:g} times better than the baseline"
                            if ev.target_ratio is not None else
                            ", no target set: a verified improvement beyond the baseline's noise")
                         + ". The evaluator and its files are protected; changing them disqualifies "
                           "the candidate.")
            arch = [{k: c.get(k) for k in ("candidate_id", "outcome", "strategy")}
                    for c in (e.doc.get("candidates") or [])[-8:]]
            if arch:
                words.append("Earlier candidates (outcome and why are in the archive): "
                             + json.dumps(arch))
    if repair.applies(e):
        words += repair.assignment_words(e, name, st)
    if e.handed:
        # What an earlier workflow of the plan handed this loop, where it lands
        # (harness.loop.handoff.CONTRACTS), and for every build that descends
        # from a handed candidate, what it must keep.
        said = handoff.brief(e.handed, name, builds=st.action == "build")
        if said:
            words.append(said)
    if st.step:
        words += steps.assignment_words(e, name, st)
    return "\n\n".join(words)


Engine._assignment = _assignment
# Fix a bug (harness.loop.repair): its answers and its checks.
Engine._took_DiagnosisOut = repair.took_diagnosis
Engine._took_ReproductionOut = repair.took_reproduction
Engine._took_RepairOut = repair.took_repair
Engine._c_reproduction = repair.check_reproduction
Engine._c_repair_verdict = repair.check_repair
# A person's agent steps (harness.loop.steps): a review is a read-only call on the current
# candidate; a parallel state runs its group; their answers are checked there.
Engine._a_review = steps.act_review
Engine._a_parallel = steps.act_parallel
Engine._took_StepOut = steps.took_step
Engine._took_StepReviewOut = steps.took_review


# ------------------------------------------------------------------ the run

# The build workflow's steps a loop does not have, and why (postrun reads a
# stage_skipped in place of a call: a configured slot that did not run says so).
_STAGE_OF = {"spec": "spec", "planner": "plan", "rnd_compare": "compare",
             "synthesizer": "synthesize", "escalation": "escalate",
             "dependency_check": "dependency_check", "security_reviewer": "review",
             "architecture_reviewer": "review", "builder": "build", "evaluator": "evaluate",
             "test_engineer": "test_design", "browser_acceptance": "acceptance",
             "visual_inspector": "inspection", "documentation": "document"}
_UNUSED_WHY = {
    "compare": "a loop workflow has no research-compare step; its own states do its research",
    "synthesize": "a loop chooses from its records (its select and judge states); there is no "
                  "coordinator",
    "escalate": "a loop's ending is its recorded outcome; there is no escalation summary",
    "review": "the loop did not reach a final verdict on a candidate, where its reviews run",
    "acceptance": "the loop did not reach a final verdict on a candidate whose own tests "
                  "passed, where its browser acceptance runs",
    "inspection": "the loop did not reach a final verdict on a candidate whose own tests "
                  "passed, where its visual inspection runs",
    "test_design": "this loop builds no candidate, so no tests are written first",
    "build": "the loop did not build a candidate",
    "dependency_check": "the loop did not reach a final verdict on a candidate",
    "plan": "the run was started from a ticket", "spec": "the run was started from a ticket",
    "evaluate": "the loop made no evaluation call",
    "document": "no build of the loop committed a change the documentation rule holds for",
}


# Returns the stages no state of these phases can run: synthesize and escalate always (a
# loop has no coordinator and no escalation summary), and compare unless some role other
# than documentation is charged to it (calls._STAGE: rnd_compare and a fan-out helper are;
# a role missing there counts as compare too).
def never_run(phases) -> frozenset[str]:
    from harness.loop.calls import _STAGE

    used = {_STAGE.get(ref.role, "compare") for ph in phases for ref in ph.roles.values()
            if ref.role != "documentation"}
    return frozenset({"synthesize", "escalate"} | ({"compare"} - used))


# Records stage_skipped, with why, for every configured role and slot the loop did not use,
# so the run's integrity check reads a reason, never silence. Wanted: the configured roles,
# configured security and architecture reviewers, and the roles of budgeted stages not seen.
# A role already started or skipped (audit.jsonl) is left out.
# Inputs: only limits it to those stages (never_run, recorded at the start so a stopped run
#   still says why); researched leaves compare out (a composed plan's research phase ran
#   it).
# Side effects: StageSkipped records.
def record_unused(audit, config, ticket_id: str, iterations: int, phases,
                  only: frozenset[str] | None = None, *, researched: bool = False) -> None:
    from harness.models import Role
    from harness.record.jsonl import read_jsonl

    try:
        lines = read_jsonl(Path(audit.dir) / "audit.jsonl")
    except (OSError, ValueError):
        lines = []
    seen_roles = {str(e.get("role")) for e in lines if e.get("event") == "role_started"}
    seen_stages = {str(e.get("stage")) for e in lines if e.get("event") == "role_started"}
    skipped = {str(e.get(k)) for e in lines if e.get("event") == "stage_skipped" for k in ("stage", "role")}
    wanted: dict[str, str] = {}
    for r in getattr(config, "roles", {}) or {}:
        wanted.setdefault(getattr(r, "value", str(r)), "")
    if getattr(config, "security_reviewers", ()):
        wanted.setdefault("security_reviewer", "")
    if getattr(config, "architecture_reviewers", ()):
        wanted.setdefault("architecture_reviewer", "")
    stage_roles = {v: k for k, v in _STAGE_OF.items()}
    for stage in getattr(getattr(config, "budget", None), "stage_usd", {}) or {}:
        if stage in seen_stages or stage in skipped:
            continue
        role = stage_roles.get(stage)
        if role:
            wanted.setdefault(role, stage)
    names = ", ".join(p.blueprint for p in phases)
    for role, _ in sorted(wanted.items()):
        stage = _STAGE_OF.get(role)
        if not stage or role in seen_roles or role in skipped or (only is not None
                                                                   and stage not in only):
            continue
        if researched and stage == "compare":
            continue           # a composed plan's research phase ran it
        try:
            r = Role(role)
        except ValueError:
            continue
        audit.record(events.StageSkipped(ticket_id=ticket_id, round=iterations, stage=stage, role=r,
                                         condition=f"{_UNUSED_WHY.get(stage, 'not a step of this loop')} "
                                                   f"({names})"))
        skipped |= {role, stage}


# Tells whether the saved state shows phase index concluded: a later phase started, or it
# ended completed or with a negative result. False without a saved state.
def _phase_done(doc: Mapping | None, index: int) -> bool:
    if not doc:
        return False
    wf = doc.get("workflow") or {}
    if wf.get("phase_index", -1) > index:
        return True
    return wf.get("phase_index") == index and bool(wf.get("outcome")) \
        and (wf["outcome"].get("kind") in ("completed", "negative_result"))


# Runs a loop workflow's phases in plan order and concludes the ticket (pipeline.conclude),
# so every existing reader, ending and postrun path applies to the outcome.
# Before any work: no phases ends blocked_external (a Haskap defect); the ticket gate checks
#   scope, protected files and the loop's own inputs (a change only when some phase produces
#   a candidate), and an invalid ticket ends ticket_invalid with nothing started. The tests
#   written first run once (specialists.before_rounds) when a phase builds a candidate. The
#   saved state is the latest of this run, else of the run it resumes (an unreadable one
#   counts as none).
# A composed plan runs its research phase once first (_research_once; journalled, so a
#   resume takes it up). A delegated research plan that does not meet its condition is not
#   handed on: nothing after it starts and the run ends escalated_gate.
# Each phase the saved state shows concluded is skipped. A resumed phase takes its hand-off
#   from its own saved state; otherwise _handoff_for builds and records it, and one that
#   cannot be carried ends the run blocked_external (the later loop never starts from the
#   base instead). A later loop of a composed plan runs in its own Python environment
#   namespace; a handed candidate's dependencies are rebuilt. Every request a loop makes is
#   tagged with its index in the request ledger; whole-run bounds apply only when composed.
# The chain stops at a pause or at any outcome other than completed (handoff.CONTINUE_ON);
#   in a composed plan the phases that did not start are recorded and named in the detail.
# Returns: the TicketOutcome from pipeline.conclude: the last loop's status, iterations and
#   detail; report_ready when every phase had already concluded.
# Errors: through Engine.run (a usage limit propagates after its checkpoint) and the
#   research call.
# Side effects: audit records, run states, journals and files under the run directory; model
#   calls, builds and measurements.
async def run(*, ticket, config, config_path, stages, audit, ledger_budget=None, deadline=None,
              team=None, definition: Mapping | None = None, run_id: str, resumed_from: str = "",
              human_approved: bool = False, tracer=None, agents: Agents | None = None,
              phases: Sequence[Phase] | None = None, raised_bounds: Mapping[str, int] | None = None,
              judge_fn=None, sources: Mapping[str, str] | None = None, research=None,
              research_phase: Mapping | None = None, run_limits: Mapping[str, int] | None = None):
    from harness.pipeline import Escalation, TicketOutcome, conclude
    from harness.record import lineage
    from harness.runtime import sandbox

    run_dir = Path(audit.dir)
    runs_root = run_dir.parent
    phases = list(phases if phases is not None else phases_of(team, definition))
    if research_phase is None:
        research_phase = research_of(team, definition)
    limits_run = dict(run_limits if run_limits is not None else run_bounds_of(definition))
    composed = any(ph.composed for ph in phases)
    researches = composed and research_phase is not None and research is not None
    if not phases:
        return conclude(audit, TicketOutcome(
            ticket_id=ticket.id, status="blocked_external", rounds_used=0,
            escalation="Haskap defect: the approved plan has no loop phases"))
    # The task check every workflow runs before any work (pipeline.run_ticket,
    # run_investigation): scope, protected files, and the loop's own inputs
    # (the evaluator's and the rubric's files protected and present). A loop
    # that ships nothing is checked as a report-only task.
    from harness.decide import ticket_gate
    from harness.record import events as ev_mod

    gate_cfg = getattr(config, "gate", None)
    verdict = ticket_gate.validate(
        ticket=ticket, repo=Path(config.repo_path),
        max_files=getattr(gate_cfg, "max_diff_files", 50),
        denylist=getattr(gate_cfg, "denylist_paths", ()),
        change=any(ph.produces_candidate for ph in phases))
    if not verdict.valid:
        audit.record(ev_mod.TicketRejected(
            ticket_id=ticket.id, detail=verdict.report(),
            problems=[{"check": p_.check, "detail": p_.detail} for p_ in verdict.problems]))
        if config is not None and hasattr(config, "budget"):
            record_unused(audit, config, ticket.id, 0, phases)
        return conclude(audit, TicketOutcome(
            ticket_id=ticket.id, status="ticket_invalid", rounds_used=0,
            escalation=f"ticket {ticket.id} is malformed and no work was started: "
                       f"{verdict.report()}"))
    audit.record(ev_mod.TicketValidated(ticket_id=ticket.id))
    # The task's protected inputs, the evaluator's files and tests and the rubric
    # with them: every agent's tools refuse to change them from here on, in the
    # sandbox's mounts (harness.runtime.protected_fs) and the path guard, as in
    # pipeline.run_ticket. The judge checks the candidate too.
    from harness.decide import protected as protected_inputs

    task_ev = getattr(ticket, "evaluator", None)
    protected_inputs.set_current([
        *ticket.protected_files, *((*task_ev.files, *task_ev.tests) if task_ev else ()),
        *((ticket.rubric,) if getattr(ticket, "rubric", "") else ())])
    if config is not None and hasattr(config, "budget"):
        # What the plan never runs, said now: a stop from the run page ends
        # the run before record_unused below.
        record_unused(audit, config, ticket.id, 0, phases, only=never_run(phases),
                      researched=researches)
    # Tests written first (a stack with test-design): the build workflow's own
    # test engineer, once, before the loop's first state, with its corrections
    # and checks; a resumed run takes its finished work up. Its acceptance
    # tests are then the required checks of every verification (the judge's
    # specialists). Only a loop that builds a candidate is stacked with it.
    specialists = getattr(stages, "specialists", None)
    if specialists is not None and hasattr(specialists, "before_rounds") \
            and any(ph.produces_candidate for ph in phases):
        await specialists.before_rounds(ticket)
    origin_dir = runs_root / resumed_from if resumed_from else None
    lineage_dirs = sandbox.lineage(runs_root, resumed_from) if resumed_from else []
    from harness.record import revision as revision_mod

    rev = revision_mod.CURRENT.get()
    if rev:
        # A revision of a candidate (Request changes): a new run of the workflow on that
        # candidate. Nothing of the run it revises (or that run's own lineage) is taken
        # up: no state, no finished call or build; a resumed revision run keeps its own.
        parent = str(rev.get("parent_run_id") or "")
        gone = {parent, *(Path(d).name for d in sandbox.lineage(runs_root, parent))} \
            if parent else set()
        lineage_dirs = [d for d in lineage_dirs if Path(d).name not in gone]
        if origin_dir is not None and origin_dir.name in gone:
            origin_dir = None
    if agents is None:
        from harness.loop.calls import SdkAgents

        roles: dict[str, AgentRef] = {}
        for ph in phases:
            roles.update(ph.roles)
        agents = SdkAgents(ticket=ticket, config=config, config_path=config_path, run_id=run_id,
                           resumed_from=resumed_from, audit=audit, ledger=ledger_budget,
                           tracer=tracer, stages=stages, team=team, roles=roles,
                           definition=dict(definition or {}))
    known = None
    with contextlib.suppress(state.StateError):
        known = state.latest(run_dir) or (state.latest(origin_dir) if origin_dir else None)
    # The tree's first run, as the sandbox and the delegation tree name it.
    root_run_id = lineage.tree_root(runs_root, run_id, resumed_from)
    dirs = [run_dir, *([origin_dir] if origin_dir else []), *lineage_dirs]
    plan_handed: dict | None = None
    if researches:
        # The plan's research phase, once: a resumed run takes its finished
        # answer up from the journal (never asked again).
        plan_handed = await _research_once(research, run_dir=run_dir, audit=audit, ticket=ticket,
                                           root_run_id=root_run_id, lineage_dirs=lineage_dirs,
                                           delegated=str(research_phase.get("blueprint") or "")
                                           == "prepare-delegated")
        unmet = handoff.delegation_unmet(plan_handed)
        first = next((x for x in phases if x.handoff.get("from") == research_phase.get("blueprint")),
                     None)
        if unmet and first is not None and not _phase_started(known, first.index):
            # Its plan does not meet the delegated workflow it was approved as:
            # not handed on, and nothing after it starts (no request spent).
            from harness.workflow import blueprints as bp

            src = str(research_phase.get("blueprint") or "")
            name = bp.blueprints()[src].name if src in bp.blueprints() else src
            rest = [x for x in phases if x.index >= first.index]
            why = (f"{handoff._join([x.name for x in rest])} did not start: the plan from {name} "
                   f"does not meet the delegated workflow it was approved as ({unmet.rstrip('.')}), "
                   "so it was not handed on.")
            audit.record(events.LoopHandoff(
                ticket_id=ticket.id, outcome="stopped", from_blueprint=src, from_phase=-1,
                to_blueprint=first.blueprint, to_phase=first.index, upstream_outcome="condition_unmet",
                artifacts=list(first.handoff.get("artifacts") or ()),
                not_started=[x.blueprint for x in rest], reason=why))
            if config is not None and hasattr(config, "budget"):
                record_unused(audit, config, ticket.id, 0, phases, researched=True)
            return conclude(audit, TicketOutcome(
                ticket_id=ticket.id, status="escalated_gate", rounds_used=0, escalation=why,
                escalated=Escalation(reason="gate", detail=why)))
    end: LoopEnd | None = None
    done_docs: dict[int, Mapping] = {}
    last = next((x for x in reversed(phases) if x.final), None) if composed else None
    final_loop = ({"index": last.index, "blueprint": last.blueprint, "name": last.name,
                   "inputs": list(last.ticket_inputs or ())} if last else None)
    for n, ph in enumerate(phases):
        if _phase_done(known, ph.index):
            if known and (known.get("workflow") or {}).get("phase_index") == ph.index:
                done_docs[ph.index] = known
            continue
        handed: dict = {}
        mine = bool(known) and (known.get("workflow") or {}).get("phase_index") == ph.index
        if ph.handoff and mine and known.get("handoff"):
            # Started before (a resume): its hand-off is in its own state.
            handed = dict(known["handoff"])
            if origin_dir is not None:
                _record_handoff(handed, ph, audit=audit, ticket=ticket,
                                taken_up_from=_handed_in(origin_dir, ph))
        elif ph.handoff:
            # Made here, not taken up, unless the run resumed recorded this
            # very hand-off as handed (a defect-blocked run recorded it
            # stopped: the hand-off made after the fix is this run's own).
            handed, stop = _handoff_for(ph, phases, known, done_docs, plan_handed,
                                        dirs=dirs, run_dir=run_dir, audit=audit, ticket=ticket,
                                        taken_up_from=_handed_in(origin_dir, ph), config=config)
            if stop:
                return conclude(audit, TicketOutcome(
                    ticket_id=ticket.id, status="blocked_external", rounds_used=0,
                    escalation=stop))
        if rev and n == 0 and not mine:
            # The revision's first loop starts from the reviewed candidate, with what the
            # person asked to change (harness.loop.steps gives it to the first build).
            handed = {**handed, **_revision_handed(rev)}
        # A later loop of a composed plan works in environments of its own,
        # rebuilt from the trees it is handed and builds on the run's own
        # environment, never the earlier loop's (harness.loop.dep_handoff).
        from harness.runtime import run_python

        with run_python.namespace(dep_handoff.namespace_of(ph.index) if ph.composed else ""):
            if handed.get("candidate") and "dependencies" not in handed:
                handed["dependencies"] = dep_handoff.reconstruct(
                    handed, run_dir=run_dir, repo=Path(config.repo_path), dirs=dirs, audit=audit,
                    ticket_id=ticket.id, to_phase=ph.index, to_blueprint=ph.blueprint,
                    config=config, agent=_outgoing_agent(str(ph.handoff.get("from") or ""),
                                                         phases, done_docs))
            eng = Engine(ticket=ticket, run_dir=run_dir, audit=audit, phase=ph, agents=agents,
                         repo=Path(config.repo_path), run_id=run_id, root_run_id=root_run_id,
                         deadline=deadline, config=config, stages=stages,
                         specialists=getattr(stages, "specialists", None),
                         human_approved=human_approved, lineage_dirs=lineage_dirs,
                         origin_dir=origin_dir, raised_bounds=raised_bounds, judge_fn=judge_fn,
                         sources=sources, budget=ledger_budget, handoff=handed or None,
                         run_limits=limits_run if composed else None, final_loop=final_loop)
            from harness.subscription import request_limit

            # Every request this loop makes (its calls, builds and judge's
            # reviews, and their helpers') is tagged with it in the run's
            # request ledger, which is the loop's count.
            with request_limit.tagged(loop=ph.index):
                end = await eng.run()
        known = eng.doc
        done_docs[ph.index] = eng.doc
        if end.paused:
            break
        if end.kind not in handoff.CONTINUE_ON:
            rest = [x for x in phases[n + 1:]]
            if composed and rest:
                # The chain ends here, with this loop's outcome: what did not
                # start, and why, on the record and in the ending.
                # Blocked by a Haskap defect (stall diagnosis tool_defect, or
                # Haskap's own fault): said as Haskap's, never the work's.
                defect = end.kind == "external_blocker" and (
                    eng.facts.get("cause") == "tool_defect"
                    or str(end.detail).startswith("Haskap defect"))
                why = (handoff.defect_words(ph.name, end.detail, [x.name for x in rest]) if defect
                       else handoff.stop_words(ph.name, end.kind, eng._outcome_word(end.kind),
                                               [x.name for x in rest]))
                audit.record(events.LoopHandoff(
                    ticket_id=ticket.id, outcome="stopped", from_blueprint=ph.blueprint,
                    from_phase=ph.index, to_blueprint=rest[0].blueprint, to_phase=rest[0].index,
                    upstream_outcome=end.kind, not_started=[x.blueprint for x in rest],
                    reason=why, defect=defect))
                end.detail = f"{end.detail} {why}".strip()
            break
    if config is not None and hasattr(config, "budget"):
        record_unused(audit, config, ticket.id, end.iterations if end else 0, phases,
                      researched=plan_handed is not None)
    if end is None:
        return conclude(audit, TicketOutcome(
            ticket_id=ticket.id, status="report_ready", rounds_used=0,
            escalation="every phase had already concluded"))
    return conclude(audit, TicketOutcome(
        ticket_id=ticket.id, status=end.status, rounds_used=end.iterations,
        escalation=end.detail,
        escalated=Escalation(reason=end.reason, detail=end.detail) if end.reason else None))


# Returns the hand-off a revision run's first loop starts from (revision.CURRENT's value):
# the reviewed candidate (its commit is the loop's base; every version descends from it,
# its lineage naming it) and the revision's instructions and findings. Its environment is
# the run's own (no dependency hand-off to rebuild).
def _revision_handed(rev: Mapping) -> dict:
    base = dict(rev.get("baseline") or {})
    n = int(rev.get("revision") or 2)
    cand = {"candidate_id": str(base.get("candidate_id") or ""),
            "commit": str(base.get("commit") or ""), "tree": str(base.get("tree") or "")}
    return {"candidate": {**cand, "lineage": [{"phase": "revision",
                                               "blueprint": "revision",
                                               "run_id": str(rev.get("parent_run_id") or ""),
                                               **cand}]},
            "from": {"blueprint": "revision", "name": f"Revision {n}"},
            "revision": {"revision": n, "instructions": str(rev.get("instructions") or ""),
                         "feedback": str(rev.get("feedback") or ""),
                         "findings": str(rev.get("findings") or "")},
            "dependencies": {}}


# Returns the resumed run's id when its audit recorded the hand-off into ph as handed
# (loop_handoff outcome handed, to this blueprint and phase), else "" (also when its audit
# cannot be read). Only then is the hand-off said to be taken up from it.
def _handed_in(origin_dir: Path | None, ph: Phase) -> str:
    if origin_dir is None:
        return ""
    from harness.record.jsonl import read_jsonl

    try:
        rows = list(read_jsonl(Path(origin_dir) / "audit.jsonl"))
    except Exception:  # noqa: BLE001 - unreadable: not shown as taken up
        return ""
    handed = any(r.get("event") == "loop_handoff" and r.get("outcome") == "handed"
                 and r.get("to_blueprint") == ph.blueprint
                 and int(r.get("to_phase", -1)) == ph.index for r in rows)
    return Path(origin_dir).name if handed else ""


# Tells whether the saved state shows phase index started (its phase_index is at least
# index).
def _phase_started(doc: Mapping | None, index: int) -> bool:
    return bool(doc) and int((doc.get("workflow") or {}).get("phase_index", -1)) >= index


RESEARCH_OP = "research"


# Runs a composed plan's research and preparation once before its loops: the research call,
# its approaches recorded (approaches) and its plan journalled with the sources and searches
# research recorded, plus the delegation condition for a delegated research phase.
# A resumed run takes a finished plan up and asks nothing again; when the plan came from an
#   earlier run it records resume_take_up and stage_skipped for the compare slot.
# Returns: the plan dict {approaches, sources, searches[, delegation]}.
# Errors: through the research call.
# Side effects: journal entries, audit records; the research call's requests.
async def _research_once(research, *, run_dir: Path, audit, ticket, root_run_id: str,
                         lineage_dirs: Sequence[Path], delegated: bool = False) -> dict:
    from harness.models import Role

    j = journal.Journal(run_dir, lineage_dirs=lineage_dirs)
    oid = journal.op_id(root_run_id=root_run_id, phase="research", state=RESEARCH_OP,
                        iteration=0, kind="call", inputs={"ticket": ticket.id})
    done = j.take_up(oid)
    if done is not None:
        origin = next((Path(d).name for d in lineage_dirs
                       if any(x.get("op_id") == oid for x in journal._read(Path(d) / journal.FILE))),
                      "")
        if origin:
            audit.record(events.ResumeTakeUp(
                kind="answer", origin_run_id=origin, ticket_id=ticket.id, stage="compare",
                agent_role=Role.RND_COMPARE,
                detail=(f"Taken up from {origin}: Plan a change finished there (its plan "
                        f"is in its loop journal entry {oid}); it is not asked again and no request "
                        "is spent."), earlier=[f"loop journal {oid}"]))
            # Its slot is not called in this run: said so (the run's integrity
            # check reads a reason, never silence).
            audit.record(events.StageSkipped(
                ticket_id=ticket.id, stage="compare", role=Role.RND_COMPARE,
                condition=f"Plan a change finished in {origin}; its plan was taken up"))
        return dict(done)
    j.start(oid, "call", agent="research", state=RESEARCH_OP)
    approaches = await research()
    audit.record(events.Approaches(ticket_id=ticket.id,
                                   approaches=[a.model_dump() for a in approaches], offered=[]))
    from harness.research import evidence

    # The searches research ran, with their results and citations (untrusted
    # web data, labelled so wherever they are shown): handed on with the plan.
    plan = {"approaches": [a.model_dump() for a in approaches],
            "sources": _research_sources(run_dir), "searches": evidence.searches(run_dir)}
    if delegated:
        # Delegated research and preparation: whether its Lead Researcher's
        # plan rests on a helper's finding, as the compare stage recorded it
        # (``blueprint_condition``); the plan is handed on only when it does.
        plan["delegation"] = _delegation_of(run_dir)
    j.finish(oid, plan)
    return plan


# Returns the delegation condition the research call recorded for the Lead Researcher (the
# last blueprint_condition at stage compare) as {met, detail, helpers}; not met when none
# was recorded or the audit cannot be read.
def _delegation_of(run_dir: Path) -> dict:
    from harness.record.jsonl import read_jsonl

    try:
        rows = list(read_jsonl(Path(run_dir) / "audit.jsonl"))
    except Exception:  # noqa: BLE001 - unreadable: not shown, so not met
        rows = []
    cond = next((r for r in reversed(rows) if r.get("event") == "blueprint_condition"
                 and r.get("stage") == "compare"), None)
    if cond is None:
        return {"met": False, "detail": "no delegation condition was recorded for the Lead "
                                        "Researcher's plan", "helpers": []}
    return {"met": bool(cond.get("met")), "detail": str(cond.get("detail") or ""),
            "helpers": [{k: h.get(k) for k in ("node", "agent", "model", "route") if h.get(k)}
                        for h in cond.get("helpers") or () if isinstance(h, dict)][:12]}


# Returns the addresses of the pages and files research recorded (evidence.addresses; a page
# by its final URL).
def _research_sources(run_dir: Path) -> list[str]:
    from harness.research import evidence

    return evidence.addresses(run_dir)


# Returns (run directory, relative path) of an earlier loop's report.json: the first
# directory in dirs that has it, else the first directory.
def _report_rel(index: int, blueprint: str, dirs: Sequence[Path]) -> tuple[Path, str]:
    rel = str(Path("loop") / "phases" / f"{index}-{blueprint}" / "report.json")
    for d in dirs:
        if (Path(d) / rel).is_file():
            return Path(d), rel
    return Path(dirs[0]), rel


# Builds what phase ph is handed (handoff.payload) and records loop_handoff (handed).
# From a research phase: its plan, with no requirements or constraints carried. From a loop:
#   that loop's concluded state from this run, or the saved state when it is that phase.
# It cannot be carried, and the run ends without starting ph (never from the run's base
#   instead), when the upstream's concluded state is not on the record, a check ph must keep
#   cannot be carried, or a named artifact (candidate, report, plan) is missing; each is
#   recorded as a defect (_handoff_defect). The outgoing agent's Approve everything setting
#   creates a durable handoff request and raises PersonPaused before the record is made.
# Returns: (handed, "") or ({}, why).
def _handoff_for(ph: Phase, phases: Sequence[Phase], known: Mapping | None,
                 done_docs: Mapping[int, Mapping], plan_handed: Mapping | None, *,
                 dirs: Sequence[Path], run_dir: Path, audit, ticket,
                 taken_up_from: str = "", config=None) -> tuple[dict, str]:
    src = str(ph.handoff.get("from") or "")
    arts = list(ph.handoff.get("artifacts") or ())
    down = {"index": ph.index, "blueprint": ph.blueprint, "name": ph.name}
    outgoing = _outgoing_agent(src, phases, done_docs)
    from harness.runtime import download_scope

    level = str(download_scope._row(config, outgoing).get("interrupts") or "")
    if src in handoff.RESEARCH_PHASES:
        from harness.workflow import blueprints as bp

        name = bp.blueprints()[src].name if src in bp.blueprints() else src
        handed = handoff.payload(up={}, up_phase={"index": -1, "blueprint": src, "name": name},
                                 down=down, artifacts=arts, run_dir=run_dir,
                                 plan=plan_handed or {}, agent=outgoing, interrupts=level)
        handed["requirements"], handed["constraints"] = [], []
    else:
        up_ph = next((x for x in phases if x.blueprint == src), None)
        up_doc = (done_docs.get(up_ph.index) if up_ph is not None else None) or (
            known if up_ph is not None and known
            and (known.get("workflow") or {}).get("phase_index") == up_ph.index else None)
        if up_ph is None or not up_doc:
            return _handoff_defect(
                f"Haskap defect: {ph.name} is handed work by {_phase_name(src, up_ph)}, whose "
                "concluded state is not on the record; it does not start from the run's base "
                "instead.", ph, phases, src=src, up_ph=up_ph, artifacts=arts, audit=audit,
                ticket=ticket, taken_up_from=taken_up_from)
        rdir, rel = _report_rel(up_ph.index, up_ph.blueprint, dirs)
        keeps = list(ph.handoff.get("keeps") or ())
        handed = handoff.payload(up=up_doc, up_phase={"index": up_ph.index, "blueprint": up_ph.blueprint,
                                                      "name": up_ph.name},
                                 down=down, artifacts=arts, run_dir=rdir, report_rel=rel,
                                 keeps=keeps, evaluator=getattr(ticket, "evaluator", None),
                                 # A person's agent steps hand on their documents as a plan.
                                 plan=steps.handed_plan(up_doc) if up_ph.steps else None,
                                 agent=outgoing, interrupts=level)
        lost = [k for k in keeps if k not in (handed.get("keeps") or {})]
        if lost:
            # A check the later loop must keep, which the hand-off cannot carry:
            # never a refinement that is no longer held to it.
            return _handoff_defect(
                f"Haskap defect: {ph.name} keeps {up_ph.name}'s {', '.join(lost)} as a required "
                "check, and the task names none to keep; it does not start without it.",
                ph, phases, src=src, up_ph=up_ph, artifacts=arts, audit=audit, ticket=ticket,
                upstream_outcome=str(handed.get("outcome") or ""), taken_up_from=taken_up_from)
    miss = handoff.missing(handed)
    if miss:
        up_ph = next((x for x in phases if x.blueprint == src), None)
        return _handoff_defect(
            f"Haskap defect: {ph.name} is handed {', '.join(miss)} by {_phase_name(src, up_ph)}, "
            "which did not record one; it does not start from the run's base instead.",
            ph, phases, src=src, up_ph=up_ph, artifacts=arts, audit=audit, ticket=ticket,
            upstream_outcome=str(handed.get("outcome") or ""), taken_up_from=taken_up_from)
    up_ph = next((x for x in phases if x.blueprint == src), None)
    from harness.runtime import run_python

    approval = run_python.approval_for(config, outgoing, run_dir)
    if approval:
        from harness.record import interruptions

        key = f"{src}->{ph.blueprint}"
        interruptions.require_approval(
            run_dir, kind="handoff", key=key, agent=outgoing,
            question=f"Approve the hand-off from {_phase_name(src, up_ph)} to {ph.name}?",
            details={"from": src, "to": ph.blueprint, "artifacts": arts})
    _record_handoff(handed, ph, audit=audit, ticket=ticket, taken_up_from=taken_up_from)
    return handed, ""


# Returns the outgoing step's last recorded agent, rather than an arbitrary profile.
def _outgoing_agent(src: str, phases: Sequence[Phase], done_docs: Mapping[int, Mapping]) -> str:
    if src in handoff.RESEARCH_PHASES:
        return "research"
    up_ph = next((x for x in phases if x.blueprint == src), None)
    up_doc = done_docs.get(up_ph.index) if up_ph is not None else None
    for attempt in reversed((up_doc or {}).get("attempts") or ()):
        if attempt.get("agent"):
            return str(attempt["agent"])
    return next(reversed(up_ph.roles), "") if up_ph is not None else ""


# Returns the phase's name, else the blueprint's name, else the blueprint id.
def _phase_name(blueprint: str, ph: Phase | None) -> str:
    if ph is not None:
        return ph.name
    from harness.workflow import blueprints as bp

    return bp.blueprints()[blueprint].name if blueprint in bp.blueprints() else blueprint


# Records a hand-off Haskap could not carry (loop_handoff stopped, defect): from where, to
# where, the phases that will not start and why.
# Returns: ({}, why).
def _handoff_defect(why: str, ph: Phase, phases: Sequence[Phase], *, src: str, up_ph: Phase | None,
                    artifacts: Sequence, audit, ticket, upstream_outcome: str = "",
                    taken_up_from: str = "") -> tuple[dict, str]:
    rest = [x.blueprint for x in phases if x.index >= ph.index]
    audit.record(events.LoopHandoff(
        ticket_id=ticket.id, outcome="stopped", defect=True, from_blueprint=src,
        from_phase=up_ph.index if up_ph is not None else -1, to_blueprint=ph.blueprint,
        to_phase=ph.index, upstream_outcome=upstream_outcome, artifacts=list(artifacts),
        not_started=rest, reason=why, taken_up_from=taken_up_from))
    return {}, why


# Records loop_handoff (handed) before the loop starts: the candidate and its lineage, and a
# summary of what is carried (requirements with status, constraint ids, evidence, the
# report's path and hash with its claim count, approaches, delegation, kept checks).
def _record_handoff(handed: Mapping, ph: Phase, *, audit, ticket, taken_up_from: str = "") -> None:
    arts = list(handed.get("artifacts") or ())
    src = str((handed.get("from") or {}).get("blueprint") or "")
    c = handed.get("candidate") or {}
    audit.record(events.LoopHandoff(
        ticket_id=ticket.id, outcome="handed", from_blueprint=src,
        from_phase=int((handed.get("from") or {}).get("index", -1)), to_blueprint=ph.blueprint,
        to_phase=ph.index, upstream_outcome=str(handed.get("outcome") or ""),
        artifacts=arts, candidate_id=str(c.get("candidate_id") or ""),
        commit=str(c.get("commit") or ""), lineage=list(c.get("lineage") or ()),
        carried={"requirements": [{"id": r["id"], "status": r.get("status"),
                                   "verified_on": r.get("verified_on"),
                                   **({"due": r["due"]} if r.get("due") else {})}
                                  for r in handed.get("requirements") or ()],
                 "constraints": [x.get("id") for x in handed.get("constraints") or ()],
                 "evidence": [e.get("kind") + (":" + str(e.get("id") or e.get("candidate_id") or ""))
                              for e in handed.get("evidence") or ()],
                 **({"report": {k: (handed.get("report") or {}).get(k) for k in ("path", "sha256")},
                     "claims": len((handed.get("report") or {}).get("claims") or ())}
                    if handed.get("report") else {}),
                 **({"approaches": [a.get("id") for a in (handed.get("plan") or {}).get("approaches") or ()]}
                    if handed.get("plan") else {}),
                 **({"delegation": dict((handed.get("plan") or {})["delegation"])}
                    if (handed.get("plan") or {}).get("delegation") else {}),
                 **({"keeps": dict(handed["keeps"])} if handed.get("keeps") else {})},
        words=handoff.words(handed), sha256=str(handed.get("sha256") or ""),
        taken_up_from=taken_up_from))
