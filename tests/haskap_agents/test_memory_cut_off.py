# tests/haskap_agents/test_memory_cut_off.py
# Purpose: Checks that the summary written beside a conversation (harness.haskap_agents.recall.fold_behind) costs the
#   person nothing of it: whatever closed the conversation meanwhile and whatever was said, chosen, run or added since,
#   its end adds the model requests it made to the record as it is then and nothing else; a turn that goes on saves
#   them itself; two threads on one conversation lose neither; and Haskap killed at any moment of a turn or of its
#   summary leaves what the person said on the disk, and goes on with it at the next start.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import signal
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from harness.haskap_agents import conversation, groupchat, hosting, planner, recall
from tests.haskap_agents.test_haskap_agents import AGENT as MADE
from tests.haskap_agents.test_haskap_agents import SURVEY, TASK
from tests.machines.test_machine_fit import _add, _own_settings, _planning  # noqa: F401 - the fixtures
from tests.support.memory_standin import SUMMARY_MARK, MemoryStandin

CLAUDE = "claude-code/claude-haiku-5-5"
ASKED = {"questions": SURVEY["questions"][:1]}
ROOT = Path(__file__).resolve().parents[2]


# A conversation with its session open, in ``root``: what its turns are answered by, whose summaries wait for ``go``.
class World:
    def __init__(self, root: Path) -> None:
        self.root, self.st, self.go, self.writing = root, MemoryStandin(), threading.Event(), threading.Event()
        self.failing = False
        self.cid = planner.create("Build the upload service", CLAUDE, root=root).id

    # broker.session's signature.
    def open(self, **kw):
        session, more = self.st.open(**kw)
        real = session.turn

        def turn(**given):
            if session.summarizer:
                self.writing.set()
                assert self.go.wait(60)
            elif self.failing:
                return {"status": "failed", "requests": 1, "failure": {"detail": "no"}}
            return real(**given)

        session.turn = turn
        return session, more

    def say(self, text: str, **more) -> dict:
        return planner.say(self.cid, text, root=self.root, opener=self.open, **more)

    # Returns: The record as it is on the disk.
    def record(self) -> dict:
        return json.loads((self.root / f"{self.cid}.json").read_text(encoding="utf-8"))

    # Begins a summary beside the conversation. Returns: Its thread, which waits for the model.
    def summary(self) -> threading.Thread:
        self.say("Start")
        live = conversation.open_now(self.cid)
        with live.mu:
            live.doc["messages"] += [{"who": "person", "text": f"Earlier message {k}.", "at": 1.0} for k in range(100)]
        self.say("Go on")
        [fold] = [t for t in threading.enumerate() if t.name == f"fold-{self.cid}"]
        assert self.writing.wait(60)
        return fold

    # Ends the summary of ``fold``. Returns: How many requests it made.
    def end(self, fold: threading.Thread) -> int:
        self.go.set()
        fold.join(60)
        assert not fold.is_alive()
        return len(self.st.summary_inputs)


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(hosting, "refusal", lambda *_a, **_k: "")
    return World(tmp_path / "c")


# What closes the conversation while its summary is written.
def _another_model(w):
    planner.set_model(w.cid, "claude-code/claude-opus-5", root=w.root)


def _memory(w):
    planner.set_memory(w.cid, False, root=w.root)


def _closed(w):
    planner.close(w.cid, root=w.root)


def _library(w):
    planner.add_library(w.cid, [{"id": "a1", "name": "notes.md", "kind": "file"}], root=w.root)
    planner.close(w.cid, root=w.root)


def _a_turn_that_fails(w):
    w.failing = True
    with pytest.raises(conversation.TurnStopped):
        w.say("This one fails")
    w.failing = False


def _nothing(_w):
    pass


# What the person does then.
def _edited(w):
    def change(conv):
        conv.doc["a_field"] = "kept"
        conv.add("person", "Said meanwhile")

    assert groupchat._edit(w.cid, w.root, change)


