# tests/host/test_step_time.py
# Purpose: Checks how long steps take (harness.host.step_time): Haskap's estimate of a step corrected
#   by how long the person's earlier steps really took, what an entry point usually takes without one, a
#   workflow whose routes run at the same time, and what is left of a run; a plan with a long step sent
#   back to be split unless it says why it stays whole (harness.haskap_agents.planner.long_steps); and a
#   step split into routes part way through a run (harness.host.replan).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from harness.haskap_agents import planner
from harness.host import cli, replan, step_time
from harness.host import workflow as hw
from tests.host.host_world import act
from tests.host.test_host_routes import world  # noqa: F401 - the fixture
from tests.host.test_replan import (
    NODE,
    ONE,
    PLAN,
    TASK,
    THREE,
    TWO,
    _node,
    _order,
    _replan,
)

T0 = datetime(2026, 12, 1, tzinfo=UTC)


# Writes a past run ``name`` under ``root`` whose steps took ``rows`` ([(entry, minutes expected or
#   None, minutes taken)]), one after another.
def _past(root, name: str, rows) -> None:
    folder, at, audit, nodes = root / name, T0, [], []
    for k, (entry, guess, took) in enumerate(rows, 1):
        nodes.append({"id": f"s{k}", "type": "entry", "entry": entry, "entry_point": "change",
                      **({"minutes": guess} if guess else {})})
        audit.append({"event": "adapter_started", "state": f"s{k}", "ts": at.isoformat(),
                      "entry_id": entry, "entry_point": "change", "model": "claude-code/x"})
        at += timedelta(minutes=took)
        audit.append({"event": "adapter_finished", "state": f"s{k}", "ts": at.isoformat(),
                      "status": "completed"})
    (folder / "host").mkdir(parents=True)
    (folder / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in audit), encoding="utf-8")
    (folder / "host" / "workflow.json").write_text(json.dumps({"nodes": nodes}), encoding="utf-8")


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "runs_root", lambda given="": tmp_path / "runs")
    (tmp_path / "runs").mkdir()
    return tmp_path / "runs"


# Returns: expected() of an entry's step, read afresh.
def _expected(root, entry="codex", minutes=None, skip=""):
    step_time._PAST.clear()
    return step_time.expected(root, skip, entry, "change", "claude-code/x", minutes)


def test_an_estimate_is_corrected_by_what_the_steps_before_it_took(root):
    assert _expected(root, minutes=20) == {"seconds": 1200.0, "basis": "Haskap's estimate", "runs": 0}
    # Two of them say nothing yet; three do: each took twice what was expected.
    _past(root, "a", [("codex", 10, 20), ("codex", 5, 10)])
    assert _expected(root, minutes=20)["runs"] == 0
    _past(root, "b", [("codex", 30, 60), ("claude-code", 10, 5)])
    assert _expected(root, minutes=20) == {"seconds": 2400.0, "basis": "Haskap's estimate", "runs": 3}
    # A run's own steps never correct it; another entry's are used only once there are enough of any.
    assert _expected(root, minutes=20, skip="b")["runs"] == 0
    assert _expected(root, "claude-code", 20)["runs"] == 0
    _past(root, "c", [("codex", 10, 20), ("codex", 10, 20)])
    assert _expected(root, "claude-code", 20) == {"seconds": 2400.0, "basis": "Haskap's estimate", "runs": 6}
    # Without an estimate: what it usually took. Never heard of: nothing.
    assert _expected(root)["basis"] == "your runs" and _expected(root)["seconds"] == 1200.0
    assert _expected(root, "trivy") is None


def test_one_step_wildly_off_does_not_run_away_with_the_rest(root):
    _past(root, "a", [("codex", 1, 100), ("codex", 1, 100), ("codex", 1, 100)])
    assert _expected(root, minutes=10)["seconds"] == 10 * 60 * step_time.PACE_BOUNDS[1]


# The routes' plan: a step, two routes beside each other (one of two steps), a step.
def _routed(*minutes):
    said = [{"n": 1}, {"n": 2, "route": "Page"}, {"n": 3, "route": "Page"}, {"n": 4, "route": "API"}, {"n": 5}]
    return planner.plan_to_workflow(TASK, [{**s, "entry": "codex", "entry_point": "change", "does": "Do it",
                                            "uses": [], **({"minutes": m} if m else {})}
                                           for s, m in zip(said, minutes, strict=True)])


