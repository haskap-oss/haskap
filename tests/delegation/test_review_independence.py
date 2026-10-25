# tests/delegation/test_review_independence.py
# Purpose: Checks reviewer independence through the delegation hierarchy: no model of a
#   family that wrote any of a candidate reviews it, and a reviewer's helpers are never
#   extra reviews.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The families that wrote a candidate are its builder's (every chain entry that
# ran its work) and those of every helper whose work the builder took, at any
# depth and on any connection. Changing models within a family, or moving
# between one company's subscription and API routes, creates no independence. A
# reviewer role's verdict is the only one for the role, and it is the role's
# own. These rules hold in the code that picks reviewers and accepts their
# verdicts (harness.review.blind, harness.review.families) and in the post-run
# check (harness.decide.postrun.check_review_independence).

from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path

import pytest

from harness.config import ModelSpec
from harness.decide import postrun
from harness.decide.gate import resolve_consensus
from harness.models import ReviewVerdict, Role, Verdict
from harness.review import families
from harness.review.blind import (
    BlindnessError,
    PartialReview,
    VerdictCollector,
    review_branch,
    select_reviewer_models,
)
from tests.support.reviews import substantive

_SNAPSHOTS = tempfile.TemporaryDirectory(prefix="haskap-test-snapshots-")


# Returns: A new temporary snapshot directory for candidate_id and slot.
def _snapshot_for(candidate_id: str, slot, *_) -> Path:
    return Path(tempfile.mkdtemp(prefix=f"{candidate_id}-{slot}-", dir=_SNAPSHOTS.name))


# Returns: A ModelSpec for model.
def _spec(model: str) -> ModelSpec:
    return ModelSpec(model=model, api_key_env="X_API_KEY")


# Returns: The configuration with the given security and architecture reviewer models.
def _pools(config, security, design=None):
    return config.model_copy(update={
        "security_reviewers": tuple(_spec(m) for m in security),
        "architecture_reviewers": tuple(_spec(m) for m in (design or security))})


# ------------------------------------------------------------------ the rule

# Models of the family that wrote the candidate are refused, one company's subscription
# and API models are one family, and an unrecognised family is never independent.
def test_changing_models_within_one_family_never_creates_independence():
    wrote = frozenset({families.model_family("glm-coding/glm-5.3")})
    assert wrote == {"zai"}
    for model in ("glm/glm-5.3", "glm/glm-5.2", "glm-coding/glm-5.3-flash",
                  "deepinfra/zai-org/GLM-4.5"):
        assert "zai family" in families.independence_problem(model, wrote), model
    # One company's subscription and API routes are one family.
    wrote = frozenset({families.model_family("anthropic/claude-sonnet-5")})
    assert families.independence_problem("anthropic/claude-opus-5", wrote)
    for model in ("openai/gpt-5.6-terra", "glm/glm-5.3", "kimi/kimi-k3"):
        assert families.independence_problem(model, wrote) == ""
    # A family nobody can name cannot be shown independent.
    assert "unrecognised" in families.independence_problem("", wrote)


# The families of the builder's helpers, nested ones included, count as authors, and a
# model of no recognised family is refused.
def test_a_helpers_family_counts_whatever_depth_and_connection_it_ran_at(build):
    wrote = build.model_copy(update={
        "model": "glm/glm-5.3", "family": "zai",
        "helpers": (("d1", "openai/gpt-5.6-terra", "openai", "c1"),
                    ("d2", "kimi/kimi-k3", "moonshot", "c2"))}).authoring_families   # d2 is nested
    assert {"zai", "openai", "moonshot"} <= wrote
    assert families.independence_problem("glm-coding/glm-5.3", wrote)
    assert families.independence_problem("openai/gpt-5.6-terra", wrote)
    # A model of no recognised family is never independent (fail closed).
    assert "unrecognised" in families.independence_problem(
        "deepinfra/meta-llama/Llama-3.3-70B-Instruct", wrote)


# A builder that ran on two chain entries wrote the candidate in both families.
def test_a_builder_that_moved_down_its_chain_wrote_the_candidate_in_every_family_it_ran(build):
    moved = build.model_copy(update={"model": "openai/gpt-5.6-terra", "family": "openai",
                                     "ran": ("anthropic/claude-sonnet-5",
                                             "openai/gpt-5.6-terra")})
    assert moved.authoring_families == {"openai", "anthropic"}
    assert build.authoring_families == {"openai"}


