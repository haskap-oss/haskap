# harness/models.py
# Purpose: Domain types of the pipeline: roles, tickets, builds, review packets, verdicts and gate results.
# Used by: harness.cli, harness.pipeline, harness.agents.sdk_stages, harness.loop.engine, harness.ui.reader and 43 other modules.
#
# The types carry a policy guarantee, not just data: ReviewPacket is the only
# channel by which work reaches a reviewer, and is defined so that attribution
# cannot ride along (frozen, extra fields forbidden). See harness.review.blind
# for the topology that depends on it.
#
# Most of these are pydantic models, and Role and Verdict are enums used in
# them: their class docstrings and field descriptions are their JSON schema
# text and stay as they are. Comments above each class say what it is for.

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


# Returns: The current time, timezone-aware UTC.
def _utcnow() -> datetime:
    return datetime.now(UTC)


# Every agent slot in the pipeline.
# The gate is code and has no role.
class Role(str, Enum):
    """Every agent slot in the pipeline. The gate is deliberately absent: it is
    plain code and never routed to a model."""

    # Talks to a human and produces a ticket. Deliberately first: everything
    # else in this enum acts on a ticket, and this is the only role that makes
    # one from a conversation.
    SPEC = "spec"
    PLANNER = "planner"
    RND_COMPARE = "rnd_compare"
    BUILDER = "builder"
    DEPENDENCY_CHECK = "dependency_check"
    SECURITY_REVIEWER = "security_reviewer"
    ARCHITECTURE_REVIEWER = "architecture_reviewer"
    SYNTHESIZER = "synthesizer"
    ESCALATION = "escalation"
    RISK_CHECKER = "risk_checker"
    # Specialists from the agent library (harness/catalog). Each runs only when
    # a run's validated definition puts it in the team; their instructions
    # are their profiles'.
    TEST_ENGINEER = "test_engineer"
    BROWSER_ACCEPTANCE = "browser_acceptance"
    VISUAL_INSPECTOR = "visual_inspector"
    # Scores an artifact against criteria Haskap protects (a rubric, a
    # preregistration, claims under reproduction), from another model family
    # than the artifact's producers. It reads and answers; Haskap applies the
    # thresholds (harness.loop).
    EVALUATOR = "evaluator"
    # Keeps the project's Markdown documentation true to the candidate it is
    # given: it runs after a builder, in its own copy of the
    # candidate, only when the documentation rule holds for the change
    # (harness.specialists.documentation), and only the Markdown files it
    # changes are taken back. Its model family counts as one of the
    # candidate's authors for reviewer independence.
    DOCUMENTATION = "documentation"
    # A delegated helper (harness.delegation): part of another role's work,
    # asked for by that role and admitted by the harness, with the asking
    # role's permissions and never more. Its answer goes to the role that
    # asked; it decides nothing.
    HELPER = "helper"


REVIEWER_ROLES: frozenset[Role] = frozenset(
    {Role.SECURITY_REVIEWER, Role.ARCHITECTURE_REVIEWER}
)

# Roles that must never touch a filesystem: they reason over text they were
# handed and nothing else. Each gets `finish` and no file, shell or repository
# tool; only the run's extras when given (delegate, web tools, run_records:
# harness.agents.roles).
#
# Reviewers are deliberately NOT here. They get a shell inside a sanitized
# snapshot (no .git, no branch name, no author) so they can run
# the suite and write the test a block has to carry. Denying them tools while
# the schema demands reproducible evidence would leave them able only to
# fabricate it.
#
# Role.SPEC is not here either: it reads the repository, because a ticket
# written about code nobody looked at is a ticket a human had to write by hand.
# It gets the file editor, restricted to `view` by the guard (see READ_ONLY_ROLES).
#
# Defined here rather than beside the agent builder so the post-run invariants,
# which may not import the SDK, check the same set the builder applies: every
# role outside it holds tools, runs under the path guard, and must leave hook
# records.
TOOL_LESS_ROLES: frozenset[Role] = frozenset(
    {Role.SYNTHESIZER, Role.DEPENDENCY_CHECK, Role.ESCALATION, Role.RISK_CHECKER}
)

# Roles whose tools are the browser of harness.specialists.browser, the web
# tools when the run allows them, and `finish`: no shell, no file editor, no
# repository.
BROWSER_ROLES: frozenset[Role] = frozenset({Role.BROWSER_ACCEPTANCE})

SPECIALIST_ROLES: frozenset[Role] = frozenset(
    {Role.TEST_ENGINEER, Role.BROWSER_ACCEPTANCE, Role.VISUAL_INSPECTOR, Role.DOCUMENTATION})
# Roles whose tools may change Markdown files (*.md) and nothing else: the
# path guard refuses any other write (HARNESS_DOCS_ONLY), and Haskap takes
# only the Markdown files back from its copy (harness.specialists.documentation).
DOCS_ONLY_ROLES: frozenset[Role] = frozenset({Role.DOCUMENTATION})
TOOL_ROLES: frozenset[Role] = frozenset(Role) - TOOL_LESS_ROLES

