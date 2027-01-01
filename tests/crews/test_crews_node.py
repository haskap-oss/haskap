# tests/crews/test_crews_node.py
# Purpose: Checks Crews between several Haskaps (harness.crews.node over the in-memory network):
#   adding a person end to end (link, emoji, both press "They match"); who may reach a Haskap
#   at all; starting a crew on a conversation; the host's conversation reaching every member's
#   mirror as events, in order, with a snapshot to fill a gap or a long absence (nothing newer
#   is lost when one arrives late, or never); a member's
#   message waiting in the outbox until the host takes it; a teammate's message said on the
#   host as theirs, answered by Haskap unless it is only for people; bringing in someone the
#   host never added (through an introduction); rules, the lead and pausing by the rules; and
#   leaving.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import threading

import pytest

from harness.crews import chat, hooks, store, transport, wire
from tests.crews.conftest import befriend, settled, until


def test_adding_a_person_end_to_end(haskaps):
    ray, sam = haskaps("Ray"), haskaps("Sam")
    made = ray.node.make_link()
    assert made["adding"]["state"] == "waiting"
    joined = sam.node.open_link(made["link"])
    assert joined["state"] == "opened" and joined["other"]["name"] == "Ray"
    inviter = ray.node.addings.views()[0]
    assert inviter["state"] == "opened" and inviter["other"]["name"] == "Sam"
    assert inviter["emoji"] == joined["emoji"]
    # Ray presses first: nothing is trusted yet.
    assert ray.node.match(inviter["id"])["state"] == "opened"
    assert ray.place.person(sam.id) is None and sam.place.person(ray.id) is None
    done = sam.node.match(joined["id"])
    assert done["state"] == "done"
    assert sam.place.person(ray.id)["name"] == "Ray"
    until(lambda: ray.place.person(sam.id))
    assert ray.node.addings.views()[0]["state"] == "done"


def test_theyre_different_ends_it_on_both_sides(haskaps):
    ray, sam = haskaps("Ray"), haskaps("Sam")
    made = ray.node.make_link()
    joined = sam.node.open_link(made["link"])
    sam.node.different(joined["id"])
    assert ray.node.addings.views()[0]["state"] == "failed"
    with pytest.raises(store.CrewsError):
        ray.node.match(ray.node.addings.views()[0]["id"])
    assert ray.place.people() == [] and sam.place.people() == []


def test_a_link_opened_twice_takes_only_the_first(haskaps):
    ray, sam, eve = haskaps("Ray"), haskaps("Sam"), haskaps("Eve")
    link = ray.node.make_link()["link"]
    eve.node.open_link(link)
    # Nothing of Ray's is open to Sam now: the connection is closed before the link is read.
    with pytest.raises(store.CrewsError, match="a link works once"):
        sam.node.open_link(link)
    # With another link of Ray's open, the used one is refused by name.
    ray.node.make_link()
    with pytest.raises(store.CrewsError, match="already used"):
        sam.node.open_link(link)


# The joiner's Haskap sends a commitment to its nonce first and reveals the nonce only after the
# inviter's: both then show the same emoji. An older Haskap, which sends no commitment, is
# refused in words that say why; a nonce that is not the committed one ends the adding.
def test_the_emoji_come_from_a_commitment_kept(haskaps):
    from harness.crews import invite

    ray, sam = haskaps("Ray"), haskaps("Sam")
    made = ray.node.make_link()
    joined = sam.node.open_link(made["link"])
    inviter = ray.node.addings.views()[0]
    assert inviter["emoji"] == joined["emoji"] and len(joined["emoji"]) == 6
    # An older Haskap's opening (no commitment).
    eve = haskaps("Eve")
    secret = invite.read_link(ray.node.make_link()["link"]).secret
    out = eve.node.send(ray.id, {"t": "add.open", "secret": invite._b64(secret), "name": "Eve"})
    assert out["ok"] is False and "latest Haskap" in out["error"]
    # A reveal that does not hold to the commitment sent.
    commit = invite.commitment(b"a" * invite.NONCE_BYTES)
    out = eve.node.send(ray.id, {"t": "add.open", "secret": invite._b64(secret), "name": "Eve",
                                 "commit": commit})
    assert out["ok"] is True and len(invite._unb64(out["nonce"])) == invite.NONCE_BYTES
    wrong = invite._b64(b"b" * invite.NONCE_BYTES)
    out = eve.node.send(ray.id, {"t": "add.reveal", "nonce": wrong})
    assert out["ok"] is False and "did not hold" in out["error"]
    assert not any(v["other"] and v["other"]["id"] == eve.id and v["emoji"]
                   for v in ray.node.addings.views())
    assert ray.place.person(eve.id) is None


