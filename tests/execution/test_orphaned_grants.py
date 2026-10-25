# tests/execution/test_orphaned_grants.py
# Purpose: Checks that a role conversation that dies mid-flight is still charged to the ledger
#   and keeps its grant on its span, so postrun.check_unmetered_spend can reconcile its calls.
# Used by: pytest (scripts/run_tests.py collects it).
# A conversation can complete billable calls and then die (for example on a provider 503).
# If run_role raised without handing over the conversation, the span would close with no
# grant and zero cost and the ledger would charge nothing, so the spend would be invisible
# to every ceiling.

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest

from harness.agents import sdk_stages
from harness.decide import postrun
from harness.models import Role
from harness.record.budget import Ledger
from harness.record.observability import TraceLog, Tracer


# Stands in for the SDK's ConversationRunError wrapping a provider 503.
class ProviderDied(RuntimeError):
    pass


# Builds a mock conversation whose combined metrics report the given cost and tokens,
# as for the turns that completed.
def _conversation(cost: float, tin: int, tout: int):
    conv = MagicMock()
    usage = MagicMock(prompt_tokens=tin, completion_tokens=tout)
    metrics = MagicMock(accumulated_cost=cost, accumulated_token_usage=usage)
    conv.conversation_stats.get_combined_metrics.return_value = metrics
    return conv


# Builds a stand-in run_role that hands its grant and a conversation with the given usage
# to the caller's sinks, then raises ProviderDied.
# Returns: the async stand-in.
def _dying_role(*, grant: str, cost: float, tin: int, tout: int):
    # The stand-in run_role: fills grant_sink and conversation_sink when given, then raises.
    async def fake(**kwargs):
        if kwargs.get("grant_sink") is not None:
            kwargs["grant_sink"].append(grant)
        if kwargs.get("conversation_sink") is not None:
            kwargs["conversation_sink"].append(_conversation(cost, tin, tout))
        raise ProviderDied("503 after four completed calls")
    return fake


GEMINI = "gemini/gemini-3.1-pro-preview"


# Returns: what the ledger charges for these tokens at the price table's GEMINI prices,
# whatever cost the SDK reported.
def _calculated(tin: int, tout: int) -> float:
    from harness.record import prices

    return prices.price_of(GEMINI).cost(prices.Usage(prompt=tin, output=tout))


# Provides a Ledger with a $25 run ceiling and an $18 review-stage ceiling.
@pytest.fixture
def ledger():
    return Ledger(run_usd_ceiling=25.0,
                  stage_usd_ceilings={"review": 18.0})


# Runs run_traced_role for a review stage over a run_role that dies after spending
# 60,000 prompt and 14,704 output tokens, and expects ProviderDied.
# Side effects: charges `ledger`; records a span when `tracer` is given.
def _run_and_die(monkeypatch, ledger, tracer=None, span_ids=None):
    monkeypatch.setattr(
        sdk_stages, "run_role",
        _dying_role(grant="grant-4bde0a1f", cost=0.42, tin=60_000, tout=14_704))
    with pytest.raises(ProviderDied):
        asyncio.run(sdk_stages.run_traced_role(
            stage="review", role=Role.ARCHITECTURE_REVIEWER,
            tracer=tracer, ledger=ledger, span_ids=span_ids,
            spec=MagicMock(model=GEMINI),
            message="m", response_schema=MagicMock(), config=MagicMock(),
            config_path=MagicMock(), max_budget_usd=1.0,
        ))


# A conversation that dies is still charged: its tokens and price reach the ledger and its stage.
def test_a_conversation_that_dies_is_still_charged(monkeypatch, ledger):
    _run_and_die(monkeypatch, ledger)

    assert ledger.usd == pytest.approx(_calculated(60_000, 14_704)) and ledger.usd > 0, (
        f"spend before the failure was not charged (ledger has ${ledger.usd})")
    assert ledger.tokens == 74_704, (
        f"{ledger.tokens:,} tokens charged; the completed calls were 74,704")
    assert ledger.usd_by_stage["review"] == pytest.approx(ledger.usd)


