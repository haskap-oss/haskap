# harness/record/events.py
# Purpose: Declares the shape of every event the audit log can carry, and parses records back into events.
# Used by: harness.host.{apply,checks,cli,graph,needs_you,publish,workflow}, harness.entries.step,
#   harness.checks.candidate, harness.context.project_sources, harness.install,
#   harness.record.audit, harness.runtime.{confine,confine_check,
#   sandbox}, harness.subscription.{policy,request_limit}, harness.ui.{conversation_list,server}.
# AuditLog.record takes one of these classes, never a bare name and keyword arguments.
# One event name is one class, the class is the schema, and harness.runtime.typed refuses a
# record that does not fit it (extra fields are forbidden), so every writer writes the same
# shape.
# Conventions for every event: `ts` is when the thing happened (it defaults to now; an
# event about something that finished earlier is built with that time); one name per
# concept (`ticket_id`, `candidate_id` for the opaque label, `builder_id`, `role` as a
# Role, `stage` as a Stage, `ticket_path`); a fact lives in one event, joined to others by
# (ticket_id, round, candidate_id, role); nothing derivable is stored.
# SCHEMA is the version of this vocabulary, written into `run_start` and the archive
# marker; parse_all refuses a log with another version. Deterministic: the domain
# types only.

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, ClassVar, Literal

from harness.models import (
    EvidenceOutcome,
    EvidenceRecord,
    Exposure,
    Role,
    Stage,
    TestChangeAnalysis,
)
from harness.runtime.typed import BaseModel, ConfigDict, Field

# Bumped when a field is renamed, removed, or changes meaning. A reader that
# finds another number stops (parse_all): a log of another schema was made by
# an unsupported development version, and it is not read or converted.
#
# 8: the old run engine's events and run_start's fields for it are gone; run_start keeps
#    the objective, ticket, configuration, mode, lineage, digests and features.
SCHEMA = 8


# Returns: The current time in UTC (the default `ts`).
def _utcnow() -> datetime:
    return datetime.now(UTC)


# Base of every event: frozen, extra fields forbidden, `EVENT` is the name on disk.
class AuditEvent(BaseModel):
    """Base of every event. ``EVENT`` is the name on disk."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    EVENT: ClassVar[str]

    ts: datetime = Field(default_factory=_utcnow)

    # Returns: The line as written: ts, run_id and event first, then the fields (JSON mode).
    def to_record(self, run_id: str) -> dict[str, Any]:
        body = self.model_dump(mode="json")
        ts = body.pop("ts")
        return {"ts": ts, "run_id": run_id, "event": self.EVENT, **body}


# --------------------------------------------------------------------- run


# The first record of a run's audit log (a host run's: harness.host.cli): the schema version,
# the objective and ticket, the configuration and mode, the lineage (resumed_from, root_run),
# the digests of the ticket and the workflow it ran, and its in-run behaviours.
class RunStart(AuditEvent):
    EVENT = "run_start"
    schema_version: int = SCHEMA
    objective: str
    ticket_path: str
    config: str
    # Which mode the run used (harness.config: `balanced` is the committed
    # configuration with no overlay, DEFAULT_MODE).
    mode: str = "balanced"
    # Empty on a fresh run; the origin's id on a resumed one.
    resumed_from: str
    # The first run of its lineage: its own id,
    # or the root of the run it resumes.
    root_run: str = ""
    # sha256 of the ticket file the run started from ("" for none).
    ticket_sha256: str = ""
    # sha256 of the workflow the run executed (a host run's: harness.host.workflow.sha256).
    workflow_sha256: str = ""
    # The in-run behaviours it runs with (a host run's: harness.host.cli.HOST_FEATURES).
    features: list[str] = Field(default_factory=list)


# The Landlock ABI the agents' confinement needs (harness.install, harness.runtime.sandbox):
# ABI 6 adds signal and socket scoping to the filesystem rules.
MIN_CONFINEMENT = 6


class IncompleteRecordDiscarded(AuditEvent):
    """A process restarted on this log found a line its predecessor never
    finished writing, and cut it: it was never a record, and appending after
    it would have buried it mid-file."""
    EVENT = "incomplete_record_discarded"
    bytes: int


class StageSkipped(AuditEvent):
    """A stage that legitimately did not run, and why.

    Silence is what a dead mechanism looks like, so a conditional stage has to
    say so. ``ticket_id`` is empty and ``round`` zero for a skip outside a round.
    """

    EVENT = "stage_skipped"
    stage: Stage
    role: Role
    condition: str
    ticket_id: str = ""
    round: int = 0


# ------------------------------------------------------------------ ticket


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
    findings: list[str] = Field(default_factory=list)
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
    # when the role ran without a tracer.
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
    # The review contract (as on harness.models.ReviewVerdict). `retry_reasons`:
    # why this slot's first answer was rejected; non-empty means this is the
    # retry, and the rejected answer is in `review_invalid`. `invalid`: why
    # this answer fails too; set only on a pass, which is then incomplete.
    retry_reasons: list[str] = Field(default_factory=list)
    invalid: list[str] = Field(default_factory=list)
    # Lost protection the ticket's approved requirement changes excuse, moved
    # out of `test_changes_lost` by the orchestrator.
    test_changes_approved: list[str] = Field(default_factory=list)
    # Approved tests whose loss the approval could not excuse, with why.
    approval_not_applied: list[str] = Field(default_factory=list)
    # The acceptance criteria the reviewer says it verified (its account).
    criteria_verified: list[str] = Field(default_factory=list)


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
    # approve.
    foreign: list[Role] = Field(default_factory=list)


class DependencyCheck(AuditEvent):
    """The dependency check's answer on the selected candidate: not only
    whether it approved, but what it said. ``specs``: each change as the
    manifest has it ("flask>=2.2 (requirements.txt)"); ``risk``, ``findings``
    and ``unknown_packages`` are the check's own answer (empty when the stage
    gave only a yes or no).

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
    specs: list[str] = Field(default_factory=list)
    risk: str = ""
    findings: list[str] = Field(default_factory=list)
    unknown_packages: list[str] = Field(default_factory=list)
    # Caveats that do not block the change (residual
    # uncertainty, upgrade or compatibility notes); ``unknown_packages`` is
    # then only what it could not establish (its answer's ``unverified``).
    notes: list[str] = Field(default_factory=list)
    when: Literal["gate", "baseline"] = "gate"
    same_as_round: int = 0
    # ``approved``; ``refused`` (a risk it showed); ``incomplete``
    # (it could not assess what ``unknown_packages`` names and showed no
    # risk: the check could not complete, not a refusal of the change); ""
    # when not given.
    outcome: Literal["", "approved", "refused", "incomplete"] = ""


