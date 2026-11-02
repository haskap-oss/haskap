# harness/ui/reader.py
# Purpose: Turns a run directory's artifacts into the UI's view model, deterministically and without model calls.
# Used by: harness.ui.server, harness.ui.story, harness.ui.execution, harness.cli,
#   harness.record.truthful, and 11 other modules.
#
# Artifacts on disk to the UI's view model: deterministic, no model calls, and it writes
# nothing. The one exception is publication_of, which calls
# harness.github.record.lock_held to take and release the publish lock (a kernel flock)
# briefly to tell whether a publisher holds it. tests/review_gate/test_gate_is_deterministic.py
# holds this file to the gate's import rule: an AST check that it imports no model, SDK
# or network library (openai, anthropic, litellm, openhands, httpx, requests, aiohttp,
# urllib, urllib3, socket, http) and a check that importing it pulls in no model SDK.
# Neither check follows the harness modules imported inside functions here.
# Everything here tolerates a partially written run: the UI reads files the pipeline is
# still appending to, so the last line of an artifact may be a torn fragment, a stage
# may have no end event, and a round may be half-populated.

from __future__ import annotations

import json
import sys
import time
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from statistics import median

from harness.models import Role
from harness.record import events, heartbeat, operations
from harness.record.jsonl import read_jsonl, read_text_safely
from harness.record.statuses import AGENT_RUN_FAILURES

# Artifacts a run directory may contain. Only `audit` is required for a run to
# be viewable at all; the others enrich it.
ARTIFACTS = ("audit.jsonl", "spans.jsonl", "hooks.jsonl", "proxy.jsonl")

# A run whose artifacts have not been touched for this long, and which never
# recorded a terminal outcome, is not "live": it is a process that went away.
# Saying so is more useful than a green dot that never goes out.
#
# 900 seconds, from two independent bounds that agree:
#
#   Observed. Across the archived runs measured when this was set, 132 spans:
#   median 31s, p95 264s, p99 508s, longest 634s (a build). Every artifact write happens inside a span,
#   so the longest a run can be silent is bounded by how long one span can run
#   without producing a proxy line.
#
#   Mechanical. The longest configured per-call timeout is 900s (the
#   builders in config/agents.yaml). A single model call may legitimately occupy that whole window,
#   and a span consisting of one slow call writes nothing until it returns.
#
# The observed tail sits comfortably under the mechanical bound, so the
# mechanical one is the binding constraint and is what this is set to. If a
# timeout in agents.yaml is ever raised past it, this stops being an upper
# bound and starts producing false "stalled" on healthy runs, which is why
# test_stall_seconds_covers_the_longest_call_a_run_may_make ties the two
# together rather than leaving them to drift.
STALL_SECONDS = 900

# What a person reads. `ready_for_pr` is the key in the log and the name in
# every query; it is not a thing to show someone. The meaning below is the
# sentence; this is the two or three words that go in a badge.
STATUS_LABEL = {
    "ready_for_pr": "Ready for PR",
    "awaiting_approval": "Waiting for your approval",
    "awaiting_review": "Waiting for your review",
    "no_change_needed": "No change needed",
    "report_ready": "Report ready",
    "paused_budget": "Paused at the spending threshold",
    "paused_limit": "Paused, work saved",
    "escalated_request_bound": "Paused: an agent used all its requests",
    "paused_scope": "Paused before sending, work saved",
    "escalated_gate": "Refused at the gate",
    "escalated_round_cap": "Changes needed",
    "escalated_deadline": "Out of time",
    "escalated_undecided": "Synthesiser would not choose",
    "escalated_no_valid_branch": "Chose a branch nobody built",
    "escalated_context_overflow": "Prompt outgrew the context window",
    "ticket_invalid": "Malformed ticket",
    "budget_exceeded": "Hit the spend ceiling",
    "storage_limit_reached": "Storage limit reached",
    "interrupted": "Stopped before it finished",
    "run_failed": "Haskap fault",
    "agent_failed": "An agent could not finish",
    "no_work_started": "No work started",
    "running": "Running",
    "unknown": "Unrecorded ending",
    "unreadable": "Written by another version",
    "spec_ticket_written": "Ticket written",
    "spec_refused": "Refused",
    "spec_no_ticket": "Ended without a ticket",
    "spec_paused": "Waiting for you",
    "spec_interrupted": "Stopped before it finished",
    "paused_by_owner": "Paused by you",
    "target_unmet": "Target not reached",
    "blocked_external": "Blocked outside the work",
}


# Returns every outcome status with its short label and sentence, for /api/meta (the
# page holds no copy, so a new status cannot render as its raw key).
def status_table() -> dict[str, dict[str, str]]:
    return {k: {"label": STATUS_LABEL.get(k, k), "meaning": STATUS_MEANING.get(k, "")}
            for k in set(STATUS_LABEL) | set(STATUS_MEANING)}


# What each terminal status means, in the operator's terms rather than the
# enum's. The status alone is not the informative part (`escalated_gate` says
# a human is needed but not why), so each one is shown with a reason drawn
# from the run's own events.
STATUS_MEANING = {
    "paused_by_owner": "you paused the loop; it stopped at a safe point with its state saved, and resuming continues from there",
    "target_unmet": "the loop converged below its target; the best verified result and its comparison are kept",
    "blocked_external": "the loop stopped on something outside the work (environment, tool, data, compute or sources); the detail names it",
    "ready_for_pr": "the gate passed; a human still opens the PR",
    "awaiting_approval":
        "every check passed except human approval; read the diff and approve it",
    "awaiting_review": "the viewable result is ready for your review in Preview",
    "no_change_needed": "every builder found nothing to fix",
    "report_ready": "the investigation finished; read its report",
    "paused_budget": "the run reached its working allowance; its work is saved and it can continue if you approve more",
    "paused_limit": "the run is paused with its work saved: a usage limit, a connection that dropped or one that needs its credentials stopped it, and it continues when that is put right",
    "paused_scope": (
        "the run paused before sending: it was about to make a call its approved resume plan "
        "does not hold, or it used its request limit. Its work is saved; nothing was sent for "
        "that call. \"Approve the larger resume\" lets that call run, or, at the limit, "
        "\"Approve the larger budget\" gives it more model requests (`harness resume "
        "--approve-larger`)"),
    "escalated_request_bound": (
        "an agent used every model request one call may make without finishing; its work is "
        "saved. The run page's \"Continue with N more requests\" resumes it with a higher "
        "limit for every agent call of the resumed run (`harness resume --more-requests N` "
        "does the same). Not a harness fault"),
    "agent_failed": (
        "an agent, or the connection it ran on, stopped the run before it could decide "
        "anything; the agent and the reason are in `reason` and `detail`. Not a harness fault"),
    "escalated_gate": "the deterministic gate refused the change",
    "escalated_round_cap": "the revision cap was reached without convergence",
    "escalated_deadline":
        "the run hit its wall-clock ceiling; what finished is still recorded",
    "escalated_undecided": "the synthesizer declined to choose",
    "escalated_no_valid_branch":
        "the synthesizer named branches no builder produced",
    "ticket_invalid": "the ticket was malformed; no work was started",
    "no_work_started": "every ticket was already claimed by another run",
    "budget_exceeded": "a spend ceiling was hit and the run was stopped",
    "storage_limit_reached": "the Library storage limit was reached; finished work is kept and the run can resume after space is freed or the limit is raised",
    "interrupted":
        "the run was stopped; what finished is recorded, and "
        "`harness resume` continues it",
    "escalated_context_overflow":
        "a prompt outgrew the model's context window: a harness fault, "
        "not a judgement on any candidate",
    "run_failed":
        "the harness itself failed before the run could decide anything; "
        "the stage and the fault are in `reason` and `detail`",
    "running": "still running",
    "unknown": "no terminal outcome was recorded",
    # A spec run is one `harness spec` or one UI turn; the session it belongs
    # to carries on across runs.
    "spec_ticket_written": "the spec session produced a ticket",
    "spec_refused": "the spec session refused the request",
    "spec_no_ticket": "the spec run ended without a ticket",
    "spec_paused": "the spec session is open and waiting to continue",
    "spec_interrupted":
        "the turn was stopped; the session is still open, and "
        "`harness spec --session-id` continues it",
}


# One turn of the conversation that produced a run: who ("human" or "spec"), the text
# and its time.
@dataclass
class SpecTurn:
    who: str          # "human" | "spec"
    text: str
    ts: str = ""


# The request that produced this run, as it stood when work started. Read from the copy
# inside the run directory, never from the live session, which keeps changing.
@dataclass
class SpecConversation:
    session_id: str = ""
    objective: str = ""
    status: str = ""
    spend_usd: float = 0.0
    ticket_path: str = ""
    turns: list[SpecTurn] = field(default_factory=list)


# One tool invocation as the path guard hook recorded it (tool, allow or deny, reason,
# working directory).
@dataclass
class ToolCall:
    tool_name: str
    decision: str            # "allow" | "deny"
    reason: str = ""
    working_dir: str = ""


# Something worth noticing while the run is still going (kind, severity, headline,
# detail, and the round and candidate it concerns).
@dataclass
class Alert:
    kind: str
    severity: str  # "warn" | "error" | "info"
    headline: str
    detail: str
    round: int | None = None
    candidate: str | None = None


# One reviewer's verdict on a candidate, with its model and family, reasoning, evidence
# claim and the outcome of Haskap's evidence re-run (None until one happened;
# informational, the block holds whatever it says).
@dataclass
class Reviewer:
    role: str
    verdict: str
    model: str
    family: str
    reasoning: str = ""
    evidence_claim: str = ""
    # From `evidence_rerun`, joined on (ticket, round, candidate, role). None
    # until a re-run has happened. One of reproduced / witness_passed /
    # inconclusive. Informational: the block holds whatever this says.
    evidence_outcome: str | None = None
    rerun_detail: str = ""
    # The reviewer's own claim that the diff tried to instruct it.
    injection_attempt_detected: bool = False
    findings: list[str] = field(default_factory=list)

    # Tells whether Haskap's re-run reproduced the reviewer's evidence.
    @property
    def evidence_reproduced(self) -> bool:
        return self.evidence_outcome == "reproduced"


# One builder's branch, as the reviewers saw it: by candidate id. builder_id is kept
# because the audit log records it and the person reading the run may know it; the reviewers did not
# (they saw candidate_id and a sanitized snapshot), and the two fields stay distinct so
# the display never implies a reviewer knew who wrote the diff.
@dataclass
class Candidate:
    candidate_id: str
    builder_id: str = ""
    model: str = ""
    family: str = ""
    approach: str = ""
    branch: str = ""
    files: list[str] = field(default_factory=list)
    lines_changed: int = 0
    tests_passed: bool | None = None
    flaky_suspected: bool = False
    efficacy_outcome: str = ""
    efficacy_detail: str = ""
    no_change_needed: bool = False
    abstain_reason: str = ""
    # What the builder said that the ticket did not ask about, and its claim
    # that something it was given tried to instruct it. Builders are the only
    # role with search, so this is the only view of the retrieval channel.
    unrelated_observations: list[str] = field(default_factory=list)
    injection_attempt_reported: bool = False
    duration_ms: float | None = None
    reviewers: list[Reviewer] = field(default_factory=list)
    approved: bool | None = None
    # Every role that blocked. All of them counted; `block_outcomes` says how
    # each one's witness fared (reproduced / witness_passed / inconclusive /
    # None for not re-run), as the `consensus` event recorded it.
    blocking: list[str] = field(default_factory=list)
    block_outcomes: dict[str, str | None] = field(default_factory=dict)
    policy: str = ""
    selected: bool = False
    # A candidate the run judged without building it: the run whose build
    # made it, its commit, and its build's own id there (its checks may be
    # recorded under it) (harness.record.taken_up_candidate).
    built_in: str = ""
    commit: str = ""
    build_candidate_id: str = ""


# A builder that has started and not yet ended per the audit log (role_started without a
# matching role_ended), with its call count from the proxy log as a measure of its work,
# not as evidence that it is running.
@dataclass
class InFlight:
    builder_id: str
    round: int
    provider: str
    calls: int


# One round: its candidates, the coordinator's decision and the gate's result.
@dataclass
class Round:
    number: int
    candidates: list[Candidate] = field(default_factory=list)
    synthesis_action: str = ""
    synthesis_rationale: str = ""
    gate_passed: bool | None = None
    gate_failures: list[str] = field(default_factory=list)
    gate_findings: list[dict] = field(default_factory=list)
    gate_branch: str = ""


# How the run ended: status, its meaning, the recorded reason and detail, rounds used
# and findings.
@dataclass
class Decision:
    status: str = "unknown"
    meaning: str = ""
    reason: str = ""
    detail: str = ""
    rounds_used: int = 0
    findings: list[dict] = field(default_factory=list)


# The run's view model built from its artifacts: identity, liveness and state, ticket or
# conversation, approaches, tool calls, cost, rounds, decision, spend, proxy and hook
# summaries, alerts, in-flight builders, skipped stages, working copy and lineage.
@dataclass
class RunView:
    run_id: str
    source: str = ""          # "live" or "archive"
    objective: str = ""
    started: str = ""
    ended: str = ""
    running: bool = True
    # "live" | "quiet" | "lost" | "finished" (harness.record.operations for the
    # first three). `running` stays as the coarse flag the
    # list view sorts on; this is what the badge says.
    liveness: str = "live"
    ticket: dict | None = None
    spec: SpecConversation | None = None
    approaches: list[dict] = field(default_factory=list)
    # Ids handed to the builders; None on a log from before it was recorded.
    approaches_offered: list[str] | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)
    cost_usd: float = 0.0
    rounds: list[Round] = field(default_factory=list)
    decision: Decision = field(default_factory=Decision)
    spend: dict = field(default_factory=dict)
    proxy: dict = field(default_factory=dict)
    hooks: dict = field(default_factory=dict)
    alerts: list[Alert] = field(default_factory=list)
    stage: str = ""
    events: int = 0
    in_flight: list[InFlight] = field(default_factory=list)
    # Model-call counts for builders that have finished, so an in-flight one
    # has something to be compared against after its peers have left.
    builders_finished: list[int] = field(default_factory=list)
    # Efficacy was exempted on at least one candidate: revert-and-rerun
    # verified nothing on it. The strongest deterministic check the harness
    # has, so a run where it did not apply is a weaker run and says so.
    efficacy_exempt: str = ""
    # Which committed profile the run used. Empty on a spec session, and on a
    # log that does not record a mode.
    mode: str = ""
    # Stages that legitimately did not run, with why. Drawn as such rather than
    # as "pending forever", which is what a skipped stage looks like otherwise.
    skipped: dict[str, str] = field(default_factory=dict)
    # The working copy this run built in, and the commit it started from: where
    # the branches are. Empty for a run that never got that far.
    working_copy: dict = field(default_factory=dict)
    # A spec conversation's turn, not a run: the session it belongs to.
    spec_turn_of: str = ""
    # The conversation whose ticket this run ran, and the run it resumed.
    session_id: str = ""
    resumed_from: str = ""
    # Seconds since the run's process last said it was alive; None when it
    # has not written a heartbeat (finished before heartbeats, or not yet).
    heartbeat_age: float | None = None
    # One word for where it stands (harness.record.operations).
    state: str = ""

    # Returns what the run was about in one line, for a list of runs: its objective, else
    # the conversation's opening request, else the ticket's problem, else "" (a run started
    # from a ticket records no objective).
    @property
    def label(self) -> str:
        if self.objective:
            return self.objective
        if self.spec is not None and self.spec.objective:
            return self.spec.objective
        if self.ticket:
            problem = str(self.ticket.get("problem") or "").strip()
            if problem:
                return problem
        return ""

    # Returns the view as a dict (asdict) with the derived "label" added.
    def to_json(self) -> dict:
        # `label` is derived, so `asdict` does not carry it and the page would
        # have to re-derive it. One definition, on both sides.
        return {**asdict(self), "label": self.label}


# --------------------------------------------------------------------------
# Locating runs
# --------------------------------------------------------------------------

# Returns one history-list row of a view as names and numbers only. It is written into
# the archive marker so listing runs costs one small JSON read each; it carries no
# prompt, response or diff text (the marker is written after the secret scan), only the
# request in the words that started the run (objective, conversation opening or
# ticket problem, cut to 200 characters).
def summary_of(view: RunView) -> dict:
    return {
        "run_id": view.run_id,
        "objective": view.objective[:200],
        # What the row says this run was about. Separate from `objective`,
        # which stays exactly what `run_start` recorded; a reader falls back
        # to `objective` when this is absent.
        "label": view.label[:200],
        "efficacy_exempt": view.efficacy_exempt,
        "mode": view.mode,
        "status": view.decision.status,
        "reason": view.decision.reason,
        "cost_usd": view.cost_usd,
        "started": view.started,
        "ended": view.ended,
        "rounds": len(view.rounds),
        "alerts": len(view.alerts),
        "has_spec": view.spec is not None,
        # The UI lists a conversation once, as the conversation; its turns'
        # records are not runs waiting for anyone.
        "spec_turn_of": view.spec_turn_of,
    }


# What `summary_of` promises to produce. A list row built from a marker missing
# any of these is incomplete, and incomplete is treated as unreadable rather
# than rendered with blanks.
SUMMARY_FIELDS = ("run_id", "objective", "status", "reason", "cost_usd",
                  "started", "ended", "rounds", "alerts", "has_spec")


# Returns the stored summary of an archived run from its archive.json (read up to
# 1 MiB), with "has_spec" derived from the marker's file list; None when the run is
# gone, the marker is missing, not JSON, or lacks a SUMMARY_FIELDS key (the caller
# shows it as unreadable). It never raises for these.
def summary_from_marker(run_dir: Path) -> dict | None:
    from harness.decide.spec_session import IN_RUN_NAME

    try:
        raw = json.loads(read_text_safely(run_dir / "archive.json", cap=1 << 20))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    summary = raw.get("summary")
    if not isinstance(summary, dict):
        return None
    if any(f not in summary for f in SUMMARY_FIELDS):
        return None
    out = dict(summary)
    # Derived rather than stored: it is a fact about the copied files, and the
    # marker already lists them.
    out["has_spec"] = IN_RUN_NAME in (raw.get("files") or [])
    return out


# Lists (source, path) for every directory under roots that holds an audit.jsonl, newest
# audit log first. A root that cannot be listed is skipped, symlinked directories are
# ignored (they could lead anywhere the user can read), and a run present both live and
# archived is returned once, as live.
# Errors: OSError through stat() when an audit log disappears during the sort.
def run_dirs(roots: Sequence[tuple[str, Path]]) -> list[tuple[str, Path]]:
    seen: dict[str, tuple[str, Path]] = {}
    for source, root in roots:
        try:
            entries = sorted(Path(root).iterdir())
        except OSError:
            continue
        for d in entries:
            # A symlinked run directory is not one the harness made: it could
            # lead anywhere the user can read.
            if d.is_symlink() or not d.is_dir() or not (d / "audit.jsonl").is_file():
                continue
            # A live directory wins over its archived copy: it is the one still
            # being appended to.
            if d.name not in seen or source == "live":
                seen[d.name] = (source, d)
    return sorted(
        seen.values(),
        key=lambda sp: (sp[1] / "audit.jsonl").stat().st_mtime,
        reverse=True,
    )


# Returns run_dirs' entry for run_id, or None.
def find_run(roots: Sequence[tuple[str, Path]], run_id: str) -> tuple[str, Path] | None:
    for source, d in run_dirs(roots):
        if d.name == run_id:
            return source, d
    return None


# --------------------------------------------------------------------------
# Building the view
# --------------------------------------------------------------------------

# Returns the audit events that are instances of kind.
def _of(audit: Sequence[events.AuditEvent], kind: type) -> list:
    return [e for e in audit if isinstance(e, kind)]


# Returns the latency of each build model-call span by (round, candidate); tool spans
# are excluded so a tool's latency is never reported as the build's.
def _build_durations(spans: Sequence[dict]) -> dict[tuple[int, str], float]:
    out: dict[tuple[int, str], float] = {}
    for s in spans:
        # Model calls only: a tool span carries the builder's own stage and
        # candidate id, and counting it would report a tool's latency as the
        # build's, which feeds the slow_builder alert directly.
        if s.get("stage") != "build" or s.get("tool_name"):
            continue
        cid = s.get("candidate_id")
        ms = s.get("latency_ms")
        rnd = s.get("round")
        if not cid or rnd is None or not isinstance(ms, (int, float)):
            continue
        out[(int(rnd), str(cid))] = float(ms)
    return out


# Returns execution.specialist_state(outcome, blocking, authority).
def _specialist_state(outcome: str, blocking: bool, authority: str) -> tuple[str, str]:
    from harness.ui import execution

    return execution.specialist_state(outcome, blocking, authority)


# Returns the run's audit log, typed (events.parse_all, with the archive marker's schema
# for a headless log).
# Errors: UnreadableRun for a log this version did not write (another schema, an unknown
#   event, a field this version does not have) or a run an unsupported development
#   version made (harness.record.run_build.unsupported_because); ValueError through
#   read_jsonl for a damaged line before the tail.
def read_audit(run_dir: Path) -> list[events.AuditEvent]:
    from harness.record import run_build

    raw = read_jsonl(run_dir / "audit.jsonl")
    try:
        audit = events.parse_all(raw, headless_schema=marker_schema(run_dir))
    except events.UnreadableEvent as exc:
        raise UnreadableRun(str(exc)) from exc
    why = run_build.unsupported_because(run_dir, raw, for_read=True)
    if why:
        raise UnreadableRun(run_build.SENTENCE) from events.UnreadableEvent(why)
    return audit


# Returns unreadable_note() for a run an unsupported development version made
#   (harness.record.run_build.unsupported_because), else None (also for a log that cannot
#   be read at all: its readers say that).
def unsupported_note(run_dir: Path) -> dict | None:
    from harness.record import run_build

    try:
        why = run_build.unsupported_because(run_dir, for_read=True)
    except Exception:  # noqa: BLE001 - a diagnosis, never a reason the list fails
        return None
    return unreadable_note(run_dir) if why else None


# Returns the schema version the archive marker records, or None. For a log with no
# run_start it is the only statement of which vocabulary the log uses.
def marker_schema(run_dir: Path) -> int | None:
    try:
        raw = json.loads(read_text_safely(run_dir / "archive.json", cap=1 << 20))
    except (OSError, ValueError):
        return None
    v = raw.get("schema_version") if isinstance(raw, dict) else None
    return v if isinstance(v, int) else None


# Returns the schema the log's first record states (a run_start or spec_start), else the
# marker's; None when neither says.
def recorded_schema(run_dir: Path) -> int | None:
    raw = read_jsonl(run_dir / "audit.jsonl")
    if raw and raw[0].get("event") in (events.RunStart.EVENT, events.SpecStart.EVENT):
        return events.schema_of(raw)
    return marker_schema(run_dir)


# Reads one run directory into the RunView the UI renders.
# Inputs: source ("live" or "archive") is carried into the view.
# Returns: the view (rounds, decision, liveness, state, in-flight builders, proxy and
#   hook summaries, tool calls, conversation, working copy, approaches, cost from the
#   spans, current stage, skipped stages, alerts).
# Errors: UnreadableRun when the directory is gone, a log line before the tail is
#   damaged, the audit log is one this version did not write, or the conversation copied
#   into the run cannot be read.
def build_view(run_dir: Path, *, source: str = "") -> RunView:
    # A run with no artifacts at all is gone, not starting. The archive is a
    # directory people are invited to prune, so this is a normal state and it
    # has to read as absence.
    if not run_dir.is_dir():
        raise UnreadableRun(
            f"{run_dir} does not exist. A run deleted between being listed and "
            "being read is gone, not running."
        )
    try:
        audit = read_audit(run_dir)
        spans = read_jsonl(run_dir / "spans.jsonl")
        hooks = read_jsonl(run_dir / "hooks.jsonl")
        proxy = read_jsonl(run_dir / "proxy.jsonl")
    except UnreadableRun:
        raise
    except (ValueError, TypeError) as exc:
        # A damaged line anywhere but the tail. Reported as the run being
        # unreadable (a 422 with the reason), not as the server failing.
        raise UnreadableRun(str(exc)) from exc

    view = RunView(run_id=run_dir.name, source=source, events=len(audit))

    starts = _of(audit, events.RunStart) or _of(audit, events.SpecStart)
    if starts and isinstance(starts[0], events.SpecStart):
        view.spec_turn_of = starts[0].session_id or ""
    if starts:
        view.objective = starts[0].objective
        view.started = starts[0].ts.isoformat()
        view.mode = getattr(starts[0], "mode", "") or ""
        view.resumed_from = getattr(starts[0], "resumed_from", "") or ""
    linked = _of(audit, events.SpecSessionLinked)
    if linked:
        view.session_id = linked[0].session_id or ""

    plans = _of(audit, events.Plan)
    if plans and plans[0].tickets:
        view.ticket = plans[0].tickets[0]

    ends = _of(audit, events.RunEnd)
    if ends:
        view.ended = ends[0].ts.isoformat()
        view.running = False
        view.spend = ends[0].spend.model_dump()

    _fill_rounds(view, audit, spans, run_dir=run_dir)
    if not view.started and audit:
        # A headless log (no run_start) still has a first event with a time.
        view.started = audit[0].ts.isoformat()
    _fill_decision(view, audit)
    if view.decision.status == "awaiting_review":
        from harness.record import person_review

        reviewed = person_review.latest(run_dir, inherited=False)
        if reviewed.get("state") == "approved" \
                and ":phase-" not in str(reviewed.get("request_id") or ""):
            view.decision.status = "report_ready"
            view.decision.reason = "approved in Preview"
            view.decision.meaning = STATUS_MEANING["report_ready"]
    _fill_liveness(view, run_dir, audit)
    view.state = operations.state_of_status(view.decision.status, running=view.running,
                                            liveness=view.liveness)
    view.in_flight, view.builders_finished = _builder_activity(audit, proxy)
    view.proxy = _proxy_summary(proxy)
    view.hooks = _hook_summary(hooks)
    view.tool_calls = [
        ToolCall(tool_name=str(h["tool_name"] or "?"),
                 decision=str(h["decision"]),
                 reason=str(h["reason"]),
                 working_dir=str(h["working_dir"] or ""))
        for h in hooks
    ]
    view.spec = _read_spec(run_dir)
    exempted = _of(audit, events.EfficacyExempted)
    if exempted:
        view.efficacy_exempt = ", ".join(sorted({e.reason for e in exempted}))
    copies = _of(audit, events.WorkingCopy)
    if copies:
        # Where the candidate branches are. The CLI prints this at the end of
        # a run; without it the UI can say a change is ready and not where.
        # The path as recorded (the record is not rewritten), and "" for a place in another
        # installation's data, as with records copied from elsewhere
        # (harness.runtime.own_data.followed).
        from harness.runtime.own_data import followed

        view.working_copy = {"path": followed(copies[0].path),
                             "base_sha": copies[0].base_sha,
                             "origin": followed(copies[0].origin)}
    approaches = _of(audit, events.Approaches)
    view.approaches = list(approaches[0].approaches) if approaches else []
    view.approaches_offered = approaches[0].offered if approaches else None
    # Cost from the spans, not from the run_end summary: a run killed before
    # writing run_end still spent money, and history that reports it as free is
    # wrong in the direction that matters.
    view.cost_usd = round(sum(float(sp.get("cost_usd") or 0.0) for sp in spans), 4)
    view.stage = _current_stage(audit, view)
    view.skipped = {getattr(sk.stage, "value", str(sk.stage)): sk.condition
                    for sk in _of(audit, events.StageSkipped)}
    view.alerts = collect_alerts(view, audit, proxy, hooks)
    return view


