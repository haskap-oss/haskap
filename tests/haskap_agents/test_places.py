# tests/haskap_agents/test_places.py
# Purpose: Checks open to join (harness.haskap_agents.places): a chat has places (4 when it
#   starts, from Settings) and is open; while a place is free, the one agent outside it whose area
#   clearly fits what was said may join, late too: in Ask after Let it in on its card (Not now: not
#   again for the same matter), else by itself with the usual line, given what one @mentioned late
#   is given; when the chat is full or closed nobody joins or is offered, while the person's
#   @mention and /invite always work; Haskap's own invitations need a place; in Full auto Haskap
#   may open, close or resize the chat within Settings' most, said each time, never once the
#   person did. No model runs to choose, with 60 saved agents either. The match with the real
#   search model on this computer is checked where it is installed.
# Used by: pytest (scripts/run_tests.py collects it). No model is contacted.

from __future__ import annotations

import array
import time

import pytest

from harness.catalog import custom
from harness.haskap_agents import (
    conversation,
    floor,
    groupchat,
    places,
    planner,
    tool_search,
)
from harness.runtime import approval_settings
from tests.haskap_agents.test_group_floor import (  # noqa: F401 - quiet is a fixture
    BOTH,
    REVIEWER,
    _haskap,
    _world,
    quiet,
    verdict,
)
from tests.haskap_agents.test_haskap_agents import CLAUDE, opener


# A stand-in for the search model: a text's vector is which AXES it has a word of (unit length), a
# message by the first word, an agent's profile by the second; ``docs`` counts the profiles made.
class Embedder:
    name = "stand-in@1"
    AXES = (("fail", "critic"), ("tax", "tax"), ("attack", "red team"))

    def __init__(self):
        self.docs, self.asked = 0, 0

    def __call__(self, texts, *, query):
        if query:
            self.asked += len(texts)
        else:
            self.docs += len(texts)
        out = []
        for t in texts:
            v = [1.0 if a[not query] in (t if query else t[:40]).lower() else 0.0
                 for a in self.AXES] + [0.0, 0.0]
            if not any(v):
                v[-1 if query else -2] = 1.0        # (in no agent's area)
            n = sum(x * x for x in v) ** 0.5
            out.append(array.array("f", [x / n for x in v]))
        return out


@pytest.fixture(autouse=True)
def model(monkeypatch):
    emb = Embedder()
    monkeypatch.setattr(tool_search, "model_embedder", lambda: (emb, ""))
    # (The profiles are made at once here, not in the background.)
    monkeypatch.setattr(places, "warm", lambda cands=None: None)
    floor._SAID_VECS.clear()
    places._saved_pool.cache_clear()
    return emb


def _tax(**fields):
    return custom.create({**REVIEWER, "name": "Tax helper", "description": "US sales tax",
                          "skills": [], **fields})


def _offers(v):
    return [m["suggest"] for m in v["messages"] if m.get("suggest")]


def _said_by_system(v):
    return [m["text"] for m in v["messages"] if m["who"] == "system"]


# Checks pass: the Critic is not here, the message is in its area, a place is free: it joins with
# the usual line, reads the task, the plan and the message (not the whole chat), and answers. The
# next message in another agent's area brings that one, a saved agent, late.
def test_an_agent_whose_area_it_is_joins_by_itself(tmp_path):
    a = _tax()
    cid, op, made = _world(tmp_path, [[verdict(), ("text", "It fails when the disk is full.")]],
                           [[("text", "Texas charges it.")]])
    approval_settings.save("auto_checks")
    _haskap(made, "Not that I know.", "I am not sure.")
    v = groupchat.post(cid, "Could this fail?", root=tmp_path, opener=op)
    assert [g["id"] for g in v["guests"]] == ["critic"]
    assert _said_by_system(v)[-1] == "Critic joined the conversation"
    assert ("guest", "It fails when the disk is full.") in [
        (m["who"], m["text"]) for m in v["messages"]]
    told = made[1].texts[-1]
    assert "Could this fail?" in told and "Not that I know." not in told
    v = groupchat.post(cid, "Do I owe sales tax in Texas?", root=tmp_path, opener=op)
    assert [g["id"] for g in v["guests"]] == ["critic", a.id]
    assert v["messages"][-1]["text"].endswith("Texas charges it.")
    # Neither side matches: nobody comes for what is in no one's area.
    _haskap(made, "Blue it is.")
    v = groupchat.post(cid, "Make it blue", root=tmp_path, opener=op)
    assert len(v["guests"]) == 2 and not _offers(v)