# The gate's verdict on a branch: passed, the failed check names and every finding.
class Gate(AuditEvent):
    EVENT = "gate"
    ticket_id: str
    round: int
    branch: str
    passed: bool
    failures: list[str]
    findings: list[dict[str, Any]]
    # False for a candidate with no code independent review, whose gate has no reviewer
    # consensus. Such
    # a gate names the candidate it judged itself (commit and tree), as reviews otherwise do
    # (scrub_verified), so the post-run validation is bound to it.
    reviewed: bool = True
    commit: str = ""
    tree: str = ""


# How a run ends (a host run's end node, harness.host.workflow).
LoopOutcomeKind = Literal["completed", "negative_result", "target_unmet",
                          "resources_exhausted", "external_blocker", "storage_limit_reached"]


# ---------------------------------------------------------------- registry

EVENTS: dict[str, type[AuditEvent]] = {
    cls.EVENT: cls
    for cls in (
        RunStart, StageSkipped, Verdict, Consensus, DependencyCheck, Gate,
        IncompleteRecordDiscarded,
    )
}


# ---------------------------------------------------------------- approval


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
    otherwise. ``other_models``: the other models of the run's connection that it was set to
    work with too (a reviewer's, a helper's, one to fall back to), so that what it did is not
    said to be ``model``'s alone."""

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
    other_models: list[str] = Field(default_factory=list)