def test_someone_not_added_cannot_reach_you(haskaps):
    ray, eve = haskaps("Ray"), haskaps("Eve")
    from harness.crews import transport

    with pytest.raises(transport.Unreachable):
        eve.node.send(ray.id, {"t": "hello", "name": "Eve"})
    # With a link of Ray's open, Eve gets as far as adding, and no further.
    ray.node.make_link()
    out = eve.node.send(ray.id, {"t": "hello", "name": "Eve"})
    assert out["ok"] is False and "only adding" in out["error"]


def _crew_of_three(haskaps):
    ray, sam, alex = haskaps("Ray"), haskaps("Sam"), haskaps("Alex")
    befriend(ray, sam)
    befriend(ray, alex)
    cid = ray.conversation()
    v = ray.node.start_crew(cid, "Hack-26")
    crew_id = v["id"]
    ray.node.bring(crew_id, sam.id)
    ray.node.bring(crew_id, alex.id)
    until(lambda: sam.crew(crew_id) and alex.crew(crew_id))
    settled(ray, [sam, alex], crew_id)
    return ray, sam, alex, cid, crew_id


def test_a_crew_and_its_conversation_reach_every_member(haskaps):
    ray, sam, alex, cid, crew_id = _crew_of_three(haskaps)
    assert ray.conv(cid)["crew"] == {"id": crew_id, "role": "host", "name": "Hack-26"}
    for h in (sam, alex):
        doc = h.crew(crew_id)
        assert doc["role"] == "member" and doc["host"] == ray.id and doc["lead"] == ray.id
        assert [m["name"] for m in doc["members"]] == ["Ray", "Sam", "Alex"]
        mirror = h.conv(doc["conversation"])
        assert mirror["crew"]["role"] == "member" and mirror["kind"] == "planner"
    # The host's person says something and Haskap answers: both reach the mirrors, in order.
    chat.edit(ray.conversations, cid, lambda c: c["messages"].extend([
        {"who": "person", "text": "Let's build Pantry Pal", "at": 1.0},
        {"who": "planner", "text": "Here's a plan.", "at": 2.0}]))
    chat.edit(ray.conversations, cid, lambda c: c.update(
        task={"title": "Pantry Pal", "version": 1}, plan=[{"n": 1, "entry": "codex"}]))

    def mirrored(h):
        m = h.conv(h.crew(crew_id)["conversation"])
        texts = [x["text"] for x in m["messages"] if not x.get("crew_notice")]
        return texts == ["Let's build Pantry Pal", "Here's a plan."] and m.get("task")
    until(lambda: mirrored(sam) and mirrored(alex))
    m = sam.conv(sam.crew(crew_id)["conversation"])
    said = next(x for x in m["messages"] if x["text"] == "Let's build Pantry Pal")
    assert said["from"] == ray.id and said["name"] == "Ray"
    assert m["plan"] == [{"n": 1, "entry": "codex"}]
    assert "connection" not in m or m["connection"] == ""


def test_a_members_message_waits_until_the_host_takes_it(haskaps):
    ray, sam, alex, cid, crew_id = _crew_of_three(haskaps)
    ray.node.stop()                          # the host is away
    row = sam.node.say(crew_id, "@Alex I'll take the API")
    mirror = sam.conv(sam.crew(crew_id)["conversation"])
    assert mirror["messages"][-1]["sending"] is True
    sam.node.deliver()
    assert sam.crew(crew_id)["outbox"][0]["mid"] == row["mid"]
    ray.node.start()
    sam.node.deliver()
    until(lambda: any(m.get("mid") == row["mid"] for m in ray.conv(cid)["messages"]))
    took = next(m for m in ray.conv(cid)["messages"] if m.get("mid") == row["mid"])
    assert took["from"] == sam.id and took["name"] == "Sam" and took["who"] == "person"
    # It comes back to Sam from the host, so it is sent no more, and reaches Alex.
    until(lambda: not sam.crew(crew_id)["outbox"])
    m = sam.conv(sam.crew(crew_id)["conversation"])
    assert [x.get("sending") for x in m["messages"] if x.get("mid") == row["mid"]] == [None]
    until(lambda: any(x.get("mid") == row["mid"]
                      for x in alex.conv(alex.crew(crew_id)["conversation"])["messages"]))
    # Sent twice (a retry after a lost answer), it is said once.
    sam.node.send(ray.id, {"t": "crew.say", "crew": crew_id, "mid": row["mid"],
                           "text": row["text"]})
    assert sum(m.get("mid") == row["mid"] for m in ray.conv(cid)["messages"]) == 1


