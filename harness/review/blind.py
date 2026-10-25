# harness/review/blind.py
# Purpose: Blind review topology: assigns reviewers and builds what each one is shown.
# Used by: harness.cli, harness.pipeline, harness.agents.sdk_stages, harness.loop.judge,
#   harness.specialists.engine, scripts.negative_control.run.
#
# Blindness is a property of the graph, not an instruction in a prompt. Four
# mechanisms combine:
#   1. Type narrowing: harness.models.ReviewPacket is frozen with
#      extra="forbid" and has only what a reviewer needs (ticket, diff, test
#      results, withheld paths, changed tests). to_review_packet() is the only
#      sanctioned way to build one, and copies no attribution field.
#   2. Text scrubbing: builder ids, model names and families, the branch and
#      the worktree path are redacted from the patch, ticket and test output,
#      and _assert_packet_clean() refuses a packet in which one survives.
#   3. Parallel execution: the reviewers of one branch run concurrently under
#      asyncio.gather with no shared conversation, workspace or order.
#   4. Write-only accumulation: VerdictCollector refuses reads until every
#      expected reviewer has returned.
# On a revision round every reviewer gets a new conversation, so it never sees
# its own prior verdict.

from __future__ import annotations

import asyncio
import hashlib
import re
from collections.abc import (
    Awaitable,
    Callable,
    Collection,
    Iterable,
    Sequence,
)
from dataclasses import dataclass
from pathlib import Path

from harness.config import ModelSpec, PipelineConfig
from harness.decide.gate import denylisted_paths
from harness.decide.requirement_changes import split_lost
from harness.decide.review_quality import Change, change_of, invalid_reasons
from harness.models import (
    BuildResult,
    Diff,
    EvidenceOutcome,
    ReviewPacket,
    ReviewVerdict,
    Role,
    Ticket,
    Verdict,
)
from harness.record.budget import find_budget_error
from harness.review.families import (
    assert_reviewer_separation,
    independence_problem,
    model_family,
)

# A reviewer is given the packet (its only information), a model, its role, and
# a sanitized snapshot to work in. The snapshot is a *workspace*, not part of
# the packet: it is named by an opaque candidate id and carries no history, so
# it adds execution without adding identity. The candidate id and round that
# follow are for the *stage*: they go onto the span and nowhere near the
# model, which already sees the id in its snapshot's path.
#
# A retry is the same call with `retry_note=` (keyword): why the previous
# answer was not a review. See harness.decide.review_quality.
ReviewerFn = Callable[..., Awaitable[ReviewVerdict]]
# (candidate_id, role, round) -> the snapshot's path.
SnapshotFn = Callable[[str, Role, int], Path]
# (verdict, round) -> (evidence outcome, detail). The outcome is recorded on
# the verdict; it decides nothing about whether the block counts.
VerifyFn = Callable[[ReviewVerdict, int], tuple[EvidenceOutcome, str]]


# One model's try at a reviewer slot, as the stage that makes the call names
# it: its conversation id, and the error the run being resumed recorded for
# this same call (None when it did not fail there).
@dataclass(frozen=True)
class Attempt:
    # The call's conversation id; the same call has the same id in any run.
    conversation_id: str
    # The error the run being resumed recorded when this same call failed
    # there and was substituted, or None.
    recorded_failure: str | None = None


# (packet, role, the model being tried, round) -> what that attempt is.
# Supplied by the stage, which is what knows how a call is identified; absent,
# attempts carry no id and nothing is replayed.
AttemptFn = Callable[[ReviewPacket, Role, ModelSpec, int], Attempt]


# The topology cannot guarantee blindness or separation; the review does not
# proceed.
class BlindnessError(RuntimeError):
    pass


# A block that stated no defect twice (first answer and retry). The slot is
# missing: not a block and never a pass.
class InvalidReview(RuntimeError):
    pass


