# tests/haskap_agents/test_group_floor.py
# Purpose: Checks the group chat's floor offline (harness.haskap_agents.floor and groupchat):
#   agents brought in with @ stay; one speaker at a time in Haskap's order (the person, then the
#   agents they named, then agents joining in on their area); at most two agent replies per
#   message of the person's unless they ask for more; the person's message stops an agent reply
#   being written ("Critic stopped to let you speak") and the agents answer the new message
#   instead; each agent's area (what it is, never a claimed topic) is in every other agent's
#   brief; an agent joins in at most once per event; leaving by × on the chip, by "@critic you
#   can go" and by "everyone can go", each a quiet line; @critic brings it back with what it
#   knew. Asking for more replies, letting agents go and an area's
#   words are read in the person's language too.
# Used by: pytest (scripts/run_tests.py collects it). Stand-ins only: Haskap's and the agents'
#   sessions are tests.haskap_agents' fake host sessions (their tools called over the real MCP
#   socket); no model is contacted.

from __future__ import annotations

import array
import threading
import time
import types

import pytest

from harness.haskap_agents import floor, groupchat, ledger, planner
from tests.haskap_agents.test_haskap_agents import CHATGPT, CLAUDE, TASK, opener

BOTH = [CLAUDE, CHATGPT]


# These tests are of agents acting on their own (their Acts on its own pill on); asking the person
# first is tests/haskap_agents/test_acting.py's.
@pytest.fixture(autouse=True)
def acting_on(monkeypatch):
    from harness.haskap_agents import acting

    monkeypatch.setattr(acting, "on", lambda aid: True)


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    # A guest's catalog skill, without its catalog source fetched here; the plan's entries count
    # as installed (nothing is installed in a test).
    monkeypatch.setattr(groupchat, "skill_text", lambda g: f"# {g.skill}\nThe skill.")
    monkeypatch.setattr(planner, "install_problems", lambda doc, steps: [])
    monkeypatch.setattr(floor, "STOP_WAIT", 5.0)
    floor.reset()
    floor._AREA_VECS.clear()
    # An area a test gives an agent (_give_area), else its own (groupchat.area_of).
    real = groupchat.area_of
    _AREAS.clear()
    monkeypatch.setattr(groupchat, "area_of", lambda g: _AREAS.get(g.id) or real(g))
    yield
    floor.reset()
    floor._AREA_VECS.clear()


# The areas tests give agents, by id, in place of their own (_give_area).
_AREAS: dict[str, str] = {}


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


# Gives agent ``gid`` area ``area`` for this test, in place of its own.
def _give_area(gid, area):
    _AREAS[gid] = area


# ----------------------------------------------------------------- the order

def test_the_floor_order_is_the_person_then_the_named_then_joining_agents(tmp_path):
    assert floor.order(["reviewer"], ["critic", "reviewer", "red-team"]) == ["reviewer", "critic"]
    assert floor.order(["a", "b", "c"], ["d"], more=True) == ["a", "b", "c", "d"]
    # In a conversation: the Reviewer is named; the Critic's topic is in the message, so it
    # joins in after it; then Haskap replies to them.
    cid, op, made = _world(tmp_path, [[verdict(), ("text", "Signature is fine.")]],
                           [[verdict("concerns", "Two callers seek."), ("text", "Callers seek.")]])
    groupchat.invite(cid, "critic", available=BOTH, root=tmp_path)
    groupchat.invite(cid, "reviewer", available=BOTH, root=tmp_path)
    _give_area("critic", "failure modes")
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
    # Both stay.
    assert [g["id"] for g in v["guests"]] == ["critic", "reviewer"]
    assert floor.of(cid).view() == {"speaker": "", "speakers": [], "queue": [], "hands": [],
                                    "busy": False}


