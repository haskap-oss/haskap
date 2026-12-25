# tests/haskap_agents/test_acting.py
# Purpose: Checks how agents take part in chats, which follows the approval mode
#   (harness.haskap_agents.acting): in Ask, the default, an agent something landed in the area of
#   asks the person first ("Critic has something to add") and speaks only on Let it speak, and
#   Haskap asks before it replies to the agents' points; in Checks pass agents join in by
#   themselves and Haskap still asks; in Full auto they talk to each other and Haskap replies.
#   An agent the person @mentions always answers; Not now leaves it; an answered question cannot
#   be answered again; the mode in force when something happens counts.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.haskap_agents import acting, conversation, groupchat, planner
from harness.runtime import approval_settings
from tests.haskap_agents.test_group_floor import (
    BOTH,
    _give_area,
    _haskap,
    _said,
    _world,
    quiet,  # noqa: F401 - the fixture
    verdict,
)


# These scenarios script who speaks when, so the floor joins agents by their words alone: an
# installed search model (whose semantic pass also lets an agent join on its area) would add
# speakers they do not script (harness.haskap_agents.floor._area_embedder).
@pytest.fixture(autouse=True)
def _lexical_floor(monkeypatch):
    from harness.haskap_agents import tool_search

    monkeypatch.setattr(tool_search, "model_embedder", lambda: (None, "not installed here"))


def _asks(tmp_path, cid):
    return [m["asks"] for m in planner.get(cid, root=tmp_path)["messages"] if m.get("asks")]


def test_off_an_agent_asks_first_and_haskap_too(tmp_path):
    cid, op, made = _world(tmp_path, [[verdict(), ("text", "Signature is fine.")]],
                           [[verdict("concerns", "Two callers seek."), ("text", "Callers seek.")]])
    groupchat.invite(cid, "critic", available=BOTH, root=tmp_path)
    groupchat.invite(cid, "reviewer", available=BOTH, root=tmp_path)
    _give_area("critic", "failure modes")
    groupchat.post(cid, "@reviewer is streaming safe, or are there failure modes?",
                   root=tmp_path, opener=op)
    said = [t for w, t in _said(tmp_path, cid) if w in ("guest", "planner")]
    # The Reviewer was asked by name, so it answered; the Critic asked first; Haskap did not
    # reply to the Reviewer before the person let it.
    assert said[-1] == "Signature is fine." and "Callers seek." not in said
    critic, haskap = _asks(tmp_path, cid)
    assert (critic["kind"], critic["agent"], critic["answer"]) == ("guest", "critic", None)
    assert (haskap["kind"], haskap["names"], haskap["answer"]) == ("haskap", ["Reviewer"], None)
    # Let it speak: the Critic answers the message it asked about; then Haskap asks again before
    # replying to its concerns.
    groupchat.allow(cid, critic["id"], True, root=tmp_path, opener=op)
    said = [t for w, t in _said(tmp_path, cid) if w == "guest"]
    assert said[-1] == "Callers seek."
    asks = _asks(tmp_path, cid)
    assert asks[0]["answer"] == "yes" and asks[-1]["kind"] == "haskap" and asks[-1]["names"] == ["Critic"]
    with pytest.raises(conversation.AgentError, match="answered already"):
        groupchat.allow(cid, critic["id"], True, root=tmp_path, opener=op)
    # Not now: Haskap does not reply; Let Haskap reply: it does.
    groupchat.allow(cid, asks[1]["id"], False, root=tmp_path, opener=op)
    _haskap(made, "Noted the Critic's point.")
    groupchat.allow(cid, asks[-1]["id"], True, root=tmp_path, opener=op)
    said = [(w, t) for w, t in _said(tmp_path, cid) if w in ("guest", "planner")]
    assert said[-1] == ("planner", "Noted the Critic's point.")
    assert [a["answer"] for a in _asks(tmp_path, cid)] == ["yes", "no", "yes"]


# The three modes, each for agents and for Haskap; there is no setting beside it.
def test_the_approval_mode_decides_how_agents_take_part():
    assert acting.level("critic") == "ask" and acting.level("haskap") == "ask"
    for mode, agents, haskap in (("auto_checks", "join", "ask"), ("full_auto", "team", "join"),
                                 ("ask", "ask", "ask")):
        approval_settings.save(mode)
        assert (acting.level("critic"), acting.level("haskap")) == (agents, haskap)
        assert acting.on("critic") is (mode != "ask") and acting.team("critic") is (agents == "team")
        assert acting.on("haskap") is (mode == "full_auto") and not acting.team("haskap")
    for gone in ("set_level", "set_all", "state"):
        assert not hasattr(acting, gone)
    assert "acting_agents" not in vars(__import__("harness.runtime.agent_profiles",
                                                  fromlist=["x"]))


