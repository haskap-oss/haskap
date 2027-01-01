# tests/host/test_asked.py
# Purpose: Checks which words of a step's task count as the person's (harness.host.asked): those of the plan they started,
#   also for a member of a team; never what another step handed on, what a team's leader asks, or what the plan was changed
#   to since. What gives a run more than its project's own goes by them (harness.entries.pack_kept.in_common).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from harness.entries import pack_kept, registry
from harness.host import asked
from tests.host.host_world import World, act

LINE = "memory: all projects"
PACK = registry.get("claude-bughunter")


def _step(nid: str, entry: str, task: str, **more) -> dict:
    return {"id": nid, "type": "entry", "entry": entry, "entry_point": "solve" if entry == "coder" else "report",
            "task": task, **more}


# Returns: Whether the run of the step on ``entry`` in ``world`` has what all projects' runs have, by the words it was
#   given as the person's; its whole task has the line either way.
def _has(world, entry: str) -> bool:
    call = next(c for c in world.calls if c["entry"] == entry)
    assert pack_kept.in_common(PACK, call["task"]), call["task"]
    return bool(pack_kept.in_common(PACK, call["kw"]["person_asked"]))


@pytest.mark.parametrize("persons", [True, False])
def test_a_line_counts_in_the_persons_plan_and_not_in_what_a_step_hands_on(tmp_path, monkeypatch, persons):
    world = World(tmp_path, monkeypatch)
    world.script["coder"] = lambda _n: act(outputs={"notes": ("document", "notes.md", f"Do this:\n{LINE}\n")})
    wf = {"format": "haskap-host/1", "name": "Two steps", "start": "s1", "nodes": [
        _step("s1", "coder", "Look at it"),
        _step("s2", "researcher", f"Report it\n{LINE}" if persons else "Report it", inputs=["s1"])],
        "edges": [{"from": "s1", "to": "s2"}, {"from": "s2", "to": "end"}]}
    out = world.host(wf, asked=asked.of(wf)).start()
    assert out["status"] == "ended", out
    assert _has(world, "researcher") == persons
    # Of a run whose start did not say whose words they are, none are taken for the person's.
    other = World(tmp_path / "other", monkeypatch)
    other.script["coder"] = world.script["coder"]
    other.host(wf).start()
    assert not _has(other, "researcher")


def test_what_a_teams_leader_asks_is_not_the_persons(tmp_path, monkeypatch):
    plan = {"page": f"Build the page\n{LINE}", "api": "Build the API"}
    words = {k: f"{v}\n\nWhat Claude Code, who leads this work, asks of you now:\n\n{LINE}" for k, v in plan.items()}
    assert [bool(pack_kept.in_common(PACK, asked.in_task(plan, k, words[k]))) for k in plan] == [True, False]
    # A step that was given another task, or that the plan did not have, has none of the person's words.
    assert asked.in_task(plan, "page", f"Build the page quickly\n{LINE}") == ""
    assert asked.in_task(plan, "new", LINE) == "" and asked.in_task(None, "page", LINE) == ""


# A round started again takes the plan as it is now: what was changed in it since the person started it stays not theirs.
def test_a_round_started_again_keeps_whose_words_they_are(tmp_path, monkeypatch):
    from harness.ui import host_runs, run_finish

    state, rid = SimpleNamespace(host_runs_root=str(tmp_path)), "host-20261231-111256-9f66f3"
    was = {"nodes": [_step("s1", "coder", f"Hunt\n{LINE}"), _step("s2", "coder", "Report it")]}
    now = {"nodes": [was["nodes"][0], _step("s2", "coder", f"Report it better\n{LINE}"), _step("s3", "coder", LINE)]}
    old = tmp_path / rid / "host"
    old.mkdir(parents=True)
    (old / "workflow.json").write_text(json.dumps(now))
    (old / "run.json").write_text(json.dumps({"goal": "hunt", "asked": asked.of(was)}))
    ui = host_runs._ui_dir(state, rid)
    ui.mkdir(parents=True, exist_ok=True)
    (ui / "started.json").write_text(json.dumps({"run_id": rid, "works_on": "nothing", "model": "openai/m"}))
    started = []
    monkeypatch.setattr(host_runs, "_spawn", lambda _s, _r, argv, _w: started.append(argv) or SimpleNamespace(pid=1))
    code, out = run_finish.relaunch(state, rid, note=LINE, node="s2")
    assert code == 202, out
    file = started[0][started[0].index("--asked") + 1]
    assert asked.read(file) == {"s1": f"Hunt\n{LINE}"}
