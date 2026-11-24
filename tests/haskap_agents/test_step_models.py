# tests/haskap_agents/test_step_models.py
# Purpose: Checks that a plan can pin a step's model (harness.haskap_agents.planner.step_models:
#   connected and usable by the step's agent, else said with what would work) and that the
#   person's chosen run model beats a Spread pick of the same family at run start
#   (planner.modifiers_of ``run_model``).
# Used by: pytest. Offline.

from __future__ import annotations

from types import SimpleNamespace

import pytest

from harness.entries import registry
from harness.haskap_agents import planner, spread

SONNET = "claude-code/claude-sonnet-5-5"
FABLE = "claude-code/claude-fable-5-1"
SOL = "chatgpt/gpt-6.1-sol"


def _codex(monkeypatch):
    m = SimpleNamespace(models=SimpleNamespace(
        protocol="openai-responses", connections={"chatgpt_sub": "native", "api_key": "proxy",
                                                  "claude_sub": "unsupported"}))
    monkeypatch.setattr(registry, "get", lambda eid: SimpleNamespace(id=eid, manifest=m)
                        if eid == "codex" else None)


def test_a_pinned_model_is_kept_when_the_step_can_use_it(monkeypatch):
    _codex(monkeypatch)
    steps = [{"n": 1, "entry": "codex", "spread": True, "model_why": "x"}]
    assert planner.step_models([{"model": SOL}], steps, connected=[SONNET, SOL]) == []
    assert steps[0]["model"] == SOL and "spread" not in steps[0]


def test_a_pinned_model_the_step_cannot_use_is_refused_with_what_would_work(monkeypatch):
    _codex(monkeypatch)
    steps = [{"n": 1, "entry": "codex"}]
    (why,) = planner.step_models([{"model": SONNET}], steps, connected=[SONNET, SOL])
    assert "cannot use" in why and SOL in why and "model" not in steps[0]
    (why,) = planner.step_models([{"model": "x/y"}], steps, connected=[SONNET])
    assert "not one of the connected" in why


def test_the_persons_run_model_beats_a_spread_pick_of_its_family(monkeypatch):
    monkeypatch.setattr(spread, "is_on", lambda doc: True)
    doc = {"plan": [{"n": 1, "entry": "claude-code", "entry_point": "change",
                     "spread": True, "model": FABLE},
                    {"n": 2, "entry": "codex", "entry_point": "change", "model": SOL}]}
    got = {m["step"]: m["settings"]["model"] for m in planner.modifiers_of(doc, run_model=SONNET)
           if m["kind"] == "model"}
    # Step 1 runs on the person's Sonnet (no modifier); step 2's pinned model stays.
    assert SOL in got.values() and FABLE not in got.values()
    got = [m["settings"]["model"] for m in planner.modifiers_of(doc, run_model=SOL)
           if m["kind"] == "model"]
    assert FABLE in got


# Every connection of the person's, connected and on: ``routes`` (provider routes) answered by
# the model registry's own lists.
def _connected(monkeypatch, routes):
    from harness.catalog import capabilities
    from harness.haskap_agents import hosting
    from harness.providers import accounts, availability

    real = capabilities.models_on
    # (A Copilot plan's and a Qwen key's models are only those the account was listed.)
    listed = {"copilot": ["copilot/gpt-5.5", "copilot/claude-haiku-5-5", "copilot/gemini-3-pro"],
              "qwen": ["qwen/qwen3-max", "qwen/qwen3-coder-plus"]}
    monkeypatch.setattr(capabilities, "models_on", lambda r: real(r) or listed.get(r, []))
    monkeypatch.setattr(accounts, "routes", lambda: {r: SimpleNamespace(id=r) for r in routes})
    monkeypatch.setattr(availability, "connection_status", lambda r: {"available": True})
    monkeypatch.setattr(hosting, "refusal", lambda ref: "")


def _any_entry(monkeypatch):
    from harness.entries import support

    monkeypatch.setattr(registry, "get", lambda eid: SimpleNamespace(id=eid, manifest=None))
    monkeypatch.setattr(support, "runs_on", lambda m, ref: True)


ROUTES = ("claude-code", "chatgpt", "kimi-code", "glm-coding", "copilot", "anthropic", "openai",
          "kimi", "glm", "gemini", "qwen", "openrouter", "local")


# Seen in the app (2026-11-24): the person chose Haiku 5.5 on the Claude plan, and the plan was
# refused, naming one model of each connection. Every model a connection offers is one a step can
# be set to, on each of them.
@pytest.mark.parametrize("route", ROUTES)
def test_every_model_a_connection_offers_is_one_a_step_can_use(monkeypatch, route):
    from harness.providers import availability, local_models

    _connected(monkeypatch, ROUTES)
    _any_entry(monkeypatch)
    monkeypatch.setattr(local_models, "refs", lambda: ["local/qwen3.5-4b", "local/other-8b"])
    offered = [f"{route}/{m.split('/', 1)[1]}" for m in availability.route_models(route)]
    assert len(offered) > 1, (route, offered)
    for ref in offered:
        steps = [{"n": 1, "entry": "codex", "spread": True, "model_why": "x"}]
        assert planner.step_models([{"model": ref}], steps) == [], ref
        assert steps[0]["model"] == ref and "spread" not in steps[0]


def test_the_model_chosen_in_the_app_is_one_of_them(monkeypatch):
    _connected(monkeypatch, ("claude-code", "chatgpt"))
    _any_entry(monkeypatch)
    for ref in ("claude-code/claude-haiku-5-5", SONNET, FABLE):
        steps = [{"n": 1, "entry": "claude-code"}]
        assert planner.step_models([{"model": ref}], steps) == [], ref
        assert steps[0]["model"] == ref


# Not offered: a model the connection does not have, one of a connection that is not connected,
# and one that only another connection offers. What is named instead is that connection's own
# models first, and the step keeps none.
def test_a_model_a_connection_does_not_offer_is_still_refused(monkeypatch):
    _connected(monkeypatch, ("claude-code", "chatgpt", "openrouter"))
    _any_entry(monkeypatch)
    for ref in ("claude-code/claude-opus-1", "anthropic/claude-haiku-5-5", "claude-code/gpt-6.1-sol",
                "chatgpt/claude-haiku-5-5", "local/qwen3.5-4b", "claude-haiku-5-5"):
        steps = [{"n": 1, "entry": "claude-code"}]
        (why,) = planner.step_models([{"model": ref}], steps)
        assert f"{ref} is not one of the connected models" in why and "model" not in steps[0]
        if ref.startswith("claude-code/"):
            assert "claude-code/claude-haiku-5-5" in why and "chatgpt/" not in why, why
        # Never every model there is: one of each connection when the connection is not theirs.
        assert len(why) < 900, len(why)


def test_a_connection_that_is_off_offers_none(monkeypatch):
    from harness.providers import availability

    _connected(monkeypatch, ("claude-code", "chatgpt"))
    _any_entry(monkeypatch)
    monkeypatch.setattr(availability, "connection_status",
                        lambda r: {"available": r.id == "chatgpt"})
    (why,) = planner.step_models([{"model": "claude-code/claude-haiku-5-5"}],
                                 [{"n": 1, "entry": "claude-code"}])
    assert "not one of the connected" in why and "chatgpt/" in why and "claude-code/claude-f" not in why
