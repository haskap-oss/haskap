# tests/custom_entries/test_agent_tools.py
# Purpose: Checks a custom entry as an agent's tool: a saved agent that was given one calls it while
#   it does a step, through the MCP server in its jail (adapters/_shared/injail/haskap_tools_mcp.py)
#   and the run's socket, and the entry really runs in a sandbox of its own on the agent's working
#   copy; and what an agent may be given.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from adapters._shared import ask_tool
from harness.catalog import custom
from harness.custom_entries import tools
from harness.entries import ask_person
from harness.entries.run import EntryRefused, run_entry
from tests.entries.test_links_turned import Place
from tests.support import custom_entries_world as world

LEFT = "Leave the working copy as it is."


# Calls ``name`` with ``args`` as the agent whose run was given ``kw``, over MCP as its host does.
# Returns: (the tools it was offered, the answer's text, whether it is an error).
def called(kw: dict, name: str, args: dict) -> tuple[list[dict], str, bool]:
    with ask_person.serve(Path(kw["scratch"]), tools=kw["tools"].handle) as service:
        ask = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
               {"jsonrpc": "2.0", "method": "notifications/initialized"},
               {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
               {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                "params": {"name": name, "arguments": args}}]
        p = subprocess.Popen([sys.executable, "-I", str(ask_tool.TOOLS_SCRIPT)], text=True,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             env={**os.environ, ask_person.SOCKET_ENV: str(service.path)})
        p.stdin.write("".join(json.dumps(m) + "\n" for m in ask))
        p.stdin.flush()
        got = {}
        while len(got) < 3:
            row = json.loads(p.stdout.readline())
            got[row["id"]] = row["result"]
        p.stdin.close()
        p.wait(10)
    row = got[3]
    return got[2]["tools"], row["content"][0]["text"], row["isError"]


# A saved agent with ``entries`` as its tools, and the workflow whose one step it does.
def agent_step(entries: list[str], *caps: str) -> dict:
    a = custom.create({"name": "Counter", "purpose": "Counts words.", "instructions": "Count.",
                       "capabilities": list(caps) or ["read_files"], "tools": entries})
    return {"format": "haskap-host/1", "name": "t", "start": "count", "nodes": [
        {"id": "count", "type": "agent", "agent": "claude-code", "task": "Count the words.",
         "workspace": "shared", "saved_agent": {"id": a.id, "version": a.version, "name": a.name}}],
        "edges": [{"from": "count", "to": "end"}]}


def test_what_an_agent_may_be_given(home):
    world.put()
    fields = {"name": "Counter", "purpose": "Counts.", "instructions": "Count."}
    for entry, why in (("custom-word-count", "no such custom entry"), ("vale", "no such custom")):
        with pytest.raises(custom.AgentRefused, match=why):
            custom.create({**fields, "tools": [entry]})
    world.usable()
    a = custom.create({**fields, "tools": ["custom-word-count"]})
    assert a.tools == ("custom-word-count",)
    # Another person's Haskap has no such entry: the agent comes without it, and that is said.
    sent = custom.export_agent(a.id)
    from harness.custom_entries import store

    store.remove("word-count")
    got = custom.parse_import({**sent, "agent": {**sent["agent"], "name": "Another"}})
    assert got["ok"] and got["agent"]["tools"] == []
    assert "custom entry custom-word-count" in got["left_out"][0]


@world.needs_sandbox
def test_a_saved_agent_calls_its_tool_while_it_works(home, monkeypatch):
    world.usable()
    world.installed("custom-word-count", monkeypatch)
    repo = home / "project"
    repo.mkdir()
    (repo / "notes.md").write_text("one two three four\n", encoding="utf-8")
    seen = []

    def turn(kw):
        name = kw["tools"].names[0]
        (Path(kw["workspace"]) / "notes.md").write_text("only two\n", encoding="utf-8")
        seen.append(called(kw, name, {"task": "Count it.", "save_to": "reports"}))
        seen.append(called(kw, name, {"nonsense": "x"}))
        # What the agent planted where its tool's files go is never written through.
        there = Path(kw["workspace"]) / "sly"
        there.mkdir()
        for f in (Path(kw["workspace"]) / "reports").iterdir():
            (there / f.name).symlink_to(home / "outside.txt")
        seen.append(called(kw, name, {"task": "Count it.", "save_to": "sly"}))
        seen.append(called(kw, name, {"task": "Count it.", "save_to": "../out"}))
        out = Path(kw["outputs_dir"])
        out.mkdir(parents=True, exist_ok=True)

    (home / "outside.txt").write_text("mine\n", encoding="utf-8")
    world.scripted_agent(monkeypatch, turn, whole=True)
    code, run = world.host_run(home / "host", agent_step(["custom-word-count"], "read_files",
                                                         "edit_files"), repo)
    assert code == 0
    offered, text, failed = seen[0]
    assert [t["name"] for t in offered] == ["word_count"] and "save_to" in str(offered[0])
    assert not failed and "What Word count made" in text and "2" in text, text
    assert "Its files are in reports/." in text
    assert seen[1][2] and "takes" in seen[1][1]
    assert not seen[2][2] and (home / "outside.txt").read_text(encoding="utf-8") == "mine\n"
    assert seen[3][2] and "not in the working copy" in seen[3][1]
    # It is in the run's record as what it is: a run of the entry, in a sandbox of its own.
    events = "".join(p.read_text(encoding="utf-8") for p in run.rglob("*.jsonl"))
    assert '"custom-word-count"' in events and "count-tool-1" in events