# Roles that may read their sandbox and do nothing else. `view` is the only
# FileEditorTool command the guard allows them, and they get no terminal and
# no task tracker (besides the editor: the archive reader, and the run's
# extras such as Research's web tools: harness.agents.roles).
#
# The planner is here for the reason SPEC is, with more force because it
# cannot ask: a ticket about code nobody looked at is a guess, and a planner
# with a shell and no repository would wander the machine looking for one.
# It reads the working copy, view-only, sandboxed to it.
#
# The evaluator reads the artifact it judges and changes nothing: a score it
# could improve by editing what it scores would not be a score.
#
# Research is read-only too. Its blueprint has it investigate "the task in
# the repository" and name the files each approach rests on, which needs a
# file tool on every route (Claude Code included). It reads the working copy,
# view-only, sandboxed to it, like the planner.
READ_ONLY_ROLES: frozenset[Role] = frozenset({Role.SPEC, Role.PLANNER, Role.EVALUATOR,
                                              Role.RND_COMPARE})


# The phases of a run, in the order they happen. One vocabulary: this is what
# a span's `stage`, a `stage_skipped` event, a budget ceiling and a proxy grant
# all mean by "stage", so the spans and the audit log cannot disagree about
# the name of the same phase.
#
# Only phases that produce a span or a skip. The gate is not here because it is
# code, not a call; evidence re-runs are subprocesses, recorded as their own
# audit event.
Stage = Literal[
    "spec", "plan", "compare", "build", "review", "dependency_check",
    "synthesize", "escalate",
    # Specialist stages, each with a threshold that is a share of the run's.
    "test_design", "acceptance", "inspection",
    # The evaluator's calls in a loop workflow (harness.loop).
    "evaluate",
    # The Documentation role's calls, after a builder.
    "document",
    # Drafting a selected candidate's commit message and pull request text, after the run
    # (harness.github.drafts), in its own record.
    "git_drafting",
    # Designer drafting an agent's text from a person's notes (harness.workflow.drafting),
    # in its own record.
    "designer_drafting",
]


# An existing test whose requirement the ticket makes obsolete, approved per
# test id at Start.
class RequirementChange(BaseModel):
    """An existing test whose requirement the ticket makes obsolete.

    Declared in the ticket file (`## Requirement changes`), approved per test
    id by the person starting the run, and bound to that file's sha256. See
    harness.decide.requirement_changes.
    """

    model_config = ConfigDict(frozen=True)

    test_id: str
    old: str
    # The requirement that replaces it, or REMOVED_REQUIREMENT when the
    # behaviour is being taken away.
    new: str

    # Returns: True when the requirement is being removed (new is
    #   REMOVED_REQUIREMENT).
    @property
    def removal(self) -> bool:
        return self.new.strip().lower() == REMOVED_REQUIREMENT


REMOVED_REQUIREMENT = "removed"


