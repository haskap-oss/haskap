# tests/haskap_agents/test_recall.py
# Purpose: Checks what Haskap recalls of a long conversation (harness.haskap_agents.recall)
#   offline, on the memory stand-in for the plan's own client: the messages older than the
#   recent window fold into a kept summary (LangMem's summarize_messages), written by a session
#   on the conversation's own connection, a chunk at a time, each extending the summary with
#   only the new messages; it is kept beside the conversation and folded again only once enough
#   new messages wait; nothing is sent while a turn would not be; its requests count as the
#   conversation's; LangSmith never traces it, and
#   LangMem's work is done by a process of its own. The archive (a LangGraph store in SQLite, keyword
#   search with BM25) keeps every message, and search_memory (LangMem's memory search tool over
#   it) finds an old decision, in this conversation or across all of them.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from harness.haskap_agents import conversation, langmem_work, ledger, planner, recall
from harness.haskap_agents.archive import Archive
from tests.support.memory_standin import SUMMARY_MARK, MemoryStandin

CLAUDE = "claude-code/claude-haiku-5-5"
DECISION = "We decided streaming stays off: the uploads go in batches."


# Returns: A conversation of ``n`` messages besides its request, the person's early decision
#   (its third message) among them.
def _long(tmp_path, n: int, root_name: str = "c") -> planner.Planner:
    conv = planner.create("Build the upload service", CLAUDE, root=tmp_path / root_name)
    for k in range(n):
        if k == 1:
            conv.add("person", DECISION)
        else:
            conv.add("person" if k % 2 == 0 else "planner",
                     f"Message {k} about the form layout, row {k}.")
    conv.save()
    return conv


def test_the_older_messages_fold_into_a_summary_kept_and_extended_with_only_new_ones(tmp_path):
    conv = _long(tmp_path, 99)                         # 100 messages: 60 beyond the window
    st = MemoryStandin()
    s = recall.fold(conv, st.open, force=True)
    window = conversation.HANDOFF_MESSAGES
    assert s["through"] == 100 - window - 1 and s["folded"] == 100 - window
    assert DECISION in s["text"] and s["folds"] >= 1
    # One session on the conversation's own connection, a turn per chunk; the second chunk is
    # given the summary so far and only its own messages.
    assert st.summaries_opened() == 1 and st.opened[0]["provider"] == "claude-code"
    assert len(st.summary_inputs) == 2
    first, second = st.summary_inputs
    assert "Message 4 about the form layout" in first and "Create" not in first
    assert "This is the summary of the conversation so far: Summary:" in second
    assert "Message 4 about the form layout" not in second
    assert "Message 40 about the form layout" in second
    # Kept beside the conversation (0600); its requests are the conversation's.
    path = tmp_path / "c" / f"{conv.id}.memory" / "summary.json"
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert json.loads(path.read_text(encoding="utf-8"))["text"] == s["text"]
    v = planner.get(conv.id, root=tmp_path / "c")
    assert v["usage"]["summary_requests"] == 2 and v["usage"]["requests"] >= 2
    # Not due again until FOLD_EVERY new messages wait; then only those are folded, and what the
    # summary held is kept.
    for k in range(30):
        conv.add("person", f"Later message {k} about colours.")
    assert recall.fold(conv, st.open)["through"] == s["through"]
    assert len(st.summary_inputs) == 2
    for k in range(30, 45):
        conv.add("person", f"Later message {k} about colours.")
    s2 = recall.fold(conv, st.open)
    assert s2["through"] > s["through"] and s2["folds"] > s["folds"]
    assert DECISION in s2["text"]
    assert "Message 4 about the form layout" not in "".join(st.summary_inputs[2:])
    # The summary block a new session is given.
    block = recall.summary_block(conv)
    assert block.startswith(f"[Summary of the earlier conversation: its first {s2['folded']} "
                            "messages") and DECISION in block