# At most one new agent per message, the best match; when the replies a message gets are taken by
# those here already, nobody new comes.
def test_one_new_agent_per_message(tmp_path):
    _tax()
    cid, op, made = _world(tmp_path, [[verdict(), ("text", "One.")]])
    approval_settings.save("auto_checks")
    _haskap(made, "Hm.")
    v = groupchat.post(cid, "Could an attack fail, or the tax?", root=tmp_path, opener=op)
    assert len(v["guests"]) == 1
    conv = conversation.load(planner.Planner, cid, tmp_path)
    assert places.best(conv, [("make it fail", True), ("tax tax", True)])[1] in (0, 1)


# Ask: a card, and only Let it in brings the agent, on what it wanted to join for. Not now: not
# again on this plan, and after a second one, not in this chat.
def test_in_ask_mode_a_card_offers_it(tmp_path):
    cid, op, made = _world(tmp_path, [[verdict("concerns", "No."), ("text", "Backups are missing.")]])
    _haskap(made, "Hm.", "Hm again.", "And again.", "Once more.")
    v = groupchat.post(cid, "Could this fail?", root=tmp_path, opener=op)
    [card] = _offers(v)
    assert {k: x for k, x in card.items() if k != "id"} == {
        "guest": "critic", "name": "Critic", "why": "", "join": True}
    assert v["suggestions"][-1]["id"] == card["id"]
    assert _said_by_system(v)[-1] == "Critic would like to join" and v["guests"] == []
    v = groupchat.post(cid, "It may fail, no?", root=tmp_path, opener=op)
    assert len(_offers(v)) == 1, "one card of an agent waits, no second"
    v = groupchat.take_suggestion(cid, "critic", yes=False, root=tmp_path)
    assert v["suggestions"][-1]["passed"] and v["guests"] == []
    with pytest.raises(conversation.AgentError):
        groupchat.take_suggestion(cid, "critic", yes=False, root=tmp_path)
    v = groupchat.post(cid, "Will it fail?", root=tmp_path, opener=op)
    assert len(_offers(v)) == 1, "not again for the same matter"
    # The plan changed: offered again, once.
    conv = conversation.load(planner.Planner, cid, tmp_path)
    conv.doc["task"] = {**(conv.doc.get("task") or {}), "version": 9}
    conv.save()
    v = groupchat.post(cid, "Will it fail now?", root=tmp_path, opener=op)
    assert len(_offers(v)) == 2
    v = groupchat.take_suggestion(cid, "critic", root=tmp_path, opener=op)
    assert [g["id"] for g in v["guests"]] == ["critic"]
    assert [m["text"] for m in v["messages"] if m["who"] == "guest"] == ["Backups are missing."]
    assert "Will it fail now?" in made[1].texts[-1]
    # (Haskap asks before it answers its concerns, as ever in Ask.)
    assert v["messages"][-1]["asks"]["kind"] == "haskap"


# A card that still waits holds its place: with one place, a second agent is not offered beside it.
def test_a_waiting_card_holds_its_place(tmp_path):
    _tax()
    cid, op, made = _world(tmp_path)
    groupchat.set_chat(cid, seats=1, root=tmp_path)
    _haskap(made, "Hm.", "Hm.")
    groupchat.post(cid, "Could this fail?", root=tmp_path, opener=op)
    v = groupchat.post(cid, "And the sales tax?", root=tmp_path, opener=op)
    assert [c["guest"] for c in _offers(v)] == ["critic"]