# A loop ticket's fixed evaluator.
class EvaluatorSpec(BaseModel):
    """A fixed evaluator (``## Evaluator`` in a ticket): the command Haskap runs
    on each artifact, the metric it reports in ``metrics.json`` and which way is
    better, an optional target and noise floor, how many repeats, the files it
    reads (protected) and the correctness tests a candidate must pass first.

    The target is absolute (``target``: the metric's value to reach) or relative
    to the baseline Haskap measures (``target_ratio``: how many times better,
    so 5 with direction min is baseline / 5, with max baseline x 5); Haskap fixes
    a relative target once the baseline is measured, before any candidate is
    scored. With neither, a verified improvement beyond the baseline's noise
    completes the loop, and the outcome says no target was set."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    command: str
    metric: str
    direction: Literal["min", "max"] = "min"
    target: float | None = None
    target_ratio: float | None = Field(default=None, gt=1.0)
    min_delta: float = 0.0
    repeats: int = Field(default=5, ge=1, le=20)
    files: tuple[str, ...] = ()
    tests: tuple[str, ...] = ()

    # Errors: Raises ValueError when both target and target_ratio are given.
    # Returns: self.
    @model_validator(mode="after")
    def _one_target(self) -> EvaluatorSpec:
        if self.target is not None and self.target_ratio is not None:
            raise ValueError("give a target or a target_ratio, not both")
        return self


VerifyBy = Literal["tests", "measure", "cad_check", "records:protected", "records:scope",
                   "records:dependencies", "records:delegation", "records:review",
                   "records:replication", "records:cad_review", "review_only"]
# The scopes a kind of evidence takes: the whole test suite (tests: suite, its
# target, shown by Haskap's own suite run); a review of the final candidate or of
# each milestone's; no new dependency at all, or only ones the dependency
# check approved.
VERIFY_SCOPES: dict[str, tuple[str, ...]] = {"tests": ("suite",),
                                             "records:review": ("final", "each_milestone"),
                                             "records:dependencies": ("none", "approved")}


# How one acceptance criterion is shown met.
class CriterionCheck(BaseModel):
    """How one acceptance criterion is shown met, stated with the task (the
    planner sets it; ``## Criteria evidence`` in the ticket file):
    ``verify_by`` the kind of evidence, ``scope`` where it has one
    (``VERIFY_SCOPES``), ``paths`` the protected inputs it is about, ``metric``
    the evaluator's metric it is about. Haskap reads only that evidence for it
    (harness.decide.completeness), and refuses at Start a plan that cannot
    produce it (harness.decide.criteria_plan). A criterion with several parts
    (``Only README.md changes; greet.py stays unchanged``) has one entry per
    part, by the same id: every part is required, and a part met alone never
    shows the criterion met."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    verify_by: VerifyBy
    scope: str = ""
    paths: tuple[str, ...] = ()
    metric: str = ""

    # Errors: Raises ValueError for a scope that verify_by does not take
    #   (VERIFY_SCOPES).
    # Returns: self.
    @model_validator(mode="after")
    def _scope(self) -> CriterionCheck:
        allowed = VERIFY_SCOPES.get(self.verify_by, ())
        if self.scope and self.scope not in allowed:
            raise ValueError(f"{self.verify_by} takes no scope {self.scope!r}"
                             + (f" (one of {', '.join(allowed)})" if allowed else ""))
        return self


# The roles a project context item in a task is shown to (ContextRef.roles): "all", or the
# audience of one kind of agent (harness.agents.sdk_stages._fmt_ticket).
CONTEXT_ROLES = ("all", "builder", "researcher", "reviewer", "test_engineer", "evaluator")


# One item of project context the Task Planner relied on, carried in the task for the run's
# agents (harness.context.planner_context builds it from what Haskap supplied, never from the
# model's own words): its id in the project context ("K..."), the item key, kind and status
# (harness.context.project_sources), a short excerpt, where it came from and which roles see it.
class ContextRef(BaseModel):
    """One item of project context from another conversation of the same project."""

    model_config = ConfigDict(frozen=True)

    ref: str
    key: str = ""
    kind: str
    status: str
    text: str
    source: str = ""
    roles: tuple[str, ...] = ("all",)


# A unit of work scoped by the planner.
class Ticket(BaseModel):
    """A unit of work scoped by the planner."""

    model_config = ConfigDict(frozen=True)

    id: str
    problem: str
    # Existing files the task inspects or modifies. They must exist.
    expected_files: tuple[str, ...] = ()
    definition_of_done: str
    notes: str = ""
    # Files the task creates. They must not exist yet, and must be safe
    # relative paths inside the repository (harness.decide.ticket_gate).
    new_files: tuple[str, ...] = ()
    # Names the task introduces (classes, functions, modules), so the symbol
    # check does not look for them in the repository.
    new_symbols: tuple[str, ...] = ()
    # Third-party or external APIs the task uses. The standard library and
    # builtins are recognised without being listed.
    external_names: tuple[str, ...] = ()
    # Existing inputs the task reads and must never change (files or folders,
    # relative to the repository): never in `expected_files` or `new_files`;
    # the task check refuses a ticket that lists one there or promises one
    # stays unchanged without listing it here, agents' tools refuse writes to
    # them and the gate refuses a candidate that changes them.
    protected_files: tuple[str, ...] = ()
    # Where the ticket covers less than the person asked for, or cannot
    # promise something they asked for: said, briefly, never silent.
    limitations: tuple[str, ...] = ()
    # The acceptance criteria, one checkable statement each, in order: the
    # first is AC1, the next AC2 and so on. The completeness check
    # (harness.decide.completeness) links each to evidence. Empty on a ticket
    # written before they were recorded: the definition of done is then split
    # into criteria by a fixed rule (completeness.criteria_of).
    acceptance_criteria: tuple[str, ...] = ()
    # As parsed from a file, what the ticket declares. Inside a run, only the
    # ones the person starting it approved: the run replaces the declared set
    # with the approved one before the ticket reaches any stage, so nothing
    # downstream (agents included) ever sees an unapproved change.
    requirement_changes: tuple[RequirementChange, ...] = ()
    # Loop workflows (harness.loop): what holds for the whole run, verbatim
    # (C1, C2, ... by position); the fixed evaluator a measured loop is scored
    # by; the protected rubric a refinement loop is judged against. The
    # evaluator's and the rubric's files must be protected inputs
    # (harness.decide.ticket_gate), so no candidate can change what scores it.
    constraints: tuple[str, ...] = ()
    evaluator: EvaluatorSpec | None = None
    rubric: str = ""
    # How each acceptance criterion is shown met (by id), when the task says
    # so; a criterion without one is classified by fixed words
    # (harness.decide.criterion_kind), for tickets written before.
    criteria_checks: tuple[CriterionCheck, ...] = ()
    # Items from other conversations of the same project the Task Planner cited
    # (``context_used``), as Haskap supplied them: reference data for the run's
    # agents, each shown only to the roles it names (``## Project context``).
    project_context: tuple[ContextRef, ...] = ()


# One candidate approach from research.
class Approach(BaseModel):
    """One candidate approach from R&D compare. No code, by directive."""

    model_config = ConfigDict(frozen=True)

    id: str
    summary: str
    tradeoffs: str
    risks: str = ""


# The outcome of the project's test command on a branch.
class SuiteResults(BaseModel):
    """Outcome of running the project's test command against a branch."""

    model_config = ConfigDict(frozen=True)

    passed: bool
    command: str
    summary: str
    reran_after_failure: bool = False
    flaky_suspected: bool = False
    # The test ids that failed, parsed from the runner's output before it is
    # truncated for `summary`. This is what makes "did the builders fail the
    # same way" answerable: two suites that both failed are correlated only if
    # they failed on the same tests, and a boolean cannot say.
    failing_tests: tuple[str, ...] = ()
    # The suite ran and collected nothing (a repository with no tests, or a
    # command that selects none). Distinct from failing: there is no verdict on
    # the code either way, and "tests failed" for a repository that has none
    # says something untrue about the candidate.
    collected_nothing: bool = False
    # Why the runner failed to run at all, when it did: a malformed command, a
    # missing binary, a path that does not exist. Empty when the suite ran.
    # Distinct from `collected_nothing` on purpose: "your command is wrong"
    # is a fact about the configuration and "this repository has no tests" is a
    # fact about the repository, and reading the first as the second would
    # exempt efficacy for every candidate of the run.
    runner_error: str = ""
    # How the deciding run ended (its exit status; None when it never ended on one: a
    # timeout, a runner that could not start), the counts its own closing summary
    # reported ({} when it printed none), and how many times the suite ran (2 after a
    # failure was run again). harness.record.check_provenance records them.
    exit_code: int | None = None
    counts: dict[str, int] = Field(default_factory=dict)
    attempts: int = 1
    # The runner's output, bounded, for the check's durable log; never serialized.
    output: str = Field(default="", exclude=True, repr=False)


# A unified diff and the facts the gate derives from its text.
class Diff(BaseModel):
    """A unified diff plus the derived facts the gate needs.

    ``files`` and ``lines_changed`` are computed from the patch text rather than
    reported by an agent, so an agent cannot understate its own diff size.
    """

    model_config = ConfigDict(frozen=True)

    patch: str
    files: tuple[str, ...]
    lines_changed: int
    # The CAD exports in this diff that Haskap's CAD check of the candidate made:
    # ((path, model source), ...) from the check's record bound to the candidate's
    # commit and tree (harness.cad.check.generated_for), never from the patch text.
    # Only these are shown to reviewers as one line and left out of the size limits
    # (harness.decide.gate.cad_exports); () shows and counts every file.
    generated: tuple[tuple[str, str], ...] = ()

    # Returns: The SHA-256 of the patch text (UTF-8).
    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.patch.encode("utf-8")).hexdigest()


