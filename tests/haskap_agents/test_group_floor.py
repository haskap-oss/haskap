# tests/haskap_agents/test_group_floor.py
# Purpose: Checks the group chat's floor offline (harness.haskap_agents.floor and groupchat):
#   agents brought in with @ stay; one speaker at a time in Haskap's order (the person, then the
#   agents they named, then agents joining in on their topic); at most two agent replies per
#   message of the person's unless they ask for more; the person's message stops an agent reply
#   being written ("Critic stopped to let you speak") and the agents answer the new message
#   instead; a claimed topic is in every other agent's brief and another agent cannot claim it
#   again; an agent joins in at most once per event; leaving by × on the chip, by "@critic you
#   can go" and by "everyone can go", each a quiet line; @critic brings it back with what it
#   knew; and an idle agent only raises the corner notification, never a chat message nor
#   anything in Haskap's context.
# Used by: pytest (scripts/run_tests.py collects it). Stand-ins only: Haskap's and the agents'
#   sessions are tests.haskap_agents' fake host sessions (their tools called over the real MCP
#   socket); no model is contacted.

from __future__ import annotations

import threading
import time

import pytest

from harness.haskap_agents import floor, groupchat, ledger, planner
from tests.haskap_agents.test_haskap_agents import CHATGPT, CLAUDE, TASK, _error, opener

BOTH = [CLAUDE, CHATGPT]


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    # A guest's catalog skill, without its catalog source fetched here; the plan's entries count
    # as installed (nothing is installed in a test).
    monkeypatch.setattr(groupchat, "skill_text", lambda g: f"# {g.skill}\nThe skill.")
    monkeypatch.setattr(planner, "install_problems", lambda doc, steps: [])
    monkeypatch.setattr(floor, "STOP_WAIT", 5.0)
    floor.reset()
    yield
    floor.reset()


def claim(topic):
    return ("call", "claim_topic", {"topic": topic})


def verdict(v="agree", summary="Fine."):
    return ("call", "give_verdict", {"verdict": v, "summary": summary})


# Returns: (conversation id, opener, sessions made): a conversation whose plan Haskap proposed;
#   ``scripts`` are the sessions opened after Haskap's (one per agent turn, in order).
def _world(tmp_path, *scripts):
    op, made = opener([[("call", "propose_task", TASK), ("text", "Proposed.")]], *scripts)
    v = planner.start("Fix my login bug", CLAUDE, root=tmp_path, opener=op)
    return v["id"], op, made


# Haskap's next turns (its session stays open) say ``texts``.
def _haskap(made, *texts):
    for t in texts:
        made[0].turns.append([("text", t)])


def _said(tmp_path, cid):
    return [(m["who"], m["text"]) for m in planner.get(cid, root=tmp_path)["messages"]]


def _conv(tmp_path, cid):
    from harness.haskap_agents.conversation import load
    from harness.haskap_agents.planner import Planner

    return load(Planner, cid, tmp_path)


# Gives agent ``gid`` topic ``topic`` as its claim_topic does.
def _claim(tmp_path, cid, gid, name, topic):
    told, refused = floor.claim(_conv(tmp_path, cid), gid, name, topic)
    assert not refused, told


# ----------------------------------------------------------------- the order

def test_the_floor_order_is_the_person_then_the_named_then_joining_agents(tmp_path):
    assert floor.order(["reviewer"], ["critic", "reviewer", "red-team"]) == ["reviewer", "critic"]
    assert floor.order(["a", "b", "c"], ["d"], more=True) == ["a", "b", "c", "d"]
    # In a conversation: the Reviewer is named; the Critic's topic is in the message, so it
    # joins in after it; then Haskap replies to them.
    cid, op, made = _world(tmp_path, [[claim("the API"), verdict(), ("text", "Signature is fine.")]],
                           [[verdict("concerns", "Two callers seek."), ("text", "Callers seek.")]])
    groupchat.invite(cid, "critic", available=BOTH, root=tmp_path)
    groupchat.invite(cid, "reviewer", available=BOTH, root=tmp_path)
    _claim(tmp_path, cid, "critic", "Critic", "failure modes")
    _haskap(made, "Noted both points.")
    v = groupchat.post(cid, "@reviewer is streaming safe, or are there failure modes?",
                       root=tmp_path, opener=op)
    said = [(w, t) for w, t in _said(tmp_path, cid) if w in ("person", "guest", "planner")]
    assert said[-4:] == [("person", "@reviewer is streaming safe, or are there failure modes?"),
                         ("guest", "Signature is fine."), ("guest", "Callers seek."),
                         ("planner", "Noted both points.")]
    guests = [m for m in v["messages"] if m["who"] == "guest"]
    assert [g["guest"] for g in guests] == ["reviewer", "critic"]
    assert "joined_in" not in guests[0] and guests[1]["joined_in"] is True
    assert guests[1]["topic"] == "failure modes"
    # Both stay.
    assert [g["id"] for g in v["guests"]] == ["critic", "reviewer"]
    assert floor.of(cid).view() == {"speaker": "", "queue": [], "hands": [], "busy": False}


