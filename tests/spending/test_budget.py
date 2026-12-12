# tests/spending/test_budget.py
# Purpose: Checks the money ledger's ceilings (run and stage), allowances and spend
#   attribution, and that every configured stage ceiling can bind.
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
        for node in ast.walk(ast.parse(py.read_text(encoding="utf-8"))):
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