def test_haskap_answers_a_teammate_unless_it_is_only_for_people(haskaps, monkeypatch):
    from harness.haskap_agents.planner import Planner

    ray, sam, _alex, cid, crew_id = _crew_of_three(haskaps)
    turns = []

    def fake_run(self, text, opener=None, images=None):
        turns.append((text, chat.speaker(), chat.prompt_text(text)))
        self.add("planner", "On it.")
        self.save()
        return self.view()

    monkeypatch.setattr(Planner, "run", fake_run)
    hooks.teammate_says(ray.node, ray.crew(crew_id), sam.id, "Sam", "@Alex can you review?",
                        "0" * 16)
    assert turns == []                                   # only for a person: no turn
    hooks.teammate_says(ray.node, ray.crew(crew_id), sam.id, "Sam",
                        "Can we use Postgres instead?", "1" * 16)
    assert len(turns) == 1
    text, who, prompt = turns[0]
    assert text == "Can we use Postgres instead?"
    assert who == {"id": sam.id, "name": "Sam"}
    assert prompt.startswith("[Sam, a teammate in this crew")
    assert chat.speaker() is None
    texts = [m["text"] for m in ray.conv(cid)["messages"]]
    assert texts[-3:] == ["@Alex can you review?", "Can we use Postgres instead?", "On it."]


# The host and a teammate can each address an invited agent alongside a person,
# using any of the names the group chat accepts.
def test_mentioning_a_person_and_an_invited_agent(haskaps, monkeypatch):
    from harness.crews import node
    from harness.haskap_agents import groupchat
    from harness.haskap_agents.planner import Planner
    from harness.ui import crews_routes

    ray, sam, _alex, cid, crew_id = _crew_of_three(haskaps)
    monkeypatch.setattr(node, "current", lambda: ray.node)
    guest = {"name": "Code Reviewer", "handle": "code-reviewer", "id": "reviewer-2"}
    chat.edit(ray.conversations, cid, lambda c: c.update(guests=[guest]))
    turns = []
    monkeypatch.setattr(Planner, "run", lambda self, text: turns.append(text))
    for i, name in enumerate(("Code Reviewer", "code-reviewer", "reviewer-2", "code-reviewer-2")):
        text = f"@Alex and @{name} please review"
        invited = bool(groupchat.mentioned({"guests": [guest]}, text))
        assert crews_routes.host_say(cid, text)["only_people"] == (not invited)
        hooks.teammate_says(ray.node, ray.crew(crew_id), sam.id, "Sam", text, f"{i:016x}")
        assert turns == ([text.replace("@Alex", "Alex")] if invited else [])
        turns.clear()


# Each @ has its own longest match, even when the same first word occurs twice.
def test_an_agents_full_name_can_start_with_a_teammates_name(haskaps, monkeypatch):
    from harness.crews import node
    from harness.haskap_agents.planner import Planner
    from harness.ui import crews_routes

    ray, sam, _alex, cid, crew_id = _crew_of_three(haskaps)
    monkeypatch.setattr(node, "current", lambda: ray.node)
    guest = {"name": "Alex Reviewer", "handle": "alex-reviewer", "id": "reviewer-2"}
    chat.edit(ray.conversations, cid, lambda c: c.update(guests=[guest]))
    turns = []
    monkeypatch.setattr(Planner, "run", lambda self, text: turns.append(text))
    text = "@Alex and @Alex Reviewer please review"
    assert not crews_routes.host_say(cid, text)["only_people"]
    hooks.teammate_says(ray.node, ray.crew(crew_id), sam.id, "Sam", text, "0" * 16)
    assert turns == ["Alex and @Alex Reviewer please review"]
    assert crews_routes.host_say(cid, "@Alex please review")["only_people"]
    assert crews_routes.host_say(cid, "@Alex Reviewer-2 please review")["only_people"]


# Matching a composed name must keep the original spelling and the right @ positions.
def test_the_longest_mention_preserves_the_original_text():
    people = ["Alex Rivera", "José"]
    agents = ["Alex", "José Reviewer"]
    text = "Cafe\u0301: @Alex Rivera, @Jose\u0301 and @Jose\u0301 Reviewer"
    assert chat.without_people(text, people, agents) == (
        "Cafe\u0301: Alex Rivera, Jose\u0301 and @Jose\u0301 Reviewer")
    assert chat.only_for_people("@Alex Rivera please review", people, agents)


