# tests/haskap_agents/test_effort.py
# Purpose: Checks how hard an agent thinks in a conversation (harness.haskap_agents.effort): it
#   mirrors the effort chosen for Haskap there; on Default, what its kind of work calls for
#   (critique high on Claude, medium on ChatGPT; a saved agent's answers medium); a level its model
#   does not take steps down to the nearest one it does, and a connection whose client takes none
#   uses its own default; there is no setting of its own.
# Used by: pytest (scripts/run_tests.py collects it). No model is contacted.

from __future__ import annotations

from harness.haskap_agents import effort, groupchat
from tests.haskap_agents.test_group_floor import BOTH, _haskap, _world, quiet  # noqa: F401


def test_default_follows_the_work_and_a_level_is_sent_where_it_is_taken():
    assert effort.for_turn("critic", "claude-code/claude-opus-5-5") == "high"
    assert effort.for_turn("critic", "chatgpt/gpt-6.1-sol", "") == "medium"
    assert effort.for_turn("someones-own-agent", "claude-code/claude-sonnet-5-5") == "medium"
    # A connection whose client takes no effort setting: its own default.
    assert effort.for_turn("critic", "kimi-code/kimi-k3") is None
    assert effort.for_turn("critic", "") is None
    assert effort.for_turn("critic", "chatgpt/gpt-6.1-sol", "low") == "low"
    assert effort.for_turn("critic", "glm-coding/glm-5", "low") is None
    for gone in ("level", "set_level", "set_all", "state"):
        assert not hasattr(effort, gone)


# The same scale as Haskap's own (Default, Low, Medium, High, Extra high, Max): a level the
# agent's model does not take (as its client listed it) is sent as the nearest lower one it does;
# with no list read, the route's levels decide.
def test_a_level_the_model_does_not_take_steps_down(monkeypatch):
    from harness.providers import client_models

    assert effort.for_turn("critic", "chatgpt/gpt-6.1-sol", "max") == "max"   # the route takes it
    monkeypatch.setattr(client_models, "efforts",
                        lambda route, model: ["low", "medium", "high"])
    assert effort.for_turn("critic", "chatgpt/gpt-6.1-sol", "max") == "high"
    assert effort.for_turn("critic", "claude-code/claude-opus-5-5", "xhigh") == "high"
    monkeypatch.setattr(client_models, "efforts", lambda route, model: ["medium"])
    assert effort.for_turn("critic", "chatgpt/gpt-6.1-sol", "low") is None        # nothing lower


# The person changes the effort in the chat box's model menu: the agents follow at their next turn.
def test_an_agents_turn_mirrors_haskaps_effort(tmp_path):
    cid, op, made = _world(tmp_path, [[("text", "Fine.")]], [[("text", "Still fine.")]])
    groupchat.invite(cid, "critic", available=BOTH, root=tmp_path)
    _haskap(made, "Noted.", "Noted again.")
    groupchat.post(cid, "@critic anything?", root=tmp_path, opener=op)
    route = groupchat._row(groupchat._load_conv(groupchat.Planner, cid, tmp_path).doc,
                           "critic")["connection"]
    assert made[1].calls[0]["effort"] == effort.for_turn("critic", route)
    conv = groupchat._load_conv(groupchat.Planner, cid, tmp_path)
    conv.doc["effort"] = "low"
    conv.save()
    groupchat.post(cid, "@critic and now?", root=tmp_path, opener=op)
    assert made[2].calls[0]["effort"] == effort.for_turn("critic", route, "low") == "low"
