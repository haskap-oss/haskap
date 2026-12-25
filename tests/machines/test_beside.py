# tests/machines/test_beside.py
# Purpose: Routes of a plan on machines (harness.machines.beside): one this PC has no memory for beside
#   the others goes to the machine added that has the most room for it, never one that is full, does
#   not fit or was named by nobody; a route the person or Haskap placed stays; the plan card's
#   choices, with why a machine is not one; the person moving a route, kept in the plan's next
#   version; the graph naming the machine; and steps on one machine waiting their turn there.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest

from harness.haskap_agents import planner
from harness.machines import beside, registry
from harness.ui import plan_graph
from tests.haskap_agents.test_haskap_agents import CLAUDE, TASK, opener
from tests.machines.test_machine_fit import (  # noqa: F401 - the fixtures
    _add,
    _own_settings,
    _planning,
)

GB = 1024


# Returns: A plan of a first step and then one route for each of ``names`` (a step of ``entry``).
def _plan(*names, entry="codex", **more):
    return [{"n": 1, "entry": entry, "entry_point": "change", "does": "Begin", "uses": []},
            *({"n": k, "entry": entry, "entry_point": "change", "does": n, "uses": [], "route": n, **more}
              for k, n in enumerate(names, 2))]


# Gives every entry a step of ``gb`` GB.
@pytest.fixture
def steps_of(monkeypatch):
    def set_to(gb):
        monkeypatch.setattr(beside, "_needs", lambda s, connection: {
            "entry": s["entry"], "memory_mb": gb * GB, "gpu": "none", "platforms": ()})
    return set_to


def _where(plan):
    return [s.get("machine", "") for s in plan]


def test_routes_this_pc_has_no_memory_for_go_to_the_machine_with_the_most_room(steps_of):
    steps_of(5)
    plan = _plan("A", "B", "C", "D", "E")
    assert beside.assign(planner._side_by_side(plan)) == [], "no machine is added"
    # 16 GB here, three quarters of it for steps: two of 5 GB. 11 GB free there: two with their
    # instances; the other machine has less free, and one is off.
    _add("m-big", "big-box", share={"memory_mb": 12 * GB, "instances": 4},
         used={"memory_mb": 0, "instances": 0})
    _add("m-small", "small-box", share={"memory_mb": 12 * GB, "instances": 4},
         used={"memory_mb": 8 * GB, "instances": 1})
    _add("m-off", "off-box")
    registry.update("m-off", lambda m: m.update(state="unreachable"))
    moved = beside.assign(planner._side_by_side(plan))
    assert _where(plan) == ["", "", "", "m-big", "m-big", ""], "the last fits nowhere and stays here"
    assert moved[0] == {"route": "C", "machine": "m-big", "label": "big-box"}
    assert plan[3]["placed_by"] == "haskap" and plan[3]["machine_label"] == "big-box"
    # Steps one after another need no more room than one.
    steps_of(11)
    one = [{**s, "route": ""} for s in _plan("A", "B", "C")]
    assert beside.assign(planner._side_by_side(one)) == [] and _where(one) == [""] * 4


def test_a_route_placed_already_counts_and_stays(steps_of):
    steps_of(5)
    _add("m-big", "big-box", share={"memory_mb": 12 * GB, "instances": 1},
         used={"memory_mb": 0, "instances": 0})
    plan = _plan("A", "B", "C")
    plan[1].update(machine="m-big", machine_label="big-box")
    assert beside.assign(planner._side_by_side(plan)) == []
    assert _where(plan) == ["", "m-big", "", ""]
    plan = _plan("A", "B", "C", "D")
    plan[1].update(machine="m-big", machine_label="big-box")
    beside.assign(planner._side_by_side(plan))
    assert _where(plan) == ["", "m-big", "", "", ""], "it takes one instance, which A has"