# Checks pass: the Critic, in whose area the message lands, speaks without asking; Haskap asks
# before it replies to it. The mode changed meanwhile counts for what happens next.
def test_when_checks_pass_agents_join_in_and_haskap_still_asks(tmp_path):
    cid, op, made = _world(tmp_path, [[verdict("concerns", "Callers seek."), ("text", "They seek.")]],
                           [[verdict("concerns", "Two."), ("text", "Two of them.")]])
    groupchat.invite(cid, "critic", available=BOTH, root=tmp_path)
    _give_area("critic", "failure modes")
    approval_settings.save("auto_checks")
    _haskap(made, "It streams.", "Still streams.")
    groupchat.post(cid, "Are there failure modes?", root=tmp_path, opener=op)
    said = [(w, t) for w, t in _said(tmp_path, cid) if w in ("guest", "planner")]
    assert said[-2:] == [("planner", "It streams."), ("guest", "They seek.")]
    [ask] = _asks(tmp_path, cid)
    assert (ask["kind"], ask["names"]) == ("haskap", ["Critic"])
    approval_settings.save("ask")
    groupchat.post(cid, "More failure modes?", root=tmp_path, opener=op)
    assert _asks(tmp_path, cid)[-1]["kind"] == "guest"


# Full auto: an agent that @mentions another has it answer (past the cap of replies, as
# it was asked by name), and its @you reaches the person as a "needs you" notification.
def test_in_full_auto_an_agent_asks_another_and_you(tmp_path):
    from harness.runtime import notifications

    cid, op, made = _world(
        tmp_path,
        [[verdict("concerns", "Streams may drop."),
          ("text", "@reviewer, check whether the API retries. @you decide on retries.")]],
        [[verdict(), ("text", "It retries twice.")]])
    groupchat.invite(cid, "critic", available=BOTH, root=tmp_path)
    groupchat.invite(cid, "reviewer", available=BOTH, root=tmp_path)
    approval_settings.save("full_auto")
    _haskap(made, "Noted.")
    groupchat.post(cid, "@critic what can go wrong?", root=tmp_path, opener=op)
    said = [(w, t) for w, t in _said(tmp_path, cid) if w in ("guest", "planner")]
    assert said[-3:] == [("guest", "@reviewer, check whether the API retries. @you decide on retries."),
                         ("guest", "It retries twice."), ("planner", "Noted.")]
    [need] = [i for i in notifications.view()["items"] if i["title"] == "Critic needs you"]
    assert need["kind"] == "needs" and need["open"] == {"kind": "planner", "id": cid}
    assert "decide on retries" in need["words"] and "@you" not in need["words"]


# Full auto: two agents go back and forth, each asking the other by name, and one asked
# again answers again (it spoke already); then each, having read the others, stays quiet (PASS)
# and the round ends.
def test_in_full_auto_agents_go_back_and_forth(tmp_path):
    cid, op, made = _world(
        tmp_path,
        [[verdict("concerns", "Streams may drop."), ("text", "@reviewer, does the API retry?")]],
        [[verdict(), ("text", "Twice. @critic, is twice enough?")]],
        [[verdict(), ("text", "Twice is enough.")]],
        [[("text", "PASS")]])
    groupchat.invite(cid, "critic", available=BOTH, root=tmp_path)
    groupchat.invite(cid, "reviewer", available=BOTH, root=tmp_path)
    approval_settings.save("full_auto")
    _haskap(made, "Noted.")
    groupchat.post(cid, "@critic what can go wrong?", root=tmp_path, opener=op)
    said = [t for w, t in _said(tmp_path, cid) if w in ("guest", "planner")]
    assert said[-4:] == ["@reviewer, does the API retry?", "Twice. @critic, is twice enough?",
                         "Twice is enough.", "Noted."]
    # The Reviewer read the Critic's last word and had nothing to add: nothing of it is shown,
    # no card is kept, and the Critic (who had read everything) was not asked again.
    assert "PASS" not in str(planner.get(cid, root=tmp_path)["messages"])
    assert len(made) == 5
    # Asked by another agent, an agent answers it, in one short line when it only agrees: it is
    # never told it may stay quiet.
    asked = made[2].texts[-1]
    assert "Critic asks you, by name." in asked and "Agreed" in asked and "PASS" not in asked
    assert "do not @mention Critic back" in asked


