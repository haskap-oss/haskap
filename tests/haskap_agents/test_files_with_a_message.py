# tests/haskap_agents/test_files_with_a_message.py
# Purpose: Checks that while the files of a message are copied into a conversation that is not open, nothing is lost: what the
#   person changes meanwhile, and what they say in a second window. And that the conversation is let go whichever way
#   it ends: answered, a copy that fails, Stop, someone else speaking first.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import threading

import pytest

from harness.haskap_agents import conversation, planner
from tests.haskap_agents.test_changes_during_a_turn import (  # noqa: F401 - the fixtures
    HOLDS,
    World,
    _own_settings,
    _planning,
    library,
    memory,
    opus,
    ran,
    world,
)

SAID, OTHER = "Read this file", "Said in the other window"


# A message with one file, whose copying does ``meanwhile`` (nothing at all of it is real: the record only names it).
def with_a_file(w: World, meanwhile, text: str = SAID) -> dict:
    return planner.say(w.cid, text, root=w.root, opener=w.open, files={
        "files": [{"id": "f1", "name": "notes.txt", "kind": "text", "path": "f1/notes.txt"}],
        "text": "Attached: notes.txt", "copy": lambda place: meanwhile()})


# A conversation with a plan, not open, that says which of its sessions are open (w.running).
@pytest.fixture
def closed(world):  # noqa: F811
    w = world()
    planner.close(w.cid, root=w.root)
    w.running, real = [], w.open

    def counted(**kw):
        session, more = real(**kw)
        if not session.summarizer:
            w.running.append(session)
            close = session.close

            def ended():
                if session in w.running:
                    w.running.remove(session)
                close()

            session.close = ended
        return session, more

    w.open = counted
    return w


# Returns: How many sessions of ``w`` stay open once it is closed.
def still_open(w: World) -> int:
    planner.close(w.cid, root=w.root)
    return len(w.running)


def words(w: World) -> list[str]:
    return [m["text"] for m in w.record()["messages"] if m["who"] == "person"]


def let_go(w: World) -> bool:
    return not conversation.speaks(w.cid) and w.cid not in conversation._STOPS


@pytest.mark.parametrize("change", [opus, memory, library, ran], ids=lambda f: f.__name__)
def test_a_change_while_its_files_are_copied_is_kept(closed, change):
    with_a_file(closed, lambda: change(closed))
    doc = closed.record()
    assert doc["connection"] == ("claude-code/claude-opus-5" if change is opus else "claude-code/claude-haiku-5-5")
    assert change not in HOLDS or HOLDS[change](doc)
    assert doc["messages"][-1]["text"] == "Noted." and [f["id"] for f in doc["files"]][:1] == ["f1"]
    assert closed.sent[-1][0] == doc["connection"].split("/")[1] and closed.sent[-1][1] is (change is not memory)
    assert let_go(closed) and still_open(closed) == 0


def test_what_a_second_window_says_meanwhile_stays_and_it_is_told(closed):
    def other():
        with pytest.raises(conversation.Busy):
            closed.say(OTHER)

    with_a_file(closed, other)
    assert words(closed)[-2:] == [SAID, OTHER]
    assert closed.record()["messages"][-1]["text"] == "Noted."
    assert let_go(closed) and still_open(closed) == 0
    closed.say("And now?")
    assert words(closed)[-3:] == [SAID, OTHER, "And now?"]


@pytest.mark.parametrize("longer", [False, True], ids=["copied at once", "copied after it ended"])
def test_files_sent_while_another_turn_runs_stay_and_do_not_end_it(closed, longer):
    answered, told, copying = threading.Event(), [], threading.Event()

    def slowly():
        copying.set()
        assert not longer or answered.wait(30)

    def other():
        with pytest.raises(conversation.Busy) as said:
            with_a_file(closed, slowly, OTHER)
        told.append(said)

    t = threading.Thread(target=other)

    def meanwhile():
        t.start()
        assert copying.wait(30)
        if not longer:
            t.join(30)

    closed.at["answer"] = meanwhile
    closed.say(SAID)
    answered.set()
    t.join(30)
    doc = closed.record()
    assert told and doc["stop"] is None and "Noted." in [m["text"] for m in doc["messages"][-2:]]
    assert [m.get("files") for m in doc["messages"] if m["text"] == OTHER] == [["notes.txt"]]
    assert [f["id"] for f in doc["files"]] == ["f1"]
    closed.say("And now?")
    assert "read_document" in conversation.open_now(closed.cid).server.specs and still_open(closed) == 0


@pytest.mark.parametrize("open_first", [False, True], ids=["not open", "open"])
def test_a_copy_that_fails_keeps_the_words_and_lets_go(closed, open_first):
    def fails():
        raise OSError("the disk is full")

    if open_first:
        closed.say("First")
    with pytest.raises(OSError, match="the disk is full"):
        with_a_file(closed, fails)
    assert words(closed)[-1] == SAID and let_go(closed) and not closed.record().get("files")
    assert (conversation.open_now(closed.cid) is not None) is open_first
    closed.say("Without it then")
    assert closed.record()["messages"][-1]["text"] == "Noted." and still_open(closed) == 0


def test_stop_while_the_files_are_copied_sends_nothing_and_keeps_the_message(closed):
    before = len(closed.sent)
    with pytest.raises(conversation.TurnStopped, match="You stopped"):
        with_a_file(closed, lambda: conversation.request_stop(closed.cid))
    stop = closed.record()["stop"]
    assert len(closed.sent) == before and stop["kind"] == "stopped" and stop["prompt"].startswith(SAID)
    assert let_go(closed)
    planner.retry(closed.cid, root=closed.root, opener=closed.open)
    assert "Attached: notes.txt" in closed.sent[-1][2] and still_open(closed) == 0


# A Stop pressed as the copy fails belongs to that message alone.
def test_a_stop_of_a_message_that_was_never_sent_stops_no_later_one(closed):
    def both():
        conversation.request_stop(closed.cid, starting=True)
        raise OSError("gone")

    with pytest.raises(OSError, match="gone"):
        with_a_file(closed, both)
    closed.say("Go on")
    assert closed.record()["messages"][-1]["text"] == "Noted."


# On a voice call it waits for its turn: what was said is there once, and answered.
def test_on_a_call_it_waits_and_is_noted_once(closed):
    from harness.voice import call

    out: list = []
    agents = call.Agents(closed.root, closed.open)
    t = threading.Thread(target=lambda: out.append(agents.say(closed.cid, OTHER, True)))

    def other():
        t.start()
        t.join(1.2)

    with_a_file(closed, other)
    t.join(30)
    assert out and words(closed)[-2:] == [SAID, OTHER] and words(closed).count(OTHER) == 1
    assert closed.record()["messages"][-1]["text"] == "Noted."