# Returns: What a reviewer is told when its answer is sent back: the reasons
#   and what a review must contain.
def retry_note(reasons: Sequence[str]) -> str:
    return ("YOUR PREVIOUS ANSWER WAS NOT ACCEPTED AS A REVIEW:\n"
            + "\n".join(f"- {r}" for r in reasons)
            + "\nReview the change again. Say what you examined and what you found, "
              "naming the files or functions concerned. A pass must list what you "
              "checked, and must have looked: open a changed file, or run a command "
              "that examines it.")


# Returns: Why verdict is not a review of change under the review contract
#   (harness.decide.review_quality.invalid_reasons()); () when it is.
def _contract(verdict: ReviewVerdict, change: Change) -> tuple[str, ...]:
    return invalid_reasons(
        verdict=verdict.verdict.value, reasoning=verdict.reasoning,
        checked=verdict.checked, findings=verdict.findings,
        claim=" ".join(filter(None, (verdict.evidence.claim, verdict.evidence.observed)))
        if verdict.evidence else "",
        exposure=verdict.exposure, change=change)


# Returns: Every config-derived token that could identify a builder (ids,
#   models, families, model leaves, organisation segments), longer than two
#   characters, longest first.
def _redactions(config: PipelineConfig) -> tuple[str, ...]:
    tokens: set[str] = set()
    for builder in config.builders:
        tokens.add(builder.id)
        tokens.add(builder.llm.model)
        tokens.add(model_family(builder.llm.model))
        # Bare leaf of the model path, e.g. "DeepSeek-V3.1".
        leaf = builder.llm.model.rsplit("/", 1)[-1]
        tokens.add(leaf)
        # Organisation segment, e.g. "deepseek-ai".
        parts = builder.llm.model.split("/")
        if len(parts) > 2:
            tokens.add(parts[-2])
    return tuple(
        sorted((t for t in tokens if t and len(t) > 2), key=len, reverse=True)
    )


# Returns: text with each token replaced by [REDACTED], case-insensitively.
def scrub(text: str, tokens: Iterable[str]) -> str:
    out = text
    for token in tokens:
        out = re.sub(re.escape(token), "[REDACTED]", out, flags=re.IGNORECASE)
    return out


# A packet still naming its builder at the final assertion. A separate class so
# the orchestrator records it as such, not as a generic review failure; leaks
# holds the surviving tokens.
class PacketLeak(BlindnessError):
    # Stores the message and the surviving tokens.
    def __init__(self, message: str, leaks: Sequence[str] = ()) -> None:
        super().__init__(message)
        self.leaks = tuple(leaks)


# Everything that must not survive into a packet, shared by the scrub and the
# assertion so the two cannot disagree: _redactions() plus this build's branch
# and worktree path (whole and their final segment; pytest prints
# rootdir: <worktree>). Other path segments are not added: they are the
# operator's directory layout and identify nobody.
# Returns: The tokens longer than two characters, longest first.
def packet_tokens(build: BuildResult, config: PipelineConfig) -> tuple[str, ...]:
    tokens = set(_redactions(config))
    for value in (build.branch, build.worktree_path):
        if not value:
            continue
        # The whole string, and the final segment on its own: output that
        # names the worktree directory or the branch hash without quoting the
        # full path is the case this exists for.
        tokens.add(value)
        tokens.add(Path(value).name)
    # Deliberately NOT every long path segment: a checkout under a directory
    # named, say, "Documents" would make that word a forbidden token, and
    # every packet whose diff mentioned it would be refused. A worktree path
    # is mostly the operator's directory layout, which identifies nobody.
    return tuple(sorted((t for t in tokens if t and len(t) > 2),
                        key=len, reverse=True))


