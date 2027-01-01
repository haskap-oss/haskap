# tests/haskap_agents/test_changes_during_a_turn.py
# Purpose: Checks that nothing the person changes while a turn of Haskap's or a guest's runs is lost, whichever two
#   changes they make one after the other (another model, the memory, a Library item, a message, a run, where a step
#   runs, deleting the conversation for good) and whenever (as its session opens, as a summary is written first, before
#   anything is sent, as it answers), and that what is sent goes to the model chosen last, with the memory as it is then.
#   And that a turn that ends for such a change says so, never that the person stopped it.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import contextlib
import itertools
import json
import shutil
import threading
import time

import pytest

from harness.haskap_agents import conversation, groupchat, hosting, planner
from tests.haskap_agents.test_haskap_agents import CHATGPT, TASK
from tests.machines.test_machine_fit import _add, _own_settings, _planning  # noqa: F401 - the fixtures
from tests.support.memory_standin import MemoryStandin

CLAUDE, OPUS = "claude-code/claude-haiku-5-5", "claude-code/claude-opus-5"
ASKED = "And what comes next?"
NUMBERS = itertools.count(1)


# A conversation with a plan, its session open, and what its next turn does on its way. Or, ``like`` another that is closed: with
# the record that one has, under an id of its own (which writes less, and the disk may be slow).
class World:
    def __init__(self, root, monkeypatch, like: World | None = None) -> None:
        self.root, self.st, self.patch = root, MemoryStandin(), monkeypatch
        # What happens once as a session opens, as a summary is written, as Haskap answers.
        self.at: dict = {}
        # (the model, whether the memory is on, the text) of each request made to Haskap's own model.
        self.sent: list[tuple[str, bool, str]] = []
        if like is not None:
            self.cid = f"{like.cid[:-4]}{next(NUMBERS):04x}"
            shutil.copytree(like.root, root)
            self.file().write_text((root / f"{like.cid}.json").read_text(encoding="utf-8").replace(like.cid, self.cid),
                                   encoding="utf-8")
            return
        (root / "project").mkdir(parents=True)
        self.cid = planner.create("Build the upload service", CLAUDE, root=root,
                                  project={"path": str(root / "project"), "name": "project"}).id
        self.st.queue.append([("call", "propose_task", TASK), ("text", "A plan.")])
        self.say("Start")
        assert not any(r["isError"] for r in self.st.results), self.st.results

    def _now(self, moment: str) -> bool:
        do = self.at.pop(moment, None)
        if do is not None:
            do()
        return do is not None

    # broker.session's signature.
    def open(self, **kw):
        session, more = self.st.open(**kw)
        if not session.summarizer:
            self._now("open")
        real, cut = session.turn, []
        session.close = lambda: cut.append(True)

        def turn(**given):
            if session.summarizer:
                self._now("summary")
                return real(**given)
            assert not cut, "a session that was closed is given a turn"
            self.sent.append((kw["model"], '"remember"' in self.names(kw), given["text"]))
            self._now("answer")
            return {"status": "interrupted", "requests": 1} if cut else real(**given)

        session.turn = turn
        return session, more

    def names(self, kw: dict) -> str:
        from harness.runtime import winsock_unix

        with winsock_unix.unix_connect(str(kw["tools_socket"])) as c, c.makefile("rwb") as f:
            f.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}).encode() + b"\n")
            f.flush()
            return f.readline().decode()

    def say(self, text: str) -> dict:
        return planner.say(self.cid, text, root=self.root, opener=self.open)

    def file(self):
        return self.root / f"{self.cid}.json"

    def record(self) -> dict:
        return json.loads(self.file().read_text(encoding="utf-8"))


@pytest.fixture
def world(tmp_path, monkeypatch, _planning):  # noqa: F811
    monkeypatch.setattr(hosting, "refusal", lambda *_a, **_k: "")
    _add("m-lab", "lab-box")
    made = iter(range(100))
    return lambda like=None: World(tmp_path / f"c{next(made)}", monkeypatch, like)


# ---- what the person changes, and how the record says it

def opus(w):
    planner.set_model(w.cid, OPUS, root=w.root)


def chatgpt(w):
    planner.set_model(w.cid, CHATGPT, "high", root=w.root)


def memory(w):
    planner.set_memory(w.cid, False, root=w.root)


def library(w):
    planner.add_library(w.cid, [{"id": "a1", "name": "notes.md", "kind": "file"}], root=w.root)


def message(w):
    with pytest.raises(conversation.Busy):
        w.say("Said meanwhile")


def ran(w):
    planner.record_run(w.cid, {"run_id": "run-1", "at": 1.0}, root=w.root)


def moved(w):
    planner.move_step(w.cid, 1, 1, "local", root=w.root)


def deleted(w):
    conversation.delete(w.cid, w.root)


