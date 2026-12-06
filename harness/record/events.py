# harness/record/events.py
# Purpose: Declares the shape of every event the audit log can carry, and parses records back into events.
# Used by: harness.agents.{resume_notes,sdk_stages,spec}, harness.cli,
#   harness.context.{continuity,observe,records_tool}, harness.decide.{archive,
#   research_acceptance}, harness.delegation, harness.delegation.{runner,steering},
#   harness.github.{drafts,publish}, harness.install, harness.lifecycle,
#   harness.loop.{calls,dep_handoff,engine,judge,repair}, harness.pipeline,
#   harness.record.{aggregates,audit,checks,taken_up}, harness.research.{run,search_switch},
#   harness.runtime.{confine_check,newer_base,run_python,sandbox},
#   harness.specialists.{documentation,engine}, harness.subscription.{policy,request_limit},
#   harness.ui.{context_view,execution,reader,run_graph,server,story,troubleshooting},
#   harness.workflow.blueprint_run, scripts.negative_control.{provenance,run}.
# AuditLog.record takes one of these classes, never a bare name and keyword arguments.
# One event name is one class, the class is the schema, and pydantic refuses a record
# that does not fit it (extra fields are forbidden), so every writer writes the same
# shape. The class docstrings are the models' schema descriptions and stay as they are.
# Conventions for every event: `ts` is when the thing happened (it defaults to now; an
# event about something that finished earlier is built with that time); one name per
# concept (`ticket_id`, `candidate_id` for the opaque label, `builder_id`, `role` as a
# Role, `stage` as a Stage, `ticket_path`); a fact lives in one event, joined to others by
# (ticket_id, round, candidate_id, role); nothing derivable is stored.
# SCHEMA is the version of this vocabulary, written into `run_start` and the archive
# marker; parse_all refuses a log with another version. Deterministic: pydantic and the domain types only, so harness.decide
# can import it without the SDK.

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field

from harness.models import (
    EvidenceOutcome,
    EvidenceRecord,
    Exposure,
    Role,
    Stage,
    TestChangeAnalysis,
)

# Bumped when a field is renamed, removed, or changes meaning. A reader that
# finds another number stops (parse_all): a log of another schema was made by
# an unsupported development version, and it is not read or converted.
#
# 7: `verdict` carries two more derivations of the changed-test analysis:
#    `test_changes_unexplained` (listed tests whose analysis claims equivalent
#    protection and names no replacement) and `test_changes_lost` (analyses
#    saying protection was not preserved); `consensus` lists
#    `inconsistent_passes`: passes that cannot approve because their own
#    analysis says protection was lost. The verdicts themselves are unchanged.
# 6: the evidence re-run records one of three outcomes (`reproduced`,
#    `witness_passed`, `inconclusive`) plus whether the runner was launched,
#    whether the witness itself ran, the runner's exit code, and the per-case
#    counts the report yielded (the report file itself is not kept), in place
#    of a yes/no `reproduced`.
#    `consensus` names the decision policy it applied, lists every cast block
#    as blocking, and carries each block's evidence outcome in place of a
#    `discarded` list that described a discount the gate never applied.
#    `verdict` carries the reviewer's observed tool exposure, its structured
#    analysis of each changed existing test and the ids it left unanalysed;
#    `build` lists the changed existing tests by id; `evidence_rerun` lists the
#    repairs the harness made to a block's evidence before re-running it.
# 5: `ticket_source` replaces the two `stage_skipped` events that recorded
#    which way the ticket arrived. Nothing was skipped: the ticket-producing
#    step ran in one of its forms, and saying so positively is not the same
#    claim as "a stage did not run".
# 4: `role_started` and `role_ended` are written for every agent invocation,
#    so the reader does not infer a role's activity from the artifacts it
#    leaves. `approaches.offered` is required. A schema-3 log is refused like
#    any other older schema (parse_all).
SCHEMA = 7


# Returns: The current time in UTC (the default `ts`).
def _utcnow() -> datetime:
    return datetime.now(UTC)


# Base of every event: frozen, extra fields forbidden, `EVENT` is the name on disk.
class AuditEvent(BaseModel):
    """Base of every event. ``EVENT`` is the name on disk."""

    model_config = ConfigDict(frozen=True, extra="forbid", defer_build=True)

    EVENT: ClassVar[str]

    ts: datetime = Field(default_factory=_utcnow)

    # Returns: The line as written: ts, run_id and event first, then the fields (JSON mode).
    def to_record(self, run_id: str) -> dict[str, Any]:
        body = self.model_dump(mode="json")
        ts = body.pop("ts")
        return {"ts": ts, "run_id": run_id, "event": self.EVENT, **body}


# --------------------------------------------------------------------- run

# How the agents' role instructions reach the model: the SDK's agent context
# (harness.agents.roles.build_agent). A run or spec turn records it at its
# start. Records written before carry "": every version of the code that can
# be inspected passed the instructions in a field the SDK ignored, and older
# records cannot say what their code did (docs/reference/architecture.md, Role instructions).
ROLE_INSTRUCTIONS = "agent-context"


# Returns: True when a run's first record says its agents were given their role
#   instructions (role_instructions == ROLE_INSTRUCTIONS).
def instructed(head: dict) -> bool:
    return head.get("role_instructions") == ROLE_INSTRUCTIONS


# Returns: This build's in-run behaviours (harness.record.run_build.FEATURES), sorted; the
#   default of RunStart.features.
def _build_features() -> list[str]:
    from harness.record import run_build

    return sorted(run_build.FEATURES)


# The first record of a run's audit log, written by harness.cli: the schema version, the
# objective and ticket, the configuration and mode, the lineage (resumed_from, root_run),
# the confinement the agents ran under, the saved workflow's and ticket's digests, the
# deadline carried over, the build's features and the network each kind of untrusted
# process gets.
class RunStart(AuditEvent):
    EVENT = "run_start"
    schema_version: int = SCHEMA
    objective: str
    ticket_path: str
    config: str
    # Which mode the run used (harness.config: `balanced` is the committed
    # configuration with no overlay, DEFAULT_MODE). Defaulted so a run_start
    # written without this field reads as the committed configuration.
    mode: str = "balanced"
    # Empty on a fresh run; the origin's id on a resumed one.
    resumed_from: str
    # The first run of its lineage (harness.record.lineage.root): its own id,
    # or the root of the run it resumes. "" in older records.
    root_run: str = ""
    # The Landlock ABI the agents' tools were confined with (0: they were
    # not). Below MIN_CONFINEMENT the agents could have written this log, so
    # nothing in it is offered for approval (harness/runtime/confine.py).
    tool_confinement: int = 0
    # What of the host's filesystem the run's sandbox showed
    # (harness.runtime.host_view): "system places only", or "whole root
    # (fallback): <why>" on a host the allow-list could not hold. "" in
    # older records, whose sandboxes showed the whole root.
    host_view: str = ""
    # The agents' confinement as the run's probe found it before any agent
    # started (harness.runtime.confine_check.probe): Landlock's ABI and each
    # kind of confined process checked from its own side. A run whose probe
    # failed was refused. "" in older records.
    confinement: str = ""
    # PATH entries the sandbox's supervisor dropped, each with why: not shown
    # inside, or a snap's (harness.runtime.sandbox.path_inside). [] in older records.
    path_dropped: list[str] = []
    # sha256 of the ticket file the run started from: what a resume must find
    # again. It covers the task's notes, and so its attachments' digests and
    # cited pages. Empty for runs without a ticket file and older logs.
    ticket_sha256: str = ""
    # sha256 of the run's saved workflow.json: the coding/pipeline definition it
    # executed. Empty for runs before workflows were saved.
    workflow_sha256: str = ""
    # ROLE_INSTRUCTIONS: the agents were given their role instructions. A
    # run_start that records anything else (or nothing) was made by an
    # unsupported development version (harness.record.run_build reads the
    # record as written); this build always writes it.
    role_instructions: str = ROLE_INSTRUCTIONS
    # The run's time allowance and how much of it the runs this one continues
    # already used (active time only: time spent paused does not count).
    # 0 in logs written before deadlines were carried over.
    deadline_seconds: float = 0.0
    deadline_used_seconds: float = 0.0
    # The in-run behaviours it runs with: this build's (harness.record.run_build,
    # which refuses to resume a run that recorded others; an older record
    # has none).
    features: list[str] = Field(default_factory=lambda: _build_features())
    # The network each kind of process Haskap starts on untrusted code gets
    # (harness.runtime.untrusted.permissions: "tests" -> "registries", ...),
    # and the package registries "registries" reaches ("host:port"). Read at
    # every start, a resume's too; never widened by the run's web search.
    # Empty in older records.
    network: dict[str, str] = {}
    network_hosts: list[str] = []
    # Effective agent settings and independence warnings frozen by the workflow definition.
    # Empty in older records; their saved definition remains the fallback.
    agent_settings: dict[str, dict] = {}
    review_warnings: list[dict] = []
    plan_options: list[dict] = []
    chosen_plan_option: int = -1


# The confinement a run's records need before they are treated as the
# orchestrator's own: Landlock ABI 6 adds signal and socket scoping to the
# filesystem rules.
MIN_CONFINEMENT = 6


# Returns: Why a run's log cannot be taken as the orchestrator's own record ("" when it can):
#   its first record is not a run_start (an evaluation trial or a spec conversation), it has
#   another schema version, or its tool confinement is below MIN_CONFINEMENT (the agents could
#   have edited it).
def untrusted_because(head: dict) -> str:
    if head.get("event") != RunStart.EVENT:
        return "an evaluation trial" if head.get("event") != SpecStart.EVENT \
            else "a spec conversation, not a run"
    if head.get("schema_version") != SCHEMA:
        return "made by an unsupported development version of Haskap"
    if int(head.get("tool_confinement") or 0) < MIN_CONFINEMENT:
        return "recorded before the agents' tools were confined, so they could have edited it"
    return ""


class IncompleteRecordDiscarded(AuditEvent):
    """A process restarted on this log found a line its predecessor never
    finished writing, and cut it: it was never a record, and appending after
    it would have buried it mid-file."""
    EVENT = "incomplete_record_discarded"
    bytes: int


# A resumed run took up the run it continues: written by harness.cli after the run's
# run_start (never read as a lineage edge; harness.record.lineage reads run_start).
class RunResumed(AuditEvent):
    EVENT = "run_resumed"
    resumed_from: str
    conversations: str
    detail: str


class ResumeTakeUp(AuditEvent):
    """What a resumed run took up from the run it resumes instead of doing it
    again, and where it did not, said on its record rather than left to be
    inferred (harness.agents.resume_notes, harness.record.taken_up).

    ``kind``: ``answer``: a finished call answered from the origin, found
    under the text or schema it was made with (``earlier`` says which);
    ``check`` / ``evidence_rerun``: a check or witness re-run the origin
    finished on the same revision, its recorded result used as it is;
    ``profile_revised``: a profile in the team Haskap has revised since: the
    origin's finished calls are kept, calls made from now on get the current
    text; ``not_corrected``: a taken-up answer the current rules find
    problems in, recorded and not sent back (later finished calls were made
    with it); ``asked_again``: a call the origin had finished at this place
    that this run makes again, with why (also a call the origin ended without
    a usable answer whose runtime record gives none to take up);
    ``continued_in_session``: a call the origin ended without a usable
    answer (stopped, failed) that goes on in its own runtime session rather
    than a new one, with why (harness.subscription.runtime_records.decide);
    ``recovered_from_runtime_record``: a call the origin ended without a
    usable answer, answered from its runtime's own record of the session
    (harness.subscription.runtime_records): ``record_file``,
    ``record_index`` (0-based line), ``turn_id`` and ``text_sha256`` say
    exactly which recorded answer; the origin's record is kept as it was;
    ``earlier_session``: a browser role's call that went on from its pause
    in a new browser session: the earlier session's assertions and
    screenshots on the same revision kept with its result (``earlier``: the
    sessions, harness.specialists.runners.earlier_sessions)."""

    EVENT = "resume_take_up"
    kind: Literal["answer", "check", "evidence_rerun", "profile_revised", "not_corrected",
                  "asked_again", "recovered_from_runtime_record", "earlier_session",
                  "continued_in_session"]
    origin_run_id: str
    detail: str
    ticket_id: str | None = None
    stage: Stage | None = None
    # The agent's role the account is about (not `role`: that column is always set).
    agent_role: Role | None = None
    round: int | None = None
    candidate_id: str | None = None
    builder_id: str | None = None
    check: str = ""
    outcome: str = ""
    revision: str = ""
    conversation_id: str = ""
    earlier: list[str] = []
    record_file: str = ""
    record_index: int | None = None
    turn_id: str = ""
    text_sha256: str = ""


# The working copy the run works in (path, the repository it came from, the base commit,
# whether an existing copy was reused), written by harness.cli.
class WorkingCopy(AuditEvent):
    EVENT = "working_copy"
    path: str
    origin: str
    base_sha: str
    reused: bool
    # The origin's HEAD when the copy was prepared: base_sha, except for a
    # resumed run whose origin moved on during the pause (it keeps its own
    # base). "" in logs written before this was recorded.
    origin_head: str = ""


class NewerBaseAdopted(AuditEvent):
    """A run started again from the origin's newer commit, by a person's
    explicit choice, instead of continuing a run on the commit it started
    from (harness.runtime.newer_base). Nothing of the earlier run's checks,
    reviews or approvals is carried: its candidates' changes are re-applied
    onto the new base where they apply cleanly, and the builders are asked
    again."""
    EVENT = "newer_base_adopted"
    from_run_id: str
    from_base_sha: str
    base_sha: str
    # Per earlier candidate: builder_id, from_commit, clean, applied (paths),
    # conflicts (paths left as on the new base).
    carried: list[dict[str, Any]]
    approved_usd: float
    workflow_sha256: str
    by: str
    # The task file the person approved starting again with, and the one the
    # earlier run started from; and how its declared requirement changes
    # compare (state, changed/added/removed ids) with the ids approved for
    # this run (given again on the run page, never taken from the earlier
    # run: harness.runtime.newer_base.requirements).
    ticket_sha256: str = ""
    from_ticket_sha256: str = ""
    requirements: dict[str, Any] = Field(default_factory=dict)


# Links the run to the spec session that wrote its ticket file; written by harness.cli.
class SpecSessionLinked(AuditEvent):
    EVENT = "spec_session_linked"
    ticket_path: str
    session_id: str
    file: str


class StageSkipped(AuditEvent):
    """A stage that legitimately did not run, and why.

    The record ``harness.decide.postrun`` accepts in place of a span: silence
    is what a dead mechanism looks like, so a conditional stage has to say so.
    Run-level skips (spec, plan) have no ticket yet; ``ticket_id`` is empty
    and ``round`` is zero for those, and set for skips inside a round.
    """

    EVENT = "stage_skipped"
    stage: Stage
    role: Role
    condition: str
    ticket_id: str = ""
    round: int = 0


class TicketSource(AuditEvent):
    """Where this run's ticket came from. Exactly one origin, always recorded.

    ``origin`` is the positive fact: a spec conversation with a person, the
    planner decomposing an objective on its own, or a ticket file handed in.
    The path not taken is not recorded as a ``stage_skipped``: nothing was
    skipped, and ``stage_skipped`` means that a stage that should be
    considered did not run. ``harness.decide.postrun`` derives from
    ``origin`` that the other ticket-producing role was never reachable,
    rather than trusting a stage to declare its own absence.
    """

    EVENT = "ticket_source"
    # spec: a conversation produced it, and `session_id` names the transcript.
    # planner: an objective was decomposed, with no person in the loop.
    # file: a ticket file was handed in directly.
    origin: Literal["spec", "planner", "file"]
    detail: str
    ticket_path: str = ""
    session_id: str = ""