# ------------------------------------------------------------------ picking reviewers

# Reviewer selection picks only a family that wrote none of the candidate, keeps each
# helper's family out, and raises BlindnessError when no family is left.
def test_no_reviewer_is_chosen_from_a_family_that_wrote_any_of_the_candidate(build, config):
    cfg = _pools(config, ["glm/glm-5.3", "openai/gpt-5.6-terra", "anthropic/claude-opus-5",
                          "kimi/kimi-k3"])
    wrote = build.model_copy(update={
        "model": "glm-coding/glm-5.3", "family": "zai",
        "helpers": (("d1", "openai/gpt-5.6-terra", "openai", "c1"),
                    ("d2", "kimi/kimi-k3", "moonshot", "c2"))})       # d2 is a nested helper's
    chosen = select_reviewer_models(build=wrote, config=cfg)
    # The one family that wrote none of it.
    assert {s.model for s in chosen.values()} == {"anthropic/claude-opus-5"}
    # Each family that wrote any of it, alone, is kept out.
    for model, helper_row in (("openai/gpt-5.6-terra", ("d1", "openai/gpt-5.6-terra", "openai", "c")),
                              ("kimi/kimi-k3", ("d2", "kimi/kimi-k3", "moonshot", "c"))):
        only = _pools(config, [model, "anthropic/claude-opus-5"])
        got = select_reviewer_models(build=build.model_copy(update={"helpers": (helper_row,)}),
                                     config=only)
        assert all(s.model != model for s in got.values())
    # With nobody left (the builder also ran on Anthropic), it refuses rather
    # than falling back to a family that wrote it.
    with pytest.raises(BlindnessError, match="no security_reviewer model available"):
        select_reviewer_models(build=wrote.model_copy(update={"ran": ("anthropic/claude-sonnet-5",)}),
                               config=cfg)


# ------------------------------------------------------------------ the verdicts

# Returns: A substantive PASS verdict for role by model on packet.
def _verdict(packet, role, model, family="x", **kw):
    return ReviewVerdict(role=role, verdict=Verdict.PASS, **substantive(packet), model=model,
                         family=family, presented_sha256=packet.diff.sha256, **kw)


# The verdict collector refuses a second verdict for a role and any helper verdict, and
# seals once both roles have answered.
def test_a_reviewer_roles_verdict_is_the_only_one_for_the_role():
    # Returns: A passing verdict for role.
    def v(role, **kw):
        return ReviewVerdict(role=role, verdict=Verdict.PASS, reasoning="ok", model="m",
                             family="f", **kw)

    # Adds verdicts to a collector, checking the refusals.
    async def go():
        collector = VerdictCollector(expected=2, roles=(Role.SECURITY_REVIEWER,
                                                        Role.ARCHITECTURE_REVIEWER))
        await collector.add(v(Role.SECURITY_REVIEWER))
        # The same role's second verdict, such as one a helper's findings made.
        with pytest.raises(BlindnessError, match="only one for the role"):
            await collector.add(v(Role.SECURITY_REVIEWER))
        # A verdict that is no reviewer role's: a helper's is never one.
        with pytest.raises(BlindnessError, match="never a helper's"):
            await collector.add(v(Role.HELPER))
        assert not collector.sealed
        await collector.add(v(Role.ARCHITECTURE_REVIEWER))
        assert collector.sealed and len(collector.result()) == 2

    asyncio.run(go())


# A reviewer that worked through helpers gives one verdict for its role, and one role's
# verdict covers only that role at the gate.
def test_one_verdict_per_role_is_all_a_lead_reviewer_with_helpers_yields(ticket, build, config):
    cfg = _pools(config, ["kimi/kimi-k3"], ["anthropic/claude-opus-5"])
    helpers_asked: list[int] = []

    # Stand-in reviewer that notes helpers were asked and gives its role's verdict.
    async def lead_reviewer(packet, spec, role, snapshot, *_a, **_k):
        helpers_asked.append(5)             # however many it asked for, in its own run
        return _verdict(packet, role, spec.model)

    verdicts = asyncio.run(review_branch(
        round_no=1, ticket=ticket, build=build, config=cfg, reviewer=lead_reviewer,
        snapshot_for=_snapshot_for))
    assert sorted(v.role.value for v in verdicts) == ["architecture_reviewer", "security_reviewer"]
    outcome = resolve_consensus(branch=build.branch, verdicts=verdicts[:1], expected=2,
                                missing_roles=[Role.ARCHITECTURE_REVIEWER])
    assert not outcome.approved, "one role's verdict, however it was helped, covers one role"


