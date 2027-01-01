# tests/entries/test_jcode_own_runs.py
# Purpose: Tests what jcode remembers between runs (adapters/jcode_adapter/own_runs.py): of the person,
#   in every project; of a project, in that project's runs alone, each in a working copy of its own; what
#   it forgets; two runs at once; a run that never said it ended; and what was remembered while every
#   project's was in one folder. Its sessions: tests/entries/test_projects_apart.py.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
from pathlib import Path

import pytest

from adapters._shared import own_sessions
from adapters.jcode_adapter import own_runs
from harness.entries import project_names
from tests.support import agent_runs, jcode_world

ONE, TWO = "one-00000000000000000001", "two-00000000000000000002"


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    agent_runs.homes_in(tmp_path / "homes", monkeypatch)


def _at(tmp_path: Path, project: str, folder: str = "ws") -> own_sessions.Place:
    return own_sessions.Place("jcode", tmp_path / folder, project)


# Returns: What jcode keeps of the memories ``words`` ({id: what it says}).
def _graph(words: dict[str, str]) -> dict:
    return {"graph_version": 2, "memories": {k: {"id": k, "content": v, "access_count": 0}
                                             for k, v in words.items()},
            "edges": {"m": [{"target": k, "kind": "has_tag"} for k in words]}}


def _said(doc: dict) -> dict[str, str]:
    return {k: m["content"] for k, m in doc.get("memories", {}).items()}


# The names jcode v1.11.7 itself gave what it remembered in these two folders.
def test_a_memorys_name_is_jcodes_own():
    at = "/tmp/claude-1000/s/935550043658/scratchpad/m/jc/ws"
    assert [own_runs.memory_name(at + x) for x in "ab"] == ["0374866422b1eb9e", "ce6ab97839dc4528"]


# What two runs at once added, changed and forgot is all there after both, in either order.
@pytest.mark.parametrize("first", [0, 1])
def test_what_each_of_two_runs_changed_is_kept(tmp_path, first):
    at = _at(tmp_path, ONE)
    at.home.mkdir(parents=True, exist_ok=True)
    person = at.home / "jcode" / "memory" / "global.json"
    person.parent.mkdir(parents=True)
    person.write_text(json.dumps(_graph({"old": "tea", "gone": "x", "same": "y"})))
    runs = [own_runs.begin(at, tmp_path) for _ in range(2)]
    a, b = (json.loads((r / "global.json").read_text()) for r in runs)
    del a["memories"]["gone"]
    a["edges"]["m"] = [x for x in a["edges"]["m"] if x["target"] != "gone"] + [{"target": "a", "kind": "k"}]
    a["memories"]["a"] = {"id": "a", "content": "from a", "access_count": 0}
    b["memories"]["old"]["content"] = "coffee"
    b["memories"]["b"] = {"id": "b", "content": "from b", "access_count": 0}
    b["edges"]["m"].append({"target": "b", "kind": "k"})
    for r, doc in zip(runs, (a, b), strict=True):
        (r / "global.json").write_text(json.dumps(doc))
    for r in (runs[first], runs[1 - first]):
        own_runs.settle(at, r.name)
        assert not r.exists()
    got = json.loads(person.read_text())
    assert _said(got) == {"old": "coffee", "same": "y", "a": "from a", "b": "from b"}
    assert sorted(x["target"] for x in got["edges"]["m"]) == ["a", "b", "old", "same"]