# An agent on a machine, or in this computer's Linux VM, works on a copy of the project, which is put back once its step is over.
# What a tool of its put in the project meanwhile is there then, and so is what the agent did; and the tool says where it is.
@world.needs_sandbox
@pytest.mark.parametrize("how", ["project", "vm"])
def test_what_its_tool_makes_while_it_is_away_is_kept(home, tmp_path, monkeypatch, how):
    where = world.put()
    world.change(where, "adapter/manifest.yaml", "workspace: ro", "workspace: rw")
    world.change(where, "tool/word_count.py", "    return 0\n",
                 "    (given.folder / 'counted.txt').write_text(str(found['words']))\n    return 0\n")
    world.usable()
    world.installed("custom-word-count", monkeypatch)
    repo, seen = home / "project", {}
    repo.mkdir()
    (repo / "notes.md").write_text("one two three four\n", encoding="utf-8")

    def turn(kw):
        ws = Path(kw["workspace"])
        (tmp_path / "away").mkdir()
        place = Place(tmp_path / "away", how)
        place.here = place.vm._project = ws
        place.vm.places = [ws]
        kw["tools"].away = True

        def agent(there):
            (there / "notes.md").write_text("only two\n", encoding="utf-8")
            (there / "mine.txt").write_text("the agent's\n", encoding="utf-8")
        place.run(agent, lambda _ws: seen.update(said=called(kw, kw["tools"].names[0], {"task": "Count it.", "save_to": "reports"})))
        seen["files"] = {p.relative_to(ws).as_posix(): p.read_text(encoding="utf-8")
                         for p in ws.rglob("*") if p.is_file() and ".git" not in p.parts}
        Path(kw["outputs_dir"]).mkdir(parents=True, exist_ok=True)

    world.scripted_agent(monkeypatch, turn, whole=True)
    code, _run = world.host_run(home / "host", agent_step(["custom-word-count"], "read_files", "edit_files"), repo)
    assert code == 0
    _, text, failed = seen["said"]
    assert not failed and "Its files are in reports/ of the project, where they come into view once this step is over" in text
    assert "what it changed in them comes into view once this step is over" in text
    files = seen["files"]
    assert "4 words" in files.pop("reports/report.md") and '"words": 4' in files.pop("reports/words.json")
    assert files == {"notes.md": "only two\n", "mine.txt": "the agent's\n", "counted.txt": "4"}


# Whether an agent is away is known to its tools; one that leads a team never is: its members' work is merged into its working
# copy while it works.
@pytest.mark.parametrize("away", [{"machine": "lab"}, {"_vm": object()}])
def test_a_team_leader_is_never_away(tmp_path, away):
    kw = {"proxy_state": None, "proxy_port": 0, "provider": "", "workspace": tmp_path, "outputs_dir": tmp_path,
          "scratch": tmp_path, "inputs": {}, "connection": "", "model": "", "checker": None, "broker_path": ""}
    with pytest.raises(EntryRefused, match="leads a team, so it has to run on this computer itself"):
        run_entry("claude-code", "solve", team=lambda *_a: {}, **kw, **away)
    given = SimpleNamespace(away=False)
    with pytest.raises(EntryRefused, match="no catalog entry"):
        run_entry("no-such-entry", "solve", tools=given, **kw, **away)
    assert given.away


@world.needs_sandbox
def test_an_entry_that_is_gone_stops_the_step_and_says_so(home, monkeypatch):
    from harness.custom_entries import store

    world.usable()
    step = agent_step(["custom-word-count"])
    store.remove("word-count")
    world.scripted_agent(monkeypatch)
    code, run = world.host_run(home / "host", step, "")
    assert code != 0
    said = "".join(p.read_text(encoding="utf-8") for p in run.rglob("*.jsonl"))
    assert "Counter cannot be used" in said and "no such custom entry" in said


def test_a_tool_says_what_it_takes(home):
    world.usable()
    from harness.custom_entries import registry

    t = tools.of(registry.get("custom-word-count"))
    assert [(x.name, x.point) for x in t] == [("word_count", t[0].point)]
    assert set(t[0].schema["properties"]) >= {"task"}


# Haskap proposes an agent with one of the person's entries as its tool: it is on the card and in the
# agent's details with who made it, kept by an edit that does not name it, and refused when it is none.
def test_haskap_proposes_an_agent_with_its_tool(home):
    from harness.haskap_agents import planner
    from harness.ui import agent_details, agents_page

    world.usable(origin="made")
    conv = object.__new__(planner.Planner)
    conv.doc, conv.mu, conv.root = {"id": "p-0123456789abcdef"}, threading.RLock(), home
    ask = {"name": "Counter", "purpose": "Counts words.", "instructions": "Count.",
           "capabilities": ["read_files"], "tools": ["custom-word-count"]}
    said, failed = planner.Planner.propose_agent(conv, {**ask, "tools": ["custom-nope"]})
    assert failed and "no such custom entry" in said
    said, failed = planner.Planner.propose_agent(conv, ask)
    assert not failed, said
    card = conv.doc["agent"]
    assert card["tools"][-1]["label"] == "Word count (custom, made by you)"
    d = agent_details.of_proposal(card)
    assert d["tools"][-1] == "Word count (custom, made by you)"
    assert any("What it was given of yours" in t for t in d["can_touch"])
    a = custom.create(card["fields"])
    assert "Word count (custom, made by you)" in agents_page._custom_runs(a)[0]["detail"]
    conv.doc["edits_agent"] = {"id": a.id, "version": 1, "fields": {"tools": list(a.tools)}}
    ask.pop("tools")
    said, failed = planner.Planner.propose_agent(conv, ask)
    assert not failed and conv.doc["agent"]["fields"]["tools"] == ["custom-word-count"]
