# tests/entries/test_seen_packs_a.py
# Purpose: The skill packs from Agent Skills to MLT say how each of their own steps is seen: their host
#   agent is told when each begins, no two steps of an entry point have the same moment, and Haskap can
#   hold each pack between its steps.
# Used by: pytest (scripts/run_tests.py collects it). Offline: manifests only, no jail.

from __future__ import annotations

import pytest

from harness.entries import injection, registry, signals

PACKS = ("agent-skills", "android-skills", "anthropic-skills", "blender-mcp", "claude-bughunter",
         "claude-code-game-studios", "claude-seo", "claude-skills", "cloudflare-security-audit", "codeql",
         "devops-skills", "excalidraw-cli", "frontend-slides", "gamedev-skills", "godogen", "godot-ai",
         "gptr-mcp", "homelab-diagram", "hyperframes", "impeccable", "knowledge-work", "marketing-skills",
         "marp", "matt-pocock-skills", "mlt")


@pytest.mark.parametrize("entry", PACKS)
def test_every_step_says_how_it_is_seen(entry):
    m = registry.load_one(entry).manifest
    assert signals.gaps(m) == {} and signals.problems(m) == []
    # (Its own page or terminal, with no host agent, is seen by its own lines: no gaps, above.)
    for p in (p for p in m.entry_points if p.uses):
        told = signals.told(m, p.id)
        assert list(told) == list(m.graph.flow(p.id).step_ids()), p.id
        assert len(set(told.values())) == len(told), p.id


# Each hold is after a step that another one follows in one of its graphs.
@pytest.mark.parametrize("entry", PACKS)
def test_it_can_be_held_between_its_steps(entry):
    m = registry.load_one(entry).manifest
    followed = {e.from_ for p in m.entry_points for e in m.graph.flow(p.id).edges
                if any(t != "end" for t in e.to)}
    after = {b.after for b in m.injection.between}
    assert injection.problems(m) == [] and after and after <= followed


# What its host agent says moves the graph of the entry point it runs, side by side where the pack's
# own reviewers work at the same time, and back where it goes round again.
def test_what_the_agent_says_moves_the_graph():
    m = registry.load_one("agent-skills").manifest
    sm = signals.StepMap(m.graph.flow("ship"), m.signals.for_point("ship"))
    for s in ("code", "sec", "test"):
        sm.take({"kind": "told", "step": s})
    assert [sm.states[s] for s in ("code", "sec", "test", "check")] == ["working"] * 3 + ["planned"]
    sm.take({"kind": "told", "step": "check"})
    assert [sm.states[s] for s in ("code", "sec", "test", "check")] == ["completed"] * 3 + ["working"]
    m = registry.load_one("godogen").manifest
    sm = signals.StepMap(m.graph.flow("make-game-babylon"), m.signals.for_point("make-game-babylon"))
    for s in ("publish", "builder", "gate", "builder", "gate", "capture", "judge", "export"):
        sm.take({"kind": "told", "step": s})
    sm.end("completed")
    assert set(sm.states.values()) == {"completed"} and sm.rounds["gate"] == 1