def test_at_most_two_agent_replies_unless_the_person_asks_for_more(tmp_path):
    a = [[verdict(), ("text", "On failure modes.")]]
    b = [[verdict(), ("text", "On the API.")]]
    c = [[verdict(), ("text", "On security.")]]
    cid, op, made = _world(tmp_path, a, b, list(a), list(b), list(c))
    for g, t in (("critic", "failure modes"), ("reviewer", "the API"),
                 ("red-team", "security risks")):
        groupchat.invite(cid, g, available=BOTH, root=tmp_path)
        _give_area(g, t)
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
    cid, op, made = _world(tmp_path, [[("wait",)]],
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


# ----------------------------------------------------------------- areas

# Each agent's area is what it is (a built-in guest's own few words), never a topic it claims:
# every other agent's brief has it with its last point, and an agent's own brief its own; there is
# no claim tool, no claim in the ledger, and the chips strip carries no topic.
def test_areas_are_in_the_other_agents_briefs_and_nothing_is_claimed(tmp_path):
    cid, op, made = _world(
        tmp_path,
        [[verdict("concerns", "Callers that seek break."),
          ("text", "Callers that seek break silently.")]],
        [[verdict(), ("text", "export() keeps its signature.")]])
    groupchat.invite(cid, "critic", available=BOTH, root=tmp_path)
    groupchat.invite(cid, "reviewer", available=BOTH, root=tmp_path)
    _haskap(made, "Thanks, both.")
    v = groupchat.post(cid, "@critic @reviewer is streaming the export going to break anyone?",
                       root=tmp_path, opener=op)
    reviewer = made[2]
    brief = reviewer.texts[0]
    assert "Who else is here, each with its area:" in brief
    assert ("- Critic (failure modes and what is missing); its last point: Callers that seek "
            "break.") in brief
    assert "Your area: claims, evidence and method." in brief
    rows = {a["id"]: a for a in ledger.of(cid, root=tmp_path)["chat"]}
    assert "claim" not in rows["critic"] and "claim" not in rows["reviewer"]
    here = groupchat.here(v, root=tmp_path)
    assert all("topic" not in a for a in here["agents"])
    assert here["haskap"]["name"] == "Haskap" and here["agents"][1]["model"]
    # A saved agent's area is the start of its own description, a few words.
    from harness.haskap_agents.groupchat import Guest, area_of

    g = Guest("x", "X", "Reviews changes for security problems. Then it writes a report.",
              entry="", skill="", kind="agent")
    assert area_of(g) == "Reviews changes for security problems"


# ----------------------------------------------------------------- joining in

def test_an_agent_joins_in_at_most_once_per_event(tmp_path):
    cid, op, made = _world(tmp_path, [[verdict("concerns", "Step 1 broke two callers."),
                                       ("text", "Step 1 changed the default.")]])
    groupchat.invite(cid, "critic", available=BOTH, root=tmp_path)
    groupchat.invite(cid, "reviewer", available=BOTH, root=tmp_path)
    _give_area("critic", "the API")
    _give_area("reviewer", "test coverage")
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
        ' "status": "completed"}\n', encoding="utf-8")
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


# The person asks for more replies or lets agents go in their own language too; words that only
# look alike do not ("Gehen wir die Liste durch"), and an area leaves out another language's
# small words ("der" says nothing about "Fehlermodi der API").
def test_more_replies_leaving_and_topics_in_the_persons_language():
    here = {"guests": [{"id": "critic", "name": "Critic"}, {"id": "tester", "name": "Tester"}]}
    assert floor.leaves(here, "@Critic danke, du kannst gehen. Und jetzt?") == (["critic"], False)
    assert floor.without_leaves("@Critic danke, du kannst gehen. Und jetzt?") == "Und jetzt?"
    assert floor.leaves(here, "@critic 谢谢，可以走了") == (["critic"], False)
    assert floor.leaves(here, "@tester もう大丈夫です") == (["tester"], False)
    assert floor.leaves(here, "大家可以走了") == (["critic", "tester"], True)
    assert floor.leaves(here, "Ihr könnt alle gehen") == (["critic", "tester"], True)
    assert floor.leaves(here, "Gehen wir die Liste durch") == ([], False)
    assert floor.leaves(here, "@critic 这个计划可以吗？") == ([], False)
    assert floor.asks_for_more("Was meint ihr alle dazu?") and floor.asks_for_more("大家怎么看？")
    assert not floor.asks_for_more("Was meint der Kritiker?")
    assert not floor.asks_for_more("你觉得这个计划怎么样？")
    assert floor.about("Fehlermodi der API", "Die Fehler im Stream")
    assert not floor.about("Fehlermodi der API", "Was ist mit der Leistung?")
    assert floor.about("失败模式", "失败模式与流") and not floor.about("失败模式", "接口设计")
    assert floor._stems("the failures") == floor._stems("failure")