class RoleStarted(AuditEvent):
    """A role's agent began. Written before the first model call.

    The span for a role is written when it *ends*, so until then the log said
    nothing about it and the reader inferred that it was running from the
    side-effects (proxy rows with no span, tool spans with no model span)
    and inferred that it had been cut off, on a finished run, from the same
    absence. Every one of those inferences was a place the display could be
    wrong, and two of them were. This is the fact they were standing in for.

    Identity is the audit log's vocabulary, so a start joins to its end, its
    span and its `build` or `verdict` on the same names.
    """

    EVENT = "role_started"
    stage: Stage
    role: Role
    ticket_id: str | None = None
    builder_id: str | None = None
    candidate_id: str | None = None
    round: int | None = None
    # The agent step's slot the call ran as ("step-<id>", harness.workflow.composed), or
    # the helper agent a loop fan-out's call ran as under its lead's role; "" for any
    # other call, and in older records.
    agent: str = ""
    # What the role's terminal could reach (harness.runtime.terminal_net):
    # "open" the run sandbox's shared network, "registries" the package
    # registries in ``terminal_hosts`` only (and on loopback what the terminal
    # itself listens on; older records: all of loopback), "none" nothing; ""
    # for a role without a terminal, and in older records.
    terminal_network: Literal["", "open", "registries", "none"] = ""
    terminal_hosts: list[str] = Field(default_factory=list)
    # Of ``terminal_hosts``, the configured indexes the operator let resolve to
    # a private or loopback address (``HASKAP_PRIVATE_INDEXES``); [] in older records.
    terminal_private_hosts: list[str] = Field(default_factory=list)
    # What else the terminal's network allowed, in short notes: "udp:
    # allowed" for an open one ("udp: refused" otherwise), "listen: loopback
    # only", and for registry-only "tls: server name checked"; [] in older records.
    terminal_notes: list[str] = Field(default_factory=list)


class RoleEnded(AuditEvent):
    """A role's agent finished, and how. Written on every exit, including the
    ones that raise: a role that timed out, was cancelled, or died on a
    provider error ends here with that outcome, so a start with no end means
    the *run* died, not the role."""

    EVENT = "role_ended"
    stage: Stage
    role: Role
    outcome: Literal["ok", "error", "stuck", "replayed", "interrupted", "paused", "handed_off"]
    ticket_id: str | None = None
    builder_id: str | None = None
    candidate_id: str | None = None
    round: int | None = None
    # As RoleStarted.agent.
    agent: str = ""
    # Why a role ended without an answer, from the conversation's own error
    # event: "MaxBudgetReached: Agent reached maximum budget limit ($0.42)".
    # Empty when it answered, and in logs written before it existed.
    detail: str = ""


class CheckStarted(AuditEvent):
    """A deterministic check began on a candidate: its test suite, the
    efficacy revert-and-rerun, the re-run of a block's evidence, or the
    acceptance tests on a copy of it (``acceptance_tests``; recorded as its own
    step, so a fault inside it is placed there, not inferred; older records
    lack it).

    Progress, and nothing else. On a real repository each of these takes
    minutes between one agent's end and the next record, and the log said
    nothing while it ran. No decision, replay or approval reads it; the
    check's result is where it always was (`build`, `evidence_rerun`).
    Added without a schema change: a log without these events is complete.
    """

    EVENT = "check_started"
    check: Literal["tests", "efficacy", "evidence_rerun", "acceptance_tests", "app_launch"]
    ticket_id: str | None = None
    round: int | None = None
    candidate_id: str | None = None
    builder_id: str | None = None
    # For an evidence re-run: the reviewer whose block it is. Not `role`: a
    # role column always names the agent the event is about, and a test
    # suite run has none.
    reviewer_role: Role | None = None
    # The Python environment it runs on (harness.runtime.run_python.identity):
    # the candidate's own; {} without one, or on older records.
    environment: dict[str, Any] = Field(default_factory=dict)


class CheckEnded(AuditEvent):
    """How long that check took and the word it ended on (passed, failed,
    verified, unverified, could_not_run, reproduced, ...), and what was
    executed (``provenance``). Progress, like its start: no decision reads
    it; the Review and Approve tabs and the pull request text say the
    executed command and its result from it."""

    EVENT = "check_ended"
    check: Literal["tests", "efficacy", "evidence_rerun", "acceptance_tests", "app_launch"]
    outcome: str
    duration_ms: int
    # What the check reported, for reading: the suite's own summary (its
    # tail, with failing test output), the efficacy reason, the re-run's
    # result. Capped; secret-shaped strings are redacted where it is shown.
    detail: str = ""
    ticket_id: str | None = None
    round: int | None = None
    candidate_id: str | None = None
    builder_id: str | None = None
    reviewer_role: Role | None = None
    # A resumed run's check that was not run again: the run whose finished
    # result on the same revision it is (harness.record.taken_up). "" when run.
    taken_up_from: str = ""
    # The Python environment it ran on, as it was when it started (for a
    # taken-up check, as the run it is taken from recorded it); and, only
    # when its package set changed while it ran, what it was at the end.
    environment: dict[str, Any] = Field(default_factory=dict)
    environment_after: dict[str, Any] = Field(default_factory=dict)
    # What was executed, on which candidate, and how it ended
    # (harness.record.check_provenance: command or operation, argv, cwd, candidate
    # commit and tree, start and end, exit code, state, counts the runner reported,
    # the durable log). {} when it was not recorded: the field is optional.
    provenance: dict[str, Any] = Field(default_factory=dict)


# The tickets the run will work on (from a ticket file, or decomposed from an objective);
# written by harness.cli.
class Plan(AuditEvent):
    EVENT = "plan"
    tickets: list[dict[str, Any]]
    # The file the ticket came from, or empty when the planner decomposed an
    # objective.
    ticket_path: str


class RequirementChanges(AuditEvent):
    """What a ticket file declared under `## Requirement changes`, and what the
    person starting the run approved (harness.decide.requirement_changes).

    Recorded before any model call. Only `approved` reaches the stages; a
    declared change nobody approved is dropped, and this is where that shows.
    """

    EVENT = "requirement_changes"
    ticket_path: str
    ticket_sha256: str
    declared: list[dict[str, Any]]
    approved: list[dict[str, Any]]


class RecordAccessRestored(AuditEvent):
    """The run's records had their mode changed after the harness wrote them,
    and the harness restored owner access (harness.record.reclaim).

    A metadata change, found and reversed: an agent can change a mode, never
    the content (Landlock refuses the write). `mode_found` is what it had been
    set to.
    """

    EVENT = "record_access_restored"
    paths: list[dict[str, str]]


# A ticket the run did not take because another run holds its claim; written by harness.cli.
class ClaimRefused(AuditEvent):
    EVENT = "claim_refused"
    ticket_id: str
    detail: str


class Approaches(AuditEvent):
    """What R&D compare produced, and which of it the builders were given.

    Compare produces as many approaches as it is asked for; the CLI hands the
    first `len(config.builders)` to the round. The log recorded only the first
    half of that, so a two-builder run read as three approaches in play when
    two were built. `offered` is the ids that actually went to builders.
    """

    EVENT = "approaches"
    ticket_id: str
    approaches: list[dict[str, Any]]
    offered: list[str]