def _ran(w):
    planner.record_run(w.cid, {"run_id": "run-1", "at": 1.0}, root=w.root)


def _answered(w):
    planner.answer_survey(w.cid, [{"choice": 0}], root=w.root, opener=w.open)


def _moved(w):
    planner.move_step(w.cid, w.record()["task"]["version"], 1, "local", root=w.root)


def _saved_agent(w):
    planner.save_agent(w.cid, 1, root=w.root)


def _added_files(w):
    w.say("Read this", files={"files": [{"id": "f1", "name": "notes.txt", "kind": "text"}], "text": "notes.txt"})


CLOSERS = [_another_model, _memory, _closed, _library, _a_turn_that_fails, _nothing]
SAVERS = [_edited, _ran, _answered, _moved, _saved_agent, _added_files]


@pytest.mark.parametrize("close", CLOSERS, ids=lambda f: f.__name__.strip("_"))
def test_a_summary_ends_without_touching_what_was_done_meanwhile(world, close, monkeypatch, _planning):  # noqa: F811
    _add("m-big", "big-box")
    world.st.queue.append([("call", "propose_agent", MADE), ("call", "propose_task", TASK),
                           ("call", "ask_questions", ASKED), ("text", "A plan.")])
    fold = world.summary()
    assert [r["isError"] for r in world.st.results] == [False] * 3, world.st.results
    close(world)
    # (A turn in a new session waits for the summary: here its words are kept, and it is not run.)
    monkeypatch.setattr(planner.Planner, "run", lambda conv, *_a, **_k: conv.view())
    for save in SAVERS:
        # (Each on the disk at once; without a session, the next reads it from there.)
        before = world.record()
        save(world)
        assert world.record() != before, save
        if close is not _nothing:
            _closed(world)
    was = world.record()
    made = world.end(fold)
    now = world.record()
    assert made > 0 and now["usage"].pop("summary_requests") == made
    assert now["usage"].pop("requests") == was["usage"].pop("requests") + made
    assert now == was
    assert was["a_field"] == "kept" and was["runs"] and was["files"] and was["agent"]["saved"]
    assert was["surveys"][-1]["answers"] and was["plan"][0]["placed_by"] == "you"
    # The open conversation and the record agree, and a later save adds nothing twice.
    groupchat._edit(world.cid, world.root, lambda c: c.add("person", "Later"))
    assert world.record()["usage"]["summary_requests"] == made
    assert planner.get(world.cid, root=world.root)["usage"]["summary_requests"] == made


# While a turn goes on, the summary's end leaves the record to it, and the turn saves the numbers with its answer. An old
#   copy of the conversation saved after all that has them too.
def test_a_turn_that_goes_on_saves_the_numbers_itself(world):
    fold = world.summary()
    old = planner._load(planner.Planner, world.cid, world.root)
    planner.close(world.cid, root=world.root)
    speaks, answer = threading.Event(), threading.Event()
    real = world.open

    def opener(**kw):
        session, more = real(**kw)
        turn = session.turn

        def slow(**given):
            speaks.set()
            assert answer.wait(60)
            return turn(**given)

        if not session.summarizer:
            session.turn = slow
        return session, more

    # (A new session folds what waits before its turn: that is held here by the summary going on.)
    said = threading.Thread(target=lambda: planner.say(world.cid, "While it speaks", root=world.root, opener=opener),
                            daemon=True)
    said.start()
    world.go.set()
    assert speaks.wait(60)
    pending = world.record()
    assert pending["pending"]["prompt"] == "While it speaks"
    made = len(world.st.summary_inputs)
    answer.set()
    said.join(60)
    fold.join(60)
    now = world.record()
    assert now["usage"]["summary_requests"] == made > 0 and now["messages"][-1]["text"] == "Noted."
    assert now["messages"][-2]["text"] == "While it speaks"
    old.save()
    assert world.record()["usage"]["summary_requests"] == made