def test_at_critic_brings_it_back_with_what_it_knew(tmp_path):
    cid, op, made = _world(
        tmp_path,
        [[verdict("concerns", "Callers that seek break."),
          ("text", "They seek.")]],
        [[verdict(), ("text", "Still the two callers.")]])
    _haskap(made, "Noted.", "Noted again.")
    groupchat.post(cid, "@critic what could break?", root=tmp_path, opener=op)
    groupchat.dismiss_now(cid, "critic", root=tmp_path)
    assert floor.areas(_conv(tmp_path, cid)) == []
    v = groupchat.post(cid, "@critic anything else?", root=tmp_path, opener=op)
    assert ("system", "Critic is back with what it knew") in _said(tmp_path, cid)
    assert [g["id"] for g in v["guests"]] == ["critic"]
    # Its brief has its area and what it said before it left.
    brief = made[2].texts[0]
    assert "Your area: failure modes and what is missing." in brief
    assert "What you said earlier in this conversation:" in brief
    assert "- (concerns) Callers that seek break." in brief


# ----------------------------------------------------------------- the person's saved agents

# A saved agent of the person's (harness.catalog.custom), with its own instructions, a tool and
# lowered limits.
REVIEWER = {"name": "Login Auditor", "description": "Reviews changes for security problems.",
            "purpose": "Reviews code changes for security problems before they merge.",
            "instructions": "Look for timing leaks first.", "capabilities": ["read_files"],
            "limits": {"requests_per_call": 7, "timeout_minutes": 5}}


def _saved_agent(**fields):
    from harness.catalog import custom

    return custom.create({**REVIEWER, **fields})


# @Login Auditor (its name, as typed) brings a saved agent with @mention on into the chat as a
# guest: its chip with its model, its own instructions and skills in its session, the guests'
# tools without the verdict card, held to its own requests and minutes; it answers (no verdict,
# and Haskap does not reply), × sends it away, and @login-auditor (its handle, as the
# composer's @ list types it) brings it back with what it knew.
def test_a_saved_agent_is_mentioned_speaks_with_its_own_instructions_and_leaves(tmp_path):
    a = _saved_agent()
    cid, op, made = _world(
        tmp_path,
        [[("names",),
          ("text", "One finding: the token compare leaks timing.")]],
        [[("text", "Still only the token compare.")]])
    turns = len(made[0].texts)
    v = groupchat.post(cid, "@Login Auditor look over the fix", root=tmp_path, opener=op)
    [row] = v["guests"]
    assert (row["id"], row["name"], row["kind"], row["handle"]) == (
        a.id, "Login Auditor", "agent", "login-auditor")
    s = made[1]
    told = s.kw["instructions"]
    assert told.startswith("# Login Auditor, in a Haskap conversation")
    assert "Look for timing leaks first." in told
    assert groupchat.AGENT_WORDS.format(name=a.name) in told
    assert "give_verdict" not in s.listed and "list_entries" in s.listed
    assert "claim_topic" not in s.listed
    assert (s.calls[0]["max_requests"], s.calls[0]["timeout"]) == (7, 300.0)
    assert "The person asks you:\n@Login Auditor look over the fix" in s.texts[0]
    said = _said(tmp_path, cid)
    assert ("system", "Login Auditor joined the conversation") in said
    assert said[-2] == ("guest", "One finding: the token compare leaks timing.")
    assert v["cards"][-1]["verdict"] == "answered" and v["cards"][-1]["kind"] == "agent"
    # Its answer is the answer: Haskap took no turn on it.
    assert len(made[0].texts) == turns
    here = groupchat.here(planner.get(cid, root=tmp_path), root=tmp_path)
    assert [(x["id"], x["kind"]) for x in here["agents"]] == [(a.id, "agent")]
    assert floor.topic_of(_conv(tmp_path, cid), a.id) == "Reviews changes for security problems"
    # × on its chip.
    v = groupchat.dismiss_now(cid, a.id, root=tmp_path)
    assert v["guests"] == []
    assert v["messages"][-1]["text"] == "Login Auditor left · you removed it"
    # Back by its handle, with what it said.
    v = groupchat.post(cid, "@login-auditor anything else?", root=tmp_path, opener=op)
    assert [g["id"] for g in v["guests"]] == [a.id]
    assert ("system", "Login Auditor is back with what it knew") in _said(tmp_path, cid)
    assert "- (answered) One finding: the token compare leaks timing." in made[2].texts[0]
    # "@login-auditor you can go" lets it go, as it does a built-in guest.
    v = groupchat.post(cid, "@login-auditor you can go", root=tmp_path, opener=op)
    assert v["guests"] == []