def test_not_now_twice_is_never_again(tmp_path):
    cid, _op, _made = _world(tmp_path)
    conv = conversation.load(planner.Planner, cid, tmp_path)
    for version in (1, 2):
        conv.doc["task"] = {"version": version}
        assert places.best(conv, [("will it fail?", True)])[0]["id"] == "critic"
        conv.doc["suggestions"] = [{"guest": "critic"}]
        assert places.passed(conv, "critic")
        assert places.best(conv, [("will it fail?", True)]) is None
    conv.doc["task"] = {"version": 3}
    assert places.best(conv, [("will it fail?", True)]) is None


# Full or closed: nobody joins and no one is offered; the person's own @mention still brings one
# in (5 of 4); one leaving frees a place, and the agent let go is not the one that comes back.
def test_full_or_closed_nobody_joins_but_the_person_may_bring_one(tmp_path):
    a = _tax()
    cid, op, made = _world(tmp_path, [[("text", "Yes.")]], [[verdict(), ("text", "It may.")]])
    approval_settings.save("auto_checks")
    v = groupchat.set_chat(cid, seats=1, root=tmp_path)
    groupchat.invite(cid, "reviewer", available=BOTH, root=tmp_path)
    _haskap(made, "Hm.", "Hm.", "Hm.", "Hm.", "Hm.")
    v = groupchat.post(cid, "Could this fail?", root=tmp_path, opener=op)
    assert [g["id"] for g in v["guests"]] == ["reviewer"]
    v = groupchat.post(cid, "@tax-helper do I owe it?", root=tmp_path, opener=op)
    assert [g["id"] for g in v["guests"]] == ["reviewer", a.id]
    assert groupchat.here(v)["join"] == {"open": True, "places": 1, "fewest": 1, "ceiling": 50}
    groupchat.dismiss_now(cid, "reviewer", root=tmp_path)
    v = groupchat.dismiss_now(cid, a.id, root=tmp_path)
    groupchat.set_chat(cid, is_open=False, root=tmp_path)
    v = groupchat.post(cid, "Could this fail?", root=tmp_path, opener=op)
    assert v["guests"] == [] and not _offers(v)
    groupchat.set_chat(cid, is_open=True, root=tmp_path)
    v = groupchat.post(cid, "And the sales tax?", root=tmp_path, opener=op)
    assert v["guests"] == [], "the person let it go: only they bring it back"
    v = groupchat.post(cid, "Could this fail?", root=tmp_path, opener=op)
    assert [g["id"] for g in v["guests"]] == ["critic"]


# A finished step may bring an agent in, late; so may the first message of a chat. A saved agent
# that may not be @mentioned never comes; a teammate's chat is decided on their side.
def test_events_the_first_message_and_who_may_not(tmp_path):
    a = _tax()
    approval_settings.save("auto_checks")
    op, _made = opener([[("text", "Hello.")]], [[verdict(), ("text", "Here.")]],
                      [[("text", "Tax is due.")]])
    v = planner.start("Will my bakery fail?", CLAUDE, root=tmp_path, opener=op)
    v = groupchat.first_mentions(v["id"], v, root=tmp_path, opener=op)
    assert [g["id"] for g in v["guests"]] == ["critic"], _said_by_system(v)
    groupchat.on_event(v["id"], "step:r1:s1-a", "s1 wrote the sales tax page", root=tmp_path,
                       opener=op)
    v = planner.get(v["id"], root=tmp_path)
    assert [g["id"] for g in v["guests"]] == ["critic", a.id]
    conv = conversation.load(planner.Planner, v["id"], tmp_path)
    conv.doc["guests"] = []
    conv.save()
    custom.set_mention(a.id, False)
    assert places.best(conv, [("the tax", True)]) is None
    # (Nobody joins while an agent or a workflow is made: its panel shows no switch.)
    conv.doc["intent"] = "agent"
    assert places.view(conv.doc) is None
    conv.doc["intent"] = ""
    conv.doc["crew"] = {"role": "member"}
    assert not places.free(conv.doc) and places.view(conv.doc) is None
    with pytest.raises(ValueError):
        conv.save()
        groupchat.set_chat(v["id"], is_open=False, root=tmp_path)


