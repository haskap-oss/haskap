# tests/review_gate/test_fail_open_audit.py
# Purpose: Checks that every component that returns a decision fails closed on
#   timeout, exception, empty response or unparseable output: the path guard, the
#   gate, blind review, family separation, evidence re-runs, efficacy, the ticket
#   gate, scrubbing, the budget, reviewer condensation, trace export and the SDK
#   review and synthesis stages. Each must resolve to deny, block or error; none may
#   default to allow.
# Used by: pytest (scripts/run_tests.py collects it).
#
# An LLM pipeline can fail open by emitting confident, well-formed output; for example
# the SDK's hook executor treats a hook that times out or returns garbage as allow.

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------- path guard

# Runs the path guard (`python -m harness.runtime.pathguard`) as a subprocess with
# `config` as HARNESS_CONFIG (unset when None) and a PreToolUse payload for
# `tool_input`, or `stdin` verbatim. Returns: its exit code (2 denies).
def _guard(tool_input, *, config=ROOT / "config" / "pipeline.yaml", stdin=None):
    env = dict(os.environ, OPENHANDS_SUPPRESS_BANNER="1")
    if config is None:
        env.pop("HARNESS_CONFIG", None)
    else:
        env["HARNESS_CONFIG"] = str(config)
    payload = (
        stdin
        if stdin is not None
        else json.dumps({"event_type": "PreToolUse", "tool_input": tool_input,
                         "working_dir": str(ROOT)})
    )
    proc = subprocess.run(
        [sys.executable, "-m", "harness.runtime.pathguard"],
        input=payload, capture_output=True, text=True, cwd=ROOT, env=env, check=False,
    )
    return proc.returncode


# Checks that the path guard denies input that is not JSON.
def test_pathguard_unparseable_input_denies():
    assert _guard(None, stdin="{not json at all") == 2


# Checks that the path guard denies empty input.
def test_pathguard_empty_input_denies():
    assert _guard(None, stdin="") == 2


# Checks that the path guard denies when no config names its denylist.
def test_pathguard_missing_config_denies():
    assert _guard({"path": "src/app.py"}, config=None) == 2


# Checks that the path guard denies when its config file does not exist.
def test_pathguard_nonexistent_config_denies():
    assert _guard({"path": "src/app.py"}, config=ROOT / "nope.yaml") == 2


# Checks that a PreToolUse event without tool_input exits 0 (no path to guard)
# instead of crashing.
def test_pathguard_null_tool_input_does_not_crash_into_allow():
    assert _guard(None, stdin=json.dumps({"event_type": "PreToolUse"})) == 0


# --------------------------------------------------------------------- gate

# Checks that the gate fails with no review verdicts.
def test_gate_with_no_verdicts_fails_closed(config, diff):
    from harness.decide.gate import evaluate, resolve_consensus

    result = evaluate(
        diff=diff, outcome=resolve_consensus(branch="b", verdicts=[]),
        check_results={}, human_approved=True, config=config.gate,
    )
    assert not result.passed


# Checks that the gate fails when no check reported a result, even with two passes.
def test_gate_missing_check_result_fails_closed(config, diff):
    from harness.decide.gate import evaluate, resolve_consensus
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


# ------------------------------------------------------------ blind review

# Checks that reviewers that raise make review_branch raise an ExceptionGroup instead
# of returning a partial approval.
def test_reviewer_exception_does_not_yield_a_partial_approval(ticket, build, config):
    from harness.review.blind import review_branch

    # Stand-in reviewer that raises a provider error.
    async def exploding(packet, spec, role, snapshot, *_):
        raise RuntimeError("provider 500")

    with pytest.raises(ExceptionGroup):
        asyncio.run(
            review_branch(round_no=1,
                ticket=ticket, build=build, config=config, reviewer=exploding,
                snapshot_for=lambda c, s, *_: Path("/tmp"),
            )
        )


# Checks that reading a VerdictCollector before every expected verdict arrived raises
# BlindnessError.
def test_verdict_collector_refuses_partial_reads():
    from harness.review.blind import BlindnessError, VerdictCollector

    with pytest.raises(BlindnessError):
        VerdictCollector(expected=2).result()


# A pool that can only supply the builder's family fails at wiring time; see
# tests/security/test_blind.py::test_colliding_reviewer_pool_raises_at_wiring_time.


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