# An agent mention alone should never invite a contact with a shorter name.
def test_an_agent_mention_does_not_bring_in_a_contact(haskaps, monkeypatch):
    from harness.crews import node
    from harness.ui import crews_routes

    ray, sam, alex = haskaps("Ray"), haskaps("Sam"), haskaps("Alex")
    befriend(ray, alex)
    befriend(sam, alex)
    cid = ray.conversation()
    guest = {"name": "Alex Reviewer", "id": "reviewer-2"}
    chat.edit(ray.conversations, cid, lambda c: c.update(guests=[guest]))
    monkeypatch.setattr(node, "current", lambda: ray.node)
    assert crews_routes.host_say(cid, "@Alex Reviewer please review") is None
    assert ray.node.crew_of_conversation(cid) is None

    befriend(ray, sam)
    crew_id = ray.node.start_crew(cid, "Review")["id"]
    ray.node.bring(crew_id, sam.id)
    until(lambda: sam.crew(crew_id))
    settled(ray, [sam], crew_id)
    monkeypatch.setattr(node, "current", lambda: sam.node)
    monkeypatch.setattr(sam.node, "say", lambda cid, text: {"mid": "0" * 16})
    brought = []
    monkeypatch.setattr(sam.node, "bring", lambda cid, pid: brought.append(pid))
    crews_routes.say_in_mirror(sam.crew(crew_id), "@Alex Reviewer please review")
    assert brought == []
    crews_routes.say_in_mirror(sam.crew(crew_id), "@Alex Reviewer and @Alex please review")
    assert brought == [alex.id]


# A person's name alone must not start a model turn if it matches an agent's id.
def test_a_person_can_share_an_agents_id():
    agents = chat.agent_names({"guests": [{"name": "Code Reviewer", "id": "alex"}]})
    assert chat.only_for_people("@Alex please review", ["Alex"], agents)
    assert not chat.only_for_people("@Alex and @Haskap please review", ["Alex"], agents)


# @all in a crew is for the agents: a message with it is never only for people, it brings in no
# one of yours (not even one named All), and a teammate's goes to Haskap, as an @mention of theirs
# of an agent does, starting no agent's turn.
def test_all_in_a_crew_is_for_the_agents(haskaps, monkeypatch):
    from harness.crews import node
    from harness.haskap_agents import groupchat
    from harness.haskap_agents.planner import Planner
    from harness.ui import crews_routes

    assert not chat.only_for_people("@Alex and @all, look", ["Alex"], [])
    people = [{"name": "All Smith"}, {"name": "All"}, {"name": "Sam"}]
    assert chat.mentioned("@all look", people) == []
    assert chat.mentioned("@all-smith look", people) == [people[0]]
    ray, sam, _alex, cid, crew_id = _crew_of_three(haskaps)
    monkeypatch.setattr(node, "current", lambda: ray.node)
    chat.edit(ray.conversations, cid, lambda c: c.update(guests=[{"name": "Critic", "id": "critic"}]))
    said = crews_routes.host_say(cid, "@all and @Alex, look")
    assert not said["only_people"] and said["brought"] == []
    turns = []
    monkeypatch.setattr(Planner, "run", lambda self, text: turns.append(text))
    monkeypatch.setattr(groupchat, "_turns", lambda *a, **k: pytest.fail("an agent was asked"))
    hooks.teammate_says(ray.node, ray.crew(crew_id), sam.id, "Sam", "@all is it safe?", "0" * 16)
    assert turns == ["@all is it safe?"]


# Makes the plan of crew conversation ``cid`` on its host ``h``: one step, ``member``'s.
def _plan_for(h, cid, member):
    step = {"n": 1, "entry": "codex", "entry_point": "change", "does": "Write the API",
            "uses": [], "credit": {}, "owner": {"id": member.id, "name": member.name}}
    chat.edit(h.conversations, cid, lambda c: c.update(
        task={"version": 1, "title": "Pantry Pal", "goal": "An app"}, plan=[step],
        state="proposed"))