# Agents named together write at once (groupchat.PARALLEL as shipped): neither waits for the
# other, each reply lands as soon as it is done (the faster first, though named second), and
# Haskap replies once both are in.
@pytest.mark.agents_at_once
def test_agents_named_together_write_at_once_and_land_as_each_is_done(tmp_path):
    import threading
    import time

    cid, op, made = _world(tmp_path)
    groupchat.invite(cid, "critic", available=BOTH, root=tmp_path)
    groupchat.invite(cid, "reviewer", available=BOTH, root=tmp_path)
    approval_settings.save("full_auto")
    _haskap(made, "Noted both.")
    together = threading.Barrier(2, timeout=10)
    opened: list = []

    class Session:
        def __init__(self, kw):
            self.kw, self.n = kw, len(opened)
            opened.append(self)

        def turn(self, **kw):
            if self.n > 1:              # talking it over: nothing to add
                return {"status": "completed", "text": groupchat.PASS, "requests": 1}
            together.wait()             # each waits for the other: they write at once
            if self.n == 0:
                time.sleep(0.3)         # the first one opened is the slower
            return {"status": "completed", "text": "slow" if self.n == 0 else "fast",
                    "requests": 1}

        def close(self):
            pass

    def guests(**kw):
        if "# Haskap" in kw["instructions"]:
            return op(**kw)
        return Session(kw), {}

    groupchat.post(cid, "@critic @reviewer what do you both think?", root=tmp_path,
                   opener=guests)
    msgs = planner.get(cid, root=tmp_path)["messages"]
    said = [(m["who"], m["text"], m.get("guest")) for m in msgs if m["who"] in ("guest", "planner")]
    assert [(w, t) for w, t, _ in said[-3:]] == [("guest", "fast"), ("guest", "slow"),
                                                 ("planner", "Noted both.")]
    assert {g for _, _, g in said[-3:-1]} == {"critic", "reviewer"}


# Full auto, with no @mention at all: two agents answer the person together, then talk it
# over as a group does. Each reads what the other said; the Critic adds a disagreement, the
# Reviewer has nothing to add (PASS) and then reads the Critic's new point and again passes; the
# round ends when no one adds anything, and Haskap replies once.
def test_in_full_auto_agents_talk_it_over_until_no_one_adds_anything(tmp_path):
    cid, op, made = _world(
        tmp_path,
        [[verdict(), ("text", "Retries cover it.")]],
        [[verdict(), ("text", "The API is idempotent.")]],
        [[verdict("concerns", "Not on writes."), ("text", "Only for reads: writes are not.")]],
        [[("text", "PASS")]],
        [[("text", " pass. ")]])
    groupchat.invite(cid, "critic", available=BOTH, root=tmp_path)
    groupchat.invite(cid, "reviewer", available=BOTH, root=tmp_path)
    approval_settings.save("full_auto")
    _haskap(made, "Noted: writes need a guard.")
    groupchat.post(cid, "@critic @reviewer is a retry safe?", root=tmp_path, opener=op)
    said = [(w, t) for w, t in _said(tmp_path, cid) if w in ("guest", "planner")]
    assert said[-4:] == [("guest", "Retries cover it."), ("guest", "The API is idempotent."),
                         ("guest", "Only for reads: writes are not."),
                         ("planner", "Noted: writes need a guard.")]
    # Each turn in the discussion was given the round so far and told it may stay quiet.
    critic_floor, reviewer_floor, reviewer_again = (made[i].texts[-1] for i in (3, 4, 5))
    assert groupchat.DISCUSS_LABEL in critic_floor and "Reviewer: The API is idempotent." in critic_floor
    assert "You: Retries cover it." in critic_floor
    # They reply at the same time, each told who else does, so a point is left to the one whose
    # area it is rather than made by both.
    assert "replying at the same time as you: Reviewer" in critic_floor
    assert "replying at the same time as you: Critic" in reviewer_floor
    assert "Critic: Retries cover it." in reviewer_floor
    assert "Critic: Only for reads: writes are not." in reviewer_again
    # The passes left nothing: no message, no card; no one was asked a third time.
    msgs = planner.get(cid, root=tmp_path)["messages"]
    assert not [m for m in msgs if "PASS" in str(m.get("text", "")).upper()]
    assert len(made) == 6