# Charging an overspend while unwinding does not raise BudgetExceeded: the provider failure
# stays the raised error, the overspend is recorded and the hold is released.
def test_the_failure_is_not_replaced_by_a_budget_error(monkeypatch):
    tiny = Ledger(run_usd_ceiling=1.0,
                  stage_usd_ceilings={"review": 1.0})
    monkeypatch.setattr(
        sdk_stages, "run_role",
        _dying_role(grant="grant-4bde0a1f", cost=9.99, tin=5_000_000, tout=14_704))
    # Admitted, then dead after spending far past its hold: ProviderDied, not
    # BudgetExceeded, so the original cause survives.
    with pytest.raises(ProviderDied):
        asyncio.run(sdk_stages.run_traced_role(
            stage="review", role=Role.ARCHITECTURE_REVIEWER,
            tracer=None, ledger=tiny, spec=MagicMock(model=GEMINI),
            message="m", response_schema=MagicMock(), config=MagicMock(),
            config_path=MagicMock(),
        ))
    assert tiny.usd == pytest.approx(_calculated(5_000_000, 14_704)) and tiny.usd > 1.0, \
        "the overspend was not recorded"
    assert tiny.holds == {}, "the hold was not released"


# On the traced path the dead conversation's span keeps its grant and tokens, the ledger is
# charged, and the real unmetered-spend invariant reconciles the proxy's calls and reports nothing.
def test_the_span_keeps_its_grant_so_the_invariant_can_see_it(
        monkeypatch, ledger, tmp_path):
    tracer = Tracer(TraceLog(tmp_path, "run-x"))
    _run_and_die(monkeypatch, ledger, tracer=tracer, span_ids=[])

    spans = tracer.log.read()
    assert spans, "the dead conversation left no span at all"
    span = spans[-1]
    assert span.get("grant_id") == "grant-4bde0a1f", (
        "the span closed without its grant, so its calls are unattributable")
    assert span.get("outcome") == "error"
    assert (span.get("tokens_in") or 0) + (span.get("tokens_out") or 0) == 74_704
    # The traced path must charge too. Asserted here because the untraced test
    # above cannot see it: they are two separate branches.
    assert ledger.usd == pytest.approx(_calculated(60_000, 14_704)), "the traced path charged nothing"
    assert ledger.tokens == 74_704

    # The proxy saw the same four calls. With the grant on the span, the
    # invariant reconciles them and stays quiet.
    calls = [{"grant_id": "grant-4bde0a1f", "tokens": n, "status": 200,
              "role": "architecture_reviewer", "route": "/v1/messages",
              "reason": ""}
             for n in (15095, 17446, 20983, 21180)]
    assert postrun.check_unmetered_spend(spans, calls) == [], (
        "the invariant still reports unmetered spend after it was charged")


# Without the grant on the span, check_unmetered_spend reports the proxy's calls as unmetered spend.
def test_the_invariant_sees_it_when_the_grant_is_lost(ledger):
    spans = [{"grant_id": None, "tokens_in": 0, "tokens_out": 0}]
    calls = [{"grant_id": "grant-4bde0a1f", "tokens": n, "status": 200,
              "role": "architecture_reviewer", "route": "/v1/messages",
              "reason": ""}
             for n in (15095, 17446, 20983, 21180)]
    v = postrun.check_unmetered_spend(spans, calls)
    assert v and v[0].invariant == "unmetered-spend"


# The real run_role puts the conversation in the caller's sink before arun() can raise, so
# turns that ran before a failure can be charged. The tests above all stub run_role.
def test_run_role_hands_over_the_conversation_before_it_can_fail(monkeypatch, config,
                                                                 tmp_path):
    from tests.support.real_run_role import drive

    sink: list = []
    with pytest.raises(ProviderDied):
        drive(monkeypatch, config, tmp_path, arun_raises=ProviderDied("503"),
              conversation_sink=sink)
    assert len(sink) == 1, (
        "run_role raised without handing over its conversation, so the turns "
        "that ran before the failure cannot be charged")