# What a builder produced, with attribution: never handed to a reviewer
# (harness.review.blind.to_review_packet() builds what is).
class BuildResult(BaseModel):
    """What a builder produced. It carries attribution, so it must never be
    handed to a reviewer. Use :func:`harness.review.blind.to_review_packet`.

    ``extra="forbid"``: a field passed under a name this model does not have is
    an error, not silently dropped. When `efficacy_verified` became a property,
    tests went on passing `efficacy_verified=True` and pydantic's default threw
    it away without a word.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    builder_id: str
    approach_id: str
    branch: str
    model: str
    family: str
    diff: Diff
    test_results: SuiteResults
    worktree_path: str
    # The commit this candidate was cut from, and whether that commit has a
    # parent. Carried rather than re-derived because it is a fact about *this*
    # candidate: the gate asks whether there was prior behaviour to regress,
    # and the only tree that can answer is the one the diff was taken against.
    base_ref: str = ""
    base_is_root: bool = False
    # The base commit's tree has no runnable suite: the efficacy baseline ran
    # there and collected nothing. A fact about the commit this candidate was
    # cut from, established by the harness reverting the candidate's own
    # files, so a builder cannot produce it by what it writes.
    base_has_no_suite: bool = False

    # Returns: The diff the gate and scans judge: diff itself, since every
    #   candidate's diff is from the task base.
    @property
    def gate_diff(self) -> Diff:
        return self.diff
    candidate_id: str = ""
    commit_sha: str = ""
    # See events.Build: the commit the worktree was cut from, and why the
    # builder stopped before reporting, if it did.
    parent_ref: str = ""
    incomplete: str = ""
    # The family that wrote the repair baseline this candidate was built on.
    # Reviewer choice prefers a family that wrote neither.
    parent_family: str = ""
    # Every family whose code is in this candidate, earliest first, through
    # all the repair baselines it descends from. `family` is the current
    # author; this is its ancestry.
    lineage: tuple[str, ...] = ()
    # The code-authoring helpers whose work the builder integrated
    # (harness.delegation): (node, model, family, commit). Their families
    # are kept from reviewing this candidate, as the builder's is.
    helpers: tuple[tuple[str, str, str, str], ...] = ()
    # Other agents whose work is in this candidate besides its builder and
    # helpers (the Documentation role's Markdown changes):
    # (role, model, family, route). Their families are kept from reviewing
    # it, as a helper's are.
    contributors: tuple[tuple[str, str, str, str], ...] = ()
    # Every model of the builder's own chain that ran any of this candidate's
    # work, in the order they ran (``model`` is the entry that finished it).
    # A builder that moved down its chain wrote the candidate as the entries
    # before the last did too: their families are authors, and changing
    # models within one family never makes a reviewer independent of it.
    ran: tuple[str, ...] = ()

    # Returns: Every family that wrote code in this candidate this round: the
    #   builder's (every chain entry that ran), every integrated helper's and every
    #   other contributor's (the Documentation role's).
    @property
    def authoring_families(self) -> frozenset[str]:
        from harness.review.families import model_family

        return frozenset({self.family, *(model_family(m) for m in self.ran),
                          *(h[2] for h in self.helpers if h[2]),
                          *(c[2] for c in self.contributors if c[2])})
    # How the work was saved: "complete" (the builder reported it) or
    # "checkpoint" (it stopped first; the worktree as it was). A checkpoint
    # is never publishable; it can be a repair baseline.
    snapshot: str = "complete"
    # (path, reason): new files kept out of the candidate and copied to
    # `set_aside_dir`, and new files kept in it but flagged as possibly scratch.
    set_aside: tuple[tuple[str, str], ...] = ()
    flagged_files: tuple[tuple[str, str], ...] = ()
    set_aside_dir: str = ""
    # The budget stop this build was saved through, or "".
    stopped_by: str = ""
    # How the finished application starts, as the builder's completion states
    # it (harness.agents.schemas.LaunchOut, dumped), or None when it states
    # none. Resolved and checked against the candidate before any browser
    # check (harness.specialists.launch).
    launch: dict | None = None
    # The candidate's own Python environment as its checks found it
    # (harness.runtime.run_python.identity); {} without one.
    environment: dict = Field(default_factory=dict)
    # Abstention is a success, not a failure to produce output. Given an
    # already-fixed bug where the right move is to do nothing, most models edit
    # the correct code anyway; without a way to say so, the pipeline
    # manufactures work and the reviewers dutifully review it.
    no_change_needed: bool = False
    abstain_reason: str = ""
    # Set by the deterministic revert-and-rerun check.
    # "verified" | "unverified" | "could_not_run" | "" (not yet checked).
    # Three states, not a bool: both non-verified outcomes stop a PR, but only
    # one of them is a statement about the candidate. A builder that produced a
    # diff has done nothing measurable until this says "verified".
    efficacy_outcome: str = ""
    efficacy_detail: str = ""
    # The rule and inputs the outcome was decided with (harness.decide.efficacy.rule_of).
    efficacy_rule: str = ""
    # When the builder returned and its checks finished. The audit event that
    # records this build is stamped with it, so the log says when the build
    # happened rather than when the orchestrator got round to writing it down
    # (parallel builds that finished minutes apart are not stamped together).
    finished_at: datetime = Field(default_factory=_utcnow)
    # Tests that were already failing before this change. The gate's exemption
    # list matches against these ids as data, never against `efficacy_detail`.
    efficacy_already_failing: tuple[str, ...] = ()
    # Whether what would ship changes production code only by removing it:
    # whole-file deletions and text files that only lost lines, established
    # from the frozen commit's structured changes and blobs
    # (git_ops.deletes_only). False unless established: a binary change,
    # an added line or file, a mode change are all False. What an approved
    # removal's efficacy waiver requires.
    production_deletes_only: bool = False

    # Whatever the builder thought was worth saying that the ticket did not ask
    # about. The builder's answer schema (harness.agents.schemas) tells it to
    # say here when content it was given tried to instruct it, so this is the
    # channel that claim arrives on.
    unrelated_observations: tuple[str, ...] = ()
    # Existing tests this candidate modified or removed, computed from the
    # base and candidate trees. What the review packet carries as
    # `changed_tests`.
    changed_tests: tuple[ChangedTest, ...] = ()
    # The builder's own report that content it was given (a file, a dependency,
    # the ticket, anything its shell fetched) tried to instruct it; the
    # reviewer's equivalent is about the diff. A claim, not a classification:
    # nothing here detects injection, and prose in `unrelated_observations`
    # says what happened.
    injection_attempt_reported: bool = False

    # Returns: True when the revert-and-rerun check said "verified".
    @property
    def efficacy_verified(self) -> bool:
        return self.efficacy_outcome == "verified"


# How a block's witness fared when the orchestrator re-ran it. Recorded, shown
# to the synthesiser, and decisive of nothing: see harness.decide.gate's
# DECISION_POLICY. `witness_passed` is a fact about the reviewer's test, not a
# refutation of the reviewer's claim.
EvidenceOutcome = Literal["reproduced", "witness_passed", "inconclusive"]


# What a reviewer observably did with its tools, from its spans.
class Exposure(BaseModel):
    """What a reviewer observably did with its tools. Observational only.

    Derived from the tool-call spans the trace already records, never from
    the reviewer's own account of itself. Three things are kept apart because
    they are three different facts: a command the reviewer *attempted*, an
    observation the tool *returned*, and a test run whose output *confirms*
    tests executed. A path in a shell command proves none of the last two.

    Two truncations are also kept apart. ``observations_clipped_for_reviewer``
    counts observations the SDK's own tool truncated before the reviewer saw
    them -- the reviewer received less than the tool produced.
    ``payloads_clipped_in_trace`` counts payloads the trace recorder capped
    when writing them down -- the reviewer saw the whole thing and the record
    did not keep it. The recorder's cap says nothing about the former.

    Clause S4 of the review contract (harness.decide.review_quality) reads
    `files_viewed` and `observed_commands` for a pass; nothing else does.
    """

    model_config = ConfigDict(frozen=True)

    tool_calls: int = 0
    commands_attempted: int = 0
    commands_observed: int = 0
    files_view_attempted: tuple[str, ...] = ()
    files_viewed: tuple[str, ...] = ()
    test_runs_attempted: int = 0
    test_runs_confirmed: int = 0
    # The text of each terminal command whose output the tool returned, capped.
    # What clause S4 of the review contract reads: a command counts as
    # inspecting the change only if it names it (harness.decide.review_quality).
    observed_commands: tuple[str, ...] = ()
    observations_clipped_for_reviewer: int = 0
    payloads_clipped_in_trace: int = 0
    # Tool calls whose arguments could not be read back from the trace text.
    # Counted rather than guessed at, so a shape change in the SDK's action
    # payloads shows up as a number instead of as silently emptier exposure.
    unparsed_actions: int = 0


# One existing test the candidate modified or removed.
class ChangedTest(BaseModel):
    """One existing test the candidate modified or removed, before and after.

    Computed deterministically from the base and candidate trees
    (harness.decide.test_changes). Carried in the review packet so the change
    to an existing test is an object the reviewer must answer to, not a few
    diff lines inside a larger patch.
    """

    model_config = ConfigDict(frozen=True)

    path: str
    # Function name, `Class.method`, `<module>` for the file's code outside its
    # test functions (fixtures, parametrize data, class-level markers,
    # helpers), or `<file>` for a test file that is not Python or does not parse.
    name: str
    status: Literal["modified", "removed"]
    before: str
    after: str

    # Returns: "<path>::<name>".
    @property
    def id(self) -> str:
        return f"{self.path}::{self.name}"


# A reviewer's answer for one changed test.
class TestChangeAnalysis(BaseModel):
    """A reviewer's answer for one changed existing test."""

    model_config = ConfigDict(frozen=True)

    test_id: str
    protected_before: str
    protected_after: str
    protection_equivalent: bool
    # Where equivalent protection remains, if it does; empty otherwise.
    equivalent_where: str = ""
    # For a test under an approved requirement change only: the reviewer's
    # statement that what this test lost is exactly the approved requirement
    # and nothing else. False unless the reviewer says so, and without it the
    # approval excuses nothing (harness.decide.requirement_changes).
    only_approved_requirement_lost: bool = False