# A verdict whose answering model is of the builder's or a nested helper's family,
# stamped with such a family, or of an unrecognised family, is refused, leaving that
# role missing.
@pytest.mark.parametrize("model, family, why", [
    ("glm/glm-5.3", "zai", "wrote part of this candidate"),          # the builder's family
    ("kimi/kimi-k3", "moonshot", "wrote part of this candidate"),    # a nested helper's family
    ("anthropic/claude-opus-5", "zai", "stamped with the zai family"),
    ("deepinfra/meta-llama/Llama-3.3-70B-Instruct", "meta", "unrecognised model family"),
])
def test_a_verdict_from_a_family_that_wrote_the_candidate_is_not_accepted(
        model, family, why, ticket, build, config):
    cfg = _pools(config, ["openai/gpt-5.6-terra"], ["anthropic/claude-opus-5"])
    wrote = build.model_copy(update={
        "model": "glm-coding/glm-5.3", "family": "zai",
        "helpers": (("d1", "kimi/kimi-k3", "moonshot", "c1"),)})

    # Stand-in reviewer: the security reviewer answers with the parametrized model and
    # family.
    async def reviewer(packet, spec, role, snapshot, *_a, **_k):
        if role is Role.SECURITY_REVIEWER:
            return _verdict(packet, role, model, family=family)
        return _verdict(packet, role, spec.model)

    with pytest.raises(PartialReview) as err:
        asyncio.run(review_branch(round_no=1, ticket=ticket, build=wrote, config=cfg,
                                  reviewer=reviewer, snapshot_for=_snapshot_for))
    assert [v.role for v in err.value.verdicts] == [Role.ARCHITECTURE_REVIEWER]
    assert err.value.missing_roles == (Role.SECURITY_REVIEWER,)
    assert why in str(err.value.exceptions[0])


# A reviewer that answers for another role is refused as a blindness break naming both
# roles.
def test_a_verdict_for_another_role_is_not_accepted(ticket, build, config):
    cfg = _pools(config, ["kimi/kimi-k3"], ["anthropic/claude-opus-5"])

    # Stand-in reviewer that always answers as the security reviewer.
    async def reviewer(packet, spec, role, snapshot, *_a, **_k):
        # The architecture reviewer answers as if it were the security one too.
        return _verdict(packet, Role.SECURITY_REVIEWER, spec.model)

    with pytest.raises(PartialReview) as err:
        asyncio.run(review_branch(round_no=1, ticket=ticket, build=build, config=cfg,
                                  reviewer=reviewer, snapshot_for=_snapshot_for))
    # Refused as a blindness break that names both roles: the one asked and the one it answered for.
    assert any(isinstance(e, BlindnessError) and Role.ARCHITECTURE_REVIEWER.value in str(e)
               and Role.SECURITY_REVIEWER.value in str(e) for e in err.value.exceptions)


# ------------------------------------------------------------------ the post-run check

# Returns: An audit with one build event (builder family, helpers, chain entries ran),
#   the integrated records and the given verdicts for candidate-a.
def _audit(*, verdicts, builder_family="zai", helpers=(), ran=(), integrated=()):
    build = {"event": "build", "ticket_id": "T-1", "round": 1, "candidate_id": "candidate-a",
             "builder_id": "builder-glm", "model": "glm/glm-5.3", "family": builder_family,
             "helpers": [dict(h) for h in helpers], "ran": list(ran)}
    out = [build, *integrated]
    for role, model, family in verdicts:
        out.append({"event": "verdict", "ticket_id": "T-1", "round": 1,
                    "candidate_id": "candidate-a", "role": role, "model": model, "family": family})
    return out


