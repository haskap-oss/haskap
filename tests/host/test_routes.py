# tests/host/test_routes.py
# Purpose: Checks that a routes node runs its routes at the same time (harness.host.routes): each
#   on a copy of its own, their changes brought together in the run's working copy; what one
#   route's failure, pause, question or crash does to the others; that an answer reaches only the
#   step that asked; a conflict settled by an agent, else by the person; and the workflows whose
#   routes are not separate, refused (harness.host.workflow.route_problems).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import threading

import pytest

from harness.host import graph
from harness.host import workflow as hw
from harness.record import events
from harness.runtime import pause_request
from tests.host.host_world import CATALOG, World, _entry, _point, act


# Returns: An entry node that changes the working copy.
def _step(nid: str, entry: str = "coder", **kw) -> dict:
    point = {"coder": "solve", "left": "solve", "right": "solve", "third": "solve",
             "researcher": "report"}[entry]
    return {"id": nid, "type": "entry", "entry": entry, "entry_point": point, "task": nid, **kw}


# Returns: A workflow: a first step, then routes a (left) and b (right) at the same time, then a
#   last step.
def _wf(**route_b) -> dict:
    return {"format": "haskap-host/1", "name": "Two routes", "start": "first", "nodes": [
        _step("first", "researcher"),
        {"id": "both", "type": "routes", "routes": [
            {"id": "a", "title": "API", "start": "a1"},
            {"id": "b", "title": "Page", "start": "b1", **route_b}]},
        _step("a1", "left"), _step("b1", "right"), _step("last", "third"),
        {"id": "blocked", "type": "end", "outcome": "external_blocker", "detail": "stopped"}],
        "edges": [{"from": "first", "to": "both"},
                  {"from": "a1", "to": "join", "when": ["completed"]},
                  {"from": "a1", "to": "blocked"},
                  {"from": "b1", "to": "join", "when": ["completed"]},
                  {"from": "b1", "to": "blocked"},
                  {"from": "both", "to": "last", "when": ["completed"]},
                  {"from": "both", "to": "blocked"},
                  {"from": "last", "to": "end"}]}


@pytest.fixture
def world(tmp_path, monkeypatch):
    for eid in ("left", "right", "third"):
        monkeypatch.setitem(CATALOG, eid, _entry(
            eid, "own-client", _point("solve", ("change", "files", True, ""))))
    return World(tmp_path, monkeypatch)


# Two routes on one machine that has room for one step: the second waits its turn, which is said, and
# both are done.
def test_routes_on_a_full_machine_take_turns(world, monkeypatch):
    from types import SimpleNamespace

    from harness.machines import beside, fit
    from harness.ui import host_runs

    monkeypatch.setattr(fit, "at_start", lambda *a, **kw: "")
    for eid in ("left", "right"):       # (a stand-in entry says no memory of its own)
        monkeypatch.setattr(CATALOG[eid].manifest, "compute", SimpleNamespace(memory_mb=1024), raising=False)
    monkeypatch.setattr(beside, "fit", SimpleNamespace(machine_of=lambda key: {
        "id": key, "kind": "incus", "facts": {"share": {"instances": 1}, "used": {"instances": 0}}}))
    now, most, lock = [0], [0], threading.Lock()

    def one(name):
        def run(n):
            with lock:
                now[0] += 1
                most[0] = max(most[0], now[0])
            threading.Event().wait(0.1)
            with lock:
                now[0] -= 1
            return act(workspace={name: "made\n"})
        return run

    world.script = {"left": one("api.py"), "right": one("page.py")}
    wf = _wf(machine="lab")
    wf["nodes"][1]["routes"][0]["machine"] = "lab"
    status = world.host(wf).start()
    assert status["outcome"] == "completed", status
    assert most[0] == 1
    said = _routes_events(world)
    assert sum(how == "waiting" for _r, how in said) == 1, said
    assert host_runs.event_words({"event": "host_route", "route": "a", "title": "API", "status": "waiting",
                                  "machine": "lab"}) == "API waits for room on lab: other steps are using it."
    assert host_runs._route_states([{"event": "host_route", "node": "n", "route": "a", "status": "waiting"}],
                                   True) == {("n", "a"): "working"}


def _routes_events(w) -> list[tuple[str, str]]:
    return [(e.route, e.status) for e in w.events() if isinstance(e, events.HostRoute)]