# The complete and only input a reviewer receives.
class ReviewPacket(BaseModel):
    """The complete and only input a reviewer receives.

    Requirement #1 is enforced here structurally: the model is frozen and
    forbids extra fields, so no ``builder_id``, model name, or branch name can
    be attached to it later, and any attempt to construct one with attribution
    raises at validation time rather than leaking silently.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket: Ticket
    diff: Diff
    test_results: SuiteResults
    # Paths present in the candidate's diff but withheld from this packet
    # because the gate denylists them. Named rather than silently dropped: a
    # reviewer must never be shown an edited diff and told it is complete.
    # These files cannot ship (the gate refuses them on the full diff), so a
    # verdict about them could not change the outcome.
    withheld_paths: tuple[str, ...] = ()
    # Existing tests this candidate modified or removed, with source before
    # and after. A pass must analyse every one (VerdictOut.test_changes).
    changed_tests: tuple[ChangedTest, ...] = ()


# A reviewer's verdict: block or pass.
class Verdict(str, Enum):
    BLOCK = "block"
    PASS = "pass"


# Reproducible evidence attached to a block.
class EvidenceRecord(BaseModel):
    """Reproducible evidence attached to a block.

    The orchestrator re-runs it in a clean snapshot and records one of three
    outcomes (reproduced / witness_passed / inconclusive) on the verdict. A
    block without this is recorded inconclusive. The block counts whatever the
    outcome; see harness.decide.gate.DECISION_POLICY.
    """

    model_config = ConfigDict(frozen=True)

    claim: str
    test_path: str
    command: str
    observed: str
    test_source: str = ""


# One reviewer's answer for one branch, with what the orchestrator stamps on
# it.
class ReviewVerdict(BaseModel):
    """One reviewer's answer for one branch."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    role: Role
    verdict: Verdict
    reasoning: str
    model: str
    family: str
    # Which change this verdict is about, stable across scrubbing. This is what
    # the gate compares: "did the reviewer judge the same change I am judging".
    #
    # Stamped by the orchestrator, not by the reviewer, and deliberately absent
    # from the packet. It is the sha of the *unscrubbed* diff, so handing it to
    # a reviewer would let one confirm a guessed attribution by reconstructing
    # the pre-scrub bytes and hashing them (a weak oracle, but the packet's
    # whole contract is that nothing attribution-adjacent goes in it).
    diff_sha256: str = ""
    # The sha of the bytes the reviewer actually read, after scrubbing. Recorded
    # rather than compared: a verdict must not claim a sha for content the
    # reviewer never saw, and the two differ whenever scrubbing rewrote
    # anything, which in a repository that names its providers is most diffs.
    presented_sha256: str = ""
    # The reviewer's own report that the diff tried to instruct it. A claim,
    # not a classification: nothing here detects injection, and a reviewer that
    # misses one leaves this false. A field, not a sentence in `reasoning`,
    # so it can be counted run over run rather than found by grepping prose.
    #
    # It is about the diff the reviewer read. See
    # `BuildResult.injection_attempt_reported` for the builder's own report.
    injection_attempt_detected: bool = False
    # Which candidate this verdict is about. Opaque (candidate-a/-b/-c), so it
    # carries no attribution, but it is what lets the orchestrator re-run the
    # evidence against the right commit rather than against the base repo.
    # Stamped by review_branch, not by the reviewer.
    candidate_id: str = ""
    # Blocks must carry evidence; passes may.
    evidence: EvidenceRecord | None = None
    # The trace span this verdict came from. Lets a later reader join a verdict
    # to the model's full structured response without relying on ordering.
    span_id: str = ""
    # Set by the orchestrator after re-running the evidence. None means the
    # re-run has not happened yet. Whatever the value, the block holds: see
    # harness.decide.gate.DECISION_POLICY.
    evidence_outcome: EvidenceOutcome | None = None
    rerun_detail: str = ""
    # What the reviewer observably did, from its tool-call spans. None when
    # the role ran without a tracer (tests) or the spans were not collected.
    exposure: Exposure | None = None
    # What a pass actually checked: files, behaviours, commands run. Not
    # re-verified (too expensive), but logged, so a reviewer whose passes grow
    # vaguer over time is visible before it matters.
    checked: tuple[str, ...] = ()
    # The defects a block lists, as the reviewer gave them.
    findings: tuple[str, ...] = ()
    # The task's acceptance criteria (AC1, AC2, ...) the reviewer says it
    # verified itself. Its account, not a measurement: the completeness check
    # (harness.decide.completeness) labels a criterion covered only this way.
    criteria_verified: tuple[str, ...] = ()
    # Whether this is a review at all: harness.decide.review_quality. Stamped
    # by review_branch, never by the reviewer. `retry_reasons` is why the
    # slot's first answer was rejected (non-empty: this verdict is the one
    # retry); `invalid` is why this answer fails the contract too. A pass with
    # `invalid` set is incomplete: it cannot approve and does not block. A
    # block that fails twice never gets here: its slot is missing.
    retry_reasons: tuple[str, ...] = ()
    invalid: tuple[str, ...] = ()
    # The reviewer's structured analysis of each changed existing test, and
    # three derivations the stage stamps from it and the packet (never trusted
    # from the reviewer's own list):
    #   `test_changes_missing`     listed tests with no analysis;
    #   `test_changes_unexplained` listed tests whose analysis claims equivalent
    #                              protection but names no replacement;
    #   `test_changes_lost`        any analysis saying protection was not
    #                              preserved.
    # A pass with missing or unexplained entries is incomplete; a pass with
    # lost entries is inconsistent. Neither can approve, neither blocks; see
    # harness.decide.gate.incomplete_passes / inconsistent_passes.
    test_changes: tuple[TestChangeAnalysis, ...] = ()
    test_changes_missing: tuple[str, ...] = ()
    test_changes_unexplained: tuple[str, ...] = ()
    test_changes_lost: tuple[str, ...] = ()
    # Lost protection on a test whose requirement change the person starting
    # the run approved (harness.decide.requirement_changes). Moved out of
    # `test_changes_lost` by review_branch, so it does not make the pass
    # inconsistent; recorded, so the exception is visible.
    test_changes_approved: tuple[str, ...] = ()
    # Lost protection on an approved test that the approval could not excuse,
    # each as "<test id>: <why>". Still in `test_changes_lost`.
    approval_not_applied: tuple[str, ...] = ()
    # When the reviewer returned. Stamps the audit event, as `finished_at` on
    # a build does, so the log carries the time the verdict was given rather
    # than the time the round's whole reviewer set was written down.
    finished_at: datetime = Field(default_factory=_utcnow)

    # Returns: True when the witness re-ran in a clean snapshot and failed as
    #   claimed. Informational: the block counts either way.
    @property
    def evidence_reproduced(self) -> bool:
        return self.evidence_outcome == "reproduced"