# A saved agent with "Available to @mention in chats" off cannot be brought in, and the person is
# told so plainly; it is left out of the composer's @ list until it is turned on again. One that
# is on joins before there is a plan too (it answers what it was asked). A conversation has no
# limit on guests: past groupchat.CROWD, it says once that more make replies slower and dearer.
def test_a_saved_agent_with_mention_off_is_refused_and_a_crowd_is_noted_once(tmp_path, monkeypatch):
    from harness.catalog import custom
    from harness.haskap_agents.conversation import AgentError
    from harness.ui import agents_page

    a = _saved_agent()
    assert a.mention is True
    custom.set_mention(a.id, False)
    assert custom.get(a.id).mention is False and custom.get(a.id).version == a.version
    cid, op, _made = _world(tmp_path, [[("text", "Here.")]])
    why = groupchat.unmentionable_in("@Login Auditor hello")
    assert why.startswith("Login Auditor is not available to @mention in chats.")
    assert groupchat.unmentionable_in("/invite login-auditor") == why
    assert groupchat.unmentionable_in("@critic hello") == ""
    with pytest.raises(AgentError, match="not available to @mention"):
        groupchat.post(cid, "@login-auditor hello", root=tmp_path, opener=op)
    assert planner.get(cid, root=tmp_path)["guests"] == []
    assert a.id not in [x["id"] for x in agents_page.joiners(saved=True)["agents"]]
    custom.set_mention(a.id, True)
    listed = {x["id"]: x for x in agents_page.joiners(saved=True)["agents"]}
    assert listed[a.id]["handle"] == "login-auditor" and listed[a.id]["kind"] == "agent"
    assert a.id not in [x["id"] for x in agents_page.joiners()["agents"]], "runs keep the guests"
    # Before a plan: it answers too.
    op2, _made2 = opener([[("text", "Hello.")]], [[("text", "Ask me about security.")]])
    early = planner.start("Hello", CLAUDE, root=tmp_path, opener=op2)
    v = groupchat.post(early["id"], "@Login Auditor what do you do?", root=tmp_path,
                       opener=op2)
    assert [g["id"] for g in v["guests"]] == [a.id]
    # No limit on guests: past CROWD, one quiet note, said once.
    monkeypatch.setattr(groupchat, "CROWD", 1)
    for name in ("critic", "reviewer", "red-team"):
        groupchat.invite(cid, name, available=BOTH, root=tmp_path)
    v = planner.get(cid, root=tmp_path)
    assert len(v["guests"]) == 3
    crowd = [m for m in v["messages"] if m.get("crowd")]
    assert [m["crowd"] for m in crowd] == [2]
    assert crowd[0]["text"].startswith("2 agents are in this chat.")


# "@reviewer-2" names the guest "reviewer-2" only, not "reviewer" as well, and "@Reviewer 2" the
# longer name; a name before "," or "." still counts, and an address is not a mention.
def test_a_mention_names_the_longest_guest_it_spells():
    doc = {"guests": [{"id": "a1", "name": "Checker", "handle": "checker"},
                      {"id": "a2", "name": "Checker 2", "handle": "checker-2"}]}

    def ids(text):
        return [x["id"] for x in groupchat.mentioned(doc, text)]

    assert ids("@checker-2 look") == ["a2"]
    assert ids("@Checker 2 look") == ["a2"]
    assert ids("@checker, look") == ["a1"]
    assert ids("@checker and @checker-2") == ["a1", "a2"]
    assert ids("write to me@checker.com") == []
    assert ids("@checker-x look") == []


# ----------------------------------------------------------------- semantic candidacy
#
# floor.area adds a local semantic pass on top of the fast lexical one: a present guest is also a
# candidate to take the floor when the utterance is close enough to its profile (its name and its
# area) by the tool-search embedder. It is additive (never drops a lexical match),
# deterministic, and falls back to the lexical pass alone when the embedder is absent. Turn-taking
# (order/REPLY_CAP) is untouched: this only widens who is a candidate.