# Returns the conversation transcript copied into this run, or None when the file is
# absent (a run started from an objective).
# Errors: UnreadableRun when the file is present but unreadable, empty or missing a field.
def _read_spec(run_dir: Path) -> SpecConversation | None:
    from harness.decide.spec_session import IN_RUN_NAME

    path = run_dir / IN_RUN_NAME
    if not path.exists():
        return None
    try:
        records = read_jsonl(path)
    except ValueError as exc:           # CorruptRecord, or not a regular file
        raise UnreadableRun(str(exc)) from exc
    if not records:
        raise UnreadableRun(f"{IN_RUN_NAME} is present but contains no records")

    head = records[0]
    try:
        convo = SpecConversation(
            session_id=str(head["session_id"]),
            objective=str(head["objective"]),
            status=str(head["status"]),
            spend_usd=float(head["spend_usd"]),
            ticket_path=str(head["ticket_path"]),
        )
        for r in records[1:]:
            convo.turns.append(SpecTurn(who=str(r["who"]), text=str(r["text"]),
                                        ts=str(r["ts"])))
    except KeyError as exc:
        raise UnreadableRun(f"{IN_RUN_NAME} lacks the field {exc}") from exc
    return convo


# Sets view.rounds: each round's candidates (built, abstained, or, with run_dir, taken
# up from a run of the lineage), with their reviews and evidence re-runs, consensus,
# selection, synthesis and gate result.
# Side effects: Changes view in place.
def _fill_rounds(view: RunView, audit: Sequence[events.AuditEvent],
                 spans: list[dict], *, run_dir: Path | None = None) -> None:
    durations = _build_durations(spans)
    rounds: dict[int, Round] = {}

    # Returns (creating it) round n.
    def R(n: int) -> Round:
        if n not in rounds:
            rounds[n] = Round(number=n)
        return rounds[n]

    for e in _of(audit, events.RoundStart):
        R(e.round)

    # (round, candidate_id) -> Candidate, which is what every later event
    # joins on. The branch is carried for display and for the synthesiser's
    # choice, which names branches.
    by_key: dict[tuple[int, str], Candidate] = {}
    by_branch: dict[str, Candidate] = {}

    for e in audit:
        if isinstance(e, events.Build):
            c = Candidate(
                candidate_id=e.candidate_id, builder_id=e.builder_id,
                model=e.model, family=e.family, approach=e.approach,
                branch=e.branch, files=list(e.files),
                lines_changed=e.lines_changed, tests_passed=e.tests_passed,
                flaky_suspected=e.flaky_suspected,
                efficacy_outcome=e.efficacy_outcome,
                efficacy_detail=e.efficacy_detail,
                unrelated_observations=list(e.unrelated_observations),
                injection_attempt_reported=e.injection_attempt_reported,
                duration_ms=durations.get((e.round, e.candidate_id)),
            )
        elif isinstance(e, events.BuildAbstained):
            c = Candidate(
                candidate_id=e.candidate_id, builder_id=e.builder_id,
                model=e.model, family=e.family, approach=e.approach,
                branch=e.branch, no_change_needed=True,
                abstain_reason=e.abstain_reason,
                unrelated_observations=list(e.unrelated_observations),
                injection_attempt_reported=e.injection_attempt_reported,
                duration_ms=durations.get((e.round, e.candidate_id)),
            )
        else:
            continue
        R(e.round).candidates.append(c)
        by_key[(e.round, e.candidate_id)] = c
        by_branch[e.branch] = c

    # A candidate the run judged without building it (one a run of its
    # lineage built: harness.record.taken_up_candidate), shown as its build
    # would be, on the branch that build made. A gate that names it by its
    # loop id (``recorded_as``) is read as that branch.
    gate_alias: dict[str, str] = {}
    for t in _taken_up(run_dir):
        key = (int(t.get("round") or 0), str(t.get("candidate_id") or ""))
        gate_alias[str(t.get("recorded_as") or t["branch"])] = t["branch"]
        if key in by_key or t["branch"] in by_branch:
            continue
        c = Candidate(candidate_id=key[1], builder_id=str(t.get("builder_id") or ""),
                      model=str(t.get("model") or ""), family=str(t.get("family") or ""),
                      branch=t["branch"], files=list(t.get("files") or []),
                      lines_changed=int(t.get("lines_changed") or 0),
                      tests_passed=t.get("tests_passed"), built_in=str(t.get("built_in") or ""),
                      commit=str(t.get("commit") or ""),
                      build_candidate_id=str(t.get("build_candidate_id") or ""))
        R(key[0]).candidates.append(c)
        by_key[key] = c
        by_branch[t["branch"]] = c

    reruns = {
        (e.round, e.candidate_id, e.role.value): e
        for e in _of(audit, events.EvidenceRerun)
    }
    for e in _of(audit, events.Verdict):
        c = by_key.get((e.round, e.candidate_id))
        if c is None:
            continue
        rerun = reruns.get((e.round, e.candidate_id, e.role.value))
        c.reviewers.append(Reviewer(
            role=e.role.value, verdict=e.verdict, model=e.model, family=e.family,
            reasoning=e.reasoning,
            evidence_claim=e.evidence.claim if e.evidence else "",
            evidence_outcome=rerun.outcome if rerun is not None else None,
            rerun_detail=rerun.detail if rerun is not None else "",
            injection_attempt_detected=e.injection_attempt_detected,
            findings=list(e.findings),
        ))

    for e in _of(audit, events.Consensus):
        c = by_key.get((e.round, e.candidate_id))
        if c is not None:
            c.approved = e.approved
            c.policy = e.policy
            c.blocking = [r.value for r in e.blocking]
            c.block_outcomes = {b.role.value: b.outcome for b in e.blocks}

    # Selected means the pipeline took it forward: its own record when it has
    # one, otherwise a coordinator's `select` that was not refused. A name the
    # coordinator gave and the rules refused is not a selection.
    refused = {(e.round, b) for e in _of(audit, events.SelectionRefused) for b in e.branches}
    picked = {e.round: e.branch for e in _of(audit, events.CandidateSelected)}
    for e in _of(audit, events.Synthesis):
        r = R(e.round)
        r.synthesis_action = e.action
        r.synthesis_rationale = e.rationale
        if e.round in picked or e.action != "select":
            continue
        for branch in e.branches:
            c = by_branch.get(branch)
            if c is not None and (e.round, branch) not in refused:
                c.selected = True
    for rnd, branch in picked.items():
        r = R(rnd)
        r.synthesis_action = r.synthesis_action or "select"
        c = by_branch.get(branch)
        if c is not None:
            c.selected = True

    for e in _of(audit, events.Gate):
        r = R(e.round)
        r.gate_passed = e.passed
        r.gate_failures = list(e.failures)
        r.gate_findings = list(e.findings)
        r.gate_branch = gate_alias.get(e.branch, e.branch)

    view.rounds = [rounds[n] for n in sorted(rounds)]


# Returns the candidates run_dir judged without building them
# (harness.record.taken_up_candidate.every), each with a branch and candidate id; []
# without run_dir or when they cannot be read.
def _taken_up(run_dir: Path | None) -> list[dict]:
    if run_dir is None:
        return []
    from harness.record import taken_up_candidate

    try:
        return [t for t in taken_up_candidate.every(run_dir, _raw_audit(run_dir))
                if t.get("branch") and t.get("candidate_id")]
    except Exception:  # noqa: BLE001 - the page without it, never a failed page
        return []


# Raised when a log does not carry what the reader needs to describe the run: absence
# means the log predates the writer, and guessing would give a confident wrong answer.
class UnreadableRun(ValueError):
    pass


_SPEC_ENDINGS = (events.SpecTicket, events.SpecRefused, events.SpecNoTicket,
                 events.SpecPaused, events.RunInterrupted)


# Sets view.decision for a Task Planner run from its last ending event (ticket written,
# refused, no ticket, paused or interrupted), or "running" while it runs.
# Errors: UnreadableRun for a finished Task Planner run that recorded no ending.
def _fill_spec_decision(view: RunView, audit: Sequence[events.AuditEvent]) -> None:
    endings = [e for e in audit if isinstance(e, _SPEC_ENDINGS)]
    d = Decision()
    if not endings:
        if not view.running:
            raise UnreadableRun("a finished spec run recorded no ending")
        d.status = "running"
    else:
        e = endings[-1]
        if isinstance(e, events.SpecTicket):
            d.status, d.reason, d.detail = "spec_ticket_written", "ticket written", e.ticket_path
        elif isinstance(e, events.SpecRefused):
            d.status, d.reason = "spec_refused", "refused"
            d.detail = "; ".join(f"{r['reason']}: {r['detail']}" for r in e.refusals)
        elif isinstance(e, events.SpecNoTicket):
            d.status, d.reason, d.detail = "spec_no_ticket", e.reason, e.detail
        elif isinstance(e, events.RunInterrupted):
            d.status, d.reason = "spec_interrupted", "interrupted"
        else:
            d.status, d.reason, d.detail = (
                "spec_paused", f"waiting for the {e.waiting_for}", e.detail)
    d.meaning = STATUS_MEANING.get(d.status, "")
    view.decision = d


# Sets view.decision: the run's status (a fault after the last ticket outcome wins; a
# budget stop, refusal, request bound or agent failure outside a ticket is said as
# that, not as a fault), the reason and detail from the event that determined it, the
# last gate findings, and its meaning (check_words' words for a gate ending on which
# nothing refused the change). Needs view.rounds filled.
# Errors: UnreadableRun for a finished run whose log says nothing about how it ended.
def _fill_decision(view: RunView, audit: Sequence[events.AuditEvent]) -> None:
    if _of(audit, events.SpecStart):
        return _fill_spec_decision(view, audit)
    outcomes = _of(audit, events.TicketOutcome)
    rejected = _of(audit, events.TicketRejected)
    claim_refused = _of(audit, events.ClaimRefused)
    escalations = _of(audit, events.Escalated)
    budget = _of(audit, events.BudgetExceeded)

    d = Decision()
    failures = _of(audit, events.RunFailed)
    # A fault recorded after the last ticket's outcome ended the run: in a
    # multi-ticket run, ticket 1 awaiting approval and then a failure is a
    # failed run, not one waiting for approval.
    failed_last = bool(failures) and (not outcomes or list(audit).index(failures[-1])
                                      > list(audit).index(outcomes[-1]))
    if failed_last and failures[-1].outcome == "budget":
        # A ceiling that tripped outside any ticket (in `plan`) is a budget
        # stop, not a harness fault.
        f = failures[-1]
        d.status = "budget_exceeded"
        d.reason = f"the {f.stage or 'run'} stage's budget ran out"
        d.detail = f.detail
    elif outcomes and not failed_last:
        last = outcomes[-1]
        d.status = last.status
        d.rounds_used = last.rounds_used
    elif claim_refused and not view.running:
        # The run ended without deciding anything because another run held
        # every ticket. "unknown" is true but useless; the log says why.
        d.status = "no_work_started"
    elif _of(audit, events.RunInterrupted):
        # Stopped before it reached a ticket (during planning, or in the
        # first moments of a run). `run_interrupted` is how it ended, and it
        # is in the log; calling the run unreadable would say the opposite of
        # what the record shows, and list it as damaged.
        d.status, d.reason = "interrupted", "stopped by the operator"
    elif failures and failures[-1].outcome == "refused":
        # Nothing ran: the checks before the run refused it.
        f = failures[-1]
        d.status = "run_failed"
        d.reason = "refused before it started"
        d.detail = f.detail
    elif failures and failures[-1].outcome == "request_bound":
        # An agent used its whole request bound outside any ticket (the
        # planner): paused and resumable, never a fault. (A record that
        # stores such a stop as another outcome is shown as recorded.)
        f = failures[-1]
        d.status, d.reason = "escalated_request_bound", f.detail
    elif failures and failures[-1].outcome in AGENT_RUN_FAILURES:
        # An agent, or its connection, stopped the run: not a harness fault.
        f = failures[-1]
        d.status = "agent_failed"
        d.reason = (f"{_AGENT_FAILURE_WORDS.get(f.outcome, 'an agent could not finish')} "
                    f"{_during(f.stage)}")
        ended = [e for e in _of(audit, events.ChainExhausted) if e.action == "failed"]
        if ended:
            from harness.runtime.agent_profiles import BY_ID

            prof = BY_ID.get(ended[-1].profile)
            d.reason = f"no model in {prof.name if prof else 'the agent'}'s chain could run it"
        d.detail = f.detail
    elif failures:
        f = failures[-1]
        d.status = "run_failed"
        d.reason = f"Haskap fault {_during(f.stage, 'while running')} ({f.outcome})"
        # An agent whose chain ran out for a reason no key, sign-in or wait would put
        # right is a configuration that cannot run the task, said as that (a refused
        # credential is a pause, never this).
        ended = [e for e in _of(audit, events.ChainExhausted) if e.action == "failed"]
        if ended:
            from harness.runtime.agent_profiles import BY_ID

            prof = BY_ID.get(ended[-1].profile)
            d.reason = f"no model in {prof.name if prof else 'the agent'}'s chain could run it"
        # `detail`, not `meaning`: meaning is the status's fixed gloss and is
        # assigned from STATUS_MEANING at the end of this function, so a fault
        # written into it would be overwritten and lost before display.
        d.detail = f.detail
    elif view.running:
        d.status = "running"
    else:
        # A finished run whose status cannot be determined is unreadable, and
        # saying so is the point: every terminal branch of run_ticket records
        # an outcome, so a finished run without one was not written by this
        # version. A finished run displayed as live is a wrong answer
        # presented confidently.
        raise UnreadableRun(
            "the run is not live and recorded no ticket_outcome: nothing in "
            "this log says how it ended."
        )

    # The reason, which is the part worth reading. Each status draws it from
    # the event that actually determined it.
    if d.status == "ticket_invalid" and rejected:
        d.reason = "malformed ticket"
        d.detail = rejected[-1].detail
    elif d.status == "budget_exceeded" and budget:
        d.reason = budget[-1].stage or "budget"
        d.detail = budget[-1].detail
    elif escalations:
        last = escalations[-1]
        # `efficacy_could_not_run` is a distinct reason carried on the same
        # `escalated_gate` status: the gate did not refuse the candidate, the
        # harness failed to assess it. Keeping them apart is the difference
        # between "the gate works" and "the harness is flaky".
        d.reason = last.reason
        d.detail = last.detail
        if last.reason == "request_bound":
            # Its detail is the sentence: who used how many requests on what.
            d.reason, d.detail = last.detail, ""
    elif d.status == "ready_for_pr":
        d.reason = "gate passed"
        for r in reversed(view.rounds):
            if r.gate_passed:
                d.detail = f"{len(r.gate_findings)} checks, all passed"
                break
    elif d.status == "awaiting_approval":
        d.reason = "waiting for you"
        for r in reversed(view.rounds):
            if r.gate_findings:
                passed = sum(1 for f in r.gate_findings if f.get("passed"))
                d.detail = (f"{passed} of {len(r.gate_findings)} checks passed; "
                            "the remaining one is your approval")
                break
    elif d.status == "no_change_needed":
        d.reason = "no defect found"
    elif d.status == "no_work_started" and claim_refused:
        d.reason = "ticket already claimed"
        d.detail = claim_refused[-1].detail

    for r in reversed(view.rounds):
        if r.gate_findings:
            d.findings = r.gate_findings
            break

    d.meaning = STATUS_MEANING.get(d.status, "")
    # A gate ending on which nothing refused the change (harness.ui.check_words).
    from harness.ui import check_words

    ended = check_words.ending(d.status, audit)
    if ended is not None:
        d.meaning = ended["said"][:1].lower() + ended["said"][1:]
    view.decision = d


# Returns where a run stopped by the stage's plain name ("during research"), or start
# when no stage is recorded.
def _during(stage, start: str = "at the start") -> str:
    from harness.ui import troubleshooting as ts

    st = str(getattr(stage, "value", stage) or "")
    if not st:
        return start
    name = ts.stage_name(st)
    return "during " + name[:1].lower() + name[1:]


# A `run_failed` outcome that is an agent's or its connection's, in a few words.
_AGENT_FAILURE_WORDS = {"agent_failed": "an agent could not finish",
                        "stuck": "an agent was stopped as stuck",
                        "provider_refused": "the provider refused an agent's call",
                        "chain_exhausted": "no connection in an agent's chain could run it",
                        "role_timeout": "an agent ran past its time limit"}

# Outcomes after which nothing more will happen to this run.
TERMINAL_STATUSES = frozenset({
    "escalated_deadline", "escalated_no_valid_branch",
    "ready_for_pr", "awaiting_approval", "awaiting_review", "no_change_needed", "report_ready",
    "paused_budget",
    "paused_limit", "escalated_gate", "escalated_request_bound", "paused_scope", "agent_failed",
    "escalated_round_cap",
    "escalated_undecided", "ticket_invalid", "budget_exceeded", "interrupted",
    "escalated_context_overflow", "run_failed", "no_work_started",
    "spec_ticket_written", "spec_refused", "spec_no_ticket", "spec_paused",
    "spec_interrupted",
    "paused_by_owner", "target_unmet", "blocked_external", "storage_limit_reached",
})


# Sets view.liveness, view.heartbeat_age and view.running. A terminal outcome ends a run
# ("finished") without waiting for run_end, which the CLI writes later; run_end itself
# (view.running already False) does too. A run_orphaned record
# makes it "lost" at once. Otherwise operations.liveness decides from the heartbeat's
# age, else from the newest artifact's mtime (which can only read as quiet, never
# lost); a lost run is not running.
def _fill_liveness(view: RunView, run_dir: Path,
                   audit: Sequence[events.AuditEvent]) -> None:
    if view.decision.status in TERMINAL_STATUSES or not view.running:
        view.running = False
        view.liveness = "finished"
        return
    if any(isinstance(e, events.RunOrphaned) for e in audit):
        # A Haskap window saw its process, by its verified identity, gone with
        # no ending written (harness.ui.server appends it through
        # harness.runtime.run_control.append_event): lost at once, not
        # once its heartbeat has been silent for minutes.
        view.running = False
        view.liveness = operations.LOST
        return
    # The heartbeat first (harness.record.heartbeat): a thread in the run's
    # process rewrites it every few seconds, so its age separates a run that
    # is working quietly from one whose process is gone, within minutes. A
    # run without a heartbeat has only its files' times (across every
    # artifact, not just the audit log, which gets a line at stage boundaries
    # while proxy.jsonl takes one per model call), and a long silence there
    # can only be called quiet, never lost.
    newest = 0.0
    for name in ARTIFACTS:
        try:
            newest = max(newest, (run_dir / name).stat().st_mtime)
        except OSError:
            continue
    beat = heartbeat.read(run_dir)
    view.heartbeat_age = round(beat["age"], 1) if beat else None
    view.liveness = operations.liveness(
        heartbeat_age=beat["age"] if beat else None,
        heartbeat_ended=bool(beat and beat["ended"]),
        fallback_age=(time.time() - newest) if newest else None,
        fallback_quiet_after=STALL_SECONDS)
    if view.liveness == operations.LOST:
        # Its process has ended and recorded no outcome: it is not running,
        # whatever the absence of an ending says.
        view.running = False


# What a role's stage is called while it is running.
_STAGE_LABEL = {
    "spec": "spec", "plan": "planning", "compare": "comparing approaches",
    "build": "building", "review": "reviewing", "synthesize": "synthesizing",
    "escalate": "escalating", "dependency_check": "checking dependencies",
    "probe": "probing", "test_design": "writing acceptance tests",
    "acceptance": "checking in the browser", "inspection": "inspecting screenshots",
}

# Where the run is between roles: the deterministic steps, which are events
# and not agents. Events that only imply a role (`plan`, `verdict`) are not
# here: reading agent activity from what it left behind is a guess, and
# `role_started`/`role_ended` say it directly.
_BETWEEN_ROLES = {
    "run_start": "starting", "spec_start": "spec",
    "round_start": "building", "build": "assessing a candidate",
    "build_abstained": "building", "masking": "preparing review",
    "scrub_verified": "preparing review", "evidence_rerun": "re-running evidence",
    "consensus": "reviewed", "synthesis": "synthesized", "gate": "at the gate",
    "escalated": "escalating", "ticket_outcome": "finishing",
}


# Returns where the run is: the stages of the roles that started and have not ended,
# else the last deterministic step's words, else "starting" ("finished" when not running).
def _current_stage(audit: Sequence[events.AuditEvent], view: RunView) -> str:
    if not view.running:
        return "finished"
    open_roles: dict[tuple, str] = {}
    for e in audit:
        if isinstance(e, events.RoleStarted):
            open_roles[_identity(e)] = e.stage
        elif isinstance(e, events.RoleEnded):
            open_roles.pop(_identity(e), None)
    if open_roles:
        stages = {_STAGE_LABEL.get(st, st) for st in open_roles.values()}
        return " + ".join(sorted(stages))
    for e in reversed(audit):
        label = _BETWEEN_ROLES.get(e.EVENT)
        if label:
            return label
    return "starting"


# Tells whether the proxy itself refused a call (as opposed to an upstream provider
# failing it): the row has a reason and a status of 400 or more, which only the proxy's
# own _reject (harness/runtime/proxy.py) produces. A provider error relayed with a
# complete body leaves the reason empty; a forwarded stream that ends abnormally has a
# reason with status 200 (is_relayed_failure).
# Errors: KeyError when the row lacks "reason" or "status".
def is_proxy_refusal(call: dict) -> bool:
    return bool(str(call["reason"]).strip()) and int(call["status"]) >= 400


# Tells whether an upstream provider failed a call: a relayed status of 400 or more, or
# a forwarded stream the proxy recorded a fault for (a reason below 400); never a proxy
# refusal.
def is_relayed_failure(call: dict) -> bool:
    if is_proxy_refusal(call):
        return False
    return int(call["status"]) >= 400 or bool(str(call["reason"]).strip())


# Returns (builders still working, the call counts of builders that finished): membership
# from role_started/role_ended, work from the proxy log's per-call builder rows.
def _builder_activity(
    audit: Sequence[events.AuditEvent], proxy: list[dict]
) -> tuple[list[InFlight], list[int]]:
    started: dict[tuple[str, int], bool] = {}
    for e in audit:
        if isinstance(e, events.RoleStarted) and e.role == Role.BUILDER and e.builder_id:
            started[(e.builder_id, int(e.round or 0))] = False
        elif isinstance(e, events.RoleEnded) and e.role == Role.BUILDER and e.builder_id:
            started[(e.builder_id, int(e.round or 0))] = True
    calls: dict[str, int] = {}
    provider: dict[str, str] = {}
    for c in proxy:
        if c.get("role") != "builder" or not c.get("builder_id"):
            continue
        b = str(c["builder_id"])
        calls[b] = calls.get(b, 0) + 1
        provider.setdefault(b, str(c.get("provider") or "?"))
    running = [InFlight(builder_id=b, round=r, provider=provider.get(b, "?"),
                        calls=calls.get(b, 0))
               for (b, r), ended in started.items() if not ended]
    finished = [calls.get(b, 0) for (b, _), ended in started.items() if ended]
    return running, finished


# Returns counts from the proxy log: calls, grants, proxy refusals, relayed upstream
# failures, calls per provider, and the last five refusals.
def _proxy_summary(calls: list[dict]) -> dict:
    refusals = [c for c in calls if is_proxy_refusal(c)]
    upstream = [c for c in calls if is_relayed_failure(c)]
    by_provider: dict[str, int] = {}
    for c in calls:
        by_provider[c["provider"]] = by_provider.get(c["provider"], 0) + 1
    return {
        "calls": len(calls),
        "grants": len({c["grant_id"] for c in calls}),
        "refusals": len(refusals),
        "upstream_errors": len(upstream),
        "by_provider": by_provider,
        "recent_refusals": [
            {"route": c["route"], "status": c["status"],
             "reason": c["reason"], "role": c["role"]}
            for c in refusals[-5:]
        ],
    }


# Returns counts from the path-guard log: calls, denials, and the last five denials.
def _hook_summary(records: list[dict]) -> dict:
    denials = [h for h in records if h["decision"] != "allow"]
    return {
        "calls": len(records),
        "denials": len(denials),
        "recent_denials": [
            {"tool": str(h["tool_name"] or ""), "decision": h["decision"],
             "reason": h["reason"]}
            for h in denials[-5:]
        ],
    }