# One cast block and how its witness fared.
class BlockEvidence(BaseModel):
    """One cast block and how its witness fared. Every one of these blocked."""

    model_config = ConfigDict(frozen=True)

    role: Role
    model: str = ""
    claim: str = ""
    # None: the re-run had not happened when the consensus was resolved.
    outcome: EvidenceOutcome | None = None
    detail: str = ""


# The joined verdict set for one branch, resolved fail-closed.
class ConsensusOutcome(BaseModel):
    """The joined verdict set for one branch, resolved fail-closed."""

    model_config = ConfigDict(frozen=True)

    branch: str
    verdicts: tuple[ReviewVerdict, ...]
    approved: bool
    blocking_roles: tuple[Role, ...]
    # How many reviewers were asked, and which roles never answered. A set
    # missing a reviewer can carry a block (blocks are monotone, so a
    # reviewer that did not answer could only have added one), but it can
    # never carry a pass, because the reviewer that did not answer is exactly
    # the one that might have blocked.
    expected_reviewers: int = 0
    missing_roles: tuple[Role, ...] = ()
    # Passes that did not analyse every changed existing test, or claimed
    # equivalent protection without saying where. They cannot approve; see
    # harness.decide.gate.incomplete_passes.
    incomplete_pass_roles: tuple[Role, ...] = ()
    # Passes whose own analysis says protection was lost. The verdict and the
    # analysis are kept as given; the pass cannot approve and is not a block.
    # See harness.decide.gate.inconsistent_passes.
    inconsistent_pass_roles: tuple[Role, ...] = ()
    # Verdicts that are not one reviewer role's own: from a role that is no
    # reviewer (a helper's), or a role's second. A reviewer's helpers are
    # evidence for its verdict, never reviews of their own, so such a set
    # cannot approve; see harness.decide.gate.not_reviews.
    foreign_roles: tuple[Role, ...] = ()
    # Every block that was cast, with how its witness fared. All of them are
    # in `blocking_roles`; this is the evidence accounting beside the decision,
    # so a reader does not have to join `evidence_rerun` to the verdicts to
    # know what the reviewers' demonstrations were worth.
    block_evidence: tuple[BlockEvidence, ...] = ()

    # Returns: True when no reviewer role is missing.
    @property
    def complete(self) -> bool:
        return not self.missing_roles

    # Returns: How many verdicts are blocks, whatever their evidence outcome (all
    #   count).
    @property
    def blocks_cast(self) -> int:
        return sum(1 for v in self.verdicts if v.verdict is Verdict.BLOCK)

    # Returns: How many cast blocks' witnesses reproduced.
    @property
    def blocks_reproduced(self) -> int:
        return sum(1 for b in self.block_evidence if b.outcome == "reproduced")


