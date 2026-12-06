# tests/spending/test_budget.py
# Purpose: Checks the money ledger's ceilings (run and stage), allowances and spend
#   attribution, and that the pipeline stops on a budget stop.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The ledger is harness/record/budget.py; what each ceiling can and cannot prevent
# is described there. These tests pin the behaviour.

from __future__ import annotations

import pytest

from harness.record.budget import BudgetExceeded, Ledger


# Returns a ledger with a $10 run ceiling and build $4 and review $2 stage
# ceilings; keyword arguments override.
def _ledger(**kw):
    base = {"run_usd_ceiling": 10.0,
            "stage_usd_ceilings": {"build": 4.0, "review": 2.0}}
    return Ledger(**{**base, **kw})


# Checks that spend under every ceiling passes and that the money ledger reports
# tokens but has no token ceiling.
def test_spend_under_every_ceiling_passes_and_tokens_are_never_a_limit_here():
    # The run's tokens are counted and limited by its request ledger (the
    # task's token limit, harness.subscription.request_limit), on every
    # route; the money ledger only reports the priced calls' tokens.
    led = _ledger()
    led.charge(stage="build", role="builder-a", cost_usd=1.0, tokens=10**12)
    led.check(stage="build")
    assert led.summary()["tokens"] == 10**12 and "token_ceiling" not in led.summary()


# Checks that spend over the run ceiling raises BudgetExceeded with scope "run"
# and unit USD.
def test_run_usd_ceiling_kills_the_run():
    led = _ledger()
    led.charge(stage="build", role="builder-a", cost_usd=10.5)
    with pytest.raises(BudgetExceeded) as exc:
        led.check()
    assert exc.value.scope == "run"
    assert exc.value.unit == "USD"


# Checks that spend over the build stage ceiling stops the build stage while the
# review stage can still pass its check.
def test_one_runaway_builder_cannot_eat_the_whole_run_budget():
    led = _ledger()
    led.charge(stage="build", role="builder-a", cost_usd=4.5)
    with pytest.raises(BudgetExceeded) as exc:
        led.check(stage="build")
    assert "build" in exc.value.scope
    # The run ceiling is untouched, so other stages still have budget.
    led.check(stage="review")


# Checks that the build stage's overspend does not fail the review stage's check.
def test_stage_ceiling_does_not_fire_for_a_different_stage():
    led = _ledger()
    led.charge(stage="build", role="builder-a", cost_usd=4.5)
    led.check(stage="review")


# Checks the summary's spend by stage, by role and in total.
def test_spend_is_attributed_per_role_and_stage():
    led = _ledger()
    led.charge(stage="build", role="builder-a", cost_usd=1.0)
    led.charge(stage="build", role="builder-b", cost_usd=2.0)
    led.charge(stage="review", role="security_reviewer", cost_usd=0.5)
    s = led.summary()
    assert s["usd_by_stage"]["build"] == 3.0
    assert s["usd_by_role"]["builder-b"] == 2.0
    assert s["usd"] == 3.5


# Checks that a stage with no ceiling is limited only by the run ceiling.
def test_stages_without_a_configured_ceiling_are_unbounded_by_stage():
    led = _ledger()
    led.charge(stage="escalate", role="escalation", cost_usd=3.0)
    led.check(stage="escalate")  # no per-stage ceiling configured


