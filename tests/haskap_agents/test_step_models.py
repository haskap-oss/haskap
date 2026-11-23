# tests/haskap_agents/test_step_models.py
# Purpose: Checks that a plan can pin a step's model (harness.haskap_agents.planner.step_models:
#   connected and usable by the step's agent, else said with what would work) and that the
#   person's chosen run model beats a Spread pick of the same family at run start
#   (planner.modifiers_of ``run_model``).
# Used by: pytest. Offline.

from __future__ import annotations

from types import SimpleNamespace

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
