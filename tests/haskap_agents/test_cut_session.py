# tests/haskap_agents/test_cut_session.py
# Purpose: Checks that a conversation whose session was ended while idle (its connection turned
#   off, then on again; or a Stop the runtime missed) opens a new session for its next turn
#   instead of using the ended one, which would fail it with "turned off in Model providers"
#   though the connection is on. And that one closed while its turn runs (the person chose another
#   model, or gave it files) never ends the turn with a program's error: before anything was sent the
#   turn goes on in a new session, after that it says so in plain words and the message can be retried.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import time

import pytest

from harness.haskap_agents import conversation, planner
from tests.haskap_agents.test_haskap_agents import CLAUDE, opener


def test_a_session_ended_while_idle_is_replaced_by_a_new_one(tmp_path):
    op, made = opener([[("text", "Hello.")]], [[("text", "Still here.")]])
    v = planner.start("Plan something", CLAUDE, root=tmp_path, opener=op)
    # The Claude subscription is turned off and on again: its sessions are ended (cut).
    made[0].cut_at = time.monotonic()
    v = planner.say(v["id"], "And now?", root=tmp_path, opener=op)
    assert len(made) == 2 and made[0].closed
    assert v["messages"][-1]["text"] == "Still here." and not v.get("stop")


def test_a_session_still_open_is_kept(tmp_path):
    op, made = opener([[("text", "Hello.")], [("text", "Again.")]])
    v = planner.start("Plan something", CLAUDE, root=tmp_path, opener=op)
    v = planner.say(v["id"], "And now?", root=tmp_path, opener=op)
    assert len(made) == 1 and v["messages"][-1]["text"] == "Again."


# Closed at each moment before the request is sent: the turn goes on in a new session, on the model chosen meanwhile.
@pytest.mark.parametrize("at", ["memory_head", "turn_note", "_written"])
def test_a_conversation_closed_before_its_turn_is_sent_goes_on_in_a_new_session(tmp_path, monkeypatch, at):
    monkeypatch.setattr(conversation.hosting, "refusal", lambda *_a, **_k: "")
    op, made = opener([[("text", "Hello.")], [("text", "Never said.")]], [[("text", "On the other model.")]])
    cid = planner.start("Plan something", CLAUDE, root=tmp_path, opener=op)["id"]
    real, closed = getattr(planner.Planner, at), []

    def closing(conv, *a, **k):
        if not closed:
            closed.append(True)
            planner.set_model(cid, "claude-code/claude-opus-5", root=tmp_path)
        return real(conv, *a, **k)

    monkeypatch.setattr(planner.Planner, at, closing)
    v = planner.say(cid, "And now?", root=tmp_path, opener=op)
    assert v["messages"][-1]["text"] == "On the other model." and not v.get("stop"), v["messages"]
    assert [m["text"] for m in v["messages"]].count("And now?") == 1
    assert len(made) == 2 and made[0].closed and len(made[0].texts) == 1 and "And now?" in made[1].texts[0]


# Closed while it answers: said in plain words, with the message kept; its retry goes on in a new session.
def test_a_conversation_closed_while_it_answers_says_so(tmp_path):
    op, made = opener([[("text", "Hello.")], [("text", "Never said.")]], [[("text", "Here it is.")]])
    cid = planner.start("Plan something", CLAUDE, root=tmp_path, opener=op)["id"]

    def turn(**_kw):
        planner.set_memory(cid, False, root=tmp_path)
        raise AttributeError("'NoneType' object has no attribute 'write'")

    made[0].turn = turn
    with pytest.raises(conversation.TurnStopped, match="its session was closed while it answered"):
        planner.say(cid, "And now?", root=tmp_path, opener=op)
    v = planner.get(cid, root=tmp_path)
    assert v["stop"]["prompt"] == "And now?" and "NoneType" not in v["messages"][-1]["text"]
    assert len(made) == 1, "no other model is tried for it"
    assert planner.retry(cid, root=tmp_path, opener=op)["messages"][-1]["text"] == "Here it is."