class AdapterControl(AuditEvent):
    """A person's or Haskap's control of a running entry: paused, resumed, or stopped
    (with why); or a connection its jail's allow-list gate refused (gate_refused: the
    target and why); or what the run noted of its way out and limits as it ran (its
    requests counted by Haskap's meter, its memory, the hosts and public web pages it
    reached and the web limit, its browser's limit and approvals, the hosts its run's inputs
    named that its way out allowed: hosts_allowed; its model cache checked before it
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
                     "step_boundary", "spending_cap", "hosts_allowed",
                     "grant_isolation", "model_cache",
                     # What the run notes of its accounts' keys and passwords (put in, or
                     # withheld and why), its servers and ports (exposed, inbound, a local
                     # server, a live preview that cannot be served), its containers, stacks,
                     # agent jails and Linux VM, and its optional data and environments.
                     "account_key", "account_keys", "wire_withheld", "presigned_left",
                     "exposed_port", "exposed_connection", "inbound", "inbound_connection",
                     "inbound_unavailable", "links_not_sent", "local_server", "preview_unavailable",
                     "container_created", "container_started", "container_removed",
                     "container_image", "container_oom", "container_exec_refused",
                     "container_daemon_started", "container_daemon_stopped",
                     "stack_started", "stack_step", "stack_stopped", "stack_egress",
                     "stack_service_exited", "stack_code_refused", "stack_tool_refused",
                     "agent_jail_started", "agent_jail_exited", "linux_vm", "vm_install",
                     # It runs on this Mac or Windows PC in a version not checked there yet.
                     "unchecked_version",
                     "optional_data", "environment",
                     # It waits for its turn on a plan as many steps as the person allows work
                     # on (``reason``: the plan), or its turn came.
                     "plan_place", "plan_place_taken"]
    reason: str = ""
    grant_id: str


class AdapterFinished(AuditEvent):
    """How a catalog entry's run ended and what it produced: each output by name and
    artifact kind, where it is kept (relative to the run directory) and its sha256, and
    the problems found checking them, and what its agent said as it ended, in its own words.
    Its grant is revoked by then. ``cause``: why it did not complete, where Haskap knows it for
    certain and not from what the run said of itself ("" otherwise): stopped (by the person, or at a
    limit they set), limit (a usage limit, or the most model requests it may make), key (its
    connection's key or sign-in was refused), network (the provider could not be reached or had an
    outage), not_offered (the connection does not serve its model), memory (it took more than it
    may), not_started (it could not be started, or what it left could not be looked at) or entry
    (its adapter could not read what it left)."""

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
    said: str = ""
    cause: Literal["", "stopped", "limit", "key", "network", "not_offered", "memory", "not_started",
                   "entry"] = ""


class AdapterGrantRevoked(AuditEvent):
    """A proxy grant of a catalog entry's run was revoked (harness.runtime.proxy
    ProxyState.revoke_grant): the grant (its proxy.jsonl rows carry this ``grant_id``), the
    entry whose run held it, the role the proxy records its requests under
    (``grant_role``: "entry:<id>", or the safety check's), and what it was for (``use``: the
    entry's model requests, its second connection's, one safety check of a command it ran,
    its web searches through Haskap's search service (harness.entries.search_service), one
    small request reading a step's final answer (harness.host.answer_reader), or
    one request of a result's review by another model family, harness.checks.review, whose ``entry_id`` names the check node); how many requests the proxy carried on it (requests
    refused because it had already ended are not counted); and why it ended: the entry
    finished, was stopped or failed (for a safety check: finished when its request was
    answered, failed otherwise), or the grant had expired (its keep-alive lapsed) before it
    was revoked. An entry's grants are revoked before its adapter_finished."""

    EVENT = "adapter_grant_revoked"
    ticket_id: str
    state: str
    entry_id: str
    grant_id: str
    grant_role: str
    use: Literal["model", "second_connection", "tool_route", "safety_check", "review", "search",
                 "explanation", "answer_check"]
    requests: int
    reason: Literal["finished", "stopped", "failed", "expired"]


class AdapterSignal(AuditEvent):
    """What a running entry did that only its run can see, for the run's live signals
    (harness.entries.signals): a file it wrote, changed or removed in its outputs or its
    working copy (``signal`` file: ``path`` as outputs/<path> or workspace/<path>,
    ``change`` added | changed | removed, its ``size`` and, for text, the lines added and
    removed); one of the project's own log lines its manifest maps to a step (``signal``
    log: ``text``); or a tool call its adapter sees (``signal`` tool: ``tool`` and ``text``,
    what it was called with, shortened); or its host agent saying, with its tool starting_step,
    that it begins one of its own steps (``signal`` step: ``step``). Model requests, command checks, searches and pages
    are in their own records (proxy.jsonl, risk-checks.jsonl, searches.jsonl,
    browser.jsonl), never copied here."""

    EVENT = "adapter_signal"
    ticket_id: str
    state: str
    entry_id: str
    signal: Literal["file", "log", "tool", "step"]
    path: str = ""
    change: Literal["", "added", "changed", "removed"] = ""
    size: int = 0
    lines_added: int = 0
    lines_removed: int = 0
    text: str = ""
    tool: str = ""
    step: str = ""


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