# A run Haskap never saw the end of (its folder is gone) is taken over at the next one's start; one that
# broke its file, or took it away, forgets nothing.
def test_a_run_that_never_ended_and_one_that_broke_its_memory(tmp_path):
    at = _at(tmp_path, ONE)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    run = own_runs.begin(at, scratch)
    name = f"projects/{own_runs.memory_name(str(at.workspace))}.json"
    (run / name).write_text(json.dumps(_graph({"a": "blue"})))
    # (It is still at work.)
    assert not (own_runs.begin(at, tmp_path) / name).exists() and run.is_dir()
    scratch.rmdir()
    # In another working copy it has the name of that one.
    later = _at(tmp_path, ONE, "other")
    run = own_runs.begin(later, tmp_path)
    here = run / f"projects/{own_runs.memory_name(str(later.workspace))}.json"
    assert _said(json.loads(here.read_text())) == {"a": "blue"}
    here.write_text("{")
    own_runs.settle(later, run.name)
    run = own_runs.begin(later, tmp_path)
    (run / here.name).unlink(missing_ok=True)
    (run / "projects").rename(run / "p")
    (run / "projects").symlink_to("/etc")
    own_runs.settle(later, run.name)
    assert _said(own_runs._doc(own_sessions.own_folder(at), own_runs.MEMORY)) == {"a": "blue"}
    assert _said(own_runs._doc(own_sessions.own_folder(_at(tmp_path, TWO)), own_runs.MEMORY)) == {}


# What was remembered of a project's working copies while all was in one folder is the project's, of all
# of them; it stays where it was.
def test_what_was_remembered_together_is_found_by_its_project(tmp_path, monkeypatch):
    copies = {ONE: ["a", "b"], TWO: ["c"]}
    monkeypatch.setattr(project_names, "before", lambda _name: ())
    home = _at(tmp_path, ONE).home / "jcode"
    (home / "memory" / "projects").mkdir(parents=True)
    (home / "sessions" / "edit-stats").mkdir(parents=True)
    for c in "abc":
        ws = str(tmp_path / c)
        (home / "sessions" / f"session_{c}.json").write_text(json.dumps({"working_dir": ws}))
        (home / "sessions" / "edit-stats" / f"session_{c}.json").write_text("{}")
        (home / "memory" / "projects" / f"{own_runs.memory_name(ws)}.json").write_text(
            json.dumps(_graph({c: f"of {c}"})))
    before = {p: p.read_bytes() for p in home.rglob("*") if p.is_file()}
    for project, names in copies.items():
        at = own_sessions.Place("jcode", tmp_path / "ws", project,
                                tuple(project_names.of(tmp_path / c) for c in names))
        mine = own_runs.own(at)
        assert sorted(p.name for p in (mine / "jcode" / "sessions").glob("*.json")) == [
            f"session_{c}.json" for c in names]
        assert _said(own_runs._doc(mine, own_runs.MEMORY)) == {c: f"of {c}" for c in names}
    assert {p: p.read_bytes() for p in before} == before


# With jcode's own program: what one run remembers of the project the next one on it knows, in another
# working copy, and no other project's does; what it remembers of the person all know; and a run cannot
# write in what another is given.
@pytest.mark.skipif(not jcode_world.ready(), reason=jcode_world.MISSING)
def test_jcode_remembers_a_project_in_its_next_run_and_in_no_others(tmp_path):
    def go(folder: str, project: str, *steps) -> str:
        jcode_world.ScriptedModel.scripts = {"": [*steps, ("text", "Fine.")]}
        (tmp_path / folder).mkdir()
        out = jcode_world.run(tmp_path / folder, "Go.\n", project=project)
        assert out.status == "completed", out
        return jcode_world.results(jcode_world.ScriptedModel.seen[-1]["body"])[-1]

    def remember(words: str, scope: str) -> tuple:
        return "memory", {"action": "remember", "content": words, "category": "fact", "scope": scope}

    listed = ("memory", {"action": "list", "scope": "all"})
    go("a", ONE, remember("the door is blue", "project"), remember("likes tea", "global"))
    said = go("b", ONE, listed)
    assert "the door is blue" in said and "likes tea" in said
    said = go("c", TWO, ("bash", {"command": f"w=bl; grep -rl ${{w}}ue {tmp_path}/homes; true", "intent": "x"}))
    assert "homes/" not in said, said
    said = go("d", TWO, remember("the roof is red", "project"), listed)
    assert "likes tea" in said and "blue" not in said and "red" in said
    said = go("e", ONE, listed)
    assert "red" not in said and "blue" in said