# A long discussion pauses past groupchat.DISCUSS_CHECK replies and asks the person, never stops
# by itself: Let them go on resumes it from where it was, and Haskap replies to those who spoke.
def test_a_long_discussion_checks_in_and_goes_on_when_the_person_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(groupchat, "DISCUSS_CHECK", 1)
    cid, op, made = _world(
        tmp_path,
        [[verdict(), ("text", "Retries cover it.")]],
        [[verdict(), ("text", "The API is idempotent.")]],
        [[verdict("concerns", "Not on writes."), ("text", "Only for reads.")]],
        [[("text", "PASS")]],
        [[verdict(), ("text", "Then guard the writes.")]],
        [[("text", "PASS")]])
    groupchat.invite(cid, "critic", available=BOTH, root=tmp_path)
    groupchat.invite(cid, "reviewer", available=BOTH, root=tmp_path)
    approval_settings.save("full_auto")
    _haskap(made, "Agreed: guard the writes.")
    groupchat.post(cid, "@critic @reviewer is a retry safe?", root=tmp_path, opener=op)
    ask = _asks(tmp_path, cid)[-1]
    assert (ask["kind"], ask["answer"]) == ("discuss", None)
    said = [(w, t) for w, t in _said(tmp_path, cid) if w in ("guest", "planner")]
    assert said[-1] == ("guest", "Only for reads.") and len(made) == 5
    # Haskap waits for the person's answer, so Let them go on is never refused as it speaks.
    turns = len(made[0].texts)
    assert sorted(_asks(tmp_path, cid)[-1]["names"]) == ["Critic", "Reviewer"]
    groupchat.allow(cid, ask["id"], True, root=tmp_path, opener=op)
    said = [(w, t) for w, t in _said(tmp_path, cid) if w in ("guest", "planner")]
    assert said[-1] == ("guest", "Then guard the writes.") and len(made[0].texts) == turns
    # (Past DISCUSS_CHECK again, it asks again; That's enough ends it.)
    again = _asks(tmp_path, cid)[-1]
    assert (again["kind"], again["answer"]) == ("discuss", None) and again["id"] != ask["id"]
    groupchat.allow(cid, again["id"], False, root=tmp_path, opener=op)
    said = [(w, t) for w, t in _said(tmp_path, cid) if w in ("guest", "planner")]
    assert said[-2:] == [("guest", "Then guard the writes."),
                         ("planner", "Agreed: guard the writes.")]
    # Then it replied once, to everyone who spoke in the discussion.
    told = made[0].texts[-1]
    assert len(made[0].texts) == turns + 1 and "Critic, Reviewer gave their verdict" in told, told[-300:]


# That's enough ends the discussion where it paused, and Haskap then replies once to those who
# spoke; no agent speaks again.
def test_thats_enough_ends_the_discussion_and_haskap_replies(tmp_path, monkeypatch):
    monkeypatch.setattr(groupchat, "DISCUSS_CHECK", 1)
    cid, op, made = _world(
        tmp_path,
        [[verdict(), ("text", "Retries cover it.")]],
        [[verdict(), ("text", "The API is idempotent.")]],
        [[verdict("concerns", "Not on writes."), ("text", "Only for reads.")]],
        [[("text", "PASS")]])
    groupchat.invite(cid, "critic", available=BOTH, root=tmp_path)
    groupchat.invite(cid, "reviewer", available=BOTH, root=tmp_path)
    approval_settings.save("full_auto")
    _haskap(made, "Thanks: writes need a guard.")
    groupchat.post(cid, "@critic @reviewer is a retry safe?", root=tmp_path, opener=op)
    ask = _asks(tmp_path, cid)[-1]
    groupchat.allow(cid, ask["id"], False, root=tmp_path, opener=op)
    said = [(w, t) for w, t in _said(tmp_path, cid) if w in ("guest", "planner")]
    assert said[-1] == ("planner", "Thanks: writes need a guard.") and len(made) == 5