# Both routes are running at once: each waits inside its step for the other to have started.
def test_routes_run_at_the_same_time_and_their_work_is_brought_together(world):
    meet = threading.Barrier(2, timeout=20)

    def writes(files):
        def go(_n):
            meet.wait()
            return act(workspace=files)
        return go

    world.script["left"] = writes({"api.py": "api = 1\n"})
    world.script["right"] = writes({"page.html": "<p>page</p>\n"})
    out = world.host(_wf()).start()
    assert (out["status"], out["outcome"]) == ("ended", "completed"), out
    assert (world.workspace / "api.py").read_text() == "api = 1\n"
    assert (world.workspace / "page.html").read_text() == "<p>page</p>\n"
    # Each worked on a copy of its own, and saw nothing of the other's.
    places = {c["entry"]: c["workspace"] for c in world.calls}
    assert len({places["left"], places["right"], world.workspace}) == 3
    assert places["third"] == world.workspace
    assert not places["left"].exists()          # merged: its copy is removed
    assert out["trail"][0] == "first" and out["trail"][-2:] == ["both", "last"]
    assert set(out["trail"][1:3]) == {"a1", "b1"}
    assert _routes_events(world)[-2:] == [("a", "merged"), ("b", "merged")]
    results = world.host(_wf()).results()
    assert results["both"]["routes"]["a"]["files"] == ["api.py"]
    assert results["a1"]["workspace"] == results["last"]["workspace"]


# Two routes that changed different places of one file need no one to settle it.
def test_changes_to_different_places_of_one_file_are_put_together(world):
    lines = [f"line {n}\n" for n in range(20)]
    (world.workspace / "app.py").write_text("".join(lines))
    world.script["left"] = lambda _n: act(workspace={"app.py": "".join(["A\n", *lines[1:]])})
    world.script["right"] = lambda _n: act(workspace={"app.py": "".join([*lines[:-1], "B\n"])})
    out = world.host(_wf()).start()
    assert out["outcome"] == "completed", out
    assert (world.workspace / "app.py").read_text() == "".join(["A\n", *lines[1:-1], "B\n"])
    assert world.ran("claude-code") == 0


def test_a_failed_route_does_not_stop_the_other(world):
    world.script["left"] = lambda _n: act("failed", note="no")
    world.script["right"] = lambda _n: act(workspace={"page.html": "done\n"})
    out = world.host(_wf()).start()
    assert (out["status"], out["outcome"]) == ("ended", "external_blocker"), out
    # What finished is kept, and nothing after the routes ran.
    assert (world.workspace / "page.html").read_text() == "done\n"
    assert world.ran("right") == 1 and world.ran("third") == 0
    both = world.host(_wf()).results()["both"]
    assert both["routes"]["a"]["status"] == "failed" and "API did not finish" in both["detail"]
    assert both["routes"]["b"]["status"] == "completed"


# A conflict: the agent is given the marked file, and what it writes stands.
def test_an_agent_settles_a_conflict(world):
    world.script["left"] = lambda _n: act(workspace={"app.py": "print('left')\n"})
    world.script["right"] = lambda _n: act(workspace={"app.py": "print('right')\n"})
    seen = []

    def settles(_n):
        seen.append((world.workspace / "app.py").read_text())
        return act(workspace={"app.py": "print('left and right')\n"})

    world.script["claude-code"] = settles
    out = world.host(_wf()).start()
    assert out["outcome"] == "completed", out
    assert "<<<<<<< " in seen[0] and "left" in seen[0] and "right" in seen[0]
    assert (world.workspace / "app.py").read_text() == "print('left and right')\n"
    assert ("b", "conflict") in _routes_events(world)


# One the agent leaves is the person's: their note gives it another try, and stopping ends it.
@pytest.mark.parametrize("decision", ["approve", "revise", "reject"])
def test_the_person_decides_a_conflict_the_agent_left(world, decision):
    world.script["left"] = lambda _n: act(workspace={"app.py": "print('left')\n"})
    world.script["right"] = lambda _n: act(workspace={"app.py": "print('right')\n"})
    world.script["claude-code"] = lambda n: act(
        workspace={"app.py": "print('as you said')\n"} if n else {})
    out = world.host(_wf()).start()
    assert (out["status"], out["node"]) == ("waiting", "both"), out
    assert "app.py" in out["question"] and world.ran("claude-code") == 1
    out = world.host(_wf()).resume({"decision": decision, "note": "keep both"})
    text = (world.workspace / "app.py").read_text()
    if decision == "revise":
        assert out["outcome"] == "completed" and text == "print('as you said')\n"
        assert "keep both" in world.calls[-2]["task"]
    elif decision == "approve":
        assert out["outcome"] == "completed" and "<<<<<<< " in text
    else:
        assert out["outcome"] == "external_blocker" and world.ran("third") == 0
    # The routes themselves were not run again.
    assert world.ran("left") == world.ran("right") == 1