# --------------------------------------------------------------------------
# Alerts: the things worth catching while it is still running
# --------------------------------------------------------------------------

# A builder is called out as a straggler only when it is this many times the
# median of its peers in the same round. Not a tuned threshold: it is the
# point past which "one of these is not like the others" is visibly true, and
# it needs at least three peers to have a median worth comparing to.
STRAGGLER_MULTIPLE = 2.0
STRAGGLER_MIN_PEERS = 3

# Relayed provider errors are normal in ones and twos. This is the point at
# which "the provider is having a bad time" is worth saying out loud.
UPSTREAM_ERROR_ALERT_THRESHOLD = 5

# Collects everything worth noticing in the run, errors first: slow builders (against
# round peers, and in-flight builders against finished ones), injection reports,
# unrelated observations, efficacy not verified, blocks whose witness did not
# reproduce, flaky suites, dropped builders, missing commits, failed reviews, proxy
# refusals, a sustained run of relayed upstream errors, path-guard denials ("info":
# containment held) and archive refusals.
# Returns: the alerts sorted by severity, then kind.
def collect_alerts(
    view: RunView, audit: Sequence[events.AuditEvent], proxy: list[dict],
    hooks: list[dict],
) -> list[Alert]:
    from harness.ui import story

    out: list[Alert] = []

    for r in view.rounds:
        timed = [c for c in r.candidates if c.duration_ms]
        if len(timed) >= STRAGGLER_MIN_PEERS:
            mid = median(c.duration_ms for c in timed)  # type: ignore[misc]
            for c in timed:
                assert c.duration_ms is not None
                if mid > 0 and c.duration_ms >= mid * STRAGGLER_MULTIPLE:
                    out.append(Alert(
                        kind="slow_builder", severity="warn",
                        headline=f"{c.candidate_id} is "
                                 f"{c.duration_ms / mid:.1f}x its peers",
                        detail=f"{c.duration_ms / 1000:.0f}s against a "
                               f"{mid / 1000:.0f}s median across {len(timed)} "
                               "builders in this round",
                        round=r.number, candidate=c.candidate_id,
                    ))

        for c in r.candidates:
            # Reported before the no_change_needed skip below: a builder that
            # changed nothing can still have been told to do something, and
            # that is exactly the report worth not losing.
            if c.injection_attempt_reported:
                out.append(Alert(
                    kind="injection_reported", severity="error",
                    headline=f"{c.candidate_id}: the builder reported that "
                             "content tried to instruct it",
                    detail=("; ".join(c.unrelated_observations)
                            or "the builder set the flag and said nothing more; "
                               "its span payload carries the full response"),
                    round=r.number, candidate=c.candidate_id,
                ))
            elif c.unrelated_observations:
                out.append(Alert(
                    kind="unrelated_observations", severity="warn",
                    headline=f"{c.candidate_id}: the builder reported "
                             f"{_counted(len(c.unrelated_observations), 'thing')} the "
                             "ticket did not ask about",
                    detail="; ".join(c.unrelated_observations),
                    round=r.number, candidate=c.candidate_id,
                ))
            for rv in c.reviewers:
                if rv.injection_attempt_detected:
                    out.append(Alert(
                        kind="injection_reported", severity="error",
                        headline=f"{c.candidate_id}: {rv.role} reported that "
                                 "the diff tried to instruct it",
                        detail=rv.reasoning or "no reasoning recorded",
                        round=r.number, candidate=c.candidate_id,
                    ))
            if c.no_change_needed:
                continue
            if c.efficacy_outcome and c.efficacy_outcome != "verified":
                sev = "error" if c.efficacy_outcome == "could_not_run" else "warn"
                out.append(Alert(
                    kind="efficacy", severity=sev,
                    headline=f"{c.candidate_id}: efficacy {c.efficacy_outcome}",
                    detail=c.efficacy_detail or
                           "the candidate's own test did not catch the bug it "
                           "claims to fix",
                    round=r.number, candidate=c.candidate_id,
                ))
            for rv in c.reviewers:
                if rv.verdict == "block" and rv.evidence_outcome != "reproduced":
                    # The block still counts. What is worth a person's
                    # attention is that the reviewer's demonstration did not
                    # back it: the next round is working from a concern, not
                    # a failing test.
                    what = {
                        "witness_passed": "its witness passed against the candidate",
                        "inconclusive": "its witness could not be attributed a result",
                        None: "its witness was not re-run",
                    }.get(rv.evidence_outcome, rv.evidence_outcome or "")
                    out.append(Alert(
                        kind="block_not_reproduced", severity="warn",
                        headline=f"{c.candidate_id}: a block holds but {what}",
                        detail=(f"{rv.role} claimed: {rv.evidence_claim or '(no claim)'}"
                                f"; re-run: {rv.rerun_detail or 'no re-run detail'}"),
                        round=r.number, candidate=c.candidate_id,
                    ))
            if c.flaky_suspected:
                out.append(Alert(
                    kind="flaky", severity="warn",
                    headline=f"{c.candidate_id}: flaky suite suspected",
                    detail="the test suite did not give a stable answer",
                    round=r.number, candidate=c.candidate_id,
                ))

    # "One of these is not like the others", asked while the round is still
    # going. In-flight builders are compared with the ones that are done, not
    # with each other: compared with each other, a straggler loses its peers
    # exactly when it becomes obvious, because they finish and leave the set.
    if view.running and view.in_flight and view.builders_finished:
        peer = median(view.builders_finished) if view.builders_finished else 0
        done_n = len(view.builders_finished)
        for f in view.in_flight:
            out.append(Alert(
                kind="slow_builder_live", severity="warn",
                headline=f"the {f.provider} builder is still running; "
                         f"{done_n} peer{'' if done_n == 1 else 's'} finished",
                detail=f"{f.calls} model calls so far against a peer median of "
                       f"{int(peer)}. Usually provider throttling; sometimes stuck.",
            ))

    for e in _of(audit, events.BuilderDropped):
        out.append(Alert(
            kind="builder_dropped", severity="error",
            headline=f"a builder was dropped "
                     f"({e.surviving} of {e.configured} left)",
            detail=story.calm(e.detail, 2000), round=e.round,
        ))

    for e in _of(audit, events.CommitFailed):
        out.append(Alert(
            kind="commit_failed", severity="warn",
            headline="a builder produced no commit",
            detail=story.calm(e.error), round=e.round, candidate=e.candidate_id,
        ))

    for e in _of(audit, events.ReviewFailed):
        out.append(Alert(
            kind="review_failed", severity="error",
            headline="a review slot failed to return a verdict",
            detail=story.calm(e.error), round=e.round,
        ))

    for c in proxy:
        if is_proxy_refusal(c):
            out.append(Alert(
                kind="proxy_refusal", severity="error",
                headline=f"the proxy refused a call ({c['status']})",
                detail=f"{c['role']} -> {c['route']}: {c['reason']}",
            ))

    # Relayed upstream failures are a different thing and are not alerted one
    # by one: they are usually transient and invisible in the outcome. Only a sustained run of them is worth a person's attention.
    upstream = [c for c in proxy if is_relayed_failure(c)]
    if len(upstream) >= UPSTREAM_ERROR_ALERT_THRESHOLD:
        by_provider: dict[str, int] = {}
        for c in upstream:
            by_provider[c["provider"]] = by_provider.get(c["provider"], 0) + 1
        worst = max(by_provider.items(), key=lambda kv: kv[1])
        out.append(Alert(
            kind="upstream_errors", severity="warn",
            headline=f"{len(upstream)} upstream errors relayed through the proxy",
            detail=f"mostly {worst[0]} ({worst[1]}); these are provider "
                   "failures the client retried, not egress refusals",
        ))

    for h in hooks:
        if h["decision"] == "deny":
            # Not a fault: the guard refusing an agent is the containment
            # working, and on a green run an error here would read as an
            # incident. The headline says what held; the detail says what
            # pushed on it.
            attempted = str(h.get("attempted") or "").strip()
            out.append(Alert(
                kind="hook_denial", severity="info",
                headline=(f"the path guard refused a {h['tool_name'] or 'tool'} "
                          "call: containment held"),
                detail=(f"{attempted}: {h['reason']}" if attempted else h["reason"]),
            ))

    for e in _of(audit, events.ArchiveRefused):
        out.append(Alert(
            kind="archive_refused", severity="error",
            headline="the archive refused this run's artifacts",
            detail=e.detail,
        ))

    severity_order = {"error": 0, "warn": 1}
    return sorted(out, key=lambda a: (severity_order.get(a.severity, 2), a.kind))


# ------------------------------------------------------------- the pipeline

# Returns how many approaches research produced and how many were offered to builders,
# or that which were offered is not recorded; "" when there were none.
def approaches_phrase(view: RunView) -> str:
    n = len(view.approaches)
    if not n:
        return ""
    if view.approaches_offered is None:
        return (f"{n} approach{'' if n == 1 else 'es'} produced; which were offered is not "
                "recorded")
    m = len(view.approaches_offered)
    if m == n:
        return f"{n} approach{'' if n == 1 else 'es'}, all offered to builders"
    return f"{n} produced · {m} offered to builders ({', '.join(view.approaches_offered)})"


# ------------------------------------------------------------ the live view

# What a reviewer is handed and what is withheld from it. Stated as data so the
# page can show it beside every reviewer lane: the isolation is the product's
# claim, and a view that drew reviewers side by side without saying they never
# conferred would imply the opposite.
REVIEWER_SEES = (
    "the candidate's diff", "the ticket", "the candidate's test results",
    ("a sanitized snapshot of the tree: no .git, no branch name, no author, "
     "flattened mtimes, one copy per reviewer"),
)
REVIEWER_WITHHELD = (
    "who built it, and with which model",
    "the other candidates",
    ("the other reviewer's verdict (the collector refuses partial reads, so "
     "neither verdict is recorded until both are in)"),
    "the run id and the operator's paths",
    "the provider keys",
)
BUILDER_SEES = ("the ticket", "one approach, its own",
                "an isolated worktree cut from the base commit")
BUILDER_WITHHELD = ("the other builders' worktrees and approaches",
                    "the reviewers", "the provider keys")


_PATH_TAIL = 3


# Shortens an absolute path for a lane row: relative to the longest of roots that
# contains it, else (tail) its last three segments after "…/", else whole; a relative
# path is returned as is.
def _shorten_path(path: str, roots: Sequence[str] = (), *, tail: bool = True) -> str:
    if not path.startswith("/"):
        return path
    for root in sorted((r for r in roots if r), key=len, reverse=True):
        root = root.rstrip("/")
        if path == root or path.startswith(root + "/"):
            return path[len(root):].lstrip("/") or "."
    parts = [p for p in path.split("/") if p]
    if not tail or len(parts) <= _PATH_TAIL:
        return path
    return "…/" + "/".join(parts[-_PATH_TAIL:])


# Returns a copy-relative path inside the builder worktree directory as
# "<worktree>/<rest>" (the lane header already says which builder); any other path unchanged.
def _worktree_label(path: str) -> str:
    from harness.runtime.repo_copy import WORKTREE_DIR

    parts = path.split("/")
    if len(parts) >= 2 and parts[0] == WORKTREE_DIR:
        return "/".join(["<worktree>", *parts[2:]])
    return path


# Returns a shell command with the known roots stripped from its absolute-path tokens
# and builder worktrees named; nothing is elided, because a shortened path in a
# command would be a different command.
def _shorten_in_command(command: str, roots: Sequence[str] = ()) -> str:
    return " ".join(
        _worktree_label(_shorten_path(tok, roots, tail=False))
        if tok.startswith("/") else tok
        for tok in command.split(" "))


# How much of a role's answer and prompt the view carries. Generous: this is
# the thing the run bought, and a lane that shows a cost and an elapsed time
# should show what they paid for.
_OUTPUT_CHARS = 20_000
_PROMPT_CHARS = 12_000