# Checks that run_ticket with an already exhausted run budget raises
# BudgetExceeded before any of three concurrent builders starts.
def test_the_run_is_stopped_before_builder_fan_out_not_after(config, ticket, tmp_path):
    import asyncio

    from harness.models import Approach
    from harness.pipeline import Stages, run_ticket
    from harness.record.audit import AuditLog

    started: list[str] = []

    # Stand-in build that records the approach and fails the test if it starts.
    async def build(t, approach, round_no, instructions, chain=None):
        started.append(approach.id)
        raise AssertionError("a builder started despite an exhausted budget")

    # Stand-in stage that fails the test if it runs.
    async def never(*a, **k):
        raise AssertionError("stage ran despite an exhausted budget")

    # Stand-in escalation that returns its reason as text.
    async def escalate(reason, context):
        return f"ESCALATION: {reason}"

    led = Ledger(run_usd_ceiling=1.0)
    led.charge(stage="plan", role="planner", cost_usd=1.5)  # already over

    with pytest.raises(BudgetExceeded):
        asyncio.run(
            run_ticket(
                ticket=ticket,
                approaches=[Approach(id=f"A{i}", summary="s", tradeoffs="t")
                            for i in range(3)],
                config=config,
                stages=Stages(build=build, review=never, synthesize=never,
                              escalate=escalate,
                              snapshot_for=lambda c, s, *_: tmp_path),
                audit=AuditLog(tmp_path, "run-budget"),
                ledger=led,
            )
        )
    assert not started, "builders fanned out before the budget was checked"


# Checks that allowance() with share=3 gives each of three builders a third of the
# build stage ceiling, through the call the builders use.
def test_concurrent_builders_each_get_a_share_not_the_whole_stage_budget():
    led = Ledger(
        run_usd_ceiling=25.0,
        stage_usd_ceilings={"build": 12.0},
    )
    # Through `allowance`, which is what the builders call, so the test checks
    # the code path and not separate arithmetic.
    share = led.allowance(stage="build", share=3)
    assert share == 4.0
    # Three builders at their share cannot exceed the stage ceiling.
    assert share * 3 <= 12.0


# --- exhaustion must be labelled as exhaustion -----------------------------


# Checks that an exhausted stage's allowance() raises BudgetExceeded instead of
# returning 0, which the SDK would read as a real zero ceiling and report as a
# model failure.
def test_an_exhausted_stage_raises_instead_of_handing_the_sdk_a_zero_ceiling():
    led = _ledger()
    led.charge(stage="review", role="security_reviewer", cost_usd=2.0)
    with pytest.raises(BudgetExceeded) as exc:
        led.allowance(stage="review")
    assert "review" in str(exc.value)


# Checks that a stage allowance is capped by what the run has left.
def test_allowance_never_exceeds_what_the_run_has_left():
    led = Ledger(
        run_usd_ceiling=1.0,
        stage_usd_ceilings={"build": 50.0},
    )
    # The stage would permit 50, but the run has only 1 left.
    assert led.allowance(stage="build") == pytest.approx(1.0)


# Checks that allowance() divides the stage's remainder by `share`.
def test_allowance_is_divided_between_concurrent_callers():
    led = _ledger()
    assert led.allowance(stage="build", share=3) == pytest.approx(4.0 / 3)


# Checks that a stage with no ceiling gets what the run has left.
def test_allowance_is_unbounded_for_a_stage_with_no_ceiling():
    led = _ledger()
    assert led.allowance(stage="escalate") == pytest.approx(10.0)


# Checks that find_budget_error finds a BudgetExceeded inside an ExceptionGroup
# and returns None for an unrelated error.
def test_a_budget_stop_is_found_inside_an_exception_group():
    from harness.record.budget import find_budget_error

    group = ExceptionGroup(
        "review of branch 'x' did not complete",
        [RuntimeError("provider 500"), BudgetExceeded("stage 'review'", 5.0, 5.0, "USD")],
    )
    assert isinstance(find_budget_error(group), BudgetExceeded)
    assert find_budget_error(RuntimeError("unrelated")) is None