# A large group talks it over without every agent speaking each time: when more than
# groupchat.FLOOR_SPEAKERS have something new to read, the turn goes to those whose area it
# concerns (each judged only on what the others said); the rest have heard it, and come in when
# something new is said, here once the Assumption auditor speaks.
def test_a_large_group_gives_the_floor_to_the_agents_it_concerns(tmp_path):
    cid, op, made = _world(
        tmp_path,
        [[verdict(), ("text", "Retries hide failure modes.")]],
        [[verdict(), ("text", "There are hidden assumptions about the network.")]],
        [[verdict(), ("text", "We assume the network never drops a write.")]],
        [[("text", "PASS")]], [[("text", "PASS")]], [[("text", "PASS")]])
    for gid, area in (("critic", "failure modes"), ("reviewer", "evidence"),
                      ("red-team", "attacks"), ("assumptions", "hidden assumptions")):
        groupchat.invite(cid, gid, available=BOTH, root=tmp_path)
        _give_area(gid, area)
    approval_settings.save("full_auto")
    _haskap(made, "Noted.")
    groupchat.post(cid, "@critic @reviewer is a retry safe?", root=tmp_path, opener=op)
    said = [t for w, t in _said(tmp_path, cid) if w in ("guest", "planner")]
    assert said[-4:] == ["Retries hide failure modes.",
                         "There are hidden assumptions about the network.",
                         "We assume the network never drops a write.", "Noted."]
    # Four had something new to read; only the Assumption auditor's area was in it, so it spoke
    # alone (told no one else replies with it); then the other three read it and passed.
    auditor = made[3].texts[-1]
    assert groupchat.DISCUSS_LABEL in auditor and "at the same time as you" not in auditor
    assert "Reviewer: There are hidden assumptions about the network." in auditor
    assert "replying at the same time as you: Reviewer (evidence), Red team (attacks)" \
        in made[4].texts[-1]
    assert len(made) == 7


# The round as an agent reads it: the latest groupchat.FLOOR_MESSAGES in full; before them each
# earlier one in short (its first sentence), so nothing drops out of view unsaid.
def test_the_round_keeps_the_latest_in_full_and_the_earlier_in_short():
    msgs = [{"who": "guest", "guest": "critic", "name": "Critic",
             "text": f"Point {i}. More words that only the full text has."} for i in range(12)]
    msgs[0] = {"who": "person", "text": "Is it safe? Tell me everything."}
    text = groupchat._round_text(msgs, "critic")
    head, full = text.split("Then, in full:")
    assert head.startswith("Earlier in this round, in short:")
    assert "- The person: Is it safe?…" in head and "- You: Point 1.…" in head
    assert "More words" not in head
    assert full.count("You: Point") == groupchat.FLOOR_MESSAGES
    assert "You: Point 11. More words that only the full text has." in full
    short = groupchat._round_text(msgs[-3:], "reviewer")
    assert "Earlier" not in short and short.startswith("Critic: Point 9.")


# An agent asks the person with its ask_you tool, not by writing @you: the question is kept with
# its options (for the question panel, tagged with its name) and raises a "needs you"
# notification; the person's answer is said in the chat to that agent, which answers it, and the
# notification is done.
def test_an_agent_asks_you_a_question_and_your_answer_goes_back_to_it(tmp_path):
    from harness.runtime import notifications

    cid, op, made = _world(
        tmp_path,
        [[("call", "ask_you", {"question": "Build on your pages or replace them?",
                               "options": [{"label": "Build on them", "detail": "Keep them"},
                                           {"label": "Replace them"}]}),
          verdict(), ("text", "I asked you above.")]],
        [[verdict(), ("text", "Then I will keep your pages.")]])
    groupchat.invite(cid, "critic", available=BOTH, root=tmp_path)
    _haskap(made, "Noted.", "Noted again.")
    groupchat.post(cid, "@critic what about my pages?", root=tmp_path, opener=op)
    v = planner.get(cid, root=tmp_path)
    [q] = v["agent_questions"]
    assert (q["agent"], q["name"], q["question"], q["answer"]) == (
        "critic", "Critic", "Build on your pages or replace them?", None)
    assert [o["label"] for o in q["options"]] == ["Build on them", "Replace them"]
    need = [i for i in notifications.view()["items"] if i.get("title") == "Critic needs you"]
    assert need and not need[-1].get("done")
    groupchat.answer_agent(cid, q["id"], 0, "", root=tmp_path, opener=op)
    said = [(w, t) for w, t in _said(tmp_path, cid) if w in ("person", "guest")]
    assert ("person", "@critic, on “Build on your pages or replace them?”: Build on them") in said
    assert said[-1] == ("guest", "Then I will keep your pages.")
    assert planner.get(cid, root=tmp_path)["agent_questions"][0]["answer"] == "Build on them"
    assert [i for i in notifications.view()["items"] if i.get("title") == "Critic needs you"][-1]["done"]
    with pytest.raises(conversation.AgentError, match="answered already"):
        groupchat.answer_agent(cid, q["id"], 1, "", root=tmp_path, opener=op)
