# tests/planning/test_fallback_chains.py
# Purpose: Checks model-level fallback within a family (config chains and review_branch) and that
#   it never weakens reviewer separation.
# Used by: pytest (scripts/run_tests.py collects it).
# Separation is keyed on training family, so another model of the same family standing in for a
# failed one keeps the guarantee: no reviewer is from its builder's family (co-reviewers may
# share a family). By the time an exception reaches the review, the configured model has spent
# its backoff retries, so the next model in its family chain is tried; when the chain is spent
# the slot is lost. No fallback changes family: reviewers come from the families the builder is
# not, so no spare family exists. Chains come from the shipped config/pipeline.yaml; reviewers
# are stand-in callables passed to harness.review.blind.review_branch.

from __future__ import annotations

import asyncio
import itertools
from pathlib import Path

import pytest

from harness.config import ModelSpec, load_config
from harness.models import BuildResult, Diff, SuiteResults, Verdict
from harness.review.blind import (
    BlindnessError,
    PartialReview,
    review_branch,
    select_reviewer_models,
)
from harness.review.families import model_family
from tests.support.reviews import substantive

ROOT = Path(__file__).resolve().parents[2]


# Provides the shipped config/pipeline.yaml, loaded once (module-scoped).
@pytest.fixture(scope="module")
def shipped():
    return load_config(ROOT / "config/pipeline.yaml")


# Returns: a passing BuildResult on model (family from model_family) with a one-file diff.
def _build(model: str, builder_id: str = "b") -> BuildResult:
    return BuildResult(
        builder_id=builder_id, approach_id="A1", branch="harness/run/x",
        model=model, family=model_family(model), worktree_path="/tmp/x",
        diff=Diff(patch="p", files=("src/a.py",), lines_changed=1),
        test_results=SuiteResults(passed=True, command="t", summary="ok"))


# Returns: a new temporary directory named after the candidate and slot, as a review snapshot.
# Side effects: creates the directory and does not remove it.
def _snapshot_for(candidate_id, slot, *_):
    import tempfile
    return Path(tempfile.mkdtemp(prefix=f"{candidate_id}-{slot}-"))


# --------------------------------------------------------------------------
# The chains themselves
# --------------------------------------------------------------------------

# Every fallback of every model spec in the shipped config is in its head model's family: the
# whole safety argument for model-level fallback.
def test_a_fallback_never_leaves_its_family(shipped):
    for spec in shipped.all_specs():
        head = model_family(spec.model)
        for alt in spec.fallbacks:
            assert model_family(alt) == head, (
                f"{alt!r} is family {model_family(alt)!r}, not {head!r}")


# The load-time check refuses a reviewer whose fallback is in another family, which would defeat
# separation on a path rarely exercised.
def test_a_cross_family_chain_is_refused_at_load(shipped):
    from harness.config import _assert_fallbacks_stay_in_family

    bad = shipped.model_copy(update={"security_reviewers": (
        ModelSpec(model="openai/gpt-5.4",
                  fallbacks=("anthropic/claude-sonnet-4-6",)),)})
    with pytest.raises(ValueError, match="must stay in family"):
        _assert_fallbacks_stay_in_family(bad)


# The load-time check refuses a chain that repeats its own model: a no-op posing as a fallback.
def test_a_duplicate_in_a_chain_is_refused(shipped):
    from harness.config import _assert_fallbacks_stay_in_family

    bad = shipped.model_copy(update={"security_reviewers": (
        ModelSpec(model="openai/gpt-5.4", fallbacks=("openai/gpt-5.4",)),)})
    with pytest.raises(ValueError, match="duplicate"):
        _assert_fallbacks_stay_in_family(bad)


# No entry of a shipped reviewer chain is a small-tier variant (mini, nano, flash, ...), matched
# on name tokens: a fallback reviewer that cannot review is worse than a missing one.
def test_no_chain_entry_is_a_small_variant(shipped):
    # Tokens, not substrings: "gemini" contains "mini".
    banned = {"mini", "nano", "flash", "lite", "haiku", "luna", "small", "embed"}
    for pool in (shipped.security_reviewers, shipped.architecture_reviewers):
        for spec in pool:
            for model in spec.chain():
                tokens = set(model.lower().split("/")[-1].replace(".", "-").split("-"))
                assert not (tokens & banned), f"{model} is a small-tier variant"