def test_a_gap_or_a_long_absence_is_filled_by_a_snapshot(haskaps):
    ray, sam, _alex, cid, crew_id = _crew_of_three(haskaps)
    sam.node.stop()
    for i in range(5):
        chat.edit(ray.conversations, cid, lambda c, i=i: c["messages"].append(
            {"who": "planner", "text": f"update {i}", "at": float(i)}))
    ray.node.recent[crew_id].clear()            # the events Sam missed are no longer kept
    sam.node.start()
    ray.node.deliver()

    def has_all():
        m = sam.conv(sam.crew(crew_id)["conversation"])
        return [x["text"] for x in m["messages"] if x["text"].startswith("update")] == [
            f"update {i}" for i in range(5)]
    until(has_all)
    assert sam.crew(crew_id)["seq"] == ray.crew(crew_id)["seq"]
    # Events out of order are not applied: the mirror asks for the whole again.
    have = sam.crew(crew_id)["seq"]
    out = ray.node.send(sam.id, {"t": "crew.events", "crew": crew_id, "events": [
        {"seq": have + 5, "k": "msg", "i": 0, "msg": {"who": "planner", "text": "x",
                                                        "at": 1}}]})
    assert out["have"] == have


# Starts ``member``'s ask for the whole crew again, its answer held on the way.
# Returns: A function that lets the answer arrive (or, ``lost``, never) and waits for the end.
def _ask_held(member, crew_id):
    real, taken, go, lost = member.node.send, threading.Event(), threading.Event(), []

    def send(peer, msg, *a, **kw):
        out = real(peer, msg, *a, **kw)
        if msg.get("t") == "crew.sync":
            taken.set()
            assert go.wait(20)
            if lost:
                raise transport.Unreachable("the answer was lost")
        return out

    member.node.send = send
    ask = threading.Thread(target=member.node._sync_from_host, args=(crew_id,))
    ask.start()
    assert taken.wait(20)
    member.node.send = real

    def arrive(never=False):
        lost.extend([1] if never else [])
        go.set()
        ask.join(20)
        assert not ask.is_alive()
    return arrive


# A plan is made while a member's Haskap is still being sent the crew as it was before: the
# newer one it already has stays, with the yes the plan waits for.
def test_a_late_answer_never_undoes_what_came_after_it(haskaps):
    ray, sam, alex, cid, crew_id = _crew_of_three(haskaps)
    settled(ray, [sam, alex], crew_id)
    arrive = _ask_held(sam, crew_id)
    _plan_for(ray, cid, sam)
    until(lambda: sam.crew(crew_id)["votes"]["version"] == 1)
    have = sam.crew(crew_id)["seq"]
    arrive()
    assert sam.crew(crew_id)["votes"]["version"] == 1 and sam.crew(crew_id)["seq"] == have
    assert sam.conv(sam.crew(crew_id)["conversation"])["task"]["version"] == 1


# The answer that never arrives does not count as had: what it held is delivered.
def test_an_answer_that_is_lost_is_not_taken_as_had(haskaps):
    ray, sam, alex, cid, crew_id = _crew_of_three(haskaps)
    settled(ray, [sam, alex], crew_id)
    ray.node.deliver = lambda: None             # (the plan is made, and not delivered yet)
    _plan_for(ray, cid, sam)
    _ask_held(sam, crew_id)(never=True)
    assert sam.crew(crew_id)["votes"]["version"] == 0
    del ray.node.deliver
    ray.node.deliver()
    assert sam.crew(crew_id)["votes"]["version"] == 1


# A host whose Haskap was put back to an earlier state is still followed.
def test_a_host_that_went_back_is_followed(haskaps):
    ray, sam, alex, _cid, crew_id = _crew_of_three(haskaps)
    settled(ray, [sam, alex], crew_id)
    with sam.node.mu:
        doc = sam.crew(crew_id)
        doc["seq"] += 50
        sam.place.write_crew(doc)
    sam.node._sync_from_host(crew_id)
    assert sam.crew(crew_id)["seq"] == ray.crew(crew_id)["seq"]


def test_only_the_host_sends_a_crews_events(haskaps):
    _ray, sam, alex, _cid, crew_id = _crew_of_three(haskaps)
    befriend(sam, alex)
    out = alex.node.send(sam.id, {"t": "crew.events", "crew": crew_id, "events": [
        {"seq": 99, "k": "snapshot", "crew": {}, "messages": [], "fields": {}}]})
    assert out["ok"] is False and "host" in out["error"]