class AdapterCannot(AuditEvent):
    """A running entry's agent said, with its tool cannot_do_this (harness.entries.ask_person),
    that it cannot or will not do the work: ``reason`` (project: it will not use the project it
    was told to use; work; missing: a tool, access or a sign-in; safety; other), and in its own
    words, which are untrusted data, ``why``, what is ``done`` and what is ``left``. What Haskap
    then does is recorded as host_step_moved."""

    EVENT = "adapter_cannot"
    ticket_id: str
    state: str
    entry_id: str
    reason: Literal["project", "work", "missing", "safety", "other"]
    why: str = ""
    done: str = ""
    left: str = ""


EVENTS.update({cls.EVENT: cls for cls in (AdapterStarted, AdapterControl, AdapterFinished, AdapterGrantRevoked, AdapterSignal, AdapterSteering, AdapterQuestion, AdapterCannot)})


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
    node_type: Literal["entry", "agent", "extracted", "routes", "person", "check", "end"]
    visit: int
    status: str
    outcome: str
    detail: str = ""
    # detail as a saying (harness.ui.words.saying), when Haskap said it (a refused start): the
    # run page shows it in the person's language; detail stays its English.
    detail_say: dict | None = None
    # Said by Haskap alone, when a refused start was to go on with a session of a project that has none: where that
    # project may have been before (harness.entries.project_names.was_at).
    moved_from: str = ""
    next: str = ""
    taken_up: bool = False
    outputs: list[dict[str, str]] = Field(default_factory=list)


class HostRoute(AuditEvent):
    """What happened to route ``route`` of routes node ``node`` (its ``visit``), which runs at
    the same time as the node's others: it started on ``machine`` ("" for this computer), waits
    there for the room the other steps on it take (waiting), has used its share of the run's
    spending limit and waits for what another route leaves (share), ended
    completed or failed (``detail``: why), or was brought into the run's working copy (merged:
    the ``files`` it changed; conflict: the ``conflicts`` it and another route both changed).
    Once all are in, the project's tests pass (tests_passed), or fail since this one was brought in
    (tests_failed, ``detail``: what fails), and pass again (tests_mended) or not (tests_left) after
    an agent's turn.
    With ``lead`` (its name), ``node`` is an agent that leads a team and ``route`` a member of it
    (harness.host.lead): started on the task in ``detail``, or stopped.
    With ``race``, ``node`` is a step two agents try at the same time and ``route`` one of the two
    attempts (harness.host.race); HostRace says which one's change went on."""

    EVENT = "host_route"
    node: str
    visit: int
    route: str
    title: str = ""
    status: Literal["started", "waiting", "share", "completed", "failed", "stopped", "merged",
                    "conflict", "tests_passed", "tests_failed", "tests_mended", "tests_left"]
    lead: str = ""
    race: bool = False
    machine: str = ""
    detail: str = ""
    files: list[str] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)


class HostRace(AuditEvent):
    """How the two attempts at step ``node`` (its ``visit``) ended (harness.host.race): the
    ``winner`` whose change went on ("try1" or "try2"; "" when both failed), what decided it
    (``by``: only the other did not finish, checks one passed and the other did not, same they
    made the same change, compared a reviewer's comparison by model ``reviewer``, person, own
    nothing could tell them apart, so the step's own agent's), why, as sayings and in English,
    and each attempt: its id, name, entry, model, status, detail, files and checks."""

    EVENT = "host_race"
    node: str
    visit: int
    winner: str = ""
    by: Literal["only", "checks", "same", "compared", "person", "own", "none"]
    why: str = ""
    say: list[dict] = Field(default_factory=list)
    reviewer: str = ""
    attempts: list[dict] = Field(default_factory=list)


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
    (``reason`` budget, with why in ``question``: raise the allowance and resume), before
    a step whose machine is gone or no longer fits it (``reason`` machine, with why and where
    else it could run in ``question``: resume it there), or after a step, for Haskap's change to
    the plan (``reason`` plan: harness.host.live_driving)."""

    EVENT = "host_paused"
    node: str
    reason: Literal["person", "owner", "budget", "machine", "plan"]
    question: str = ""


class HostEnded(AuditEvent):
    """How a host workflow ended (a loop outcome kind), why, and how many node runs it took."""

    EVENT = "host_ended"
    kind: LoopOutcomeKind
    detail: str
    steps: int


class HostWentBack(AuditEvent):
    """This run was made by going back to a step of another one (harness.host.go_back): run
    ``from_run`` as it was when step ``node``'s ``visit`` began, told ``note`` and on ``model``
    when the person gave them, or (``take``: "try1" or "try2") with the other of the two attempts
    at that step taken instead (harness.host.race). Every record before this one was carried over from that run, and
    its spending with it (``spent_usd``): counted there already. ``kept`` names each step taken
    as it was ("<step>-<visit>"), ``again`` the steps done again, ``left_out`` the folders of
    its working copy that could not be put back and start empty."""

    EVENT = "host_went_back"
    from_run: str
    node: str
    visit: int
    note: str = ""
    model: str = ""
    take: str = ""
    kept: list[str] = Field(default_factory=list)
    again: list[str] = Field(default_factory=list)
    left_out: list[str] = Field(default_factory=list)
    spent_usd: float = 0.0


class HostApplied(AuditEvent):
    """An approved code change of a host workflow put into the person's repository as a
    branch (``branch`` at ``commit``, whose tree is ``tree``; the working tree and the
    checked-out branch untouched), after Haskap's checks of exactly that change passed;
    ``by`` is who approved it (the person, or the approval mode); ``checked`` the commit the
    checks were of, when an older Haskap made it and the same files were then put into commits
    of the person's own."""

    EVENT = "host_applied"
    node: str
    repo: str
    branch: str
    commit: str
    tree: str
    base: str
    by: str
    repeated: bool = False
    checked: str = ""