def test_routes_take_as_long_as_the_longest_of_them(root):
    got = step_time.of_workflow(_routed(5, 10, 10, 25, 5), root)
    assert (got["seconds"], got["in_a_row"], got["unknown"]) == (35 * 60, 55 * 60, 0)
    assert got["steps"]["s4-codex"]["seconds"] == 1500
    assert step_time.of_workflow(_routed(5, None, 10, 25, 5), root)["unknown"] == 1
    assert step_time.of_workflow(_routed(None, None, None, None, None), root) is None


# An agent that leads a team works while its members do: its step takes as long as the longer of the two.
def test_a_leader_takes_as_long_as_its_team(root):
    def led(own):
        steps = [_step(minutes=5), _step(2, minutes=own), _step(3, minutes=10, led_by=2, route="Page"),
                 _step(4, minutes=25, led_by=2, route="API")]
        return step_time.of_workflow(planner.plan_to_workflow(TASK, steps), root)

    assert (led(10)["seconds"], led(10)["in_a_row"]) == (30 * 60, 40 * 60)
    assert led(60)["seconds"] == 65 * 60


def test_what_is_left_of_a_run(root):
    wf = _routed(5, 10, 10, 25, 5)
    now = T0.timestamp() + 600

    # Returns: what is left when each step stands as given, those running since ``T0``.
    def left(*states):
        return step_time.left(wf, [{"id": f"s{k}-codex", "type": "entry", "state": s,
                                    "began": T0.isoformat() if s == "running" else ""}
                                   for k, s in enumerate(states, 1)], root, now=now)

    # Ten minutes in: the page's first step is due now, its next takes ten; the other route fifteen.
    assert left("completed", "running", "planned", "running", "planned") == {
        "seconds": 20 * 60.0, "at_least": True}
    assert left("completed", "completed", "completed", "running", "planned") == {
        "seconds": 20 * 60.0, "at_least": False}
    # The last step has taken longer than expected already: nothing is said rather than "0 min".
    assert left("completed", "completed", "completed", "completed", "running") is None


# ------------------------------------------------------------------ long steps

def _step(n=1, **more):
    return {"n": n, "entry": "codex", "entry_point": "change", "does": "Build the shop", "uses": [], **more}


def test_a_long_step_is_sent_back_to_be_split(root):
    step_time._PAST.clear()
    assert planner.long_steps([_step(minutes=20), _step(2)]) == []
    why = planner.long_steps([_step(minutes=20), _step(2, minutes=90)])
    assert len(why) == 1 and why[0].startswith("step 2 would take about 1 h 30 min: split it into routes")
    assert planner.long_steps([_step(minutes=90, whole="every part changes the same file")]) == []
    assert planner.long_steps([_step(minutes=90, check={"fail_at": "warning"})]) == []
    # A step thought short is long when such steps really take twice as long.
    _past(root, "a", [("codex", 10, 20), ("codex", 5, 10), ("codex", 5, 10)])
    step_time._PAST.clear()
    assert "about 40 min (your 20, corrected by how long the person's last 3 steps really took)" in \
        planner.long_steps([_step(minutes=20)])[0]


# ------------------------------------------------------------------ a step split part way

def _way(title, *entries):
    return {"title": title, "nodes": [{**NODE, "entry": e, "entry_point": "change"} for e in entries]}


def test_a_step_still_to_run_is_split_into_routes():
    wf, route = _replan({"kind": "split", "step": TWO, "routes": [_way("Guide", "codex", "claude-code"),
                                                                 _way("Reference", "codex")]})
    assert route == f"routes-{TWO}" and _node(wf, route)["routes"] == [
        {"id": "r1", "title": "Guide", "start": f"{TWO}-1"}, {"id": "r2", "title": "Reference", "start": f"{TWO}-2"}]
    assert _order(wf, route) == [f"{TWO}-1", f"{TWO}-1-2", f"{TWO}-2", THREE]
    # Each is given what the step was given, a route's second step its first's result as well.
    assert _node(wf, f"{TWO}-1-2")["inputs"] == [ONE, "approve", f"{TWO}-1"]
    # The checks and the person's decision look at all of them, the step itself is gone.
    assert set(_node(wf, "approve")["of"]) == {ONE, f"{TWO}-1", f"{TWO}-1-2", f"{TWO}-2", THREE}
    assert TWO not in json.dumps([n.get("of") or n.get("inputs") for n in wf["nodes"]]).replace(f"{TWO}-", "")