# "cannot_decide" mirrors SynthesisOut: the synthesizer may decline to choose,
# which routes to escalation rather than forcing a least-bad pick.
SynthesisAction = Literal["select", "merge", "revise", "cannot_decide"]


# The coordinator's decision for a round: select, merge, revise (with a
# proposed repair baseline) or cannot_decide; answered is False when there was
# no valid answer.
class SynthesisDecision(BaseModel):
    model_config = ConfigDict(frozen=True)

    action: SynthesisAction
    selected_branches: tuple[str, ...] = ()
    rationale: str = ""
    revision_instructions: str = ""
    # For `revise`: the branch every builder in the next round starts from.
    # A proposal; the pipeline checks it and records what it used.
    repair_baseline: str = ""
    # (branch, concern) for defects the coordinator found in eligible
    # branches that the checks and reviews did not.
    concerns: tuple[tuple[str, str], ...] = ()
    # False when there was no valid answer: the call failed, timed out or
    # returned nothing parseable. A valid answer with no preference is True.
    answered: bool = True


# One gate check's result.
class GateFinding(BaseModel):
    model_config = ConfigDict(frozen=True)

    check: str
    passed: bool
    detail: str


# The deterministic gate's decision and its findings.
class GateResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    passed: bool
    findings: tuple[GateFinding, ...]

    # Returns: The findings that did not pass.
    @property
    def failures(self) -> tuple[GateFinding, ...]:
        return tuple(f for f in self.findings if not f.passed)
