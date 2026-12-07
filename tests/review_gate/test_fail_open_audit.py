# tests/review_gate/test_fail_open_audit.py
# Purpose: Checks that the components that return a decision fail closed: the gate, family
#   separation and the budget. Each must resolve to deny, block or error; none may default to
#   allow.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

# --------------------------------------------------------------------- gate

# Checks that the gate fails with no review verdicts.
def test_gate_with_no_verdicts_fails_closed(config, diff):
    from harness.checks.gate import evaluate, resolve_consensus

    result = evaluate(
        diff=diff, outcome=resolve_consensus(branch="b", verdicts=[]),
        check_results={}, human_approved=True, config=config.gate,
    )
    assert not result.passed


# Checks that the gate fails when no check reported a result, even with two passes.
def test_gate_missing_check_result_fails_closed(config, diff):
    from harness.checks.gate import evaluate, resolve_consensus
    from harness.models import ReviewVerdict, Role, Verdict

    outcome = resolve_consensus(
        branch="b",
        verdicts=[
            ReviewVerdict(role=r, verdict=Verdict.PASS, reasoning="r", model="m",
                          family="f", diff_sha256=diff.sha256)
            for r in (Role.SECURITY_REVIEWER, Role.ARCHITECTURE_REVIEWER)
        ],
    )
    result = evaluate(
        diff=diff, outcome=outcome, check_results={}, human_approved=True,
        config=config.gate,
    )
    assert not result.passed


# Models of families Haskap does not support, bare and behind a hosting
# prefix: each is an unrecognised family, never its first path segment.
UNSUPPORTED = ("", "deepinfra/Qwen/Qwen3", "deepinfra/deepseek-ai/DeepSeek-V3.1",
               "deepseek/deepseek-chat", "together_ai/meta-llama/Llama-3.3-70B",
               "mistral/mistral-large", "openrouter/x-ai/grok-4",
               "bedrock/cohere.command-r", "deepinfra/unknown-model")
SUPPORTED = {"anthropic/claude-sonnet-5": "anthropic", "claude-code/claude-opus-5-5": "anthropic",
             "openai/gpt-5.6-terra": "openai", "chatgpt/gpt-6-astra": "openai",
             "kimi/kimi-k3": "moonshot", "kimi-code/k3": "moonshot",
             "glm/glm-5.3": "zai", "glm-coding/glm-5.3-flash": "zai",
             # The Qwen API (Alibaba Cloud Model Studio) serves Qwen's family.
             "qwen/qwen3-coder": "qwen", "qwen/qwen3.8-max": "qwen",
             # The Gemini API (Google's own key connection, 202d71e1) serves Google's family.
             "gemini/gemini-3.1-pro-preview": "google", "gemini/gemini-4-flash": "google"}


# Checks that a model of no supported family is unknown, bare or behind a hosting
# prefix, and that reviewer separation refuses it as builder or reviewer, and two of
# one unknown family.
@pytest.mark.parametrize("model", UNSUPPORTED)
def test_an_unsupported_family_is_unknown_and_separation_is_never_judged_for_it(model):
    from harness.review.families import (
        UNKNOWN_FAMILY,
        FamilySeparationError,
        assert_reviewer_separation,
        model_family,
    )

    assert model_family(model) == UNKNOWN_FAMILY
    for builder, reviewer in ((model, "anthropic/claude-sonnet-5"),
                              ("anthropic/claude-sonnet-5", model)):
        with pytest.raises(FamilySeparationError, match="unrecognised family"):
            assert_reviewer_separation(builder_model=builder, reviewer_models={"sec": reviewer},
                                       branch="b")
    # Two models of one unsupported family are no more separable than one.
    with pytest.raises(FamilySeparationError):
        assert_reviewer_separation(builder_model=model, reviewer_models={"sec": model},
                                   branch="b")


# Checks that each supported model route maps to its family and that separation
# refuses a reviewer of the builder's family and accepts any other.
def test_each_supported_family_is_recognised_on_each_of_its_routes_and_separates():
    from harness.review.families import (
        FamilySeparationError,
        assert_reviewer_separation,
        model_family,
    )

    assert {m: model_family(m) for m in SUPPORTED} == SUPPORTED
    for builder, fam in SUPPORTED.items():
        for reviewer, other in SUPPORTED.items():
            if other == fam:
                with pytest.raises(FamilySeparationError, match="shares family"):
                    assert_reviewer_separation(builder_model=builder,
                                               reviewer_models={"sec": reviewer}, branch="b")
            else:
                assert_reviewer_separation(builder_model=builder,
                                           reviewer_models={"sec": reviewer}, branch="b")


# ------------------------------------------------------------------- budget

# Checks that the ledger raises BudgetExceeded once spend passes the run ceiling.
def test_budget_overrun_raises_rather_than_warning():
    from harness.record.budget import BudgetExceeded, Ledger

    led = Ledger(run_usd_ceiling=1.0)
    led.charge(stage="build", role="b", cost_usd=2.0)
    with pytest.raises(BudgetExceeded):
        led.check()
