# tests/spending/test_spend_limits.py
# Purpose: Checks that spend ceilings hold where the money is spent.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/spending/test_spending_admission.py imports _resume.
#
# Each test drives the real code that decides whether another paid call is made
# (the SDK's own agent loop with only the network call scripted, the config merge,
# the review stage's allowance, resume) and counts the calls or reads the
# resulting ceiling.

from __future__ import annotations

from pathlib import Path

import pytest

from harness.config import available_modes, load_config
from tests.support import scripted_model

ROOT = Path(__file__).resolve().parents[2]


# Provides a scripted model per test: replaces the SDK's litellm completion calls
# with answers popped from state["script"] and counts calls in state["calls"].
# Errors: the stand-in raises AssertionError when called past the end of its
# script.
@pytest.fixture
def model(monkeypatch):
    import openhands.sdk.llm.llm as llm_mod

    state = {"script": [], "calls": 0}

    # Returns the next scripted answer as a finish call, a tool call or text.
    def fake(**kw):
        state["calls"] += 1
        if not state["script"]:
            raise AssertionError("the model was called past the end of the script")
        kind, value = state["script"].pop(0)
        if kind == "finish":
            return scripted_model.tool_call("finish", value, model=kw.get("model", "m"))
        if kind == "tool":
            return scripted_model.tool_call(value[0], value[1], model=kw.get("model", "m"))
        return scripted_model.text(value)

    # Async form of fake().
    async def afake(**kw):
        return fake(**kw)

    monkeypatch.setattr(llm_mod, "litellm_completion", fake)
    monkeypatch.setattr(llm_mod, "litellm_acompletion", afake)
    monkeypatch.setenv("AK", "test-key")
    return state


# Checks that each mode keeps a stage ceiling for every stage the base
# configuration bounds.
@pytest.mark.parametrize("mode", available_modes(ROOT / "config/pipeline.yaml"))
def test_every_mode_keeps_a_ceiling_for_every_stage_the_base_file_bounds(mode):
    base = load_config(ROOT / "config/pipeline.yaml")
    moded = load_config(ROOT / "config/pipeline.yaml", mode=mode)
    missing = set(base.budget.stage_usd) - set(moded.budget.stage_usd)
    assert not missing, f"{mode} drops the ceilings for {sorted(missing)}"


# Checks the trial mode's ceiling: $1 for the spec conversation.
def test_the_trial_mode_is_what_was_authorised():
    c = load_config(ROOT / "config/pipeline.yaml", mode="trial")
    assert c.budget.stage_usd["spec"] == 1.0


# --------------------------------------------------------------------------
# Resume continues the same task, under the same ceiling
# --------------------------------------------------------------------------


