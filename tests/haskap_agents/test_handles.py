# tests/haskap_agents/test_handles.py
# Purpose: Checks what agents are called with an @ (harness.haskap_agents.handles): a name's own @
#   name keeps letters of every language and the plain ones as they were; two agents never share
#   one; the person may give any agent but Haskap another, refused in plain words when it is not
#   one word, is @all's, Haskap's or theirs, or another agent's; the full name still works; the
#   group chat, letting go, a voice call and crews read the same names; a chat the agent is in
#   keeps working when it changes; an export, an import, a copy and Trash carry it.
# Used by: pytest (scripts/run_tests.py collects it). No model is contacted.

from __future__ import annotations

import pytest

from harness.catalog import agent_trash, custom
from harness.crews import chat
from harness.haskap_agents import floor, groupchat, handles, planner
from tests.haskap_agents.test_group_floor import (  # noqa: F401 - fixtures
    BOTH,
    REVIEWER,
    _haskap,
    _world,
    acting_on,
    quiet,
    verdict,
)


def _agent(name, **fields):
    return custom.create({**REVIEWER, "name": name, **fields})


@pytest.mark.parametrize("name,handle", [
    ("Security Reviewer", "security-reviewer"), ("My_agent 2.0", "my-agent-2-0"),
    ("Relecteur sécurité", "relecteur-sécurité"), ("コードレビュー", "コードレビュー"),
    ("सुरक्षा समीक्षक", "सुरक्षा-समीक्षक"), ("Şifre Uzmanı", "şifre-uzmanı"),
    ("مراجع الأمان", "مراجع-الأمان"), ("  --Bob!! ", "bob"), ("🙂🙂", "agent"),
    ("All", "all-agent"), ("you", "you-agent"), ("Haskap", "haskap-agent")])
def test_a_names_own_at_name(name, handle):
    assert handles.default(name) == handle


# Two saved agents whose names give the same @ name, and one named as a built-in guest: the later
# is called something else, and each is reached by its own.
def test_two_agents_never_share_an_at_name():
    a, b, c = _agent("Bob!"), _agent("Bob?"), _agent("Critic")
    assert [handles.of(x.id) for x in (a, b, c)] == ["bob", "bob-2", "critic-2"]
    doc = {"guests": []}
    assert handles.called(doc, "@bob-2 and @bob, then @critic and @critic-2") == [
        b.id, a.id, "critic", c.id]
    assert groupchat.lookup("@critic-2").id == c.id and groupchat.lookup("Critic").id == "critic"
    # A name given by the person comes first: the one whose name gives it moves aside.
    d = _agent("Reader")
    assert handles.save(d.id, "Zed") == "zed"
    e = _agent("Zed")
    assert handles.of(e.id) == "zed-2" and handles.called(doc, "@zed @Zed-2") == [d.id, e.id]


def test_changing_an_at_name_and_what_is_refused():
    a = _agent("Safety Reader")
    assert handles.save("critic", "@Crit") == "crit" and handles.is_set("critic")
    assert handles.save(a.id, "Sécurité_1") == "sécurité_1"
    assert custom.get(a.id).version == a.version, "a run's snapshot is not about its @ name"
    # The full name and, for a built-in guest, its id still name it.
    doc = {"guests": []}
    for said in ("@crit", "@CRIT", "@Critic", "@critic"):
        assert handles.called(doc, f"{said} look") == ["critic"], said
    for said in ("@sécurité_1", "@Safety Reader", "@se\u0301curite\u0301_1"):
        assert handles.called(doc, f"hey {said}, look") == [a.id], said
    for bad, why in ((" ", None), ("two words", "one word"), ("a.b", "one word"), ("--", "one word"),
                     ("all", "@all asks everyone"), ("HASKAP", "@all asks everyone"),
                     ("you", "@all asks everyone"), ("crit", "Critic is already called @crit"),
                     ("critic", "Critic is already called"), ("red-team", "Red team is already"),
                     ("assumption-auditor", "Assumption auditor is already"),
                     ("x" * 61, "at most 60")):
        if why is None:
            assert handles.save(a.id, bad) == "safety-reader", "nothing: its name's own"
            continue
        with pytest.raises(handles.HandleRefused, match=why):
            handles.save(a.id, bad)
    with pytest.raises(KeyError):
        handles.save("haskap", "boss")
    assert handles.save("critic", "critic") == "critic" and not handles.is_set("critic")


