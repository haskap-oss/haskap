# tests/haskap_agents/test_new_chat.py
# Purpose: Checks a chat of its own for another goal (harness.haskap_agents.new_chat): Haskap only
#   suggests it, in Full auto too; started, the new chat is on the same model, effort and project and
#   its first turn has the brief, the decisions and files named and every standing request, and
#   the old chat is told once that the work is done there; kept, the goal stays here and is not
#   suggested again; a suggestion naming what is not here is refused, and one that cannot start
#   stays open.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.haskap_agents import conversation, hosting, ledger, new_chat, planner
from tests.haskap_agents.test_haskap_agents import (  # noqa: F401 - the fixture
    CLAUDE,
    _error,
    full_auto,
    opener,
)

ASK = {"title": "A recipe app", "why": "It shares nothing with the export.",
       "request": "Build me a recipe app", "brief": "The person likes plain pages.",
       "decisions": ["d1"], "files": ["taste.md"]}


# A conversation in which Haskap calls the tool with each of ``asks``. Returns: (it, its session).
def _chat(tmp_path, *asks):
    op, made = opener([[("text", "Hello.")]])
    cid = planner.start("Stream the export", CLAUDE, root=tmp_path, opener=op)["id"]
    conv = conversation.load(planner.Planner, cid, tmp_path)
    folder = conv.files_place() / "att-1"
    folder.mkdir(parents=True)
    (folder / "taste.md").write_text("plain", encoding="utf-8")
    conv.doc.update(project={"path": str(tmp_path), "name": "widgets"}, effort="high", files=[
        {"id": "att-1", "name": "taste.md", "kind": "text", "path": "@attachments/att-1/taste.md"}])
    ledger.update_many(cid, [
        {"kind": "decision", "text": "Use plain pages", "by": "person"},
        {"kind": "decision", "text": "Stream in chunks", "by": "person"},
        {"kind": "standing", "text": "Never use paid models", "by": "person"}], root=tmp_path)
    made[0].turns.append([*(("call", "suggest_new_chat", a) for a in asks), ("text", "Suggested.")])
    planner.say(cid, "Also build me a recipe app", root=tmp_path, opener=op)
    return conv, made[0]


def test_haskap_only_suggests_it_even_in_full_auto(tmp_path, full_auto):  # noqa: F811
    conv, session = _chat(tmp_path, ASK, ASK)
    assert "only they choose" in session.results[0]["content"][0]["text"]
    assert _error(session.results[1]) == (True, "That one is suggested already: the person decides.")
    [row] = conv.doc["new_chats"]
    assert row["state"] == "open" and len(planner.listing(root=tmp_path)) == 1
    [line] = [m for m in conv.doc["messages"] if m.get("new_chat")]
    assert line["who"] == "system" and line["new_chat"] == row["id"]
    assert "One chat, one goal" in session.kw["instructions"]


def test_the_new_chat_starts_with_what_it_needs(tmp_path):
    conv, _session = _chat(tmp_path, ASK)
    new = new_chat.start(conv.id, "n1", root=tmp_path)
    assert (new.doc["connection"], new.doc["effort"], new.doc["project"]["name"]) == (
        CLAUDE, "high", "widgets")
    assert new.doc["from_chat"]["id"] == conv.id
    assert (new.files_place() / "att-1" / "taste.md").read_text(encoding="utf-8") == "plain"
    op, made = opener([[("text", "A recipe app, then.")]])
    planner.first_turn(new, op)
    [told] = made[0].texts
    for said in ("Build me a recipe app", "The person likes plain pages.", "Use plain pages",
                 "Never use paid models", "@attachments/att-1/taste.md", conv.id):
        assert said in told, said
    assert "Stream in chunks" not in told
    # The old chat links to it, and Haskap is told there once.
    assert conv.doc["new_chats"][0]["state"] == "started"
    assert conv.doc["new_chats"][0]["chat"] == new.id
    told = new_chat.note(conv)
    assert "A recipe app" in told and new.id in told and new_chat.note(conv) == ""
    with pytest.raises(conversation.AgentError):
        new_chat.start(conv.id, "n1", root=tmp_path)
    assert new_chat.note(new) == "" and new_chat.carried(conv) == ""


def test_kept_here_it_is_not_suggested_again(tmp_path):
    conv, _session = _chat(tmp_path, ASK)
    assert new_chat.keep(conv.id, "n1", root=tmp_path) == "A recipe app"
    (spec,) = new_chat.specs(conv)
    said, error = spec.handler(ASK)
    assert error and "kept that one in this chat" in said
    assert len(planner.listing(root=tmp_path)) == 1


def test_what_is_not_here_is_refused_and_a_failed_start_stays_open(tmp_path, monkeypatch):
    conv, _session = _chat(tmp_path)
    (spec,) = new_chat.specs(conv)
    for change, why in (({"decisions": ["d9"]}, "no decision d9"), ({"files": ["b.md"]}, "b.md"),
                        ({"brief": ""}, "Give the title"), ({"brief": "x" * 7000}, "at most 6000")):
        said, error = spec.handler({**ASK, **change})
        assert error and why in said, said
    assert not conv.doc.get("new_chats")
    assert spec.handler(ASK)[1] is False
    monkeypatch.setattr(hosting, "refusal", lambda c: "not connected")
    with pytest.raises(hosting.HostUnavailable):
        new_chat.start(conv.id, "n1", root=tmp_path)
    assert conv.doc["new_chats"][0]["state"] == "open"