# What is kept of earlier talk, or found in it, holds no secret: the messages to sum up, a summary kept since before, what the memory
#   search finds. The conversation itself is told its own words as they were said, in a new session too: a key the person gave it in
#   an earlier message is there to be used until that part is folded into the summary. The record stays as it is.
def test_a_summary_and_a_search_hold_no_secret_and_the_conversation_keeps_its_key(tmp_path):
    from tests.record.test_private_keys import key

    root, st, lines = tmp_path / "c", MemoryStandin(), key()
    old, late, now = ("ghp_" + x * 9 for x in ("aB3d", "cD5e", "eF7g"))
    conv = planner.create(f"Build the upload service with {old}", CLAUDE, root=root)
    conv.add("person", "We decided on this key:\n" + "\n".join(lines) + f"\nand always {old}.")
    conv.add("planner", "x " * (recall.HIT_CHARS // 2 - 12) + f"decided uploads {old}")
    for k in range(97):
        conv.add("person" if k % 2 == 0 else "planner", f"Message {k} about the form layout.")
    conv.add("person", f"The newest token is {late}.")
    conv.save()
    ledger.update(conv.id, {"kind": "decision", "key": "k", "text": f"Upload with {old}"}, root=root)
    recall.fold(conv, st.open, force=True)
    planner.say(conv.id, f"Upload it with {now}", root=root, opener=st.open)
    told, folded = st.texts[-1], "\n".join(st.summary_inputs)
    found = json.dumps(recall.search(conv.id, "decided uploads key", root=root))
    assert folded.count("[redacted") >= 3 and "decided uploads" in found
    for text in (folded, found):
        assert not [x for x in (old[:12], late[:12], *lines[1:-1]) if x in text]
    assert f"The newest token is {late}." in told and told.rstrip().endswith(f"Upload it with {now}")
    assert f"Upload with {old}" in ledger.text(conv.id, root=root)
    # A summary written before the rules knew it, and the record.
    recall._save_summary(conv.id, {**recall.summary(conv.id, root=root), "text": f"They use {old}."}, root)
    assert "They use [redacted" in recall.summary_block(conv)
    assert old in (root / f"{conv.id}.json").read_text(encoding="utf-8")


# A turn in a session that is open waits for no summary: it is written beside the conversation after the answer, and a
#   conversation deleted for good meanwhile comes back in no file.
def test_no_turn_waits_for_a_summary_and_a_deleted_conversation_gets_none(tmp_path):
    conv, root = _long(tmp_path, 3), tmp_path / "c"
    go, st = threading.Event(), MemoryStandin()

    def opener(**kw):
        if SUMMARY_MARK in str(kw.get("instructions")):
            assert go.wait(60)
        return st.open(**kw)

    # Returns: The threads that fold, after ``n`` more messages and a turn.
    def after(n: int) -> list[threading.Thread]:
        with conv.mu:
            conv.doc["messages"] += [{"who": "person", "text": f"Later message {k}.", "at": 1.0} for k in range(n)]
        assert planner.say(conv.id, "Go on", root=root, opener=opener)["messages"][-1]["text"] == "Noted."
        return [t for t in threading.enumerate() if t.name == f"fold-{conv.id}"]

    planner.say(conv.id, "Start", root=root, opener=opener)
    conv = conversation.open_now(conv.id)
    (fold,) = after(100)
    assert recall.summary(conv.id, root=root)["text"] == ""
    go.set()
    fold.join(60)
    assert DECISION in recall.summary(conv.id, root=root)["text"]
    # The next waits for FOLD_EVERY more, and is going on as the conversation is deleted.
    assert after(0) == []
    go.clear()
    (fold,) = after(60)
    conversation.delete(conv.id, root=root)
    go.set()
    fold.join(60)
    assert [p.name for p in root.iterdir() if conv.id in p.name] == []
    assert recall.search(conv.id, "streaming", scope="all", root=root) == []


# Deleted for good, nothing brings a conversation back: not its save, a run of it still going on, its ledger or its archive;
#   one whose record could not be deleted goes on as before.
def test_nothing_brings_back_a_conversation_deleted_for_good(tmp_path, monkeypatch):
    conv, root = _long(tmp_path, 3), tmp_path / "c"
    other = _long(tmp_path, 3)
    run = {"run_id": "r1", "state": "completed", "steps": [{"entry": "aider", "state": "done"}],
           "deliverables": [{"id": "d", "name": "Marzipan", "version": 1}]}

    # Everything that is kept of conversation ``c`` as it goes on.
    def go_on(c) -> None:
        c.add("person", "The launch name is Marzipan")
        c.save()
        ledger.update(c.id, {"kind": "decision", "text": "Call it Marzipan", "by": "person"}, root=root)
        recall.archive_run(c.id, run, root=root)
        recall.archive(c.id, "summary", "rolling", "Marzipan", root=root)
        recall.archive_new(c)

    go_on(conv)
    refused = Path.unlink
    monkeypatch.setattr(Path, "unlink", lambda p, **k: (_ for _ in ()).throw(PermissionError(13, "no")))
    with pytest.raises(PermissionError):
        conversation.delete(conv.id, root=root)
    monkeypatch.setattr(Path, "unlink", refused)
    go_on(conv)
    assert planner.get(conv.id, root=root)["messages"][-1]["text"] == "The launch name is Marzipan"
    assert recall.search(conv.id, "Marzipan", root=root)
    conversation.delete(conv.id, root=root)
    go_on(conv)
    recall._archive(root).rest()
    assert [p.name for p in root.iterdir() if conv.id in p.name] == []
    assert all(b"Marzipan" not in p.read_bytes() for p in root.rglob("*") if p.is_file())
    assert recall.search(conv.id, "Marzipan", scope="all", root=root) == [] or all(
        h["cid"] == other.id for h in recall.search(conv.id, "Marzipan", scope="all", root=root))
    go_on(other)
    assert recall.search(other.id, "Marzipan", root=root)


# Cut off after the answer and before that summary: the conversation is saved, and the next start makes the summary from it
#   before the first turn of the new session, which is given it.
def test_a_summary_cut_off_after_the_answer_is_made_at_the_next_start(tmp_path, monkeypatch):
    conv, root = _long(tmp_path, 3), tmp_path / "c"
    st = MemoryStandin()
    planner.say(conv.id, "Start", root=root, opener=st.open)
    live = conversation.open_now(conv.id)
    live.doc["messages"] += [{"who": "person", "text": f"Later message {k}.", "at": 1.0} for k in range(100)]
    monkeypatch.setattr(recall, "fold_behind", lambda *_a: None)
    planner.say(conv.id, "Go on", root=root, opener=st.open)
    assert recall.summary(conv.id, root=root)["text"] == "" and DECISION not in st.texts[-1]
    live.close()
    monkeypatch.setattr(conversation, "_LIVE", type(conversation._LIVE)())
    planner.say(conv.id, "And on", root=root, opener=st.open)
    assert DECISION in recall.summary(conv.id, root=root)["text"] and DECISION in st.texts[-1]
    # (Nor is anything missing from the archive: what the saved conversation has is added to it.)
    with recall._archive(root).held() as db:
        kept = recall._archive(root).search(db, ("haskap", conv.id, "message"), None, limit=500)
    assert sum("Later message" in k.value["content"] for k in kept) == 100


def test_nothing_is_sent_while_a_turn_would_not_be(tmp_path, monkeypatch):
    conv = _long(tmp_path, 99)
    st = MemoryStandin()
    monkeypatch.setattr(conv, "_held", lambda stopping: {"kind": "plan_limit"})
    assert recall.fold(conv, st.open, force=True)["text"] == ""
    assert st.opened == []


def test_a_summary_that_cannot_be_written_keeps_the_last_one(tmp_path):
    conv = _long(tmp_path, 99)

    class Failing:
        def turn(self, **_kw):
            return {"status": "failed", "requests": 1, "failure": {"detail": "no"}}

        def close(self):
            pass

    s = recall.fold(conv, lambda **kw: (Failing(), {}), force=True)
    assert s["text"] == "" and recall.summary(conv.id, root=tmp_path / "c")["through"] == -1


# LangMem, with LangChain, LangGraph and LangSmith, is loaded by a process of its own: the window has none of them after a
# fold and a search, that process is given no key of the window's nor LangSmith's switches, and it ends (a search's after
# a while without another).
def test_langmem_never_comes_into_the_window(tmp_path):
    code = """
import json, os, sys, time
from pathlib import Path
from harness.haskap_agents import langmem_work, recall
from tests.haskap_agents.test_recall import DECISION, _long
from tests.support.memory_standin import MemoryStandin
for name in ("LANGSMITH_TRACING", "LANGCHAIN_TRACING_V2"):
    os.environ[name] = "true"
os.environ["ANTHROPIC_API_KEY"] = "a-key-of-the-window"
started, real = [], langmem_work._Process.__init__
def begin(self):
    real(self); started.append(self.proc)
langmem_work._Process.__init__ = begin
langmem_work.LINGER = 1.5
conv = _long(Path(sys.argv[1]), 99)
print(DECISION in recall.fold(conv, MemoryStandin().open, force=True)["text"], [p.poll() is not None for p in started])
recall.archive_new(conv)
found = [recall.search(conv.id, "streaming", root=conv.root)[0]["text"] for _ in range(2)]
print(found[0] == found[1] == f"[Person] {DECISION}", len(started), started[1].poll())
if sys.platform == "linux":
    env = Path(f"/proc/{started[1].pid}/environ").read_bytes()
    print([x in env for x in (b"LANG" + b"SMITH", b"LANGCHAIN", b"a-key")])
until = time.monotonic() + 30
while started[1].poll() is None and time.monotonic() < until: time.sleep(0.05)
print(started[1].poll() is not None)
print([m for m in ("langmem", "langchain_core", "langgraph", "langsmith") if m in sys.modules])
"""
    out = subprocess.run([sys.executable, "-c", code, str(tmp_path)], capture_output=True, text=True, timeout=120,
                         check=False, cwd=Path(__file__).resolve().parents[2])
    want = ["True [True]", "True 2 None", "[False, False, False]", "True", "[]"]
    assert out.stdout.splitlines() == [w for w in want if w[0] != "[" or w == "[]" or sys.platform == "linux"], out.stderr


# A process that ends in the middle, or says it cannot, keeps the summary as it was; the next search has a new one.
def test_a_langmem_process_that_ends_is_no_ones_trouble(tmp_path, monkeypatch):
    conv = _long(tmp_path, 99)
    recall.archive_new(conv)
    started, real = [], langmem_work._Process.__init__

    def begin(self):
        real(self)
        started.append(self)

    monkeypatch.setattr(langmem_work._Process, "__init__", begin)

    def opener(**_kw):
        started[-1].proc.kill()
        return MemoryStandin().open(**_kw)

    assert recall.fold(conv, opener, force=True)["text"] == ""
    assert recall.search(conv.id, "streaming", root=conv.root)[0]["text"] == f"[Person] {DECISION}"
    started[-1].proc.kill()
    started[-1].proc.wait()
    assert recall.search(conv.id, "streaming", root=conv.root)[0]["text"] == f"[Person] {DECISION}"
    with pytest.raises(RuntimeError, match="KeyError"):
        langmem_work.work({"do": "nothing of the kind"}, lambda *_: None)


# LangSmith is asked nothing, whatever the environment says.
def test_langsmith_never_traces_langmems_work(monkeypatch):
    import langsmith.client

    made = []
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "true")
    real = langsmith.client.Client.__init__

    def spy(self, *a, **kw):
        made.append(kw)
        real(self, *a, **kw)

    monkeypatch.setattr(langsmith.client.Client, "__init__", spy)
    said = []
    with langmem_work.untraced():
        langmem_work.fold({"messages": [[0, False, "one"], [1, True, "two"], [2, False, "three"]], "older": 2, "text": "",
                           "through": -1, "chunk": 30, "tokens": 700},
                          lambda name, given: said.append((name, given)) or "Summary: one, two")
        langmem_work.search({"namespace": ["haskap"], "query": "x", "limit": 3}, lambda *_: [])
    assert made == [] and said[-1] == ("save", {"text": "Summary: one, two", "through": 1})


def test_the_archive_keeps_every_message_and_search_memory_finds_an_old_decision(tmp_path):
    conv = _long(tmp_path, 120)
    other = _long(tmp_path, 3, "c")                  # another conversation, same store
    assert recall.archive_new(conv) == 121 and recall.archive_new(conv) == 0
    recall.archive_new(other)
    hits = recall.search(conv.id, "what did we decide about streaming last week?",
                         root=tmp_path / "c")
    assert hits[0]["text"] == f"[Person] {DECISION}" and hits[0]["kind"] == "message"
    assert hits[0]["said"] == ledger.said(conv.doc["messages"][2]["at"])
    assert all(h["cid"] == conv.id for h in hits)
    assert {h["cid"] for h in recall.search(conv.id, "streaming", scope="all",
                                            root=tmp_path / "c")} == {conv.id, other.id}
    # Haskap's search_memory tool, in a turn.
    st = MemoryStandin()
    st.queue.append([("call", "search_memory", {"query": "streaming uploads decision"}),
                     ("call", "search_memory", {"query": "zebra quantum"}),
                     ("text", "We decided to keep streaming off.")])
    planner.say(conv.id, "Remind me about streaming", root=tmp_path / "c", opener=st.open)
    found = json.loads(st.results[0]["content"][0]["text"])["results"]
    assert found[0]["text"] == f"[Person] {DECISION}" and found[0]["kind"] == "message"
    assert "Nothing in the archive matches" in st.results[1]["content"][0]["text"]
    # Archived beside the conversations, readable only by their owner.
    db = tmp_path / "c" / "archive.sqlite3"
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert stat.S_IMODE(db.stat().st_mode) == 0o600


# The archive stays open between its uses, so that none waits for the disk: what is kept is there for every reader at once,
#   it is closed once nobody used it for a while, and a file put in its place is the one used from then on.
def test_the_archive_stays_open_and_follows_its_file(tmp_path):
    a = Archive(tmp_path / "a.sqlite3")
    with a.held() as db:
        a.put(db, ("haskap", "c", "message"), "1", {"content": "first"})
        # (Each write waits until the disk has it.)
        assert db.execute("PRAGMA synchronous").fetchone() == (2,)
    journal = tmp_path / "a.sqlite3-wal"
    # Cut off now, the file and its journal have all that was kept.
    for p in (a.path, journal):
        shutil.copy(p, tmp_path / p.name.replace("a.", "cut."))
    assert _keys(tmp_path / "cut.sqlite3") == ["1"]
    (tmp_path / "cut.sqlite3").unlink()
    a.rest(60)
    assert journal.exists() and _keys(a.path) == ["1"]
    a.rest()
    assert not journal.exists() and _keys(a.path) == ["1"]
    with pytest.raises(sqlite3.OperationalError), a.held() as db:
        a.put(db, ("haskap", "c", "message"), "2", {"content": "not kept"})
        db.execute("no such thing")
    assert _keys(a.path) == ["1"]
    a.forget(("haskap", "c"))
    with a.held() as db:
        assert a.search(db, ("haskap",), None) == []
    assert all(b"first" not in p.read_bytes() for p in tmp_path.iterdir())
    if os.name != "nt":    # (Windows lets no file be removed that is open.)
        for p in tmp_path.iterdir():
            p.unlink()
        Archive(a.path).rest()
        with a.held() as db:
            a.put(db, ("haskap", "c", "message"), "3", {"content": "in the new one"})
        assert _keys(a.path) == ["3"]


# Returns: The keys another reader finds in the archive at ``path``, newest first.
def _keys(path: Path) -> list[str]:
    a = Archive(path)
    with a.held() as db:
        found = [k.key for k in a.search(db, ("haskap",), None)]
    a.rest()
    return found


def test_the_archive_store_is_a_langgraph_store(tmp_path):
    from langgraph.store.base import PutOp

    s = recall.ArchiveStore(tmp_path / "a.sqlite3")
    s.put(("haskap", "c1", "message"), "1", {"content": "Use the lab box for builds", "who": "P"})
    s.put(("haskap", "c1", "run"), "r", {"content": "Run r ended completed", "who": "H"})
    s.put(("haskap", "c2", "message"), "1", {"content": "Builds go on the lab box", "who": "P"})
    assert s.get(("haskap", "c1", "message"), "1").value["who"] == "P"
    got = s.search(("haskap", "c1"), query="lab box builds")
    assert [(i.namespace, i.key) for i in got] == [(("haskap", "c1", "message"), "1")]
    assert got[0].score is not None
    assert len(s.search(("haskap",), query="builds")) == 2
    assert [i.key for i in s.search(("haskap",), query="builds", filter={"who": "P"},
                                    limit=1, offset=1)] == ["1"]
    assert {i.key for i in s.search(("haskap", "c1"))} == {"1", "r"}       # newest first
    assert ("haskap", "c1", "run") in s.list_namespaces(prefix=("haskap",))
    s.batch([PutOp(("haskap", "c1", "run"), "r", None)])
    assert s.get(("haskap", "c1", "run"), "r") is None
    assert s.search(("haskap", "c1"), query="completed") == []