# Every model of a shipped reviewer chain is asked with at most the head's max_output_tokens
# (a fallback inherits the head's ceiling, lowered to its own documented limit).
def test_a_fallback_is_clamped_to_what_the_model_accepts(shipped):
    for pool in (shipped.security_reviewers, shipped.architecture_reviewers):
        for spec in pool:
            for model in spec.chain():
                assert spec.at(model).max_output_tokens <= spec.max_output_tokens


# ModelSpec.at lowers the ceiling to the target's documented limit (64000 for Claude Opus 4.5)
# and leaves an unknown model's ceiling unchanged; lowering never fails a request a higher one
# would serve.
def test_clamping_only_ever_lowers_the_ceiling():
    spec = ModelSpec(model="anthropic/claude-sonnet-4-6", max_output_tokens=128000)
    assert spec.at("anthropic/claude-opus-4-5").max_output_tokens == 64000
    # And an unknown model is left alone rather than guessed at.
    assert spec.at("anthropic/claude-not-a-real-model").max_output_tokens == 128000


# --------------------------------------------------------------------------
# Separation under every fallback path
# --------------------------------------------------------------------------

# Asserts that no reviewer model is in the builder's family, checked on the substituted models.
# Co-reviewers may share a family (on a two-family pool they always do).
def _assert_separated(builder_model: str, reviewer_models: dict):
    builder = model_family(builder_model)
    fams = [model_family(m) for m in reviewer_models.values()]
    assert builder not in fams, f"a reviewer is in the builder's family {builder!r}"


# For every shipped builder and every combination of positions in its reviewers' chains, no
# reviewer is in the builder's family.
def test_separation_holds_at_every_position_of_every_chain(shipped):
    checked = 0
    for builder in shipped.builders:
        build = _build(builder.llm.model, builder.id)
        chosen = select_reviewer_models(build=build, config=shipped)
        chains = {role: spec.chain() for role, spec in chosen.items()}
        for combo in itertools.product(*chains.values()):
            picked = dict(zip(chains.keys(), combo))
            _assert_separated(builder.llm.model, picked)
            checked += 1
    assert checked >= len(shipped.builders) * 2, (
        f"only {checked} combinations exercised")


# With the family its reviewers come from marked unavailable, reviewer selection for each
# builder raises BlindnessError rather than choose from the builder's own family.
def test_a_whole_family_unavailable_is_refused_not_reviewed_by_the_builders_own(shipped):
    for builder, down in itertools.product(shipped.builders,
                                           ("openai", "anthropic")):
        if model_family(builder.llm.model) == down:
            continue
        build = _build(builder.llm.model, builder.id)
        with pytest.raises(BlindnessError):
            select_reviewer_models(build=build, config=shipped, unavailable={down})


# --------------------------------------------------------------------------
# Runtime behaviour
# --------------------------------------------------------------------------

# Runs review_branch for build with a stand-in reviewer and attempt naming.
# Inputs: fail_models fail with a 503 (BudgetExceeded instead when budget_stop); recorded are the
#   models the resumed run recorded failing on this call; events collects each substitution;
#   asked, when given, collects every model asked.
# Returns: the verdicts review_branch returns.
def _run(config, ticket, build, *, fail_models: set[str], events: list,
         recorded: set[str] = frozenset(), asked: list | None = None, round_no: int = 1,
         budget_stop: bool = False):
    from harness.models import ReviewVerdict
    from harness.review.blind import Attempt

    # Stand-in reviewer: records the model asked, fails for fail_models, else returns a PASS.
    async def reviewer(packet, spec, role, snapshot, *_):
        if asked is not None:
            asked.append(spec.model)
        if spec.model in fail_models:
            if budget_stop:
                from harness.record.budget import BudgetExceeded
                raise BudgetExceeded("stage 'review'", 2.6, 2.5, "USD", stage="review")
            raise RuntimeError(f"{spec.model}: 503 high demand")
        return ReviewVerdict(role=role, verdict=Verdict.PASS, model=spec.model,
                             family=model_family(spec.model), **substantive(packet),
                             presented_sha256=packet.diff.sha256)

    # Names each call's conversation by role, model and round, with a recorded failure for the
    # models in recorded.
    def attempt(packet, role, spec, round_no):
        return Attempt(conversation_id=f"conv-{role.value}-{spec.model}-r{round_no}",
                       recorded_failure=("recorded then: 503" if spec.model in recorded
                                         else None))

    return asyncio.run(review_branch(round_no=round_no,
        ticket=ticket, build=build, config=config, reviewer=reviewer,
        snapshot_for=_snapshot_for, on_substitution=events.append, attempt=attempt))