CHANGES = [opus, chatgpt, memory, library, message, ran, moved, deleted]
HOLDS = {
    memory: lambda d: d["memory"] is False,
    library: lambda d: [x["id"] for x in d["library"]] == ["a1"],
    message: lambda d: [m["text"] for m in d["messages"]].count("Said meanwhile") == 1,
    ran: lambda d: [r["run_id"] for r in d["runs"]] == ["run-1"],
    moved: lambda d: d["plan"][0]["placed_by"] == "you",
}


# Returns: The model and the effort chosen last of ``changes``.
def _chosen(changes) -> tuple[str, str | None]:
    last = [c for c in changes if c in (opus, chatgpt)][-1:]
    return (CLAUDE, None) if not last else (OPUS, None) if last[0] is opus else (CHATGPT, "high")


@pytest.mark.parametrize("when", ["open", "summary", "before", "answer"])
@pytest.mark.parametrize("first", CHANGES, ids=lambda f: f.__name__)
def test_no_two_changes_during_a_turn_are_lost(world, when, first):
    was = world()
    planner.close(was.cid, root=was.root)
    if when == "summary":
        # (Of much that was said, a summary is written before a new session is told of it.)
        doc = was.record()
        doc["messages"] += [{"who": "person", "text": f"We decided on part {k}.", "at": 1.0} for k in range(100)]
        was.file().write_text(json.dumps(doc), encoding="utf-8")
    for second in CHANGES:
        if second is first:
            continue
        pair, said = (first, second), f"{first.__name__}, then {second.__name__}, {when}"
        w = world(was)
        errors: list = []

        # (From another thread, as the page's requests come.)
        def both(w=w, pair=pair, errors=errors):
            def go():
                for change in pair:
                    try:
                        with contextlib.suppress(conversation.AgentError) if deleted in pair else contextlib.nullcontext():
                            change(w)
                    except BaseException as exc:  # noqa: BLE001 - told below
                        errors.append((change.__name__, repr(exc)))

            t = threading.Thread(target=go)
            t.start()
            t.join(60)

        if when == "before":
            real = planner.Planner.turn_note

            def note(conv, w=w, both=both, real=real):
                if w.at.pop("before", None):
                    both()
                return real(conv)

            w.patch.setattr(planner.Planner, "turn_note", note)
            w.at["before"] = True
        else:
            w.at[when] = both
        view, stopped = None, None
        try:
            view = w.say(ASKED)
        except conversation.TurnStopped as exc:
            stopped = str(exc)
        assert not errors and not w.at, (said, errors, w.at)
        assert conversation.open_now(w.cid) is None or conversation.open_now(w.cid).session is not None, said
        if deleted in pair:
            assert not w.file().exists(), said
            continue
        doc, (model, effort) = w.record(), _chosen(pair)
        assert (doc["connection"], doc.get("effort")) == (model, effort), said
        for change in pair:
            assert change not in HOLDS or HOLDS[change](doc), (said, doc)
        assert [m["text"] for m in doc["messages"]].count(ASKED) == 1 and doc["pending"] is None, said
        remembers = memory not in pair
        if stopped is None:
            # (Its only request, or the one that was answered before the change: nothing of it closed the session.)
            assert len(w.sent) == 1 and ASKED in w.sent[0][2], (said, w.sent)
            assert when == "answer" or w.sent[0][:2] == (model.split("/")[1], remembers), (said, w.sent[0][:2])
            assert view["messages"][-1]["text"] == "Noted." and not doc.get("stop"), said
        else:
            # It had been sent: said as what it was, the message kept, and its retry goes where the person wants it now.
            assert when == "answer" and "its session was closed while it answered" in stopped, (said, stopped)
            assert doc["stop"]["kind"] == "failed" and doc["stop"]["prompt"] == ASKED, said
            planner.retry(w.cid, root=w.root, opener=w.open)
            assert w.sent[-1][:2] == (model.split("/")[1], remembers) and len(w.sent) == 2, (said, w.sent)
            assert w.record()["messages"][-1]["text"] == "Noted.", said
        planner.close(w.cid, root=w.root)


# A guest's turn writes the record as it ends, too, with no session of Haskap's open.
@pytest.mark.parametrize("change", [opus, memory, ran, moved], ids=lambda f: f.__name__)
def test_a_change_during_a_guests_turn_is_kept(world, change):
    w = world()
    groupchat.invite(w.cid, "Critic", root=w.root)
    planner.close(w.cid, root=w.root)
    asked = []

    def open_(**kw):
        session, more = w.st.open(**kw)

        def turn(**given):
            if not asked:
                asked.append(given["text"])
                change(w)
            return {"status": "completed", "text": "It is fine.", "requests": 1, "usage": {}}

        session.turn = turn
        return session, more

    with contextlib.suppress(conversation.AgentError):
        groupchat.mention(w.cid, "@Critic what could go wrong?", root=w.root, opener=open_)
    doc = w.record()
    assert asked and (change is not opus or doc["connection"] == OPUS)
    assert change not in HOLDS or HOLDS[change](doc)
    assert doc["cards"]