# One thread says things while another ends summaries: every message and every request is there at the end.
def test_two_threads_on_one_conversation_lose_nothing(world):
    world.go.set()
    conv = planner._load(planner.Planner, world.cid, world.root)
    n = 120

    def count():
        for _ in range(n):
            conversation.count_requests(conv, 1)
        conversation.await_requests(conv)

    def talk():
        for k in range(n):
            assert groupchat._edit(world.cid, world.root, lambda c, k=k: c.add("person", f"Word {k}"))

    both = [threading.Thread(target=f) for f in (count, count, talk)]
    for t in both:
        t.start()
    for t in both:
        t.join(120)
    now = world.record()
    assert [m["text"] for m in now["messages"] if m["text"].startswith("Word")] == [f"Word {k}" for k in range(n)]
    assert now["usage"]["summary_requests"] == 2 * n


# The process that is killed: a turn of a long conversation, held where argv[2] says, which it prints.
CUT = """
import sys, threading, time
from pathlib import Path
from harness.haskap_agents import conversation, planner, recall
from tests.haskap_agents.test_memory_cut_off import World
at = sys.argv[2]
def here():
    print("HERE", flush=True)
    time.sleep(600)
w = World(Path(sys.argv[1]))
print(w.cid, flush=True)
w.say("Start")
live = conversation.open_now(w.cid)
live.doc["messages"] += [{"who": "person", "text": f"Earlier message {k}.", "at": 1.0} for k in range(100)]
live.doc["messages"].append({"who": "person", "text": "We decided streaming stays off.", "at": 1.0})
live.doc["messages"] += [{"who": "person", "text": f"Later message {k}.", "at": 1.0} for k in range(60)]
live.save()
if at == "archived":
    real = recall.archive_new
    recall.archive_new = lambda conv: (real(conv), here())
elif at == "answered":
    conversation.Conversation.memory_after = lambda *_a: here()
elif at == "counting":
    conversation.count_requests = lambda *_a: here()
if at != "writing":
    w.go.set()
w.say("The launch name is Marzipan")
if at == "writing":
    assert w.writing.wait(60)
    here()
time.sleep(600)
"""


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no kill -9")
@pytest.mark.parametrize("at", ["archived", "answered", "writing", "counting"])
def test_haskap_killed_at_any_moment_goes_on_with_what_was_said(tmp_path, at):
    root = tmp_path / "c"
    with subprocess.Popen([sys.executable, "-c", CUT, str(root), at], cwd=ROOT, stdout=subprocess.PIPE, text=True) as p:
        try:
            cid = p.stdout.readline().strip()
            assert p.stdout.readline().strip() == "HERE"
        finally:
            p.send_signal(signal.SIGKILL)
    record = json.loads((root / f"{cid}.json").read_text(encoding="utf-8"))
    texts = [m["text"] for m in record["messages"]]
    assert texts[-1 if at == "archived" else -2] == "The launch name is Marzipan"
    # The next start: a turn cut off waits to be tried again; the summary is made, and all that was said is found.
    st = MemoryStandin()
    conv = planner._load(planner.Planner, cid, root)
    if at == "archived":
        view = conv.retry(st.open)
    else:
        view = planner.say(cid, "And on", root=root, opener=st.open)
    assert view["messages"][-1]["text"] == "Noted." and "Marzipan" in st.texts[-1]
    assert "We decided streaming stays off." in recall.summary(cid, root=root)["text"]
    recall.archive_new(conversation.open_now(cid))
    with recall._archive(root).held() as db:
        kept = recall._archive(root).search(db, ("haskap", cid, "message"), None, limit=500)
    said = [m["text"] for m in view["messages"] if m["text"] and not m.get("stop")]
    assert sorted(k.value["content"].split("] ", 1)[1] for k in kept) == sorted(said)
    assert SUMMARY_MARK in "".join(str(o.get("instructions")) for o in st.opened) or at == "counting"