# ---------------------------------------------------------------- evidence

# Provides a clean snapshot with a small src package.
@pytest.fixture
def snap(tmp_path):
    s = tmp_path / "snap"
    (s / "src").mkdir(parents=True)
    (s / "src" / "__init__.py").write_text("")
    (s / "src" / "m.py").write_text("def f():\n    return 1\n")
    return s


# Returns complete Evidence with a `true` command; `kw` replaces fields.
def _ev(**kw):
    from harness.decide.evidence import Evidence

    base = {
        "claim": "c", "test_path": "t.py", "command": "true",
        "observed": "o", "test_source": "def test(): assert False",
    }
    return Evidence(**{**base, **kw})


# Checks that a witness that hangs past the timeout is inconclusive.
def test_evidence_timeout_does_not_substantiate(snap):
    from harness.decide.evidence import rerun

    r = rerun(evidence=_ev(command=f"{sys.executable} -m pytest -q t.py",
                           test_source="import time\ndef test(): time.sleep(5)\n"),
              clean_snapshot=snap, timeout=1)
    assert r.outcome == "inconclusive" and "timed out" in r.reason


# Checks that a command that is not an allowed test runner is refused before it runs:
# inconclusive with no exit code.
def test_evidence_command_that_is_not_a_runner_does_not_substantiate(snap):
    from harness.decide.evidence import rerun

    r = rerun(evidence=_ev(command="no-such-command-xyz"), clean_snapshot=snap)
    assert r.outcome == "inconclusive"
    assert r.exit_code is None
    assert "refused" in r.reason


# Checks that evidence with any empty field is inconclusive as incomplete.
@pytest.mark.parametrize(
    "field", ["claim", "test_path", "command", "observed", "test_source"]
)
def test_evidence_with_an_empty_field_is_inadmissible(snap, field):
    from harness.decide.evidence import rerun

    r = rerun(evidence=_ev(**{field: ""}), clean_snapshot=snap)
    assert r.outcome == "inconclusive" and "incomplete" in r.reason


# Checks that a test path escaping the snapshot is refused.
def test_evidence_path_escape_is_refused(snap):
    from harness.decide.evidence import rerun

    r = rerun(evidence=_ev(test_path="../../evil.py"), clean_snapshot=snap)
    assert r.outcome == "inconclusive" and "outside the snapshot" in r.reason


# ---------------------------------------------------------------- efficacy

