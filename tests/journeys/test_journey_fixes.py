# tests/journeys/test_journey_fixes.py
# Purpose: Regression tests for two post-run integrity failures that journeys found.
# Used by: pytest (scripts/run_tests.py collects it).
#
# First: the post-run delegation check must accept a helper admitted on any
# route that serves its model, including a subscription route of the model's
# provider (Claude Code for anthropic/..., the ChatGPT plan for openai/...), and
# still refuse a route that does not serve it. Second: the research stage must
# be given the path-guard log (hook_log), so the helpers of a Lead Researcher
# leave guard records and the "pathguard-not-enforced" check can pass.

from __future__ import annotations

import asyncio

import pytest

from harness.agents import sdk_stages
from harness.decide import postrun


# Returns: The audit events of one cancelled helper of "research" admitted on route with
#   model.
def _helper(route: str, model: str) -> list[dict]:
    return [
        {"event": "delegation_requested", "node_id": "d1", "parent": "research"},
        {"event": "delegation_admitted", "node_id": "d1", "route": route, "model": model,
         "builder_id": "research.d1", "billing": "subscription", "chain": [], "round": None},
        {"event": "delegation_finished", "node_id": "d1", "outcome": "cancelled"}]


# Returns: The post-run delegation violations for that helper that say "admitted on
#   route".
def _route_problems(route: str, model: str) -> list[str]:
    return [v.detail for v in postrun.check_delegation(_helper(route, model), [])
            if "admitted on route" in v.detail]


# A helper on a route that serves its model, API or subscription, raises no route
# violation.
@pytest.mark.parametrize(("route", "model"), [
    ("anthropic", "anthropic/claude-sonnet-5"),      # its own API route
    ("claude-code", "anthropic/claude-sonnet-5"),    # the Claude subscription serves it too
    ("openai", "openai/gpt-5.6-terra"),
    ("chatgpt", "openai/gpt-5.6-terra"),             # the ChatGPT plan serves OpenAI's models
    ("glm", "glm/glm-5.3"),
    ("glm-coding", "glm-coding/glm-5.3")])
def test_a_helper_on_any_route_that_serves_its_model_is_attributed_correctly(route, model):
    assert _route_problems(route, model) == []


# A helper on a route that does not serve its model raises one violation naming the
# route and model.
@pytest.mark.parametrize(("route", "model"), [
    ("openai", "anthropic/claude-sonnet-5"),
    ("chatgpt", "anthropic/claude-sonnet-5"),
    ("claude-code", "openai/gpt-5.6-terra"),
    ("glm-coding", "glm/glm-5.3")])
def test_a_helper_admitted_on_a_route_that_does_not_serve_its_model_is_still_refused(route, model):
    [problem] = _route_problems(route, model)
    assert route in problem and model in problem


# sdk_stages.compare passes run_traced_role the run's absolute hooks.jsonl path as
# hook_log.
def test_the_research_stage_is_given_the_path_guard_log_for_the_helpers_of_a_lead_researcher(
        config, ticket, tmp_path, monkeypatch):
    from harness.agents.schemas import ApproachOut, CompareOut

    seen: dict = {}

    # Records the keyword arguments and returns three identical approaches.
    async def stub(**kw):
        seen.update(kw)
        return CompareOut(approaches=[ApproachOut(id="A1", overview="o", tradeoffs="t", risks="")] * 3), None

    monkeypatch.setattr(sdk_stages, "run_traced_role", stub)
    asyncio.run(sdk_stages.compare(ticket=ticket, config=config, config_path=tmp_path / "x.yaml",
                                   run_id="run-guard"))
    assert seen["hook_log"] == sdk_stages.hook_log_for(config, "run-guard")
    assert seen["hook_log"].is_absolute() and seen["hook_log"].name == "hooks.jsonl"