def test_at_most_two_agent_replies_unless_the_person_asks_for_more(tmp_path):
    a = [[verdict(), ("text", "On failure modes.")]]
    b = [[verdict(), ("text", "On the API.")]]
    c = [[verdict(), ("text", "On security.")]]
    cid, op, made = _world(tmp_path, a, b, list(a), list(b), list(c))
    for g, t in (("critic", "failure modes"), ("reviewer", "the API"),
                 ("red-team", "security risks")):
        groupchat.invite(cid, g, available=BOTH, root=tmp_path)
        _claim(tmp_path, cid, g, groupchat.find(g).name, t)
    _haskap(made, "Here is my answer.", "Here it is again.")
    groupchat.post(cid, "What about failure modes, the API and security?", root=tmp_path,
                   opener=op)
    said = _said(tmp_path, cid)
    assert [t for w, t in said if w == "guest"] == ["On failure modes.", "On the API."]
    # "Everyone" asks for more: all three answer.
    groupchat.post(cid, "Everyone: failure modes, the API and security, once more?",
                   root=tmp_path, opener=op)
    said = _said(tmp_path, cid)
    assert [t for w, t in said if w == "guest"][2:] == ["On failure modes.", "On the API.",
                                                        "On security."]
    assert floor.asks_for_more("all of you, please") and not floor.asks_for_more("you two")
    assert floor.asks_for_more("x", named=3)


# ----------------------------------------------------------------- the person goes first

def test_the_persons_message_stops_a_reply_being_written(tmp_path):
    # The Critic's first reply waits (it is being written) until it is stopped; its next one
    # answers the person's new message.
    cid, op, made = _world(tmp_path, [[claim("failure modes"), ("wait",)]],
                           [[verdict(), ("text", "Then only reports/pdf.py and the CLI.")]])
    groupchat.invite(cid, "critic", available=BOTH, root=tmp_path)
    first = threading.Thread(target=groupchat.post, args=(cid, "@critic what could fail?"),
                             kwargs={"root": tmp_path, "opener": op}, daemon=True)
    first.start()
    fl = floor.of(cid)
    for _ in range(200):
        if fl.speaker == "critic" and len(made) == 2:
            break
        time.sleep(0.01)
    assert fl.speaker == "critic" and fl.agents_busy()
    _haskap(made, "Understood: internal callers only.")
    v = groupchat.post(cid, "Actually, only internal callers matter.", root=tmp_path, opener=op)
    first.join(10)
    assert not first.is_alive()
    said = [(w, t) for w, t in _said(tmp_path, cid) if w != "card"]
    i = said.index(("person", "@critic what could fail?"))
    assert said[i + 1:] == [
        ("system", "Critic stopped to let you speak"),
        ("person", "Actually, only internal callers matter."),
        ("planner", "Understood: internal callers only."),
        ("guest", "Then only reports/pdf.py and the CLI.")]
    # Nothing of the stopped reply was kept; the Critic answered the new message instead.
    assert len(v["cards"]) == 1
    assert "The person spoke while you were answering" in made[2].texts[0]
    assert "Actually, only internal callers matter." in made[2].texts[0]
    notice = next(m for m in v["messages"] if m["text"] == "Critic stopped to let you speak")
    assert notice["who"] == "system" and notice["floor"] == "stopped"


# Stop (the composer's control while an agent speaks) stops that agent: no reply of Haskap's
# follows, and the Stop is spent (Haskap's next turn runs).
def test_stop_on_an_agent_stops_it_and_not_haskaps_next_turn(tmp_path):
    from harness.haskap_agents import conversation

    cid, op, made = _world(tmp_path, [[("wait",)]])
    groupchat.invite(cid, "critic", available=BOTH, root=tmp_path)
    t = threading.Thread(target=groupchat.post, args=(cid, "@critic what could fail?"),
                         kwargs={"root": tmp_path, "opener": op}, daemon=True)
    t.start()
    for _ in range(200):
        if floor.of(cid).speaker == "critic" and len(made) == 2:
            break
        time.sleep(0.01)
    assert conversation.request_stop(cid)
    t.join(10)
    assert not t.is_alive()
    said = _said(tmp_path, cid)
    assert said[-1] == ("system", "You stopped Critic")
    assert len(made[0].texts) == 1                       # Haskap did not reply
    _haskap(made, "Here I am.")
    v = planner.say(cid, "Haskap, go on.", root=tmp_path, opener=op)
    assert v["messages"][-1]["text"] == "Here I am." and not v.get("stop")


# ----------------------------------------------------------------- claims