def test_bad_events_change_nothing(haskaps):
    ray, sam, _alex, _cid, crew_id = _crew_of_three(haskaps)
    before = sam.conv(sam.crew(crew_id)["conversation"])
    have = sam.crew(crew_id)["seq"]
    for ev in ({"seq": have + 1, "k": "msg", "i": 0, "msg": {"who": 5}},
               {"seq": have + 1, "k": "nope"}, "junk"):
        out = ray.node.send(sam.id, {"t": "crew.events", "crew": crew_id, "events": [ev]})
        assert out["ok"] is False
    assert sam.conv(sam.crew(crew_id)["conversation"])["messages"] == before["messages"]


def test_a_member_brings_in_someone_the_host_never_added(haskaps):
    ray, sam, _alex, _cid, crew_id = _crew_of_three(haskaps)
    priya = haskaps("Priya")
    befriend(sam, priya)                          # Sam's friend; Ray has never added Priya
    sam.node.bring(crew_id, priya.id)
    until(lambda: priya.crew(crew_id))
    doc = priya.crew(crew_id)
    assert doc["host"] == ray.id and doc["via"] == sam.id
    assert priya.place.person(ray.id) is None      # Priya trusts Ray only within this crew
    assert ray.place.person(priya.id) is None
    assert priya.node.authorize(ray.id) == "crew"
    assert ray.node.authorize(priya.id) == "crew"
    until(lambda: any("Priya joined Hack-26" in m["text"]
                      for m in priya.conv(doc["conversation"])["messages"]))
    # A crew-only peer gets nothing beyond the crew: no hello, no introductions.
    out = ray.node.send(priya.id, {"t": "crew.introduce", "crew": {"id": "crew-" + "1" * 16,
                                                                   "name": "x"},
                                   "host": {"id": ray.id, "name": "Ray"}})
    assert out["ok"] is False


def test_an_invite_from_someone_you_never_added_is_refused(haskaps):
    ray, eve = haskaps("Ray"), haskaps("Eve")
    befriend(ray, eve)
    cid = ray.conversation()
    crew_id = ray.node.start_crew(cid, "Hack")["id"]
    mallory = haskaps("Mallory")
    befriend(mallory, eve)
    # Mallory, not Eve's crew host, cannot slip Eve into a crew claiming Ray hosts it.
    out = mallory.node.send(eve.id, {"t": "crew.invite", "crew": {
        "id": crew_id, "name": "Hack", "host": ray.id, "lead": ray.id,
        "members": [{"id": ray.id, "name": "Ray"}, {"id": eve.id, "name": "Eve"}]}})
    assert out["ok"] is False and eve.crew(crew_id) is None


def test_rules_lead_and_pause_follow_the_rules(haskaps):
    ray, sam, alex, cid, crew_id = _crew_of_three(haskaps)
    with pytest.raises(store.CrewsError, match="Only the crew's lead"):
        sam.node.set_rules(crew_id, {"pause_all": "anyone"})
    with pytest.raises(store.CrewsError, match="only the lead pauses everything"):
        sam.node.pause(crew_id, "all", True)
    sam.node.pause(crew_id, "mine", True)                    # anyone pauses their own
    until(lambda: sam.id in ray.crew(crew_id)["pause"]["people"])
    ray.node.set_rules(crew_id, {"pause_all": "anyone"})
    until(lambda: sam.crew(crew_id)["rules"]["pause_all"] == "anyone")
    sam.node.pause(crew_id, "all", True)
    until(lambda: ray.crew(crew_id)["pause"]["all"] is True)
    lines = [m["text"] for m in ray.conv(cid)["messages"] if m.get("crew_notice")]
    assert "Ray changed the crew's rules: Pausing the whole crew is now Anyone." in lines
    assert "Sam paused everything." in lines
    ray.node.hand_over(crew_id, alex.id)
    until(lambda: alex.crew(crew_id)["lead"] == alex.id)
    # Alex leads now: Alex changes the rules through the host; Ray no longer can.
    alex.node.set_rules(crew_id, {"max_auto": "ask"})
    until(lambda: ray.crew(crew_id)["rules"]["max_auto"] == "ask")
    with pytest.raises(store.CrewsError):
        ray.node.set_rules(crew_id, {"max_auto": "full_auto"})
    with pytest.raises(store.CrewsError):
        alex.node.set_rules(crew_id, {"max_auto": "warp"})


def test_leaving(haskaps):
    ray, sam, alex, _cid, crew_id = _crew_of_three(haskaps)
    sam.node.leave(crew_id)
    assert sam.crew(crew_id)["state"] == "left"
    until(lambda: [m["name"] for m in ray.crew(crew_id)["members"]] == ["Ray", "Alex"])
    until(lambda: [m["name"] for m in alex.crew(crew_id)["members"]] == ["Ray", "Alex"])
    assert ray.node.authorize(sam.id) == "trusted"          # still one of Ray's people
    with pytest.raises(store.CrewsError):
        sam.node.say(crew_id, "hello?")