# A stand-in embedder: unit vectors keyed by the words in the text, so a test sets who matches
# whom without the model. ``query`` texts and document texts are embedded the same here (the real
# model prepends its query instruction; the stand-in only needs the vectors to be controllable).
class _FakeEmbedder:
    def __init__(self, vectors: dict, name: str = "fake@1"):
        self.vectors = vectors
        self.name = name
        self.doc_calls = 0          # how many document (profile) texts were embedded

    def _vec(self, text: str) -> array.array:
        # The most specific (longest) needle present wins, so an utterance that contains a short
        # topic word can still be steered onto its own axis.
        hit = max((n for n in self.vectors if n in text), key=len, default=None)
        if hit is not None:
            return array.array("f", self.vectors[hit])
        return array.array("f", [0.0, 0.0, 1.0])      # orthogonal to every test unit axis

    def __call__(self, texts, *, query: bool):
        if not query:
            self.doc_calls += len(texts)
        return [self._vec(t) for t in texts]


def _fake_conv(claims):
    # A conversation stand-in for floor.area: areas come from the list, joined() reads doc.
    conv = types.SimpleNamespace(doc={"floor": {"joined": {}}}, id="c", root=None)
    return conv, claims


def test_semantic_candidacy_is_additive_deterministic_and_cached(tmp_path, monkeypatch):
    claims = [{"id": "critic", "name": "Critic", "topic": "failure modes"},
              {"id": "reviewer", "name": "Reviewer", "topic": "authentication"}]
    conv, cs = _fake_conv(claims)
    monkeypatch.setattr(floor, "areas", lambda c: cs)
    # Profiles: critic -> x axis, reviewer(authentication) -> y axis. The utterance "login is
    # broken" (a paraphrase the keyword pass misses) is embedded onto the y axis, so it lands in
    # the Reviewer's area semantically though "login"/"broken" share no stem with "authentication".
    emb = _FakeEmbedder({"failure modes": [1.0, 0.0, 0.0], "authentication": [0.0, 1.0, 0.0],
                         "login is broken": [0.0, 1.0, 0.0]}, name="emb")
    assert floor.about("authentication", "login is broken") is False     # the old pass misses it
    assert floor.area(conv, "login is broken", "k1", embed=emb) == ["reviewer"]
    # Additive: a lexical match is always kept, and a semantic match is added to it.
    emb2 = _FakeEmbedder({"failure modes": [1.0, 0.0, 0.0], "authentication": [0.0, 1.0, 0.0],
                          "the failure modes and login is broken": [0.0, 1.0, 0.0]}, name="emb2")
    assert floor.area(conv, "the failure modes and login is broken", "k2", embed=emb2) == [
        "critic", "reviewer"]                                            # order they joined
    # Deterministic: the same inputs give the same decision.
    assert floor.area(conv, "login is broken", "k3", embed=emb) == ["reviewer"]
    # Below the threshold is not a candidate (cosine 0.3 < AREA_THRESHOLD of 0.32).
    near = _FakeEmbedder({"failure modes": [1.0, 0.0, 0.0], "authentication": [1.0, 0.0, 0.0],
                          "mild": [0.3, (1 - 0.3 ** 2) ** 0.5, 0.0]}, name="near")
    assert floor.area(conv, "mild overlap only", "k4", embed=near) == []
    # Cached: the two profiles are embedded once, not again on the next utterance; a changed topic
    # re-embeds only that profile.
    floor._AREA_VECS.clear()
    count = _FakeEmbedder({"failure modes": [1.0, 0.0, 0.0], "authentication": [0.0, 1.0, 0.0],
                           "q": [0.0, 1.0, 0.0]}, name="count")
    floor.area(conv, "q one", "k5", embed=count)
    floor.area(conv, "q two", "k6", embed=count)
    assert count.doc_calls == 2                                          # both profiles, once each
    cs[1] = {"id": "reviewer", "name": "Reviewer", "topic": "user sign-in"}
    floor.area(conv, "q three", "k7", embed=count)
    assert count.doc_calls == 3                                          # only the changed profile