def test_claims_are_in_the_other_agents_briefs_and_a_repeat_is_refused(tmp_path):
    cid, op, made = _world(
        tmp_path,
        [[claim("failure modes"), verdict("concerns", "Callers that seek break."),
          ("text", "Callers that seek break silently.")]],
        [[claim("Failure modes of the stream"), claim("the API"), verdict(),
          ("text", "export() keeps its signature.")]])
    groupchat.invite(cid, "critic", available=BOTH, root=tmp_path)
    groupchat.invite(cid, "reviewer", available=BOTH, root=tmp_path)
    _haskap(made, "Thanks, both.")
    v = groupchat.post(cid, "@critic @reviewer is streaming the export going to break anyone?",
                       root=tmp_path, opener=op)
    critic, reviewer = made[1], made[2]
    assert not critic.results[0]["isError"]
    bad, why = _error(reviewer.results[0])
    assert bad and why == ('Critic already has "failure modes". Pick something else, or add to '
                           "Critic's point instead of repeating it.")
    assert not reviewer.results[1]["isError"]
    # The Reviewer's brief showed the Critic's topic and its point before it chose.
    brief = reviewer.texts[0]
    assert "Who's on what in this chat" in brief
    assert 'Critic has "failure modes"; its last point: Callers that seek break.' in brief
    assert "You have no topic yet" in brief and "claim_topic" in brief
    # The claims are the ledger's (Workstream 1), and the chips strip says who is on what.
    rows = {a["id"]: a for a in ledger.of(cid, root=tmp_path)["chat"]}
    assert rows["critic"]["claim"]["topic"] == "failure modes"
    assert rows["reviewer"]["claim"]["topic"] == "the API"
    here = groupchat.here(v, root=tmp_path)
    assert here["on_what"] == "Who's on what: Critic → failure modes · Reviewer → the API"
    assert [(a["id"], a["topic"]) for a in here["agents"]] == [("critic", "failure modes"),
                                                                ("reviewer", "the API")]
    assert here["haskap"]["name"] == "Haskap" and here["agents"][1]["model"]
    # Haskap is given the topics through its ledger.
    assert "failure modes" in ledger.text(cid, root=tmp_path)
    # Topics that overlap, and ones that do not.
    assert floor.overlaps("failure modes", "modes of failure")
    assert floor.overlaps("the API", "API design")
    assert not floor.overlaps("failure modes", "failure handling")
    assert not floor.overlaps("failure modes", "the API")


# ----------------------------------------------------------------- joining in

def test_an_agent_joins_in_at_most_once_per_event(tmp_path):
    cid, op, made = _world(tmp_path, [[verdict("concerns", "Step 1 broke two callers."),
                                       ("text", "Step 1 changed the default.")]])
    groupchat.invite(cid, "critic", available=BOTH, root=tmp_path)
    groupchat.invite(cid, "reviewer", available=BOTH, root=tmp_path)
    _claim(tmp_path, cid, "critic", "Critic", "the API")
    _claim(tmp_path, cid, "reviewer", "Reviewer", "test coverage")
    _haskap(made, "I will keep bytes as the default in step 2.")
    event = "Claude Code finished step 1: export() now streams; its API default changed"
    v = groupchat.on_event(cid, "step:run1:s1-claude-code", event, root=tmp_path, opener=op)
    guests = [m for m in v["messages"] if m["who"] == "guest"]
    assert [(g["guest"], g["joined_in"]) for g in guests] == [("critic", True)]
    assert "Something happened in your area" in made[1].texts[0] and event in made[1].texts[0]
    # Its concerns reached Haskap, which proposes the change for the person to apply.
    assert "joined in above with concerns" in made[0].texts[-1]
    assert "propose_task for the person to apply" in made[0].texts[-1]
    # The same event again: nobody joins in (no session is opened).
    assert groupchat.on_event(cid, "step:run1:s1-claude-code", event, root=tmp_path,
                              opener=op) is None
    assert len(made) == 2
    # A run's finished steps are read from its audit records, each once.
    run = tmp_path / "run2"
    run.mkdir()
    (run / "audit.jsonl").write_text(
        '{"event": "adapter_started", "state": "s1-superpowers", "entry_id": "superpowers"}\n'
        '{"event": "adapter_finished", "state": "s1-superpowers", "entry_id": "superpowers",'
        ' "status": "completed"}\n')
    assert groupchat.finished_steps(run) == [{"node": "s1-superpowers", "entry": "superpowers",
                                              "status": "completed"}]
    assert groupchat.watch_run(cid, run, root=tmp_path, opener=op, wait=True) == [
        "step:run2:s1-superpowers"]
    assert groupchat.watch_run(cid, run, root=tmp_path, opener=op, wait=True) == []


# ----------------------------------------------------------------- leaving