def test_a_crew_conversation_cannot_be_started_twice_or_on_a_mirror(haskaps):
    ray, sam, _alex, cid, crew_id = _crew_of_three(haskaps)
    with pytest.raises(store.CrewsError, match="already"):
        ray.node.start_crew(cid, "Again")
    with pytest.raises(store.CrewsError, match="someone else hosts"):
        sam.node.start_crew(sam.crew(crew_id)["conversation"], "Mine now")


def test_unknown_requests_are_refused_in_words(haskaps):
    ray, sam = haskaps("Ray"), haskaps("Sam")
    befriend(ray, sam)
    out = sam.node.send(ray.id, {"t": "run.anything"})
    assert out["ok"] is False and "not something this Haskap does" in out["error"]
    with pytest.raises(wire.BadMessage):
        wire.parse(b'{"t": "../etc"}')


# ------------------------------------------------------------------ asking before joining

def _texts(h, cid) -> list[str]:
    return [m["text"] for m in h.conv(cid)["messages"]]


def test_with_ask_first_on_an_invite_waits_for_join_and_nothing_waits_for_you(haskaps):
    ray, sam, alex = haskaps("Ray"), haskaps("Sam"), haskaps("Alex")
    befriend(ray, sam)
    befriend(ray, alex)
    sam.place.set_ask_first(True)
    cid = ray.conversation()
    crew_id = ray.node.start_crew(cid, "Hack-26")["id"]
    ray.node.bring(crew_id, sam.id)
    # Sam is asked, not in: no crew on Sam's Haskap, not a member on Ray's (no vote waits).
    assert sam.crew(crew_id) is None
    assert [m["name"] for m in ray.crew(crew_id)["members"]] == ["Ray"]
    assert [a["name"] for a in ray.node.crew_view(crew_id)["asked"]] == ["Sam"]
    assert "Sam was asked to join Hack-26: they're in once they say yes." in _texts(ray, cid)
    [invite] = sam.place.invites()
    assert (invite["crew"], invite["name"], invite["host_name"]) == (crew_id, "Hack-26", "Ray")
    # Join: the host adds Sam, and the crew reaches Sam's Haskap.
    sam.node.join_invite(crew_id)
    until(lambda: sam.crew(crew_id) and sam.crew(crew_id).get("state") == "open")
    assert [m["name"] for m in ray.crew(crew_id)["members"]] == ["Ray", "Sam"]
    until(lambda: ray.node.crew_view(crew_id)["asked"] == [] and sam.place.invites() == [])
    until(lambda: "Sam joined Hack-26." in _texts(ray, cid))
    # Alex has it off (as before): in at once.
    ray.node.bring(crew_id, alex.id)
    until(lambda: alex.crew(crew_id))
    assert alex.place.invites() == []


def test_decline_tells_the_host_and_a_late_invite_still_waits(haskaps):
    ray, sam = haskaps("Ray"), haskaps("Sam")
    befriend(ray, sam)
    sam.place.set_ask_first(True)
    cid = ray.conversation()
    crew_id = ray.node.start_crew(cid, "Hack-26")["id"]
    ray.node.bring(crew_id, sam.id)
    assert sam.node.decline_invite(crew_id) == []
    assert ray.node.crew_view(crew_id)["asked"] == []
    assert "Sam said no to joining Hack-26." in _texts(ray, cid)
    assert sam.crew(crew_id) is None
    # A host that sends the invite without asking first: it waits for Join all the same.
    from harness.crews import crew as crew_mod

    pub = crew_mod.public(ray.crew(crew_id))
    pub["members"] = [*pub["members"], {"id": sam.id, "name": "Sam"}]
    out = ray.node.send(sam.id, {"t": "crew.invite", "crew": pub, "via": ""})
    assert out["ok"] is False and sam.crew(crew_id) is None
    assert [i["crew"] for i in sam.place.invites()] == [crew_id]
    # Added already (the host could not ask first), then Decline: taken out again.
    ray.node._host_add(crew_id, {"id": sam.id, "name": "Sam"}, "")
    sam.node.decline_invite(crew_id)
    assert [m["name"] for m in ray.crew(crew_id)["members"]] == ["Ray"]
    assert sum(t == "Sam said no to joining Hack-26." for t in _texts(ray, cid)) == 2
    # Someone never asked can't say yes to a crew.
    with pytest.raises(store.CrewsError):
        haskaps("Eve").node.join_invite(crew_id)


