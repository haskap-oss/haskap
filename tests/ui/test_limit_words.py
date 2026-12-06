# tests/ui/test_limit_words.py
# Purpose: Checks the request limit the setup page shows: the per-call request bound
#   (harness.workflow.definition.bounds) is the one plan calls stop at.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from pathlib import Path

from harness.config import load_config
from harness.workflow import definition

ROOT = Path(__file__).resolve().parents[2]

# The requests-per-call bound is config.max_iterations_per_agent, or
# HASKAP_PLAN_MAX_REQUESTS when that is set.
def test_the_setup_bound_is_the_one_plan_calls_stop_at(monkeypatch):
    config = load_config(ROOT / "config" / "pipeline.yaml")
    monkeypatch.delenv("HASKAP_PLAN_MAX_REQUESTS", raising=False)
    assert definition.bounds(config)["requests_per_call"] == config.max_iterations_per_agent
    monkeypatch.setenv("HASKAP_PLAN_MAX_REQUESTS", "6")
    assert definition.bounds(config)["requests_per_call"] == 6
