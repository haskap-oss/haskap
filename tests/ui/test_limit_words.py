# tests/ui/test_limit_words.py
# Purpose: Checks that the words about a spending or request limit say what happened.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A Task Planner (spec) call refused before anything was sent says its allowance is too
# small for it, not that it was used up; a spent limit says it was used.
# The setup page's per-call request bound (harness.workflow.definition.bounds) is the
# one plan calls stop at.

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from harness.config import load_config
from harness.ui.server import classify_turn_failure
from harness.workflow import definition

ROOT = Path(__file__).resolve().parents[2]

SESSION = SimpleNamespace(mode="c02", spec_model=None)
# What the budget's admission writes when a call's worst case does not fit
# (harness.record.budget), as a live turn recorded it.
REFUSED_AT_START = (
    "BudgetExceeded: a spec call cannot start: $0.02 is left for it in the stage 'spec' "
    "allowance, and it needs a ceiling of at least $0.04 (no call of this role has finished "
    "in this run) plus $0.04 for one request beyond it")
USED_UP = "BudgetExceeded: spend ceiling reached: $0.30 of $0.30 spent"


# A call the budget refused at admission is classified as an allowance failure that says
# the limit is too small and nothing was sent.
def test_a_call_refused_before_sending_says_the_limit_is_too_small():
    f = classify_turn_failure(1, "noise\n" + REFUSED_AT_START, SESSION, 0.02)
    assert f["failure"] == "allowance"
    assert "too small" in f["error"] and "Nothing was sent" in f["error"]
    assert "has used" not in f["error"]
    assert "$0.02" in f["error"] and "c02 mode" in f["error"]


# A spend ceiling that was reached is classified as an allowance failure that says the
# limit was used.
def test_a_limit_spent_says_it_was_used():
    f = classify_turn_failure(1, USED_UP, SESSION, 0.30)
    assert f["failure"] == "allowance" and "has used its API spending limit ($0.30" in f["error"]


# The requests-per-call bound is config.max_iterations_per_agent, or
# HASKAP_PLAN_MAX_REQUESTS when that is set.
def test_the_setup_bound_is_the_one_plan_calls_stop_at(monkeypatch):
    config = load_config(ROOT / "config" / "pipeline.yaml")
    monkeypatch.delenv("HASKAP_PLAN_MAX_REQUESTS", raising=False)
    assert definition.bounds(config)["requests_per_call"] == config.max_iterations_per_agent
    monkeypatch.setenv("HASKAP_PLAN_MAX_REQUESTS", "6")
    assert definition.bounds(config)["requests_per_call"] == 6