# Checks that an efficacy check whose test command times out does not verify.
def test_efficacy_timeout_is_not_a_verification(tmp_path):
    from harness.decide.efficacy import check

    repo = tmp_path / "r"
    (repo / "src").mkdir(parents=True)
    (repo / "tests").mkdir()
    (repo / "src" / "a.py").write_text("x = 1\n")
    (repo / "tests" / "test_a.py").write_text("def test(): assert True\n")
    subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
    for args in (["config", "user.email", "t@t.t"], ["config", "user.name", "t"],
                 ["add", "-A"], ["commit", "-qm", "i"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)

    r = check(
        worktree=repo, base_ref="HEAD",
        files=("src/a.py", "tests/test_a.py"),
        test_command="sleep 5", timeout=1,
    )
    assert not r.verified


# Checks that an efficacy check with no test file among the changes does not verify.
def test_efficacy_without_a_test_is_not_a_verification(tmp_path):
    from harness.decide.efficacy import check

    r = check(
        worktree=tmp_path, base_ref="HEAD", files=("src/a.py",), test_command="true"
    )
    assert not r.verified


# ------------------------------------------------------------- ticket gate

# Checks that the ticket gate rejects an empty ticket.
def test_empty_ticket_is_rejected(tmp_path):
    from harness.decide.ticket_gate import validate
    from harness.models import Ticket

    v = validate(
        ticket=Ticket(id="T", problem="", expected_files=(), definition_of_done=""),
        repo=tmp_path, max_files=20,
    )
    assert not v.valid


# ----------------------------------------------------------------- scrubbing

# Checks that verify_scrubbed raises when a forbidden model name survives in the
# snapshot.
def test_a_surviving_model_name_raises_rather_than_logging(tmp_path):
    from harness.review.snapshot import ScrubVerificationFailed, verify_scrubbed

    (tmp_path / "x.py").write_text("# built with DeepSeek-V3.1\n")
    with pytest.raises(ScrubVerificationFailed):
        verify_scrubbed(tmp_path, ["DeepSeek-V3.1"])


# ------------------------------------------------------------------- budget

# Checks that the ledger raises BudgetExceeded once spend passes the run ceiling.
def test_budget_overrun_raises_rather_than_warning():
    from harness.record.budget import BudgetExceeded, Ledger

    led = Ledger(run_usd_ceiling=1.0)
    led.charge(stage="build", role="b", cost_usd=2.0)
    with pytest.raises(BudgetExceeded):
        led.check()


# -------------------------------------------------------------- condensation

# Checks that a reviewer's context at the token limit raises CondensationRefused
# instead of being summarized.
def test_reviewer_condensation_raises_rather_than_summarizing():
    from openhands.sdk.context.view import View

    from harness.review.masking import CondensationRefused, RefuseCondensation

    # Stand-in LLM with a 1000-token limit whose count is 999.
    class _LLM:
        effective_max_input_tokens = 1000

        # Returns 999 tokens.
        def get_token_count(self, messages, tools=None, **kw):
            return 999

    with pytest.raises(CondensationRefused):
        RefuseCondensation().condense(View(events=[]), agent_llm=_LLM())


# Checks that a small context is returned unchanged: the SDK consults the condenser
# before each step, so refusing unconditionally would stop every reviewer.
def test_reviewer_condensation_does_not_fire_below_the_threshold():
    from openhands.sdk.context.view import View

    from harness.review.masking import RefuseCondensation

    # Stand-in LLM with a 1000-token limit whose count is 10.
    class _LLM:
        effective_max_input_tokens = 1000

        # Returns 10 tokens.
        def get_token_count(self, messages, tools=None, **kw):
            return 10

    view = View(events=[])
    assert RefuseCondensation().condense(view, agent_llm=_LLM()).events == view.events


# ------------------------------------------------------------ observability

# Checks that an OTLP export endpoint makes assert_no_phone_home raise.
def test_tracer_refuses_an_off_host_export_configuration():
    from harness.record.observability import assert_no_phone_home

    with pytest.raises(RuntimeError):
        assert_no_phone_home({"OTEL_EXPORTER_OTLP_ENDPOINT": "https://example.com"})


# --------------------------------------------------- SDK stage decision paths

# Builds the real stages with run_role replaced to return `result` and no
# conversation. Side effects: monkeypatches sdk_stages.run_role.
def _stages_for(config, tmp_path, monkeypatch, result):
    import harness.agents.sdk_stages as stages_mod
    from harness.models import Approach
    from harness.record.audit import AuditLog

    # Stand-in run_role returning `result`.
    async def fake_run_role(**kwargs):
        return result, None

    monkeypatch.setattr(stages_mod, "run_role", fake_run_role)
    return stages_mod.make_stages(
        config=config, config_path=tmp_path / "cfg.yaml", run_id="r",
        audit=AuditLog(tmp_path, "r"),
        approaches=[Approach(id="A0", summary="s", tradeoffs="t")],
    )


# Checks that a review with no structured verdict raises instead of passing.
def test_a_reviewer_returning_no_parseable_verdict_raises_not_passes(
    config, ticket, diff, tmp_path, monkeypatch
):
    from harness.models import ReviewPacket, Role, SuiteResults

    stages = _stages_for(config, tmp_path, monkeypatch, None)
    packet = ReviewPacket(
        ticket=ticket, diff=diff,
        test_results=SuiteResults(passed=True, command="t", summary="ok"),
    )
    with pytest.raises(RuntimeError, match="structured verdict"):
        asyncio.run(
            stages.review(
                packet, config.security_reviewers[0], Role.SECURITY_REVIEWER,
                tmp_path, "candidate-a", 1,
            )
        )


# Checks that a synthesizer with no answer decides cannot_decide and selects nothing.
def test_a_synthesizer_returning_nothing_cannot_decide_and_selects_nothing(
    config, ticket, tmp_path, monkeypatch
):
    stages = _stages_for(config, tmp_path, monkeypatch, None)
    decision = asyncio.run(stages.synthesize(ticket, [], [], 1))
    assert decision.action == "cannot_decide"
    assert not decision.selected_branches