# Checks that a review stage budget stop ends the run before synthesis, is recorded
# once as budget_exceeded (not review_failed), and is marked recorded so the CLI
# does not record it again.
def test_an_exhausted_review_stage_stops_the_run_rather_than_logging_a_failure(
    config, ticket, tmp_path
):
    import asyncio

    from harness.models import Approach, BuildResult, Diff, SuiteResults
    from harness.pipeline import Stages, run_ticket
    from harness.record.audit import AuditLog

    # Stand-in build returning a passing BuildResult.
    async def build(t, approach, round_no, instructions, chain=None):
        return BuildResult(
            builder_id="b", approach_id=approach.id, branch=f"br-{approach.id}",
            model="openai/gpt-5.6-terra", family="openai",
            diff=Diff(patch="p", files=("a.py",), lines_changed=1),
            test_results=SuiteResults(passed=True, command="t", summary="ok"),
            worktree_path="/tmp/x", candidate_id="candidate-a",
        )

    # Stand-in review that raises a review stage BudgetExceeded.
    async def review(packet, spec, role, snapshot, *_):
        raise BudgetExceeded("stage 'review'", 5.0, 5.0, "USD")

    synthesized = []

    # Stand-in synthesis that records its round and fails the test if it runs.
    async def synthesize(t, builds, outcomes, round_no):
        synthesized.append(round_no)
        raise AssertionError("synthesis ran after the review budget was spent")

    # Stand-in escalation.
    async def escalate(reason, context):
        return "ESCALATION"

    audit = AuditLog(tmp_path, "run-budget-review")
    with pytest.raises(BudgetExceeded) as caught:
        asyncio.run(
            run_ticket(
                ticket=ticket,
                approaches=[Approach(id="A0", summary="s", tradeoffs="t")],
                config=config,
                stages=Stages(build=build, review=review, synthesize=synthesize,
                              escalate=escalate,
                              snapshot_for=lambda c, s, *_: tmp_path),
                audit=audit, human_approved=True,
            )
        )
    assert not synthesized
    events = [e["event"] for e in audit.entries()]
    assert events.count("budget_exceeded") == 1
    assert "review_failed" not in events, "a budget stop was logged as a review failure"
    # Marked, so the CLI catching the same exception on the way out does not
    # record the stop a second time.
    assert caught.value.recorded is True




# Checks that a run ceiling stop keeps scope "run" and names the stage whose check
# tripped.
def test_a_budget_stop_knows_the_stage_whose_check_tripped():
    led = Ledger(run_usd_ceiling=1.0)
    led.charge(stage="build", role="builder", cost_usd=2.0)
    with pytest.raises(BudgetExceeded) as caught:
        led.check(stage="synthesize")
    assert caught.value.scope == "run"
    assert caught.value.stage == "synthesize"


# Checks that spend is summarised by role and, separately, by builder id.
def test_spend_is_broken_out_by_role_and_by_builder_separately():
    led = Ledger(run_usd_ceiling=10.0)
    led.charge(stage="build", role="builder", builder_id="builder-a", cost_usd=1.0)
    led.charge(stage="build", role="builder", builder_id="builder-b", cost_usd=2.0)
    led.charge(stage="review", role="security_reviewer", cost_usd=0.5)
    summary = led.summary()
    assert summary["usd_by_role"] == {"builder": 3.0, "security_reviewer": 0.5}
    assert summary["usd_by_builder"] == {"builder-a": 1.0, "builder-b": 2.0}