# A match must clearly fit: more for what Haskap or a step says than for the person's own words;
# with no search model, several words of the agent's name and area.
def test_a_weak_match_does_not_join(tmp_path, monkeypatch):
    cid, _op, _made = _world(tmp_path)
    conv = conversation.load(planner.Planner, cid, tmp_path)
    near = {"critic": 0.44, "red-team": 0.40}
    monkeypatch.setattr(floor, "scores", lambda text, cands, embed="model": {
        c["id"]: near.get(c["id"], 0.0) for c in cands})
    assert places.best(conv, [("x", True)]) is None
    near["critic"] = 0.46
    assert places.best(conv, [("x", True)])[0]["id"] == "critic"
    assert places.best(conv, [("x", False)]) is None
    near["critic"] = 0.55
    assert places.best(conv, [("x", False)])[0]["id"] == "critic"
    monkeypatch.undo()
    monkeypatch.setattr(tool_search, "model_embedder", lambda: (None, "not installed"))
    for text, who in (("what are the risks?", None), ("is anything missing?", None),
                      ("which failure modes are missing?", "critic"),
                      ("the most dangerous attacks and risks", "red-team"),
                      ("what assumptions are hidden here?", "assumptions")):
        got = places.best(conv, [(text, True)])
        assert (got[0]["id"] if got else None) == who, text
    assert places.best(conv, [("Failure modes: step 2", False)]) is None


# Haskap's own invitation takes a place, in every mode; a full or closed chat refuses it, said.
def test_haskaps_invitation_needs_a_place(tmp_path):
    cid, _op, _made = _world(tmp_path)
    conv = conversation.load(planner.Planner, cid, tmp_path)
    conv.doc["places"] = 1
    approval_settings.save("full_auto")
    assert not conv.invite_guest({"guest": "critic", "why": "Check."})[1]
    text, err = conv.invite_guest({"guest": "reviewer", "why": "Check."})
    assert err and text.startswith("Every place in this chat is taken (1 of 1).")
    conv.doc.update(places=4, open_to_join=False)
    assert conv.invite_guest({"guest": "reviewer", "why": "Check."}) == (
        ("This chat is closed to other agents. Go on without the Reviewer; the person can bring it "
        "in with @."), True)


# Full auto: Haskap opens, closes and resizes the chat, one quiet line each, within Settings'
# most; not in another mode, and never once the person set either here.
def test_haskap_sets_places_in_full_auto_only_until_the_person_does(tmp_path):
    cid, _op, _made = _world(tmp_path)
    conv = conversation.load(planner.Planner, cid, tmp_path)
    [tool] = places.specs(conv)
    assert tool.handler({"places": 6})[1], "only in Full auto"
    approval_settings.save("full_auto")
    assert tool.handler({"places": 6, "open": False}) == ("Now closed, 6 places.", False)
    lines = [m for m in conv.doc["messages"] if m.get("join_change")]
    assert [m["text"] for m in lines] == ["Haskap set this chat’s places for agents to 6",
                                          "Haskap closed this chat to other agents"]
    assert tool.handler({"open": False}) == ("It is so already.", False)
    assert tool.handler({"places": 9})[1] and places.of(conv.doc) == 6, "past the most (8)"
    places.save_settings(most=9)
    assert not tool.handler({"places": 9})[1]
    places.set_by_person(conv, is_open=True)
    text, err = tool.handler({"open": False})
    assert err and "The person set" in text and places.is_open(conv.doc)


