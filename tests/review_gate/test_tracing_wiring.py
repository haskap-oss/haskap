# tests/review_gate/test_tracing_wiring.py
# Purpose: Checks the tracing and budget wiring of the real stage factory
#   (sdk_stages.make_stages): spans for synthesizer and review calls, ledger charges at
#   table prices, the budget ceiling, and stages without a tracer or ledger.
# Used by: pytest (scripts/run_tests.py collects it); _FakeConversation is also imported
#   by tests/review_gate/test_role_lifecycle_is_recorded.py.
#
# A duplicated or missing keyword at a call site raises only when that stage runs, so
# the call sites are run here instead of inspected.

from __future__ import annotations

import asyncio

import pytest

import harness.agents.sdk_stages as stages_mod
from harness.agents.schemas import SynthesisOut
from harness.models import Approach, ReviewPacket, Role, SuiteResults
from harness.record.audit import AuditLog
from harness.record.budget import BudgetExceeded, Ledger
from harness.record.observability import TraceLog, Tracer


# Stand-in for an SDK conversation: reports a combined cost of $0.25 and 1000 prompt
# plus 200 completion tokens through conversation_stats.get_combined_metrics().
class _FakeConversation:
    # Stand-in for the conversation's stats object.
    class _Stats:
        # Returns a metrics object with the fixed cost and token usage.
        @staticmethod
        def get_combined_metrics():
            # The metrics shape the stage reads: accumulated_cost and
            # accumulated_token_usage.
            class M:
                accumulated_cost = 0.25

                # Token usage: 1000 prompt tokens and 200 completion tokens.
                class accumulated_token_usage:
                    prompt_tokens = 1000
                    completion_tokens = 200

            return M()

    conversation_stats = _Stats()


# Builds the real stages with run_role replaced by a stand-in that returns `result`
# and a _FakeConversation. Inputs: tracer and ledger are passed to make_stages.
# Side effects: monkeypatches sdk_stages.run_role.
def _stages(config, tmp_path, monkeypatch, result, *, tracer=None, ledger=None):
    # Stand-in run_role: asserts that spec and role were passed.
    async def fake_run_role(**kwargs):
        # Fails loudly if a call site forgets or duplicates a keyword.
        assert "spec" in kwargs, "run_role was called without a model spec"
        assert "role" in kwargs, "run_role was called without a role"
        return result, _FakeConversation()

    monkeypatch.setattr(stages_mod, "run_role", fake_run_role)
    return stages_mod.make_stages(
        config=config, config_path=tmp_path / "c.yaml", run_id="r",
        audit=AuditLog(tmp_path, "r"),
        approaches=[Approach(id="A0", summary="s", tradeoffs="t")],
        ticket_id="T-1", tracer=tracer, ledger=ledger,
    )


# Checks that a synthesizer call writes one synthesize span with its tokens and that
# the span and the ledger both carry the cost at the price table, not the SDK's $0.25.
def test_a_synthesizer_call_records_a_span_and_charges_the_ledger(
    config, ticket, tmp_path, monkeypatch
):
    tracer = Tracer(TraceLog(tmp_path / "traces", "r"))
    ledger = Ledger(run_usd_ceiling=100.0)
    out = SynthesisOut(action="select", selected_branches=["b"], rationale="r")
    stages = _stages(config, tmp_path, monkeypatch, out, tracer=tracer, ledger=ledger)

    asyncio.run(stages.synthesize(ticket, [], [], 1))

    spans = tracer.log.read()
    assert len(spans) == 1
    assert spans[0]["stage"] == "synthesize"
    assert spans[0]["role"] == "synthesizer"
    assert spans[0]["tokens_in"] == 1000
    # The calculated cost of its tokens at the table's prices, which the span
    # and the ledger agree on; not the $0.25 the SDK reported.
    from harness.record import prices

    want = prices.price_of(config.roles[Role.SYNTHESIZER].model).cost(
        prices.Usage(prompt=1000, output=200))
    assert spans[0]["cost_usd"] == pytest.approx(want)
    assert ledger.usd == pytest.approx(want)
    assert ledger.usd_by_stage["synthesize"] == pytest.approx(want)


# Checks that a review call writes a review span with role, model, ticket, candidate
# and round as fields.
def test_a_review_call_records_a_span(config, ticket, diff, tmp_path, monkeypatch):
    from harness.agents.schemas import VerdictOut

    tracer = Tracer(TraceLog(tmp_path / "traces", "r2"))
    out = VerdictOut(verdict="pass", reasoning="ok", checked=["src/a.py"])
    stages = _stages(config, tmp_path, monkeypatch, out, tracer=tracer)
    packet = ReviewPacket(
        ticket=ticket, diff=diff,
        test_results=SuiteResults(passed=True, command="t", summary="ok"),
    )

    asyncio.run(
        stages.review(
            packet, config.security_reviewers[0], Role.SECURITY_REVIEWER, tmp_path,
            "candidate-a", 1,
        )
    )
    span = tracer.log.read()[0]
    assert span["stage"] == "review"
    assert span["role"] == "security_reviewer"
    assert span["model"] == config.security_reviewers[0].model
    # What was reviewed, as fields, so the candidate need not be recovered from a
    # path inside a tool call.
    assert (span["ticket_id"], span["candidate_id"], span["round"]) == (
        "T-1", "candidate-a", 1)


# Checks that the synthesis trace mentions no builder id: the synthesizer chooses
# between branches, not builders.
def test_a_synthesis_span_never_carries_a_builder_id(config, ticket, tmp_path,
                                                    monkeypatch):
    tracer = Tracer(TraceLog(tmp_path / "traces", "r3"))
    out = SynthesisOut(action="select", selected_branches=["b"], rationale="r")
    stages = _stages(config, tmp_path, monkeypatch, out, tracer=tracer)
    asyncio.run(stages.synthesize(ticket, [], [], 1))

    blob = tracer.log.path.read_text().lower()
    for builder in config.builders:
        assert builder.id.lower() not in blob


# Checks that a call costing more than the run ceiling raises BudgetExceeded.
def test_exceeding_the_budget_stops_the_run(config, ticket, tmp_path, monkeypatch):
    ledger = Ledger(run_usd_ceiling=0.10)
    out = SynthesisOut(action="select", selected_branches=["b"], rationale="r")
    stages = _stages(config, tmp_path, monkeypatch, out, ledger=ledger)

    with pytest.raises(BudgetExceeded):
        asyncio.run(stages.synthesize(ticket, [], [], 1))


# Checks that synthesis still returns its decision with no tracer and no ledger.
def test_stages_work_without_a_tracer_or_ledger(config, ticket, tmp_path, monkeypatch):
    out = SynthesisOut(action="select", selected_branches=["b"], rationale="r")
    stages = _stages(config, tmp_path, monkeypatch, out)
    decision = asyncio.run(stages.synthesize(ticket, [], [], 1))
    assert decision.action == "select"