# With the OpenAI head model failing, an Anthropic builder's two reviews still arrive, all from
# OpenAI models, and the first substitution names the failed model.
def test_a_failed_model_falls_back_within_its_family(shipped, ticket):
    events: list = []
    build = _build("anthropic/claude-sonnet-4-6", "builder-anthropic")
    verdicts = _run(shipped, ticket, build,
                    fail_models={"openai/gpt-5.6-terra"}, events=events)

    assert len(verdicts) == 2
    assert len(events) >= 1, events
    assert events[0]["failed_model"] == "openai/gpt-5.6-terra"
    # The family did not change, so separation was never in question.
    assert {v.family for v in verdicts} == {"openai"}


# The substitution event names the failed family, the 503 error and a reviewer role.
def test_the_event_names_the_failed_model_and_the_error(shipped, ticket):
    events: list = []
    build = _build("anthropic/claude-sonnet-4-6", "builder-anthropic")
    _run(shipped, ticket, build,
         fail_models={"openai/gpt-5.6-terra"}, events=events)
    e = events[0]
    assert e["failed_family"] == "openai"
    assert "503" in e["error"]
    assert e["role"] in ("security_reviewer", "architecture_reviewer")


# When the reviewers' whole chain fails, every chain model is recorded as failed and the review
# ends as a PartialReview naming the missing roles, never a reviewer from another family.
# Both slots of an Anthropic builder draw from the same OpenAI chain, so both are lost.
def test_an_exhausted_chain_loses_the_slot_rather_than_changing_family(
        shipped, ticket):
    events: list = []
    build = _build("anthropic/claude-sonnet-4-6", "builder-anthropic")
    other = next(s for s in shipped.architecture_reviewers
                  if model_family(s.model) == "openai")
    with pytest.raises(PartialReview) as caught:
        _run(shipped, ticket, build, fail_models=set(other.chain()), events=events)

    # The whole chain was walked before the slot was given up.
    assert {e["failed_model"] for e in events} == set(other.chain())
    # PartialReview names the roles lost (verdicts that do arrive ride along on it).
    assert caught.value.missing_roles, "no role was reported missing"


# Returns: the shipped architecture reviewer spec whose head model is in the OpenAI family.
def _other_family_reviewer(shipped):
    return next(s for s in shipped.architecture_reviewers
                if model_family(s.model) == "openai")


# A fresh failure in the second review round is recorded as not replayed, with that call's
# conversation id (named for its round), so a resume never skips a model for another round.
def test_a_fresh_substitution_names_the_call_that_failed(shipped, ticket):
    events: list = []
    build = _build("anthropic/claude-sonnet-4-6", "builder-anthropic")
    other = _other_family_reviewer(shipped)
    _run(shipped, ticket, build, fail_models={other.model}, events=events, round_no=2)
    assert events[0]["replayed"] is False
    # The role is read from the event rather than assumed: with both reviewers
    # drawn from one family, either slot may be the one that fails first.
    role = getattr(events[0]["role"], "value", events[0]["role"])
    assert events[0]["conversation_id"] == f"conv-{role}-{other.model}-r2"


# On resume, a model the resumed run recorded failing is not asked again: the next chain model
# answers, and each skip is a replayed substitution with the recorded error and conversation id.
def test_a_resume_does_not_ask_a_model_the_origin_recorded_failing(shipped, ticket):
    events: list = []
    asked: list = []
    build = _build("anthropic/claude-sonnet-4-6", "builder-anthropic")
    other = _other_family_reviewer(shipped)
    verdicts = _run(shipped, ticket, build, fail_models=set(), events=events,
                    recorded={other.model}, asked=asked)

    assert other.model not in asked
    assert other.chain()[1] in asked
    assert len(verdicts) == 2
    # One event per slot that moved off the recorded model; both reviewers come from one family, so
    # both may.
    assert events and all(e["replayed"] is True for e in events)
    for e in events:
        assert e["failed_model"] == other.model
        assert e["error"] == "recorded then: 503"
        role = getattr(e["role"], "value", e["role"])
        assert e["conversation_id"] == f"conv-{role}-{other.model}-r1"