# Settings: what new chats start with; chats there already keep theirs.
def test_the_settings(tmp_path):
    assert places.settings() == {"start": 4, "most": 8, "fewest": 1, "ceiling": 50}
    cid, _op, _made = _world(tmp_path)
    places.save_settings(start=2)
    v = planner.get(cid, root=tmp_path)
    assert places.of(v) == 4 and places.settings()["most"] == 8
    assert places.of(planner.create("Next", CLAUDE, root=tmp_path).doc) == 2
    assert places.of(planner.create_for_call(CLAUDE, root=tmp_path).doc) == 2
    for bad in ({}, {"start": 0}, {"most": 51}, {"start": True}, {"start": "4"}):
        with pytest.raises(ValueError):
            places.save_settings(**bad)


# With 60 saved agents: their profiles are made once, in the background (never on the way of a
# message, which goes by keywords until then), and a message is one vector and 65 products.
def test_sixty_saved_agents_cost_nothing_on_a_message(tmp_path, monkeypatch, model):
    for i in range(60):
        custom.create({**REVIEWER, "name": f"Helper {i}", "description": f"Knows subject {i}",
                       "skills": []})
    _tax()
    cid, _op, _made = _world(tmp_path)
    conv = conversation.load(planner.Planner, cid, tmp_path)
    warmed: list = []
    monkeypatch.setattr(places, "warm", lambda cands=None: warmed.append(cands))
    assert places.best(conv, [("do I owe sales tax?", True)])[0]["name"] == "Tax helper"
    assert model.docs == 0 and len(warmed) == 1, "left to the background"
    floor.warm(warmed[0])
    assert model.docs == 66
    model.asked = 0
    t = time.perf_counter()
    for i in range(20):
        assert places.best(conv, [(f"tax {i}?", True)])[0]["name"] == "Tax helper"
    took = (time.perf_counter() - t) / 20
    assert (model.docs, model.asked) == (66, 20)
    assert took < 0.1, f"{took * 1000:.1f} ms a message"


# The measured set (MESSAGE_THRESHOLD, WORK_THRESHOLD): the built-in guests against what people and
# Haskap say, with the pinned model where it is installed.
FITS = [("What could go wrong with this plan?", True, "critic"),
        ("I'm worried this will fail in production", True, "critic"),
        ("What are we assuming about the users?", True, "assumptions"),
        ("Is this method statistically sound? Is the evidence strong enough?", True, "reviewer"),
        ("Is this new compared to existing papers?", True, "novelty"),
        ("¿Qué puede salir mal con este plan?", True, "critic"),
        ("この計画のリスクは何ですか", True, "red-team")]
FITS_NOT = [("Build me a website for my bakery", True), ("make it blue", True), ("thanks!", True),
            ("Use the second option", True), ("Can you explain step 2?", True),
            ("もっと短くして", True), ("Mach den Hintergrund grün", True),
            ("The run finished. All three checks passed and the zip is in your Library.", False),
            (("I need two things from you before I plan: which framework do you prefer, and should "
             "it work on phones?"), False),
            ("Claude Code finished step 1 (ok): Write the bakery's website", False)]


def test_the_real_model_brings_in_only_who_clearly_fits(tmp_path, monkeypatch):
    monkeypatch.undo()
    emb = floor._area_embedder("model")
    if emb is None:
        pytest.skip("the search model is not installed here; keywords decide (tested above)")
    cid, _op, _made = _world(tmp_path)
    conv = conversation.load(planner.Planner, cid, tmp_path)
    for text, mine, who in FITS:
        got = places.best(conv, [(text, mine)], embed=emb)
        assert got is not None and got[0]["id"] == who, text
    for text, mine in FITS_NOT:
        assert places.best(conv, [(text, mine)], embed=emb) is None, text