class HostResultCheck(AuditEvent):
    """One of Haskap's general checks of a result ran at host check node ``node`` (its
    ``visit``), or an entry ran as a check there (harness.checks): ``check`` is which (the
    review by another model family, the quote check of a report, an entry's findings, the
    re-measuring of a measured result); ``status`` how it ended (passed, failed, blocked by
    the reviewer, or not_reviewed when no model of another family was connected);
    ``detail`` in plain words (``detail_say``: its saying, for the person's language, where it
    has one); ``model`` the reviewer ("" for none); ``items`` what it found
    (each finding, quote not found, or measurement), at most 100."""

    EVENT = "host_result_check"
    node: str
    visit: int
    check: Literal["review", "quotes", "findings", "measure"]
    status: Literal["passed", "failed", "blocked", "not_reviewed"]
    detail: str = ""
    detail_say: dict | None = None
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
    """Host node ``node`` (its ``visit``, entry ``entry``) was not done by its model
    (harness.host.subcycle): ``from_model`` did not do it, ``to_model`` is the one it was given to
    for this one step ("" when the person was asked or the step ended); ``kind`` why (project, work,
    missing, safety, other or limit), ``how`` it was seen (stop_reason, policy, words, agent, read,
    records, provider, start or person), ``reason`` in plain words; ``act`` what was done (moved,
    asked, fixed, another_way, skipped, stopped, or picked: the person gave the step to ``to_model`` while
    the run was not going); ``words`` what Haskap said in the run's Chat, and
    ``say`` the same as its saying; ``kept`` the run's folder with what the first model had changed.
    The run's later steps keep their own model."""

    EVENT = "host_step_moved"
    node: str
    visit: int
    entry: str = ""
    from_model: str
    to_model: str = ""
    reason: str = ""
    how: str = ""
    words: str = ""
    say: dict | None = None
    kind: str = "safety"
    act: str = ""
    kept: str = ""


class HostAnswerRead(AuditEvent):
    """The final answer of host node ``node`` was read by a small model, because the run's records
    left it unclear whether the step was done (harness.host.answer_reader): ``model`` read it, given
    the ``facts``, and chose ``answer`` of its closed list ("" for no reading, and ``why``)."""

    EVENT = "host_answer_read"
    node: str
    visit: int
    model: str = ""
    answer: str = ""
    facts: str = ""
    why: str = ""


EVENTS.update({cls.EVENT: cls for cls in (HostStarted, HostStep, HostPaused, HostEnded, HostWentBack, HostApplied, HostExtracted, HostSkillsOffered, HostResultCheck, HostExplained, HostModifiers, HostStepMoved, HostAnswerRead, HostRoute, HostRace)})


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


# Parses every record of a log, in order.
# Returns: The typed events; [] for no records.
# Errors: UnreadableEvent when the first record is not run_start, the schema is not SCHEMA (a
#   log an unsupported development version made: never converted), or any record fails parse.
def parse_all(records: list[dict[str, Any]]) -> list[AuditEvent]:
    if not records:
        return []
    head = records[0]
    if head.get("event") != RunStart.EVENT:
        raise UnreadableEvent(f"audit log opens with {head.get('event')!r}, not run_start; this "
                              "is not a log this version wrote")
    found = head.get("schema_version")
    if found != SCHEMA:
        raise UnreadableEvent(
            f"made by an unsupported development version of Haskap (schema {found!r}; this "
            f"version reads schema {SCHEMA})"
        )
    return [parse(r) for r in records]
