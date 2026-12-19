# tests/crews/test_crews_translate.py
# Purpose: Checks a crew in each reader's own language: a crew's lines kept as sayings (harness.ui.words) and said in each member's language, the crew rules shown in it, a saying from another Haskap checked before it is kept, and the other people's messages translated for each reader by their own model (harness.crews.translate): whose are, batching, what is kept, the original beside the translation, and the setting that turns it off.
# Used by: pytest (scripts/run_tests.py collects it).
#
# No model is asked: the translator is a stand-in, and each language's words are a catalogue
# written here.

from __future__ import annotations

import json

import pytest

from harness.crews import crew as crew_mod
from harness.crews import rules, translate, wire
from harness.runtime import language
from harness.ui import words
from tests.crews.conftest import befriend, settled, until

JA = {"{name} joined {crew}.": "{name}さんが{crew}に参加しました。",
      "{name} changed the crew's rules: {changes}": "{name}さんがクルーのルールを変更しました: {changes}",
      "{rule} is now {choice}.": "{rule}は「{choice}」になりました。",
      "Adding people": "メンバーの追加", "Anyone": "誰でも", "Only the lead": "リードのみ"}


@pytest.fixture
def in_japanese(tmp_path, monkeypatch):
    folder = tmp_path / "server-words"
    folder.mkdir()
    (folder / "ja.json").write_text(json.dumps(JA, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(words, "SERVER", folder)
    monkeypatch.setattr(language, "current", lambda: "ja")
    words._SERVER_CACHE.clear()
    yield
    words._SERVER_CACHE.clear()


# A saying keeps its English and values; it is said in the reader's language, a value that is a
# saying (or a list of them) too; English as written otherwise.
def test_a_saying_is_said_in_the_readers_language(in_japanese):
    line = words.saying("{name} changed the crew's rules: {changes}", name="Ray",
                        changes=rules.change_lines({"add_people": "lead"},
                                                   {"add_people": "anyone"}))
    assert words.saying_text(line, english=True) == \
        "Ray changed the crew's rules: Adding people is now Anyone."
    assert words.saying_text(line) == "Rayさんがクルーのルールを変更しました: メンバーの追加は「誰でも」になりました。"
    assert words.saying_text("plain text") == "plain text"
    t = words.translator()
    assert t("Only the lead") == "リードのみ" and t("No such text") == "No such text"
    # The crew rules as Settings shows them, in the person's language.
    add = next(r for r in rules.view({}) if r["key"] == "add_people")
    assert add["name"] == "メンバーの追加" and add["choices"][0]["words"] == "リードのみ"
    # Every rule's words are marked for translators.
    keys = set(words.server_keys_tr()[0])
    for r in rules.RULES:
        assert r["name"] in keys and all(w in keys and d in keys for _c, w, d in r["choices"])


# A saying from another Haskap is checked before it is kept: one not well formed is left out
# (the line's English stays), values are words, numbers, sayings or lists of them, at most 3 deep.
def test_a_saying_from_another_haskap_is_checked():
    ok = {"t": "{a} {b} {c}", "v": {"a": "x" * 500, "b": 3, "c": [{"t": "y", "v": {}}]}}
    got = crew_mod.read_saying(ok)
    assert got["v"]["a"] == "x" * 400 and got["v"]["b"] == 3
    for bad in ({"t": 5}, {"t": "x", "v": []}, {"t": "x", "v": {"a": None}},
                {"t": "x", "v": {"bad name": "y"}}, {"t": "x" * 700},
                {"t": "1", "v": {"a": {"t": "2", "v": {"a": {"t": "3", "v": {"a": {
                    "t": "4", "v": {"a": {"t": "5", "v": {}}}}}}}}}}):
        with pytest.raises(wire.BadMessage):
            crew_mod.read_saying(bad)
    msg = crew_mod.read_message({"who": "system", "text": "Sam joined X.", "at": 1.0,
                                 "crew_notice": True, "say": {"t": 5}})
    assert "say" not in msg and msg["text"] == "Sam joined X."


# A crew's line reaches a member as its English and its saying; each member's page shows it in
# their own language.
def test_a_crew_line_is_shown_in_each_members_language(haskaps, in_japanese):
    ray, sam = haskaps("Ray"), haskaps("Sam")
    befriend(ray, sam)
    cid = ray.conversation()
    crew_id = ray.node.start_crew(cid, "Hack-26")["id"]
    ray.node.bring(crew_id, sam.id)
    until(lambda: sam.crew(crew_id))
    settled(ray, [sam], crew_id)
    mirror = sam.conv(sam.crew(crew_id)["conversation"])
    line = next(m for m in mirror["messages"] if m.get("crew_notice"))
    assert line["text"] == "Sam joined Hack-26."
    assert line["say"] == {"t": "{name} joined {crew}.", "v": {"name": "Sam", "crew": "Hack-26"}}
    view = json.loads(json.dumps(mirror))
    translate.for_reader(view, sam.conversations)
    assert next(m for m in view["messages"] if m.get("crew_notice"))["text"] == \
        "SamさんがHack-26に参加しました。"


# Only the conversation itself belongs in either list.
def test_translation_files_are_not_conversations(tmp_path, monkeypatch):
    from harness.haskap_agents import conversation
    from harness.ui import conversation_list

    monkeypatch.setattr(conversation, "store", lambda root=None: tmp_path)
    cid = "planner-0123456789abcdef"
    doc = {"id": cid, "kind": "planner", "updated": 5.0}
    (tmp_path / f"{cid}.json").write_text(json.dumps(doc), encoding="utf-8")
    translate._keep(tmp_path, cid, "ja", {translate.key("hello"): "こんにちは"})

    assert [r["id"] for r in conversation.listing("planner")] == [cid]
    assert [r["id"] for r in conversation_list._planner_found(None)] == [cid]


# Even forty newer translations leave room for the reader's own conversation.
def test_translation_files_do_not_crowd_out_the_readers_connection(tmp_path):
    import os

    path = tmp_path / "planner-0123456789abcdef.json"
    path.write_text(json.dumps({"connection": "codex/gpt-x", "updated": 5.0}), encoding="utf-8")
    os.utime(path, (1, 1))
    for i in range(40):
        translate._keep(tmp_path, f"planner-{i:016x}", "ja", {})
    assert translate._own_connection(tmp_path) == "codex/gpt-x"


# Whose messages a reader has translated: on the host, the teammates'; on a member's copy, the
# host's person's, Haskap's and its agents'; never the reader's own, a crew's line, or one still
# sending.
def test_whose_messages_are_translated():
    msgs = [{"who": "person", "text": "mine"},
            {"who": "person", "text": "sam's", "from": "s" * 64},
            {"who": "planner", "text": "haskap's"},
            {"who": "system", "text": "Sam joined.", "crew_notice": True},
            {"who": "person", "text": "sending", "from": "s" * 64, "sending": True},
            {"who": "guest", "text": "an agent's"}]
    host = {"crew": {"role": "host"}, "messages": msgs}
    assert [t for _i, t in translate.theirs(host, "r" * 64)] == ["sam's"]
    member = {"crew": {"role": "member"}, "messages": msgs}
    assert [t for _i, t in translate.theirs(member, "s" * 64)] == ["mine", "haskap's",
                                                                    "an agent's"]


# The model's answer: each translation, "" for one already in the language (null), None for one
# it left out; anything else is no answer.
def test_the_models_answer_is_read():
    got = translate.read_answer('Here: [{"id": 0, "text": "こんにちは"}, {"id": 2, "text": null}]',
                                3)
    assert got == ["こんにちは", None, ""]
    assert translate.read_answer("no list", 2) is None


# The other people's messages are translated in batches by the reader's model and kept beside
# the conversation; the page shows each translated, with its original; one already in the
# language is kept as such (not asked again); one the answer left out is asked again; nothing
# when the person turned it off.
def test_messages_are_translated_for_the_reader(tmp_path, monkeypatch):
    monkeypatch.setattr(translate, "setting", lambda: (True, "ja", "me"))
    monkeypatch.setattr(translate, "BATCH_MESSAGES", 2)
    cid = "planner-0123456789abcdef"
    doc = {"id": cid, "crew": {"id": "crew-x", "role": "member"},
           "messages": [{"who": "person", "text": f"hello {i}"} for i in range(3)]
           + [{"who": "person", "text": "すでに日本語"}]}
    (tmp_path / f"{cid}.json").write_text(json.dumps(doc), encoding="utf-8")
    asked = []

    def ask(texts):
        asked.append(list(texts))
        return [None if t == "hello 2" else "" if t == "すでに日本語" else "こんにちは " + t[-1]
                for t in texts]

    assert translate.run_once(tmp_path, cid, "me", ask=ask) == 3
    assert asked == [["hello 0", "hello 1"], ["hello 2", "すでに日本語"]]
    view = json.loads(json.dumps(doc))
    translate.for_reader(view, tmp_path)
    shown = [(m["text"], m.get("translated")) for m in view["messages"]]
    assert shown == [("hello 0", "こんにちは 0"), ("hello 1", "こんにちは 1"), ("hello 2", None),
                     ("すでに日本語", None)]
    assert view["messages"][0]["translated_to"] == "ja"
    # Only the one left out is asked again.
    asked.clear()
    translate.run_once(tmp_path, cid, "me", ask=lambda t: asked.append(list(t)) or ["x"] * len(t))
    assert asked == [["hello 2"]]
    # Turned off: nothing translated, nothing shown translated.
    monkeypatch.setattr(translate, "setting", lambda: (False, "ja", "me"))
    view = json.loads(json.dumps(doc))
    translate.for_reader(view, tmp_path)
    assert not any(m.get("translated") for m in view["messages"])
    assert translate.run_once(tmp_path, cid, "me", ask=ask) == 0


# A saved translation belongs only on messages this reader would have translated, even
# when the host, a teammate and an agent all say the same thing.
@pytest.mark.parametrize(("role", "shown"), [("host", [1]), ("member", [0, 2])])
def test_repeated_words_are_translated_only_for_the_right_speakers(
        tmp_path, monkeypatch, role, shown):
    from harness.crews import store

    me = "sam" if role == "member" else "ray"
    monkeypatch.setattr(store.Place, "me", lambda self: {"id": me})
    monkeypatch.setattr(language, "current", lambda: "ja")
    cid = "planner-0123456789abcdef"
    translate._keep(tmp_path, cid, "ja", {translate.key("hello"): "こんにちは"})
    view = {"id": cid, "crew": {"role": role}, "messages": [
        {"who": "person", "text": "hello"},
        {"who": "person", "text": "hello", "from": "sam"},
        {"who": "planner", "text": "hello"},
        {"who": "person", "text": "hello", "from": "alex", "sending": True},
    ]}
    translate.for_reader(view, tmp_path)
    assert [i for i, m in enumerate(view["messages"]) if "translated" in m] == shown


# Settings, Crews: "Translate teammates' messages" is on until the person turns it off.
def test_the_translate_setting(haskaps):
    ray = haskaps("Ray")
    assert ray.place.me()["translate"] is True
    assert ray.place.set_translate(False)["translate"] is False
    assert ray.place.set_translate(True)["translate"] is True


# The model is asked on this person's own connection (on a member's copy, that of their newest
# conversation of their own), with the translator's instructions, a small spending and request
# limit and no tools, the reader's language named; a turn that did not complete keeps nothing.
def test_the_reader_s_own_model_is_asked(tmp_path, monkeypatch):
    from harness.haskap_agents import hosting
    from tests.crews.conftest import REAL_ASK

    monkeypatch.setattr(translate, "_ask", REAL_ASK)
    monkeypatch.setattr(translate, "setting", lambda: (True, "ja", "me"))
    own = {"id": "planner-aaaaaaaaaaaaaaaa", "kind": "planner", "connection": "codex/gpt-x",
           "updated": 5.0, "messages": []}
    (tmp_path / f"{own['id']}.json").write_text(json.dumps(own), encoding="utf-8")
    cid = "planner-bbbbbbbbbbbbbbbb"
    doc = {"id": cid, "connection": "", "crew": {"id": "crew-x", "role": "member"},
           "messages": [{"who": "planner", "text": "The plan is ready."}]}
    (tmp_path / f"{cid}.json").write_text(json.dumps(doc), encoding="utf-8")
    opened, turns = [], []

    class Session:
        def turn(self, **kw):
            turns.append(kw)
            return {"status": "completed", "text": '[{"id": 0, "text": "計画ができました。"}]'}

        def close(self):
            pass

    def open_session(ref, instructions, sock, opener=None, **kw):
        opened.append((ref, instructions, kw))
        return Session()

    monkeypatch.setattr(hosting, "open_session", open_session)
    monkeypatch.setattr(hosting, "refusal", lambda ref: "")
    assert translate.run_once(tmp_path, cid, "me") == 1
    ref, instructions, kw = opened[0]
    assert ref == "codex/gpt-x" and instructions == translate.INSTRUCTIONS
    assert kw["limit"] == translate.SPEND_LIMIT and kw["agent"] == "translator"
    payload = json.loads(turns[0]["text"])
    assert payload["language"] == language.name_of("ja") and turns[0]["max_requests"] == 3
    assert translate.kept(tmp_path, cid, "ja") == {translate.key("The plan is ready."):
                                                   "計画ができました。"}
    # A turn that did not complete: nothing kept, asked again with the next message.
    doc["messages"].append({"who": "planner", "text": "Step 2 is done."})
    (tmp_path / f"{cid}.json").write_text(json.dumps(doc), encoding="utf-8")
    Session.turn = lambda self, **kw: {"status": "failed"}
    assert translate.run_once(tmp_path, cid, "me") == 0


# A refusal another Haskap sends goes with its saying; the asking Haskap rebuilds it from the
# saying (checked) and shows it in its own person's language; English stays the English.
def test_a_refusal_from_another_haskap_is_shown_in_the_askers_language(in_japanese, monkeypatch):
    from harness.crews import node as node_mod
    from harness.crews import store, transport

    more = {**JA, "you are not in that crew": "あなたはそのクルーにいません",
            "Their Haskap refused it: {words}": "相手の Haskap が断りました: {words}"}
    (words.SERVER / "ja.json").write_text(json.dumps(more, ensure_ascii=False), encoding="utf-8")
    words._SERVER_CACHE.clear()
    out = transport._refusal(store.CrewRefused("you are not in that crew"))
    assert out["error"] == "you are not in that crew"
    assert out["say"] == {"t": "you are not in that crew", "v": {}}

    class Node:
        def send(self, peer, msg, body=None, seconds=None):
            return out

    with pytest.raises(store.CrewsError) as got:
        node_mod.Node.ask(Node(), "p" * 64, {"t": "crew.say"})
    assert str(got.value) == "Their Haskap refused it: you are not in that crew"
    assert store.shown(got.value) == "相手の Haskap が断りました: あなたはそのクルーにいません"
    # A crews refusal raised here is shown in this person's language too.
    assert store.shown(store.CrewRefused("you are not in that crew")) == "あなたはそのクルーにいません"


# A host's reason for taking a step back goes as its English and its saying.
def test_a_hosts_reason_goes_as_its_saying():
    from harness.crews import runs

    msg = runs._cancel_msg("crew-x", "s1", words.saying("it waited too long for you"))
    assert msg["why"] == "it waited too long for you"
    assert msg["why_say"] == {"t": "it waited too long for you", "v": {}}
    assert runs._why(words.saying("installing {entry}", entry="Aider")) == {
        "why": "installing Aider", "why_say": {"t": "installing {entry}", "v": {"entry": "Aider"}}}
