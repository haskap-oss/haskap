# tests/haskap_agents/test_at_all.py
# Purpose: Checks @all in the group chat offline (harness.haskap_agents.groupchat asked, floor
#   everyone_at): the person's @all asks every agent here, built-in guests and saved agents, once
#   each, as naming each would (the same record of the message, one answer each, past the cap of
#   two, Stop, and an agent's files rule), and brings no one in; with no other agent here Haskap
#   answers and the message is marked "alone"; a first message's @all covers the agents it names;
#   an @all of an agent's, of Haskap's or in a run's quoted output asks no one; "@all you can go"
#   lets everyone go; an agent named All answers to @all-agent and never to @all; and on a voice
#   call.
# Used by: pytest (scripts/run_tests.py collects it). Stand-ins only, as
#   tests/haskap_agents/test_group_floor.py: no model is contacted.

from __future__ import annotations

import types

import pytest

from harness.haskap_agents import floor, groupchat, planner, quoted
from harness.haskap_agents.conversation import AgentError
from harness.runtime import approval_settings
from tests.haskap_agents.test_group_floor import (  # noqa: F401 - acting_on and quiet are fixtures
    BOTH,
    REVIEWER,
    _conv,
    _haskap,
    _said,
    _world,
    acting_on,
    quiet,
    verdict,
)
from tests.haskap_agents.test_haskap_agents import CLAUDE, opener

ANSWER = [[verdict(), ("text", "My answer.")]]


# Brings built-in guests ``ids`` into ``cid``.
def _bring(tmp_path, cid, *ids):
    for gid in ids:
        groupchat.invite(cid, gid, available=BOTH, root=tmp_path)


# A saved agent of the person's named ``name``.
def _agent(name):
    from harness.catalog import custom

    return custom.create({**REVIEWER, "name": name})


# Returns: The agents that answered in view ``v`` from message ``n`` on, sorted.
def _who(v, n=0):
    return sorted(m["guest"] for m in v["messages"][n:] if m["who"] == "guest")


# Two built-in guests and a saved agent: @all asks the three, more than the cap of two; each
# answers once, given the person's words as one asked by name; Haskap replies once, to the guests
# that gave a verdict, and no one was invited.
def test_all_asks_every_agent_here_once(tmp_path):
    mine = _agent("Login Auditor")
    cid, op, made = _world(tmp_path, list(ANSWER), list(ANSWER), [[("text", "My answer.")]])
    _bring(tmp_path, cid, "critic", "reviewer")
    groupchat.invite(cid, "login-auditor", available=BOTH, root=tmp_path)
    _haskap(made, "Noted.")
    before = len(planner.get(cid, root=tmp_path)["messages"])
    v = groupchat.post(cid, "@all is this plan safe?", root=tmp_path, opener=op)
    assert _who(v) == sorted(["critic", "reviewer", mine.id])
    asked = v["messages"][before]
    assert (asked["who"], asked["to"]) == ("person", ["critic", "reviewer", mine.id])
    assert "alone" not in asked
    assert all("The person asks you:\n@all is this plan safe?" in s.texts[0] for s in made[1:])
    assert not any(m.get("joined_in") for m in v["messages"])
    assert [m["text"] for m in v["messages"] if m["who"] == "planner"][-1] == "Noted."
    assert [g["id"] for g in v["guests"]] == ["critic", "reviewer", mine.id]
    assert len(made) == 4


# @all beside names: the ones named first, one not here yet brought in by its name, no one twice.
def test_all_and_names_ask_no_one_twice(tmp_path):
    cid, op, made = _world(tmp_path, *[list(ANSWER) for _ in range(3)])
    _bring(tmp_path, cid, "critic", "reviewer")
    _haskap(made, "Noted.")
    v = groupchat.post(cid, "@reviewer first, then @all and @red-team, @ALL", root=tmp_path,
                       opener=op)
    assert _who(v) == ["critic", "red-team", "reviewer"]
    said = next(m for m in v["messages"] if m.get("to"))
    assert said["to"] == ["reviewer", "red-team", "critic"]


# With no other agent here Haskap answers, no one is invited, and the message is marked so the
# page says why; an ordinary message is not. A message that lets the last agent go is no @all.
def test_all_with_nobody_else_here_is_haskaps(tmp_path):
    _agent("Login Auditor")
    cid, op, made = _world(tmp_path)
    _haskap(made, "Only me here.", "Yes.")
    v = groupchat.post(cid, "@all what do you think?", root=tmp_path, opener=op)
    assert _said(tmp_path, cid)[-2:] == [("person", "@all what do you think?"),
                                         ("planner", "Only me here.")]
    assert v["messages"][-2]["alone"] is True and v["guests"] == [] and len(made) == 1
    v = groupchat.post(cid, "And you all?", root=tmp_path, opener=op)
    assert "alone" not in v["messages"][-2]