def _ask_before(step: str) -> dict:
    return {"kind": "checkpoint", "scope": "step", "step": step,
            "settings": {"question": f"Start {step}?"}, "words": ""}


# Both routes stop to ask. Each answer reaches the step it was given for: the first one's
# approval is never the second's.
def test_an_answer_reaches_only_the_step_that_asked(world):
    mods = (_ask_before("a1"), _ask_before("b1"))
    out = world.host(_wf(), modifiers=mods).start()
    assert (out["status"], out["node"]) == ("waiting", "a1"), out
    out = world.host(_wf(), modifiers=mods).resume({"decision": "approve"})
    assert (out["status"], out["node"]) == ("waiting", "b1"), out
    assert world.ran("left") == 1 and world.ran("right") == 0
    out = world.host(_wf(), modifiers=mods).resume({"decision": "reject"})
    assert out["status"] == "ended" and out["outcome"] == "external_blocker"
    assert world.ran("left") == 1 and world.ran("right") == 0


def test_a_pause_stops_every_route_and_resume_goes_on(world):
    wf = _wf()
    wf["nodes"].append(_step("a2", "left"))
    wf["edges"][1] = {"from": "a1", "to": "a2", "when": ["completed"]}
    wf["edges"].append({"from": "a2", "to": "join"})

    def pauses(n):
        if n == 0:
            pause_request.request_pause(world.run_dir)
        return act(workspace={f"l{n}.txt": "x\n"})

    world.script["left"] = pauses
    out = world.host(wf).start()
    assert (out["status"], out["node"], out["reason"]) == ("paused", "both", "owner"), out
    assert world.ran("left") == 1
    out = world.host(wf).resume()
    assert out["outcome"] == "completed", out
    assert world.ran("left") == 2 and world.ran("right") == 1
    assert (world.workspace / "l1.txt").exists()


# The allowance is used up while both run: the run pauses once, and goes on for both.
def test_a_used_up_allowance_pauses_and_a_raised_one_goes_on(world):
    world.script["left"] = lambda n: act("failed", refused="no money left") if n == 0 else act()
    out = world.host(_wf()).start()
    assert (out["status"], out["reason"]) == ("paused", "budget"), out
    world.raise_allowance(20.0)
    out = world.host(_wf()).resume()
    assert out["outcome"] == "completed", out
    assert world.ran("left") == 2 and world.ran("right") == 1


# A crash in one route: the other finishes, and a resume runs only what had not.
def test_a_crash_resumes_only_the_route_that_crashed(world):
    world.crash["left"] = RuntimeError("the computer went away")
    with pytest.raises(RuntimeError):
        world.host(_wf()).start()
    assert world.ran("right") == 1
    out = world.host(_wf()).resume()
    assert out["outcome"] == "completed", out
    assert world.ran("right") == 1 and world.ran("left") == 1


# Merging cut short after one route: the resume does not merge it twice.
def test_a_merge_cut_short_is_finished(world, monkeypatch):
    from harness.host import route_copies

    world.script["left"] = lambda _n: act(workspace={"l.txt": "l\n"})
    world.script["right"] = lambda _n: act(workspace={"r.txt": "r\n"})
    real, calls = route_copies.Copies._git, []

    def cut(self, repo, ws, *args, **kw):
        if args[0] == "read-tree":
            calls.append(args)
            if len(calls) == 2:
                raise KeyboardInterrupt
        return real(self, repo, ws, *args, **kw)

    monkeypatch.setattr(route_copies.Copies, "_git", cut)
    with pytest.raises(KeyboardInterrupt):
        world.host(_wf()).start()
    out = world.host(_wf()).resume()
    assert out["outcome"] == "completed", out
    assert (world.workspace / "l.txt").exists() and (world.workspace / "r.txt").exists()
    assert world.ran("left") == world.ran("right") == 1


