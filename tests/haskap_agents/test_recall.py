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
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from harness.haskap_agents import conversation, langmem_work, ledger, planner, recall
from tests.support.memory_standin import MemoryStandin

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