def test_leaving_by_the_chip_by_you_can_go_and_by_everyone_can_go(tmp_path):
    cid, op, made = _world(tmp_path)
    for g in ("critic", "reviewer", "red-team"):
        groupchat.invite(cid, g, available=BOTH, root=tmp_path)
    turns = len(made[0].texts)
    v = groupchat.dismiss_now(cid, "critic", root=tmp_path)     # × on its chip
    assert v["messages"][-1]["text"] == "Critic left · you removed it"
    assert v["messages"][-1]["who"] == "system" and v["messages"][-1]["left"] == "removed"
    v = groupchat.post(cid, "@reviewer you can go", root=tmp_path, opener=op)
    assert [(w, t) for w, t in _said(tmp_path, cid)][-2:] == [
        ("person", "@reviewer you can go"), ("system", "Reviewer left · you said it can go")]
    assert [g["id"] for g in v["guests"]] == ["red-team"]
    groupchat.invite(cid, "critic", available=BOTH, root=tmp_path)
    v = groupchat.post(cid, "Thanks, everyone can go.", root=tmp_path, opener=op)
    assert v["guests"] == []
    assert _said(tmp_path, cid)[-2:] == [("system", "Red team left · you let everyone go"),
                                         ("system", "Critic left · you let everyone go")]
    # Letting agents go is not a message for Haskap: it took no turn.
    assert len(made[0].texts) == turns
    assert floor.leaves({"guests": [{"id": "critic", "name": "Critic"}]},
                        "@Critic, thanks, you can go now") == (["critic"], False)
    assert floor.leaves({"guests": [{"id": "critic", "name": "Critic"}]},
                        "@critic can you go through the plan?") == ([], False)


def test_at_critic_brings_it_back_with_what_it_knew(tmp_path):
    cid, op, made = _world(
        tmp_path,
        [[claim("failure modes"), verdict("concerns", "Callers that seek break."),
          ("text", "They seek.")]],
        [[verdict(), ("text", "Still the two callers.")]])
    _haskap(made, "Noted.", "Noted again.")
    groupchat.post(cid, "@critic what could break?", root=tmp_path, opener=op)
    groupchat.dismiss_now(cid, "critic", root=tmp_path)
    assert floor.on_what(_conv(tmp_path, cid)) == ""
    v = groupchat.post(cid, "@critic anything else?", root=tmp_path, opener=op)
    assert ("system", "Critic is back with what it knew") in _said(tmp_path, cid)
    assert [g["id"] for g in v["guests"]] == ["critic"]
    # Its topic is its again, and its brief has what it said before it left.
    assert floor.topic_of(_conv(tmp_path, cid), "critic") == "failure modes"
    brief = made[2].texts[0]
    assert 'Your topic: "failure modes".' in brief
    assert "What you knew from earlier in this conversation:" in brief
    assert "You said (concerns): Callers that seek break." in brief


# ----------------------------------------------------------------- idle agents

def test_an_idle_agent_raises_the_notification_and_never_a_chat_message(tmp_path):
    cid, op, made = _world(tmp_path)
    groupchat.invite(cid, "critic", available=BOTH, root=tmp_path)
    conv = _conv(tmp_path, cid)
    assert floor.idle(conv.doc) == []
    old = time.time() - floor.IDLE_SECONDS - 60
    with conv.mu:
        conv.doc["guests"][0].update(invited_at=old, active_at=old)
    conv.save()
    before = _said(tmp_path, cid)
    v = planner.get(cid, root=tmp_path)
    assert groupchat.here(v, root=tmp_path)["idle"] == [{"id": "critic", "name": "Critic"}]
    # Shown once: not again until it is active again.
    groupchat.idle_answer(cid, "critic", "shown", root=tmp_path)
    assert groupchat.here(planner.get(cid, root=tmp_path), root=tmp_path)["idle"] == []
    groupchat.idle_answer(cid, "critic", "keep", root=tmp_path)
    assert _said(tmp_path, cid) == before                       # never a chat message
    # Haskap's next turn is told nothing of it.
    _haskap(made, "Sure.")
    planner.say(cid, "What next?", root=tmp_path, opener=op)
    told = made[0].texts[-1]
    assert "in a while" not in told and "idle" not in told.lower()
    # Active again, then idle again: asked again.
    conv = _conv(tmp_path, cid)
    with conv.mu:
        floor.touch(conv.doc, "critic", at=time.time())
    conv.save()
    assert floor.idle(conv.doc) == []
    assert floor.idle(conv.doc, now=time.time() + floor.IDLE_SECONDS + 1) == [
        {"id": "critic", "name": "Critic"}]
    # Remove: it leaves with the quiet line, as × on its chip does.
    v = groupchat.idle_answer(cid, "critic", "remove", root=tmp_path)
    assert v["guests"] == [] and v["messages"][-1]["text"] == "Critic left · you removed it"
