# tests/spending/test_spend_limits.py
# Purpose: Checks that spend ceilings hold where the money is spent.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Each test reads the ceilings the configuration and its modes set.

from __future__ import annotations

from pathlib import Path

import pytest

from harness.config import available_modes, load_config

ROOT = Path(__file__).resolve().parents[2]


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
