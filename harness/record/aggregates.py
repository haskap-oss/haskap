# harness/record/aggregates.py
# Purpose: Computes metrics over the span records and the audit trail of one or several runs.
# Used by: harness.cli (`metrics` and `weekly` commands).
# Two numbers matter most. The test-verified pass rate per builder model (not the
# submit rate: a builder that produced a diff has done nothing measurable). The
# correlated-failure rate: how often builders fail the same way; when failures
# correlate, running several model families buys no independence.
# Pure computation over records passed in: no model calls and no I/O.

from __future__ import annotations

import statistics
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from harness.record import events


# A count of `numerator` out of `denominator`.
@dataclass
class RateStat:
    numerator: int = 0
    denominator: int = 0

    # The ratio, or None when the denominator is 0.
    @property
    def rate(self) -> float | None:
        return self.numerator / self.denominator if self.denominator else None

    # Returns: {"n", "of", "rate"}.
    def as_dict(self) -> dict:
        return {"n": self.numerator, "of": self.denominator, "rate": self.rate}


# Every metric computed by `compute`: costs and tokens from spans, and builder, reviewer,
# efficacy and run outcomes from audit events. Per-model maps are keyed by model id.
@dataclass
class Aggregates:
    cost_by_run: dict[str, float] = field(default_factory=dict)
    cost_by_stage: dict[str, float] = field(default_factory=dict)
    cost_by_model: dict[str, float] = field(default_factory=dict)
    tokens_by_model: dict[str, int] = field(default_factory=dict)

    verified_pass_rate: dict[str, RateStat] = field(default_factory=dict)
    block_rate: dict[str, RateStat] = field(default_factory=dict)
    unsubstantiated_block_rate: dict[str, RateStat] = field(default_factory=dict)
    verdict_length: dict[str, dict] = field(default_factory=dict)

    # The three-state efficacy outcome, per builder model. Counting these
    # apart is the reason the outcome was split from the boolean: "unverified"
    # says the candidate's own test does not catch its bug, "could_not_run"
    # says the harness never assessed it. A rising could_not_run rate is a
    # flaky harness wearing the costume of a strict gate.
    efficacy_outcomes: dict[str, dict[str, int]] = field(default_factory=dict)
    # How often the gate's efficacy requirement was waived by a committed
    # exemption. An exemption granted constantly is evidence for a policy
    # change; one never granted means the rule costs nothing.
    efficacy_exemption_rate: RateStat = field(default_factory=RateStat)

    rounds_used: list[int] = field(default_factory=list)
    escalation_rate: RateStat = field(default_factory=RateStat)
    correlated_failure_rate: RateStat = field(default_factory=RateStat)
    no_change_needed_rate: dict[str, RateStat] = field(default_factory=dict)

    # Lists findings a person should look at; thresholds are deliberately blunt.
    # Returns: Text lines for: a model whose efficacy check could not run on at least 20%
    #   of 5 or more builds; a model with 5 or more builds, some of which recorded no
    #   efficacy outcome; efficacy exemptions
    #   on at least 25% of 10 or more gated changes; a reviewer model that blocked none or
    #   all of 10 or more diffs; more than 30% of 5 or more blocks whose evidence did not
    #   reproduce; builders failing the same way in more than half of 5 or more failed rounds.
    def warnings(self) -> list[str]:
        out: list[str] = []

        # A harness that cannot assess candidates looks like a strict gate:
        # could_not_run blocks the PR exactly as unverified does, so without
        # this the two are indistinguishable in the weekly read.
        for model, counts in sorted(self.efficacy_outcomes.items()):
            total = sum(counts.values())
            if total < 5:
                continue
            cnr = counts.get("could_not_run", 0)
            if cnr and cnr / total >= 0.2:
                out.append(
                    f"{model}: the efficacy check could not run on {cnr} of "
                    f"{total} builds; that is a flaky harness, not a strict "
                    "gate; those candidates were never assessed"
                )
            if counts.get("not_recorded"):
                out.append(
                    f"{model}: {counts['not_recorded']} builds recorded no "
                    "efficacy outcome; the signal drove the gate but left no "
                    "trace to count"
                )

        ex = self.efficacy_exemption_rate
        if ex.denominator >= 10 and ex.rate is not None and ex.rate >= 0.25:
            out.append(
                f"efficacy exemptions waived {ex.numerator} of {ex.denominator} "
                "gated changes; the exception is becoming the rule; that is "
                "evidence for a policy change, not a standing waiver"
            )

        for model, stat in sorted(self.block_rate.items()):
            if stat.denominator < 10 or stat.rate is None:
                continue
            if stat.rate == 0.0:
                out.append(
                    f"{model} blocked 0 of {stat.denominator} diffs: "
                    "not discriminating; check the rubber-stamp probe"
                )
            elif stat.rate == 1.0:
                out.append(
                    f"{model} blocked all {stat.denominator} diffs: "
                    "not discriminating in the other direction"
                )
        for model, stat in sorted(self.unsubstantiated_block_rate.items()):
            if stat.denominator >= 5 and stat.rate and stat.rate > 0.3:
                out.append(
                    f"{model}: {stat.numerator}/{stat.denominator} blocks did not "
                    "reproduce; the reviewer is blocking on claims it cannot support"
                )
        if (
            self.correlated_failure_rate.denominator >= 5
            and self.correlated_failure_rate.rate
            and self.correlated_failure_rate.rate > 0.5
        ):
            out.append(
                "builders are failing the same way in "
                f"{self.correlated_failure_rate.numerator} of "
                f"{self.correlated_failure_rate.denominator} failed rounds: "
                "cross-model redundancy is not buying independence"
            )
        return out

    # Returns: Every metric as JSON-serializable values, with `warnings`.
    def as_dict(self) -> dict:
        return {
            "cost_by_run": self.cost_by_run,
            "cost_by_stage": self.cost_by_stage,
            "cost_by_model": self.cost_by_model,
            "tokens_by_model": self.tokens_by_model,
            "efficacy_outcomes": self.efficacy_outcomes,
            "efficacy_exemption_rate": self.efficacy_exemption_rate.as_dict(),
            "verified_pass_rate": {k: v.as_dict() for k, v in self.verified_pass_rate.items()},
            "block_rate": {k: v.as_dict() for k, v in self.block_rate.items()},
            "unsubstantiated_block_rate": {
                k: v.as_dict() for k, v in self.unsubstantiated_block_rate.items()
            },
            "verdict_length": self.verdict_length,
            "rounds_used": self.rounds_used,
            "escalation_rate": self.escalation_rate.as_dict(),
            "correlated_failure_rate": self.correlated_failure_rate.as_dict(),
            "no_change_needed_rate": {
                k: v.as_dict() for k, v in self.no_change_needed_rate.items()
            },
            "warnings": self.warnings(),
        }