# Returns: A unified diff as (path, section) pairs in order, split at
#   "diff --git" lines; the path is read from the +++ header (--- for a
#   deletion), since the diff --git line is ambiguous for paths with spaces.
#   Sections without a path are dropped.
def split_patch_by_file(patch: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    current: list[str] = []
    for line in patch.splitlines(keepends=True):
        if line.startswith("diff --git ") and current:
            out.append((_section_path(current), "".join(current)))
            current = []
        current.append(line)
    if current:
        out.append((_section_path(current), "".join(current)))
    return [(path, body) for path, body in out if path]


# Returns: A diff section's path from +++, else --- (a deletion), without its
#   a/ or b/ prefix; "" when neither names a file.
def _section_path(lines: list[str]) -> str:
    new = old = ""
    for line in lines:
        if line.startswith("+++ ") and not new:
            new = line[4:].strip()
        elif line.startswith("--- ") and not old:
            old = line[4:].strip()
    for candidate in (new, old):
        if candidate and candidate != "/dev/null":
            return candidate[2:] if candidate[:2] in ("a/", "b/") else candidate
    return ""


# Returns: The count of added and removed lines, ignoring ---/+++ headers.
def _changed_lines(patch: str) -> int:
    n = 0
    for line in patch.splitlines():
        if line.startswith(("+++", "---")):
            continue
        if line.startswith(("+", "-")):
            n += 1
    return n


# Narrows the diff a reviewer is shown. The gate refuses a denylisted path but
# runs after review, so reviewing (for example) a regenerated lockfile would
# cost full reviews for a file that can never ship.
# Returns: (the diff without denylisted files, with patch and line count
#   recomputed; the withheld paths, sorted). The withheld paths go into the
#   packet so a reviewer is never told an edited diff is complete.
def diff_for_review(diff: Diff, denylist: Sequence[str]) -> tuple[Diff, tuple[str, ...]]:
    hits = {path for path, _ in denylisted_paths(diff.files, denylist)}
    if not hits:
        return diff, ()
    patch = "".join(body for path, body in split_patch_by_file(diff.patch)
                    if path not in hits)
    trimmed = diff.model_copy(update={
        "patch": patch,
        "files": tuple(f for f in diff.files if f not in hits),
        "lines_changed": _changed_lines(patch),
    })
    return trimmed, tuple(sorted(hits))


# Returns: Every path the denylist withholds, over the diff's files and the
#   changed tests' paths alike.
def _hidden_paths(build: BuildResult, denylist: Sequence[str]) -> frozenset[str]:
    paths = {*build.diff.files, *(t.path for t in build.changed_tests)}
    return frozenset(p for p, _ in denylisted_paths(sorted(paths), denylist))


# Builds the only object a reviewer is ever given. builder_id, model, family,
# branch and worktree_path are never placed in it. Denylisted paths are removed
# first, then the patch, ticket problem and notes, test summary and command,
# withheld paths and changed test sources are scrubbed with packet_tokens().
# Returns: The ReviewPacket.
# Errors: Raises PacketLeak when a token survives (_assert_packet_clean()).
def to_review_packet(
    *, ticket: Ticket, build: BuildResult, config: PipelineConfig
) -> ReviewPacket:
    tokens = packet_tokens(build, config)
    # Denylisted paths are removed before the diff is scrubbed, so a reviewer
    # never reads a file the gate would refuse anyway. The gate still receives
    # the whole diff; see diff_for_review.
    reviewable, withheld = diff_for_review(build.diff, config.gate.denylist_paths)
    scrubbed_diff = reviewable.model_copy(
        update={"patch": scrub(reviewable.patch, tokens)}
    )
    scrubbed_ticket = ticket.model_copy(
        update={
            "problem": scrub(ticket.problem, tokens),
            "notes": scrub(ticket.notes, tokens),
        }
    )
    # The suite summary is the one field guaranteed to contain absolute paths:
    # pytest prints `rootdir: <worktree>`, and the worktree directory name
    # carries the branch hash. Left unscrubbed, it would name the builder
    # outright; the assertion below would catch that, but it would stop every
    # review.
    packet = ReviewPacket(
        ticket=scrubbed_ticket,
        diff=scrubbed_diff,
        test_results=build.test_results.model_copy(update={
            "summary": scrub(build.test_results.summary, tokens),
            "command": scrub(build.test_results.command, tokens),
        }),
        # Paths the builder chose, so they are redacted like the diff is.
        withheld_paths=tuple(scrub(w, tokens) for w in withheld),
        # Test sources the builder wrote or removed; scrubbed like the diff,
        # and filtered by the same denylist: a withheld file must not come
        # back through its before/after source.
        changed_tests=tuple(
            t.model_copy(update={"before": scrub(t.before, tokens),
                                 "after": scrub(t.after, tokens)})
            for t in build.changed_tests
            if t.path not in _hidden_paths(build, config.gate.denylist_paths)),
    )
    _assert_packet_clean(packet, build, tokens)
    return packet


# Errors: Raises PacketLeak when any of tokens (the set the scrub used) appears
#   in the packet's JSON, case-insensitively.
def _assert_packet_clean(
    packet: ReviewPacket, build: BuildResult, tokens: Sequence[str]
) -> None:
    blob = packet.model_dump_json().lower()
    leaks = [t for t in tokens if t and t.lower() in blob]
    if leaks:
        raise PacketLeak(
            "review packet still contains identifying tokens: "
            + ", ".join(sorted(set(leaks))),
            leaks=sorted(set(leaks)),
        )


# Write-only verdict accumulator: a reviewer task holding it can add but not
# read. result() refuses until the expected count is in; settled_result() is
# for after every task has settled. With roles, only those roles may add, one
# verdict each.
class VerdictCollector:
    # Errors: Raises ValueError when expected is below 1.
    def __init__(self, expected: int, roles: Collection[Role] | None = None) -> None:
        if expected < 1:
            raise ValueError("expected must be at least 1")
        self._expected = expected
        # The reviewer roles that may give a verdict, one each. A review
        # helper (harness.delegation) is not one: what it finds goes to the
        # reviewer that asked, whose verdict is the only one for its role.
        self._roles = frozenset(roles) if roles is not None else None
        self._verdicts: list[ReviewVerdict] = []
        self._lock = asyncio.Lock()

    # Accepts one verdict under the collector's lock.
    # Errors: Raises BlindnessError past the expected count, for a role that is
    #   not one of the reviewers (a helper's), or for a second verdict of a role.
    async def add(self, verdict: ReviewVerdict) -> None:
        async with self._lock:
            if len(self._verdicts) >= self._expected:
                raise BlindnessError("more verdicts submitted than expected")
            if self._roles is not None:
                if verdict.role not in self._roles:
                    raise BlindnessError(
                        f"a verdict from {verdict.role.value!r}, which is not one of the "
                        "reviewers of this candidate: only a reviewer's own verdict counts, "
                        "never a helper's")
                if any(v.role is verdict.role for v in self._verdicts):
                    raise BlindnessError(
                        f"a second verdict for {verdict.role.value}: its verdict is the only "
                        "one for the role, and helpers' findings are never counted as "
                        "additional reviews")
            self._verdicts.append(verdict)

    # Returns: True when the expected number of verdicts has arrived.
    @property
    def sealed(self) -> bool:
        return len(self._verdicts) == self._expected

    # Returns: Every verdict, once all have arrived.
    # Errors: Raises BlindnessError before that.
    def result(self) -> tuple[ReviewVerdict, ...]:
        if not self.sealed:
            raise BlindnessError(
                f"verdicts are not readable until all reviewers return "
                f"({len(self._verdicts)}/{self._expected} in)"
            )
        return tuple(self._verdicts)

    # Returns: What arrived, for a collection whose every reviewer task has
    #   settled (succeeded or raised), when no reviewer is left to observe
    #   another. The caller carries the shortfall forward.
    def settled_result(self) -> tuple[ReviewVerdict, ...]:
        return tuple(self._verdicts)

    # Errors: Always raises BlindnessError: the count is not observable.
    def __len__(self) -> int:  # pragma: no cover - debugging aid only
        raise BlindnessError("VerdictCollector length is not observable")


# Returns: A model's connection key — its endpoint and key env, which together name the
#   subscription or API it runs on. Two models with the same key share one connection.
def _connection_of(spec: ModelSpec) -> tuple[str, str]:
    return (spec.base_url or "", spec.api_key_env)


# Picks one model per reviewer role from its pool whose family is not the
# builder's, not any authoring family (helpers' included) and not in
# unavailable, preferring a family that wrote none of the candidate's lineage.
# The two reviewers may share a family (on a two-family pool they always do):
# the rule is that the family that wrote a candidate never reviews it, not
# that reviewers are independent of each other (same-family reviewer pairs
# correlate; the samefam negative-control arm measured it).
# Returns: {role: ModelSpec}.
# Errors: Raises BlindnessError when a pool has no eligible model or a chosen
#   model fails independence_problem(); FamilySeparationError through
#   assert_reviewer_separation() (checked against the builder and each
#   helper).
def select_reviewer_models(
    *, build: BuildResult, config: PipelineConfig,
    unavailable: Collection[str] = (),
) -> dict[Role, ModelSpec]:
    builder_family = model_family(build.model)
    chosen: dict[Role, ModelSpec] = {}
    pools = {
        Role.SECURITY_REVIEWER: config.security_reviewers,
        Role.ARCHITECTURE_REVIEWER: config.architecture_reviewers,
    }
    # The builder's family, and any family that cannot answer. Deliberately not
    # accumulating each choice as it is made: on a two-family pool that would
    # make the second role unsatisfiable for every candidate, and every run
    # would fail at review wiring after its builders had been paid for.
    # The families of the helpers whose work the builder took are authors
    # too (harness.delegation), excluded the same way.
    excluded: set[str] = {builder_family, *build.authoring_families, *unavailable}
    # Optional connection spreading (config.spread_reviewers): among the models that already pass
    # the independence floor, best-effort give each reviewer role a different connection (a
    # subscription or an API, keyed by endpoint + key env) from the other role's, and — when forced
    # onto a connection already taken — a different model on it. It is only a preference over the
    # eligible candidates; it never picks a model the floor below would reject, so separation is
    # unchanged whether it is on or off. The builder's own connection is a different family (excluded
    # above), so a reviewer never lands on it. The starting point rotates by the candidate's branch
    # so different builders tend to draw different connections (best effort, no shared state).
    spread = bool(getattr(config, "spread_reviewers", False))
    rot = (int(hashlib.sha256((build.branch or build.builder_id or "").encode()).hexdigest(), 16)
           if spread else 0)
    used_conns: set[tuple[str, str]] = set()
    used_models: set[str] = set()
    for role, pool in pools.items():
        candidates = [m for m in pool if model_family(m.model) not in excluded]
        # A repair candidate sits on another builder's baseline. A family that
        # wrote neither is preferred; with two families there is none, and
        # the rule stays what it is: not the family that wrote this revision.
        earlier = {*build.lineage[:-1], build.parent_family} - {""}
        preferred = [m for m in candidates if model_family(m.model) not in earlier]
        candidates = preferred or candidates
        if not candidates:
            raise BlindnessError(
                f"no {role.value} model available for branch {build.branch!r}: "
                f"every model in the pool is from the builder's own family or "
                f"a family known unavailable "
                f"({', '.join(sorted(excluded))}). Add a model from "
                "another family to the pool."
            )
        if spread and len(candidates) > 1:
            order = candidates[rot % len(candidates):] + candidates[:rot % len(candidates)]
            pick = (next((m for m in order if _connection_of(m) not in used_conns), None)
                    or next((m for m in order if m.model not in used_models), None)
                    or order[0])
        else:
            pick = candidates[0]
        chosen[role] = pick
        used_conns.add(_connection_of(pick))
        used_models.add(pick.model)

    assert_reviewer_separation(
        builder_model=build.model,
        reviewer_models={r.value: m.model for r, m in chosen.items()},
        branch=build.branch,
    )
    for _node, helper_model, _family, _commit in build.helpers:
        assert_reviewer_separation(
            builder_model=helper_model,
            reviewer_models={r.value: m.model for r, m in chosen.items()},
            branch=build.branch,
        )
    # Every family that wrote any of the candidate, by one rule: the builder's
    # chain entries that ran and each helper's, at any depth and on any
    # connection (BuildResult.authoring_families).
    for role, spec in chosen.items():
        if (why := independence_problem(spec.model, build.authoring_families)):
            raise BlindnessError(f"{role.value} for branch {build.branch!r}: {why}")
    return chosen


# Some reviewers answered and some did not. An ExceptionGroup, so every caller
# treats the branch as unreviewed, carrying the verdicts that arrived, the
# expected count and the missing roles for the caller that lets a partial set
# block.
class PartialReview(ExceptionGroup):
    # Creates the group and stores verdicts, expected and missing_roles.
    def __new__(cls, msg, excs, *, verdicts=(), expected=0, missing_roles=()):
        self = super().__new__(cls, msg, excs)
        self.verdicts = tuple(verdicts)
        self.expected = expected
        self.missing_roles = tuple(missing_roles)
        return self

    # Passes only msg and excs to BaseExceptionGroup (the extras were stored by
    # __new__).
    def __init__(self, msg, excs, **_kw):
        # BaseExceptionGroup.__init__ takes only (msg, excs); the extras were
        # already stored by __new__.
        super().__init__(msg, excs)

    # Returns: A PartialReview over excs with the same verdicts (required by
    #   ExceptionGroup).
    def derive(self, excs):  # pragma: no cover - required by ExceptionGroup
        return PartialReview(
            self.message, excs, verdicts=self.verdicts,
            expected=self.expected, missing_roles=self.missing_roles,
        )


# Runs every reviewer of one branch in parallel and returns the sealed set.
# Each reviewer gets its own snapshot per attempt (the CAD exports Haskap's CAD
# check of this candidate made folded to one line each, as the packet's diff
# shows them) and the shared
# read-only packet, never the BuildResult. A reviewer whose model fails walks its
# fallback chain (harness.config keeps chains within one family);
# on_substitution is called for every step. On resume, a model the resumed run
# recorded failing on this same call is skipped as a replayed substitution,
# except the chain's last model. Budget exhaustion, InvalidReview and
# TreeMismatch are not substituted. Each answer must meet the review contract
# (one retry, on_invalid called for each failure), name this packet's diff and
# this role, and come from a family that wrote none of the candidate. Each
# block's witness is re-run through verify_evidence (off the event loop) and
# its outcome stamped on the verdict; the block holds either way.
# Returns: The verdicts, stamped with the candidate id, the reviewable diff's
#   sha256 and the lost test protection split into approved and not.
# Errors: Raises PartialReview when any reviewer did not answer: its failure
#   (a budget error, InvalidReview, TreeMismatch, or the last model's error,
#   including a BlindnessError from the answer checks) is in the group and the
#   verdicts that did arrive ride along. BlindnessError or
#   FamilySeparationError through selection, PacketLeak through packet
#   building.
async def review_branch(
    *,
    ticket: Ticket,
    build: BuildResult,
    config: PipelineConfig,
    reviewer: ReviewerFn,
    snapshot_for: SnapshotFn,
    round_no: int,
    verify_evidence: VerifyFn | None = None,
    on_substitution: Callable[[dict], None] = lambda _e: None,
    on_invalid: Callable[[dict], None] = lambda _e: None,
    attempt: AttemptFn | None = None,
) -> tuple[ReviewVerdict, ...]:
    models = select_reviewer_models(build=build, config=config)
    packet = to_review_packet(ticket=ticket, build=build, config=config)
    collector = VerdictCollector(expected=len(models), roles=tuple(models))
    candidate = build.candidate_id or "candidate"

    # Asks one reviewer role, walking the model chain within its family until one
    # answers; adds the verdict to the collector.
    # Errors: Re-raises budget errors, InvalidReview and TreeMismatch at once;
    #   after the chain is spent, the last failure (or BlindnessError when no model
    #   ran).
    async def run_one(role: Role, spec: ModelSpec) -> None:
        # Within the family, and only within it. The configured model has
        # already exhausted its own backoff retries by the time an exception
        # reaches here (ServiceUnavailableError is in the SDK's retry set), so
        # a 503 that gets this far is not a blip and the next model in the
        # family chain is tried. Family is unchanged, so separation is
        # untouched.
        #
        # When the chain is spent the slot is lost and the run escalates on
        # reviewer_coverage. There is no second level that changes family:
        # reviewers are already chosen from the families the builder is not,
        # so with three families the builder and two reviewers account for
        # all of them and no spare exists (docs/agents.md, Reviewer routing).
        last: Exception | None = None
        chain = spec.chain()
        for position, model in enumerate(chain, start=1):
            tried = spec if model == spec.model else spec.at(model)
            this = (attempt(packet, role, tried, round_no) if attempt is not None
                    else Attempt(conversation_id=""))
            if this.recorded_failure is not None and position < len(chain):
                on_substitution({
                    "role": role,
                    "failed_model": model,
                    "failed_family": model_family(model),
                    "error": this.recorded_failure,
                    "conversation_id": this.conversation_id,
                    "replayed": True,
                })
                continue
            try:
                verdict = await _ask(role, tried)
            except Exception as failure:
                # A spent ceiling is not this model failing: the next model in
                # the chain would find the same ceiling spent, and the record
                # would say a provider failed when the budget stopped it.
                if find_budget_error(failure) is not None:
                    raise
                # Already asked twice; another model would be a third call.
                if isinstance(failure, InvalidReview):
                    raise
                # The tree given is not the candidate's commit: Haskap's
                # defect, which no other model would answer differently
                # (harness.review.tree_binding).
                from harness.review.tree_binding import TreeMismatch

                if isinstance(failure, TreeMismatch):
                    raise
                last = failure
                on_substitution({
                    "role": role,
                    "failed_model": model,
                    "failed_family": model_family(model),
                    "error": repr(failure)[:200],
                    "conversation_id": this.conversation_id,
                    "replayed": False,
                })
                continue
            await collector.add(verdict)
            return

        raise last if last is not None else BlindnessError("no reviewer ran")

    change = change_of(packet.diff.patch, packet.diff.files)

    # Gets one answer that is a review, or the one retry's outcome: an answer that
    # fails the contract is recorded and the same model is asked once more in a
    # fresh conversation.
    # Returns: The verdict (with retry_reasons after a retry; a pass that fails
    #   twice comes back marked invalid, as an incomplete pass).
    # Errors: Raises InvalidReview for a block that fails the contract twice.
    async def _ask(role: Role, spec: ModelSpec) -> ReviewVerdict:
        verdict = await _answer(role, spec, "")
        first = _contract(verdict, change)
        if not first:
            return verdict
        on_invalid({"role": role, "model": spec.model, "attempt": 1, "reasons": list(first),
                    "outcome": "retried", "response": verdict.model_dump(mode="json")})
        retry = await _answer(role, spec, retry_note(first))
        again = _contract(retry, change)
        if not again:
            return retry.model_copy(update={"retry_reasons": first})
        is_pass = retry.verdict is Verdict.PASS
        on_invalid({"role": role, "model": spec.model, "attempt": 2, "reasons": list(again),
                    "outcome": "incomplete" if is_pass else "missing",
                    "response": retry.model_dump(mode="json")})
        if is_pass:
            return retry.model_copy(update={"retry_reasons": first, "invalid": again})
        raise InvalidReview(f"{role.value} stated no defect in its block, twice: "
                            + "; ".join(again))

    # Calls the reviewer once with a fresh snapshot.
    # Returns: Its verdict.
    # Errors: Raises BlindnessError when the verdict names another diff
    #   (presented_sha256) or role, or its model or family wrote part of the
    #   candidate.
    async def _answer(role: Role, spec: ModelSpec, note: str) -> ReviewVerdict:
        # A fresh snapshot per attempt: snapshot.create rebuilds the directory,
        # so a substitute never inherits whatever the failed reviewer wrote.
        snapshot = snapshot_for(candidate, role, round_no)
        verdict = await reviewer(packet, spec, role, snapshot, candidate, round_no,
                                 **({"retry_note": note} if note else {}))
        # Identity, not presentation: this asks whether the verdict is about
        # the change in this packet, and scrubbing changes the bytes without
        # changing the change. Comparing the presented sha instead would fail
        # on any packet the scrubber touched.
        if verdict.presented_sha256 != packet.diff.sha256:
            raise BlindnessError(
                f"{role.value} returned a verdict for a different diff"
            )
        # The verdict is the role's own, from a model of a family that wrote
        # none of the candidate. Whatever chain walked to this model, and
        # however a reviewer's helpers helped it, the check is on what
        # answered, here, so independence does not rest on the selection alone.
        if verdict.role is not role:
            raise BlindnessError(
                f"{role.value} returned a verdict for {verdict.role.value}: only the "
                "reviewer's own verdict counts")
        if verdict.model and (why := independence_problem(verdict.model, build.authoring_families)):
            raise BlindnessError(f"{role.value}'s verdict is not independent: {why}")
        if verdict.family in build.authoring_families:
            raise BlindnessError(
                f"{role.value}'s verdict is stamped with the {verdict.family} family, which wrote "
                "part of this candidate")
        return verdict

    results = await asyncio.gather(
        *(run_one(role, spec) for role, spec in models.items()),
        return_exceptions=True,
    )
    failures = [r for r in results if isinstance(r, BaseException)]

    # Every task has settled, so no reviewer is still running and reading what
    # arrived cannot let one observe another. Stamp the candidate before
    # anything else looks at these: the reviewer never supplies it (it does
    # not know which candidate it holds), but the evidence re-run needs it to
    # address the right commit.
    returned = collector.settled_result() if failures else collector.result()
    # Identity is stamped here for the same reason the candidate id is: the
    # reviewer cannot supply it. It is the sha of the reviewable diff *before*
    # scrubbing, taken from the same object the gate derives, so verdict
    # freshness compares one underlying change rather than two renderings of
    # it. The reviewer's own `presented_sha256` records what it actually read.
    identity, _withheld = diff_for_review(build.diff, config.gate.denylist_paths)
    # Lost protection on a test whose requirement change was approved for
    # this ticket is the change asked for, not a loss; on any other test it
    # still makes the pass inconsistent. See harness.decide.requirement_changes.
    # Returns: The verdict with its candidate id, diff identity, and lost test
    #   protection split into approved and not approved
    #   (harness.decide.requirement_changes.split_lost()).
    def _stamped(v: ReviewVerdict) -> ReviewVerdict:
        lost, approved, refused = split_lost(
            v.test_changes_lost, ticket.requirement_changes,
            changed=packet.changed_tests, analyses=v.test_changes)
        return v.model_copy(update={"candidate_id": candidate,
                                    "diff_sha256": identity.sha256,
                                    "test_changes_lost": lost,
                                    "test_changes_approved": approved,
                                    "approval_not_applied": refused})

    verdicts = tuple(_stamped(v) for v in returned)
    if verify_evidence is not None:
        checked: list[ReviewVerdict] = []
        for verdict in verdicts:
            if verdict.verdict is Verdict.PASS:
                checked.append(verdict)
                continue
            # A subprocess of up to 900 s: off the event loop, or every other
            # branch's reviewers stall behind it.
            outcome, detail = await asyncio.to_thread(verify_evidence, verdict, round_no)
            checked.append(
                verdict.model_copy(
                    update={"evidence_outcome": outcome,
                            "rerun_detail": detail}
                )
            )
        verdicts = tuple(checked)

    if failures:
        # Still an exception, so a caller that does not know about partial sets
        # fails closed. The verdicts that *did* arrive ride along on it,
        # because throwing away a reviewer's work because its co-reviewer's
        # provider was down loses real findings (such as a block with a
        # reproduction attached).
        answered = {v.role for v in verdicts}
        raise PartialReview(
            f"review of branch {build.branch!r} did not complete",
            [f if isinstance(f, Exception) else RuntimeError(str(f))
             for f in failures],
            verdicts=verdicts,
            expected=len(models),
            missing_roles=tuple(r for r in models if r not in answered),
        )
    return verdicts