# With every chain model recorded failing, only the last is asked, so a resume can still get the
# verdict it stopped for; the others are replayed as failed for each slot.
def test_the_last_model_in_a_chain_is_asked_whatever_the_origin_recorded(
        shipped, ticket):
    events: list = []
    asked: list = []
    build = _build("anthropic/claude-sonnet-4-6", "builder-anthropic")
    other = _other_family_reviewer(shipped)
    _run(shipped, ticket, build, fail_models=set(), events=events,
         recorded=set(other.chain()), asked=asked)
    assert other.chain()[-1] in asked
    assert not set(other.chain()[:-1]) & set(asked)
    assert events and all(e["replayed"] is True for e in events)
    # Every entry but the last is replayed as failed, per slot that used it.
    per_slot = len(other.chain()) - 1
    assert len(events) % per_slot == 0, (len(events), per_slot)


# When every model answers, two verdicts arrive and no substitution is recorded.
def test_nothing_is_recorded_when_every_model_answers(shipped, ticket):
    events: list = []
    build = _build("anthropic/claude-sonnet-4-6", "builder-anthropic")
    verdicts = _run(shipped, ticket, build, fail_models=set(), events=events)
    assert len(verdicts) == 2
    assert events == []


# load_config itself refuses a config whose OpenAI security reviewer falls back to Anthropic,
# so the family check runs on loading and not only when called directly.
def test_load_config_itself_refuses_a_bad_chain(tmp_path):
    import shutil

    import yaml

    agents = yaml.safe_load((ROOT / "config/agents.yaml").read_text())
    # An OpenAI reviewer that falls back to Anthropic: separation would
    # silently break the moment OpenAI had a bad day, because an anthropic
    # builder's reviewers are drawn from openai.
    agents["security_reviewers"][1]["fallbacks"] = ["anthropic/claude-sonnet-4-6"]
    (tmp_path / "agents.yaml").write_text(yaml.safe_dump(agents))

    pipeline = yaml.safe_load((ROOT / "config/pipeline.yaml").read_text())
    pipeline["agents"] = "agents.yaml"
    (tmp_path / "pipeline.yaml").write_text(yaml.safe_dump(pipeline))
    shutil.copy(ROOT / "config/pipeline.yaml", tmp_path / "_orig.yaml")

    with pytest.raises(ValueError, match="must stay in family"):
        load_config(tmp_path / "pipeline.yaml")


# A spent review ceiling raised by a reviewer stops the review as a budget stop: no substitution
# is recorded and the next chain model is not asked.
def test_a_budget_stop_is_not_a_model_failure_and_walks_no_chain(shipped, ticket):
    from harness.record.budget import find_budget_error

    events: list = []
    asked: list = []
    build = _build("anthropic/claude-sonnet-4-6", "builder-anthropic")
    other = _other_family_reviewer(shipped)
    with pytest.raises(BaseException) as caught:
        _run(shipped, ticket, build, fail_models={other.model}, events=events,
             asked=asked, budget_stop=True)
    assert find_budget_error(caught.value) is not None
    assert events == [], "a budget stop recorded as a provider failure"
    assert other.chain()[1] not in asked


# A removed Gemini model is refused as a ModelSpec model and as a fallback, with the reason;
# nothing stands in for it.
@pytest.mark.parametrize("model", ["gemini/gemini-3.1-pro-preview", "vertex_ai/gemini-3-pro"])
def test_a_removed_provider_is_refused_with_its_reason_and_nothing_is_substituted(model):
    with pytest.raises(ValueError, match="no longer supported by Haskap"):
        ModelSpec(model=model)
    with pytest.raises(ValueError, match="fallback .*no longer supported"):
        ModelSpec(model="anthropic/claude-sonnet-5", fallbacks=(model,))


# Validation refuses a saved definition with an agent's chain on Gemini, at that agent's chain,
# with unsupported_model's reason.
def test_a_saved_workflow_naming_a_removed_provider_is_refused_clearly(shipped):
    from harness.workflow import definition as wf

    d = wf.default_definition(shipped, ROOT / "config" / "pipeline.yaml")
    slot = next(iter(d["parameters"]["agents"]))
    d["parameters"]["agents"][slot]["chain"] = [
        {"route": "gemini", "model": "gemini/gemini-3.1-pro-preview"}]
    with pytest.raises(wf.WorkflowError) as exc:
        wf.validate(d, shipped, ROOT / "config" / "pipeline.yaml")
    from harness.config import unsupported_model

    why = unsupported_model("gemini/gemini-3.1-pro-preview")
    assert why and any(p.path == f"parameters.agents.{slot}.chain" and why in p.message
                       for p in exc.value.problems), exc.value.problems