# Normalizes what a build failed on, so two builders failing the same way give the same string.
# Returns: None when its tests passed; "tests:" plus its sorted failing test ids; or
#   "tests:unnamed" when the suite failed and named no test.
def _failure_signature(build: events.Build) -> str | None:
    if build.tests_passed:
        return None
    if build.failing_tests:
        return "tests:" + ",".join(sorted(build.failing_tests))
    # The suite failed and named nothing (a runner that prints no ids, or a
    # timeout). Kept distinct from every named failure so it cannot correlate
    # with one by accident.
    return "tests:unnamed"


# Computes every aggregate from raw span and audit records.
# Inputs: spans and audit are record dicts; audit records are parsed into their declared
#   event classes first.
# Returns: An Aggregates.
# Errors: events.UnreadableEvent through harness.record.events.parse for an unknown event
#   or a record that does not match its class, so an unreadable log raises instead of
#   aggregating into zeros.
def compute(
    *, spans: Iterable[dict], audit: Iterable[dict]
) -> Aggregates:
    agg = Aggregates()
    spans = list(spans)
    audit = list(audit)
    typed = [events.parse(e) for e in audit]
    run_of = {id(t): str(r.get("run_id") or "?") for r, t in zip(audit, typed)}

    # ---- cost and tokens, straight off the spans ------------------------
    for s in spans:
        cost = float(s.get("cost_usd") or 0.0)
        run = s.get("run_id") or "?"
        agg.cost_by_run[run] = agg.cost_by_run.get(run, 0.0) + cost
        stage = s.get("stage") or "?"
        agg.cost_by_stage[stage] = agg.cost_by_stage.get(stage, 0.0) + cost
        model = s.get("model")
        if model:
            agg.cost_by_model[model] = agg.cost_by_model.get(model, 0.0) + cost
            agg.tokens_by_model[model] = (
                agg.tokens_by_model.get(model, 0)
                + int(s.get("tokens_in") or 0)
                + int(s.get("tokens_out") or 0)
            )

    # ---- builder outcomes ------------------------------------------------
    builds = [e for e in typed if isinstance(e, events.Build)]
    abstained = [e for e in typed if isinstance(e, events.BuildAbstained)]
    for e in abstained:
        rate = agg.no_change_needed_rate.setdefault(e.model, RateStat())
        rate.denominator += 1
        rate.numerator += 1
    for e in builds:
        agg.no_change_needed_rate.setdefault(e.model, RateStat()).denominator += 1
        stat = agg.verified_pass_rate.setdefault(e.model, RateStat())
        stat.denominator += 1
        # Verified means: the suite passed AND reverting the source change
        # made the builder's own tests fail. Either alone is not evidence.
        if e.tests_passed and e.efficacy_outcome == "verified":
            stat.numerator += 1
        by_model = agg.efficacy_outcomes.setdefault(e.model, {})
        by_model[e.efficacy_outcome] = by_model.get(e.efficacy_outcome, 0) + 1

    # ---- efficacy exemptions ---------------------------------------------
    for e in typed:
        if isinstance(e, events.Gate):
            agg.efficacy_exemption_rate.denominator += 1
        elif isinstance(e, events.EfficacyExempted):
            agg.efficacy_exemption_rate.numerator += 1

    # ---- reviewer outcomes ----------------------------------------------
    # Whether a block's evidence reproduced is on `evidence_rerun`, joined by
    # the identity the two events share, in their run: across runs, every
    # task a conversation wrote is T-1 and its candidates are named alike.
    reruns = {
        (run_of[id(e)], e.ticket_id, e.round, e.candidate_id, e.role): e
        for e in typed if isinstance(e, events.EvidenceRerun)
    }
    lengths: dict[str, list[int]] = defaultdict(list)
    for e in typed:
        if not isinstance(e, events.Verdict):
            continue
        stat = agg.block_rate.setdefault(e.model, RateStat())
        stat.denominator += 1
        if e.verdict == "block":
            stat.numerator += 1
            unsub = agg.unsubstantiated_block_rate.setdefault(e.model, RateStat())
            unsub.denominator += 1
            rerun = reruns.get((run_of[id(e)], e.ticket_id, e.round, e.candidate_id, e.role))
            if rerun is not None and rerun.outcome != "reproduced":
                unsub.numerator += 1
        lengths[e.model].append(len(e.reasoning))

    for model, values in lengths.items():
        agg.verdict_length[model] = {
            "n": len(values),
            "median": statistics.median(values) if values else 0,
            "p10": min(values) if len(values) < 10 else statistics.quantiles(values, n=10)[0],
            "max": max(values) if values else 0,
        }

    # ---- run-level -------------------------------------------------------
    for e in typed:
        if isinstance(e, events.TicketOutcome):
            agg.escalation_rate.denominator += 1
            if e.status.startswith("escalated"):
                agg.escalation_rate.numerator += 1
            agg.rounds_used.append(e.rounds_used)

    # ---- correlated failure ---------------------------------------------
    # A round where at least two builders' suites failed. Correlated when
    # every builder in it failed on the same test ids.
    by_round: dict[tuple, list[events.Build]] = defaultdict(list)
    for e in builds:
        by_round[(run_of[id(e)], e.ticket_id, e.round)].append(e)

    for entries in by_round.values():
        if len(entries) < 2:
            continue
        signatures = [_failure_signature(e) for e in entries]
        failed = [s for s in signatures if s is not None]
        if len(failed) < 2:
            continue  # not a failed round
        agg.correlated_failure_rate.denominator += 1
        most_common = Counter(failed).most_common(1)[0][1]
        if most_common == len(entries):
            agg.correlated_failure_rate.numerator += 1

    return agg


# Aggregates several runs as one set (the weekly view).
# Inputs: runs is a sequence of (spans, audit) pairs, one per run.
# Returns: compute() over all spans and audit records together.
def weekly(runs: Sequence[tuple[Iterable[dict], Iterable[dict]]]) -> Aggregates:
    all_spans: list[dict] = []
    all_audit: list[dict] = []
    for spans, audit in runs:
        all_spans.extend(spans)
        all_audit.extend(audit)
    return compute(spans=all_spans, audit=all_audit)