def test_semantic_falls_back_to_lexical_when_the_embedder_is_absent(tmp_path, monkeypatch):
    claims = [{"id": "critic", "name": "Critic", "topic": "failure modes"},
              {"id": "reviewer", "name": "Reviewer", "topic": "authentication"}]
    conv, cs = _fake_conv(claims)
    monkeypatch.setattr(floor, "areas", lambda c: cs)
    # embed=None forces the lexical-only fallback: the paraphrase is missed, the lexical hit kept.
    assert floor.area(conv, "login is broken", "k1", embed=None) == []
    assert floor.area(conv, "what are the failure modes", "k2", embed=None) == ["critic"]
    # The default embed="model" with no model installed must behave exactly like the fallback
    # (nothing breaks on a minimal install). We simulate the absent model the way the code sees it:
    # model_embedder() returns (None, why).
    from harness.haskap_agents import tool_search as ts
    monkeypatch.setattr(ts, "model_embedder", lambda: (None, "not installed"))
    assert floor.area(conv, "login is broken", "k3") == []
    assert floor.area(conv, "what are the failure modes", "k4") == ["critic"]
    # An embedder that raises (installed but cannot run here) also falls back, never propagates.
    def boom(texts, *, query):
        raise RuntimeError("the search model could not run here")
    boom.name = "boom@1"
    assert floor.area(conv, "login is broken", "k5", embed=boom) == []


# The labelled calibration set: an utterance, the guest topic it should (or should not) route to,
# and the cosine measured with the pinned model (Qwen3-Embedding-0.6B at revision 97b0c614, the
# profile "Guest: <topic>.") that fixed AREA_THRESHOLD = 0.32. The should-match pairs are
# paraphrases/synonyms the old keyword pass misses; the should-not pairs are unrelated or near-miss
# topics, including the floor-order scenario's "test coverage" guest against the API-default-change
# event (which must stay out).
_SHOULD_MATCH = [
    ("login is broken", "authentication"),              # ~0.44
    ("users can't log in", "user authentication"),      # ~0.53
    ("what could go wrong here", "failure modes"),       # ~0.53
    ("the service is really slow", "performance"),       # ~0.34
]
_SHOULD_NOT_MATCH = [
    ("login is broken", "test coverage"),                               # ~0.26
    ("login is broken", "documentation"),                               # ~0.26
    ("the service is really slow", "authentication"),                   # ~0.27
    ("export() now streams; its API default changed", "test coverage"),  # ~0.23
    ("tell me a joke about cats", "failure modes"),                      # ~0.24
]


def test_semantic_threshold_separates_the_labelled_set_with_the_real_model():
    # Calibration check: runs only when the pinned tool-search model is reachable (a minimal
    # install, and the isolated test harness which repoints HASKAP_HOME, skip it and rely on the
    # lexical fallback, covered above). Every should-match pair is at or above AREA_THRESHOLD and
    # every should-not-match pair below it, so floor.area routes the paraphrases the keyword pass
    # missed without pulling in unrelated topics. The exact vectors are deterministic for the pinned
    # model, so these assertions are stable.
    emb = floor._area_embedder("model")
    if emb is None:
        pytest.skip("the tool-search model is not installed; the lexical fallback is used")
    from harness.haskap_agents.tool_search import _dot

    def cos(utterance, topic):
        qv = emb([utterance], query=True)[0]
        pv = emb([floor._profile("Guest", topic)], query=False)[0]
        return _dot(qv, pv)

    for utt, topic in _SHOULD_MATCH:
        assert cos(utt, topic) >= floor.AREA_THRESHOLD, (utt, topic, cos(utt, topic))
    for utt, topic in _SHOULD_NOT_MATCH:
        assert cos(utt, topic) < floor.AREA_THRESHOLD, (utt, topic, cos(utt, topic))


# A guest that gives its verdict and writes nothing after it (a runtime keeps only what comes after
# the last tool call) still says something: its card's words, as its message, so the person and
# the other agents read them.
def test_a_verdict_with_no_words_after_it_is_said_as_its_message(tmp_path):
    cid, op, made = _world(tmp_path, [[("call", "give_verdict", {
        "verdict": "concerns", "summary": "No approval step.", "points": ["Ask first."]}),
        ("text", "")]])
    groupchat.invite(cid, "critic", available=BOTH, root=tmp_path)
    _haskap(made, "Noted.")
    groupchat.post(cid, "@critic anything missing?", root=tmp_path, opener=op)
    assert ("guest", "No approval step.\n- Ask first.") in _said(tmp_path, cid)