# A chat the agent is in keeps working when its @ name changes; the page is told the new one.
def test_a_chat_keeps_working_when_an_at_name_changes(tmp_path):
    a = _agent("Safety Reader")
    cid, op, made = _world(tmp_path, [[verdict(), ("text", "Fine.")]], [[("text", "Here.")]])
    groupchat.invite(cid, "critic", available=BOTH, root=tmp_path)
    groupchat.invite(cid, a.id, available=BOTH, root=tmp_path)
    handles.save("critic", "crit")
    handles.save(a.id, "守护")
    v = planner.get(cid, root=tmp_path)
    assert [x["handle"] for x in groupchat.here(v)["agents"]] == ["crit", "守护"]
    _haskap(made, "Noted.")
    v = groupchat.post(cid, "@crit what could fail?", root=tmp_path, opener=op)
    assert v["cards"][-1]["guest"] == "critic"
    v = groupchat.post(cid, "@守护 you there?", root=tmp_path, opener=op)
    assert v["messages"][-1]["guest"] == a.id
    assert floor.leaves(v, "@crit you can go") == (["critic"], False)
    assert floor.leaves(v, "@守护 可以走了") == ([a.id], False)
    assert floor.leaves(v, "@Safety Reader you can go. And X?") == ([a.id], False)
    assert floor.without_leaves(v, "@Safety Reader you can go. @crit, and X?") == "@crit, and X?"
    v = groupchat.post(cid, "@crit you can go", root=tmp_path, opener=op)
    assert [g["id"] for g in v["guests"]] == [a.id]


# A teammate's chat is on their Haskap: its agents go by their names there, whatever the same
# built-in guest is called here.
def test_a_teammates_chat_uses_its_own_at_names():
    handles.save("critic", "boss")
    theirs = {"crew": {"role": "member"}, "guests": [
        {"id": "critic", "name": "Critic", "handle": "crit"},
        {"id": "ca-0123456789", "name": "Sam's helper", "handle": "sam"}]}
    assert handles.called(theirs, "@crit @sam @boss") == ["critic", "ca-0123456789"]
    assert {"crit", "critic", "sam"} <= set(chat.agent_names(theirs))
    # What the host sends has the @ name it has now.
    from harness.crews import crew

    sent = crew.conv_fields({"guests": [{"id": "critic", "name": "Critic", "handle": "critic"}]})
    assert sent["guests"][0]["handle"] == "boss"
    # People's @ names are made the same way.
    assert chat.mentioned("@josé-núñez hi", [{"name": "José Núñez"}])


def test_a_call_hears_an_at_name_of_any_language():
    import types

    from harness.voice.call import Call

    handles.save("critic", "临界")
    me = types.SimpleNamespace(members=[types.SimpleNamespace(kind="guest", id="critic",
                                                              name="Critic")])
    assert Call.addressed(me, "@临界 看看") == ["critic"]
    assert Call.addressed(me, "Critic, look") == ["critic"]
    assert Call.addressed(me, "a critical point") == []


# An export carries an @ name the person gave; an import and a copy keep it, or get a free one
# like it when it is taken; one back from Trash too.
def test_an_at_name_travels_and_a_clash_gets_a_fresh_one():
    a = _agent("Bob The Builder")
    assert "handle" not in custom.export_agent(a.id)["agent"]
    handles.save(a.id, "bob")
    copy = custom.duplicate(a.id)
    assert handles.of(copy.id) == "bob-2"
    doc = custom.export_agent(a.id)
    assert doc["agent"]["handle"] == "bob"
    doc["agent"]["name"] = "Another"
    got = custom.import_agent(doc)
    assert handles.of(got.id) == "bob-3"
    doc["agent"].update(name="Third", handle="not one word")
    assert handles.of(custom.import_agent(doc).id) == "third"
    agent_trash.trash(a.id)
    handles.save(got.id, "bob")
    agent_trash.restore(a.id)
    assert handles.of(a.id) == "bob-3" and handles.of(got.id) == "bob"
    assert custom.get(copy.id).handle == "bob-2"