# Shapes what a role produced for reading.
# Returns: None for no response; else a dict whose "kind" says its shape: "text" (not a
#   JSON object, cut to _OUTPUT_CHARS), "tickets", "approaches", "decision", "verdict",
#   "build", "dependency", or "fields" (any other JSON object). Only the role's own
#   answer is carried, never tool output.
def role_output(role: str, response: str | None) -> dict | None:
    if not response:
        return None
    text = response[:_OUTPUT_CHARS]
    try:
        parsed = json.loads(response)
    except ValueError:
        return {"kind": "text", "text": text}
    if not isinstance(parsed, dict):
        return {"kind": "text", "text": text}
    if role == "planner" and isinstance(parsed.get("tickets"), list):
        return {"kind": "tickets", "tickets": parsed["tickets"][:10]}
    if role == "rnd_compare" and isinstance(parsed.get("approaches"), list):
        return {"kind": "approaches", "approaches": parsed["approaches"][:10]}
    if role == "synthesizer" and parsed.get("action"):
        return {"kind": "decision", "action": parsed.get("action"),
                "branches": parsed.get("selected_branches") or [],
                "rationale": parsed.get("rationale") or "",
                "instructions": parsed.get("revision_instructions") or ""}
    if role.endswith("reviewer") and parsed.get("verdict"):
        return {"kind": "verdict", "verdict": parsed.get("verdict"),
                "reasoning": parsed.get("reasoning") or "",
                "checked": parsed.get("checked") or []}
    if role == "builder" and "what_changed" in parsed:
        # Said as what a person reads first (what changed, and the test),
        # with the rest of the answer kept for its details.
        return {"kind": "build",
                "implemented": bool(parsed.get("implemented")),
                "no_change_needed": bool(parsed.get("no_change_needed")),
                # Whole up to the answer's own bound: the page shows its first
                # paragraph and keeps the rest behind one expansion.
                "what_changed": str(parsed.get("what_changed") or "")[:_OUTPUT_CHARS],
                "test_added": str(parsed.get("test_added") or "")[:_OUTPUT_CHARS // 2],
                "cut": len(str(parsed.get("what_changed") or "")) > _OUTPUT_CHARS
                or len(str(parsed.get("test_added") or "")) > _OUTPUT_CHARS // 2,
                "abstain_reason": str(parsed.get("abstain_reason") or "")[:2000],
                "blocked_reason": str(parsed.get("blocked_reason") or "")[:2000],
                "observations": [str(x)[:400] for x in parsed.get("unrelated_observations") or []][:10],
                "injection_reported": bool(parsed.get("injection_attempt_reported"))}
    if role == "dependency_check" and "risk" in parsed:
        return {"kind": "dependency", "risk": str(parsed.get("risk") or ""),
                "findings": [str(x)[:400] for x in parsed.get("findings") or []][:12],
                "unknown": [str(x)[:120] for x in parsed.get("unverified")
                            or parsed.get("unknown_packages") or []][:12],
                "notes": [str(x)[:400] for x in parsed.get("notes") or []][:12]}
    # Anything else as the fields it has, which reads better than a wall of JSON.
    return {"kind": "fields",
            "fields": [(k, _short(v)) for k, v in list(parsed.items())[:14]]}


# Returns a value cut for a fields row: strings to 800 characters, lists as up to 12
# items joined, anything else to 400.
def _short(v) -> str:
    if isinstance(v, str):
        return v[:800]
    if isinstance(v, list):
        return ", ".join(str(x)[:120] for x in v[:12]) or "(none)"
    return str(v)[:400]


# Returns one line for a tool call: the command or path only (cut to 110 characters),
# never file contents; a message's text is kept whole and a thought up to 4000 characters.
def _tool_summary(span: dict, roots: Sequence[str] = ()) -> str:
    name = str(span.get("tool_name") or "?")
    raw = span.get("tool_input")
    try:
        inp = json.loads(raw) if isinstance(raw, str) else (raw or {})
    except ValueError:
        inp = {}
    if not isinstance(inp, dict):
        return name
    if name == "terminal":
        return "$ " + _shorten_in_command(str(inp.get("command") or ""), roots)[:110]
    if name == "file_editor":
        path = _worktree_label(_shorten_path(str(inp.get("path") or ""), roots))
        return f"{inp.get('command') or 'edit'} {path}"[:110]
    if name in ("finish", "FinishTool"):
        return "finish"
    if name == "message":
        # The agent's own words between tool calls. `tool_input` is the text
        # itself, not a JSON payload, so it is taken whole rather than parsed.
        return raw if isinstance(raw, str) else str(inp.get("text") or "")
    if name in ("think", "ThinkTool"):
        # The whole thought. A reasoning step clipped to ninety characters
        # is not reasoning, it is a label saying reasoning happened.
        return "think: " + str(inp.get("thought") or "")[:4000]
    return name


# Every state a lane can be in: the one place the vocabulary is defined. The page takes
# its labels from /api/meta (lane_status_table) and a test holds every member to having
# one. A reviewer's block (BLOCKED), a call that errored (ERRORED) and the SDK's stuck
# detector (STUCK) are kept apart: only the first is a judgement about the work.
class LaneStatus(StrEnum):
    RUNNING = "running"
    DONE = "done"
    # A reviewer's block, whatever its evidence outcome. The only status that is a verdict.
    BLOCKED = "blocked"
    # The call did not return an answer: a provider failure or a timeout.
    ERRORED = "errored"
    # Stopped at a plan limit with its work saved; continues when the run does.
    PAUSED = "paused"
    # Its plan session stopped at a limit and the call continued on API keys.
    HANDED_OFF = "handed_off"
    # The agent stopped answering and the loop ended itself.
    STUCK = "stuck"
    PENDING = "pending"
    SKIPPED = "skipped"
    # A reviewer that has finished; its verdict is sealed with its pair's.
    RETURNED = "returned"
    # The run ended while this was in flight.
    CUT = "cut"
    # A builder's agent has finished; its diff is being tested.
    ASSESSING = "assessing"
    # The run ended before it reached this stage.
    NOT_REACHED = "not_reached"


# (label, tone). The tone is the page's colour class; the label is what a
# person reads beside the lane. Both live here because the page must not
# know anything the reader does not say.
LANE_STATUS_LABELS: dict[LaneStatus, tuple[str, str]] = {
    LaneStatus.RUNNING: ("working", "run"),
    LaneStatus.DONE: ("done", "ok"),
    LaneStatus.BLOCKED: ("blocked", "err"),
    LaneStatus.ERRORED: ("failed: the call did not return an answer", "err"),
    LaneStatus.STUCK: ("gave up: the agent stopped making progress", "warn"),
    LaneStatus.PENDING: ("not started", ""),
    LaneStatus.SKIPPED: ("not needed", ""),
    LaneStatus.RETURNED: ("finished; its verdict opens with the other reviewer's", "warn"),
    LaneStatus.CUT: ("stopped: the run ended while this was working", "warn"),
    LaneStatus.ASSESSING: ("finished; its change is being checked", "run"),
    LaneStatus.NOT_REACHED: ("not reached", ""),
    LaneStatus.PAUSED: ("paused; its work is saved", "warn"),
    LaneStatus.HANDED_OFF: ("continued on API keys after a plan limit", "warn"),
}


# What each role is called wherever a person reads it: the setup page, the
# run's lanes, its activity and its checks. One table, served to the page, so
# the same agent is not "Build A" on one screen, `builder-anthropic`
# on the next and `candidate-b` on a third.
ROLE_NAME = {
    "spec": "Task Planner", "planner": "Objective splitter", "rnd_compare": "Research",
    "builder": "Builder", "security_reviewer": "Security reviewer",
    "architecture_reviewer": "Architecture reviewer", "synthesizer": "Coordinator",
    "escalation": "Escalation summary", "dependency_check": "Dependency check",
    "test_engineer": "Test engineer", "browser_acceptance": "Browser acceptance",
    "visual_inspector": "Visual inspector",
    "evaluator": "Evaluator", "documentation": "Documentation",
}


# Returns a copy of ROLE_NAME.
def role_name_table() -> dict[str, str]:
    return dict(ROLE_NAME)


# Returns each catalogue agent profile's display name by its id.
def profile_name_table() -> dict[str, str]:
    from harness.runtime.agent_profiles import BY_ID

    return {pid: p.name for pid, p in BY_ID.items()}


# Returns what /api/meta serves for lanes: every status with its label and tone.
def lane_status_table() -> dict[str, dict[str, str]]:
    return {s.value: {"label": label, "tone": tone}
            for s, (label, tone) in LANE_STATUS_LABELS.items()}


# How a role ended, as a lane status. Read from `role_ended`, which carries
# the same outcome the span does. Neither `replayed` nor `interrupted` is a
# failure: a `replayed` role is a call an earlier run already made and this
# one reused (a resumed run working as designed), and `interrupted` is the
# operator stopping the run, where nothing failed and nothing was decided.
_ROLE_OUTCOME: dict[str, LaneStatus] = {
    "ok": LaneStatus.DONE,
    "replayed": LaneStatus.DONE,
    "interrupted": LaneStatus.CUT,
    "stuck": LaneStatus.STUCK,
    "error": LaneStatus.ERRORED,
    "paused": LaneStatus.PAUSED,
    "handed_off": LaneStatus.HANDED_OFF,
}


# Returns a role record's identity: (role, builder id, candidate id, round).
def _identity(e: events.RoleStarted | events.RoleEnded) -> tuple:
    base = (e.role.value, e.builder_id or "", e.candidate_id or "", int(e.round or 0))
    # An agent step's call by its step too: two steps run at once are two calls.
    return (*base, e.agent) if getattr(e, "agent", "") else base


# Returns a span's identity: (role, builder id, candidate id, round).
def _span_identity(sp: dict) -> tuple:
    return (str(sp.get("role") or ""), sp.get("builder_id") or "",
            sp.get("candidate_id") or "", int(sp.get("round") or 0))


# Returns the seconds from first_ts to now (when running) or to last_ts; 0 without a start,
# and 0 for a time that does not parse or has no time zone where the other has one.
def _elapsed(first_ts: str | None, last_ts: str | None, running: bool) -> float:
    if not first_ts:
        return 0.0
    try:
        start = datetime.fromisoformat(first_ts)
        end = datetime.now(UTC) if running else datetime.fromisoformat(last_ts or first_ts)
        return max(0.0, (end - start).total_seconds())
    except (TypeError, ValueError):
        return 0.0


# What a run says about itself, newest last, as one stream. A lane shows
# where a role got to; this shows that the run is moving, which is the
# question someone watching a twenty-minute build is actually asking.
#
# Each event is phrased from its own fields, in words: "the final checks
# passed; your approval is outstanding", not "the gate ruled". Mechanics a
# person does not act on (masking, snapshot scrubs) are marked so the page
# can keep them folded.
_MECHANICS = frozenset({"masking", "scrub_verified", "stage_skipped", "role_started",
                        "check_started"})


# Returns: "<n> <word>", with "s" added to word unless n is 1.
def _counted(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


# Returns a snake_case key as words.
def _words(key: str) -> str:
    return " ".join(str(key).split("_"))


_CHECK_NAME = {"tests": "the test suite", "efficacy": "the efficacy check",
               "evidence_rerun": "the evidence re-run",
               "acceptance_tests": "the acceptance tests on a copy"}


# Returns the Documentation role's result as the Activity feed says it: what it
# changed, and what Haskap checked (links, file references) and ran itself (its safe
# examples) and did not run (documentation_update).
def _documentation_words(e) -> str:
    from harness.specialists import doc_examples

    files = ", ".join(e.files[:3]) + (f" and {len(e.files) - 3} more" if len(e.files) > 3 else "")
    head = {"updated": f"Documentation updated {files}",
            "unchanged": "Documentation changed no file",
            "refused": "Documentation changed files that are not Markdown, so nothing was taken",
            "failed": "Documentation gave no answer",
            "taken_up": f"Documentation's finished work ({files}) was taken up from the run "
                        "it resumed"}.get(e.outcome, f"Documentation: {e.outcome}")
    if e.outcome in ("refused", "failed"):
        return head
    links, refs = e.links or {}, e.references or {}
    broken = len(links.get("broken") or []) + len(refs.get("missing") or [])
    checked = (f"Haskap checked {_counted(int(links.get('checked', 0) or 0), 'link')} and "
               f"{_counted(int(refs.get('checked', 0) or 0), 'file reference')}"
               + (f", {broken} still broken" if broken else "")
               if links.get("checked") or refs.get("checked") or broken
               else "it has no links or file references to check")
    ran = (doc_examples.words(e.examples) or "found no commands to run") if e.examples \
        else "Haskap ran none of its examples"
    return (head + "; " + checked + "; " + ran
            + ("; after one correction turn" if e.corrected else ""))


# Returns the display name of an event's role ("" when it has none).
def _who(e) -> str:
    role = getattr(e, "role", None)
    role = role.value if hasattr(role, "value") else (role or "")
    return ROLE_NAME.get(role, role)


# Returns the report a loop run's engine wrote (loop/report.md: a composed plan's holds each
#   workflow's report in order, after an HTML comment naming its folder) as the run page shows
#   it: {"path", "revision": "", "text", "source": "loop", "stages": the workflows' names in
#   order}; None for a run with no loop ending recorded or no readable report.
def loop_report(run_dir: Path, audit: Sequence[events.AuditEvent]) -> dict | None:
    if not any(isinstance(e, events.LoopOutcome) for e in audit):
        return None
    rel = "loop/report.md"
    try:
        text = read_text_safely(Path(run_dir) / rel)[:200_000]
    except (OSError, ValueError):
        return None
    if not text.strip():
        return None
    import re

    from harness.ui.context_view import _blueprint_name

    stages = [_blueprint_name(m.group(1), run_dir) or m.group(1)
              for m in re.finditer(r"<!-- \d+-([a-z0-9-]+) -->", text)]
    return {"path": rel, "revision": "", "text": text, "source": "loop", "stages": stages}


# Returns: How a workflow made agent by agent names its steps, states and team roles
#   (harness.workflow.composed.run_names, from the run's saved definition); None for any
#   other run, or when the definition cannot be read.
def _step_names(run_dir: Path | None) -> dict | None:
    if run_dir is None:
        return None
    try:
        from harness.workflow import composed
        from harness.workflow import definition as wfdef

        return composed.run_names(wfdef.load_saved(Path(run_dir)))
    except Exception:  # noqa: BLE001 - names only: the role's own words stand
        return None


# Words one audit event as a sentence fragment for the Activity feed.
# Inputs: plan_stop means the run ended paused at a usage limit (also recorded as a
#   budget_exceeded, though no ceiling was reached); credentials that the pause was a
#   connection needing the person's credentials; dropped that it was a connection that
#   dropped or a provider that stopped answering; paused the run's pauses and
#   checkpoints before e (pause_words reads them); run_dir lets endings read more of the
#   record; label words a loop state (an agent step's label), when given.
# Returns: the fragment, or None for events the feed skips.
def _phrase(e: events.AuditEvent, plan_stop: bool = False, credentials: bool = False,
            dropped: bool = False, paused: Sequence[events.AuditEvent] = (),
            run_dir: Path | None = None, label=None) -> str | None:
    n = e.EVENT
    if n == "role_started":
        return "started"
    if n == "role_ended":
        return {"ok": "finished", "error": "stopped on an error", "stuck": "got stuck and was stopped",
                "replayed": "reused its answer from the run it resumed",
                "interrupted": "was interrupted"}.get(e.outcome, "finished")
    if n == "round_start":
        return f"round {e.round} began"
    if n == "build":
        tests = "its tests pass" if e.tests_passed else "its tests fail"
        return (f"produced a change: {_counted(len(e.files), 'file')}, "
                f"{_counted(int(e.lines_changed or 0), 'line')}; {tests}; "
                f"efficacy {_words(e.efficacy_outcome)}")
    if n == "build_abstained":
        return "found nothing to change"
    if n == "check_started":
        return CHECK_WORDS.get(e.check, e.check)
    if n == "check_ended":
        return (f"{_CHECK_NAME.get(e.check, e.check)} ended: "
                f"{_words(e.outcome)} ({e.duration_ms / 1000:.0f}s)"
                + ("; its Python environment's packages changed while it ran"
                   if getattr(e, "environment_after", None) else ""))
    if n == "verdict":
        return "passed the change" if e.verdict == "pass" else "blocked the change"
    if n == "tree_mismatch":
        return (f"refused to run the {e.examined_by} of {e.candidate_id}: {e.detail}"
                if e.detail.startswith("Haskap defect") else
                f"refused to run the {e.examined_by} of {e.candidate_id} (a Haskap defect): "
                f"{e.detail}")
    if n == "evidence_rerun":
        return {"reproduced": "its evidence reproduced in a clean copy",
                "witness_passed": "its evidence did not reproduce (the witness passed)",
                "inconclusive": "its evidence was inconclusive"}.get(e.outcome, e.outcome)
    if n == "consensus":
        return "both reviewers approved" if e.approved else "the reviewers did not approve"
    if n == "synthesis":
        return {"select": "chose a change", "merge": "merged changes",
                "revise": "asked for another round",
                "cannot_decide": "could not decide"}.get(e.action, e.action)
    if n == "gate":
        rest = [f for f in e.failures if f != "human_approval"]
        if e.passed:
            return "the final checks passed"
        if not rest:
            return "the final checks passed; your approval is outstanding"
        return "the final checks failed: " + ", ".join(rest)
    if n == "dependency_check":
        if e.approved:
            return "the dependency check approved the dependency changes"
        said = [*e.findings, *(f"could not assess {p}" for p in e.unknown_packages)]
        from harness.ui import dependency_view

        if dependency_view.outcome_of(e) == dependency_view.INCOMPLETE:
            # Undecided, never "refused" (the views' one rule).
            return ("the dependency check could not complete: "
                    + ("; ".join(said) if said else dependency_view._undecided(e))
                    + " (this is not a refusal of the change)")
        return ("the dependency check refused the dependency changes"
                + (f" ({', '.join(e.specs)})" if e.specs else "")
                + (": " + "; ".join(said) if said else ""))
    if n == "acceptance_tests_repaired":
        if e.rejected == "the test engineer kept the tests unchanged":
            return ("the test engineer checked " + ", ".join(e.fixed[:4]) + " against its "
                    "criteria and kept it unchanged; it still counts")
        if e.rejected:
            return ("the test engineer's correction of "
                    + ", ".join(e.fixed[:4]) + f" was not used ({e.rejected}); the tests stand")
        when = "at the final checks" if e.at_gate else f"before round {e.round}"
        return (f"the test engineer corrected its acceptance tests {when}: "
                + "; ".join(f"{c.get('test')} ({'changed' if c.get('changed') else 'kept'}; "
                            f"{c.get('why')}; criteria {', '.join(c.get('criteria') or []) or 'none'}"
                            " unchanged)" for c in e.corrections[:4] if isinstance(c, dict))
                + ("; they run again on the change" if e.commit else ""))
    if n == "gate_sent_back":
        why = [*(["the dependency check asked for its dependencies to be fixed"]
                 if "required_check:dependency_scan" in e.failures else []),
               *(["its acceptance tests failed"]
                 if "required_check:acceptance_criteria" in e.failures else [])]
        return (f"the final checks sent the change back to the builders for round "
                f"{e.next_round}: " + (" and ".join(why) or "a check refused it")
                + (": " + "; ".join(x.strip() for x in e.findings) if e.findings else ""))
    if n == "ticket_validated":
        return "the ticket passed its checks"
    if n == "ticket_rejected":
        return "the ticket failed its checks"
    if n == "plan":
        return "wrote the ticket" if len(getattr(e, "tickets", None) or []) <= 1 else "wrote the tickets"
    if n == "approaches":
        return f"proposed {len(e.approaches)} approaches"
    if n == "ticket_outcome":
        if credentials and e.status == "paused_limit":
            return "the task paused until a connection is put right; its work is saved"
        from harness.ui import pause_words

        if said := pause_words.ending(e.status, paused, run_dir=run_dir):
            return said[:1].lower() + said[1:]
        return "the task ended: " + STATUS_LABEL.get(e.status, e.status).lower()
    if n == "run_end":
        return "the run ended"
    if n == "budget_exceeded":
        if plan_stop and credentials:
            return "stopped: a connection was refused its credentials"
        if plan_stop and dropped:
            return "stopped: the connection to the provider dropped (not a usage limit)"
        return "reached a usage limit" if plan_stop else "reached a spending limit"
    if n == "chain_transition":
        if e.outcome != "switched":
            return None
        from harness.subscription import continuation

        w = continuation.transition_words(e.model_dump(mode="json"))
        return (f"continued on {w['to']} after {w['from']} stopped: {w['what']}")
    if n == "account_wait":
        from harness.subscription import policy

        plan = policy.RUNTIME_NAMES.get(e.provider, e.account)
        if e.outcome == "admitted":
            return f"got a free place on the {plan} after {e.waited_seconds:.0f}s"
        held = f", in use by {', '.join(e.held_by)}" if e.held_by else ""
        return (f"waiting for a free place on the {plan}: {_counted(e.cap, 'session')} at once on "
                f"this computer{held}")
    if n == "run_failed":
        if e.outcome == "request_bound":
            return "an agent used all its requests; the run paused with its work saved"
        if e.outcome in AGENT_RUN_FAILURES:
            return "an agent could not finish, and the run stopped"
        return "the harness failed"
    if n == "run_interrupted":
        return "the run was stopped"
    if n == "escalated":
        return "escalated"
    if n == "builder_dropped":
        return "a builder failed and was dropped"
    if n == "review_failed":
        return "a review failed"
    if n == "masking":
        return "trimmed an agent's context"
    if n == "scrub_verified":
        return "prepared a reviewer's copy"
    if n == "stage_skipped":
        return "a step did not apply"
    if n == "specialist_checked":
        outcome = {"passed": "passed", "failed": "failed", "inconclusive": "could not check",
                   "reported": "reported"}.get(e.outcome, e.outcome)
        return (f"{e.label or e.stage}: {outcome}"
                + (", reproduced without the model, and blocks this candidate" if e.blocking
                   else "") + (f" ({e.candidate_id})" if e.candidate_id else ""))
    if n == "acceptance_tests":
        from harness.decide.test_first import summary as _coverage

        return ("acceptance tests were not used: " + e.rejected if e.rejected
                else "wrote acceptance tests before building: " + _coverage(e.coverage)
                if e.coverage else f"wrote {_counted(len(e.tests), 'acceptance test')} before building")
    if n == "acceptance_tests_run":
        ok = sum(1 for v in e.results.values() if v == "passed")
        return f"acceptance tests on {e.candidate_id}: {ok} of {len(e.results)} pass"
    if n == "investigation_report":
        return "wrote the report"
    if n == "documentation_update":
        return _documentation_words(e)
    if n == "run_python_superseded":
        # harness.runtime.run_python: what was recorded on an environment
        # whose package set has changed since.
        said = sorted({_CHECK_NAME.get(str(x.get("check")), str(x.get("check")))
                       + (f" (round {x['round']})" if x.get("round") else "")
                       for x in e.evidence})
        return (f"the Python environment {e.environment.get('env', '')} changed after "
                + ", ".join(said[:6]) + (" and more" if len(said) > 6 else "")
                + " ran on it: those results are from an earlier package set")
    if n in _LOOP_PHRASED:
        # A loop's decisions, checkpoints, sessions and handoffs, in the
        # Activity tab's words (harness.ui.context_view).
        from harness.ui import context_view

        said = context_view.activity_words(e, previous=list(paused), label=label,
                                           run_dir=run_dir)
        if not said:
            return None
        return (said if said[1:2].isupper() else said[:1].lower() + said[1:]).rstrip(".")
    return None


_LOOP_PHRASED = frozenset({"loop_started", "loop_decision", "loop_outcome", "state_checkpoint",
                           "ledger_verified", "ledger_finding", "repair_requested",
                           "stall_diagnosed", "context_condensed", "session_continued",
                           "context_restored", "handoff_supplied", "operation_ambiguous",
                           "loop_handoff"})


# Puts audit events and tool calls on one timeline, newest last (times are ISO UTC).
# Inputs: tools are tool rows ("ts", "tool", "summary", optionally "who" and "round");
#   wrong_tree holds (round, candidate id, role) of verdicts made on another tree than
#   their candidate's commit, which are marked invalid.
# Returns: the last limit rows.
def activity(audit: Sequence[events.AuditEvent], tools: list[dict],
             limit: int = 60, wrong_tree: set | frozenset = frozenset(),
             run_dir: Path | None = None) -> list[dict]:
    out: list[dict] = []
    plan_stop = [x.status for x in audit if isinstance(x, events.TicketOutcome)][-1:] == ["paused_limit"]
    credentials = any(isinstance(x, events.ChainExhausted) and x.reason == "credentials"
                      for x in audit)
    from harness.subscription.continuation import paused_on_connection

    dropped = plan_stop and paused_on_connection(audit)
    paused: list[events.AuditEvent] = []      # the pauses and checkpoints so far
    steps = _step_names(run_dir)
    for e in audit:
        if steps and e.EVENT == "stage_skipped" \
                and getattr(e.role, "value", e.role) not in steps["roles"]:
            # A role a workflow made agent by agent does not have: not its activity.
            continue
        what = _phrase(e, plan_stop, credentials, dropped, paused, run_dir,
                       label=(lambda s, n=steps: n["states"].get(s) or s) if steps else None)
        if e.EVENT in ("request_limit_paused", "state_checkpoint"):
            paused.append(e)
        if what is None:
            continue
        if e.EVENT == "verdict" and (int(e.round or 0), e.candidate_id or "",
                                     getattr(e.role, "value", e.role)) in wrong_tree:
            # Of another tree than its candidate's commit: invalid
            # (harness.review.tree_binding), never the work's.
            from harness.review.tree_binding import WRONG_TREE

            what += f" (invalid: it {WRONG_TREE}, not its candidate's commit)"
        who = _who(e)
        if steps:
            # An agent step's records name its step, not the engine role it runs as.
            who = (steps["agents"].get(getattr(e, "agent", "") or "")
                   or steps["agents"].get(getattr(e, "builder_id", "") or "") or who)
        out.append({"ts": e.ts.isoformat(), "kind": "event", "event": e.EVENT,
                    "who": who, "builder_id": getattr(e, "builder_id", None) or "",
                    "candidate_id": getattr(e, "candidate_id", None) or "",
                    "what": what, "detail": "", "mechanics": e.EVENT in _MECHANICS,
                    "round": int(getattr(e, "round", 0) or 0)})
    for t in tools:
        detail = t["summary"]
        # The verb is the tool name; a summary that repeats it reads as
        # "think · think: ..." and costs a third of the row to say nothing.
        if detail.startswith(t["tool"] + ":"):
            detail = detail[len(t["tool"]) + 1:].strip()
        out.append({"ts": t["ts"], "kind": "tool", "event": "", "who": t.get("who", ""),
                    "builder_id": "", "candidate_id": "", "what": t["tool"], "detail": detail,
                    "mechanics": False, "round": t.get("round", 0)})
    out.sort(key=lambda r: r["ts"] or "")
    return out[-limit:]


# ---------------------------------------------------------------- phase
#
# A few answers to "what is this run doing, and is it waiting for me": the
# statuses are precise and there are about thirty of them, which is right for
# the record and wrong for a glance. Every status maps to exactly one phase
# (``_PHASE_OF_STATUS``), with the action a person can take next, if any, and
# a sentence saying what to do.

PHASES = ("working", "awaiting", "blocked", "finished", "record")
# The actions that act on a run (approve it, spend more on it, continue or
# resume it): a record that is only history offers none of them.
ACTS_ON_THE_RUN = frozenset({"approve", "approve_budget", "continue_limit", "resume"})


# Tells whether a run that ended in this status is offered an action on the run itself
# (approve, approve a larger budget, continue at a limit, resume).
def acts_on_run(status: str) -> bool:
    return _PHASE_OF_STATUS.get(status, ("", "", ""))[1] in ACTS_ON_THE_RUN

# A run that ended ready_for_pr without an approval on its record (its
# configuration did not ask for one before the run): every check passed, and
# nobody has approved anything yet.
READY_NOT_APPROVED = ("Every check passed; no approval was asked for before the run. "
                      "Read the change, then approve it to open the draft PR.")
_PHASE_OF_STATUS = {
    "running": ("working", "", ""),
    "awaiting_approval": ("awaiting", "approve",
                          "Read the change and the checks, then approve it to open a draft PR."),
    "awaiting_review": ("awaiting", "approve",
                        "Review the artifacts in Preview, then approve them or send them back."),
    "ready_for_pr": ("awaiting", "approve",
                     "Approved before it ran and every check passed; open the draft PR."),
    "spec_paused": ("awaiting", "answer", "Haskap asked you something."),
    "spec_ticket_written": ("awaiting", "run_ticket", "A ticket is written; run it."),
    "no_change_needed": ("finished", "", "Every builder found nothing to change."),
    "report_ready": ("finished", "", "The investigation is done. Read its report."),
    "paused_by_owner": ("blocked", "resume", "You paused the run at a safe point; resume it to continue."),
    "target_unmet": ("finished", "", "The target was not reached. The best verified result is kept."),
    "blocked_external": ("blocked", "revise", "Something outside the work stopped the run; the reason is below."),
    "paused_budget": ("awaiting", "approve_budget",
                      "The run paused at its spending threshold. Approve more to continue, or end it and keep the work."),
    "paused_limit": ("awaiting", "continue_limit",
                     "The run is paused and its work is saved. What it needs is below."),
    "escalated_gate": ("blocked", "revise",
                       ("A check refused the change. Read the findings, adjust the task, "
                        "and run it again.")),
    "escalated_round_cap": ("blocked", "revise",
                            "Every round ended blocked. Read the objections, then revise the task."),
    "escalated_undecided": ("blocked", "revise",
                            "No candidate could be chosen. Read the reviews and run again."),
    "escalated_no_valid_branch": ("blocked", "revise", "The run produced no usable candidate."),
    "escalated_deadline": ("blocked", "resume", "The run hit its time limit; resume it."),
    "escalated_request_bound": (
        "blocked", "resume",
        "Its work is saved. Continue it below; you choose how many more requests it gets."),
    "paused_scope": (
        "blocked", "resume",
        "Its work is saved and nothing more was sent. Approve the larger amount below to continue."),
    "agent_failed": ("blocked", "revise",
                     ("An agent could not finish; the reason is below. Adjust the task or the "
                      "agent's models, then run it again.")),
    "escalated_context_overflow": ("blocked", "revise",
                                   "The task was too large for one run; split it."),
    "budget_exceeded": ("blocked", "revise",
                        "The run hit its spend ceiling. Narrow the task or raise the ceiling."),
    "ticket_invalid": ("blocked", "revise",
                       "The task could not be turned into a valid ticket; reword it."),
    "interrupted": ("blocked", "resume", "The run was stopped; resume it to continue."),
    "storage_limit_reached": ("blocked", "resume",
                              "The Library storage limit was reached; free space or raise it, then resume."),
    "run_failed": ("blocked", "report", "The harness failed; the detail says where."),
    "no_work_started": ("blocked", "", "Another run already holds this ticket."),
    "spec_refused": ("blocked", "revise", "Haskap would not write this task; rephrase the request."),
    "spec_no_ticket": ("blocked", "revise", "The conversation ended without a ticket."),
    "spec_interrupted": ("blocked", "", "The conversation was stopped."),
    "unreadable": ("blocked", "", ("This record cannot be opened here. It can be read, but not "
                                   "approved, published or resumed.")),
    "unknown": ("blocked", "", "The run ended without recording how."),
}


from harness.github.record import (
    PUBLISHABLE,
)


# Returns the checkout the run's working copy was made from, as its first working_copy
# record names it (followed through own_data.followed), or "" when it has none or the
# log cannot be read.
def origin_of(run_dir: Path) -> str:
    try:
        with open(Path(run_dir) / "audit.jsonl", encoding="utf-8") as f:
            for line in f:
                if '"working_copy"' not in line:
                    continue
                e = json.loads(line)
                if isinstance(e, dict) and e.get("event") == "working_copy":
                    from harness.runtime.own_data import followed

                    return followed(e.get("origin"))
    except (OSError, ValueError):
        pass
    return ""


# Returns the run's post-run integrity state (harness.decide.integrity.state), or an
# "indeterminate" state naming the error when its record cannot be read.
def integrity_of(run_dir: Path) -> dict:
    from harness.decide import integrity

    try:
        return integrity.state(run_dir)
    except (OSError, ValueError) as exc:
        return {"state": "indeterminate", "reasons": [f"its record could not be read: {exc}"],
                "warnings": [], "candidate": {}}


# Says what the run's own records say the change's checks came to: {"tests" (passed,
# failed or not_recorded), "reviews" (approved, blocked or missing), "reviewers",
# "approval" (truthful.approval_before_run), "gate_failures" (the last gate's failures
# other than human approval), "reassessed" (reassess.not_approvable), "candidate"
# (_candidate_refusal)}. Tests come from the last gate's findings, else that branch's
# last build; reviews from the verdicts of the gate's branch and round. A run that
# recorded no gate or review says so and is never read as passing.
def code_checks(run_dir: Path) -> dict:
    raw = _raw_audit(run_dir)
    gates = [e for e in raw if e.get("event") == "gate"]
    gate = gates[-1] if gates else {}
    branch = gate.get("branch")
    tests = "not_recorded"
    for f in gate.get("findings") or []:
        if isinstance(f, dict) and f.get("check") in ("required_check:tests", "tests") \
                and isinstance(f.get("passed"), bool):
            tests = "passed" if f["passed"] else "failed"
    if tests == "not_recorded":
        builds = [e for e in raw if e.get("event") == "build"
                  and (not branch or e.get("branch") == branch)]
        if builds and isinstance(builds[-1].get("tests_passed"), bool):
            tests = "passed" if builds[-1]["tests_passed"] else "failed"
    votes = [e for e in raw if e.get("event") == "verdict"
             and (not gate or (e.get("branch") == branch and e.get("round") == gate.get("round")))]
    reviews = ("missing" if not votes else "blocked" if any(v.get("verdict") == "block" for v in votes)
               else "approved")
    # And whether a person's approval was given before the run, as the gate
    # recorded it: "not_required" is no approval (harness.record.truthful).
    from harness.record import reassess, truthful

    return {"tests": tests, "reviews": reviews, "reviewers": len(votes),
            "approval": truthful.approval_before_run(raw),
            # What the last gate failed on besides the person's approval: a
            # status alone never offers approval over a gate that failed.
            "gate_failures": [str(f) for f in gate.get("failures") or ()
                              if f != "human_approval"],
            # The gate's passes read under the current rules: why a run that
            # ended approvable is not, else "" (harness.record.reassess).
            "reassessed": reassess.not_approvable(run_dir),
            # Whether its record binds the candidate approval would push (its
            # reviews and required checks of that commit): the publisher's own
            # refusal, read before Approve is offered.
            "candidate": _candidate_refusal(run_dir, raw)}


# Returns harness.github.publish.not_approvable(run_dir) for a run whose last outcome is
# publishable (the publisher's own refusal, read before Approve is offered); "" otherwise.
def _candidate_refusal(run_dir: Path, raw: list[dict]) -> str:
    outs = [e for e in raw if e.get("event") == "ticket_outcome"]
    if not outs or outs[-1].get("status") not in PUBLISHABLE:
        return ""
    from harness.github import publish

    return publish.not_approvable(run_dir)


# Returns (where the code's own checks stand, as the first clause of a sentence, whether
# both tests and reviews are good), from code_checks; checks not recorded are not "passed".
def code_clause(code: dict | None) -> tuple[str, bool]:
    if code is None:
        return "The change's test and review results are not shown here", False
    if code.get("reassessed"):
        return str(code["reassessed"]), False
    t, r = code.get("tests"), code.get("reviews")
    if t == "passed" and r == "approved":
        return "The code passed its tests and reviews", True
    tests = {"passed": "The code's tests passed", "failed": "The code's tests did not pass"}.get(
        str(t), "No test result is recorded")
    review = {"approved": "its reviews approved it", "blocked": "a review blocked it"}.get(
        str(r), "no review is recorded")
    return f"{tests}, {'but' if t == 'passed' else 'and'} {review}", False


# Returns the next-step sentence where approval would be offered, for an integrity state
# that is not passed ("pending", "failed", anything else said as indeterminate), led by
# code_clause so the code and the run are said apart.
def integrity_next(state: str, code: dict | None) -> str:
    clause, good = code_clause(code)

    # Joins the code clause and the rest of the sentence ("but" when the code is good).
    def then(rest: str) -> str:
        return f"{clause}, but {rest}" if good else f"{clause}. {rest[0].upper()}{rest[1:]}"
    if state == "pending":
        return (f"{clause}. The run's post-run integrity validation has not finished; "
                "approval opens once it passes.")
    if state == "failed":
        return then("the run's post-run integrity validation failed, so it is not eligible for "
                    "approval or publication. The change stays available to inspect.")
    return then("the run's post-run integrity validation is indeterminate: required evidence "
                "is missing, so it is not eligible for approval or publication. The change "
                "stays available to inspect.")


# Returns the next-step sentence for a run that passed but has no GitHub origin to
# publish to: it is approved here all the same, and nothing is published.
def no_destination_next(code: dict | None) -> str:
    clause, good = code_clause(code)
    return (f"{clause}{', and the' if good else '. The'} run's integrity validation passed. This run's "
            "repository has no GitHub origin, so nothing is published. Approve it to record your "
            "approval and keep the change to download and apply to your project, or request "
            "changes.")

# Where a run whose code passed stands, said the same way by the run list,
# the run page's header, summary and publish facts, and the server's phase.
ELIGIBILITY_LABEL = {
    "eligible": "Ready for review",
    "pending": "Code passed. Integrity validation pending.",
    "failed": "Integrity check failed. Publication unavailable.",
    "indeterminate": "Integrity evidence incomplete. Publication unavailable.",
    "no_destination": "Change ready. No publishing destination configured.",
    "reassessed": "Not approvable under current rules",
    "gate_failed": "Final checks did not pass. Approval unavailable.",
    "not_bound": "Checks don't match this candidate. Approval unavailable.",
}
PUBLISHING_FACT = {
    "reassessed": ("Unavailable: under the current rules a required check does not pass, or "
                   "its pass cannot be established"),
    "gate_failed": "Unavailable: the recorded final checks did not pass",
    "not_bound": "Unavailable: the recorded checks don't all match the candidate it would publish",
    "pending": "Not yet: integrity validation has not finished",
    "failed": "Unavailable: a required integrity check failed",
    "indeterminate": "Unavailable: required integrity evidence is missing",
    "no_destination": ("Not available: this repository has no GitHub origin. Approving "
                       "records your approval; nothing is published"),
}
# Not asked: a caller that did not look up the run's destination.
UNKNOWN_DESTINATION = object()


# Says whether a run whose code passed (a PUBLISHABLE status) may be approved and published.
# Inputs: integrity is integrity_of's state; destination the GitHub repository of the
#   checkout the run's copy came from, None when it has no GitHub origin,
#   UNKNOWN_DESTINATION when the caller did not look; code is code_checks' result.
# Returns: {"state", "label", "next", "destination", "code", "facts"}, or None for any
#   other status. Tried in order: "reassessed", "gate_failed", "not_bound", integrity
#   ("pending", "failed", or "indeterminate" for anything not passed, including not
#   read), "no_destination" (approval offered, nothing published: stages.approve_local), else
#   "eligible", the state that offers approval and publishing.
# This is what every view says; the publisher checks all of it again itself and is what
# enforces it.
def eligibility(status: str, *, integrity: dict | None,
                destination: object = UNKNOWN_DESTINATION,
                code: dict | None = None) -> dict | None:
    if status not in PUBLISHABLE:
        return None
    # Not read is not passed: a view that did not look offers nothing.
    it = (integrity or {}).get("state") or "indeterminate"
    if code is not None and code.get("reassessed"):
        # A required check the gate passed is no pass under the current rules
        # (harness.record.reassess): nothing is offered, and the page says why.
        state, nxt = "reassessed", (f"{code['reassessed']}. Approval is not offered: resume the "
                                    "run or run the task again so the check is made under the "
                                    "current rules.")
    elif code is not None and code.get("gate_failures"):
        # The run's status says passed, but its own gate record does not.
        state, nxt = "gate_failed", ("The recorded final checks did not pass ("
                                     + ", ".join(code["gate_failures"])
                                     + "). Approval is not offered.")
    elif code is not None and code.get("candidate"):
        # Its record does not bind the candidate approval would push
        # (harness.github.publish.not_approvable): the publisher refuses it.
        state, nxt = "not_bound", (f"{code['candidate'][:1].upper()}{code['candidate'][1:]}. "
                                   "Approval is not offered: run the task again.")
    elif it != "passed":
        state = it if it in ("pending", "failed") else "indeterminate"
        nxt = integrity_next(state, code)
    elif destination is None:
        state, nxt = "no_destination", no_destination_next(code)
    else:
        state, nxt = "eligible", _PHASE_OF_STATUS[status][2]
        if status == "ready_for_pr" and code is not None and \
                code.get("approval", "recorded") != "recorded":
            nxt = READY_NOT_APPROVED
    repo = destination if isinstance(destination, str) else None
    return {"state": state, "label": ELIGIBILITY_LABEL[state], "next": nxt, "destination": repo,
            "code": code,
            "facts": {"code": "passed" if code_clause(code)[1] else code_clause(code)[0],
                      "integrity": it or "indeterminate",
                      "publishing": PUBLISHING_FACT.get(state)
                      or ("Available: approve to open a draft PR" + (f" in {repo}" if repo else ""))}}


# Returns {"phase", "action", "next"} for a run, plus "label" for a run whose code passed
# (eligibility), a paused run (with "paused" and "state") or one that cannot be opened
# (unreadable, from unreadable_note, which decides first). Then the publication record
# decides: a candidate rejected or with changes requested (its "approval" state) is
# finished with no action; "published" (a pull request) is finished with action
# "open_pr"; "pushed" (a
# branch) and "prepared" (a local commit) are awaiting with action "approve", each said by
# harness.github.record.done_words from its git_state; "in_progress" is working
# (working_words); "failed" is blocked with its next_step as the action and its recovery
# sentence. A lost or quiet run says so. record_only (an evaluation trial
# or a record from an older harness) and history (a log that is not this version's
# trusted record) make a run that would be acted on a "record" that offers nothing.
def phase_of(status: str, *, running: bool, publication: dict | None = None,
             liveness: str = "live", record_only: bool = False,
             integrity: dict | None = None,
             destination: object = UNKNOWN_DESTINATION,
             unreadable: dict | None = None, code: dict | None = None,
             history: bool = False) -> dict:
    pub = publication or {}
    state = pub.get("state")
    if status == "unreadable" and unreadable:
        return {"phase": "blocked", "action": "", "next": unreadable["sentence"],
                "label": unreadable["label"]}
    decided = (pub.get("approval") or {}).get("state")
    if decided == "approved_locally":
        # Approved with no GitHub origin (harness.github.stages.approve_local): nothing to do.
        return {"phase": "finished", "action": "", "next": pub["approval"].get("words", ""),
                "label": "Approved. Nothing published."}
    if decided in ("rejected", "changes_requested"):
        # The person decided (harness.github.record.approval_of): this candidate is not
        # offered for approval or publication again; a revision continues in its own run.
        return {"phase": "finished", "action": "", "next": pub["approval"].get("words", "")}
    if state in ("published", "pushed", "prepared"):
        # Said by the Git state the record shows (harness.github.record.done_words);
        # a branch or a local commit can still go on to a pull request.
        from harness.github.record import done_words

        return {"phase": "finished" if state == "published" else "awaiting",
                "action": "open_pr" if state == "published" else "approve",
                "next": done_words(pub)}
    if state == "in_progress":
        from harness.github.record import working_words

        return {"phase": "working", "action": "", "next": working_words(pub)}
    if state == "failed":
        from harness.github.record import NEXT_STEP, RETRYABLE

        kind = pub.get("kind") or ""
        step = pub.get("next_step") or NEXT_STEP.get(kind, (
            "resume" if pub.get("auth_id") else "approve_again") if kind in RETRYABLE
            else "run_again")
        return {"phase": "blocked", "action": step,
                "next": pub.get("recovery") or pub.get("error") or "Publishing failed."}
    if liveness == "lost" and status in ("running", "unknown", ""):
        # Resumed from its record like an interrupted run (finished calls taken up); "lost"
        # lets the page check first whether a resume would start (resume-preview).
        return {"phase": "blocked", "action": "resume", "lost": True,
                "next": ("The run's process ended without recording an outcome (it was "
                         "killed, crashed, or the machine restarted). What it finished is "
                         "kept; resume it to continue.")}
    if running and liveness == "quiet":
        return {"phase": "working", "action": "stop",
                "next": ("Nothing has been heard from the run for a while. It may be inside "
                         "a long step; if it stays quiet, stop it.")}
    if running:
        return {"phase": "working", "action": "stop", "next": ""}
    if (record_only and status in PUBLISHABLE) or (history and acts_on_run(status)):
        # Displayable is not approvable: an evaluation trial, or a run written
        # by an older harness, is shown as what it is and offers nothing: not
        # approval, not publication, not a resume. (``history``: the log is not
        # this version's trusted record. A run whose working copy is merely
        # gone can still be resumed, so that alone is not history.)
        return {"phase": "record", "action": "",
                "next": "A historical record. It is shown for reading; it cannot be "
                        "approved, published or resumed."}
    el = eligibility(status, integrity=integrity, destination=destination, code=code)
    if el is not None and el["state"] == "no_destination":
        # Approved here with nothing published (harness.github.stages.approve_local).
        return {"phase": "awaiting", "action": "approve", "next": el["next"],
                "label": el["label"]}
    if el is not None and el["state"] != "eligible":
        # The gate accepted the code, and nothing is offered: the run has not
        # shown it was produced as configured, or there is nowhere to publish.
        phase = "awaiting" if el["state"] == "pending" else "blocked"
        return {"phase": phase, "action": "", "next": el["next"], "label": el["label"]}
    phase, action, sentence = _PHASE_OF_STATUS.get(status, ("blocked", "", ""))
    if status == "ready_for_pr" and code is not None and \
            code.get("approval", "recorded") != "recorded":
        sentence = READY_NOT_APPROVED
    out = {"phase": phase, "action": action, "next": sentence}
    if el is not None:
        out["label"] = el["label"]
    if status in PAUSED_LABEL:
        # Paused with its work saved: said the same in the run list and the
        # run's header, never "Stopped" or a failure.
        out.update(paused=True, state="paused", label=PAUSED_LABEL[status])
    return out


# The outcomes that leave a run paused with its work saved, and what the run
# list and the header call each (phase_of adds "paused", "state" and this label; the
# page's run list reads phase.paused).
PAUSED_LABEL = {
    "escalated_request_bound": "Paused: an agent used all its requests",
    "paused_scope": "Paused before sending, work saved",
    "paused_limit": "Paused, work saved",
    "paused_budget": "Paused at the spending threshold",
    "paused_by_owner": "Paused by you",
}


# What is true of every record that may be read here and not acted on: said in
# the same words by the run list, the run page and Troubleshooting.
READ_ONLY = "It can be read, but not approved, published or resumed here."


# Describes a run this version cannot open as a run: {"kind", "lines", "label",
# "sentence", "schema", "read_only", "detail"}. kind is "damaged" (some log lines are not
# records; also when the first line, which says what wrote the log, is damaged),
# "unsupported" (made by an unsupported development version: another schema, other in-run
# behaviours or saved definition (harness.record.run_build.unsupported_because), or events
# and fields this version does not have; said in run_build.SENTENCE only, with a
# sanitized diagnostic in "detail" that is also logged once) or "unreadable" (other says
# why). Every kind is read-only. Read from the files, never rewritten or removed.
def unreadable_note(run_dir: Path, exc: BaseException | None = None, *, other: str = "") -> dict:
    from harness.record import jsonl, run_build

    lines: list[int] = []
    schema: int | None = None
    different = isinstance(exc, events.UnreadableEvent)
    why = ""
    try:
        tol = jsonl.read_tolerant(Path(run_dir) / "audit.jsonl")
    except Exception:  # noqa: BLE001 - a diagnosis, never a reason the list fails
        tol = None
    if tol is not None:
        lines = [int(p["line"]) for p in tol.problems]
        if tol.records:
            first = tol.records[0]
            if first.get("event") in (events.RunStart.EVENT, events.SpecStart.EVENT) \
                    and isinstance(first.get("schema_version"), int):
                schema = first["schema_version"]
            try:
                events.parse_all(tol.records, headless_schema=marker_schema(run_dir))
            except (ValueError, TypeError):      # ``UnreadableEvent`` is a ValueError
                different = True
            if 1 not in lines:
                try:
                    why = run_build.unsupported_because(run_dir, tol.records, for_read=True)
                except Exception:  # noqa: BLE001 - a diagnosis, never a reason the list fails
                    why = ""
    if schema is None:
        schema = marker_schema(run_dir)
    if different and 1 in lines:
        # The record that says which version wrote the log is the damaged
        # one: nothing here says it is another version.
        return {"kind": "damaged", "lines": lines, "schema": None, "read_only": True,
                "label": "Damaged record, read only",
                "sentence": (f"This record is damaged ({_lines_phrase(lines)}), including the first, "
                             f"which says what wrote the log; the rest cannot be read as a run without it. {READ_ONLY}")}
    if different or why:
        detail = why or (f"its records do not match schema {events.SCHEMA}"
                         + (f" (it records schema {schema})" if isinstance(schema, int) else ""))
        _log_unsupported(Path(run_dir), detail)
        return {"kind": "unsupported", "lines": lines, "schema": schema, "read_only": True,
                "label": "Unsupported version", "detail": detail,
                "sentence": run_build.SENTENCE}
    if lines:
        return {"kind": "damaged", "lines": lines, "schema": schema, "read_only": True,
                "label": "Damaged record, read only",
                "sentence": f"This record is damaged ({_lines_phrase(lines)}). {READ_ONLY}"}
    return {"kind": "unreadable", "lines": [], "schema": schema, "read_only": True,
            "label": "Cannot be opened here",
            "sentence": (other or "This record is incomplete or in a shape this version does not read.")
            + " It is shown read-only."}


# The runs whose unsupported record was already logged by this process.
_LOGGED_UNSUPPORTED: set[str] = set()


# Logs, once per run directory and process, that a run's record is unsupported: its id
#   and the sanitized reason (no record content), on stderr.
def _log_unsupported(run_dir: Path, detail: str) -> None:
    key = str(run_dir)
    if key in _LOGGED_UNSUPPORTED:
        return
    _LOGGED_UNSUPPORTED.add(key)
    print(f"haskap: run {run_dir.name} is not shown: {detail}", file=sys.stderr)


# Returns "line 3" or "lines 1, 4 and 2 more" (at most six named).
def _lines_phrase(lines: Sequence[int]) -> str:
    shown = ", ".join(str(n) for n in lines[:6])
    more = f" and {len(lines) - 6} more" if len(lines) > 6 else ""
    return (f"line {shown}" if len(lines) == 1 else f"lines {shown}{more}")


# Tells whether a run's log is not the orchestrator's own trusted record
# (events.untrusted_because: an evaluation trial, a spec conversation, another schema,
# unconfined tools), was made by an unsupported development version
# (run_build.unsupported_because), or its working copy directory is gone.
# Errors: ValueError through read_jsonl for a damaged log.
def is_record_only(run_dir: Path) -> bool:
    from harness.record import run_build

    raw = read_jsonl(run_dir / "audit.jsonl")
    if events.untrusted_because(raw[0] if raw else {}) or run_build.unsupported_because(run_dir, raw, for_read=True):
        return True
    for rec in raw:
        if rec.get("event") == "working_copy":
            from harness.runtime.own_data import followed

            path = followed(rec.get("path"))
            return not (path and Path(path).is_dir())
    return False


# Returns why a run is history rather than a record this version can act on (an
# evaluation trial, a record an unsupported development version made, tools that were
# not confined, an unreadable log), or "".
def historical_reason(run_dir: Path) -> str:
    from harness.record import run_build

    try:
        raw = read_jsonl(run_dir / "audit.jsonl")
    except ValueError as exc:
        return f"its log is unreadable: {exc}"
    head = raw[0] if raw else {}
    if head.get("event") not in (events.RunStart.EVENT, events.SpecStart.EVENT):
        schema = _archived_schema(run_dir)
        if schema is not None and schema != events.SCHEMA:
            return run_build.WORDS
        return "an evaluation trial"
    if head.get("event") == events.SpecStart.EVENT:
        return ""
    return events.untrusted_because(head) or run_build.unsupported_because(run_dir, raw, for_read=True)


# Says why a run's record can be read here and not acted on, as one diagnosis for every
# view (run list, run page, Troubleshooting).
# Returns: {"kind", "label", "sentence", "lines", "schema", "reason", "read_only"} with
#   kind "damaged", "unsupported" (unreadable_note), "unreadable" or "historical" (an
#   evaluation trial, unconfined tools, or a publishable run whose working copy is
#   gone); None for a whole record of this version the page can act on.
def record_restriction(run_dir: Path) -> dict | None:
    try:
        read_audit(run_dir)
    except UnreadableRun as exc:
        note = unreadable_note(run_dir, exc.__cause__ or exc)
    except (ValueError, TypeError, OSError) as exc:
        note = unreadable_note(run_dir, exc)
    else:
        why = historical_reason(run_dir)
        if not why:
            # A whole, trusted record whose working copy is gone: its change cannot
            # be approved or published; what it did not finish can still be resumed.
            try:
                raw = read_jsonl(run_dir / "audit.jsonl")
                gone = is_record_only(run_dir)
            except (ValueError, OSError):
                return None
            ended = [e.get("status") for e in raw if e.get("event") == "ticket_outcome"]
            if not gone or not ended or ended[-1] not in PUBLISHABLE:
                return None
            return {"kind": "historical", "lines": [], "schema": recorded_schema(run_dir), "read_only": True,
                    "label": "Historical record", "reason": "its working copy is no longer on this computer",
                    "sentence": ("Its working copy is no longer on this computer. The change is shown for "
                                 "reading; it cannot be approved or published.")}
        return {"kind": "historical", "lines": [], "schema": recorded_schema(run_dir), "read_only": True,
                "label": "Historical record", "reason": why,
                "sentence": (f"Historical record: {why}. It is shown for reading; it cannot be approved, "
                             "published or resumed.")}
    return {**note, "reason": note["sentence"]}


# Returns the archive marker's schema_version, or None (as marker_schema).
def _archived_schema(run_dir: Path) -> int | None:
    try:
        raw = json.loads(read_text_safely(run_dir / "archive.json", cap=1 << 20))
    except (OSError, ValueError):
        return None
    v = raw.get("schema_version") if isinstance(raw, dict) else None
    return v if isinstance(v, int) else None


# Returns the run's publication state (harness.github.record.publication_state), or a
# "failed" state naming the error when its record cannot be read.
# Side effects: Probes the publish lock (lock_held: a brief flock taken and released) to
#   tell a publication in progress.
def publication_of(run_dir: Path) -> dict:
    from harness.github.record import lock_held, publication_state, read_publication

    try:
        return publication_state(read_publication(run_dir.name),
                                 lock_present=lock_held(run_dir.name))
    except (OSError, ValueError) as exc:
        from harness.paths import publications_root

        return {"state": "failed", "kind": "unreadable", "retryable": False,
                "next_step": "run_again", "error": f"the publication record is unreadable: {exc}",
                "recovery": f"inspect it in {publications_root() / run_dir.name}"}


# What a deterministic check is doing, as a lane says it.
CHECK_WORDS = {
    "tests": "running the test suite on its change",
    "efficacy": "reverting the fix and re-running the tests (the efficacy check)",
    "evidence_rerun": "re-running a reviewer's evidence in a clean copy",
    "acceptance_tests": "running the acceptance tests on a copy of its change",
    "app_launch": "starting its application to check it in a browser",
}


# Returns the checks that have started and not ended, each with when it began.
def _open_checks(audit: Sequence[events.AuditEvent]) -> list[dict]:
    open_: dict[tuple, dict] = {}
    for e in audit:
        if not isinstance(e, events.CheckStarted | events.CheckEnded):
            continue
        key = (e.check, e.candidate_id or "", e.reviewer_role.value if e.reviewer_role else "",
               int(e.round or 0))
        if isinstance(e, events.CheckStarted):
            open_[key] = {"check": e.check, "candidate_id": e.candidate_id or "",
                          "builder_id": e.builder_id or "",
                          "role": e.reviewer_role.value if e.reviewer_role else "",
                          "round": int(e.round or 0), "since": e.ts.isoformat()}
        else:
            open_.pop(key, None)
    return list(open_.values())


# Returns the final checks of one round for the page: "done", "failed" (with the failed
# checks), "awaiting_approval" (every check passed and only the person's approval is
# outstanding, which the gate records as passed=False), "skipped" (no change chosen),
# "not_reached" (the run ended first) or "pending" (live).
def _gate_state(rnd: Round, live: bool) -> dict:
    failures = set(rnd.gate_failures)
    checks = [{**f, "state": ("passed" if f.get("passed") else
                              "pending" if f.get("check") == "human_approval" else "failed")}
              for f in rnd.gate_findings]
    base = {"checks": checks, "branch": rnd.gate_branch}
    if rnd.gate_passed is None:
        if rnd.synthesis_action and rnd.synthesis_action not in ("select", "merge"):
            return {**base, "status": "skipped",
                    "detail": "no change was chosen this round, so there was nothing to check"}
        if not live:
            return {**base, "status": "not_reached",
                    "detail": "the run ended before the final checks"}
        return {**base, "status": "pending", "detail": "run once a change is chosen"}
    if rnd.gate_passed:
        return {**base, "status": "done", "detail": "every final check passed"}
    if failures == {"human_approval"}:
        return {**base, "status": "awaiting_approval",
                "detail": "every check passed; your approval is outstanding"}
    return {**base, "status": "failed",
            "detail": "failed: " + ", ".join(sorted(failures - {"human_approval"}))}


# The step a run is on, from what is open in it: agents working, checks
# running, or the deterministic step between them.
_PHASE_OF_ROLE = (("builder", "building"), ("security_reviewer", "reviewing"),
                  ("architecture_reviewer", "reviewing"), ("synthesizer", "deciding"),
                  ("rnd_compare", "comparing approaches"), ("planner", "planning"),
                  ("dependency_check", "checking dependencies"), ("escalation", "summarising"),
                  ("spec", "talking with you"))


# Says where a live run is: its round of how many (the limit from the saved workflow),
# the step, everything working now with when it began, and how many of this round's
# reviews are back.
# Inputs: agents are live_view's per-role rows; open_checks come from _open_checks.
def _progress(audit: Sequence[events.AuditEvent], view: RunView, agents: dict,
              open_checks: list[dict], run_dir: Path) -> dict:
    from harness.workflow import definition as wf

    saved = wf.load_saved(run_dir) or {}
    rounds = [e.round for e in _of(audit, events.RoundStart)]
    current = max(rounds) if rounds else 0
    working = []
    for a in agents.values():
        if a["ended"]:
            continue
        quiet_since = max((t["ts"] for t in a["tools"] if t["ts"]), default=None) or a["first_ts"]
        working.append({"kind": "role", "role": a["role"], "builder_id": a["builder_id"],
                        "candidate_id": a["candidate_id"], "round": a["round"],
                        "since": a["first_ts"], "quiet_since": quiet_since,
                        "calls": sum(1 for t in a["tools"] if t["tool"] != "message")})
    working += [{"kind": "check", **c} for c in open_checks]
    roles = {w["role"] for w in working if w["kind"] == "role"}
    phase = next((word for role, word in _PHASE_OF_ROLE if role in roles), "")
    if not phase:
        phase = "checking" if open_checks else view.stage
    reviews = None
    this_round = next((r for r in view.rounds if r.number == current), None)
    if this_round is not None and this_round.candidates:
        built = [c for c in this_round.candidates if not c.no_change_needed]
        ended = sum(1 for e in _of(audit, events.RoleEnded)
                    if e.round == current and e.role.value.endswith("reviewer"))
        reviews = {"back": min(ended, 2 * len(built)), "expected": 2 * len(built)}
    return {"round": current, "max_rounds": (saved.get("parameters") or {}).get("max_rounds"),
            "phase": phase, "working": working, "reviews": reviews}


# Builds the live view's "spend" block: what has been spent and whether that is all of
# it. Every figure is a calculated cost (token counts at the run's pinned prices), not
# an invoice. While a role runs, its admitted hold (call_dispatched, held_usd) and the
# calculated cost of the requests the proxy has answered for it so far (running_usd) are
# shown; a call dispatched and never charged in a finished run is unresolved
# (harness.record.calls.unresolved); a resumed run's earlier spend is carried in. A
# subscription-only run (no_api) shows no approved API amount.
# Inputs: live means the run is still going (in-flight requests are read from its
#   request log); raw is the audit log as dicts.
# Returns: recorded, approved, held, running, in-flight, carried, unreported (the part of
#   recorded and carried counted at a worst case) and unresolved amounts,
#   unpriced calls and tokens, the price table, the next round's admission and the time limit.
def _spend(view: RunView, agents: dict, proxy: list[dict], spans: list[dict],
           live: bool, run_dir: Path | None = None, raw: Sequence[dict] = ()) -> dict:
    from harness.record import calls as calls_mod

    priced = {sp.get("grant_id") for sp in spans if sp.get("model") and sp.get("grant_id")}
    calls = [r for r in proxy if int(r.get("status") or 0) < 400]
    unpriced = [r for r in calls if r.get("grant_id") not in priced] if live else []
    working = sum(1 for a in agents.values() if not a["ended"]) if live else 0
    of = lambda name: [e for e in raw if e.get("event") == name]
    charged = {e.get("call_id") for e in of("call_charged")}
    running = [e for e in of("call_dispatched") if e.get("call_id") not in charged] if live else []
    seen = {}
    for r in proxy:
        if r.get("call_id") in {e.get("call_id") for e in running}:
            seen[r["call_id"]] = seen.get(r["call_id"], 0.0) + float(r.get("calculated_usd") or 0.0)
    unresolved = calls_mod.unresolved(run_dir) if (run_dir is not None and not live) else []
    # Requests sent and not yet answered, each held at its worst case; and
    # any answer that cost more than its reservation (none is expected).
    answered = {r.get("request_id") for r in proxy}
    inflight = ([r for r in read_jsonl(run_dir / calls_mod.REQUESTS) if not r.get("refused")
                 and r.get("request_id") not in answered] if live and run_dir is not None else [])
    exceeded = [{k: r.get(k) for k in ("request_id", "role", "model", "reserved_usd",
                                       "calculated_usd")} for r in proxy if r.get("exceeded")]
    pinned = (of("prices_pinned") or [{}])[-1]
    ends = [e for e in raw if e.get("event") == "run_end" and isinstance(e.get("spend"), dict)]
    end = ends[-1]["spend"] if ends else {}
    total = float(end.get("usd") or 0.0) if end else None
    carried = (round(total - view.cost_usd, 4) if total is not None and view.resumed_from
               and total > view.cost_usd + 1e-6 else 0.0)
    # The part of the recorded spend (carried included) counted at a worst case because a
    # request's usage was not reported: held against the limit, never shown as charged.
    unreported = max(sum(float(e.get("unreported_usd") or 0.0) for e in of("call_charged")),
                     float(end.get("unreported_usd") or 0.0))
    rounds = of("round_admission")
    start = (of("run_start") or [{}])[0]
    # What the person approved for the run, when an approval raised it since the
    # definition was saved (a continuation applied once, with the envelope as raised).
    applied = of("budget_authorisation_applied")
    # A run on subscriptions only has no API limit: a resume's approval that
    # added nothing carries the run's internal envelope, which is not one, and
    # showing it would read as "API spend so far: $0.00 of $40.00 limit".
    # Every run records the policy "chains" (harness.subscription.policy.CHAINS).
    routes = (of("billing_routes") or [{}])[-1]
    no_api = (routes.get("policy") == "chains"
              and not float(routes.get("allowance_approved_usd") or 0.0)
              and not float(routes.get("fallback_usd") or 0.0)
              and not any(r.get("kind") == "api" for r in routes.get("chain_routes") or [])
              and not any(float(a.get("amount_usd") or 0.0) > 0 for a in applied))
    return {"recorded_usd": view.cost_usd, "complete": not live or (not working and not unpriced),
            "approved_usd": ((float(applied[-1].get("envelope_usd") or 0.0) or None)
                             if applied and not no_api else None),
            "working_agents": working, "unpriced_calls": len(unpriced),
            "unpriced_tokens": sum(int(r.get("tokens") or 0) for r in unpriced),
            "model_calls": len(calls), "calculated": True,
            "prices": ({"version": pinned.get("version", ""), "checked": pinned.get("checked", ""),
                        "taken_from": pinned.get("taken_from", ""),
                        "differs": bool(pinned.get("differs"))} if pinned else None),
            "held_usd": round(sum(float(e.get("hold_usd") or 0.0) for e in running), 4),
            "running_usd": round(sum(seen.values()), 4),
            "inflight_requests": len(inflight),
            "inflight_reserved_usd": round(sum(float(r.get("bound_usd") or 0.0) for r in inflight), 4),
            "exceeded": exceeded,
            "carried_usd": carried,
            "unreported_usd": round(unreported, 4),
            "unresolved": unresolved,
            "unresolved_usd": round(sum(c["counted_usd"] for c in unresolved), 4),
            "next_round": ({k: rounds[-1].get(k) for k in
                            ("round", "estimate_usd", "basis", "left_usd", "admitted")}
                           if rounds else None),
            "time": {"seconds": float(start.get("deadline_seconds") or 0.0),
                     "used_before": float(start.get("deadline_used_seconds") or 0.0),
                     "extended": [{k: e.get(k) for k in ("extra_seconds", "total_seconds", "by")}
                                  for e in of("deadline_extended")]}}


# Returns "code: detail" from the last ConversationErrorEvent among a conversation's last
# three event files (its id reduced to hex digits for the path), or "".
def _conversation_stop(run_dir: Path, conversation_id: str) -> str:
    if not conversation_id:
        return ""
    import re as _re
    folder = run_dir / "conversations" / _re.sub(r"[^0-9a-f]", "", conversation_id) / "events"
    try:
        names = sorted(p.name for p in folder.iterdir())[-3:]
    except OSError:
        return ""
    for name in reversed(names):
        try:
            e = json.loads(read_text_safely(folder / name, cap=1 << 20))
        except (OSError, ValueError):
            continue
        if e.get("kind") == "ConversationErrorEvent":
            return f"{e.get('code', '')}: {e.get('detail', '')}".strip(": ")
    return ""


# Returns the failure each chain entry ended on, by (builder id, model), with its route:
# from chain_transition (the entry a call moved on from) and chain_exhausted (every entry).
def _chain_causes(audit: Sequence[events.AuditEvent]) -> dict[tuple[str, str], dict]:
    out: dict[tuple[str, str], dict] = {}
    for e in audit:
        if isinstance(e, events.ChainTransition) and e.cause:
            out[(e.builder_id or "", e.from_model)] = {**e.cause, "route": e.from_route}
        elif isinstance(e, events.ChainExhausted):
            for t in e.entries:
                if isinstance(t, dict) and isinstance(t.get("cause"), dict):
                    out[(e.builder_id or "", str(t.get("model") or ""))] = {
                        **t["cause"], "route": t.get("route") or ""}
    return out


# Returns a stop reason as a person reads it (story.plain_stop without its leading "it ").
def _plain_stop(reason: str) -> str:
    from harness.ui import story
    text = story.plain_stop(reason)
    return text.removeprefix("it ")


# Returns workflow.json's "version", or None when absent or unreadable.
def _workflow_version(run_dir: Path) -> int | None:
    try:
        v = json.loads((Path(run_dir) / "workflow.json").read_text()).get("version")
    except (OSError, ValueError, AttributeError):
        return None
    return v if isinstance(v, int) else None


# Returns _live_view's result with re-assessed results marked (reassessed_view), the
# candidate's standing added (standing.apply_view) and a request-limit pause said without
# the counts an earlier record wrote at the pause (pause_words.timeless; the counts shown
# are the ledger's, request_usage and resume_scope).
# Side effects: Sets the troubleshooting.SIGNED_IN context variable during the build, so
#   Kimi Code reached through the Kimi sign-in is never shown as a membership key.
# Errors: UnreadableRun as build_view.
def live_view(run_dir: Path, *, destination: object = UNKNOWN_DESTINATION) -> dict:
    from harness.ui import troubleshooting as ts

    token = ts.SIGNED_IN.set(ts.signed_in_routes(_raw_audit(run_dir)))
    try:
        # A recorded result the current rules read differently is shown so,
        # beside what was recorded (harness.ui.reassessed_view).
        from harness.ui import pause_words, reassessed_view, standing

        # Where its candidate stands, one model every page draws.
        return pause_words.timeless(standing.apply_view(reassessed_view.apply_view(
            _live_view(run_dir, destination=destination), run_dir), run_dir))
    finally:
        ts.SIGNED_IN.reset(token)


# Returns protected_activity.attempts for this run: its tool spans, its guard's
# decisions (hooks.jsonl) and its ticket's protected inputs (folders found in the
# working copy).
def _protected_attempts(run_dir: Path, view, spans: list[dict]) -> list[dict]:
    from harness.ui import protected_activity

    ticket = view.ticket if isinstance(view.ticket, dict) else {}
    protected = [str(p) for p in ticket.get("protected_files") or []]
    copy = str((view.working_copy or {}).get("path") or "")
    folders = [p for p in protected if copy and (Path(copy) / p.strip("/")).is_dir()]
    try:
        hooks = read_jsonl(run_dir / "hooks.jsonl")
    except (OSError, ValueError):
        hooks = []
    return protected_activity.attempts(spans, hooks, protected, names=ROLE_NAME,
                                       folders=folders)


# Returns search_activity.summary for this run, or "" when it cannot be read.
def _search_summary(run_dir: Path) -> str:
    from harness.ui import search_activity

    try:
        return search_activity.summary(run_dir)
    except Exception:  # noqa: BLE001 - a damaged research record is not the run page's failure
        return ""


# Returns search_activity.lines for this run, or [] when it cannot be read.
def _search_lines(run_dir: Path) -> list[dict]:
    from harness.ui import search_activity

    try:
        return search_activity.lines(run_dir, names=ROLE_NAME)
    except Exception:  # noqa: BLE001 - a damaged research record is not the run page's failure
        return []


# Returns what the milestone verification that judged an acceptance test run counted
# ({"milestone", "source", "not_yet_due", "reachable", "due_failed", "sources"}), or None.
def _due_of_run(run_dir: Path, e: events.AcceptanceTestsRun) -> dict | None:
    from harness.ui import due_view

    try:
        j = due_view.judgement_for(run_dir, event="acceptance_tests_run", ts=e.ts.isoformat())
    except Exception:  # noqa: BLE001 - the results as recorded, never a failed page
        return None
    if j is None:
        return None
    # The verification's one account (harness.ui.due_view._union): every view
    # counts the same tests, each with where it is recorded.
    return {"milestone": j["milestone"], "source": j["source"], "not_yet_due": due_view.deferred(j),
            "reachable": j.get("reachable", True),
            "due_failed": list(j.get("due_failed") or []),
            "sources": {t: [due_view.SOURCE_OF.get(x, x) for x in xs]
                        for t, xs in (j.get("sources") or {}).items()}}


# Builds the run as lanes: what every agent is doing now, from the files. Builders work
# in parallel and blind, each candidate fans out to a reviewer pair working blind, and
# the pairs converge on a coordinator and the gate. One agent per role_started, ended
# by its role_ended; spans add tool calls, model, cost, error, answer and prompt. Its
# only effect beyond reading is publication_of's brief probe of the publish lock. A
# finished run reads as its outcome; this is not a replay.
# Inputs: destination as eligibility's.
# Returns: the live view dict (live_view adds to it; GET /api/run/<id>/live serves it).
# Errors: UnreadableRun as build_view.
def _live_view(run_dir: Path, *, destination: object = UNKNOWN_DESTINATION) -> dict:
    view = build_view(run_dir)
    spans = read_jsonl(run_dir / "spans.jsonl")
    live = view.running
    # Paths are shown relative to the tree the agents work in, not the machine.
    roots = [str(view.working_copy.get("path") or "")]

    # One agent per `role_started`, ended by its `role_ended`. The log says
    # when a role began and how it ended; the spans say what it did in
    # between. The spans alone are not used to find agents: "running"
    # because a role has tool spans and no model span yet, or "cut" because
    # it has those on a finished run, would be inferences from absence.
    audit = read_audit(run_dir)
    agents: dict[tuple, dict] = {}
    open_by_identity: dict[tuple, tuple] = {}
    # The invocations of one identity not ended yet: a loop's fan-out starts several helper
    # calls of one identity at once, and each end closes the latest still open (a start that
    # never ended before the same role started again stays the one cut short).
    still_open: dict[tuple, list[tuple]] = {}
    retry: dict[tuple, int] = {}
    for e in audit:
        if isinstance(e, events.RoleStarted):
            ident = _identity(e)
            n = retry.get(ident, 0)
            retry[ident] = n + 1
            key = (*ident, n)
            # Spans carry no step: they join the latest call of the record's identity.
            open_by_identity[ident[:4]] = key
            still_open.setdefault(ident, []).append(key)
            agents[key] = {
                "id": key, "role": e.role.value, "stage": e.stage,
                # An agent step's slot, or a loop fan-out's helper agent (RoleStarted.agent).
                "agent": e.agent or "",
                "builder_id": e.builder_id or "", "candidate_id": e.candidate_id or "",
                "round": int(e.round or 0), "model": "", "family": "",
                "status": LaneStatus.RUNNING, "tools": [], "calls": 0, "cost_usd": 0.0,
                "first_ts": e.ts.isoformat(), "last_ts": e.ts.isoformat(),
                "error": "", "detail": "", "ended": False,
                "output": None, "prompt": "", "quiet_s": 0.0, "quiet_since": ""}
        elif isinstance(e, events.RoleEnded):
            waiting = still_open.get(_identity(e)) or []
            if not waiting:
                continue          # an end with no start: not this log's problem to guess at
            key = waiting.pop()
            a = agents[key]
            a["ended"] = True
            a["last_ts"] = e.ts.isoformat()
            a["status"] = _ROLE_OUTCOME.get(e.outcome, LaneStatus.ERRORED)
            a["stop_reason"] = e.detail
            if e.outcome == "replayed":
                a["detail"] = ("replayed from the previous run's conversation; "
                               "no model call was made, which is why it cost nothing")
    # Spans decorate: tool calls, model, cost, error. Joined on the identity
    # both carry; a span attaches to the latest invocation of its identity.
    latest = {ident: key for ident, key in open_by_identity.items()}
    for sp in spans:
        key = latest.get(_span_identity(sp))
        if key is None:
            continue
        a = agents[key]
        ts = sp.get("ts") or sp.get("timestamp")
        if ts:
            a["last_ts"] = max(a["last_ts"], ts)
        if sp.get("tool_name"):
            a["tools"].append({"ts": ts, "tool": sp["tool_name"],
                               "summary": _tool_summary(sp, roots),
                               "who": a["builder_id"] or a["role"],
                               "round": a["round"], "span_id": sp.get("span_id") or "",
                               "ms": int(sp.get("latency_ms") or 0)})
        elif sp.get("model"):
            a["model"] = sp["model"]; a["family"] = sp.get("provider") or ""
            a["cost_usd"] = round(float(sp.get("cost_usd") or 0.0), 4)
            a["tokens"] = int(sp.get("tokens_in") or 0) + int(sp.get("tokens_out") or 0)
            a["conversation_id"] = sp.get("conversation_id") or ""
            a["span_id"] = sp.get("span_id") or ""
            a["error"] = str(sp.get("error") or "")[:160]
            a["output"] = role_output(a["role"], sp.get("response"))
            # What it was asked. For a reviewer this is the packet, which
            # makes "what was withheld" checkable rather than merely stated.
            a["prompt"] = str(sp.get("prompt") or "")[:_PROMPT_CHARS]
    from harness.ui import story

    causes = _chain_causes(audit)
    for a in agents.values():
        if a["status"] == LaneStatus.ERRORED and not a.get("stop_reason"):
            # A `role_ended` without a reason: the agent's own conversation
            # records why it stopped.
            a["stop_reason"] = _conversation_stop(run_dir, a.get("conversation_id", ""))
        # An exception as Python prints it is not what a person reads on the
        # page: a short sentence from the failure the chain recorded for this
        # call (or, with none, from the exception's own words). The text
        # itself stays in the span, and in Troubleshooting's events.
        for field_ in ("error", "stop_reason"):
            if story.is_raw_failure(a.get(field_) or ""):
                plain = story.plain_failure(a[field_], cause=causes.get((a["builder_id"], a["model"])),
                                            model=a["model"])
                a[field_] = plain["text"]
                a["failure"] = {k: plain[k] for k in ("kind", "words", "connection")}
        if a.get("stop_reason") and (not a["error"] or a["error"].startswith("MaxBudgetReached")):
            a["error"] = _plain_stop(a["stop_reason"])
        elif a["status"] == LaneStatus.PAUSED and a.get("stop_reason"):
            # A pause's whole sentence (its role_ended detail), not the span's cut one.
            a["error"] = a["stop_reason"]
        a["calls"] = sum(1 for t in a["tools"] if t["tool"] != "message")
        if not a["ended"] and live:
            # Silence from a working role is the model thinking, and how long
            # it has been is the only thing anyone can act on: without it, a
            # lane that sits at three tool calls for four minutes says
            # nothing about whether it is alive.
            since = max((t["ts"] for t in a["tools"] if t["ts"]), default=None) \
                or a["first_ts"]
            a["quiet_s"] = round(_elapsed(since, None, True), 1)
            # The time itself, so the page's clock keeps going between reads.
            a["quiet_since"] = since
        if not a["ended"] and not live:
            # Started, never ended, and the run is over: the run died with
            # this role in flight. A fact from two records, not a guess.
            a["status"] = LaneStatus.CUT
        a["elapsed_s"] = round(_elapsed(a["first_ts"], a["last_ts"],
                                        not a["ended"] and live), 1)
        # Every tool call it made, counted before only the recent ones are kept.
        a["tool_uses_all"] = sum(1 for t in a["tools"] if t["tool"] not in story.PROTOCOL_TOOLS)
        a["tools"] = a["tools"][-12:]       # the recent tail; the trace has all

    spend_by_role: dict[str, float] = {}
    for a in agents.values():
        spend_by_role[a["role"]] = round(spend_by_role.get(a["role"], 0.0) + a["cost_usd"], 4)
    open_checks = _open_checks(audit) if live else []

    # Cost lands when a role's span closes, so a role still working contributes
    # nothing, and for a planner reading a large tree that is ten minutes of
    # "$0.00", which reads as free rather than as not yet counted. The proxy
    # writes a line per model call as it makes it, so the page can say how much
    # work is outstanding even where it cannot yet say what it cost. Counted
    # for the run, not attributed to a lane: a proxy row carries the role and
    # the builder, and two reviewers of the same role run concurrently, so
    # per-lane attribution would be a number that is wrong rather than absent.
    proxy = read_jsonl(run_dir / "proxy.jsonl")
    model_calls = sum(1 for r in proxy if int(r.get("status") or 0) < 400)
    cost_is_partial = live and any(a["status"] == LaneStatus.RUNNING for a in agents.values())

    # Returns the agents of role whose fields equal match, oldest first.
    def agents_for(role: str, **match) -> list[dict]:
        out = [a for a in agents.values() if a["role"] == role
               and all(a.get(k) == v for k, v in match.items())]
        return sorted(out, key=lambda a: a["first_ts"] or "")

    # Returns a lane dict for agent a (or a pending lane with the same keys when a is None).
    def lane(a: dict | None, label: str, role: str) -> dict:
        if a is None:
            # Same keys as a lane built from a span. A payload whose shape
            # depends on which branch produced it makes every consumer guess.
            return {"label": label, "role": role, "status": LaneStatus.PENDING, "elapsed_s": 0,
                    "tools": [], "calls": 0, "cost_usd": 0.0, "model": "", "family": "",
                    "error": "", "builder_id": "", "candidate_id": "", "detail": "",
                    "output": None, "prompt": "", "quiet_s": 0.0, "quiet_since": "",
                    "first_ts": "", "round": 0}
        return {"label": label, **{k: a[k] for k in (
            "role", "status", "elapsed_s", "tools", "calls", "cost_usd", "model",
            "family", "error", "builder_id", "candidate_id", "detail",
            "output", "prompt", "quiet_s", "quiet_since", "first_ts", "round")}}

    # Specialist results, each for the revision it names (harness.specialists):
    # the harness's checks first, the agent's account beside them, labelled.
    from harness.ui.check_words import browser_count as _browser_count
    from harness.ui.check_words import withdrawn_note as _withdrawn_note
    from harness.ui.correction_view import split as _corrected_evidence
    from harness.ui.evidence_text import plain as _plain_evidence
    from harness.ui.specialist_scope import of as _specialist_scope

    specialist_view = [{
        "round": e.round, "candidate_id": e.candidate_id, "stage": e.stage, "role": e.role,
        "label": e.label or ROLE_NAME.get(e.role, e.role), "profile": e.profile,
        "revision": e.revision, "outcome": e.outcome, "authority": e.authority,
        "blocking": e.blocking, "reproduced": e.reproduced, "summary": e.summary,
        "assertions": e.assertions, "findings": e.findings, "dropped": e.dropped,
        "screenshots": e.screenshots, "console_errors": e.console_errors,
        "page_errors": e.page_errors, "blocked": e.blocked, "artifacts": e.artifacts,
        "inspected": e.inspected, "classification": e.classification,
        # As it stands after its selector corrections; the failures they
        # replaced in the correction history (harness.ui.correction_view).
        # The found text as the page found it (harness.ui.evidence_text).
        **dict(zip(("evidence", "correction_history"),
                   map(_plain_evidence, _corrected_evidence(e.evidence, e.corrections,
                                                            e.assertions)), strict=True)),
        "corrections": e.corrections,
        "uncertainty": e.uncertainty,
        # What it checked or was shown (harness.ui.specialist_scope).
        "scope": _specialist_scope(e.role, e.assertions, e.answer, e.screenshots),
        # Its state and word, the same in Activity, Review and the graph
        # (harness.ui.execution.specialist_state).
        **dict(zip(("state", "word"), _specialist_state(e.outcome, e.blocking, e.authority),
                   strict=True)),
        # Its count as Review says it: withdrawn assertions are not counted
        # and are said as withdrawn, never as corrected (harness.ui.check_words).
        "count": _browser_count(e.outcome, _specialist_state(e.outcome, e.blocking,
                                                             e.authority)[1],
                                e.assertions, e.corrections),
        "withdrawn": {str(a.get("id")): _withdrawn_note(a) for a in e.assertions or []
                      if isinstance(a, dict) and a.get("withdrawn")},
        # Its failed assertions replayed on the original code: information
        # for the builder, never its result (harness.specialists.baseline).
        "baseline": dict(getattr(e, "baseline", None) or {}),
        "ts": e.ts.isoformat()} for e in audit if isinstance(e, events.SpecialistChecked)]
    written = next((e for e in audit if isinstance(e, events.AcceptanceTests)), None)
    acceptance_view = None
    if written is not None:
        acceptance_view = {
            "rejected": written.rejected, "files": written.files, "tests": written.tests,
            "untestable": written.untestable, "base_results": written.base_results,
            # The test-first contract (harness.decide.test_first); empty when none.
            "contract": written.contract, "decisions": written.decisions,
            "coverage": written.coverage, "problems": written.problems, "revised": written.revised,
            "runs": [{"round": e.round, "candidate_id": e.candidate_id, "revision": e.revision,
                      "results": e.results,
                      # Why each failing test failed, how the runner ended and its
                      # output's file (absent in older records).
                      "failures": e.failures, "runner": e.runner, "log": e.log,
                      # Failing tests read as suspected test defects: not this
                      # candidate's failure (harness.specialists.test_defects).
                      "suspected": e.suspected,
                      # A milestone loop's tests a later milestone builds: not yet
                      # due at this verification (harness.ui.due_view); None elsewhere.
                      "due": _due_of_run(run_dir, e)}
                     for e in audit if isinstance(e, events.AcceptanceTestsRun)],
            # The test engineer's correction of suspected test defects, when it had one.
            "repaired": [{"round": e.round, "fixed": e.fixed, "commit": e.commit, "files": e.files,
                          "rejected": e.rejected, "problems": e.problems,
                          "base_results": e.base_results}
                         for e in audit if isinstance(e, events.AcceptanceTestsRepaired)]}
    stages: list[dict] = []
    sources = _of(audit, events.TicketSource)
    origin = sources[0].origin if sources else ""
    # --- sequential head
    for role, label, skip_key, done_when in (
            ("spec", ROLE_NAME["spec"], None, view.spec is not None),
            ("planner", ROLE_NAME["planner"], "plan", bool(view.ticket) and origin == "planner"),
            ("rnd_compare", ROLE_NAME["rnd_compare"], "compare", bool(view.approaches))):
        if role == "spec" and view.spec is None:
            continue
        found = agents_for(role)
        ln = lane(found[-1] if found else None, label, role)
        if role == "planner" and origin in ("spec", "file") and not found:
            # Nothing was skipped: the ticket arrived another way.
            ln["status"] = LaneStatus.SKIPPED
            ln["detail"] = ("not used: the ticket came from your conversation"
                            if origin == "spec" else "not used: the ticket was given as a file")
        elif skip_key and skip_key in view.skipped:
            ln["status"] = LaneStatus.SKIPPED; ln["detail"] = view.skipped[skip_key]
        elif done_when and ln["status"] == LaneStatus.PENDING:
            ln["status"] = LaneStatus.DONE
        elif not live and ln["status"] == LaneStatus.PENDING:
            # The run is over and this stage has no result. "waiting" would
            # say it is still coming; it is not. A run that was interrupted or
            # that died in the planner shows every later stage this way, so a
            # stage never reached does not look broken.
            ln["status"] = LaneStatus.NOT_REACHED
            ln["detail"] = f"the run ended ({view.decision.status}) before this stage"
        if role == "rnd_compare" and view.approaches and not ln["detail"]:
            ln["detail"] = approaches_phrase(view)
        stages.append({"id": role, "kind": "single", "lanes": [ln]})
    stages.append({"id": "ticket_gate", "kind": "deterministic",
                   "status": ("failed" if view.decision.status == "ticket_invalid"
                              else "done" if view.ticket else "pending"),
                   "detail": "deterministic; no model call"})

    # --- rounds: fan out, fan in
    for rnd in view.rounds:
        r = rnd.number
        builders = []
        for a in agents_for("builder", round=r):
            c = next((cd for cd in rnd.candidates if cd.builder_id == a["builder_id"]), None)
            ln = lane(a, a["builder_id"] or "builder", "builder")
            if c is not None:
                ln["candidate_id"] = c.candidate_id
                ln["landed"] = {
                    "files": c.files, "lines_changed": c.lines_changed,
                    "tests_passed": c.tests_passed, "efficacy": c.efficacy_outcome,
                    "efficacy_detail": c.efficacy_detail,
                    "no_change_needed": c.no_change_needed, "branch": c.branch}
                if ln["status"] == LaneStatus.RUNNING:
                    ln["status"] = LaneStatus.DONE     # the audit has its result
            elif live and ln["status"] == LaneStatus.DONE:
                # `role_ended(ok)` and no `build` yet: the agent has finished
                # and the harness is diffing its worktree, running the suite
                # and reverting for the efficacy check. Two recorded facts,
                # and the state between them; on this repository that is
                # minutes, and "done" beside no diff says the opposite.
                ln["status"] = LaneStatus.ASSESSING
                running = [c for c in open_checks if c["builder_id"] == a["builder_id"]
                           and c["round"] == r]
                ln["check"] = running[-1] if running else None
                ln["detail"] = (CHECK_WORDS[running[-1]["check"]] if running else
                                "the diff is being tested and the efficacy check run against it")
            builders.append(ln)
        for c in rnd.candidates:              # a candidate whose role has no start in this log
            if not any(b.get("candidate_id") == c.candidate_id for b in builders):
                ln = lane(None, c.builder_id or c.candidate_id, "builder")
                ln.update(status=LaneStatus.DONE, builder_id=c.builder_id,
                          candidate_id=c.candidate_id, model=c.model,
                          family=c.family, landed={
                              "files": c.files, "lines_changed": c.lines_changed,
                              "tests_passed": c.tests_passed, "efficacy": c.efficacy_outcome,
                              "efficacy_detail": c.efficacy_detail,
                              "no_change_needed": c.no_change_needed, "branch": c.branch})
                builders.append(ln)

        candidates = []
        for c in rnd.candidates:
            sealed = bool(c.reviewers)
            pair = []
            for role in ("security_reviewer", "architecture_reviewer"):
                a = next((x for x in agents_for(role, round=r, candidate_id=c.candidate_id)), None)
                ln = lane(a, ROLE_NAME.get(role, role), role)
                v = next((rv for rv in c.reviewers if rv.role == role), None)
                if v is not None:
                    ln.update(status=LaneStatus.BLOCKED if v.verdict == "block" else "done",
                              verdict=v.verdict, evidence_outcome=v.evidence_outcome,
                              model=v.model or ln["model"],
                              family=v.family or ln["family"], rerun_detail=v.rerun_detail,
                              evidence_claim=v.evidence_claim[:200] if v.evidence_claim else "",
                              reasoning=v.reasoning)
                elif ln["status"] == LaneStatus.DONE:
                    ln["status"] = LaneStatus.RETURNED   # finished; verdict sealed with its pair
                elif c.no_change_needed:
                    ln["status"] = LaneStatus.SKIPPED; ln["detail"] = "no change to review"
                pair.append(ln)
            candidates.append({"candidate_id": c.candidate_id, "sealed": sealed,
                               "approved": c.approved, "policy": c.policy,
                               "block_outcomes": c.block_outcomes,
                               "blocking": c.blocking, "reviewers": pair,
                               "specialists": [x for x in specialist_view
                                               if x["round"] == r
                                               and x["candidate_id"] == c.candidate_id]})

        synth_a = next(iter(agents_for("synthesizer", round=r)), None)
        synth = lane(synth_a, ROLE_NAME["synthesizer"], "synthesizer")
        if rnd.synthesis_action:
            synth.update(status=LaneStatus.DONE, action=rnd.synthesis_action,
                         rationale=rnd.synthesis_rationale)
        elif not live and synth["status"] == LaneStatus.PENDING:
            synth.update(status=LaneStatus.NOT_REACHED,
                         detail="the run ended before a decision was needed")
        gate = _gate_state(rnd, live)
        stages.append({"id": f"round{r}", "kind": "round", "number": r,
                       "builders": builders, "candidates": candidates,
                       "synthesis": synth, "gate": gate})

    # In-flight builders before any build event names a candidate.
    if live and view.in_flight and (not view.rounds or all(
            len(rd.candidates) == 0 for rd in view.rounds)):
        r = max((rd.number for rd in view.rounds), default=1)
        stage = next((s for s in stages if s["id"] == f"round{r}"), None)
        if stage is None:
            stage = {"id": f"round{r}", "kind": "round", "number": r, "builders": [],
                     "candidates": [], "synthesis": lane(None, "synthesizer", "synthesizer"),
                     "gate": {"status": "pending", "checks": [], "detail": ""}}
            stages.append(stage)
        for a in agents_for("builder", round=r):
            if not any(b.get("builder_id") == a["builder_id"] for b in stage["builders"]):
                stage["builders"].append(lane(a, a["builder_id"] or "builder", "builder"))

    publication = publication_of(run_dir)
    from harness.ui import story
    execution_model = _execution(run_dir, view, audit, live)
    told = story.build(view, audit, agents, live, view.decision.status, publication, view.state,
                       execution=execution_model, run_dir=run_dir)
    checkpoint_view = _checkpoint_view(run_dir, audit)
    report = next((e for e in audit if isinstance(e, events.InvestigationReport)), None)
    report_text = ""
    if report is not None:
        try:
            report_text = read_text_safely(run_dir / report.path)[:200_000]
        except (OSError, ValueError):
            report_text = ""
    integrity = integrity_of(run_dir)
    code = code_checks(run_dir)
    elig = (None if is_record_only(run_dir)
            else eligibility(view.decision.status, integrity=integrity, destination=destination,
                             code=code))
    if elig is not None and elig["state"] != "eligible":
        # The summary's first clause is where the run stands, as the header says it.
        told["summary"]["head"] = elig["label"].rstrip(".")
    outcome = {"status": view.decision.status, "meaning": view.decision.meaning,
               "reason": view.decision.reason, "detail": view.decision.detail,
               "findings": view.decision.findings,
               "working_copy": view.working_copy, "efficacy_exempt": view.efficacy_exempt,
               # Why, in words (harness.ui.story.EXEMPTION), never the reason's key.
               "efficacy_exempt_words": [story.exemption_words(r)["why"] for r in
                                         view.efficacy_exempt.split(", ") if r]}
    from harness.ui import pause_words, token_pause

    return {
        # A pause before sending, said as what it needs: more model requests,
        # or work outside the approved resume plan (harness.ui.pause_words).
        # And a pause at a token limit, said as that (harness.ui.token_pause).
        "phase": resumed_later(run_dir, earlier_build(run_dir, token_pause.phase(
            run_dir, view.decision.status, pause_words.scope_phase(
                gate_ending(view.decision.status, audit, fault_resume(
                    run_dir, view.decision.status, phase_of(
                        view.decision.status, running=live, publication=publication,
                        liveness=view.liveness, record_only=is_record_only(run_dir),
                        integrity=integrity, destination=destination, code=code,
                        history=bool(historical_reason(run_dir))), source=view.source)),
                view.decision.status, audit)))),
        "integrity": integrity,
        "eligibility": elig,
        "publication": publication,
        "run_id": view.run_id, "running": live, "stage": view.stage, "mode": view.mode,
        # The definition's version.
        "workflow_version": _workflow_version(run_dir),
        "state": view.state, "liveness": view.liveness, "heartbeat_age": view.heartbeat_age,
        "session_id": view.session_id, "resumed_from": view.resumed_from,
        # A revision run: the run whose candidate it revises and its revision number.
        "revision_of": _revision_of(run_dir),
        "ended": view.ended or (audit[-1].ts.isoformat() if audit and not live else ""),
        "progress": _progress(audit, view, agents, open_checks, run_dir) if live else None,
        "spend": _spend(view, agents, proxy, spans, live, run_dir, _raw_audit(run_dir)),
        "label": view.label, "objective": view.objective, "ticket": view.ticket,
        "started": view.started, "elapsed_s": round(_elapsed(
            view.started, view.ended or (audit[-1].ts.isoformat() if audit else None), live), 1),
        "cost_usd": view.cost_usd, "spend_by_role": spend_by_role,
        "model_calls": model_calls, "cost_is_partial": cost_is_partial,
        "activity": activity(audit, [t for a in agents.values() for t in a["tools"]],
                             wrong_tree=_wrong_tree(run_dir), run_dir=run_dir),
        "sees": {"reviewer": list(REVIEWER_SEES), "builder": list(BUILDER_SEES)},
        "withheld": {"reviewer": list(REVIEWER_WITHHELD), "builder": list(BUILDER_WITHHELD)},
        "stages": stages, "outcome": outcome, "alerts": [a.__dict__ for a in view.alerts],
        # Attempts to change the task's protected inputs, refused by the path
        # guard or by the read-only filesystem: one plain line each.
        "protected_attempts": _protected_attempts(run_dir, view, spans),
        # Each web search and failed search, one Activity line each (harness.ui.search_activity).
        "search_lines": _search_lines(run_dir),
        "search_summary": _search_summary(run_dir),
        "specialists": specialist_view,
        "acceptance_tests": acceptance_view,
        "checkpoint": checkpoint_view,
        "request_bound": request_bound_view(run_dir, view.decision.status),
        # Paused before sending (harness.subscription.request_limit): what for.
        "resume_scope": _scope_view(run_dir, view.decision.status),
        # The run's model requests and, apart, its Task Planner conversation's.
        "request_usage": _request_usage(run_dir),
        "continuation": _continuation_view(run_dir, view.decision.status),
        "delegation": delegation_view(_raw_audit(run_dir), run_dir),
        "delegation_checkpoint": delegation_checkpoint(run_dir),
        "billing": billing_view(run_dir, live=live),
        # A harness fault, for the header's short account (harness.ui.fault_view).
        "fault": _fault(run_dir, view.decision.status),
        # The one account of what ran, round by round (harness.ui.execution):
        # what Graph, Activity, Review and the header all say.
        "execution": execution_model,
        "report": ({"path": report.path, "revision": report.revision, "text": report_text}
                   if report is not None else loop_report(run_dir, audit)),
        **told,
    }


# Returns the revision the run makes (harness.record.revision.of_run: parent_run_id,
# revision, request_id, feedback, baseline), or None for a run that is not a revision.
def _revision_of(run_dir: Path) -> dict | None:
    from harness.record import revision

    try:
        return revision.of_run(run_dir)
    except Exception:  # noqa: BLE001 - the page without it, never a failed page
        return None


# Returns harness.ui.execution.model for the run, or None when it cannot be built (the
# page is drawn without it).
def _execution(run_dir: Path, view, audit, live: bool) -> dict | None:
    from harness.ui import execution

    try:
        return execution.model(run_dir, view=view, audit=audit, live=live)
    except Exception:  # noqa: BLE001 - the page without it, never a failed page
        return None


# Returns the run's reviews of another tree than their candidate's commit
# (harness.review.tree_binding.invalid_verdicts), or an empty set on error.
def _wrong_tree(run_dir: Path) -> set:
    try:
        from harness.review import tree_binding

        return tree_binding.invalid_verdicts(run_dir)
    except Exception:  # noqa: BLE001 - the page without it, never a failed page
        return set()


# Returns the badge words for a run's ending: STATUS_LABEL's, except a gate ending on
# which no check refused the change, said from the gate's record (check_words.ending).
def status_label(status: str, audit: Sequence = ()) -> str:
    from harness.ui import check_words

    said = check_words.ending(str(status or ""), audit) if audit else None
    return said["label"] if said else STATUS_LABEL.get(status, status)


# Returns phase with a gate ending's own words when every check it failed on could not
# complete (check_words.ending), never "a check refused the change"; an investigation
# report that is not a clean result gets "report_short". A "record" phase or any other
# ending is returned as it is.
def gate_ending(status: str, audit: Sequence, phase: dict) -> dict:
    from harness.ui import check_words

    said = check_words.ending(str(status or ""), audit)
    if said is None or phase.get("phase") == "record":
        return phase
    # An investigation's report that is not a clean result: its own head and
    # an amber tone on the page (``report_short``), never a green "Report ready".
    return {**phase, "next": said["next"], "label": said["label"],
            **({"report_short": True} if said.get("report") else {}),
            **({"unverified": True} if said.get("unverified") else {})}


# Returns gate_ending for a run read from its folder (the run list); phase unchanged for
# other statuses or when the log cannot be read.
def gate_ending_of(run_dir: Path | None, status: str, phase: dict) -> dict:
    if status not in ("escalated_gate", "report_ready", "blocked_external") or run_dir is None:
        return phase
    try:
        rows = read_jsonl(Path(run_dir) / "audit.jsonl")
    except (OSError, ValueError):
        return phase
    return gate_ending(status, rows, phase)


# The actions that continue a run (a resume, with more budget or requests).
RESUMES = frozenset({"resume", "approve_budget", "continue_limit"})
EARLIER_BUILD_NEXT = ("It continues a run made by an unsupported development version of "
                      "Haskap, so it cannot be resumed.")


# Returns phase without its resume action for a run that it, or a run it continues, an
# unsupported development version of Haskap made (harness.record.run_build.refusal_of):
# the reason is said, the resume is not offered. Any other phase as it is.
def earlier_build(run_dir: Path | None, phase: dict) -> dict:
    if run_dir is None or phase.get("action") not in RESUMES:
        return phase
    from harness.record import run_build

    try:
        why = run_build.refusal_of(Path(run_dir))
    except Exception:  # noqa: BLE001 - the phase as it was, never a failed page
        return phase
    if not why:
        return phase
    return {**{k: v for k, v in phase.items() if k != "also"}, "action": "",
            "earlier_build": True, "next": EARLIER_BUILD_NEXT}


# Returns phase without its resume action for a run a later run already resumed (a run
# whose run_start.resumed_from names it and that did not refuse to start,
# lineage.successors), pointing to the newest one ("resumed_as"); any other phase as it is.
def resumed_later(run_dir: Path | None, phase: dict) -> dict:
    if run_dir is None or phase.get("action") not in RESUMES:
        return phase
    from harness.record import lineage

    try:
        later = lineage.successors(Path(run_dir))
        found = [d for d in (lineage.find(x, Path(run_dir).parent) for x in later) if d is not None]
    except OSError:
        return phase
    if not found:
        return phase
    newest = max(found, key=lambda d: str(lineage.start_of(d).get("ts") or ""))
    return {**{k: v for k, v in phase.items() if k != "also"}, "action": "",
            "resumed_as": newest.name,
            "next": "Resumed as a later run: its work continues there."}


# Offers the ordinary Resume (with the troubleshooting report kept as "also") for a run
# Haskap itself stopped when "harness resume" would take it: a live-source run, no
# record restriction or historical reason, and fault_view says it is resumable. Only the
# offer; the resume is sent when a person presses it.
def fault_resume(run_dir: Path, status, phase: dict, *, source: str = "live") -> dict:
    if str(status or "") != "run_failed" or phase.get("action") != "report":
        return phase
    from harness.ui import fault_view

    try:
        fault = fault_view.fault_of(run_dir, "run_failed")
        held = record_restriction(run_dir) is not None or bool(historical_reason(run_dir))
    except Exception:  # noqa: BLE001 - the phase as it was, never a failed page
        return phase
    if fault is None or not fault.get("resumable") or held or source not in ("", "live"):
        return phase
    return {**phase, "action": "resume", "also": "report"}


# Returns fault_view.fault_of for the run, or None when it fails.
def _fault(run_dir: Path, status) -> dict | None:
    from harness.ui import fault_view

    try:
        return fault_view.fault_of(run_dir, str(status or ""))
    except Exception:  # noqa: BLE001 - a panel, never a reason the page fails
        return None


# Returns what the run's helpers left when it last stopped, paused or ended
# (harness.delegation.durable.checkpoint: failed helpers listed under "failed"); None
# without a tree or on error.
def delegation_checkpoint(run_dir: Path) -> dict | None:
    from harness.delegation import durable

    try:
        return durable.checkpoint(run_dir)
    except Exception:  # noqa: BLE001 - a panel, never a reason the page fails
        return None


# Lists the run's helpers from its records: who asked, the assignment, what each ran
# as, how it ended and whether its work was taken, with what the durable tree adds while
# a helper is under way (state, billing, scope).
def delegation_view(raw: list[dict], run_dir: Path | None = None) -> list[dict]:
    nodes: dict[str, dict] = {}
    for e in raw:
        ev, nid = e.get("event"), str(e.get("node_id") or "")
        if ev == "delegation_requested":
            nodes[nid] = {"id": nid, "parent": e.get("parent"), "parent_role": e.get("parent_role"),
                          "depth": e.get("depth"), "task": e.get("task", ""),
                          "depends_on": e.get("depends_on") or [], "status": "requested",
                          "requested": e.get("ts")}
        elif nid in nodes and ev == "delegation_admitted":
            nodes[nid].update(status="running", permissions=e.get("permissions"),
                              model=e.get("model"), route=e.get("route"))
        elif nid in nodes and ev == "delegation_refused":
            nodes[nid].update(status="refused", reason=e.get("reason"))
        elif nid in nodes and ev == "delegation_finished":
            nodes[nid].update(status=e.get("outcome"), summary=e.get("summary", ""),
                              error=e.get("error", ""), changed_files=e.get("changed_files") or [],
                              ended=e.get("ts"))
        elif nid in nodes and ev == "delegation_routed":
            nodes[nid].update(route=e.get("route"), model=e.get("model"), family=e.get("family"))
            # Every model it was put on, in order: a move is a switch the page shows.
            nodes[nid].setdefault("routes", []).append(
                {"model": e.get("model"), "route": e.get("route"), "reason": e.get("reason", ""),
                 "ts": e.get("ts")})
        elif nid in nodes and ev == "delegation_integrated":
            nodes[nid].update(integrated=True, conflicts=e.get("conflicts") or [])
        elif ev == "steering_applied":
            for n in nodes.values():
                if n["id"] == nid:
                    n.setdefault("steering", []).append(
                        {"action": e.get("action"), "text": e.get("text"), "outcome": e.get("outcome")})
        elif ev == "blueprint_condition" and "." in str(e.get("builder_id") or ""):
            # A lead under a lead: its own delegation requirement, as Haskap
            # checked it (the latest check), on its row under the lead above.
            own = nodes.get(str(e["builder_id"]).rsplit(".", 1)[1])
            if own is not None:
                own["requirement"] = {"met": bool(e.get("met")), "required": e.get("required") or 1,
                                      "contributions": len(e.get("helpers") or []),
                                      "corrected": bool(e.get("corrected")),
                                      "round": e.get("round") or 0, "detail": e.get("detail") or ""}
    if run_dir is not None:
        from harness.delegation import durable

        try:
            tree = durable.read(run_dir) or {}
        except Exception:  # noqa: BLE001 - the events are the record; this only adds to them
            tree = {}
        for d in tree.get("nodes") or []:
            n = nodes.get(str(d.get("id")))
            if n is None:
                continue
            for k in ("billing", "account", "scope", "expected_output", "out_of_scope", "incomplete",
                      "branch", "round", "agent", "profile", "chain", "entries", "families",
                      "parent_node", "start", "serves", "route", "model"):
                if d.get(k) not in (None, "", []):
                    n[k] = d[k]
            # The tree's state is the latest; an event-derived "running" may be stale.
            if d.get("status") in ("queued", "interrupted", "resumable", "dormant") or n.get("status") == "running":
                n["status"] = d.get("status") or n.get("status")
    _name_helpers(nodes, raw, run_dir)
    return list(nodes.values())


# Gives each helper its name as a person reads it ("name" under its lead, "path" on its
# own) and its assignment, refusal, error and report with agent ids, model references
# and connection ids replaced by names (the *_plain fields), through the run report's
# naming (troubleshooting.AgentIds); the ids stay beside them.
# Side effects: Changes nodes in place (nothing when the names cannot be built).
def _name_helpers(nodes: dict[str, dict], raw: list[dict], run_dir: Path | None) -> None:
    if not nodes:
        return
    from harness.record import jsonl
    from harness.ui import troubleshooting as ts

    try:
        ids = ts.AgentIds(ts.Audit(jsonl.Tolerant(raw, [], [])),
                          reader_workflow(run_dir) if run_dir is not None else None)
    except Exception:  # noqa: BLE001 - names, never a reason the page fails
        return
    for nid, n in nodes.items():
        n["name"], n["path"] = ids.label(nid), ids.path(nid)
        n["task_plain"] = ids.assignment(n.get("task"), nid)
        for k in ("reason", "error", "summary"):
            if n.get(k):
                n[k + "_plain"] = ids.text(n[k], cap=4000)


# Returns continuation.view for a run paused at a plan limit (why, what is saved, when it
# may go on); None for any other status or on error.
def _continuation_view(run_dir: Path, status: str) -> dict | None:
    if status != "paused_limit":
        return None
    from harness.subscription import continuation

    try:
        return continuation.view(run_dir)
    except Exception:  # noqa: BLE001 - a panel, never a reason the page fails
        return None


# The usage provider (the plan) each plan runtime serves, as plan calls name
# the runtime: Claude Code serves the Claude subscription (``anthropic``) and
# the GLM Coding Plan; the Kimi Code CLI serves Kimi Code.
_PLAN_OF_RUNTIME = {"openai": "openai", "claude-code": "anthropic", "glm-coding": "glm-coding",
                    "kimi-code-signin": "kimi-code", "kimi-code": "kimi-code"}


# Returns a team run's paid API use as its definition fixed it: "paid_api" (any chain
# holds a paid API route, or paid Kimi Platform search is the selected search connection)
# and "api_limit_usd", the one API spending
# limit execution enforces (chain.approved_allowance; None when none was set or the run
# is subscription-only); {} on error.
def _api_limit(params: dict) -> dict:
    from harness.agents import chain
    from harness.research import routes

    try:
        chains = chain.chains_of(params)
        paid = chain.has_api(chains) or routes.selection(params).connection == routes.KIMI_PLATFORM
        limit = chain.approved_allowance(params, chains)
    except Exception:  # noqa: BLE001 - a line in the header, never a reason the page fails
        return {}
    return {"paid_api": bool(paid), "api_limit_usd": (round(limit, 2) or None) if paid else None}


# Returns the words of a pause at a limit: the limited entries of the chain that ran out
# (`entries`, its chain_exhausted record), said by their connections when every one is on an
# API key ("Paused at a rate limit of OpenAI API"), else "Paused at a subscription limit".
def _limit_words(entries) -> str:
    from harness.agents import chain
    from harness.ui import troubleshooting as ts

    hit = [e for e in entries or [] if isinstance(e, dict) and e.get("outcome") == "failed"
           and isinstance(e.get("cause"), dict) and e["cause"].get("class") == "limit"]
    if not hit or any(chain.kind_of(str(e.get("route") or "")) != "api" for e in hit):
        return "Paused at a subscription limit"
    names = " and ".join(dict.fromkeys(ts.connection_of(str(e.get("route") or "")) for e in hit))
    rate = all(e.get("problem") == "rate" for e in hit)
    return f"Paused at a {'rate' if rate else 'usage'} limit of {names}"


# Describes where a run's work was billed: each agent's chain (chain_mode), where it is
# billed now, every billing transition and why, the plan's usage beside the API spend,
# the chain moves, the connections in use now (live) and used (harness.ui.connections),
# and what happens when a chain is used up (the run's on_chain_exhausted, the one
# setting the broker enforces).
# Returns: that dict, or None for a run whose definition holds no agents' chains.
def billing_view(run_dir: Path, *, live: bool = False) -> dict | None:
    from harness.subscription import policy
    from harness.ui import connections as conn_mod

    wf = reader_workflow(run_dir)
    params = (wf or {}).get("parameters") if isinstance((wf or {}).get("parameters"), dict) else {}
    if not (isinstance(params.get("agents"), dict) and params.get("agents")):
        return None
    raw = _raw_audit(run_dir)
    calls = [e for e in raw if e.get("event") == "plan_call"]
    moves = [e for e in raw if e.get("event") == "billing_transition"]
    state = moves[-1]["billed_to"] if moves else "plan"
    # Plan calls name the runtime that served them, which names the plan.
    provider = next((_PLAN_OF_RUNTIME[str(c.get("provider"))] for c in calls
                     if str(c.get("provider")) in _PLAN_OF_RUNTIME), "")
    plan = policy.PLAN_PROVIDERS.get(provider or "openai") or (
        route_words(provider) if provider else "the subscription")
    # What the broker does when an agent's chain is used up, said as it is enforced.
    cont = "wait" if params.get("on_chain_exhausted") == "save_and_resume" else "ask"
    try:
        conns = conn_mod.connections(raw, params, live=live)
    except Exception:  # noqa: BLE001 - a line in the header, never a reason the page fails
        conns = {"now": [], "used": []}
    last_reason = moves[-1].get("reason") if moves else None
    # A dropped connection or a failing service is no limit: a stream that
    # disconnected before completion must not be called a subscription limit.
    # A connection turned off in Model providers is said as that, not as credentials.
    from harness.subscription.continuation import turned_off_of, turned_off_words

    ran_out = next((e.get("entries") for e in reversed(raw)
                    if e.get("event") == "chain_exhausted"), None)
    off = turned_off_of(ran_out) if last_reason == "credentials_refused" else []
    paused_words = ("Paused: " + turned_off_words(off) if off
                    else "Paused: a connection needs its credentials"
                    if last_reason == "credentials_refused"
                    else "Paused: the connection to the provider dropped"
                    if last_reason == "connection_ambiguous"
                    else "Paused: the provider's service was failing"
                    if last_reason == "provider_outage"
                    else _limit_words(ran_out))
    # The connections the records say are in use.
    on_now = conns["now"] if live else []
    now = ("Using " + ", ".join(g["route_name"] for g in on_now) if on_now
           else paused_words if state == "paused" else "")
    return {"policy": policy.CHAINS, "chain_mode": True,
            "on_chain_exhausted": params.get("on_chain_exhausted"),
            **_api_limit(params),
            "provider": provider, "plan": plan,
            "on_limit": "resume_automatically" if cont == "wait" else "ask_me",
            "continuation": cont,
            "continuation_label": ("Save the work and resume when the provider says the limit "
                                   "resets" if cont == "wait" else "Pause and ask you"),
            "connections": conns,
            "now": now,
            "state": state,
            "transitions": [{"at": e.get("ts"), "from": e.get("billed_from"), "to": e.get("billed_to"),
                             "reason": e.get("reason"), "role": e.get("role"),
                             "model": e.get("model"), "allowance_usd": e.get("allowance_usd"),
                             "detail": e.get("detail")} for e in moves],
            # Each runtime the run's plan calls went through, by the words
            # a person reads a route in: the GLM Coding Plan's quota is never
            # shown as the same thing as the GLM API's balance.
            "plan_routes": _plan_routes(calls),
            # Each API connection the run's paid calls went through: its calls, requests,
            # tokens and calculated cost (call_charged), so every request the run's count
            # holds is on a connection's line.
            "api_routes": _api_routes(raw),
            # Each move along an agent's chain: who, from which connection to which, and why.
            "chain": _chain_moves(raw, wf),
            "plan_usage": {"calls": len(calls),
                           "requests": sum(int(e.get("requests") or 0) for e in calls),
                           "input_tokens": sum(int(e.get("input_tokens") or 0) for e in calls),
                           "output_tokens": sum(int(e.get("output_tokens") or 0) for e in calls)}}


# How a route reads wherever a run's record names it: what pays for it, said
# in the same words on the Model providers card, the team page and here.
ROUTE_WORDS = {"glm-coding": "GLM Coding Plan · subscription quota",
               "glm": "GLM API · pay-as-you-go balance"}


# Returns a route's name and, for GLM, what pays for it; a runtime or plan the policy
# names reads as its name, an unknown id as the id.
def route_words(provider: str) -> str:
    if provider in ROUTE_WORDS:
        return ROUTE_WORDS[provider]
    from harness.subscription import policy

    return policy.RUNTIME_NAMES.get(provider) or policy.PLAN_PROVIDERS.get(provider) or provider


# Returns continuation.transitions_view's rows, each with "what_plain" (the cause of its
# chain_transition in plain words, plain.refusal); [] when the view cannot be built.
def _chain_moves(raw: list[dict], wf: dict | None) -> list[dict]:
    from harness.subscription import continuation
    from harness.ui import plain

    try:
        rows = continuation.transitions_view(raw, (wf or {}).get("parameters"))
    except Exception:  # noqa: BLE001 - a panel, never a reason the page fails
        return []
    # A refusal of the model on this account, said plainly; its text stays in the record.
    evs = [e for e in raw if e.get("event") == "chain_transition"]
    for row, e in zip(rows, evs, strict=False):
        cause = e.get("cause") if isinstance(e.get("cause"), dict) else {}
        row["what_plain"] = plain.refusal(str(cause.get("detail") or ""), route=str(e.get("from_route") or ""),
                                          model=str(e.get("from_model") or ""))
    return rows


# Returns plan calls totalled per runtime: calls, requests and tokens, with the route's name.
def _plan_routes(calls: list[dict]) -> list[dict]:
    out: dict[str, dict] = {}
    for e in calls:
        pid = str(e.get("provider") or "")
        row = out.setdefault(pid, {"provider": pid, "name": route_words(pid), "calls": 0,
                                   "requests": 0, "input_tokens": 0, "output_tokens": 0})
        row["calls"] += 1
        row["requests"] += int(e.get("requests") or 0)
        row["input_tokens"] += int(e.get("input_tokens") or 0)
        row["output_tokens"] += int(e.get("output_tokens") or 0)
    return list(out.values())


# Returns the run's API calls totalled per connection: calls, requests, tokens, their confirmed
#   calculated cost (usd) and the part held at a worst case for requests whose usage was not
#   reported (held_usd, never said as money charged) (call_charged, its connection from the
#   call_dispatched of the same call_id), with the connection's name; [] for a run with none.
def _api_routes(raw: list[dict]) -> list[dict]:
    from harness.ui import connections as conn_mod

    routes = {str(e.get("call_id") or ""): str(e.get("route") or "")
              for e in raw if e.get("event") == "call_dispatched"}
    out: dict[str, dict] = {}
    for e in raw:
        if e.get("event") != "call_charged":
            continue
        rid = routes.get(str(e.get("call_id") or ""), "") or "api"
        row = out.setdefault(rid, {"route": rid, "name": conn_mod._route_name(rid)
                                   if rid != "api" else "API", "calls": 0,
                                   "requests": 0, "tokens": 0, "usd": 0.0, "held_usd": 0.0})
        row["calls"] += 1
        row["requests"] += int(e.get("requests") or 0)
        row["tokens"] += int(e.get("tokens") or 0)
        held = float(e.get("unreported_usd") or 0.0)
        row["usd"] = round(row["usd"] + max(0.0, float(e.get("calculated_usd") or 0.0) - held), 6)
        row["held_usd"] = round(row["held_usd"] + held, 6)
    return list(out.values())


# Returns the workflow definition the run saved; for a resumed run that saved none, the
# definition of the run it resumes when its digest matches the workflow_sha256 its
# run_start names (or names none). None when there is none to read.
def reader_workflow(run_dir: Path) -> dict | None:
    from harness.workflow import definition as wf

    try:
        saved = wf.load_saved(Path(run_dir))
    except Exception:  # noqa: BLE001 - a run refused before it saved one has none
        saved = None
    if saved is not None:
        return saved
    # A resumed run that stopped before saving its own copy (it refused to
    # start): the definition it was to run is the run it resumes, when that
    # one's is the definition its run_start names.
    try:
        from harness.record import lineage

        start = lineage.start_of(run_dir)
        origin = lineage.parent(run_dir)
        if origin is None:
            return None
        theirs = wf.load_saved(origin)
        want = str(start.get("workflow_sha256") or "")
        return theirs if theirs is not None and (not want or wf.sha256(theirs) == want) else None
    except Exception:  # noqa: BLE001 - none to read
        return None


# Returns the audit log as dicts, [] when it is damaged.
def _raw_audit(run_dir: Path) -> list[dict]:
    try:
        return read_jsonl(Path(run_dir) / "audit.jsonl")
    except ValueError:
        return []


# Builds a paused run's spending checkpoint panel from its records: the spend by stage,
# the envelope, the limits on an addition, and the approval state (pending, approved,
# applied by a run, or ended).
# Returns: that dict, or None without a budget checkpoint or when the latest checkpoint
#   is a plan limit, a request bound or a pause before sending (each has its own panel).
def _checkpoint_view(run_dir: Path, audit: Sequence[events.AuditEvent]) -> dict | None:
    from harness.record import checkpoints

    cps = [e for e in audit if isinstance(e, events.BudgetCheckpoint)]
    if not cps:
        return None
    e = cps[-1]
    latest = checkpoints.latest(run_dir)
    if latest is not None and (latest.get("content") or {}).get("kind") in (
            "plan_limit", "request_bound", "resume_scope"):
        # A plan limit has its own panel (continuation); a request bound is a
        # plain Resume; a pause before sending is "Approve the larger resume"
        # (harness.ui.scope_view). None is a spending approval.
        return None
    content = (latest or {}).get("content") or {}
    decided = checkpoints.state_of(run_dir, e.checkpoint_id)
    spend = content.get("spend") or {}
    saved = workflow_saved(run_dir)
    base = float(((saved or {}).get("parameters") or {}).get("run_usd") or e.envelope_usd or 0)
    # What the page says: the agents and stages by the names a person reads
    # (the shared display names, harness.ui.troubleshooting); ``detail``
    # keeps the record's own words, ids included, for the technical details.
    from harness.ui import troubleshooting as ts

    try:
        ids = ts.agent_ids_of(run_dir, saved)
    except Exception:  # noqa: BLE001 - the names are a courtesy; the role names stand in
        ids = None
    by_stage = spend.get("usd_by_stage") or {}
    limits = ((saved or {}).get("budget") or {}).get("stage_usd", {})
    return {"checkpoint_id": e.checkpoint_id, "sha256": e.sha256, "verified": latest is not None,
            "stage": e.stage, "round": e.round, "detail": e.detail,
            "detail_text": ts.budget_text(e.detail, ids),
            "stage_names": {k: ts.stage_name(k) for k in {*by_stage, *limits, e.stage or ""} if k},
            "recorded_usd": e.recorded_usd, "envelope_usd": e.envelope_usd,
            "working_usd": e.working_usd, "base_usd": base,
            "max_addition_usd": round(base * checkpoints.MAX_ADDITION_FACTOR, 2),
            "max_envelope_usd": round(base * checkpoints.MAX_ENVELOPE_FACTOR, 2),
            "by_stage": spend.get("usd_by_stage") or {},
            "unresolved_usd": float(spend.get("unresolved_usd") or 0.0),
            "unreported_usd": float(spend.get("unreported_usd") or e.unreported_usd or 0.0),
            "time": content.get("deadline") or {},
            "prices": spend.get("prices") or {},
            "stage_limits": {k: v for k, v in sorted(((saved or {}).get("budget") or {})
                                                       .get("stage_usd", {}).items())},
            "state": (decided or {}).get("state", "pending"),
            "resume": _resume_limits(run_dir),
            "decision": {k: (decided or {}).get(k) for k in
                         ("approval_id", "amount_usd", "envelope_after", "new_run_id", "ts")}
                        if decided else None}


# Returns the model requests the run's ledger counted (harness.subscription.request_ledger,
# the one count every page shows) and, apart, what the Task Planner conversation it was
# started from used (planning is never in the run's own count or limit): "run" (settled
# plus reserved, request_ledger.consumed), "settled", "left", "confirmed", "limit",
# "unreported", "source", "conservative" (by why), "lineage" (when the run continues
# others), "tokens" (None
# where the run has no token records, never 0) and "planning". Read when the page asks,
# so it holds what calls running at a pause settled after it. None when the ledger
# cannot be read.
def _request_usage(run_dir: Path) -> dict | None:
    from harness.subscription import planning_requests, request_ledger

    try:
        run_dir = Path(run_dir)
        c = request_ledger.consumed(run_dir)
        lin = request_ledger.lineage_used(run_dir)
        b = request_ledger.read(run_dir)
        known = b is not None and bool(b._token_ids)
        return {"run": c["requests"], "settled": c["settled"], "left": c["left"],
                "confirmed": c["confirmed"], "limit": c["limit"],
                "unreported": c["unreported"], "source": c["source"],
                "conservative": {"open": c["open"], "unreported": c["unreported"] - c["open"],
                                 "stopped": c["stopped"]},
                "lineage": ({"runs": len(lin["runs"]), "requests": lin["requests"],
                             "confirmed": lin["confirmed"], "unknown": lin["unsupported"]}
                            if len(lin["runs"]) > 1 else None),
                "tokens": ({k: int(b.tokens.get(k) or 0) for k in ("input", "output", "estimated")}
                           | {"unknown_turns": int(b.tokens.get("unknown") or 0)} if known
                           else {"input": 0 if c["requests"] == 0 else None, "output": None,
                                 "estimated": 0, "unknown_turns": 0}),
                "planning": planning_requests.of_run(run_dir)}
    except Exception:  # noqa: BLE001 - a view; the records are what they are
        return None


# Returns harness.ui.scope_view.view for the run.
def _scope_view(run_dir: Path, status: str) -> dict | None:
    from harness.ui import scope_view

    return scope_view.view(Path(run_dir), status)


# Builds the panel of a run an agent paused at its request bound: who, on what model,
# the requests it used against the bound, where the bound is set, the bound a plain
# resume gives it (its role's own when higher, or HASKAP_PLAN_MAX_REQUESTS exactly),
# whether its runtime session can be continued, its partial work (names only), and
# whether resuming at the same limit is offered (not when it would stop at the same
# limit again) and why not. "Continue with N more requests" is always the person's choice.
# Returns: that dict, or None for any other status or a pause at a token limit.
def request_bound_view(run_dir: Path, status: str) -> dict | None:
    if status != "escalated_request_bound":
        return None
    from harness.record import checkpoints

    try:
        content = (checkpoints.latest(Path(run_dir)) or {}).get("content") or {}
    except Exception:  # noqa: BLE001 - a panel, never a reason the page fails
        content = {}
    if content.get("kind") != "request_bound":
        content = {}
    if (content.get("failure") or {}).get("code") in ("haskapContextLimit", "haskapRunInputLimit"):
        # Paused at a token limit (harness.subscription.token_enforcement):
        # more requests would not help; the reason and a plain Resume do.
        return None
    partial = content.get("partial") or {}
    session = bool(content.get("resumable_session"))
    repeat = _bound_repeated(Path(run_dir), content)
    # Resuming at the same limit gives the agent's saved session a new call
    # of the same size (harness.subscription.plan_role: the count starts again
    # per call). Offered only where that is not the same stop again: the
    # session continues (its context and tool results kept), and this run is
    # not already such a resume that stopped at the same limit.
    # What a plain resume gives this agent's call now: a browser role has its
    # own bound (harness.subscription.request_bounds), which may be above the
    # one it paused at (a run paused before browser roles had their own).
    from harness.subscription import request_bounds

    was = int(content.get("bound") or 0)
    own = request_bounds.own(None, content.get("role") or "")
    resume_bound = max(was, own) if own is not None else was
    from harness.subscription import plan_role

    exact = plan_role.limits()[0]  # HASKAP_PLAN_MAX_REQUESTS: every role's, exactly
    if exact is not None:
        resume_bound = exact
    same_ok = (session and not repeat) or (bool(was) and resume_bound > was)
    why_not = ("" if same_ok else
               "It already stopped at this limit once after resuming, so the same limit "
               "would stop it again." if repeat else
               "Its session could not be saved, so it would start this step again with the "
               "same limit.")
    return {"agent_name": content.get("agent_name") or "", "role": content.get("role") or "",
            "model": content.get("model_ref") or "", "requests": content.get("requests"),
            "bound": content.get("bound"), "bound_setting": content.get("bound_setting") or "",
            # The bound a plain resume gives it (its role's own, when higher).
            "resume_bound": resume_bound or content.get("bound"),
            "session": session,
            "files": list(partial.get("files") or [])[:20], "saved": bool(partial.get("commit")),
            # The limit is per agent call; more requests apply to every agent
            # call of the resumed run (``harness resume --more-requests``), and
            # to nothing saved: settings and other runs are unchanged.
            "applies_to": "run", "per": "call",
            "same_limit_ok": same_ok, "same_limit_why": why_not, "repeat": repeat,
            "more_default": 20, "more_max": 400}


# Tells whether this run resumed one the same agent stopped at its request bound, without
# raising the bound (no request_bound_raised), and stopped there again at the same bound.
def _bound_repeated(run_dir: Path, content: dict) -> bool:
    if not content:
        return False
    try:
        audit = read_jsonl(run_dir / "audit.jsonl")
    except (OSError, ValueError):
        return False
    from harness.record import checkpoints, lineage

    origin = lineage.parent(run_dir)
    if origin is None:
        return False
    if any(e.get("event") == "request_bound_raised" for e in audit):
        return False
    try:
        was = (checkpoints.latest(origin) or {}).get("content") or {}
    except Exception:  # noqa: BLE001 - an unreadable origin is not a repeat
        return False
    return (was.get("kind") == "request_bound"
            and (was.get("agent") or was.get("role")) == (content.get("agent") or content.get("role"))
            and int(was.get("bound") or 0) == int(content.get("bound") or 0))


# Returns why a plain Resume (no more requests) of this run is refused, or "": a run
# paused at its request bound whose request_bound_view does not offer the same limit.
def same_limit_refusal(run_dir: Path) -> str:
    try:
        audit = read_jsonl(Path(run_dir) / "audit.jsonl")
    except (OSError, ValueError):
        return ""
    outs = [e.get("status") for e in audit if e.get("event") == "ticket_outcome"]
    failed = [e.get("outcome") for e in audit if e.get("event") == "run_failed"]
    if not ((outs and outs[-1] == "escalated_request_bound")
            or (not outs and failed and failed[-1] == "request_bound")):
        return ""
    v = request_bound_view(Path(run_dir), "escalated_request_bound") or {}
    if v.get("same_limit_ok"):
        return ""
    return ((v.get("same_limit_why") or "Resuming at the same limit would stop it again.")
            + " Choose Continue with more requests instead.")


# Returns what a resume reuses from this run's records and where they fall short
# (continuation.resume_limits), or None on error.
def _resume_limits(run_dir: Path) -> dict | None:
    try:
        from harness.subscription import continuation

        return continuation.resume_limits(run_dir)
    except Exception:  # noqa: BLE001 - a note on the panel, never a reason the page fails
        return None


# Returns the workflow definition the run saved, or None.
def workflow_saved(run_dir: Path) -> dict | None:
    from harness.workflow import definition as wf
    return wf.load_saved(run_dir)


# ---------------------------------------------------------------------------
# The workflow a run executed, and where it is in it
# ---------------------------------------------------------------------------

# Shows the run's saved definition with each step's state derived from the events it
# recorded (done, running, waiting, failed, skipped, interrupted, not reached, pending);
# nothing is inferred beyond them.
# Returns: {"recorded": True, "sha256", "matches_record" (the file's digest equals
#   run_start's workflow_sha256), "version", "workflow_ref", "stack", "parameters",
#   "slots", "budget", "steps", "outcome"}; or {"recorded": False, "note", ...} for a run
#   refused before it started, one whose file is missing, or one from before saved workflows.
def workflow_view(run_dir: Path) -> dict:
    from harness.workflow import definition as wf

    saved = wf.load_saved(run_dir)
    try:
        audit = read_jsonl(Path(run_dir) / "audit.jsonl")
    except ValueError:
        audit = []
    start = next((e for e in audit if e.get("event") == "run_start"), {})
    recorded_sha = start.get("workflow_sha256") or ""
    if saved is None:
        if "workflow_sha256" in start and not recorded_sha:
            # A run of this version always records the field; empty, it saved
            # nothing because its definition was refused before it started.
            return {"recorded": False,
                    "note": "This run saved no workflow definition: it was refused before it "
                            "started. The reason is in its timeline."}
        if recorded_sha:
            return {"recorded": False, "missing": True,
                    "note": f"This run recorded workflow definition {recorded_sha[:12]}, but its "
                            f"{wf.FILE_NAME} is missing or unreadable. The timeline is still the record."}
        return {"recorded": False,
                "note": "This run saved no workflow definition; its steps are shown in the timeline."}
    names = [e.get("event") for e in audit]
    of = lambda name: [e for e in audit if e.get("event") == name]
    params = saved.get("parameters") or {}
    ended = any(n in names for n in ("run_end", "ticket_outcome", "run_interrupted", "run_failed"))
    outcome = (of("ticket_outcome") or [{}])[-1].get("status", "")
    rounds = [e.get("round") for e in of("round_start")]
    current = max(rounds) if rounds else 0
    states: dict[str, tuple[str, str]] = {}

    # Sets the state and detail of step.
    def put(step: str, state: str, detail: str = "") -> None:
        states[step] = (state, detail)

    if of("ticket_rejected"):
        put("ticket", "failed", "the ticket did not pass its checks")
    elif of("ticket_validated"):
        put("ticket", "done")
    if of("approaches"):
        k = len(of("approaches")[-1].get("offered") or [])
        put("compare", "done", f"{k} approach{'' if k == 1 else 'es'}")
    if rounds:
        builds = [e for e in of("build") if e.get("round") == current]
        abstained = [e for e in of("build_abstained") if e.get("round") == current]
        consensus = [e for e in of("consensus") if e.get("round") == current]
        synthesis = [e for e in of("synthesis") if e.get("round") == current]
        n = params.get("builders") or 0
        made = len(builds) + len(abstained)
        put("build", "done" if made >= n else "running", f"round {current}: {made} of {n}")
        if builds:
            passed = sum(1 for b in builds if b.get("tests_passed"))
            put("checks", "done", f"round {current}: {passed} of {len(builds)} passed tests")
        if consensus:
            approved = sum(1 for c in consensus if c.get("approved"))
            put("review", "done", f"round {current}: {approved} of {len(consensus)} approved")
        elif builds:
            put("review", "running", f"round {current}")
        if synthesis:
            put("decide", "done", f"round {current}: {synthesis[-1].get('action')}")
        # Done when a round's decision ended the loop, or the loop ran to its
        # end (the gate judged a selection); an ended run short of that was
        # interrupted, and the step below says so.
        finished = ((synthesis and synthesis[-1].get("action") != "revise") or bool(of("gate"))
                    or (synthesis and current >= (params.get("max_rounds") or 0)))  # the cap
        put("rounds", "done" if finished else "running",
            f"round {current} of up to {params.get('max_rounds')}")
    # Version 2's steps: specialists and investigations, from their records.
    if of("acceptance_tests"):
        at = of("acceptance_tests")[-1]
        from harness.decide.test_first import summary as _coverage

        put("test_design", "failed" if at.get("rejected") else "done",
            at.get("rejected") or _coverage(at.get("coverage") or [])
            or _counted(len(at.get("tests") or []), "acceptance test"))
    checked = of("specialist_checked")
    for stage in ("acceptance", "inspection"):
        mine = [e for e in checked if e.get("stage") == stage and e.get("round") == current]
        if mine:
            failed = sum(1 for e in mine if e.get("blocking"))
            put(stage, "done", f"round {current}: {len(mine)} checked"
                + (f", {_counted(failed, 'blocking failure')}" if failed else ""))
    base = [e for e in checked if e.get("round") == 0]
    # The base revision's launch (harness.specialists.launch): an
    # investigation whose application states no usable launch did not start it.
    launched = [e for e in of("app_launch") if e.get("round") == 0]
    if launched and launched[-1].get("status") != "resolved":
        put("app", "failed", str((launched[-1].get("problems") or [""])[0])[:160])
    elif base or of("investigation_report"):
        put("app", "done")
    for e in base:
        put(e.get("stage", ""), "done", e.get("summary", "")[:120])
    if of("investigation_report"):
        put("report", "done")
        put("read", "waiting" if outcome == "report_ready" else "done", "the report is ready")
    if of("dependency_check"):
        dep = of("dependency_check")[-1]
        put("deps", "done" if dep.get("approved") else "failed",
            "approved" if dep.get("approved") else "not approved")
    elif any(e.get("stage") == "dependency_check" for e in of("stage_skipped")):
        put("deps", "skipped", "no dependency manifest changed")
    if of("gate"):
        gate = of("gate")[-1]
        others = [f for f in gate.get("failures") or [] if f != "human_approval"]
        put("gate", "failed" if others else "done",
            ", ".join(others) if others else "passed; your approval outstanding"
            if "human_approval" in (gate.get("failures") or []) else "passed")
    if outcome == "awaiting_approval":
        # The approval itself is recorded by publishing (harness.github.record).
        pub = publication_of(Path(run_dir))
        if pub.get("state") in ("published", "pushed", "prepared"):
            # Each a finished stage, said by its Git state (harness.github.record.state_words).
            words = pub.get("words") or ""
            put("approve", "done", "approved; " + words[:1].lower() + words[1:]
                if words else "approved")
        elif pub.get("state") == "in_progress":
            put("approve", "running", "approved; publishing")
        elif pub.get("approved_by"):
            put("approve", "done", "approved; publishing did not finish")
        else:
            put("approve", "waiting", "needs your approval")
    elif outcome in ("ready_for_pr",):
        put("approve", "done", "approved")

    # A run that has ended is running nothing: a step it left mid-way was
    # interrupted, and says how the run ended.
    if ended:
        how = outcome or ("interrupted" if "run_interrupted" in names
                          else "failed" if "run_failed" in names else "ended")
        for sid, (state, detail) in list(states.items()):
            if state == "running":
                states[sid] = ("interrupted", f"the run ended ({how}) before this finished"
                               + (f"; {detail}" if detail else ""))
    labels = wf.labels()
    steps = []
    for s in saved.get("steps") or []:
        sid = s.get("id")
        state, detail = states.get(sid, ("not reached" if ended else "pending", ""))
        steps.append({"id": sid, "label": labels.get(sid, sid), "within": s.get("within"),
                      "state": state, "detail": detail})
    # The file is checked against the digest the run recorded when it started:
    # the record of what executed is the log, not a file's mode.
    sha = wf.sha256(saved)
    from harness.catalog import agent_settings

    recorded = start.get("agent_settings") if isinstance(start.get("agent_settings"), dict) \
        else agent_settings.recorded(params)
    return {"recorded": True, "sha256": sha, "matches_record": sha == recorded_sha,
            "agent_settings": {aid: agent_settings.describe(row) for aid, row in recorded.items()},
            "review_warnings": list(start.get("review_warnings") or params.get("review_warnings")
                                    or []),
            "setting_choices": agent_settings.declarations(),
            "version": saved.get("version", 1),
            "workflow_ref": wf.workflow_ref(saved),
            "stack": _stack_selected(saved),
            "parameters": params, "slots": saved.get("slots") or [],
            "budget": saved.get("budget") or {}, "steps": steps, "outcome": outcome}


# Returns the components the run's definition records, in order, and its plan's digest
# (harness.workflow.stack.selected_of); {} on error.
def _stack_selected(saved: dict) -> dict:
    try:
        from harness.workflow import stack

        return stack.selected_of(saved)
    except Exception:  # noqa: BLE001 - a courtesy of the view
        return {}


# ---------------------------------------------------------------------------
# Records behind one operation, and a tool call's output, on request
# ---------------------------------------------------------------------------

# How much of a tool call's output one request returns, and of a prompt.
TOOL_OUTPUT_CHARS = 12_000
RECORD_PROMPT_CHARS = 40_000


# Returns text with secret-shaped strings replaced before a person is shown it
# (harness.record.redaction.redact, with the secrets this computer knows as exact values).
def redact(text: str) -> str:
    from harness.record import redaction

    return redaction.redact(text, known=redaction.known_secrets())


# Returns one tool call's output by span id, redacted and cut to TOOL_OUTPUT_CHARS with
# how much was cut; never part of the live view. {"error"} when the run has no such
# tool span.
def tool_output(run_dir: Path, span_id: str) -> dict:
    for sp in read_jsonl(run_dir / "spans.jsonl"):
        if sp.get("span_id") == span_id and sp.get("tool_name"):
            raw = sp.get("tool_output")
            text = raw if isinstance(raw, str) else json.dumps(raw, indent=2, default=str)
            text = redact(text or "")
            return {"span_id": span_id, "tool": sp["tool_name"],
                    "input": _tool_summary(sp), "output": text[:TOOL_OUTPUT_CHARS],
                    "chars": len(text), "truncated": len(text) > TOOL_OUTPUT_CHARS}
    return {"error": "no such tool call in this run"}


# Returns the raw records an operation on the timeline was read from: its audit lines,
# its spans (prompts and answers cut at RECORD_PROMPT_CHARS, tool output left out) and
# the guard's decisions, or every audit line for op_id "all".
# Inputs: op_id is "all", "event:<index>", "check:<check>:<round>:<candidate>:<role>" or
#   "agent:<role>:<builder>:<candidate>:<round>"; redactor, when given (the page always
#   passes one), cleans every value as the report's are.
# Returns: the records with "damaged" and "unfinished_last_line" noted; {"error"} for
#   any other form or an index out of range. Read tolerantly; the files are never changed.
def records(run_dir: Path, op_id: str, *, redactor=None) -> dict:
    from harness.record.jsonl import read_tolerant

    got = read_tolerant(run_dir / "audit.jsonl")
    audit = got.records
    spans_got = read_tolerant(run_dir / "spans.jsonl") if op_id != "all" else None
    problems: dict = {}
    if got.problems or got.unreadable:
        problems["damaged"] = {"audit.jsonl": got.problems or got.unreadable}
    if got.incomplete:
        problems["unfinished_last_line"] = True

    # Adds the problems found and applies the redactor.
    def done(body: dict) -> dict:
        body = {**body, **problems}
        return redactor.value(body) if redactor is not None else body

    if op_id == "all":
        return done({"audit": audit})
    spans = spans_got.records if spans_got is not None else []
    kind, _, rest = op_id.partition(":")
    if kind == "event":
        try:
            return done({"audit": [audit[int(rest)]]})
        except (ValueError, IndexError):
            return {"error": "no such record"}
    if kind == "check":
        check, rnd, cand, role = (rest.split(":") + ["", "", "", ""])[:4]
        return done({"audit": [e for e in audit if (
            e.get("event") in ("check_started", "check_ended")
            and e.get("check") == check and str(e.get("round") or 0) == rnd
            and (e.get("candidate_id") or "") == cand
            and (e.get("reviewer_role") or "") == role) or (
            # Said later: its environment's package set changed after it ran.
            e.get("event") == "run_python_superseded" and any(
                x.get("check") == check and str(x.get("round") or 0) == rnd
                and (x.get("candidate_id") or "") == cand
                and (x.get("reviewer_role") or "") == role
                for x in e.get("evidence") or []))]})
    if kind == "agent":
        role, builder, cand, rnd = (rest.split(":") + ["", "", "", "0"])[:4]
        ident = lambda r: (str(r.get("role") or ""), r.get("builder_id") or "",
                           r.get("candidate_id") or "", str(r.get("round") or 0))
        want = (role, builder, cand, rnd)
        mine = [s for s in spans if ident(s) == want]
        conversations = {s.get("conversation_id") for s in mine if s.get("conversation_id")}
        hooks = [h for h in read_tolerant(run_dir / "hooks.jsonl").records
                 if h.get("conversation_id") in conversations]
        capped = []
        for s in mine:
            s = dict(s)
            for k in ("prompt", "response"):
                if isinstance(s.get(k), str) and len(s[k]) > RECORD_PROMPT_CHARS:
                    s[k] = s[k][:RECORD_PROMPT_CHARS] + f"\n[cut at {RECORD_PROMPT_CHARS} characters]"
            s.pop("tool_output", None)          # asked for one call at a time
            capped.append(s)
        return done({"audit": [e for e in audit if ident(e) == want], "spans": capped, "hooks": hooks})
    return {"error": "no such operation"}