# Checks that a build stage budget stop from one builder stops the run even when
# another builder returned a result.
def test_an_exhausted_build_stage_stops_even_if_one_builder_survived(
    config, ticket, tmp_path
):
    import asyncio

    from harness.models import Approach, BuildResult, Diff, SuiteResults
    from harness.pipeline import Stages, run_ticket
    from harness.record.audit import AuditLog

    # Stand-in build: A0 returns a result, the others raise a build stage
    # BudgetExceeded.
    async def build(t, approach, round_no, instructions, chain=None):
        if approach.id == "A0":
            return BuildResult(
                builder_id="b", approach_id="A0", branch="br-A0", model="openai/gpt-5.6-terra",
                family="openai", diff=Diff(patch="p", files=("a.py",), lines_changed=1),
                test_results=SuiteResults(passed=True, command="t", summary="ok"),
                worktree_path="/tmp/x",
            )
        raise BudgetExceeded("stage 'build'", 4.0, 4.0, "USD")

    # Stand-in stage that fails the test if it runs.
    async def never(*a, **k):
        raise AssertionError("a later stage ran after the build budget was spent")

    # Stand-in escalation.
    async def escalate(reason, context):
        return "ESCALATION"

    with pytest.raises(BudgetExceeded):
        asyncio.run(
            run_ticket(
                ticket=ticket,
                approaches=[Approach(id=f"A{i}", summary="s", tradeoffs="t")
                            for i in range(3)],
                config=config,
                stages=Stages(build=build, review=never, synthesize=never,
                              escalate=escalate,
                              snapshot_for=lambda c, s, *_: tmp_path),
                audit=AuditLog(tmp_path, "run-budget-build"), human_approved=True,
            )
        )


# Checks that every stage ceiling in config/pipeline.yaml names a stage some
# harness/ module charges (read from the source), since a ceiling on a stage that
# makes no model call can never bind.
def test_every_configured_stage_ceiling_belongs_to_a_stage_that_can_spend():
    import ast
    from pathlib import Path

    from harness.config import load_config

    root = Path(__file__).resolve().parents[2]
    cfg = load_config(root / "config/pipeline.yaml")

    # A stage can spend only if some module charges the ledger for it. Read
    # that off the source rather than listing it here, so a new stage is
    # classified by what it does, not by what this test remembers.
    charged: set[str] = set()
    for py in (root / "harness").rglob("*.py"):
        for node in ast.walk(ast.parse(py.read_text())):
            if not isinstance(node, ast.Call):
                continue
            fn = node.func
            name = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "")
            if name not in {"charge", "allowance", "traced", "run_traced_role"}:
                continue
            for kw in node.keywords:
                if kw.arg == "stage" and isinstance(kw.value, ast.Constant):
                    charged.add(kw.value.value)

    # The planning stage's ceiling is the limit a conversation with Haskap starts with
    # (harness.haskap_agents.gateway.planning_usd reads it), not a ledger stage's.
    from harness.haskap_agents import gateway

    assert gateway.planning_usd() == cfg.budget.stage_usd["spec"]
    charged.add("spec")
    unspendable = set(cfg.budget.stage_usd) - charged
    assert not unspendable, (
        f"stage ceiling(s) {sorted(unspendable)} configured for stage(s) that "
        f"never charge the ledger. Stages that do: {sorted(charged)}")


# Checks that asking a stage's allowance or checking it does not add the stage to
# usd_by_stage; only a charge does.
def test_asking_for_an_allowance_does_not_count_as_being_charged():
    led = Ledger(run_usd_ceiling=10.0,
                 stage_usd_ceilings={"compare": 1.5, "build": 15.0})
    led.allowance(stage="compare")
    led.check(stage="compare")
    led.charge(stage="build", role="builder", cost_usd=0.2)
    assert led.summary()["usd_by_stage"] == {"build": 0.2}


# Checks through postrun.check_stage_spend that a stage whose allowance was read
# but never charged fails stage-ceiling-unused, using the real ledger's summary.
def test_a_stage_that_was_only_metered_fails_the_ceiling_check():
    from pathlib import Path

    from harness.config import load_config
    from harness.decide import postrun

    config = load_config(Path(__file__).resolve().parents[2] / "config/pipeline.yaml")
    led = Ledger(run_usd_ceiling=40.0,
                 stage_usd_ceilings=dict(config.budget.stage_usd))
    for stage in config.budget.stage_usd:
        led.allowance(stage=stage)
        if stage != "compare":
            led.charge(stage=stage, role="r", cost_usd=0.01)
    violations = postrun.check_stage_spend(config, led.summary(), {}, {})
    assert [v.invariant for v in violations] == ["stage-ceiling-unused"]
    assert "'compare'" in violations[0].detail
