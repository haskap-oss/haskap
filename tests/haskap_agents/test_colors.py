# tests/haskap_agents/test_colors.py
# Purpose: Checks each agent's color (harness.haskap_agents.colors): given by its place among the
#   agents listed so the first ones never share one, Haskap left out; the person's choice kept and
#   checked; and a conversation's view giving the color of every agent that spoke there.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.haskap_agents import colors, groupchat, spread


def test_each_agent_has_its_own_color_until_one_is_chosen():
    got = colors.all_colors()
    assert "haskap" not in got
    first = [got[a] for a in spread.agent_ids() if a != "haskap"][:len(colors.PALETTE)]
    assert len(set(first)) == len(first), "the first agents never share a color"
    colors.set_color("critic", "teal")
    assert colors.color_of("critic") == "teal"
    for bad in (("critic", "plaid"), ("haskap", "teal"), ("nobody-here", "teal")):
        with pytest.raises(ValueError):
            colors.set_color(*bad)


def test_a_conversation_gives_the_colors_of_its_agents():
    v = {"id": "c1", "guests": [{"id": "critic", "name": "Critic", "connection": ""}],
         "messages": [{"who": "guest", "guest": "reviewer", "text": "Earlier."}]}
    here = groupchat.here(v)
    assert here["colors"] == {"critic": colors.color_of("critic"),
                              "reviewer": colors.color_of("reviewer")}


# Past the palette, an agent is given a hue of its own, never one of the earlier ones; any color
# the person chooses is kept as "#rrggbb", in any case.
def test_past_the_palette_and_any_color(monkeypatch):
    ids = ["haskap"] + [f"agent-{i}" for i in range(20)]
    monkeypatch.setattr(spread, "agent_ids", lambda: ids)
    got = colors.all_colors()
    assert len(set(got.values())) == 20, got
    assert list(got.values())[:8] == list(colors.PALETTE)
    assert all(colors.HEX.match(c) for c in list(got.values())[8:])
    colors.set_color("agent-3", "#7C3AED")
    assert colors.color_of("agent-3") == "#7c3aed"
    for bad in ("#12345", "7c3aed;", "#zzzzzz"):
        with pytest.raises(ValueError):
            colors.set_color("agent-3", bad)
