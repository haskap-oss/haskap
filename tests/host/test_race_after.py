# tests/host/test_race_after.py
# Purpose: Checks what comes after a step two agents tried (harness.host.race): the person takes the attempt
#   whose work did not go on (harness.host.go_back with ``take``), at the run's own steps and inside a route,
#   without either agent trying again, and what cannot be taken says why; a note given to the step reaches
#   both attempts and is told as one; and the run's own change and its copy in the Library are the winner's.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json

import pytest

from harness.entries import steering
from harness.host import deliverables, estimate, go_back
from harness.host import workflow as hw
from harness.record import events
from tests.host.host_world import CATALOG, MODEL, _entry, _point, act
from tests.host.test_go_back import LINE, NO, ROUTES, Back, _step, _whole, world  # noqa: F401 - a fixture

AUTO = [{"kind": "approval_mode", "scope": "run", "step": "", "settings": {"mode": "full_auto"}, "words": ""}]
RIVAL = {"entry": "coder", "entry_point": "solve"}
# One, then two that both Right and Coder try, then three.
RACED = {**LINE, "nodes": [_step("one", "left"), _step("two", "right", race=RIVAL), _step("three", "third"), NO]}
# One, then routes a (a1, and a2 that both Left and Coder try) and b, then a last step.
IN_ROUTE = {**ROUTES, "nodes": [{**n, "race": RIVAL} if n["id"] == "a2" else n for n in ROUTES["nodes"]]}


# Has every entry of ``w`` write a file of its own name beside what it always writes. Returns: ``w``.
def _named(w: Back) -> Back:
    def write(_n):
        got = w.writes(_n)
        who = w.mine.call["entry"]
        got["workspace"][f"by-{who}.txt"] = f"{who}\n"
        return got
    w.script = dict.fromkeys(w.script, write)
    return w


# The other's work goes on from where the step ended; nobody tries it again, and what follows is done again.
def test_the_other_attempt_is_taken(world):  # noqa: F811
    _named(world)
    out = world.go(RACED, modifiers=AUTO)
    assert out["outcome"] == "completed", out
    assert {"by-right.txt", "by-third.txt"} <= set(world.files()) and "by-coder.txt" not in world.files()
    old = _whole(world.run_dir)
    seen = go_back.look(world.run_dir, "two", take="try2")
    assert seen["kept"] == [["one", 1], ["two", 1]] and seen["again"] == ["three"], seen
    w = world.back("two", take="try2")
    out = w.resume()
    assert (out["outcome"], out["trail"]) == ("completed", ["one", "two", "three"]), out
    assert w.did() == ["three"]
    now = w.files()
    assert "by-coder.txt" in now and "by-right.txt" not in now
    got = w.host(RACED).results()["two"]["race"]
    assert (got["winner"], got["by"]) == ("try2", "person")
    ev = [e for e in w.events() if isinstance(e, events.HostRace)][-1]
    assert ev.winner == "try2" and "took" in ev.why
    went = next(e for e in w.events() if isinstance(e, events.HostWentBack))
    assert went.node == "two" and went.take
    assert _whole(world.run_dir) == old
    # The one taken first is kept there too, and can be taken back.
    again = w.back("two", new="host-third", take="try1")
    assert again.resume()["outcome"] == "completed"
    assert "by-right.txt" in again.files() and "by-coder.txt" not in again.files()


def test_the_other_attempt_is_taken_inside_a_route(world):  # noqa: F811
    _named(world)
    out = world.go(IN_ROUTE, modifiers=AUTO)
    assert out["outcome"] == "completed", out
    before = world.files()
    w = world.back("a2", take="try2")
    out = w.resume()
    assert out["outcome"] == "completed", out
    assert w.did() == ["last"], w.did()
    assert w.files()["b1.txt"] == before["b1.txt"] and w.files()["a1.txt"] == before["a1.txt"]
    assert w.files()["a2.txt"] != before["a2.txt"]


# The step itself can be raced again, as any step is done again.
def test_the_step_is_raced_again(world):  # noqa: F811
    assert world.go(RACED, modifiers=AUTO)["outcome"] == "completed"
    w = world.back("two")
    assert w.resume()["outcome"] == "completed"
    assert sorted(w.did()) == ["three", "two", "two"]


# What cannot be taken says why.
def test_what_cannot_be_taken_says_why(world):  # noqa: F811
    assert world.go(RACED, modifiers=AUTO)["outcome"] == "completed"
    with pytest.raises(go_back.GoBackError, match="is the one that went on"):
        go_back.look(world.run_dir, "two", take="try1")
    with pytest.raises(go_back.GoBackError, match="did not keep both"):
        go_back.look(world.run_dir, "one", take="try2")


def test_one_that_did_not_finish_cannot_be_taken(world):  # noqa: F811
    world.script["coder"] = lambda _n: act("failed", note="no")
    assert world.go(RACED, modifiers=AUTO)["outcome"] == "completed"
    with pytest.raises(go_back.GoBackError, match="did not finish that step"):
        go_back.look(world.run_dir, "two", take="try2")


# A note for the step is given to both and told once; one for another step is that step's alone.
def test_a_note_reaches_both_attempts(tmp_path):
    (tmp_path / "host").mkdir()
    (tmp_path / "host" / "workflow.json").write_text(json.dumps(hw.parse(RACED).dump()), encoding="utf-8")
    assert steering.post(tmp_path, "use SQLite", step="two")["step"] == "two"
    steering.post(tmp_path, "and test it", step="one")
    for step, want in (("one", ["and test it"]), ("two-try1", ["use SQLite"]), ("two-try2", ["use SQLite"])):
        box = steering.Mailbox(tmp_path, step=step)
        got = box.take()
        assert [n["text"] for n in got] == want, step
        box.delivered(got, via="proxy")
    assert [(n["step"], n["text"]) for n in steering.given_by_person(tmp_path, ["two"])] == [("two", "use SQLite")]
    # Held, the step holds both.
    steering.hold(tmp_path, "two", True)
    assert steering.held(tmp_path, "two-try1") and steering.held(tmp_path, "two-try2")
    assert not steering.held(tmp_path, "one")


# The run's change at the step is the winner's.
def test_the_runs_change_is_the_winners(tmp_path, monkeypatch):
    for eid in ("left", "right", "third"):
        monkeypatch.setitem(CATALOG, eid, _entry(eid, "own-client", _point("solve", ("change", "files", True, ""))))
    w = _named(Back(tmp_path, monkeypatch, git=True))
    assert w.go(RACED, modifiers=AUTO)["outcome"] == "completed"
    got = deliverables.change_of(w.run_dir)
    names = json.dumps(got, default=str)
    assert "by-right.txt" in names and "by-coder.txt" not in names


# Both attempts are in what the step is expected to take, with the request that compares them.
def test_a_race_is_expected_to_cost_twice(monkeypatch):
    def step(entry, point, model, _runs, _basis):
        r = {"low": 10, "median": 20, "high": 30}
        return {"entry": entry, "entry_point": point, "model": model, "calls_model": True, "requests": r,
                "usd": None, "basis": "your runs", "runs": 3, "measured": ""}

    monkeypatch.setattr(estimate, "step", step)
    plain, raced = (estimate.workflow(hw.parse(x).dump(), MODEL, basis="tests") for x in (LINE, RACED))
    assert [s["requests"]["median"] for s in plain["steps"]] == [20, 20, 20]
    assert [s["requests"]["median"] for s in raced["steps"]] == [20, 40, 20]
    assert raced["total"]["requests"]["median"] > plain["total"]["requests"]["median"] + 20 - 1