class Spend(BaseModel):
    """The ledger's summary, as ``run_end`` carries it. ``usd`` is the
    calculated cost of calls that ended: token counts times the run's pinned
    prices, not a provider invoice. The fields after ``usd_by_builder`` are
    absent from logs written before calls were admitted with holds."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    usd: float
    usd_ceiling: float
    tokens: int
    usd_by_stage: dict[str, float]
    usd_by_role: dict[str, float]
    usd_by_builder: dict[str, float]
    reserved_usd: float = 0.0
    outstanding_usd: float = 0.0
    # Requests in flight when the run ended, at their worst case, and any
    # request whose calculated cost was above what was reserved for it.
    inflight_reserved_usd: float = 0.0
    exceeded: list[dict] = Field(default_factory=list)
    # Calls dispatched and never charged, by call id, at what they are
    # counted: their hold, or the proxy's record of them when larger.
    unresolved_usd: float = 0.0
    unresolved: dict[str, float] = Field(default_factory=dict)
    # The part of ``usd`` counted at a worst case because a request's usage was not
    # reported (harness.record.budget.Ledger.unreported_usd): not a calculated cost.
    unreported_usd: float = 0.0
    envelope_usd: float = 0.0
    prices: dict[str, str] = Field(default_factory=dict)
    history: dict[str, dict[str, float]] = Field(default_factory=dict)


# The run's last record: its spend, and the active seconds a resume's deadline carries;
# written by harness.lifecycle.
class RunEnd(AuditEvent):
    EVENT = "run_end"
    spend: Spend
    # Wall-clock time this run was active, for the deadline a resume carries.
    active_seconds: float = 0.0


class RunFailed(AuditEvent):
    """The run stopped on a harness fault before or outside any ticket.

    A planner that returned nothing, a copy that could not be made, anything
    that raised out of the run before a ticket existed to carry a
    `ticket_outcome`. Recorded so the run still ends with `run_end`, postrun
    and an archive, and so the reader reads it as an outcome rather than as
    a damaged log. The exception is re-raised after the record is written:
    this makes the failure legible, not quiet.

    Found by a high-mode self-audit whose planner the SDK's stuck detector
    stopped after six empty replies: the harness raised a bare RuntimeError
    out of the run, wrote no run_end, archived nothing, and the UI called
    the run unreadable.
    """
    EVENT = "run_failed"
    stage: Stage | None     # None: outside any stage, e.g. making the copy
    outcome: str            # what the role span recorded: "stuck", "error", ...
    detail: str


class RunInterrupted(AuditEvent):
    """The operator stopped the run. ``ts`` is when the stop was handled:
    every call in flight had been cut, its span written and its spend charged,
    and what follows (``run_end``, postrun, the archive) is the record of
    a run that did not finish."""

    EVENT = "run_interrupted"


class BudgetExceeded(AuditEvent):
    """A ceiling tripped and the run stopped. ``stage`` is the stage whose
    check tripped; ``detail`` says which ceiling. ``round`` is zero when the
    stop came before a round started (compare) or was recorded outside one."""

    EVENT = "budget_exceeded"
    ticket_id: str
    stage: Stage | None
    detail: str
    round: int = 0


# A model call's context overflowed for a ticket (stage None when the error did not pass
# through a role); written by harness.cli.
class ContextOverflow(AuditEvent):
    EVENT = "context_overflow"
    ticket_id: str
    stage: Stage | None     # None: the error did not pass through a role
    detail: str


# The run's records were archived (where, which files, bytes, files missing); written by harness.cli.
class Archived(AuditEvent):
    EVENT = "archived"
    path: str
    files: list[str]
    bytes_written: int
    missing: list[str]


# Archiving was refused (a missing artifact or a secret found); written by harness.cli.
class ArchiveRefused(AuditEvent):
    EVENT = "archive_refused"
    reason: Literal["missing_artifact", "secret"]
    detail: str


# Archiving failed with an error; written by harness.cli.
class ArchiveFailed(AuditEvent):
    EVENT = "archive_failed"
    detail: str


# The post-run checks found violations; written by harness.cli.
class PostrunFailed(AuditEvent):
    EVENT = "postrun_failed"
    violations: list[dict[str, str]]


class SteeringApplied(AuditEvent):
    """A person's instruction to a running run, as the run applied it
    (harness.delegation.steering): stopping or redirecting a helper, a note
    for later role calls, or a proposed revision that needs approval."""
    EVENT: ClassVar[str] = "steering_applied"
    action: str
    node_id: str = ""
    text: str = ""
    outcome: str = ""


class DelegationRequested(AuditEvent):
    """A role asked for help (harness.delegation): the assignment as it was
    asked, before the harness admitted or refused it. A resumed run records
    the helpers of the run it continues that it takes over
    (``resumed_from``)."""
    EVENT: ClassVar[str] = "delegation_requested"
    node_id: str
    parent: str
    parent_role: str
    depth: int
    task: str
    depends_on: list[str] = Field(default_factory=list)
    follow_up_of: str = ""
    key: str = ""
    # The asking helper's id ("" for a top-level role), and where the work is.
    parent_node: str = ""
    round: int | None = None
    ticket_id: str = ""
    candidate_id: str = ""
    # The handoff beyond the task: what is expected back, the paths a
    # builder's helper may change, and the checks it must run.
    expected_output: str = ""
    scope: list[str] = Field(default_factory=list)
    checks: list[str] = Field(default_factory=list)
    # The child template the request resolved to (the one named, or the first
    # declared under the lead); "" for a request refused for want of one.
    agent: str = ""
    resumed_from: str = ""


class DelegationAdmitted(AuditEvent):
    """An assignment the harness admitted, with what the helper runs as: the
    identity its calls carry (``builder_id``), its parent, and the model,
    route and billing (``subscription`` on an account, or ``api``) resolved
    for it before it ran."""
    EVENT: ClassVar[str] = "delegation_admitted"
    node_id: str
    permissions: str
    model: str
    route: str
    workspace: str = ""
    duplicate_of: str = ""
    # The accepted task the helper works for (its ticket id and sha256).
    ticket_id: str = ""
    ticket_sha256: str = ""
    builder_id: str = ""
    parent: str = ""
    parent_role: str = ""
    parent_node: str = ""
    depth: int = 0
    round: int | None = None
    candidate_id: str = ""
    billing: str = ""
    account: str = ""
    billing_role: str = ""
    branch: str = ""
    base: str = ""
    # The declared child template it is an instance of, its profile, its
    # chain as declared ({route, model, family} per entry, the primary
    # first) and the family of the primary: what the helper may run as,
    # recorded when it is admitted.
    agent: str = ""
    profile: str = ""
    chain: list[dict] = Field(default_factory=list)
    family: str = ""


class DelegationRouted(AuditEvent):
    """A helper's call started a chain entry: the route and model it runs on
    (``reason``: ``primary``, or the failure that moved it off the previous
    entry), the entry's family and billing, its place in the template's chain
    (``position``; ``in_chain`` is false for an entry the template does not
    declare, which the post-run checks refuse)."""
    EVENT: ClassVar[str] = "delegation_routed"
    node_id: str
    agent: str = ""
    builder_id: str = ""
    route: str
    model: str
    family: str = ""
    billing: str = ""
    account: str = ""
    position: int = -1
    in_chain: bool = True
    reason: str = ""


class DelegationRefused(AuditEvent):
    """An assignment the harness refused, and the limit or rule that refused it."""
    EVENT: ClassVar[str] = "delegation_refused"
    node_id: str
    reason: str


class DelegationFinished(AuditEvent):
    """A helper ended: done, failed, cancelled, interrupted (its agent or the
    run stopped; a builder's helper's work so far is committed on its branch,
    never integrated), or replayed from the run resumed."""
    EVENT: ClassVar[str] = "delegation_finished"
    node_id: str
    outcome: str
    summary: str = ""
    error: str = ""
    branch: str = ""
    changed_files: list[str] = Field(default_factory=list)
    commit: str = ""
    out_of_scope: list[str] = Field(default_factory=list)
    incomplete: list[str] = Field(default_factory=list)
    tests: list[dict] = Field(default_factory=list)
    # The model families whose models ran any of its work.
    families: list[str] = Field(default_factory=list)
    resumed_from: str = ""


class DelegationIntegrated(AuditEvent):
    """A builder took a helper's changes into its own working tree: the
    helper's model and family join the candidate's ancestry."""
    EVENT: ClassVar[str] = "delegation_integrated"
    node_id: str
    builder_id: str
    branch: str
    commit: str = ""
    conflicts: list[str] = Field(default_factory=list)
    out_of_scope: list[str] = Field(default_factory=list)
    model: str = ""
    family: str = ""
    # The declared agent it was, the route it last ran on, every family whose
    # model ran any of its work (all join the candidate's ancestry) and the
    # entries ({route, model, family}) that ran.
    agent: str = ""
    route: str = ""
    families: list[str] = Field(default_factory=list)
    entries: list[dict] = Field(default_factory=list)


class DelegationHalted(AuditEvent):
    """The run stopped dispatching helpers: a spending stop or a plan limit
    (``kind``) reached by a helper (``node_id``) or by a role (``where``)."""
    EVENT: ClassVar[str] = "delegation_halted"
    kind: str
    detail: str
    node_id: str = ""
    where: str = ""


class DelegationCheckpoint(AuditEvent):
    """The delegation tree as the run ended (``reason``): which helpers
    finished, which remain and which can resume, which failed (their task
    failed: nothing part-way to resume), and the helper calls still open.
    The whole checkpoint is in ``path`` (``delegations/tree.json``)."""
    EVENT: ClassVar[str] = "delegation_checkpoint"
    reason: str
    path: str
    sha256: str
    finished: list[str] = Field(default_factory=list)
    remaining: list[str] = Field(default_factory=list)
    resumable: list[str] = Field(default_factory=list)
    failed: list[str] = Field(default_factory=list)
    outstanding_calls: list[str] = Field(default_factory=list)
    halted: str = ""


class ResearchCharged(AuditEvent):
    """A web search the search service bills, charged to the run's ledger
    under the calling role's stage (harness.research.run). Its line in
    ``research.jsonl`` names the same query and cost."""
    EVENT: ClassVar[str] = "research_charged"
    call_id: str = ""
    stage: Stage
    role: Role
    agent: str = ""
    tool: str
    backend: str
    status: int = 0
    results: int = 0
    cost_usd: float


class ResolvedRoutes(AuditEvent):
    """What a version 3 or 4 team started with: each slot's model, the provider
    route it starts on, and that model's availability then (unknown, offered
    or verified), as the supervisor read the accounts before the sandbox."""
    EVENT: ClassVar[str] = "resolved_routes"
    routes: list[dict[str, Any]]


class PostrunResult(AuditEvent):
    """The run's post-run integrity validation, as its last record
    (``harness.decide.integrity``): ``passed``, ``failed`` (a required check
    found a violation) or ``indeterminate`` (required evidence is missing),
    with the findings of each kind and the informational warnings apart.
    Bound to what it validated: a digest of the audit before it and of the
    run's trace, guard records, proxy log and definition, and the candidate
    the gate judged. Only ``passed``, still matching, permits approval."""

    EVENT = "postrun_result"
    state: str
    failed: list[dict[str, str]] = Field(default_factory=list)
    missing: list[dict[str, str]] = Field(default_factory=list)
    warnings: list[dict[str, str]] = Field(default_factory=list)
    evidence_sha256: str
    gated_candidate: dict[str, str] = Field(default_factory=dict)


# The run's worktrees were removed; written by harness.cli.
class WorktreesRemoved(AuditEvent):
    EVENT = "worktrees_removed"
    paths: list[str]


class RunPython(AuditEvent):
    """The run's own Python environment (harness.runtime.run_python):
    ``created``, ``continued`` (a resume found its tree's), or
    ``unavailable`` with why (the run's agents and checks then have none)."""

    EVENT = "run_python"
    outcome: Literal["created", "continued", "unavailable"]
    place: str = ""
    python: str = ""
    uv: str = ""
    detail: str = ""
    # A candidate's own environment (``run_python.ensure_candidate``); "" for
    # the run's own. ``environment``: its identity now (which, interpreter,
    # a digest of its package set); ``made_from``: the run's environment's
    # identity it was copied from, when it was made here.
    candidate_id: str = ""
    environment: dict[str, Any] = Field(default_factory=dict)
    made_from: dict[str, Any] = Field(default_factory=dict)


class RunPythonInstall(AuditEvent):
    """Haskap installed what a tree declares into the run's environment:
    the working copy's (``working_copy``) before the first agent, or a
    candidate's before its checks. ``requested`` names the packages the
    manifests list; what changed in the environment is the
    ``run_python_changed`` after it."""

    EVENT = "run_python_install"
    # handoff: a later workflow's environment rebuilt from the tree it is
    # handed (harness.loop.dep_handoff).
    tree: Literal["working_copy", "candidate", "handoff"]
    candidate_id: str = ""
    manifests: list[str]
    requested: list[str]
    outcome: Literal["installed", "failed"]
    detail: str = ""
    # The environment it installed into, after (run_python.identity).
    environment: dict[str, Any] = Field(default_factory=dict)


class RunPythonChanged(AuditEvent):
    """The packages added, removed or changed (``name==old->new``) in the
    run's environment since the last look, as seen when ``by`` had finished:
    an agent call (its label) or the harness. Read from the environment's
    folder names, which the agents write: what was there, not who vouches
    for it."""

    EVENT = "run_python_changed"
    by: str
    stage: Stage | None = None
    added: list[str] = Field(default_factory=list)
    removed: list[str] = Field(default_factory=list)
    changed: list[str] = Field(default_factory=list)
    # Which environment (the run's own or a candidate's), and its identity now.
    environment: dict[str, Any] = Field(default_factory=dict)


class RunPythonSuperseded(AuditEvent):
    """An environment's package set changed after checks were recorded on it
    (harness.runtime.run_python.superseded): each of ``evidence`` (its
    check, round, candidate, reviewer, and the package-set digest it was
    made on) is from an earlier package set than ``environment`` now has --
    still what it was, never evidence of the environment as it is. ``by``:
    what had just ended when it was seen (an agent call, a check that ran
    while it changed, a resume finding its tree's environment)."""

    EVENT = "run_python_superseded"
    environment: dict[str, Any]
    by: str
    evidence: list[dict[str, Any]] = Field(default_factory=list)


# -------------------------------------------------------------------- spec

# The first record of a spec conversation turn (harness.agents.spec): schema version,
# objective, configuration and the session it belongs to.
class SpecStart(AuditEvent):
    EVENT = "spec_start"
    schema_version: int = SCHEMA
    objective: str
    config: str
    # The session this run is a turn of. The session file records the run ids
    # from its side, so the two join in both directions.
    session_id: str
    # As on RunStart: "" for turns taken before the spec agent was given its
    # role instructions.
    role_instructions: str = ""


# A spec run (one `harness spec`, or one turn taken through the UI) ends
# with exactly one of the four events below, or `run_interrupted` when the
# operator stopped it, then `run_end`. The session outlives the run; these say
# where the session stood when this run stopped.

# A spec turn refused to write a ticket, with the refusals; written by harness.agents.spec.
class SpecRefused(AuditEvent):
    EVENT = "spec_refused"
    refusals: list[dict[str, str]]


class SpecNoTicket(AuditEvent):
    """The run ended and no ticket was written, for a reason that ends it:
    the turn cap, a spend ceiling, or a failure."""

    EVENT = "spec_no_ticket"
    reason: Literal["exhausted", "budget", "error"]
    detail: str


# A spec turn wrote a ticket file; written by harness.agents.spec.
class SpecTicket(AuditEvent):
    EVENT = "spec_ticket"
    ticket_id: str
    ticket_path: str


class SpecPaused(AuditEvent):
    """The run stopped with the session still open: waiting for a person to
    answer, or for another agent turn after the per-request cap."""

    EVENT = "spec_paused"
    waiting_for: Literal["human", "agent"]
    detail: str


# Project context from other conversations of the same project that a turn of Haskap was
# given, written only after a model answered a request that held it
# (harness.context.planner_context.record): once for the items in the message ("prompt") and
# once for those the project_context tool returned ("tool"). refs are the ids the model saw,
# keys the items' stable keys, conversations the source conversations; chars is the text
# supplied; budget_chars and retrieved are the pack's; index_state is the index readiness
# then. Retrieved items that did not fit the budget are never listed.
class ProjectContextSupplied(AuditEvent):
    EVENT = "project_context_supplied"
    session_id: str
    project_id: str = ""
    pack_id: str = ""
    via: Literal["prompt", "tool"]
    refs: list[str] = Field(default_factory=list)
    keys: list[str] = Field(default_factory=list)
    conversations: list[str] = Field(default_factory=list)
    chars: int = 0
    budget_chars: int = 0
    retrieved: int = 0
    index_state: dict = Field(default_factory=dict)
    answered: bool = True


# The first record of a drafting call's own record (harness.github.drafts.run_drafting): the
# run and candidate whose commit message and pull request text it drafts. The record is kept
# in that run's publication directory, never in the runs folder, so it is not a run.
class GitDraftStart(AuditEvent):
    EVENT = "git_draft_start"
    schema_version: int = SCHEMA
    drafted_run_id: str
    candidate_id: str
    config: str
    role_instructions: str = ""


# ------------------------------------------------------------------ ticket

# The ticket passed validation; written by harness.pipeline and harness.loop.engine.
class TicketValidated(AuditEvent):
    EVENT = "ticket_validated"
    ticket_id: str


# The ticket failed validation, with its problems; written by harness.pipeline and
# harness.loop.engine.
class TicketRejected(AuditEvent):
    EVENT = "ticket_rejected"
    ticket_id: str
    detail: str
    problems: list[dict[str, str]]


# A revision round of a ticket begins; written by harness.pipeline.
class RoundStart(AuditEvent):
    EVENT = "round_start"
    ticket_id: str
    round: int


# A builder was dropped from a round (with how many survive of those configured);
# written by harness.pipeline.
class BuilderDropped(AuditEvent):
    EVENT = "builder_dropped"
    ticket_id: str
    round: int
    detail: str
    surviving: int
    configured: int


class Masking(AuditEvent):
    """Evidence that the builder's observation masking ran."""

    EVENT = "masking"
    ticket_id: str
    round: int
    branch: str
    candidate_id: str
    window: int | None
    condense_calls: int
    observations_masked: int
    chars_elided: int


class CommitFailed(AuditEvent):
    """No snapshot of a builder's work could be taken. ``recovery`` is where
    its files were copied instead ("" if that failed too)."""

    EVENT = "commit_failed"
    ticket_id: str
    round: int
    branch: str
    candidate_id: str
    error: str
    recovery: str = ""
    stopped_by: str = ""


class Build(AuditEvent):
    """One candidate: what changed, whether its tests passed, what the checks
    found. ``ts`` is when the build and its checks finished."""

    EVENT = "build"
    ticket_id: str
    round: int
    branch: str
    candidate_id: str
    builder_id: str
    model: str
    family: str
    approach: str
    files: list[str]
    lines_changed: int
    diff_sha256: str
    tests_passed: bool
    failing_tests: list[str]
    flaky_suspected: bool
    # The commit this candidate was cut from, and whether it had a parent.
    # `base_is_root` decides whether efficacy is exempted, so it has to be
    # countable afterwards.
    base_ref: str
    base_is_root: bool
    # The base commit had no runnable suite, established by the efficacy
    # baseline. What the `no_suite_at_base` exemption keys on. Defaulted, so
    # logs written before it existed stay readable and read as "it had one":
    # the direction that grants no exemption.
    base_has_no_suite: bool = False
    # git_ops.deletes_only over what would ship; False unless established.
    # Defaulted for logs written before it existed.
    production_deletes_only: bool = False
    secret_findings: list[str]
    dependency_changes: list[str]
    # Three states, never collapsed to a bool: "unverified" and
    # "could_not_run" both stop a PR, and only one is about the candidate.
    efficacy_outcome: str
    efficacy_detail: str
    efficacy_already_failing: list[str]
    # The rule and inputs that outcome was decided with (harness.decide.efficacy.rule_of); a
    # resumed run takes the outcome up only under the same one.
    efficacy_rule: str = ""
    unrelated_observations: list[str]
    injection_attempt_reported: bool
    # Existing tests the candidate modified or removed, by `path::name`. The
    # sources are on the packet the reviewers read, not in the log.
    changed_tests: list[str]
    # The commit the builder's worktree was cut from. The task base in round
    # one; the repair baseline in a revision round. `base_ref` stays the task
    # base, which the diff and the checks are taken against.
    parent_ref: str = ""
    # Why the builder stopped before reporting its work, or "" when it did.
    # Its commit is whatever the worktree held at that moment.
    incomplete: str = ""
    # The family that wrote the repair baseline, or "". Reviewers are chosen
    # from another family when one is configured.
    parent_family: str = ""
    # Every family whose code is in the candidate, earliest first.
    lineage: list[str] = []
    # The code-authoring helpers whose work the builder took (harness.
    # delegation): {node, model, family, commit, route}. Their families are
    # kept from reviewing the candidate, as the builder's is.
    helpers: list[dict] = []
    # Other agents whose work is in the candidate (the Documentation role's
    # Markdown): {role, model, family, route}. Kept from reviewing it too.
    contributors: list[dict] = []
    # Every model of the builder's own chain that ran any of this candidate's
    # work, in order (``model`` finished it). Their families are authors too.
    ran: list[str] = []
    # "complete" or "checkpoint" (see BuildResult.snapshot).
    snapshot: str = "complete"
    # New files kept out of the candidate ({path, reason}), where they were
    # copied, and new files kept in it but flagged as possibly scratch.
    set_aside: list[dict] = []
    flagged_files: list[dict] = []
    set_aside_dir: str = ""
    stopped_by: str = ""
    # How the builder's completion says the finished application starts
    # (harness.agents.schemas.LaunchOut, as given: names, never values), or
    # None when it says nothing. What was resolved from it, checked and
    # started is the candidate's `app_launch` / `app_readiness`. Older
    # records have none.
    launch: dict[str, Any] | None = None
    # The candidate's own Python environment once its checks were made
    # (harness.runtime.run_python.identity: which, its interpreter, a digest
    # of its package set). {} without one, or on older records.
    environment: dict[str, Any] = Field(default_factory=dict)


class BuildAbstained(AuditEvent):
    """A builder that concluded no change was needed. Its own event: an
    abstention has no diff, no tests and no checks, and giving it the shape of
    a build meant a reader had to know which fields to ignore."""

    EVENT = "build_abstained"
    ticket_id: str
    round: int
    branch: str
    candidate_id: str
    builder_id: str
    model: str
    family: str
    approach: str
    abstain_reason: str
    unrelated_observations: list[str]
    injection_attempt_reported: bool


class ScrubVerified(AuditEvent):
    """The redaction check ran on one reviewer's snapshot."""

    EVENT = "scrub_verified"
    ticket_id: str
    round: int
    candidate_id: str
    role: Role
    files_scrubbed: int
    tokens_checked: int
    verified: bool
    paths_in_scope: int
    paths_out_of_scope: int
    # The commit the snapshot was exported from and its tree, compared file
    # by file with the export before the reviewer got it
    # (harness.review.tree_binding). "" on a record made before that rule.
    commit: str = ""
    tree: str = ""


class CandidateTakenUp(AuditEvent):
    """A candidate this run judges without building it: one a run of its
    lineage built (a resumed loop takes it up from its saved row), or one
    handed on to this loop. Where it is (``branch``, the branch that build
    made), what it is (``commit``, ``tree``) and the change the reviewers and
    the gate read (``diff_sha256``: ``git diff --no-ext-diff`` from
    ``base_sha``), so its gate names a real branch and its approval reads and
    pushes exactly this commit (harness.record.taken_up_candidate)."""

    EVENT = "candidate_taken_up"
    ticket_id: str
    round: int
    candidate_id: str
    branch: str
    commit: str
    tree: str = ""
    diff_sha256: str
    base_sha: str
    # The run whose build made it, and that build's own record of it.
    built_in: str
    build_candidate_id: str = ""
    builder_id: str = ""
    model: str = ""
    family: str = ""
    files: list[str] = Field(default_factory=list)
    lines_changed: int = 0
    tests_passed: bool | None = None


class TreeMismatch(AuditEvent):
    """A review or check refused to run: the tree it was given is not the
    candidate's recorded commit (harness.review.tree_binding). Haskap's
    defect, never the work's failure."""

    EVENT = "tree_mismatch"
    ticket_id: str
    round: int
    candidate_id: str
    # What was refused: "review", "check" (the candidate's checks and the
    # tests of its final verdict).
    examined_by: str
    commit: str = ""
    detail: str


class ReviewerSubstituted(AuditEvent):
    """A reviewer model swapped for the next in its family's chain."""

    EVENT = "reviewer_substituted"
    ticket_id: str
    round: int
    branch: str
    role: Role
    failed_model: str
    failed_family: str
    error: str
    # The failed call's conversation id: content-addressed, so it names this
    # exact call in any run, which is how a resume finds it.
    conversation_id: str
    # False: the model was asked in this run and failed. True: it was not
    # asked; the run being resumed recorded this same call failing, and
    # `error` is what was recorded then.
    replayed: bool


# A review packet was refused because it leaked tokens that identify the builder;
# written by harness.pipeline.
class BlindnessRefusal(AuditEvent):
    EVENT = "blindness_refusal"
    ticket_id: str
    round: int
    branch: str
    leaked_tokens: list[str]
    detail: str


# Review of a branch failed or returned fewer verdicts than expected (with the missing
# roles); written by harness.pipeline and harness.loop.judge.
class ReviewFailed(AuditEvent):
    EVENT = "review_failed"
    ticket_id: str
    round: int
    branch: str
    error: str
    returned: int
    expected: int
    missing: list[Role]


class Verdict(AuditEvent):
    """What one reviewer said about one candidate. ``ts`` is when it said it.

    Carries the reviewer's output and the orchestrator's stamps of identity --
    nothing about what the harness did with it afterwards. Whether a block's
    evidence reproduced is ``evidence_rerun``; whether the block counted is
    ``consensus``.
    """

    EVENT = "verdict"
    ticket_id: str
    round: int
    branch: str
    candidate_id: str
    role: Role
    verdict: Literal["pass", "block"]
    model: str
    family: str
    reasoning: str
    checked: list[str]
    # The defects a block lists. Defaulted: runs before it was carried lack it.
    findings: list[str] = []
    evidence: EvidenceRecord | None
    # Joins to the span carrying the model's full response.
    span_id: str
    # Identity of the change judged (pre-scrub) and of the bytes read
    # (post-scrub). The gate compares the first; the second is what the
    # reviewer can vouch for.
    diff_sha256: str
    presented_sha256: str
    injection_attempt_detected: bool
    # True when the co-reviewer never returned and this verdict rode along on
    # the failure. Always present, so a partial set is not a different shape.
    partial_set: bool
    # What the reviewer observably did with its tools, from its spans. None
    # when the role ran without a tracer. Clause S4 of the review contract
    # (harness.decide.review_quality) reads it for a pass.
    exposure: Exposure | None
    # One analysis per changed existing test the reviewer answered for, and
    # three derivations: the listed ids it did not analyse, the listed ids it
    # called equivalent without saying where, and every id it said lost
    # protection. A pass with missing or unexplained entries is incomplete; a
    # pass with lost entries is inconsistent. Neither approves, neither blocks.
    test_changes: list[TestChangeAnalysis]
    test_changes_missing: list[str]
    test_changes_unexplained: list[str]
    test_changes_lost: list[str]
    # The review contract (harness.decide.review_quality). `retry_reasons`:
    # why this slot's first answer was rejected; non-empty means this is the
    # retry, and the rejected answer is in `review_invalid`. `invalid`: why
    # this answer fails too; set only on a pass, which is then incomplete.
    # Defaulted: runs before the contract carry neither.
    retry_reasons: list[str] = []
    invalid: list[str] = []
    # Lost protection the ticket's approved requirement changes excuse, moved
    # out of `test_changes_lost` by the orchestrator. Defaulted for old runs.
    test_changes_approved: list[str] = []
    # Approved tests whose loss the approval could not excuse, with why.
    approval_not_applied: list[str] = []
    # The acceptance criteria the reviewer says it verified (its account).
    # Defaulted: runs before criteria were recorded carry none.
    criteria_verified: list[str] = []


class ReviewInvalid(AuditEvent):
    """A reviewer's answer that was not a review, kept whole.

    ``attempt`` 1 is the first answer; ``outcome`` is then ``retried``: the
    same model is asked once more, in a fresh conversation, charged to the
    review stage like any call. ``attempt`` 2 is the retry failing too:
    ``incomplete`` for a pass (it cannot approve, it does not block) or
    ``missing`` for a block (the slot has no verdict; the gate refuses on
    reviewer coverage). Never a pass. ``response`` is the rejected verdict as
    the stage built it from the model's structured answer.
    """

    EVENT = "review_invalid"
    ticket_id: str
    round: int
    branch: str
    role: Role
    model: str
    attempt: Literal[1, 2]
    reasons: list[str]
    outcome: Literal["retried", "incomplete", "missing"]
    response: dict


class EvidenceRerun(AuditEvent):
    """The harness re-ran a block's witness in a clean snapshot.

    Three facts, kept apart. ``ran``: the harness launched the runner at all
    (false when the block carried no evidence or its candidate had no commit).
    ``witness_ran``: the report attributed at least one executed case to the
    reviewer's own test. ``outcome``: what that told us: ``reproduced``,
    ``witness_passed`` or ``inconclusive``. The block counts whatever the
    outcome; see `consensus`.
    """

    EVENT = "evidence_rerun"
    ticket_id: str
    round: int
    candidate_id: str
    role: Role
    # The runner was launched. False for a block with no evidence, a candidate
    # with no commit, and every refusal `evidence.rerun` makes before a
    # subprocess exists (incomplete fields, copied witness, path escape,
    # refused command, exec failure).
    ran: bool
    witness_ran: bool
    outcome: EvidenceOutcome
    exit_code: int | None
    detail: str
    # What the report said, as `evidence.RerunResult` counted it. All zero
    # when nothing ran. Kept here because the report itself is deleted with
    # its temporary directory; this is the only durable copy of the counts.
    witness_cases: int
    witness_passed: int
    witness_failed: int
    witness_errored: int
    witness_skipped: int
    other_failed: int
    other_errored: int
    # Witness cases attributed by exact classname/name because the report had
    # no `file` attribute (the weaker rule). Zero for a normal xunit1 report.
    attributed_without_file: int
    # Bounded, deterministic repairs the harness made to the block's evidence
    # before re-running it (a constructed pytest command, a test source read
    # from the reviewer's snapshot, a claim taken from the reasoning). Empty
    # when the evidence was used as the reviewer wrote it.
    repairs: list[str]
    # The last lines the runner printed: why a run that did not complete
    # (an interruption, a collection error) did not, once its directory is gone.
    # Redacted before it is recorded.
    output: str = ""
    # How the runner's process ended (harness.decide.runner_end.RunnerEnd:
    # tests_failed, tests_passed, collection_error, interrupted, timeout,
    # signal, startup_failure, usage_error, internal_error, no_tests,
    # refused), and one line of why. "" on a record made before they existed.
    runner_end: str = ""
    cause: str = ""
    # The interpreter `python -m pytest` ran under; "" when PATH chose.
    interpreter: str = ""
    # The row in `evidence_reruns.jsonl` (the run's directory) holding the
    # fuller, bounded and redacted stdout and stderr; "" when nothing ran.
    log_id: str = ""
    # The Python environment it ran on, as it was when it started: the
    # reviewed candidate's (harness.runtime.run_python.identity). {} when it
    # ran on none, or on a record made before candidates had their own.
    environment: dict[str, Any] = Field(default_factory=dict)


class BlockOutcome(BaseModel):
    """One cast block and its evidence outcome, as `consensus` lists them."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    role: Role
    # None: the re-run had not happened when the consensus was resolved.
    outcome: EvidenceOutcome | None


class Consensus(AuditEvent):
    """The joined verdict set for one candidate, resolved fail-closed.

    ``blocking`` is every block a reviewer cast; ``policy`` names the rule
    that made it so. ``blocks`` repeats each blocking role with its evidence
    outcome, so the decision's own record says what the demonstrations were
    worth without a join to `evidence_rerun`.
    """

    EVENT = "consensus"
    ticket_id: str
    round: int
    branch: str
    candidate_id: str
    policy: str
    approved: bool
    blocking: list[Role]
    # Passes that did not analyse every changed existing test, or claimed
    # equivalence without saying where. Not blocking, not approving: one
    # reason `approved` can be false with nothing in `blocking` and nobody
    # missing.
    incomplete_passes: list[Role]
    # Passes whose own analysis says protection was lost. The other reason.
    # Recorded as what it is: a pass that cannot approve, not a block.
    inconsistent_passes: list[Role]
    blocks: list[BlockOutcome]
    expected: int
    missing: list[Role]
    # Verdicts that were not one reviewer role's own (a helper's, a role's
    # second): never counted as reviews, and a set that carries one cannot
    # approve. Defaulted: logs written before it existed have none.
    foreign: list[Role] = []


# The coordinator's decision for a round (action, branches, rationale, proposed repair
# baseline); written by harness.pipeline.
class Synthesis(AuditEvent):
    EVENT = "synthesis"
    ticket_id: str
    round: int
    action: str
    branches: list[str]
    rationale: str
    # The branch the coordinator proposed every builder start from next
    # round, when it asked for a revision. What was used is `repair_baseline`.
    repair_baseline: str = ""


class SelectionRefused(AuditEvent):
    """A `select` or `merge` the pipeline would not act on, and what it did
    instead: go on with the one approvable branch left, or turn the decision
    into a `revise`.

    ``merge_not_supported``: nothing combines branches, so a merge could only
    ever have been one of its branches gated under another name.
    ``not_approved``: the gate's own reviewer rules refuse these branches, so
    selecting them buys a gate refusal and an escalation. ``several_branches``:
    more than one approvable branch is left, and picking one would be list
    order deciding. ``branches`` are the ones refused."""

    EVENT = "selection_refused"
    ticket_id: str
    round: int
    reason: Literal["merge_not_supported", "not_approved", "several_branches", "not_eligible"]
    branches: list[str]
    detail: str


class CandidateStatuses(AuditEvent):
    """Each candidate's standing after review, from the code-enforced rules
    (`pipeline.candidate_status`), before anything is chosen. ``state`` is one
    of ``eligible``, ``failed_check``, ``blocked`` or ``incomplete``; the
    coordinator cannot change it."""

    EVENT = "candidate_statuses"
    ticket_id: str
    round: int
    statuses: list[dict]


class SpecialistChecked(AuditEvent):
    """A specialist's result on one revision (``harness.specialists.runners``).
    ``outcome`` and ``assertions`` are what the harness measured; ``answer``
    is the agent's own account, kept beside them and never in their place.
    ``blocking`` is true only for a blocking profile's reproduced failure."""

    EVENT = "specialist_checked"
    ticket_id: str
    round: int
    stage: Stage
    role: Role
    profile: str
    revision: str
    outcome: str
    authority: str
    blocking: bool
    summary: str
    candidate_id: str | None = None
    reproduced: bool | None = None
    assertions: list[dict] = []
    findings: list[dict] = []
    dropped: list[dict] = []
    screenshots: list[dict] = []
    console_errors: list[str] = []
    page_errors: list[str] = []
    blocked: list[str] = []
    artifacts: str = ""
    # The inspector's coverage: what each page showed, what it did not, the
    # closer views asked for and the limits (absent before tiles existed).
    inspected: dict = {}
    # What a failure is attributed to (application, change_dependency,
    # environment or undetermined; harness.specialists.runners), the evidence
    # the harness recorded for it, and what that evidence leaves open.
    classification: str = ""
    evidence: list[str] = []
    uncertainty: str = ""
    label: str = ""
    answer: dict | None = None
    # Browser acceptance: each selector its author corrected after it matched
    # nothing on the page ({assertion, kind, old_selector, new_selector,
    # reason, round, result: passed | failed | not_rerun | rejected, ...};
    # harness.specialists.selector_fix). Absent in older records.
    corrections: list[dict] = []
    # Browser acceptance: its failed assertions tied to a criterion, replayed
    # by Haskap on the run's base revision as well (information for the
    # builder, never its result; harness.specialists.baseline). Absent
    # in older records.
    baseline: dict = {}


class AcceptanceTests(AuditEvent):
    """The test engineer's commit, checked before any builder starts: the
    files it added, what each test covers, and each test's result on the
    base. ``rejected`` says why the commit was not used, when it was not."""

    EVENT = "acceptance_tests"
    ticket_id: str
    commit: str
    files: list[str]
    tests: list[dict]
    untestable: list[dict]
    base_results: dict[str, str]
    rejected: str = ""
    # The test-first contract (harness.decide.test_first; absent before it
    # existed): the interface the tests use, decisions made for criteria the
    # task left open, each criterion's coverage (``status``: behaviour,
    # other_method, suite, existence_only, not_implemented_yet, uncovered),
    # what was still wrong after the test engineer's correction turn, and
    # whether it had one.
    contract: list[dict] = []
    decisions: list[dict] = []
    coverage: list[dict] = []
    problems: list[str] = []
    revised: bool = False
    # Why each test failed on the base (harness.specialists.test_report), for
    # telling a broken test from a candidate's failure (test_defects); absent
    # in older records.
    base_failures: dict[str, dict] = {}


class AcceptanceTestsSentBack(AuditEvent):
    """The test engineer's tests, read by fixed rules before any builder
    starts (harness.decide.test_first), sent back for its one correction
    turn: the problems found, by criterion (``criteria``: id, status, note,
    tests, problems), and those that name no criterion (``general``).
    ``problems`` is every sentence it was told, in order."""

    EVENT = "acceptance_tests_sent_back"
    ticket_id: str
    attempt: int = 1
    problems: list[str] = []
    criteria: list[dict] = []
    general: list[str] = []


class AcceptanceTestsRun(AuditEvent):
    """The acceptance tests run on one candidate, overlaid on its tree.
    Evidence for the reviewers and the coordinator, not a gate."""

    EVENT = "acceptance_tests_run"
    ticket_id: str
    round: int
    candidate_id: str
    revision: str
    results: dict[str, str]
    # Why each test that did not pass failed (harness.specialists.test_report):
    # test id -> {kind, cause, excerpt}, redacted and bounded; how the runner
    # ended (``runner``: end, cause, exit_code, words); and the run's own output,
    # kept beside results.json (``log``, relative to the run directory). Absent
    # in records made before they were kept, and for results taken up from the
    # run being resumed.
    failures: dict[str, dict] = {}
    runner: dict = {}
    log: str = ""
    # The failing tests read as suspected test defects (harness.specialists.
    # test_defects): test id -> {cause, where, runs}. Not counted against this
    # candidate; absent in older records.
    suspected: dict[str, dict] = {}
    # The commit of the acceptance tests that ran (a correction makes a new
    # one): which version measured this candidate. Absent in older records.
    tests_commit: str = ""


class AcceptanceTestsRepaired(AuditEvent):
    """The test engineer's one turn to correct acceptance tests suspected to be
    defective (they raised in their own code the same way on the base and on
    every candidate), before ``round``. ``fixed``: the suspected test ids it
    was sent back for; ``files``: the test files as committed (``commit``);
    ``rejected``: why the correction was not used (the earlier tests stand);
    ``problems``: what the test-first rules still find; ``base_results``: the
    corrected tests on the base.

    A test that failed at the same assertion on the candidates of two
    or more rounds goes to the same turn (``kind`` per test in ``corrections``:
    ``suspected`` or ``persistent``), and on the last round the turn is taken
    at the gate (``at_gate``, on ``candidate_id``) and the corrected tests run
    afresh on that candidate before the gate. ``corrections``: one per test
    sent, ``{"test", "kind", "why", "criteria", "criteria_text", "changed",
    "before_sha256", "after_sha256", "diff", "base_before", "base_after"}``:
    what changed in it and why it was sent, beside the criteria it names
    quoted unchanged from the task. A correction that deletes a test, drops a
    criterion it named, or leaves it only looking at files is refused
    (``rejected``) and the earlier tests stand."""

    EVENT = "acceptance_tests_repaired"
    ticket_id: str
    round: int
    fixed: list[str] = []
    commit: str = ""
    files: list[str] = []
    rejected: str = ""
    problems: list[str] = []
    base_results: dict[str, str] = {}
    corrections: list[dict] = []
    at_gate: bool = False
    candidate_id: str = ""


class AppLaunch(AuditEvent):
    """How one candidate's application starts for the browser roles
    (``harness.specialists.launch``), bound to the revision and the execution
    environment it was resolved for. ``status`` resolved | missing | invalid;
    ``resolved_from`` builder (its completion stated it) | project (the
    repository's own configuration) | inferred (a base revision's plain static
    site) | settings (an old run's start command); ``from_run``: the run
    being resumed recorded it for the same revision. ``services`` and
    ``open`` are the launch itself; ``problems`` why it cannot be used;
    ``hints`` what file names suggested, never used as the launch. Older runs
    have no ``app_launch`` record: they named their application in their settings."""

    EVENT = "app_launch"
    ticket_id: str
    round: int
    candidate_id: str | None = None
    revision: str = ""
    status: str
    resolved_from: str = ""
    services: list[dict[str, Any]] = Field(default_factory=list)
    open: dict[str, Any] = Field(default_factory=dict)
    environment: dict[str, Any] = Field(default_factory=dict)
    evidence: list[str] = Field(default_factory=list)
    problems: list[str] = Field(default_factory=list)
    hints: list[str] = Field(default_factory=list)
    from_run: str = ""


class AppReadiness(AuditEvent):
    """Whether that launch started and every service answered its readiness
    route, before any browser check (``harness.specialists.browser.
    check_launch``). Readiness only: it says nothing about the acceptance
    criteria. ``phase`` is where it stopped when it did not (launch, prepare,
    build, start, ready, sandbox), ``detail`` the words its builder is given,
    ``log`` the end of the service's output (redacted), ``services`` each
    service's port and probe, ``stopped`` what ending the services took."""

    EVENT = "app_readiness"
    ticket_id: str
    round: int
    candidate_id: str | None = None
    revision: str = ""
    ready: bool
    phase: str = ""
    service: str = ""
    detail: str = ""
    services: list[dict[str, Any]] = Field(default_factory=list)
    log: str = ""
    artifacts: str = ""
    stopped: dict[str, Any] = Field(default_factory=dict)
    # The same launch on the run's base revision, when that is an application
    # of its own: {compared, same (failed there at the same step or earlier:
    # the environment's, not the candidate's), ready, phase, why}.
    base: dict[str, Any] = Field(default_factory=dict)


class Completeness(AuditEvent):
    """Whether the selected candidate delivered each of the task's acceptance
    criteria (``harness.decide.completeness``), recorded beside the gate.

    ``criteria``: one ``{"id", "text", "status", "basis", "evidence",
    "notes"}`` per criterion; ``status`` covered | failing | unverified |
    review_only | uncovered (older records: covered | failing |
    uncovered, a review counting as covered); ``basis`` test | check |
    execution | review (a reviewer's account only) or "".
    ``incomplete`` names every criterion not shown met: such a run waits for a
    person's decision, never ends ready on its own. ``blocking`` names those a
    required check did not pass on (failing or unverified) and ``acceptance``
    sums up every acceptance test on the candidate (``{"total", "passed",
    "failed", "unknown"}``): either keeps the run from any successful ending
    (``harness.decide.acceptance_gate``). ``criteria_source`` is "listed"
    (recorded with the ticket) or "definition_of_done" (split from it, for a
    ticket from before the list). ``tests_ran``: the tests naming criteria
    were run on the candidate and their JUnit report read; ``note`` says why
    not when they were not."""

    EVENT = "completeness"
    ticket_id: str
    round: int
    branch: str
    candidate_id: str
    criteria_source: str
    criteria: list[dict]
    covered: int
    total: int
    incomplete: list[str]
    complete: bool
    tests_ran: bool
    note: str = ""
    unknown: list[str] = []
    blocking: list[str] = []
    acceptance: dict = {}
    # A candidate's own test file at an acceptance test file's path: both ran,
    # the candidate's under ``own_as`` beside it (its evidence names ``file``).
    collisions: list[dict] = []
    # Haskap's own pytest run of those tests (harness.record.check_provenance,
    # check "completeness"); {} when none ran or it was not recorded.
    test_run: dict = {}


class BudgetCheckpoint(AuditEvent):
    """A run paused at its spending threshold (``harness.record.checkpoints``):
    where the checkpoint is, its digest, and the envelope it was written
    under. Approving more is a separate record, bound to this one."""

    EVENT = "budget_checkpoint"
    ticket_id: str
    round: int
    stage: Stage | None
    checkpoint_id: str
    sha256: str
    path: str
    detail: str
    recorded_usd: float
    envelope_usd: float
    working_usd: float
    workflow_sha256: str = ""
    # The part of ``recorded_usd`` counted at a worst case for unreported usage.
    unreported_usd: float = 0.0


class PlanCall(AuditEvent):
    """One role's call on a subscription plan (``harness.subscription``):
    which plan, model and runtime thread, how it ended, and the plan usage
    it recorded. Plan usage is requests and tokens against the user's plan,
    never dollars: no hold, no charge, nothing in the ledger. ``thread_id``
    is the runtime's own, so a paused call resumes its own thread."""

    EVENT = "plan_call"
    call_id: str
    # The call's conversation: the id its span and its guard records carry.
    conversation_id: str = ""
    # Tool calls Haskap's tool server served for it, each one checked by the
    # guard first; None in records from before this was kept.
    tool_calls: int | None = None
    stage: Stage
    role: Role
    model: str
    # The plan runtime's session provider (``harness.providers`` Adapter
    # ``session``, e.g. "openai" for the Codex session on the ChatGPT plan,
    # "kimi-code-signin" for Kimi Code), the same key for every route; not the
    # model's vendor and not the connection: ``route`` is the connection.
    provider: str
    thread_id: str = ""
    resumed: bool = False
    handoff: bool = False
    outcome: str
    requests: int = 0
    input_tokens: int = 0
    cached_tokens: int = 0
    output_tokens: int = 0
    failure: str = ""
    ticket_id: str | None = None
    builder_id: str | None = None
    candidate_id: str | None = None
    round: int | None = None
    # What the runtime reported of where the call ran, for a runtime that
    # reports it (Claude Code: its version, session, credential source, the
    # tools and MCP servers it offered the model, sub-agents it started, the
    # account). Empty in records from before and for other runtimes.
    runtime: dict[str, Any] = Field(default_factory=dict)
    # The connection the call actually ran on (``harness.providers`` adapter
    # id), the agent whose chain it was and its place in that chain: "" and
    # None in records from before chains and for a call outside one.
    route: str = ""
    agent_id: str = ""
    entry_index: int | None = None
    # The model requests this call was allowed (its role's bound,
    # harness.subscription.request_bounds); None in records from before.
    request_bound: int | None = None


class AccountWait(AuditEvent):
    """A plan call found every place on its subscription account taken
    (``harness.subscription.account_slots``: ``cap`` sessions at once per
    account, across runs on this computer) and waited: ``waiting`` when it
    began, with the runs that held them, and ``admitted`` once it had one,
    with how long it waited. Nothing is sent to the provider while it waits."""

    EVENT = "account_wait"
    stage: Stage | None = None
    role: Role
    provider: str
    account: str
    cap: int
    outcome: Literal["waiting", "admitted"]
    held_by: list[str] = Field(default_factory=list)
    waited_seconds: float = 0.0
    builder_id: str | None = None


class BillingRoutes(AuditEvent):
    """Where the run's work is billed, as resolved at its start: the usage
    policy, the API allowance and the conditions it covers, and each
    (role, model) the plan runs. Every other role and model is on API
    keys. Post-run checks hold each call to this: a plan call off these
    routes, or an API call on one of them with no recorded switch, fails."""

    EVENT = "billing_routes"
    policy: str
    provider: str = ""
    fallback_usd: float = 0.0
    fallback_on: list[str] = Field(default_factory=list)
    plan_roles: list[list[str]] = Field(default_factory=list)
    # How Kimi Code roles reached the model: "signin" (the Kimi Code CLI with
    # the Kimi sign-in), "key" (the membership key, through the egress
    # proxy), or "" for a run without them and records from before.
    kimi_via: str = ""
    # The subscription accounts the run started with, by route, as
    # non-secret identifiers (the Claude subscription: a hash of the
    # organisation Claude Code reports). A plan call on another is refused.
    accounts: dict[str, str] = Field(default_factory=dict)
    # For a run whose definition carries per-agent chains: every (model,
    # billing) some entry of some chain runs, ``{"model", "route", "kind"}``
    # with ``kind`` ``plan`` or ``api`` and ``agent`` the agent that
    # declared it. A call off these routes is unexpected; one on them is
    # not, whatever the global policy would have said.
    chain_routes: list[dict[str, str]] = Field(default_factory=list)
    allowance_approved_usd: float = 0.0


class BillingTransition(AuditEvent):
    """Where a run's work is billed changed: from the plan to the API
    allowance the user authorised, or to a pause. Why, on which role and
    model, under which policy and allowance. Also in ``billing.jsonl``."""

    EVENT = "billing_transition"
    billed_from: str
    billed_to: str
    reason: str
    role: Role
    model: str
    policy: str
    allowance_usd: float = 0.0
    detail: str = ""


class ChainTransition(AuditEvent):
    """An agent's call moved along its saved chain, or an entry was ruled out
    on the way. One event per entry examined after the one that stopped:

    * ``outcome`` ``switched``: the next entry took the call over (for an API
      entry, once the ledger admitted it: ``allowance_admitted`` says so);
    * ``skipped``: the entry was not used, because one of ``constraints``
      failed (``capability``, ``availability``, ``permitted``,
      ``independence``, ``spending``; each ``{ok, applies, reason}``) or the
      ledger refused the call.

    ``cause`` is what ended the entry before it: its failure's kind, code and
    label and whether it is a ``limit`` or an ``unavailable`` entry, or
    ``route_unavailable`` when it was ruled out before it ran (the route was
    disconnected, a key removed, a limit not yet reset). No entry outside the
    chain is ever named. Also a row in ``billing.jsonl``."""

    EVENT = "chain_transition"
    agent_id: str
    profile: str = ""
    role: Role
    stage: Stage | None = None
    from_index: int
    from_route: str
    from_model: str
    to_index: int
    to_route: str
    to_model: str
    outcome: Literal["switched", "skipped"]
    cause: dict[str, Any] = Field(default_factory=dict)
    constraints: dict[str, dict[str, Any]] = Field(default_factory=dict)
    allowance_admitted: bool | None = None
    ticket_id: str | None = None
    builder_id: str | None = None
    candidate_id: str | None = None
    round: int | None = None
    # For a candidate's writer that moved to another entry: each reviewer
    # slot's eligible choice recomputed then (the first of its entries outside
    # the families that now wrote the candidate, ``index`` None when none is
    # left), so the record shows independence was judged at that point.
    reviewers: list[dict[str, Any]] = Field(default_factory=list)


class ChainExhausted(AuditEvent):
    """No entry of an agent's chain could take its call: each entry with the
    reason it could not (``entries``: index, route, model, outcome ``failed``
    or ``skipped``, the reason and, for a failure, its cause). ``action`` is
    ``paused`` when a limit is among the reasons (the run waits at a plan-limit
    checkpoint with its work saved, and ``reset_at`` is the earliest time any
    entry says it resets) and ``failed`` otherwise."""

    EVENT = "chain_exhausted"
    agent_id: str
    profile: str = ""
    role: Role
    stage: Stage | None = None
    entries: list[dict[str, Any]] = Field(default_factory=list)
    action: Literal["paused", "failed"]
    reset_at: float | None = None
    # Why it paused: ``limit`` (a limit that will pass), ``credentials`` (every
    # reason is a connection that needs the person: a key the provider refused,
    # a sign-in that ended, a plan that expired) or ``spending`` (the approved
    # allowance could not take the call); empty for a failure.
    reason: str = ""
    ticket_id: str | None = None
    builder_id: str | None = None
    candidate_id: str | None = None
    round: int | None = None


class PricesPinned(AuditEvent):
    """The price table this run charges at (``runs/<run>/prices.json``):
    today's, or the one the run it continues pinned. ``differs`` says
    whether today's table would price the same models differently, so a
    change is visible and never applied to a run already under way."""

    EVENT = "prices_pinned"
    version: str
    checked: str
    sha256: str
    path: str
    taken_from: str
    models: list[str]
    unpriced: list[str] = Field(default_factory=list)
    current_sha256: str = ""
    differs: bool = False


class CallDispatched(AuditEvent):
    """A call (one role's conversation) was admitted and is starting: what it
    holds, which is its SDK ceiling plus one request beyond it, and why.
    Fsynced before the first request, so a run killed while the call runs
    still shows it. A dispatch with no ``call_charged`` is unresolved."""

    EVENT = "call_dispatched"
    call_id: str
    stage: Stage
    role: Role
    model: str
    ticket_id: str | None = None
    builder_id: str | None = None
    candidate_id: str | None = None
    round: int | None = None
    ceiling_usd: float
    overshoot_usd: float
    hold_usd: float
    basis: str
    prices_version: str = ""
    # The connection the call runs on and the chain place it took, for a call
    # made under a per-agent chain ("" / None otherwise).
    route: str = ""
    agent_id: str = ""
    entry_index: int | None = None


class CallCharged(AuditEvent):
    """A call ended and its hold was released: its calculated cost, from the
    token counts of each of its requests and the run's pinned prices."""

    EVENT = "call_charged"
    call_id: str
    stage: Stage
    role: Role
    calculated_usd: float
    tokens: int
    requests: int
    outcome: str
    stopped_at_ceiling: bool = False
    # The part of ``calculated_usd`` counted at a worst case (requests with no usage
    # report, or a model with no known price): held against the limit, not confirmed.
    unreported_usd: float = 0.0


class CallsNotAdmitted(AuditEvent):
    """Fewer parallel calls started than were wanted, because the allowance
    could not hold them all (a round's builders), and why."""

    EVENT = "calls_not_admitted"
    stage: Stage
    role: Role
    ticket_id: str | None = None
    round: int | None = None
    wanted: int
    admitted: int
    detail: str


class RoundAdmission(AuditEvent):
    """Before a round's builders: what the round is expected to cost, from
    what, and whether the working allowance left covers it."""

    EVENT = "round_admission"
    ticket_id: str
    round: int
    estimate_usd: float
    basis: str
    left_usd: float
    admitted: bool


class DeadlineExtended(AuditEvent):
    """More time was authorised for this run when it was resumed: the
    extension, and the time allowance it now has in total."""

    EVENT = "deadline_extended"
    origin_run_id: str
    extra_seconds: float
    total_seconds: float
    used_seconds: float
    by: str


class RequestBoundRaised(AuditEvent):
    """More model requests per call were given when this run was resumed
    (an agent of the run it continues stopped at its request bound): the
    bound it stopped at, what was added, the bound now and who chose it."""

    EVENT = "request_bound_raised"
    origin_run_id: str
    previous: int
    extra: int
    bound: int
    by: str


class BudgetAuthorisationApplied(AuditEvent):
    """This run continues a paused one with an approval it applied, once."""

    EVENT = "budget_authorisation_applied"
    approval_id: str
    origin_run_id: str
    checkpoint_id: str
    amount_usd: float
    envelope_usd: float
    working_usd: float


class InvestigationReport(AuditEvent):
    """An investigation's report, written from the recorded results."""

    EVENT = "investigation_report"
    ticket_id: str
    revision: str
    path: str
    stages: list[str]


class CandidateSelected(AuditEvent):
    """Which candidate goes on to the final checks, and on what basis:
    ``only_eligible`` (no choice to make), ``coordinator`` (its choice among
    eligible candidates) or ``tie_break`` (the coordinator named none of them;
    the smallest change wins, then the candidate id)."""

    EVENT = "candidate_selected"
    ticket_id: str
    round: int
    branch: str
    candidate_id: str
    basis: Literal["only_eligible", "coordinator", "tie_break", "fallback"]
    detail: str = ""


class CoordinatorConcern(AuditEvent):
    """A defect the coordinator named in an eligible candidate that the checks
    and reviews did not find. Recorded and shown with the candidate; it does
    not block, exclude or reorder anything."""

    EVENT = "coordinator_concern"
    ticket_id: str
    round: int
    branch: str
    candidate_id: str
    concern: str


class RepairBaseline(AuditEvent):
    """What every builder in the next round starts from. Not an approval: the
    baseline's work is rechecked as part of each new candidate. ``commit`` is
    the task base when no candidate was usable (``chosen_by`` ``task_base``),
    with the reason in ``detail``."""

    EVENT = "repair_baseline"
    ticket_id: str
    round: int
    branch: str
    candidate_id: str
    commit: str
    # ``gate``: the candidate the gate sent back (GateSentBack).
    chosen_by: Literal["coordinator", "fallback", "task_base", "gate"]
    detail: str = ""


class RevisionStarted(AuditEvent):
    """This run is a revision the person asked for with Request changes
    (harness.record.revision): of ``parent_run_id``'s selected candidate
    (``baseline``: candidate_id, branch, commit, tree, base), as revision
    ``revision`` (the original candidate is revision 1), with the person's
    ``feedback`` verbatim and the request that sent it. The revision plan it
    follows is ``revision_planned``. Nothing here approves anything."""

    EVENT = "revision_started"
    parent_run_id: str
    revision: int
    request_id: str
    feedback: str
    baseline: dict[str, Any]
    plan_sha256: str = ""
    session_id: str = ""


class RevisionPlanned(AuditEvent):
    """Haskap's revision plan this revision follows (RevisionPlanOut,
    checked by harness.record.revision.plan_problems), and the task it runs on
    (a revised version when the feedback changed what the task requires)."""

    EVENT = "revision_planned"
    revision: int
    plan: dict[str, Any]
    plan_sha256: str
    ticket_path: str = ""
    ticket_sha256: str = ""


class RevisionTestsUpdated(AuditEvent):
    """A revision's acceptance tests (harness.specialists.engine): the test
    engineer's tests of the candidate revised, with ``updated`` (the tests the
    revision plan named, or that check a criterion assessed again after the
    task changed) given to the test engineer to update and ``kept`` left as
    they were; ``added`` the new test files. ``rejected`` says why its update
    was refused and the earlier tests kept; ``commit`` is the tests used."""

    EVENT = "revision_tests_updated"
    ticket_id: str
    revision: int
    updated: list[str]
    kept: list[str]
    added: list[str] = []
    criteria: list[str] = []
    commit: str = ""
    rejected: str = ""


class RevisionBaseline(AuditEvent):
    """The revision's first round starts from this commit: the candidate the
    person reviewed, checked in the working copy by commit and tree before any
    builder starts (``verified``; ``detail`` says what was found)."""

    EVENT = "revision_baseline"
    revision: int
    candidate_id: str
    branch: str
    commit: str
    tree: str
    base: str
    verified: bool
    detail: str = ""


# The gate's efficacy requirement was waived for a branch, with the reason; written by
# harness.pipeline and harness.loop.engine.
class EfficacyExempted(AuditEvent):
    EVENT = "efficacy_exempted"
    ticket_id: str
    round: int
    branch: str
    # loop_measured: a loop's candidate whose effect Haskap measured instead
    # (the fixed evaluator or rubric failing before and passing on it, or the
    # task's named tests failing on the base): harness.loop.
    # report_loop: a report loop's research code (Computational research,
    # Reproduce a result), judged by its preregistered measurements and their
    # replication, not by a regression test.
    reason: Literal["already_failing", "no_suite_at_base", "approved_removal", "loop_measured",
                    "report_loop"]
    detail: str
    already_failing: list[str]
    base_ref: str
    # The branch's suite collected no tests and none are required of it (a
    # report loop's research code with no tests of its own): "no tests" there
    # is not a failure.
    tests_not_required: bool = False


class DependencyCheck(AuditEvent):
    """The dependency check's answer on the selected candidate: not only
    whether it approved, but what it said. ``specs``: each change as the
    manifest has it ("flask>=2.2 (requirements.txt)"); ``risk``, ``findings``
    and ``unknown_packages`` are the check's own answer (empty in older
    records, or when the stage gave only a yes or no).

    ``when``: ``gate``, on the selected candidate; ``baseline``,
    on a revision's repair baseline before the next round, so a refusal
    reaches its builders with the round's other findings. ``same_as_round``:
    not asked again; the answer the check gave in that round to the same
    dependency changes (it is shown only the changes), 0 when asked here."""

    EVENT = "dependency_check"
    ticket_id: str
    round: int
    branch: str
    changes: list[str]
    approved: bool
    candidate_id: str = ""
    specs: list[str] = []
    risk: str = ""
    findings: list[str] = []
    unknown_packages: list[str] = []
    # Caveats that do not block the change (residual
    # uncertainty, upgrade or compatibility notes); ``unknown_packages`` is
    # then only what it could not establish (its answer's ``unverified``).
    # Older records have none: there, everything was put in ``unknown_packages``.
    notes: list[str] = []
    when: Literal["gate", "baseline"] = "gate"
    same_as_round: int = 0
    # ``approved``; ``refused`` (a risk it showed); ``incomplete``
    # (it could not assess what ``unknown_packages`` names and showed no
    # risk: the check could not complete, not a refusal of the change); ""
    # in older records (``harness.ui.dependency_view.outcome_of`` reads them).
    outcome: Literal["", "approved", "refused", "incomplete"] = ""


class GateSentBack(AuditEvent):
    """The gate refused the selected candidate only on a check its builders
    can fix (the dependency check's refusal, or acceptance tests that failed
    on it: ``required_check:acceptance_criteria``), with rounds left: the run did
    not end; the refusal went back to the builders as the next round's
    revision. ``failures``: the gate's failed checks; ``findings``: what the
    check found, as it said it; ``instructions``: what the builders were
    given. The next round starts from this candidate (a repair baseline
    chosen by ``gate``). The last round's refusal still ends the run."""

    EVENT = "gate_sent_back"
    ticket_id: str
    round: int
    branch: str
    candidate_id: str = ""
    failures: list[str] = []
    findings: list[str] = []
    instructions: str = ""
    next_round: int = 0


# The gate's verdict on a branch: passed, the failed check names and every finding;
# written by harness.pipeline and harness.loop.judge.
class Gate(AuditEvent):
    EVENT = "gate"
    ticket_id: str
    round: int
    branch: str
    passed: bool
    failures: list[str]
    findings: list[dict[str, Any]]
    # False for a candidate with no code independent review (a CAD workflow's: its own CAD
    # Reviewer and Haskap's CAD check judge it), whose gate has no reviewer consensus. Such
    # a gate names the candidate it judged itself (commit and tree), as reviews otherwise do
    # (scrub_verified), so the post-run validation is bound to it.
    reviewed: bool = True
    commit: str = ""
    tree: str = ""


class Escalated(AuditEvent):
    """The run handed the ticket to a human. One shape for every reason."""

    EVENT = "escalated"
    ticket_id: str
    reason: Literal[
        "gate", "efficacy_could_not_run", "undecided", "no_valid_branch",
        "round_cap", "deadline", "context_overflow", "request_bound",
    ]
    detail: str
    rounds: int


# The escalation agent's summary of why a ticket escalated; written by harness.agents.sdk_stages.
class EscalationSummary(AuditEvent):
    EVENT = "escalation_summary"
    ticket_id: str
    reason: str
    text: str


# A ticket's final status and the rounds it used; written by harness.pipeline, harness.cli
# and harness.loop.engine.
class TicketOutcome(AuditEvent):
    EVENT = "ticket_outcome"
    ticket_id: str
    status: str
    rounds_used: int


class BlueprintCondition(AuditEvent):
    """A completion condition of the run's blueprint (harness.workflow.blueprints)
    checked by Haskap from the records: here, the helpers' contributions a
    delegated blueprint requires of its lead. ``met`` false is recorded and
    shown; the lead had one correction turn first (``corrected``).

    ``helpers``: one row per contributing helper ``{node, agent, profile,
    model, route, status, integrated}``."""

    EVENT = "blueprint_condition"
    ticket_id: str
    blueprint: str
    condition: Literal["delegated"] = "delegated"
    role: Role
    stage: Stage
    round: int = 0
    builder_id: str = ""
    required: int = 1
    met: bool
    corrected: bool = False
    helpers: list[dict[str, Any]] = Field(default_factory=list)
    detail: str = ""


# ------------------------------------------------- loops and run state
#
# The `loop` workflow (harness.loop.engine) and the context it supplies to its
# agents (harness.context). Additive: no field or meaning of an event above
# changed, so SCHEMA stays where it is. `agent` is the run's agent label as the
# graph shows it; `role` is a `Role` value as everywhere else.

LoopOutcomeKind = Literal["completed", "negative_result", "target_unmet",
                          "resources_exhausted", "external_blocker", "storage_limit_reached"]


class LoopStarted(AuditEvent):
    """A loop phase began: its approved specification (by sha256), its bounds
    and success guards, and the frozen scope (``loop/scope.json``)."""

    EVENT = "loop_started"
    ticket_id: str
    blueprint: str
    phase_index: int = 0
    spec_sha256: str
    bounds: dict[str, Any] = Field(default_factory=dict)
    success: list[str] = Field(default_factory=list)
    scope_sha256: str
    state_version: int


class LoopDecision(AuditEvent):
    """One recorded transition of the loop's state machine, written after the
    state version it produced (``state_version``). ``guard`` is the guard that
    held (``else`` for the fallback); ``progress`` what counted as progress
    since the last decision; ``by`` is ``owner`` only for an owner's raised
    bounds."""

    EVENT = "loop_decision"
    ticket_id: str
    blueprint: str
    iteration: int
    from_state: str
    to_state: str
    guard: str
    reason: str
    by: Literal["haskap", "owner"] = "haskap"
    progress: list[str] = Field(default_factory=list)
    inputs_fingerprint: str = ""
    bounds_left: dict[str, Any] = Field(default_factory=dict)
    state_version: int


class LoopOutcome(AuditEvent):
    """How a loop ended, one of five kinds, and the run status it maps to.
    ``best``: ``{candidate_id, commit, score, verified_by}`` of the best
    verified artifact, empty when there is none."""

    EVENT = "loop_outcome"
    ticket_id: str
    blueprint: str
    kind: LoopOutcomeKind
    status: str
    detail: str
    iterations: int
    best: dict[str, Any] = Field(default_factory=dict)
    state_version: int


class LoopHandoff(AuditEvent):
    """The boundary between two workflows of a composed plan
    (harness.loop.handoff), recorded before the later one starts:

    * ``handed``: what the earlier one handed on (``artifacts``: each with
      its type and the state it lands in), the candidate's identity and
      ``lineage`` (earlier candidate -> the later loop's first version), and
      what was carried (``carried``: requirement ids with the candidate that
      verified each there, constraint ids, evidence references);
    * ``stopped``: the earlier one did not complete with a verified artifact,
      so the later ones did not start (``reason``).

    ``defect`` (with ``stopped``): the earlier one completed, but Haskap could
    not carry what it handed (a Haskap defect, ``reason`` says what); the
    later ones did not start rather than start from the run's base.

    ``taken_up_from``: a resumed run rebuilding the hand-off its origin made
    at the same boundary (the earlier workflow is not run again)."""

    EVENT = "loop_handoff"
    ticket_id: str
    outcome: Literal["handed", "stopped"]
    from_blueprint: str
    from_phase: int = -1
    to_blueprint: str = ""
    to_phase: int = -1
    upstream_outcome: str = ""
    artifacts: list[dict[str, Any]] = Field(default_factory=list)
    candidate_id: str = ""
    commit: str = ""
    lineage: list[dict[str, Any]] = Field(default_factory=list)
    carried: dict[str, Any] = Field(default_factory=dict)
    not_started: list[str] = Field(default_factory=list)
    reason: str = ""
    words: str = ""
    sha256: str = ""
    taken_up_from: str = ""
    defect: bool = False


class StateCheckpoint(AuditEvent):
    """A run-state version written by the supervisor (``state/v<version>.json``)."""

    EVENT = "state_checkpoint"
    ticket_id: str
    version: int
    sha256: str
    path: str
    reason: Literal["transition", "session_change", "before_handoff", "pause", "limit",
                    "stop", "milestone", "start", "resume"]
    agent: str = ""
    conversation_id: str = ""


class LedgerVerified(AuditEvent):
    """A work-ledger item's status changed. ``by`` is who established it
    (``haskap:tests|measure|records|citations`` or ``evaluator:<agent>@<model>``;
    a worker only ever ``proposed``); ``evidence`` are ``rec:`` references.
    ``carried``: a composed plan's earlier loop showed every part
    it can and the rest is due at the final loop's verdict (``due``: parts,
    the loop, the reason; harness.loop.carry)."""

    EVENT = "ledger_verified"
    ticket_id: str
    requirement_id: str
    status: Literal["verified", "failed", "proposed", "reopened", "unresolved_reported", "waived",
                    "carried"]
    by: str
    evidence: list[str] = Field(default_factory=list)
    commit: str = ""
    iteration: int
    state_version: int
    due: dict[str, Any] = Field(default_factory=dict)


LedgerDetector = Literal["premature_completion", "placeholder", "scope_change", "unsupported_claim",
                         "repeat_no_change", "rubric_unmet", "constraint_lost",
                         # Haskap has no record that can show a required item
                         # (harness.loop.detectors.evidence_gap): never a repair.
                         "evidence_gap",
                         # harness.loop.blocks: a review whose witness
                         # reproduced, and a failed gate check or required test.
                         # Earlier records filed both as unsupported_claim.
                         "review_finding", "check_failed",
                         # harness.loop.dep_handoff: a package the
                         # handed candidate relied on, declared nowhere in its
                         # tree; a declared one that resolves to another version.
                         "hidden_dependency", "dependency_drift",
                         # dep_set.problems: its dependency files
                         # cannot be rebuilt from (unreadable, contradictory).
                         "dependency_files"]


class LedgerFinding(AuditEvent):
    """A failure-mode detector's finding (harness.loop.detectors), from records only."""

    EVENT = "ledger_finding"
    ticket_id: str
    finding_id: str
    detector: LedgerDetector
    requirement_ids: list[str] = Field(default_factory=list)
    detail: str
    refs: list[str] = Field(default_factory=list)
    blocking: bool
    agent: str = ""
    iteration: int


class RepairRequested(AuditEvent):
    """A worker was sent back with exactly the unmet items and their findings."""

    EVENT = "repair_requested"
    ticket_id: str
    iteration: int
    attempt: int
    requirement_ids: list[str] = Field(default_factory=list)
    finding_ids: list[str] = Field(default_factory=list)
    agent: str


class StallDiagnosed(AuditEvent):
    """Why progress stopped, from recorded signals in a fixed order, and what
    Haskap did about it within the approved workflow."""

    EVENT = "stall_diagnosed"
    ticket_id: str
    iteration: int
    cause: Literal["missing_context", "tool_defect", "environment", "quota", "strategy", "model_output",
                   "final_checks"]
    signals: list[str] = Field(default_factory=list)
    action: str


class Measurement(AuditEvent):
    """One protected-command run on an artifact in a fresh sandbox copy
    (harness.loop.measure). ``raw_ref`` points at ``loop/measurements/<id>/``;
    ``protected_sha256`` is the protected manifest it ran under."""

    EVENT = "measurement"
    ticket_id: str
    measurement_id: str
    # The last three: Fix a bug (harness.loop.repair).
    purpose: Literal["baseline", "candidate", "replication", "analysis", "verification",
                     "reproduction", "regression", "suite"]
    candidate_id: str = ""
    commit: str
    command_id: str
    protected_sha256: str
    seed: int | None = None
    env_sha256: str
    metrics: dict[str, float] = Field(default_factory=dict)
    exit_code: int
    seconds: float
    raw_ref: str
    exploratory: bool = False
    rerun_of: str = ""


class ContextSupplied(AuditEvent):
    """What Haskap gave an agent as its working context (``loop/briefs/<sha>.txt``).
    ``included``: ``{requirements, constraints, refs}``."""

    EVENT = "context_supplied"
    ticket_id: str
    agent: str
    role: Role
    conversation_id: str
    kind: Literal["brief", "handoff", "resume", "reanchor", "helper"]
    brief_sha256: str
    state_version: int
    included: dict[str, Any] = Field(default_factory=dict)
    chars: int
    # The commit of the artifact the call was shown (a read-only snapshot of
    # it was its workspace); "" when it worked on the base or its own copy.
    commit: str = ""


class ContextCondensed(AuditEvent):
    """A runtime (or Haskap's own masking) condensed an agent's context.
    ``pre_tokens`` only when the runtime reported it."""

    EVENT = "context_condensed"
    ticket_id: str
    agent: str
    role: Role
    conversation_id: str
    runtime: str
    trigger: Literal["auto", "manual", "haskap_masking"]
    pre_tokens: int | None = None
    observed_by: Literal["runtime_event", "haskap"]


class SessionContinued(AuditEvent):
    """An agent continued in a new session from a checkpoint; ``checks`` are
    the continuity checks ``[{name, ok, detail}]``."""

    EVENT = "session_continued"
    ticket_id: str
    agent: str
    role: Role
    from_conversation: str
    to_conversation: str
    from_thread: str = ""
    to_thread: str = ""
    reason: Literal["milestone", "revision", "context_threshold", "thread_lost", "model_change"]
    checkpoint_version: int
    validated: bool
    checks: list[dict[str, Any]] = Field(default_factory=list)


class ContextRestored(AuditEvent):
    """A resumed run took up its origin's run state after the continuity checks."""

    EVENT = "context_restored"
    ticket_id: str
    origin_run_id: str
    state_version: int
    validated: bool
    checks: list[dict[str, Any]] = Field(default_factory=list)


class HandoffSupplied(AuditEvent):
    """The next model on an agent's chain received the brief plus the previous
    model's own (labelled, unverified) account."""

    EVENT = "handoff_supplied"
    ticket_id: str
    agent: str
    role: Role
    from_model: str
    from_route: str
    to_model: str
    to_route: str
    brief_sha256: str
    state_version: int
    conversation_id: str
    validated: bool
    checks: list[dict[str, Any]] = Field(default_factory=list)


class ContextUsage(AuditEvent):
    """An agent call's context size: runtime-reported, an estimate from what
    Haskap supplied, or unavailable. Never request counts or quota."""

    EVENT = "context_usage"
    ticket_id: str
    agent: str
    role: Role
    conversation_id: str
    runtime: str
    measured_by: Literal["runtime", "estimate", "unavailable"]
    last_input_tokens: int | None = None
    context_window: int | None = None
    window_source: Literal["runtime", "catalogue", "none"]
    supplied_chars: int
    compactions: int = 0


class OperationAmbiguous(AuditEvent):
    """An interrupted operation whose effect is not known: an agent's tool
    call, or one of Haskap's journalled operations (``op_id``)."""

    EVENT = "operation_ambiguous"
    ticket_id: str
    kind: Literal["tool_call", "haskap_op"]
    op_id: str = ""
    tool_call_id: str = ""
    tool: str
    detail: str
    resolution: Literal["effect_found", "effect_absent", "redone_idempotent", "told_agent"]
    agent: str = ""


class LoopTargetSet(AuditEvent):
    """A relative target (``target_ratio`` times better than the baseline)
    fixed as a number from the measured baseline, before any candidate was
    scored; it does not change afterwards."""

    EVENT = "loop_target_set"
    ticket_id: str
    metric: str
    direction: Literal["min", "max"]
    ratio: float
    baseline: float
    target: float
    measurement_ids: list[str] = Field(default_factory=list)


LOOP_EVENTS: tuple[type[AuditEvent], ...] = (
    LoopStarted, LoopDecision, LoopOutcome, LoopHandoff, StateCheckpoint, LedgerVerified,
    LedgerFinding,
    RepairRequested, StallDiagnosed, Measurement, ContextSupplied, ContextCondensed,
    SessionContinued, ContextRestored, HandoffSupplied, ContextUsage, OperationAmbiguous,
    LoopTargetSet,
)


# ---------------------------------------------------------------- registry

EVENTS: dict[str, type[AuditEvent]] = {
    cls.EVENT: cls
    for cls in (
        RunStart, RunResumed, ResumeTakeUp, WorkingCopy, NewerBaseAdopted, SpecSessionLinked, StageSkipped,
        RoleStarted, RoleEnded, TicketSource, CheckStarted, CheckEnded,
        Plan, RequirementChanges, RecordAccessRestored, ClaimRefused, Approaches, RunEnd, RunInterrupted, RunFailed,
        BudgetExceeded,
        ContextOverflow,
        Archived, ArchiveRefused, ArchiveFailed, PostrunFailed, PostrunResult, WorktreesRemoved,
        RunPython, RunPythonInstall, RunPythonChanged, RunPythonSuperseded,
        ResolvedRoutes, SteeringApplied, DelegationRequested, DelegationAdmitted, DelegationRefused,
        DelegationRouted, DelegationFinished, DelegationIntegrated, DelegationHalted, DelegationCheckpoint,
        ResearchCharged,
        SpecStart, SpecRefused, SpecNoTicket, SpecTicket, SpecPaused, ProjectContextSupplied,
        GitDraftStart,
        TicketValidated, TicketRejected, RoundStart, BuilderDropped, Masking,
        CommitFailed, Build, BuildAbstained, ScrubVerified, CandidateTakenUp, TreeMismatch,
        ReviewerSubstituted,
        BlindnessRefusal, ReviewFailed, ReviewInvalid, Verdict, EvidenceRerun, Consensus,
        Synthesis, SelectionRefused,
        CandidateStatuses, CandidateSelected, RepairBaseline, CoordinatorConcern,
        RevisionStarted, RevisionPlanned, RevisionBaseline, RevisionTestsUpdated,
        SpecialistChecked, AcceptanceTests, AcceptanceTestsSentBack, AcceptanceTestsRun, AcceptanceTestsRepaired, AppLaunch, AppReadiness,
        Completeness,
        InvestigationReport,
        BudgetCheckpoint, BudgetAuthorisationApplied, RequestBoundRaised,
        PricesPinned, CallDispatched, CallCharged, CallsNotAdmitted, RoundAdmission,
        PlanCall, AccountWait, BillingRoutes, BillingTransition, ChainTransition, ChainExhausted,
        DeadlineExtended,
        EfficacyExempted,
        DependencyCheck, GateSentBack, Gate, Escalated, EscalationSummary, TicketOutcome,
        IncompleteRecordDiscarded, BlueprintCondition,
    )
}
EVENTS.update({cls.EVENT: cls for cls in LOOP_EVENTS})


# ---------------------------------------------------------------- documentation

class DocumentationRule(AuditEvent):
    """The documentation rule evaluated on one build's change
    (harness.specialists.documentation.rule): whether the Documentation role
    applies to it, and why. Written for every committed build of a run whose
    team has the role, whether it applies or not."""

    EVENT = "documentation_rule"
    ticket_id: str
    round: int
    candidate_id: str = ""
    builder_id: str = ""
    rule: str
    applies: bool
    # Each clause that holds: {clause, detail, files}.
    reasons: list[dict] = Field(default_factory=list)
    # What it was evaluated on: the base and the files the change touched.
    base_ref: str = ""
    files: list[str] = Field(default_factory=list)
    # Why it does not apply, in words, when it does not.
    detail: str = ""


class DocumentationUpdate(AuditEvent):
    """What the Documentation role did for one build: who did it (the model
    and connection that answered), the Markdown files taken into the
    candidate, Haskap's own link and reference check of them, and its
    account. ``outcome``: updated, unchanged, refused (it changed a file that
    is not Markdown: nothing was taken), failed (no answer), taken_up (its
    finished work, in the commit the run being resumed made, is used)."""

    EVENT = "documentation_update"
    ticket_id: str
    round: int
    candidate_id: str = ""
    builder_id: str = ""
    outcome: Literal["updated", "unchanged", "refused", "failed", "taken_up"]
    model: str = ""
    route: str = ""
    family: str = ""
    files: list[str] = Field(default_factory=list)
    refused_files: list[str] = Field(default_factory=list)
    # Haskap's mechanical check of the Markdown files it changed:
    # {checked, broken: [{file, line, target, why}]} for relative links and
    # {checked, missing: [...]} for file references.
    links: dict = Field(default_factory=dict)
    references: dict = Field(default_factory=dict)
    # Its own account (DocumentationOut), as it gave it.
    account: dict = Field(default_factory=dict)
    # Whether it was given its one turn to correct broken links or references
    # (or safe examples that failed), and what Haskap's checks had found
    # broken then ({file, line, target, why}; an example's with check "example").
    corrected: bool = False
    sent_back: list[dict] = Field(default_factory=list)
    # The commands and examples in the Markdown it changed, as Haskap found,
    # classified and ran them (harness.specialists.doc_examples):
    # {found, executed, passed, failed, unavailable, not_executed,
    # not_executed_by_class, code_blocks, items: [{file, line, kind, text,
    # class, reason, result, exit_code, excerpt, not_executed}], how,
    # output_compared: false}. Empty: none checked (an earlier record, or no
    # answer to check).
    examples: dict = Field(default_factory=dict)
    # Markdown it wrote is written to the STE100 baseline; never verified
    # against the official rules and dictionary (Haskap cannot check that).
    style: str = "written to the ASD-STE100 baseline; not checked against the official rules"
    inputs_sha: str = ""
    detail: str = ""


class AuthoringCheck(AuditEvent):
    """Haskap's mechanical, advisory check of the authoring policy on one
    candidate (harness.decide.authoring): each new or changed Python file's
    header, and the importers a header names. Advice only: it changes no
    candidate's standing."""

    EVENT = "authoring_check"
    ticket_id: str
    round: int
    candidate_id: str = ""
    checked: list[str] = Field(default_factory=list)
    findings: list[dict] = Field(default_factory=list)
    advisory: bool = True


EVENTS.update({cls.EVENT: cls for cls in (DocumentationRule, DocumentationUpdate, AuthoringCheck)})


# ---------------------------------------------------------------- resume and hand-offs

class SearchConnectionChanged(AuditEvent):
    """The person chose another search connection when resuming this run
    (harness.research.search_switch): from and to (connection ids and plain
    names; "" is each agent's own subscription search), who, when and why,
    and for a paid route the fresh approval of its cap (``approval``: {usd,
    searches, by}). Searches recorded before keep the connection they were
    made on; this run's new searches use ``to_connection``."""

    EVENT = "search_connection_changed"
    from_connection: str = ""
    from_name: str = ""
    to_connection: str
    to_name: str = ""
    by: str
    reason: str = ""
    at: str = ""
    paid: bool = False
    approval: dict[str, Any] | None = None
    origin_run_id: str = ""


class DependencySet(AuditEvent):
    """A tree's dependency set as Haskap read it (harness.runtime.dep_set):
    its manifests and lockfiles by digest (``manifests``: {path: sha256};
    ``sha256`` over them), the lockfile it was installed from (``lock``),
    the names it declares, and what the environment it was built or checked
    in holds (``installed``: {name: version}). ``undeclared``: installed
    there beyond the run's own environment and declared nowhere in the tree
    (a dependency that works by accident). ``point``: build (each build's
    candidate) or handoff (the tree handed to a later workflow)."""

    EVENT = "dependency_set"
    ticket_id: str = ""
    point: Literal["build", "handoff"]
    round: int = 0
    candidate_id: str = ""
    commit: str = ""
    manifests: dict[str, str] = Field(default_factory=dict)
    sha256: str = ""
    lock: str = ""
    declared: list[str] = Field(default_factory=list)
    installed: dict[str, str] = Field(default_factory=dict)
    undeclared: list[str] = Field(default_factory=list)
    environment: dict[str, Any] = Field(default_factory=dict)
    # What of its files cannot be rebuilt from (dep_set.problems).
    problems: list[str] = Field(default_factory=list)


class DependencyHandoff(AuditEvent):
    """A later workflow's environment, reconstructed from the handed tree's
    manifests and lockfiles on the run's own environment (never copied from
    the earlier workflow's), compared with what the handed candidate was
    built and verified with (harness.loop.dep_handoff): ``hidden`` (installed
    for it upstream, declared nowhere, so missing here: a hidden dependency),
    ``drift`` (another version here: ``name a->b``), ``missing`` (declared,
    not installed here), and the install's ``outcome``."""

    EVENT = "dependency_handoff"
    ticket_id: str = ""
    from_blueprint: str
    to_blueprint: str
    to_phase: int = -1
    candidate_id: str = ""
    commit: str = ""
    upstream: dict[str, Any] = Field(default_factory=dict)
    reconstructed: dict[str, Any] = Field(default_factory=dict)
    outcome: str = ""
    hidden: list[str] = Field(default_factory=list)
    drift: list[str] = Field(default_factory=list)
    missing: list[str] = Field(default_factory=list)
    words: str = ""
    # The handed tree's dependency files that cannot be rebuilt from.
    problems: list[str] = Field(default_factory=list)


EVENTS.update({cls.EVENT: cls for cls in (SearchConnectionChanged, DependencySet,
                                          DependencyHandoff)})


# ---------------------------------------------------------------- resume plan and request limit

class ResumePlanApproved(AuditEvent):
    """A resumed run's approved work plan (harness.record.work_plan), recorded
    before anything is sent: each planned call's decision (take_up,
    take_up_then_continue, ask_again, new) and why, the estimate of its
    requests (an estimate, from the per-call bounds), the run's request limit
    and who approved it. ``plan_sha256`` is the plan's digest; ``shown_sha256``
    the one the person saw, when the page sent it (they must agree, or the
    resume does not start). ``extra``: calls a person approved beyond the
    plan ("Approve the larger resume")."""

    EVENT = "resume_plan_approved"
    origin_run_id: str
    plan_sha256: str
    shown_sha256: str = ""
    items: list[dict[str, Any]] = Field(default_factory=list)
    estimate: dict[str, Any] = Field(default_factory=dict)
    rest_open: bool = False
    request_limit: int | None = None
    limit_by: str = ""
    approved_by: str = ""
    extra: list[dict[str, Any]] = Field(default_factory=list)


class RequestLimitPaused(AuditEvent):
    """The run paused before sending (harness.subscription.request_limit):
    ``reason`` "limit": its model-request limit was used; "outside": a call
    the approved resume plan does not hold was about to be sent. ``detail`` is
    the plain sentence said to the person. ``used`` and ``reserved`` are the
    counts at the pause; calls running then may settle more after it, so pages
    show the run's count from its request ledger instead."""

    EVENT = "request_limit_paused"
    reason: Literal["limit", "outside"]
    detail: str
    agent: str = ""                    # the call's role name, as the plan words it
    round: int | None = None
    used: int = 0
    # Reserved by calls running then (not used yet; may come back unused).
    reserved: int = 0
    limit: int | None = None
    plan_sha256: str = ""


class RequestLimitSet(AuditEvent):
    """The run's model-request limit, before anything is sent
    (harness.subscription.request_budget): every run has one. ``by`` is
    "default" (``basis`` says how it was reached: the workflow's own upper
    bound within the ceiling, a resume plan's upper estimate, or what is left
    of the task's budget), "you" (given for this run, at or below the
    default), "you (Approve the larger budget)" (above it: the person's own
    approval, ``approved_larger``) or the larger-resume approval. ``default``
    is what the run would have had; ``lineage_used`` what the runs it
    continues used before it."""

    EVENT = "request_limit_set"
    limit: int
    by: str = "default"
    kind: str = "new"                  # new | plan | rest
    default: int | None = None
    derived: int | None = None
    ceiling: int | None = None
    lineage_used: int = 0
    basis: str = ""
    approved_larger: bool = False
    # What the run (a resume: the rest of its work) is expected to
    # use, and its worst case (every loop to its bound); None when unknown.
    expected: int | None = None
    worst_case: int | None = None


EVENTS.update({cls.EVENT: cls for cls in (ResumePlanApproved, RequestLimitPaused,
                                          RequestLimitSet)})


# ---------------------------------------------------------------- run control

class ControlReattached(AuditEvent):
    """A Haskap window that did not start this run took control of its
    running process (``harness.runtime.run_control``): the window that held it
    had ended, so Stop works from this one. Written by the UI, never by the
    run; nothing else in the record changes."""

    EVENT = "control_reattached"
    pid: int
    # The window that started the run, or held it last, as it described itself.
    previous_controller: int | None = None


class RunOrphaned(AuditEvent):
    """The run's own process, identified by pid, start time, boot and token,
    is gone and wrote no ``run_end``: it was killed, crashed, or its machine
    restarted. Written by the UI once it saw that; what the run finished is
    kept and Resume continues it."""

    EVENT = "run_orphaned"
    pid: int
    # "stop_escalated" when a stop had to kill it after its grace period.
    reason: str = ""


EVENTS.update({cls.EVENT: cls for cls in (ControlReattached, RunOrphaned)})


class ApprovalModeApplied(AuditEvent):
    """The owner's approval mode (Settings, Approval: harness.runtime.approval_settings)
    applied to the run once its checks had finished, written by the UI (harness.ui
    .approval_mode): the mode in force then, the run's risk tier, whether every one of
    Haskap's checks passed, and what it decided: "approved" (approved for the person,
    nothing published) or "asked" (left for the person, with why)."""

    EVENT = "approval_mode_applied"
    mode: Literal["ask", "auto_checks", "full_auto"]
    decision: Literal["approved", "asked"]
    risk_tier: Literal["R0", "R1", "R2", "R3"]
    checks_passed: bool
    reason: str
    candidate_commit: str = ""


EVENTS.update({ApprovalModeApplied.EVENT: ApprovalModeApplied})


# ------------------------------------------------------------------ catalog entries

class AdapterStarted(AuditEvent):
    """A catalog entry (harness.entries) started in its own jail for a loop state: which
    entry, which entry point, at which pinned upstream commit, on which connection and
    model, and the proxy grant its model requests go out on (proxy.jsonl rows with this
    ``grant_id`` are its). For a skill pack, the host agent entry it ran on and that
    host's pin (``host``, ``host_commit``; "" otherwise). For an entry that held a second
    connection, ``connections``: each connection (the run's own first), its model, its
    grant and the agent that used it ({"connection", "model", "grant_id", "agent"}); []
    otherwise."""

    EVENT = "adapter_started"
    ticket_id: str
    state: str
    entry_id: str
    entry_point: str
    commit: str
    connection: str
    model: str
    grant_id: str
    host: str = ""
    host_commit: str = ""
    connections: list[dict[str, str]] = Field(default_factory=list)


class AdapterControl(AuditEvent):
    """A person's or Haskap's control of a running entry: paused, resumed, or stopped
    (with why); or a connection its jail's allow-list gate refused (gate_refused: the
    target and why); or what the run noted of its way out and limits as it ran (its
    requests counted by Haskap's meter, its memory, the hosts and public web pages it
    reached and the web limit, its browser's limit and approvals, the hosts its run's inputs
    named that its way out allowed: hosts_allowed; the version a self-updating program
    updated itself to: self_update, written only by runs of earlier versions; its model cache checked before it
    started and what it kept after, a file that changed deleted and downloaded again:
    model_cache, harness.entries.entry_cache), each with ``reason`` in words; or a hold
    at one of its own steps' boundaries (step_boundary: the step it
    finished, in ``reason``) for Haskap or the person to step in (harness.entries.steering)."""

    EVENT = "adapter_control"
    ticket_id: str
    state: str
    entry_id: str
    control: Literal["pause", "resume", "stop", "gate_refused", "requests_counted",
                     "memory_limit", "memory_used", "hosts_reached", "web_reached",
                     "web_limit", "browser_limit", "browser_approval", "browser_answer",
                     "step_boundary", "spending_cap", "hosts_allowed", "self_update",
                     "grant_isolation", "model_cache",
                     # What the run notes of its accounts' keys and passwords (put in, or
                     # withheld and why), its servers and ports (exposed, inbound, a local
                     # server, a live preview that cannot be served), its containers, stacks,
                     # agent jails and Linux VM, and its optional data and environments.
                     "account_key", "account_keys", "wire_withheld", "presigned_left",
                     "exposed_port", "exposed_connection", "inbound", "inbound_connection",
                     "inbound_unavailable", "local_server", "preview_unavailable",
                     "container_created", "container_started", "container_removed",
                     "container_image", "container_oom", "container_exec_refused",
                     "container_daemon_started", "container_daemon_stopped",
                     "stack_started", "stack_step", "stack_stopped", "stack_egress",
                     "stack_service_exited", "stack_code_refused", "stack_tool_refused",
                     "agent_jail_started", "agent_jail_exited", "linux_vm", "vm_install",
                     "optional_data", "environment"]
    reason: str = ""
    grant_id: str


class AdapterFinished(AuditEvent):
    """How a catalog entry's run ended and what it produced: each output by name and
    artifact kind, where it is kept (relative to the run directory) and its sha256, and
    the problems found checking them. Its grant is revoked by then."""

    EVENT = "adapter_finished"
    ticket_id: str
    state: str
    entry_id: str
    entry_point: str
    status: Literal["completed", "failed", "stopped"]
    detail: str = ""
    outputs: list[dict[str, str]] = Field(default_factory=list)
    problems: list[str] = Field(default_factory=list)
    grant_id: str


class AdapterGrantRevoked(AuditEvent):
    """A proxy grant of a catalog entry's run was revoked (harness.runtime.proxy
    ProxyState.revoke_grant): the grant (its proxy.jsonl rows carry this ``grant_id``), the
    entry whose run held it, the role the proxy records its requests under
    (``grant_role``: "entry:<id>", or the safety check's), and what it was for (``use``: the
    entry's model requests, its second connection's, one safety check of a command it ran,
    its web searches through Haskap's search service (harness.entries.search_service), or
    one request of a result's review by another model family, harness.checks.review, whose ``entry_id`` names the check node); how many requests the proxy carried on it (requests
    refused because it had already ended are not counted); and why it ended: the entry
    finished, was stopped or failed (for a safety check: finished when its request was
    answered, failed otherwise), or the grant had expired (its keep-alive lapsed) before it
    was revoked. An entry's grants are revoked before its adapter_finished. Runs recorded
    before this event existed have none, and are read as they are."""

    EVENT = "adapter_grant_revoked"
    ticket_id: str
    state: str
    entry_id: str
    grant_id: str
    grant_role: str
    use: Literal["model", "second_connection", "tool_route", "safety_check", "review", "search",
                 "explanation"]
    requests: int
    reason: Literal["finished", "stopped", "failed", "expired"]


class AdapterSignal(AuditEvent):
    """What a running entry did that only its run can see, for the run's live signals
    (harness.entries.signals): a file it wrote, changed or removed in its outputs or its
    working copy (``signal`` file: ``path`` as outputs/<path> or workspace/<path>,
    ``change`` added | changed | removed, its ``size`` and, for text, the lines added and
    removed); one of the project's own log lines its manifest maps to a step (``signal``
    log: ``text``); or a tool call its adapter sees (``signal`` tool: ``tool`` and ``text``,
    what it was called with, shortened). Model requests, command checks, searches and pages
    are in their own records (proxy.jsonl, risk-checks.jsonl, searches.jsonl,
    browser.jsonl), never copied here."""

    EVENT = "adapter_signal"
    ticket_id: str
    state: str
    entry_id: str
    signal: Literal["file", "log", "tool"]
    path: str = ""
    change: Literal["", "added", "changed", "removed"] = ""
    size: int = 0
    lines_added: int = 0
    lines_removed: int = 0
    text: str = ""
    tool: str = ""


class AdapterSteering(AuditEvent):
    """A steering note reached a running entry (harness.entries.steering): the note
    (``note_id``), its ``text`` as it was given, who wrote it (``by``: the person, or
    Haskap), when (``posted``), and what carried it: ``via`` proxy, added to the model request
    ``request_id`` (proxy.jsonl's row of that id says so too) on grant ``grant_id``, or ``via``
    hook, given by its ``point`` (an inside injection point, its PreToolUse hook) before the
    command it was about to run; or ``via`` session, given by its ``point`` as a user turn of
    its own session (Claude Code's stream-json input, on its own sign-in)."""

    EVENT = "adapter_steering"
    ticket_id: str
    state: str
    entry_id: str
    note_id: str
    text: str
    by: Literal["person", "haskap"]
    posted: str = ""
    via: Literal["proxy", "hook", "session"]
    request_id: str = ""
    grant_id: str = ""
    point: str = ""


class AdapterQuestion(AuditEvent):
    """A running entry asked the person a question with its tool (harness.entries
    .ask_person), the run held while it waited: the question (``question_id``, its text and
    its ``choices``' labels), and how it stood: ``asked``; ``answered``, with the person's
    ``answer`` as given back to the entry (``choice``: the index of the choice taken, or None
    for words of their own) and who answered (``by``); ``unanswered``, when its time ran out;
    or ``withdrawn``, when the run ended or the entry stopped waiting first (``why``)."""

    EVENT = "adapter_question"
    ticket_id: str
    state: str
    entry_id: str
    question_id: str
    status: Literal["asked", "answered", "unanswered", "withdrawn"]
    question: str
    choices: list[str] = Field(default_factory=list)
    answer: str = ""
    choice: int | None = None
    by: str = ""
    why: str = ""
    grant_id: str = ""


EVENTS.update({cls.EVENT: cls for cls in (AdapterStarted, AdapterControl, AdapterFinished,
                                          AdapterGrantRevoked, AdapterSignal,
                                          AdapterSteering, AdapterQuestion)})


# ------------------------------------------------------------------ the LangGraph host

class HostStarted(AuditEvent):
    """A host workflow (harness.host) began, or was resumed (``resumed``), on LangGraph:
    which workflow (its name and the sha256 of its canonical JSON), where it starts, the
    bound on its total node runs and the checkpoint thread it keeps its state under."""

    EVENT = "host_started"
    workflow: str
    workflow_sha256: str
    start: str
    max_steps: int
    nodes: int
    thread_id: str
    resumed: bool = False


class HostStep(AuditEvent):
    """One node of a host workflow ran (or was taken up from the journal, ``taken_up``):
    its type, which visit of it this was, how it ended (``status``), the outcome its edges
    were chosen on, the node it went to next (``next``: "" when the run halted there), and
    its outputs (kind, path relative to the run directory, sha256)."""

    EVENT = "host_step"
    node: str
    node_type: Literal["entry", "agent", "extracted", "person", "check", "end"]
    visit: int
    status: str
    outcome: str
    detail: str = ""
    # detail as a saying (harness.ui.words.saying), when Haskap said it (a refused start): the
    # run page shows it in the person's language; detail stays its English.
    detail_say: dict | None = None
    next: str = ""
    taken_up: bool = False
    outputs: list[dict[str, str]] = Field(default_factory=list)


class HostExtracted(AuditEvent):
    """An extracted agent (harness.host.extracted) is about to run as host node ``node``
    (its ``visit``): the catalog entry it was extracted from and its id, the spec file and
    its sha256, the upstream repository, commit, tag and licence, whether anything was
    modified and where its prompts come from ("extracted, unmodified"), its fidelity
    result, and the sha256 of each file staged into its jail (the reference executor's and
    the spec). Its run's adapter_* events follow."""

    EVENT = "host_extracted"
    node: str
    visit: int
    entry_id: str
    agent: str
    spec: str
    spec_sha256: str
    repo: str
    commit: str
    tag: str = ""
    licence: str
    modified: bool = False
    prompts: str
    fidelity: str = ""
    staged: dict[str, str] = Field(default_factory=dict)


class HostSkillsOffered(AuditEvent):
    """Host agent node ``node`` (its ``visit``), run as ``agent``, is about to be offered the
    skills an earlier step wrote into the run's working copy that it names (``named``:
    names, or a name's beginning and "*"), copied read-only by Haskap
    (harness.host.workspace_skills): each skill offered ({"name", "kind": skill (a SKILL.md
    folder) or command (a command's Markdown, offered as a skill), "source": where it was in
    the working copy}), each file copied ({"skill", "path" (in the copies' folder), "source",
    "sha256" of the copy offered, "source_sha256" of what it was made from}), and what was
    in those skills' folders and not offered (``left_out``: settings, hooks, scripts,
    links...). Its run's adapter_* events follow."""

    EVENT = "host_skills_offered"
    node: str
    visit: int
    agent: str
    named: list[str]
    skills: list[dict[str, str]]
    files: list[dict[str, str]]
    left_out: list[str] = Field(default_factory=list)


class HostPaused(AuditEvent):
    """A host workflow stopped at a safe point with its state kept: waiting for a person's
    decision at ``node`` (``reason`` person, with the question), paused by the owner
    between nodes (``reason`` owner), before a step its allowance could not admit
    (``reason`` budget, with why in ``question``: raise the allowance and resume), or before
    a step whose machine is gone or no longer fits it (``reason`` machine, with why and where
    else it could run in ``question``: resume it there)."""

    EVENT = "host_paused"
    node: str
    reason: Literal["person", "owner", "budget", "machine"]
    question: str = ""


class HostEnded(AuditEvent):
    """How a host workflow ended (a loop outcome kind), why, and how many node runs it took."""

    EVENT = "host_ended"
    kind: LoopOutcomeKind
    detail: str
    steps: int


class HostApplied(AuditEvent):
    """An approved code change of a host workflow put into the person's repository as a
    branch (``branch`` at ``commit``, whose tree is ``tree``; the working tree and the
    checked-out branch untouched), after Haskap's checks of exactly that change passed;
    ``by`` is who approved it (the person, or the approval mode)."""

    EVENT = "host_applied"
    node: str
    repo: str
    branch: str
    commit: str
    tree: str
    base: str
    by: str
    repeated: bool = False


class HostResultCheck(AuditEvent):
    """One of Haskap's general checks of a result ran at host check node ``node`` (its
    ``visit``), or an entry ran as a check there (harness.checks): ``check`` is which (the
    review by another model family, the quote check of a report, an entry's findings, the
    re-measuring of a measured result); ``status`` how it ended (passed, failed, blocked by
    the reviewer, or not_reviewed when no model of another family was connected);
    ``detail`` in plain words; ``model`` the reviewer ("" for none); ``items`` what it found
    (each finding, quote not found, or measurement), at most 100."""

    EVENT = "host_result_check"
    node: str
    visit: int
    check: Literal["review", "quotes", "findings", "measure"]
    status: Literal["passed", "failed", "blocked", "not_reviewed"]
    detail: str = ""
    model: str = ""
    items: list[dict[str, str]] = Field(default_factory=list)


class HostExplained(AuditEvent):
    """The person asked "Explain this" of a host run that needed them (harness.host.needs_you):
    the level asked for (short, detailed, for a beginner), the model that answered on the
    run's connection ("" when none could), and whether it did (``status``: explained, or
    failed with ``detail`` saying why)."""

    EVENT = "host_explained"
    level: str
    status: Literal["explained", "failed"]
    model: str = ""
    detail: str = ""


class HostModifiers(AuditEvent):
    """The modifiers a host run was started with (harness.host.modifiers): how this run goes,
    never part of the saved workflow. Each is {"kind", "scope" (run | step), "step" (the
    node it is for, "" for the whole run), "settings" (its settings as JSON text), "words"
    (what it does, in words)}; ``by`` is who attached them (Haskap, from the person's
    answers, or the person)."""

    EVENT = "host_modifiers"
    modifiers: list[dict[str, str]]
    by: str = "haskap"


class HostStepMoved(AuditEvent):
    """Host node ``node`` (its ``visit``, entry ``entry``) was declined by its model under the
    model's own safety rules (harness.host.refusals): ``from_model`` declined it, ``to_model``
    is the connected provider of another model family it was moved to for this one step ("" when
    none was connected and the step stopped); ``how`` it was seen (stop_reason, policy or
    words), ``reason`` in plain words, and ``words``, what Haskap said in the run's Chat. The
    run's later steps keep their own model."""

    EVENT = "host_step_moved"
    node: str
    visit: int
    entry: str = ""
    from_model: str
    to_model: str = ""
    reason: str = ""
    how: str = ""
    words: str = ""


EVENTS.update({cls.EVENT: cls for cls in (HostStarted, HostStep, HostPaused, HostEnded,
                                          HostApplied, HostExtracted, HostSkillsOffered,
                                          HostResultCheck, HostExplained, HostModifiers,
                                          HostStepMoved)})


class HostPublished(AuditEvent):
    """One publishing step the person asked for on a host run's approved change
    (harness.host.publish), done: ``action`` push (the final ``commit`` on ``branch`` of
    GitHub repository ``repo``), open_pr (pull request ``number`` at ``url``), mark_ready
    or merge (with its ``method``). Never written by an approval mode."""

    EVENT = "host_published"
    action: Literal["push", "open_pr", "mark_ready", "merge"]
    repo: str
    branch: str
    commit: str
    number: int = 0
    url: str = ""
    method: str = ""


EVENTS.update({HostPublished.EVENT: HostPublished})

# A record the registry cannot account for (an unknown name, a missing field, a field this
# version does not have). Raised, never defaulted: a log this version cannot read is
# reported as such, not read wrong.
class UnreadableEvent(ValueError):
    pass


# Parses one audit.jsonl record back into its event class (run_id and event are dropped).
# Returns: The event.
# Errors: UnreadableEvent for an unknown event name or a record that does not match its class.
def parse(record: dict[str, Any]) -> AuditEvent:
    name = record.get("event")
    cls = EVENTS.get(str(name))
    if cls is None:
        raise UnreadableEvent(f"unknown audit event {name!r}")
    body = {k: v for k, v in record.items() if k not in ("run_id", "event")}
    try:
        return cls(**body)
    except (TypeError, ValueError) as exc:
        raise UnreadableEvent(
            f"audit event {name!r} does not match its declared shape: {exc}"
        ) from exc


# Returns: The schema_version of a log's first record, or None for an empty log.
def schema_of(records: list[dict[str, Any]]) -> int | None:
    return records[0].get("schema_version") if records else None


# Parses every record of a log, in order.
# Inputs: headless_schema reads a log that has no run_start (the negative-control runner
#   drives run_ticket directly) under a schema known from elsewhere (the archive marker).
# Returns: The typed events; [] for no records.
# Errors: UnreadableEvent when the first record is not run_start or spec_start (without
#   headless_schema), the schema is not SCHEMA (a log an unsupported development version
#   made: never converted), or any record fails parse.
def parse_all(records: list[dict[str, Any]], *,
              headless_schema: int | None = None) -> list[AuditEvent]:
    if not records:
        return []
    head = records[0]
    if head.get("event") not in (RunStart.EVENT, SpecStart.EVENT):
        if headless_schema is None:
            raise UnreadableEvent(
                f"audit log opens with {head.get('event')!r}, not run_start or "
                "spec_start; this is not a log this version wrote"
            )
        head = {"schema_version": headless_schema}
    found = head.get("schema_version")
    if found != SCHEMA:
        raise UnreadableEvent(
            f"made by an unsupported development version of Haskap (schema {found!r}; this "
            f"version reads schema {SCHEMA})"
        )
    return [parse(r) for r in records]