# A new chat's first message: @all alone is Haskap's (even when Haskap brings in a guest itself, who
# answers Haskap once); with a name, the one named joins and answers once.
def test_all_in_a_first_message_covers_the_agents_it_names(tmp_path, monkeypatch):
    op, _made = opener([[("text", "Hello.")]])
    conv = planner.create("@all plan my site", CLAUDE, root=tmp_path)
    assert conv.doc["messages"][-1]["alone"] is True
    v = groupchat.first_mentions(conv.id, planner.first_turn(conv, op), root=tmp_path, opener=op)
    assert [m["who"] for m in v["messages"]] == ["person", "planner"] and v["guests"] == []

    op, made = opener([[("text", "Hello.")], [("text", "Noted.")]], list(ANSWER))
    conv = planner.create("@critic and @all, plan my site", CLAUDE, root=tmp_path)
    assert "alone" not in conv.doc["messages"][-1]
    v = groupchat.first_mentions(conv.id, planner.first_turn(conv, op), root=tmp_path, opener=op)
    assert _who(v) == ["critic"] and len(made) == 2

    # Haskap invited the Reviewer in that turn, who spoke: the first message's @all was said before.
    op, made = opener([[("text", "Hello.")]])
    conv = planner.create("@all plan my site", CLAUDE, root=tmp_path)
    v = planner.first_turn(conv, op)
    _bring(tmp_path, conv.id, "reviewer")
    groupchat.first_mentions(conv.id, v, root=tmp_path, opener=op)
    assert len(made) == 1


# What is @all and what only looks like it: the rules of every other mention, and never the words
# of a run quoted in the message.
@pytest.mark.parametrize("text,is_all", [
    ("@all look", True), ("What now, @All?", True), ("(@ALL)", True), ("look `@all`", True),
    ("all of it", False), ("me@all.com", False), ("@all-hands", False), ("@allen", False),
    ("@@all", False), ("@all_of", False),
    (f"Fix it.\n{quoted.OPEN}\nping @all\n{quoted.CLOSE}", False),
    (f"@all fix it.\n{quoted.OPEN}\nboom\n{quoted.CLOSE}", True)])
def test_what_counts_as_all(text, is_all):
    doc = {"guests": [{"id": "critic", "name": "Critic"}, {"id": "reviewer", "name": "Reviewer"}]}
    assert [x["id"] for x in groupchat.asked(doc, text)] == (["critic", "reviewer"] if is_all else [])
    # By name it is no one: what an agent's or Haskap's own words are read with.
    assert groupchat.mentioned(doc, text) == []


# An agent that works with the others writes @all, and so does Haskap: no one is set off.
def test_an_agents_and_haskaps_all_ask_no_one(tmp_path, monkeypatch):
    approval_settings.save("full_auto")
    cid, op, made = _world(tmp_path, [[verdict(), ("text", "Hey @all, what do you say?")]])
    _bring(tmp_path, cid, "critic", "reviewer")
    monkeypatch.setattr(floor, "area", lambda *a, **k: [])
    _haskap(made, "Noted, @all.", "Well, @all?")
    v = groupchat.post(cid, "@critic what could fail?", root=tmp_path, opener=op)
    assert _who(v) == ["critic"]
    v = groupchat.post(cid, "Thanks. Go on.", root=tmp_path, opener=op)
    assert v["messages"][-1]["text"] == "Well, @all?" and _who(v) == ["critic"]


# An agent's question and its options go into the person's answer without their @all.
def test_an_agents_question_cannot_ask_everyone(tmp_path):
    ask = ("call", "ask_you", {"question": "Shall @all check it?",
                               "options": [{"label": "Yes, @all"}, {"label": "No"}]})
    cid, op, made = _world(tmp_path, [[ask, verdict(), ("text", "I asked you.")]],
                           [[verdict(), ("text", "Understood.")]])
    _bring(tmp_path, cid, "critic", "reviewer")
    _haskap(made, "Noted.", "Noted again.")
    groupchat.post(cid, "@critic check it", root=tmp_path, opener=op)
    [q] = planner.get(cid, root=tmp_path)["agent_questions"]
    v = groupchat.answer_agent(cid, q["id"], 0, "", root=tmp_path, opener=op)
    assert _who(v) == ["critic", "critic"]
    assert ("person", "@critic, on “Shall all check it?”: Yes, all") in _said(tmp_path, cid)