def test_someone_a_member_brings_in_can_still_join_after_the_introduction_ran_out(haskaps):
    ray, sam, _alex, _cid, crew_id = _crew_of_three(haskaps)
    priya = haskaps("Priya")
    befriend(sam, priya)                          # Sam's friend; Ray has never added Priya
    priya.place.set_ask_first(True)
    sam.node.bring(crew_id, priya.id)
    until(lambda: priya.place.invites())
    assert priya.place.invites()[0]["via"] == sam.id
    priya.node.intros.clear()                     # (the hour's introduction is over)
    priya.node.join_invite(crew_id)
    until(lambda: priya.crew(crew_id) and priya.crew(crew_id).get("state") == "open")
    doc = priya.crew(crew_id)
    assert doc["host"] == ray.id and doc["via"] == sam.id
    until(lambda: priya.place.invites() == [])    # (it goes a moment after the crew is open)


# What looks like a secret, or is one Haskap holds, leaves no Haskap with a crew: what was said before it was a crew's, the plan, a
# message too long to send whole, a teammate's own words, a step. The record here stays as it is.
def test_no_secret_of_a_conversation_goes_to_a_teammate(haskaps, monkeypatch):
    from harness.crews import crew as crew_mod
    from harness.crews.runs import _cut

    gone = []
    send = transport.MemoryTransport.send

    def seen(self, peer, msg, *a, **kw):
        out = send(self, peer, msg, *a, **kw)
        gone.extend([json.dumps(msg), json.dumps(out)])
        return out

    monkeypatch.setattr(transport.MemoryTransport, "send", seen)
    token, held, name = "ghp_" + "aB3d" * 9, "held-by-haskap-" + "77aa", "PRIVATE" + " KEY"
    monkeypatch.setenv("OPENAI_API_KEY", held)
    key = [f"-----BEGIN {name}-----", *(f"Zx{i:02d}" + "aB3/5" * 12 for i in range(6)), f"-----END {name}-----"]
    ray, sam, alex = haskaps("Ray"), haskaps("Sam"), haskaps("Alex")
    befriend(ray, sam)
    befriend(ray, alex)
    cid = ray.conversation(f"Use {token}")
    ends_in_it = "w " * (crew_mod.MESSAGE_CHARS // 2 - 5) + token + " and more"
    chat.edit(ray.conversations, cid, lambda c: (
        c["messages"].extend([{"who": "person", "text": "\n".join(["Here it is:", *key, "thanks"]), "at": 1.0},
                              {"who": "planner", "text": f"I ran it with {held}.", "at": 2.0},
                              {"who": "planner", "text": ends_in_it, "at": 3.0}]),
        c.update(task={"title": "Keys", "goal": f"Sign in with {token}"}, plan=[{"n": 1, "entry": "codex", "task": "\n".join(key)}])))
    crew_id = ray.node.start_crew(cid, "Hack-26")["id"]
    ray.node.bring(crew_id, sam.id)
    until(lambda: sam.crew(crew_id))
    ray.node.bring(crew_id, alex.id)
    until(lambda: alex.crew(crew_id))
    settled(ray, [sam, alex], crew_id)
    chat.edit(ray.conversations, cid, lambda c: c["messages"].append({"who": "planner", "text": f"later: {token}.", "at": 4.0}))

    def texts(h):
        return [m["text"] for m in h.conv(h.crew(crew_id)["conversation"])["messages"] if not m.get("crew_notice")]
    until(lambda: all(any(t.startswith("later: ") for t in texts(h)) for h in (sam, alex)))
    row = sam.node.say(crew_id, f"@Alex mine is {token}")
    sam.node.deliver()
    until(lambda: any(m.get("mid") == row["mid"] for m in alex.conv(alex.crew(crew_id)["conversation"])["messages"]))
    said = texts(alex)
    assert said[0].startswith("Here it is:\n[redacted") and said[0].endswith("thanks")
    assert said[-1].startswith("@Alex mine is [redacted")
    wire_all = "\n".join(gone)
    assert "later: [redacted" in wire_all and not [x for x in (token, token[:10], held, "Zx0") if x in wire_all]
    here = json.dumps(ray.conv(cid))
    assert all(x in here for x in (token, held, "Zx03"))
    # (A step's task is cut for its offer after that, not before.)
    assert _cut("w " * 10 + token, 30).endswith("[redacted ")
