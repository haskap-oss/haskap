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