# The post-run check passes independent reviewers and fails a reviewer of the builder's,
# a helper's, a chain entry's or an integrated helper's family, a second verdict for a
# role, and a helper's verdict; such a run fails integrity.
def test_the_run_is_failed_by_a_reviewer_of_a_family_that_wrote_the_candidate():
    ok = _audit(verdicts=[("security_reviewer", "openai/gpt-5.6-terra", "openai"),
                          ("architecture_reviewer", "anthropic/claude-opus-5", "anthropic")],
                helpers=[{"node": "d1", "model": "kimi/kimi-k3", "family": "moonshot"}])
    assert postrun.check_review_independence(ok) == []

    # Returns: The invariants the post-run independence check reports for audit.
    def invariants(audit):
        return {v.invariant for v in postrun.check_review_independence(audit)}

    # The builder's own family, under another model of it.
    assert invariants(_audit(verdicts=[("security_reviewer", "glm-coding/glm-5.3-flash", "zai")]
                             )) == {"review-independence"}
    # A helper's, at any depth (the build lists every integrated helper).
    assert invariants(_audit(
        verdicts=[("security_reviewer", "kimi/kimi-k3", "moonshot")],
        helpers=[{"node": "d2", "model": "kimi/kimi-k3", "family": "moonshot"}]
    )) == {"review-independence"}
    # A family the builder ran on after leaving its primary.
    assert invariants(_audit(
        verdicts=[("security_reviewer", "anthropic/claude-opus-5", "anthropic")],
        ran=["anthropic/claude-sonnet-5", "glm/glm-5.3"])) == {"review-independence"}
    # A family the delegation tree says ran an integrated helper's work.
    assert invariants(_audit(
        verdicts=[("security_reviewer", "openai/gpt-5.6-terra", "openai")],
        integrated=[{"event": "delegation_integrated", "node_id": "d1",
                     "builder_id": "builder-glm", "families": ["openai", "anthropic"]}]
    )) == {"review-independence"}
    # A second verdict for a role, and one by a helper: never an additional review.
    assert invariants(_audit(verdicts=[("security_reviewer", "openai/gpt-5.6-terra", "openai"),
                                       ("security_reviewer", "anthropic/claude-opus-5",
                                        "anthropic")])) == {"review-independence"}
    assert invariants(_audit(verdicts=[("helper", "openai/gpt-5.6-terra", "openai")])
                      ) == {"review-independence"}
    # Required, not informational: such a run does not validate.
    from harness.decide import integrity

    v = postrun.check_review_independence(_audit(
        verdicts=[("security_reviewer", "glm/glm-5.2", "zai")]))
    assert integrity.classify([{"invariant": x.invariant, "detail": x.detail}
                               for x in v])["state"] == "failed"


# A helper's verdict or a role's second verdict is not a review: it neither stands in
# for a missing reviewer nor raises the count, and a set that carries one cannot
# approve.
def test_a_verdict_that_is_not_a_reviewer_roles_own_never_helps_a_set_approve():
    from harness.decide import gate

    # Returns: A passing verdict for role.
    def v(role):
        return ReviewVerdict(role=role, verdict=Verdict.PASS, reasoning="ok", model="m",
                             family="f", checked=("a.py",))

    both = [v(Role.SECURITY_REVIEWER), v(Role.ARCHITECTURE_REVIEWER)]
    clean = resolve_consensus(branch="b", verdicts=both, expected=2)
    assert clean.approved and clean.foreign_roles == ()
    assert gate.not_reviews(both) == []
    # A helper's "review" beside both reviewers' own.
    extra = resolve_consensus(branch="b", verdicts=[*both, v(Role.HELPER)], expected=2)
    assert not extra.approved and extra.foreign_roles == (Role.HELPER,)
    coverage = next(f for f in gate.reviewer_findings(extra)
                    if f.check == "reviewer_coverage")
    assert not coverage.passed and f"({Role.HELPER.value})" in coverage.detail, coverage.detail
    # A helper's does not stand in for the reviewer that did not answer.
    standing_in = resolve_consensus(branch="b", verdicts=[v(Role.SECURITY_REVIEWER),
                                                          v(Role.HELPER)], expected=2,
                                    missing_roles=[Role.ARCHITECTURE_REVIEWER])
    assert not standing_in.approved
    # A second verdict for one role.
    twice = resolve_consensus(branch="b", verdicts=[*both, v(Role.SECURITY_REVIEWER)], expected=2)
    assert not twice.approved and twice.foreign_roles == (Role.SECURITY_REVIEWER,)