# A model chosen during the turn that cannot be opened: the turn says why, and keeps the message.
def test_a_model_chosen_meanwhile_that_does_not_open_says_why(world):
    w = world()
    real = planner.Planner.turn_note

    def note(conv):
        if conv.doc["connection"] == CLAUDE:
            planner.set_model(w.cid, OPUS, root=w.root)
        return real(conv)

    def open_(**kw):
        if "opus" in kw["model"]:
            raise hosting.HostUnavailable("Claude Code is not installed here.")
        return w.open(**kw)

    w.patch.setattr(planner.Planner, "turn_note", note)
    with pytest.raises(conversation.TurnStopped, match="Claude Code is not installed here"):
        planner.say(w.cid, ASKED, root=w.root, opener=open_)
    v = planner.get(w.cid, root=w.root)
    assert v["stop"]["prompt"] == ASKED and "was stopped" not in json.dumps(v["messages"])
    assert w.record()["pending"] is None and w.record()["connection"] == OPUS


# Interrupted, and nobody pressed Stop: it is not said that they did.
def test_a_turn_that_was_interrupted_is_not_said_to_be_stopped_by_the_person(world):
    w = world()
    w.st.queue.clear()
    conversation.open_now(w.cid).session._session.turn = lambda **_kw: {"status": "interrupted", "requests": 1}
    with pytest.raises(conversation.TurnStopped, match="it was interrupted while it answered"):
        w.say(ASKED)
    stop = w.record()["stop"]
    assert stop["kind"] == "failed" and stop["prompt"] == ASKED and "You stopped" not in stop["error"]


# A model that declined: the conversation goes back to the one it was on, unless the person chose one meanwhile, also the
# same one that the turn moved to.
@pytest.mark.parametrize("chosen", ["", CHATGPT, CLAUDE])
def test_a_choice_stays_when_a_declined_turn_ends(world, chosen):
    from harness.haskap_agents import declined

    w = world()
    conv = conversation.open_now(w.cid)
    turned, tried = declined.Turn(conv, "haskap"), [CLAUDE]
    turned.home = (CLAUDE, None)
    with conv.at_work():
        assert conv._fall_back(tried, "it declined to answer", OPUS) and conv.doc["connection"] == OPUS
        if chosen:
            planner.set_model(w.cid, chosen, root=w.root)
        turned.back()
        assert conv.doc["connection"] == (chosen or CLAUDE)
        planner.set_model(w.cid, CLAUDE, root=w.root)
        conv._fall_back([CLAUDE], "no", OPUS)
        planner.set_model(w.cid, OPUS, root=w.root)
        turned.back()
        assert conv.doc["connection"] == OPUS


# Its model fails and the next one opens; the person adds a Library item, which writes the record; Haskap ends just then.
def test_a_message_keeps_its_retry_when_haskap_ends_between_two_models(world):
    from harness.haskap_agents import spread

    w, left = world(), {}
    w.patch.setattr(spread, "backup", lambda _doc, _who, tried: "" if OPUS in tried else OPUS)
    w.patch.setattr(conversation.Conversation, "_acted", lambda _conv: False)
    real = conversation.open_now(w.cid).session._session
    real.turn = lambda **_kw: {"status": "failed", "requests": 1, "failure": {"detail": "HTTP 500 server error"}}

    def ends():
        library(w)
        left.update(w.record())

    w.at["open"] = ends
    w.say(ASKED)
    assert left["connection"] == OPUS and w.record()["pending"] is None and w.record()["stop"] is None
    planner.close(w.cid, root=w.root)
    w.file().write_text(json.dumps(left), encoding="utf-8")
    v = planner.get(w.cid, root=w.root)
    assert v["stop"]["kind"] == "failed" and v["stop"]["prompt"] == ASKED
    assert [m["text"] for m in v["messages"]].count(ASKED) == 1
    planner.retry(w.cid, root=w.root, opener=w.open)
    assert w.record()["messages"][-1]["text"] == "Noted." and w.record()["pending"] is None


# Another model is chosen as a message is about to be sent, and ending the old session takes its time: the message goes to the
# new model, never to the old one's session beside the new choice.
def test_what_is_sent_as_another_model_is_chosen_goes_to_that_one(world):
    w, sent, threads = world(), threading.Event(), []
    real, chosen_since = planner.Planner.close, planner.Planner._chosen_since

    def slowly(conv):
        sent.wait(1)
        real(conv)

    def first(conv, tried):
        if not threads:
            w.patch.setattr(planner.Planner, "close", slowly)
            threads.append(threading.Thread(target=opus, args=(w,)))
            threads[0].start()
            while conv.doc["connection"] != OPUS:
                time.sleep(0.01)
        return chosen_since(conv, tried)

    w.patch.setattr(planner.Planner, "_chosen_since", first)
    w.at["answer"] = sent.set
    w.say(ASKED)
    threads[0].join(30)
    assert [model for model, _memory, text in w.sent if ASKED in text] == [OPUS.split("/")[1]]
    assert w.record()["connection"] == OPUS and w.record()["stop"] is None
