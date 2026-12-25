# tests/custom_entries/test_chat_tool.py
# Purpose: Checks a custom entry as a tool of the agents in a chat (harness.haskap_agents.entry_tools):
#   Haskap and a guest have it do something, in a run of its own through `harness host run`, and are
#   given what it made; what each agent is offered; and what is refused.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import subprocess
import threading
from types import SimpleNamespace

import pytest

from harness.haskap_agents import entry_tools, research
from tests.support import custom_entries_world as world


# A chat about project ``project``, its data under ``home``.
def a_chat(home, project=None):
    root = home / "chats"
    root.mkdir(exist_ok=True)
    return SimpleNamespace(id="p-0123456789abcdef", root=root, doc={}, mu=threading.RLock(),
                           files_place=lambda: root / "c1.files",
                           project=lambda: str(project or ""), add=lambda *a, **k: None,
                           save=lambda: None)


# The window's state, starting real processes; given to the agents' tools for the test.
@pytest.fixture
def window(home, monkeypatch):
    state = SimpleNamespace(host_runs_root=home / "host", popen=subprocess.Popen, host_spawn=None,
                            target_path=lambda: None, config=None, tickets_root=home / "t")
    (home / "host").mkdir()
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(home / "toolchains"))
    monkeypatch.setattr(research.REPORTS, "state", state, raising=False)
    return state


def use(conv, args: dict, **kw) -> tuple[str, bool]:
    (tool,) = entry_tools.specs(conv, "claude-code/claude-sonnet-5", **kw)
    return tool.handler(args)


def test_what_each_agent_is_offered(home, window):
    conv = a_chat(home)
    assert entry_tools.specs(conv, "x/y") == []
    world.put()
    assert entry_tools.specs(conv, "x/y") == []          # (not looked at and approved yet)
    world.usable()
    assert [s.name for s in entry_tools.specs(conv, "x/y")] == ["use_custom_entry"]
    # A saved agent has only what it was given.
    assert entry_tools.specs(conv, "x/y", only=()) == []
    assert len(entry_tools.specs(conv, "x/y", only=("custom-word-count",))) == 1
    said, failed = use(conv, {})
    rows = json.loads(said)
    assert not failed and rows["tools"][0]["tool"] == "word_count" and "maker's text" in rows["note"]
    for args, why in (({"tool": "nope"}, "There is no tool"), ({"run": "host-1"}, "no such run"),
                      ({"tool": "word_count", "on": "project"}, "not about a project"),
                      ({"tool": "word_count", "arguments": {"stray": "1"}}, "takes")):
        said, failed = use(conv, args)
        assert failed and why in said, said


@world.needs_sandbox
def test_an_agent_has_it_do_something_and_gets_what_it_made(home, window, monkeypatch):
    world.usable()
    world.installed("custom-word-count", monkeypatch)
    project = home / "project"
    project.mkdir()
    (project / "notes.md").write_text("one two three four five\n", encoding="utf-8")
    conv = a_chat(home, project)
    said, failed = use(conv, {"tool": "word_count", "arguments": {"task": "Count the words."},
                              "on": "project"})
    assert not failed, said
    assert "What Word count made" in said and "5" in said
    assert "@workspace/made/word-count/" in said
    made = home / "chats"
    assert any(p.is_file() and "word-count" in str(p) for p in made.rglob("*"))
    (run_id,) = conv.doc["tool_runs"]
    kept = json.loads((home / "host" / ".ui" / run_id / "started.json").read_text(encoding="utf-8"))
    assert kept["purpose"] == "agent" and kept["entry"] == "custom-word-count"
    # Asked about again, the run answers the same.
    again, failed = use(conv, {"run": run_id})
    assert not failed and "What Word count made" in again


# A chat's own files, and one it may change: what it changed comes back as files of the chat.
@world.needs_sandbox
def test_it_works_on_the_chats_own_files(home, window, monkeypatch):
    from harness.haskap_agents.workspace import Workspace

    where = world.put()
    world.change(where, "adapter/manifest.yaml", "workspace: ro", "workspace: rw")
    world.change(where, "tool/word_count.py", "    (given.out / \"report.md\")",
                 "    (given.folder / \"seen.txt\").write_text(\"seen\")\n"
                 "    (given.out / \"report.md\")")
    world.usable()
    world.installed("custom-word-count", monkeypatch)
    conv = a_chat(home)
    space = Workspace(conv.id, conv.root)
    space.write("notes/a.md", "one two three\n")
    said, failed = use(conv, {"tool": "word_count", "arguments": {}, "on": "@workspace/notes"})
    assert not failed, said
    assert "3 words" in said and "[changed: seen.txt]\nseen" in said
    assert "seen.txt" in said.split("Its files")[1] and "a.md" not in said.split("Its files")[1]
    said, failed = use(conv, {"tool": "word_count", "arguments": {}, "on": "@workspace/../x"})
    assert failed and "outside your workspace" in said