@pytest.mark.parametrize("change,why", [
    ({"step": ONE, "routes": [_way("A", "codex"), _way("B", "codex")]}, "has run already"),
    ({"step": TWO, "routes": [_way("A", "codex")]}, "into 2 to 8 routes"),
    ({"step": "check", "routes": [_way("A", "codex"), _way("B", "codex")]}, "not a step of this plan"),
])
def test_what_cannot_be_split_is_said(change, why):
    with pytest.raises(replan.ReplanError, match=why):
        replan.replan(PLAN, at=ONE, nxt=TWO, trail=[ONE], changes=[{"kind": "split", **change}])


# A step in a route is split into routes of its own, inside it.
def test_a_step_in_a_route_is_split():
    wf = _routed(5, 10, 10, 25, 5)
    out, route = replan.replan(wf, at="s1-codex", nxt="routes-2", trail=["s1-codex"], changes=[
        {"kind": "split", "step": "s4-codex", "routes": [_way("Read", "codex"), _way("Write", "codex")]}])
    assert route == "routes-2" and hw.parse(out)
    assert _node(out, "routes-2")["routes"][1]["start"] == "routes-s4-codex"


# What a team's leader does may be changed while it is still to run; it is not dropped or split, and
# its members are steps like any other.
def test_the_plan_of_a_team_is_changed():
    wf = planner.plan_to_workflow(TASK, [_step(), _step(2), _step(3, led_by=2, route="Page"),
                                         _step(4, led_by=2, route="Page"), _step(5, led_by=2, route="API")])

    def change(**c):
        return replan.replan(wf, at="s1-codex", nxt="s2-codex", trail=["s1-codex"], changes=[c])[0]

    assert replan.remaining(wf, "s2-codex")[:4] == ["s2-codex", "s3-codex", "s4-codex", "s5-codex"]
    for kind, more in (("drop", {}), ("split", {"routes": [_way("A", "codex"), _way("B", "codex")]})):
        with pytest.raises(replan.ReplanError, match="leads a team"):
            change(kind=kind, step="s2-codex", **more)
    with pytest.raises(replan.ReplanError, match="only step of its route or of its member"):
        change(kind="drop", step="s5-codex")
    out = change(kind="drop", step="s3-codex")
    assert _node(out, "s2-codex")["team"][0]["start"] == "s4-codex" and hw.parse(out)


# The routes a split makes really run, at the same time, and their work is brought together.
def test_the_routes_of_a_split_run(world):  # noqa: F811
    wf = {"format": "haskap-host/1", "name": "Docs", "start": "a", "max_steps": 20, "nodes": [
        {"id": "a", "type": "entry", "entry": "coder", "entry_point": "solve", "workspace": "shared", "task": "a"},
        {"id": "b", "type": "entry", "entry": "coder", "entry_point": "solve", "workspace": "shared", "task": "b",
         "inputs": ["a"]},
        {"id": "blocked", "type": "end", "outcome": "external_blocker"}],
        "edges": [{"from": "a", "to": "b", "when": ["completed"]}, {"from": "a", "to": "blocked"},
                  {"from": "b", "to": "end", "when": ["completed"]}, {"from": "b", "to": "blocked"}]}

    def way(title, entry):
        return {"title": title, "nodes": [{"id": "x", "type": "entry", "entry": entry,
                                           "entry_point": "solve", "task": title}]}

    out, route = replan.replan(wf, at="a", nxt="b", trail=["a"], changes=[
        {"kind": "split", "step": "b", "routes": [way("Guide", "left"), way("Reference", "right")]}])
    assert route == "routes-b"
    world.script = {e: lambda n, e=e: act(workspace={f"{e}.md": "written\n"}) for e in ("coder", "left", "right")}
    status = world.host(out).start()
    assert status["outcome"] == "completed" and status["trail"][0] == "a", status
    assert {p.name for p in world.workspace.glob("*.md")} >= {"coder.md", "left.md", "right.md"}