def test_the_choices_say_why_a_machine_is_not_one(steps_of):
    steps_of(8)
    assert beside.choices(_plan("A")[:1]) == []
    _add("m-big", "big-box")
    _add("m-low", "low-box", share={"memory_mb": 4 * GB})
    got = beside.choices(_plan("A")[:1])
    assert [(c["id"], c["name"], c["fits"], c["lacks"]) for c in got] == [
        ("local", "This PC", True, []), ("m-big", "big-box", True, []), ("m-low", "low-box", False, ["memory"])]
    assert "low-box's limit for Haskap is 4 GB" in got[2]["why"]


# The person moves a route on the plan card: its steps, the workflow and the graph follow, the version
# stays, and the next version of the plan keeps the route there.
def test_a_route_is_moved_and_stays_there_in_the_next_version(tmp_path, _planning):  # noqa: F811
    _add("m-big", "big-box")
    _add("m-low", "low-box", share={"memory_mb": GB})
    # Returns: a proposal of a plan with routes Page (two steps) and API.
    def task(goal):
        step = {"entry": "claude-code", "entry_point": "change", "does": "Do it", "minutes": 5}
        return {**TASK, "goal": goal, "alternatives": [], "plan": [
            {**step, "route": "Page"}, {**step, "route": "Page"}, {**step, "route": "API"}]}

    op, made = opener([[("call", "propose_task", task("One")), ("text", "A plan.")],
                       [("call", "propose_task", task("Two")), ("text", "Another.")]])
    cid = planner.start("Build it", CLAUDE, root=tmp_path, opener=op)["id"]
    assert not made[0].results[0]["isError"], made[0].results
    v = planner.move_step(cid, 1, 2, "m-big", root=tmp_path)
    assert _where(v["plan"]) == ["m-big", "m-big", ""] and v["task"]["version"] == 1
    assert [m["settings"]["machine"] for m in planner.modifiers_of(v) if m["kind"] == "machine"] == ["m-big"] * 2
    fork = next(n for n in v["workflow"]["nodes"] if n["type"] == "routes")
    assert [r.get("machine") for r in fork["routes"]] == ["m-big", None]
    drawn = next(i for i in plan_graph.of_workflow(v["workflow"])["flow"] if "fork" in i)
    assert [p["machine"] for p in drawn["parts"]] == ["big-box", ""]
    for args, why in (((2, 2, "m-big"), "no longer the current one"), ((1, 9, "m-big"), "no step 9"),
                      ((1, 3, "m-low"), "cannot run on low-box"), ((1, 3, "gone"), "no longer one of yours")):
        with pytest.raises(planner.AgentError, match=why):
            planner.move_step(cid, *args, root=tmp_path)
    v = planner.say(cid, "Change the goal", root=tmp_path, opener=op)
    assert v["task"]["version"] == 2 and _where(v["plan"]) == ["m-big", "m-big", ""], v["plan"]
    v = planner.move_step(cid, 2, 1, "local", root=tmp_path)
    assert _where(v["plan"]) == ["local", "local", ""] and planner.chips_of(v) == planner.chips_of(
        {**v, "plan": [{**s, "machine": ""} for s in v["plan"]]}), "this PC is no machine to name"


def test_steps_on_one_machine_wait_until_there_is_room():
    _add("m-big", "big-box", share={"memory_mb": 10 * GB, "instances": 8},
         used={"memory_mb": 0, "instances": 0})
    m = SimpleNamespace(compute=SimpleNamespace(memory_mb=4 * GB))
    now, most, waited, lock = 0, 0, [], threading.Lock()

    def step():
        nonlocal now, most
        with beside.turn("m-big", m, lambda: waited.append(1)):
            with lock:
                now += 1
                most = max(most, now)
            time.sleep(0.05)
            with lock:
                now -= 1

    ts = [threading.Thread(target=step) for _ in range(6)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(20)
    assert most == 2 and waited and beside._HELD == {}
    # One too large for the machine, alone there, is fit.at_start's to refuse, and never waits for ever.
    with beside.turn("m-big", SimpleNamespace(compute=SimpleNamespace(memory_mb=64 * GB))):
        pass