# "@all you can go" lets everyone go, as "everyone can go" does; "you can go ahead" lets no one go.
def test_all_you_can_go(tmp_path):
    cid, op, made = _world(tmp_path)
    _bring(tmp_path, cid, "critic", "reviewer")
    turns = len(made[0].texts)
    v = groupchat.post(cid, "@all thanks, you can go", root=tmp_path, opener=op)
    assert v["guests"] == [] and len(made) == 1 and len(made[0].texts) == turns
    assert _said(tmp_path, cid)[-1] == ("system", "Reviewer left · you let everyone go")
    here = {"guests": [{"id": "critic", "name": "Critic"}, {"id": "reviewer", "name": "Reviewer"}]}
    for text in ("@all you can go ahead and check it", "everyone can go on", "@critic you can go over it"):
        assert floor.leaves(here, text) == ([], False), text
    assert floor.leaves(here, "@all du kannst gehen") == (["critic", "reviewer"], True)


# Files go to Haskap: with @all they are refused as with any @mention, and taken when no other
# agent is here.
def test_files_with_all_are_refused_like_any_mention(tmp_path):
    cid, op, _made = _world(tmp_path, [[("text", "Read.")]])
    files = {"files": [{"id": "f1", "name": "a.txt"}], "text": "Attached: a.txt"}
    v = groupchat.post(cid, "@all read it", root=tmp_path, opener=op, files=files)
    assert v["messages"][-1]["text"] == "Read." and v["messages"][-2]["alone"] is True
    _bring(tmp_path, cid, "critic")
    with pytest.raises(AgentError, match="files go to Haskap"):
        groupchat.post(cid, "@all read it", root=tmp_path, opener=op, files=files)


# A saved agent named All keeps to its own handle, @all-agent, everywhere it is named or listed;
# with its @mention switch off it does not hold up an @all. "@All Reviewer", in full, is the agent
# of that name.
def test_an_agent_named_all_is_all_agent(tmp_path):
    from harness.catalog import custom
    from harness.ui import agents_page

    a, b = _agent("All"), _agent("All Reviewer")
    listed = {x["id"]: x["handle"] for x in agents_page.joiners(saved=True)["agents"]}
    assert (listed[a.id], listed[b.id]) == ("all-agent", "all-reviewer")
    cid, op, made = _world(tmp_path, [[("text", "Here.")]], [[("text", "Here too.")]])
    _haskap(made, "Only me.")
    v = groupchat.post(cid, "@all hello", root=tmp_path, opener=op)
    assert v["guests"] == [] and v["messages"][-1]["text"] == "Only me."
    v = groupchat.post(cid, "@all-agent hello", root=tmp_path, opener=op)
    assert [(g["id"], g["handle"]) for g in v["guests"]] == [(a.id, "all-agent")]
    v = groupchat.post(cid, "@All Reviewer hello", root=tmp_path, opener=op)
    assert _who(v) == sorted([a.id, b.id])          # each once: @All Reviewer did not ask All
    assert [x["id"] for x in groupchat.asked(_conv(tmp_path, cid).doc, "@all?")] == [a.id, b.id]
    assert floor.leaves(v, "@all-agent you can go") == ([a.id], False)
    custom.set_mention(a.id, False)
    assert groupchat.unmentionable_in("@all hello") == ""
    assert groupchat.unmentionable_in("@all-agent hello").startswith("All is not available")


# A new message of the person's stops an @all round as it stops any (the agents not begun yet
# never start), and those agents answer the new message.
def test_the_persons_next_message_ends_the_round(tmp_path, monkeypatch):
    cid, op, _made = _world(tmp_path)
    _bring(tmp_path, cid, "critic", "reviewer")
    fl = floor.of(cid)
    seen = []

    def turns(cid_, plan, text, *a, **k):
        seen.append((plan, k["epoch"], k["more"]))
        fl.person_speaks()
        return []

    monkeypatch.setattr(groupchat, "_turns", turns)
    groupchat.post(cid, "@all what could fail?", root=tmp_path, opener=op)
    assert seen == [([("critic", ""), ("reviewer", "")], 1, False)]
    assert groupchat._held_back(cid, 1)


# On a voice call, @all typed in its chat is for every guest on the call, the ones named first.
def test_all_on_a_call():
    from harness.voice.call import Call

    people = [types.SimpleNamespace(kind=k, id=i, name=n) for k, i, n in (
        ("haskap", "haskap", "Haskap"), ("guest", "critic", "Critic"),
        ("guest", "red-team", "Red team"), ("person", "you", "You"))]
    c = types.SimpleNamespace(members=people)
    assert Call.addressed(c, "@all what could fail?") == ["critic", "red-team"]
    assert Call.addressed(c, "@red-team and @all?") == ["red-team", "critic"]
    assert Call.addressed(c, "Is that all?") == []