# Sent back, the routes run again as their next visit, on what the first one left.
def test_a_second_round_runs_the_routes_again(world):
    wf = _wf()
    wf["nodes"].append({"id": "you", "type": "person", "question": "Good?", "of": ["a1"]})
    wf["edges"][-1:] = [{"from": "last", "to": "you"},
                        {"from": "you", "to": "end", "when": ["accept"]},
                        {"from": "you", "to": "both", "when": ["revise"], "max": 1},
                        {"from": "you", "to": "blocked"}]
    world.script["left"] = lambda n: act(workspace={"l.txt": f"round {n}\n"})
    assert world.host(wf).start()["status"] == "waiting"
    out = world.host(wf).resume({"decision": "revise", "note": "again"})
    assert out["status"] == "waiting" and world.ran("left") == 2
    assert (world.workspace / "l.txt").read_text() == "round 1\n"
    visits = [(e.node, e.visit) for e in world.events() if isinstance(e, events.HostStep)]
    assert ("a1", 1) in visits and ("a1", 2) in visits


def test_a_route_may_hold_routes_of_its_own(world):
    wf = _wf()
    wf["nodes"] += [_step("b0", "coder"),
                    {"id": "deep", "type": "routes", "routes": [
                        {"id": "x", "start": "b1"}, {"id": "y", "start": "b2"}]},
                    _step("b2", "researcher")]
    wf["nodes"][1]["routes"][1]["start"] = "b0"
    wf["edges"] += [{"from": "b0", "to": "deep"}, {"from": "b2", "to": "join"},
                    {"from": "deep", "to": "join", "when": ["completed"]},
                    {"from": "deep", "to": "blocked"}]
    world.script["right"] = lambda _n: act(workspace={"deep.txt": "d\n"})
    out = world.host(wf).start()
    assert out["outcome"] == "completed", out
    assert (world.workspace / "deep.txt").read_text() == "d\n"
    parsed = hw.parse(wf)
    assert hw.routes_of(parsed)["b2"] == (("both", "b"), ("deep", "y"))


# A route's machine is its steps', and one step's refused requests are never another's.
def test_a_route_names_its_machine_and_refusals_keep_to_their_step(world):
    wf = hw.parse(_wf(machine="vm-1"))
    from harness.host import routes as hr

    run = world.host(_wf()).run
    both = wf.node("both")
    assert [hr._machine(run, r) for r in both.routes] == ["", "vm-1"]
    world.ledger._refused("call-a", "a")
    world.ledger._refused("call-b", "b")
    world.ledger.refusals.append("nobody's")
    assert world.ledger.refused_for("call-b") == ["b", "nobody's"]


def _with(change) -> dict:
    wf = _wf()
    change(wf)
    return wf


# Every workflow whose routes are not separate is refused, in words that say why.
@pytest.mark.parametrize("change, says", [
    (lambda w: w["edges"].__setitem__(3, {"from": "b1", "to": "a1", "when": ["completed"]}),
     "share"),
    (lambda w: w["edges"].__setitem__(1, {"from": "a1", "to": "end", "when": ["completed"]}),
     "a route ends at join"),
    (lambda w: w["edges"].insert(0, {"from": "last", "to": "join", "when": ["failed"]}),
     "is in no route"),
    (lambda w: w["nodes"][3].update(inputs=["a1"]), "runs at the same time"),
    (lambda w: w["edges"].insert(0, {"from": "first", "to": "a1", "when": ["failed"]}),
     "cannot lead into"),
    (lambda w: w["edges"].__setitem__(1, {"from": "a1", "to": "blocked", "when": ["completed"]}),
     "no step of it leads to join"),
    (lambda w: (w["nodes"].append({"id": "you", "type": "person"}),
                w["edges"].__setitem__(1, {"from": "a1", "to": "you", "when": ["completed"]}),
                w["edges"].append({"from": "you", "to": "join"})), "come after the routes join"),
    (lambda w: w.update(start="a1"), "inside a route"),
])
def test_routes_that_are_not_separate_are_refused(change, says):
    with pytest.raises(hw.HostWorkflowError) as e:
        hw.parse(_with(change))
    assert says in str(e.value), str(e.value)


def test_join_is_no_nodes_name():
    assert "join" in hw._RESERVED and graph.ACTIONS.get("routes") is None
